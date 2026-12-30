"""Read-only Codex Desktop source adapter. Reports only counters by isolation domain."""

import argparse
import collections
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import codex_dialogue as d
import codex_experience as e

HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
ROOT = Path(__file__).resolve().parents[1]
BASE = HOME / "engineering-experience"


def enable_user(base, *, first_install=False):
    """Record the consent boundary once. Reinstalls cannot advance a live cursor."""
    p = base / "user-learning-v1.json"
    base.mkdir(parents=True, exist_ok=True)
    if not d.safe_file(p):
        raise ValueError("unsafe user learning settings")
    policy = d.user_service(base)
    if not policy:
        policy = {"version": 1, "since": int(time.time() * 1000), "exclude": []}
        if first_install:
            policy["profile_since"] = policy["since"]
        _write_policy(p, policy)
    return policy


def _write_policy(p, data):
    from tempfile import NamedTemporaryFile

    with NamedTemporaryFile(dir=p.parent, delete=False) as f:
        f.write(json.dumps(data, ensure_ascii=False).encode("utf8"))
    Path(f.name).replace(p)


def exclude_folder(base, path, *, resume=False):
    policy = d.user_service(base)
    if not policy or not path.is_absolute() or not path.is_dir() or path.resolve() != path:
        raise ValueError("请先开启用户级学习，并选择存在且没有链接的绝对目录。")
    folders = {Path(p) for p in policy["exclude"]}
    if resume:
        folders.discard(path)
    else:
        folders.add(path)
    policy["exclude"] = sorted(map(str, folders))
    _write_policy(base / "user-learning-v1.json", policy)


def scratch_closed(src, previous):
    """The watcher needs only completed scratch turns. Check appends before taking a write lock."""
    if not previous or src.suffix == ".zst" or src.stat().st_size <= previous[0]:
        return True
    with src.open("rb") as f:
        # Start at the last complete line boundary. A large task_complete may
        # have been partially written when the previous observation was made.
        start = previous[0]
        while start:
            pos = max(0, start - 65536)
            f.seek(pos)
            last = f.read(start - pos).rfind(b"\n")
            if last >= 0:
                start = pos + last + 1
                break
            start = pos
        f.seek(start)
        return any(b'"event_msg"' in line[:160] and
                   (b'"task_complete"' in line or b'"turn_aborted"' in line)
                   for line in f if line.endswith(b"\n"))


def scan(since=None, dry=False, cache=None):
    stats = collections.defaultdict(collections.Counter)
    if (BASE / "pause").exists():
        return {}
    with closing(d.host(HOME)) as state:
        rows = state.execute(
            """SELECT id,cwd,rollout_path,thread_source,updated_at FROM threads
          WHERE source='vscode' AND (originator='Codex Desktop' OR originator IS NULL)
          AND (thread_source IN ('user','agent_created_thread') OR (thread_source IS NULL AND ?)) AND updated_at>=? ORDER BY updated_at""",
            (int(since is not None and (BASE / "trials.json").is_file()), since or 0),
        ).fetchall()
    known = {}
    for sid, cwd, path, kind, updated in rows:
        if kind != "user" and (since is None or not (BASE / "trials.json").exists()):
            continue
        area = "excluded"
        try:
            if cwd not in known:
                known[cwd] = d.location(cwd, ROOT, HOME, vars(e))
            loc = d.bind_scratch(known[cwd], sid)
            if not loc:
                stats[area]["outside"] += 1
                continue
            area = loc[0].parent.parent.name
            if d.desktop_run(loc[1].parents[2]) and area != "scratch":
                continue  # Legacy project exercises own their evidence cursor.
            if d.is_trial(loc):
                area = "trial"
            if (kind != "user") != (area == "trial"):
                continue
            if since is None and area not in ("company", "personal"):
                stats["excluded"]["unknown"] += 1
                continue
            src = d.transcript(HOME, path, sid, cwd, vars(e))
            count = stats[area]
            if not src:
                count["unavailable"] += 1
                continue
            st = src.stat()
            sig = (st.st_size, st.st_mtime_ns, loc[0].stem)
            if cache is not None and cache.get(sid) == sig:
                continue
            if area == "scratch" and cache is not None and not scratch_closed(src, cache.get(sid)):
                cache[sid] = sig
                continue
            count["workspace" if loc[0].stem.startswith("workspace-") else "repo"] += 1
            if src.suffix == ".zst":
                count["compressed"] += 1
            if dry:
                db = sqlite3.connect(":memory:")
                db.create_function("source_area", 0, lambda area=area: area)
                db.create_function(
                    "source_project",
                    1,
                    lambda key, loc=loc: d.project_identity(loc[2], key),
                )
                db.executescript("ATTACH DATABASE ':memory:' AS pool;" + d.SCHEMA)
            else:
                db = d.connect(loc)
            with closing(db), db:
                _, report = d.consume(db, loc, src, sid, cwd, vars(e))
                count.update(report)
            if cache is not None:
                cache[sid] = sig
        except FileNotFoundError:
            stats[area]["missing"] += 1
        except Exception as exc:  # noqa: BLE001 - isolate unreadable archives; report only exception classes
            cause = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
            stats[area]["failure_" + cause] += 1
    return {key: dict(values) for key, values in stats.items() if values}


