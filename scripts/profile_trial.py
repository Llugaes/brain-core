"""Observe a bounded, explicitly selected desktop exercise, never a personal sample."""

import argparse
import json
import os
import re
import time
from contextlib import closing, contextmanager
from pathlib import Path

import codex_dialogue as d
import codex_experience as engine
import profile_evaluation as pe
import profile_semantic as ps
import semantic_budget as cost
import semantic_worker as worker


def source(sid, owner):
    """The evaluator may only follow a new exercise initiated by this caller."""
    if not all(re.fullmatch(r"[a-f0-9-]{36}", x) for x in (sid, owner)):
        raise ValueError("missing desktop identity")
    with closing(d.host(ps.HOME)) as host:
        row = host.execute(
            """SELECT rollout_path,cwd FROM threads WHERE id=? AND source='vscode'
            AND originator='Codex Desktop' AND thread_source='agent_created_thread'
            AND created_at>=?""",
            (sid, int(time.time()) - 1800),
        ).fetchone()
    if not row:
        raise ValueError("no recent delegated desktop task")
    loc = d.location(
        engine.native_path(row[1]),
        Path(__file__).resolve().parents[1],
        ps.HOME,
        vars(engine),
    )
    if not loc or loc[1] != ps.BASE / "unified/dialogue/checks.sqlite":
        raise ValueError("outside engineering scope")
    src = d.transcript(ps.HOME, row[0], sid, row[1], vars(engine))
    if not src or src.suffix == ".zst":
        raise ValueError("not a live transcript")
    with d.lines(src) as f:
        for _ in range(64):
            line = f.readline(2000000)
            if not line:
                return
            if b'"event_msg"' not in line[:150]:
                continue
            data = json.loads(line)["payload"]
            item = data.get("item", {})
            if item.get("kind") == "delegation":
                if (
                    data.get("thread_id") != sid
                    or item.get("name") != "create_thread"
                    or item.get("namespace") != "codex_app"
                    or not re.match(
                        r"<codex_delegation>\s*<source_thread_id>"
                        + owner
                        + "</source_thread_id>",
                        item.get("output", ""),
                    )
                ):
                    raise ValueError("not caller's exercise")
                return src, row[1], loc[0].parent.parent.name, loc[2]
    raise ValueError("unverified initiator")


@contextmanager
def isolated(sid, area, project, seconds):
    root = pe.trial_root(ps.BASE, d.digest(sid))
    if root.resolve() != root or area not in ("personal", "company"):
        raise ValueError("unsafe exercise")
    root.mkdir(parents=True, exist_ok=False)
    loc = (
        root / area / "dialogue/test.sqlite",
        root / "unified/dialogue/checks.sqlite",
        project,
    )
    flag = root / "active"
    try:
        with closing(d.connect(loc)) as db:
            db.commit()
            flag.write_text(str(int(time.time()) + seconds))
            yield db, loc
    finally:
        # Delete only our own isolated evidence, never the shared database.
        for path in (flag, *loc[:2]):
            if d.safe_file(path):
                path.unlink(missing_ok=True)
        for folder in (
            loc[0].parent,
            loc[0].parents[1],
            loc[1].parent,
            loc[1].parents[1],
            root,
            root.parent,
        ):
            if (
                folder.resolve() == folder
                and folder.is_dir()
                and not any(folder.iterdir())
            ):
                folder.rmdir()


def trial_context(sid):
    """Exercise the normal local selector, using only the portable subset."""
    stream = d.digest(sid)
    root = pe.active_trial(ps.BASE, stream)
    if not root:
        return
    binding = {}
    text = ps.current_text(binding)
    if (
        binding.get("agent_stream") != stream
        or not binding.get("engineering")
        or not d.eligible_request(text)
        or d.hits(d.RISK, text)
    ):
        return
    now = int(time.time() * 1000)
    from profile_context import decision_packet
    hint, request = decision_packet(
        ps.BASE, text, binding.get("prior", []), now, ps.portable(ps.BASE, now)
    )
    file = root / "unified/dialogue/checks.sqlite"
    if not hint or not d.safe_file(file) or pe.active_trial(ps.BASE, stream) != root:
        return
    import sqlite3

    with closing(sqlite3.connect(":memory:", uri=True, timeout=0.1)) as db, db:
        db.execute("ATTACH DATABASE ? AS pool", (file.as_uri() + "?mode=rw",))
        uid = binding["uid"]
        if request:
            if not db.execute(
                "SELECT 1 FROM pool.portrait_decision WHERE turn=?", (uid,)
            ).fetchone() and cost.charge_context(ps.BASE, hint, exercise=True):
                db.execute(
                    "INSERT INTO pool.portrait_decision(turn,request,issued,stamp) VALUES(?,1,1,?)",
                    (uid, now),
                )
                return hint
            return
        return d.scene_claim(db, ps.BASE, uid, now, hint, exercise=True)


def summary(db):
    turns = db.execute("""SELECT w.id,c.route,c.state,c.complete,g.intent,g.adopt,g.repeat,
        CASE WHEN x.id IS NOT NULL AND x.prev=w.id THEN 1 ELSE 0 END
        FROM pool.windows_v3 w LEFT JOIN pool.portrait_case c ON c.turn=w.id
        LEFT JOIN pool.portrait_grade g ON g.turn=w.id
        LEFT JOIN pool.windows_v3 x ON x.id=g.follow ORDER BY w.stamp,w.rowid""").fetchall()
    trace = {}
    if db.execute(
        "SELECT 1 FROM pool.sqlite_master WHERE name='test_search'"
    ).fetchone():
        trace = {
            row[0]: row[1:] for row in db.execute("SELECT * FROM pool.test_search")
        }
    return [
        {
            "route": r,
            "state": s,
            "complete": full,
            "intent": i,
            "adopt": a,
            "repeat": f,
            "follow": linked,
            "search": trace.get(uid),
        }
        for uid, r, s, full, i, a, f, linked in turns
    ]


def run(sid, count, seconds):
    owner = os.environ.get("CODEX_THREAD_ID", "")
    deadline = time.monotonic() + seconds
    while True:
        ref = source(sid, owner)
        if ref:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("no desktop input")
        time.sleep(1)
    src, cwd, area, project = ref
    with isolated(sid, area, project, seconds) as (db, loc):
        print("isolated observer ready", flush=True)
        seen = 0
        while time.monotonic() < deadline:
            if (ps.BASE / "pause").exists():
                raise ValueError("paused")
            with db:
                _, stats = d.consume(db, loc, src, sid, cwd, vars(engine))
            if stats.get("identity_skip") or stats.get("portrait_error"):
                raise ValueError("unverified evidence")
            current = summary(db)
            if len(current) > seen:
                print(json.dumps(current[seen:]), flush=True)
                seen = len(current)
            if seen >= count:
                break
            time.sleep(2)
        if seen != count:
            raise TimeoutError("incomplete exercise")
        usage = []

        def ask(rows, prompt):
            val, u = worker.invoke(rows, prompt, isolated=True)
            usage.append(cost.measured(cost.TERRA, u))
            return val, u

        # Use the actual end of the exercise. Never touch production day quotas.
        if (ps.BASE / "pause").exists():
            raise ValueError("paused")
        pe.audit(db, int(time.time()) + 1, ask)
        print(
            json.dumps({"results": summary(db), "evaluation_micro_usd": usage}),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("thread")
    parser.add_argument("--turns", type=int, choices=range(2, 7), default=3)
    args = parser.parse_args()
    run(args.thread, args.turns, 900)