def context():
    started = time.monotonic()
    cwd = Path.cwd()
    sid = os.environ.get("CODEX_THREAD_ID")
    if not sid:
        return
    loc = d.bind_scratch(d.location(cwd, ROOT, HOME, vars(e)), sid)
    if not loc:
        return
    with closing(d.host(HOME)) as state:
        ref = state.execute(
            "SELECT rollout_path,cwd,thread_source FROM threads WHERE id=? AND source='vscode'",
            (sid,),
        ).fetchone()
    if not ref or d.bind_scratch(d.location(ref[1], ROOT, HOME, vars(e)), sid) != loc:
        return
    if loc[0].parent.parent.name == "scratch" and ref[2] != "user":
        return
    if ref[2] == "agent_created_thread" and not d.is_trial(loc):
        from profile_trial import trial_context

        return trial_context(sid)
    src = d.transcript(HOME, ref[0], sid, ref[1], vars(e))
    if not src or src.suffix == ".zst":
        return
    with closing(d.connect(loc)) as db, db:
        query, info = d.consume(
            db, loc, src, sid, ref[1], vars(e), live="current", limit=2
        )
        if query and info.get("active_id"):
            checks = d.entry(
                db,
                loc[0].stem,
                query,
                d.digest(d.digest(sid), info["active_id"]),
                d.digest(sid),
                "context",
                started,
            )
            return checks


def status(areas=("personal", "company", "scratch", "isolated", "unified"), base=BASE):
    sums = {}
    for area in areas:
        directory = base / area / "dialogue"
        totals = collections.Counter()
        for p in directory.glob("*.sqlite"):
            if not d.safe_file(p) or p.name.endswith("checks.sqlite"):
                continue
            with closing(sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)) as db:
                totals.update(
                    dict(
                        db.execute("SELECT state,count(*) FROM evidence GROUP BY state")
                    )
                )
                totals["linked"] += db.execute(
                    "SELECT count(*) FROM evidence WHERE state='accepted' AND json_extract(data,'$.parent') IS NOT NULL"
                ).fetchone()[0]
                totals["streams"] += db.execute(
                    "SELECT count(*) FROM streams"
                ).fetchone()[0]
                for src, n, ed, ok in db.execute(
                    "SELECT source,count(*),sum(edited),sum(passed) FROM offers GROUP BY source"
                ):
                    totals[src + "_offered"] += n
                    totals[src + "_edited"] += ed
                    totals[src + "_passed"] += ok
        p = directory / "checks.sqlite"
        if area == "unified" and d.safe_file(p) and p.exists():
            with closing(sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)) as db:
                totals["abstract_checks"] = (
                    db.execute(
                        "SELECT count(*) FROM principles WHERE live=1 AND stamp>?",
                        (int(time.time() * 1000) - 120 * 86400000,),
                    ).fetchone()[0]
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='principles'"
                    ).fetchone()
                    else 0
                )
                totals["active_support"] = db.execute(
                    "SELECT count(*) FROM support WHERE flags!='[]' AND stamp>?",
                    (int(time.time() * 1000) - 120 * 86400000,),
                ).fetchone()[0]
        if totals:
            sums[area] = dict(totals)
    return sums


def semantic_work(base, now):
    """Do not start Python or load either model when there is no eligible work."""
    roots = [base]
    if (base / "trials.json").is_file():
        roots.insert(0, base / "trial")
    for folder in roots:
        path = folder / "unified/dialogue/checks.sqlite"
        if not path.is_file() or not d.safe_file(path):
            continue
        try:
            with closing(
                sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)
            ) as db:
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='windows_v3'"
                ).fetchone():
                    continue
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='evolution_v4'"
                ).fetchone():
                    return True
                if db.execute(
                    "SELECT 1 FROM service_v3 WHERE retry>?", (now,)
                ).fetchone():
                    continue
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='rollup_clock_v5'"
                ).fetchone():
                    return True
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='quality_v6'"
                ).fetchone():
                    return True
                from semantic_worker import needs_work

                db.execute("ATTACH DATABASE ? AS pool", (path.as_uri() + "?mode=ro",))
                if needs_work(db, now):
                    return True
        except sqlite3.Error:
            continue
    return False


def measurement_due(stamp):
    folder = ROOT / ".local/experience-maintenance/v1"
    if not (folder / "instrument.json").is_file():
        return False
    try:
        import observation as experiment

        if not experiment.enabled(folder, stamp):
            return False
        last = experiment.read(folder / "independent.json", {})
        due = min(4, 1 + (stamp - experiment.START) // experiment.PERIOD)
        return last.get("paired_batches", 0) < due
    except (ImportError, ValueError, AttributeError, TypeError, OSError):
        return False


def reap_jobs(jobs, details, now):
    """Only interrupt our own overdue, replayable Git tasks, never paid inference."""
    for job, child in list(jobs.items()):
        row = details[job]
        code = child.poll()
        if code is None:
            if job not in ("tick-sync", "tick-portable") or now - row["start"] < 450:
                continue
            try:
                child.terminate()
                child.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                continue
            code = -1
        row.update(start=0, finished=now, code=code)
        del jobs[job]


def profile_retry_at(base, now, failures):
    import open_profile

    retry = now + min(3600, open_profile.retry_delay(failures))
    return max(retry, profile_wakeup(base, now, retry))


def profile_wakeup(base, now, regular):
    """Read the durable deadline after completion or restart, even without new input."""
    import open_profile

    result = open_profile.status(base)
    deadline = result.get("retry_at")
    if type(deadline) is int and deadline > 0:
        return max(now, min((deadline + 999) // 1000, now + 3600))
    return regular


def watch():
    import experience_health

    BASE.mkdir(parents=True, exist_ok=True)
    lock = BASE / "desktop.lock"
    progress = BASE / "desktop.json"
    if not all(map(d.safe_file, (lock, progress))):
        raise ValueError("unsafe watcher path")
    with lock.open("a+b") as guard:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        # Adopt previously enabled standalone installations only after the signed
        # upgrade has committed. Never activate a paused or never-enabled user.
        flag = BASE / "local-learning.enabled"
        if (flag.is_file() and d.safe_file(flag) and flag.read_bytes() == b"1"
                and not (BASE / "pause").exists() and not (BASE / "core-updating").exists()
                and not (BASE / "user-learning-v1.json").exists()):
            import brain_library
            if brain_library.standalone_install_owned():
                enable_user(BASE)
        last = experience_health.read(progress)
        # Missing or malformed progress never grants an unbounded archive scan.
        if not isinstance(last.get("next_at"), dict):
            last["next_at"] = {}
        if type(last.get("through")) is not int or not 0 < last["through"] <= time.time():
            last.pop("through", None)
        last["checked"] = experience_health.stamp(last.get("checked"))
        job_stats = {}
        inspect_at = 0
        since = last.get("through", int(time.time()) - 600)
        cache = {}
        jobs = {}
        # First use should not depend on waiting a full hourly cycle. Only rescan
        # after actual desktop activity. The extractor still owns its budget,
        # evidence checks and retry schedule, even on a fresh installation.
        cold_activity = False
        profile_version = None
        profile_launch_failures = 0
        last_cold = int(time.time())
        # An adapter hot reload must not start another copy of expensive work.
        next_at = {job: due for job, due in last.get("next_at", {}).items()
                   if isinstance(due, int) and due <= time.time()+3600}
        exchange = Path(__file__).with_name("experience_exchange.py")
        semantic = exchange.with_name("semantic_worker.py")
        watched = (
            __file__,
            exchange.with_name("sync_identity.py"),
            d.__file__,
            e.__file__,
            exchange,
            *((exchange.with_name("observation.py"),) if exchange.with_name("observation.py").is_file() else ()),
            exchange.with_name("user_profile.py"),
            exchange.with_name("open_profile.py"),
            exchange.with_name("portable_observations.py"),
            exchange.with_name("observation_policy.py"),
            exchange.with_name("observation_recovery.py"),
            exchange.with_name("experience_health.py"),
            exchange.with_name("profile_recall.py"),
            exchange.with_name("profile_dreaming.py"),
            exchange.with_name("brain_maintenance.py"),
            exchange.with_name("profile_context.py"),
            exchange.with_name("profile_semantic.py"),
            exchange.with_name("profile_review.py"),
            exchange.with_name("profile_evaluation.py"),

            exchange.with_name("profile_capture.py"),
            exchange.with_name("profile_excerpt.py"),
            exchange.with_name("semantic_neighbors.py"),
            semantic,
            semantic.with_name("application_audit.py"),
            semantic.with_name("reuse_audit.py"),
            *(
                exchange.with_name("semantic_" + kind + ".py")
                for kind in ("index", "history", "privacy", "raw", "quality", "budget")
            ),
        )
        import profile_review
        profile_review.supervise(BASE)
        version = tuple(Path(f).stat().st_mtime_ns for f in watched)
        while (
            tuple(Path(f).stat().st_mtime_ns for f in watched) == version
            and not (BASE / "pause").exists()
            and not (BASE / "core-updating").exists()
        ):
            stamp = int(time.time())
            checking_profile = "tick-profile" in jobs
            reap_jobs(jobs, job_stats, stamp)
            if checking_profile and "tick-profile" not in jobs:
                if job_stats["tick-profile"].get("code"):
                    # Reading the source can fail before the extractor writes a deadline.
                    # Recheck even if the encrypted profile file hasn't changed.
                    profile_launch_failures += 1
                    next_at["tick-profile"] = profile_retry_at(
                        BASE, stamp, profile_launch_failures
                    )
                else:
                    profile_launch_failures = 0
            if stamp >= inspect_at:
                inspect_at = stamp + 300
                try:
                    experience_health.check_scheduler(ROOT, BASE, stamp)
                except (OSError, ValueError, RuntimeError):
                    pass  # The independent scheduler still checks this worker.
            try:
                summary = scan(since, cache=cache)
                cold_activity |= any(v.get("workspace") or v.get("repo") for v in summary.values())
                if (cold_activity and stamp - last_cold >= 90
                        and "tick-profile" not in jobs and not profile_launch_failures):
                    last_cold = stamp
                    cold_activity = False
                    policy = d.user_service(BASE)
                    if policy:
                        # Coalesce new evidence, never bypass a saved retry deadline.
                        next_at["tick-profile"] = profile_wakeup(BASE, stamp, stamp)
                failed = sum(
                    n
                    for area in summary.values()
                    for k, n in area.items()
                    if k.startswith("failure_")
                )
                if not failed:
                    since = stamp - 120
                state = {"through": since, "checked": stamp, "failed": failed}
                if failed:
                    state["failures"] = {
                        area: {key: n for key, n in counts.items() if key.startswith("failure_")}
                        for area, counts in summary.items() if any(key.startswith("failure_") for key in counts)
                    }
                if len(cache) > 500:
                    cache.clear()
            except Exception as err:  # noqa: BLE001 - retry the intact cursor after host restarts
                state = {
                    "through": since,
                    "checked": stamp,
                    "failed": 1,
                    "error": type(err).__name__,
                }
            state["jobs"] = job_stats
            state["next_at"] = {k: v for k, v in next_at.items() if k in ("tick-profile","profile-warm","warm")}
            tmp = progress.with_suffix(".tmp")
            if not d.safe_file(tmp):
                return
            tmp.write_text(json.dumps(state), encoding="utf8")
            tmp.replace(progress)
            # Retry state lives in the encrypted profile. A metadata check is cheap
            # even with a large history. Do not decrypt the profile on every poll.
            if "tick-profile" not in jobs:
                import open_profile
                try:
                    changed = (BASE / open_profile.FILE).stat().st_mtime_ns
                except OSError:
                    changed = None
                if changed is not None and changed != profile_version:
                    next_at["tick-profile"] = profile_wakeup(
                        BASE, stamp, next_at.get("tick-profile", stamp)
                    )
                profile_version = changed
            for job, gap in (
                ("tick-sync", 5),
                ("tick-portable", 90),
                ("tick-refine", 30),
                ("tick", 15),
                ("measure", 1800),
                ("warm", 300),
                ("profile-warm", 900),
                ("tick-profile", 3600),
            ):
                if job in ("tick-profile","profile-warm","warm") and not last.get("next_at") and job not in next_at and stamp - last.get("checked",0) < 60:
                    next_at[job] = stamp + gap
                    continue
                if stamp < next_at.get(job, 0) or (
                    job in jobs and jobs[job].poll() is None
                ):
                    continue
                next_at[job] = stamp + gap
                if job == "tick-portable" and (BASE / "local-learning.enabled").exists() and not (BASE / "sync-identity.json").is_file():
                    continue
                if job == "tick" and not semantic_work(BASE, stamp):
                    continue
                interpreter = sys.executable
                program = semantic if job == "tick" else exchange
                if job == "profile-warm":
                    if not (BASE / "profile-natural-consent-v1.bin").is_file():
                        continue
                    program = exchange.with_name("profile_semantic.py")
                if job == "warm":
                    if (
                        os.name != "nt"
                        or not (
                            Path(os.environ.get("LOCALAPPDATA", ""))
                            / "ExternalBrain/vectors/settings.json"
                        ).is_file()
                    ):
                        continue
                    program = exchange.with_name("semantic_neighbors.py")
                if job == "tick-portable":
                    program = exchange.with_name("portable_observations.py")
                if job == "tick-profile":
                    program = exchange.with_name("brain_maintenance.py")
                if job == "measure":
                    if not measurement_due(stamp):
                        continue
                    program = exchange.with_name("observation.py")
                    # Hook trust includes the exact console interpreter, not pythonw.
                    if Path(interpreter).name.lower() == "pythonw.exe":
                        interpreter = str(Path(interpreter).with_name("python.exe"))
                try:
                    jobs[job] = subprocess.Popen(
                        [
                            interpreter,
                            "-E",
                            "-s",
                            "-B",
                            "-X",
                            "utf8",
                            str(program),
                            "warm" if job == "profile-warm" else job,
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    job_stats.setdefault(job, {})["start"] = stamp
                except OSError:
                    job_stats[job] = dict(start=0, finished=stamp, code=-2)
                    next_at[job] = stamp + 60
            time.sleep(5)
    if not (BASE / "pause").exists() and not (BASE / "core-updating").exists():
        return 75


def supervise():
    # Keep the task handle alive across adapter updates, even on Windows.
    import subprocess

    while True:
        result = subprocess.run(
            [
                sys.executable,
                "-E",
                "-s",
                "-B",
                "-X",
                "utf8",
                str(Path(__file__).resolve()),
                "worker",
            ],
            check=False,
        )
        if result.returncode != 75:
            return result.returncode
        time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=["preview", "backfill", "status", "watch", "context", "worker", "enable-user"],
    )
    action = parser.parse_args().action
    if action == "enable-user":
        print(json.dumps({"enabled": bool(enable_user(BASE))}))
        sys.exit(0)
    if action == "watch":
        sys.exit(supervise())
    if action == "worker":
        sys.exit(watch())
    elif action == "context":
        print(context() or "No additional checks.")
    else:
        result = status() if action == "status" else scan(dry=action == "preview")
        print(json.dumps(result))
        if any(k.startswith("failure_") for values in result.values() for k in values):
            sys.exit(1)
