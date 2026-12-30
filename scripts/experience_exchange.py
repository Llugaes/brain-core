"""Unified private experience replication. No text, paths, Git working tree or model prose in transport."""

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

import codex_dialogue as d
import sync_identity as identity

SOURCES = ("personal", "company")
POOL = "unified"
BASE = (
    Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    / "engineering-experience"
)
ROOT = Path(__file__).resolve().parents[1]
MODEL = "gpt-6.1-terra"
MESSAGE = "chore: 增量同步匿名工程检查与撤回"
ID = re.compile("[0-9a-f]{64}")
KEYS = {
    "area",
    "origin",
    "subject",
    "topic",
    "op",
    "stamp",
    "facets",
    "checks",
    "signals",
    "pin",
    "parent",
}


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def require(ok):
    if not ok:
        raise ValueError("invalid projection")


def enum(values, allowed):
    require(
        type(values) is list
        and all(type(v) is str and v in allowed for v in values)
        and len(values) == len(set(values))
    )


def validate(uid, r):
    require(ID.fullmatch(uid) and type(r) is dict and set(r) == KEYS)
    require(r["area"] in SOURCES)
    for field in ("origin", "subject"):
        require(ID.fullmatch(r[field]))
    require(r["parent"] is None or ID.fullmatch(r["parent"]))
    require(
        type(r["pin"]) is bool
        and type(r["stamp"]) is int
        and 0 < r["stamp"] <= int(time.time() * 1000) + 300000
    )
    require(r["op"] in ("open", "feedback", "accepted", "withdrawn", "dispute"))
    require(r["topic"] in {*d.RULES, "other"})
    enum(r["facets"], d.FACETS)
    enum(r["signals"], d.SIGNALS)
    enum(r["checks"], d.checks_for(r["topic"]))


def valid_verdict(r, v):
    require(type(v) is list and len(v) == 2 and v[0] in ("use", "feedback", "skip"))
    enum(v[1], r["checks"])
    require((v[0] == "skip") == (not v[1]))
    if v[0] == "use":
        require(r["op"] == "accepted")
    if v[0] == "feedback":
        require(r["op"] in ("feedback", "dispute", "accepted"))


@contextlib.contextmanager
def database(base, area):
    require(area == POOL)
    folder = base / area / "dialogue"
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / "checks.sqlite"
    require(d.safe_file(path))
    # Only background exchanges can wait through other writers, including
    # the final commit that clears their lease. No prompt path inherits this.
    import sys
    background = sys.argv[1:2] in (["tick-sync"], ["tick-refine"], ["tick-portable"])
    with contextlib.closing(sqlite3.connect(path, timeout=45 if background else 3)) as db:
        db.executescript(d.LIVE_SQL.replace("pool.", ""))
        db.execute("CREATE TABLE IF NOT EXISTS control(k TEXT PRIMARY KEY,v TEXT)")
        yield db


def get(db, k, default=""):
    row = db.execute("SELECT v FROM control WHERE k=?", (k,)).fetchone()
    return row[0] if row else default


def put(db, k, v):
    db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (k, str(v)))


def snapshot(db):
    with db:
        db.execute("BEGIN")
        events = {
            k: json.loads(v) for k, v in db.execute("SELECT id,body FROM journal")
        }
        decisions = {
            k: [state, json.loads(v)]
            for k, state, v in db.execute("SELECT id,state,checks FROM verdict")
        }
    for k, v in events.items():
        validate(k, v)
    for k, v in decisions.items():
        valid_verdict(events[k], v)
    return events, decisions


def merge(db, area, blob):
    require(len(blob) < 32_000_000)
    incoming = json.loads(blob)
    require(
        set(incoming) == {"area", "schema", "events", "decisions"}
        and incoming["area"] == area
        and area == POOL
        and incoming["schema"] == 2
    )
    records = incoming["events"]
    with db:
        for k, v in records.items():
            validate(k, v)
            existing = db.execute(
                "SELECT body FROM journal WHERE id=?", (k,)
            ).fetchone()
            if existing:
                require(json.loads(existing[0]) == v)
            else:
                db.execute("INSERT INTO journal VALUES(?,?)", (k, canonical(v)))
        for k, v in incoming["decisions"].items():
            valid_verdict(records[k], v)
            # A committed verdict takes precedence over a concurrent local inference.
            db.execute(
                "INSERT OR REPLACE INTO verdict VALUES(?,?,?,?)",
                (k, v[0], canonical(v[1]), "remote"),
            )
            db.execute("DELETE FROM queue WHERE id=?", (k,))
        for k, v in records.items():
            if (
                k not in incoming["decisions"]
                and v["op"] != "withdrawn"
                and v["checks"]
            ):
                db.execute(
                    "INSERT OR IGNORE INTO queue VALUES(?,?,?)",
                    (k, canonical(v), int(time.time()) + 180),
                )


def pack(db, area):
    ev, dec = snapshot(db)
    return canonical(
        {"schema": 2, "area": area, "events": ev, "decisions": dec}
    ).encode()


def import_v1(db, area, blob):
    require(area in SOURCES and len(blob) < 32_000_000)
    old = json.loads(blob)
    require(old["schema"] == 1 and old["area"] == area)
    for uid, r in old["events"].items():
        require("area" not in r)
        r["area"] = area
    for uid, v in old["decisions"].items():
        prev = db.execute(
            "SELECT state,checks FROM verdict WHERE id=?", (uid,)
        ).fetchone()
        if prev:
            require([prev[0], json.loads(prev[1])] == v)
    merge(db, POOL, canonical(dict(old, schema=2, area=POOL)))


def absorb_local(base, db):
    # Also drain a delayed hook that was still running the v1 bundle at cutover.
    for area in SOURCES:
        path = base / area / "dialogue/checks.sqlite"
        if not path.exists():
            continue
        require(d.safe_file(path))
        marker = str((path.stat().st_size, path.stat().st_mtime_ns))
        if get(db, "legacy_" + area) == marker:
            continue
        with contextlib.closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        ) as old:
            old.execute("BEGIN")
            events = {
                k: json.loads(v) for k, v in old.execute("SELECT id,body FROM journal")
            }
            dec = {
                k: [v, json.loads(a)]
                for k, v, a in old.execute("SELECT id,state,checks FROM verdict")
            }
        import_v1(
            db,
            area,
            canonical({"schema": 1, "area": area, "events": events, "decisions": dec}),
        )
        with db:
            put(db, "legacy_" + area, marker)


def cards(events, decisions, stamp=None):
    # Device-independent IDs. The same projection is rebuilt on restore or withdrawal.
    if stamp is None:
        stamp = max((r["stamp"] for r in events.values()), default=0)
    live, invalid = d.current_events(events, stamp)
    result = {}
    for (_, _, uid), r in sorted(live.values()):
        if (
            uid in invalid
            or r["op"] == "withdrawn"
            or r["stamp"] <= stamp - 120 * 86400000
        ):
            continue
        state, actions = d.effective_checks(r, decisions.get(uid))
        if state == "skip":
            continue
        for action in actions:
            key = d.check_identity(r, action)
            card = result.setdefault(
                key,
                {
                    "topic": r["topic"],
                    "action": action,
                    "variants": {},
                    "evidence": [],
                    "areas": set(),
                },
            )
            context = (
                sorted(r["facets"])
                if r["topic"] == "other" and action not in d.RECIPES
                else []
            )
            variant = card["variants"].setdefault(
                d.digest(key, context),
                {
                    "context": context,
                    "evidence": [],
                    "support": set(),
                    "confirmed": set(),
                    "contested": False,
                    "updated": 0,
                },
            )
            card["evidence"].append(uid)
            card["areas"].add(r["area"])
            variant["evidence"].append(uid)
            variant["support"].add(r["origin"])
            if state == "use":
                variant["confirmed"].add(r["origin"])
            if r["op"] == "dispute" or state == "review":
                variant["contested"] = True
            variant["updated"] = max(variant["updated"], r["stamp"])
    for card in result.values():
        card["areas"] = sorted(card["areas"])
        for variant in card["variants"].values():
            variant["support"] = len(variant["support"])
            variant["confirmed"] = len(variant["confirmed"])
            variant["state"] = (
                "review"
                if variant["contested"]
                else "confirmed"
                if variant["confirmed"]
                else "candidate"
            )
    return dict(sorted(result.items()))


def markdown(saved):
    lines = [
        "# 工程经验",
        "",
        "由 events.json 自动归并。按最后事件时间生成，使用时逐条复核 120 天有效期。候选和分歧只供核对。",
        "",
    ]
    for key, c in cards(saved["events"], saved["decisions"]).items():
        lines.extend(
            [
                "## " + c["topic"] + " / " + c["action"],
                "",
                d.check_text(c["topic"], c["action"]),
                "",
                "- ID " + key,
                "- 来源 " + ", ".join(c["areas"]),
            ]
        )
        for v in c["variants"].values():
            lines.extend(
                [
                    "- 条件 "
                    + (", ".join(v["context"]) or c["topic"])
                    + " · "
                    + v["state"],
                    f"  - 来源 {v['support']} · 其中已确认 {v['confirmed']}",
                    "  - 证据 " + ", ".join(v["evidence"]),
                ]
            )
        lines.append("")
    return "\n".join(lines).encode()


def refresh_cards(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,body TEXT NOT NULL)"
    )
    db.execute("DELETE FROM cards")
    ev = {k: json.loads(v) for k, v in db.execute("SELECT id,body FROM journal")}
    dec = {
        k: [s, json.loads(v)]
        for k, s, v in db.execute("SELECT id,state,checks FROM verdict")
    }
    current = cards(ev, dec, int(time.time() * 1000))
    db.executemany(
        "INSERT INTO cards VALUES(?,?)", [(k, canonical(v)) for k, v in current.items()]
    )
    put(db, "card_count", len(current))


class AccessRejected(RuntimeError):
    """An explicit, non-interactive authorization failure, without CLI output."""


class HistoryRejected(RuntimeError):
    """A confirmed non-fast-forward remote history."""


def call(args, folder, body=b"", timeout=35):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=12",
    )
    result = subprocess.run(
        args,
        cwd=folder,
        env=env,
        input=body,
        check=False,
        capture_output=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        if result.returncode == 1 and "merge-base" in args and "--is-ancestor" in args:
            raise HistoryRejected("history")
        if re.search(
            rb"permission denied \(publickey|authentication failed|bad credentials|http 401|"
            rb"please run: +gh auth login|not logged into any github",
            result.stderr or b"", re.IGNORECASE,
        ):
            raise AccessRejected("authentication")
        raise RuntimeError(
            "command_" + str(args[0]).split(os.sep)[-1] + "_" + str(result.returncode)
        )
    return result.stdout


def replica(base, area, db, *, test_remote=None, reconcile=False):
    require(area == POOL)
    previous = get(db, "remote")
    binding = identity.resolve(
        base,
        "experience",
        anchor=previous,
        test_remote=test_remote,
        root=ROOT,
    )
    if binding is None:
        with db:
            refresh_cards(db)
        return "local-only"
    folder = base / area / "exchange.git"
    folder.mkdir(exist_ok=True, parents=True)
    require(folder.resolve() == folder)
    name = binding.get("name")
    url = binding["remote"]
    if binding["kind"] == "test":
        require(
            base != BASE and isinstance(test_remote, Path) and test_remote.is_absolute()
        )
        url = binding["remote"]

    def git(*args, body=b""):
        return call(
            ["git", "-c", "core.hooksPath=" + str(folder / "disabled-hooks"), *args],
            folder,
            body,
        )

    if not (folder / "HEAD").exists():
        git("init", "--bare", "-q")
    require(git("rev-parse", "--is-bare-repository").strip() == b"true")
    require(git("ls-remote", "--get-url", url).decode().strip() == url)
    pending = pack(db, area)
    local_id = d.digest(pending.decode())
    # Remote is never checked out. No downloaded code is imported or executed.
    if not reconcile and previous and local_id == get(db, "sent"):
        heads = git("ls-remote", url, "refs/heads/main").decode().split()
        if heads and heads[0] == previous:
            saved = json.loads(pending)
            with db:
                put(db, "version", (len(saved["events"]), len(saved["decisions"])))
            return "current"
    else:
        heads = git("ls-remote", url, "refs/heads/main").decode().split()
    parent = None
    parents = []
    if heads:
        git("fetch", "--no-tags", "--quiet", url, "refs/heads/main")
        parent = git("rev-parse", "FETCH_HEAD").decode().strip()
        if previous and previous != parent:
            git("merge-base", "--is-ancestor", previous, parent)
        require(int(git("cat-file", "-s", parent + ":events.json")) < 32_000_000)
        remote = git("cat-file", "blob", parent + ":events.json")
        require(
            set(git("ls-tree", "--name-only", parent).splitlines())
            == {b"events.json", b"EXPERIENCE.md"}
        )
        merge(db, area, remote)
        parents.append(parent)
    else:
        require(not previous)
        remote = b""
    if test_remote is None and binding.get("legacy") and (not heads or reconcile):
        # Link late v1 commits during a rolling upgrade without replaying merged ancestors.
        for src in SOURCES:
            old_url = f"git@github.com:{name.split('/', 1)[0]}/brain-experience-{src}.git"
            require(git("ls-remote", "--get-url", old_url).decode().strip() == old_url)
            git("fetch", "--no-tags", "--quiet", old_url, "refs/heads/main")
            tip = git("rev-parse", "FETCH_HEAD").decode().strip()
            history = (
                git("rev-list", "--reverse", tip, *(["^" + parent] if parent else []))
                .decode()
                .splitlines()
            )
            if not history:
                continue
            for rev in history:
                require(git("ls-tree", "--name-only", rev).strip() == b"events.json")
                require(int(git("cat-file", "-s", rev + ":events.json")) < 32_000_000)
                import_v1(db, src, git("cat-file", "blob", rev + ":events.json"))
            parents.append(tip)
    body = pack(db, area)
    require(len(body) < 32_000_000)
    action = "received"
    if body != remote or len(parents) > 1:
        if test_remote is None and binding["kind"] == "github":
            repo_identity = json.loads(
                call(
                    ["gh", "repo", "view", name, "--json", "nameWithOwner,visibility"],
                    folder,
                )
            )
            require(repo_identity == {"nameWithOwner": name, "visibility": "PRIVATE"})
            require(git("ls-remote", "--get-url", url).decode().strip() == url)
        blob = git("hash-object", "-w", "--stdin", body=body).decode().strip()
        md = (
            git("hash-object", "-w", "--stdin", body=markdown(json.loads(body)))
            .decode()
            .strip()
        )
        tree = (
            git(
                "mktree",
                body=f"100644 blob {md}\tEXPERIENCE.md\n100644 blob {blob}\tevents.json\n".encode(),
            )
            .decode()
            .strip()
        )
        author = git("var", "GIT_AUTHOR_IDENT").decode().split(">")[0] + ">"
        committer = git("var", "GIT_COMMITTER_IDENT").decode().split(">")[0] + ">"
        if test_remote is None:
            source = ["git", "-C", str(ROOT)]
            # Use the verified owner of the personal external-brain checkout.
            for kind in ("AUTHOR", "COMMITTER"):
                ident = (
                    call([*source, "var", "GIT_" + kind + "_IDENT"], folder)
                    .decode()
                    .split(">")[0]
                    + ">"
                )
                require(ident == author == committer)
            identity.verify_commit_identity(binding, author)
        commit = (
            git(
                "commit-tree",
                tree,
                *[part for rev in parents for part in ("-p", rev)],
                body=(MESSAGE + "\n").encode(),
            )
            .decode()
            .strip()
        )
        require(
            git("log", "-1", "--format=%an <%ae>%n%cn <%ce>%n%B", commit)
            .decode()
            .strip()
            .splitlines()
            == [author, committer, MESSAGE]
        )
        git("push", "--quiet", url, commit + ":refs/heads/main")
        require(git("ls-remote", url, "refs/heads/main").decode().split()[0] == commit)
        parent = commit
        action = "published"
    git("update-ref", "refs/heads/main", parent)
    with db:
        refresh_cards(db)
        put(db, "remote", parent)
        put(db, "sent", d.digest(body.decode()))
        saved = json.loads(body)
        put(db, "version", (len(saved["events"]), len(saved["decisions"])))
    return action


def classify(records):
    samples = []
    for i, (uid, r) in enumerate(records):
        validate(uid, r)
        samples.append(
            [i, r["topic"], r["op"], r["facets"], r["signals"], r["checks"], r["pin"]]
        )
    prompt = """仅做工程经验语义提炼，不读写文件，不调用工具。以下是匿名枚举信号，列为序号、主题、用户动作候选、场景、条件、可选验收动作、是否明确要求记忆。每条来自独立来源，不按其他行去重或抵消。逐条判断可复用性、取舍和适用边界，选择最能区分失败与正常的检查，删除泛化过度和相互矛盾的动作。仅 accepted 可 use，纠正和不满意只能 feedback，dispute 不得肯定旧办法，缺证据、未决定、无动作或撤回输出 skip。不得扩权。检查只选该条已有选项，最多五个。只返回 JSON 数组，每项为 [整数序号,"use"或"feedback"或"skip",["动作代号"]]，跳过给空列表，每项一次。动作表如下。\n"""
    menu = {}
    for _, r in records:
        for k in r["checks"]:
            if r["topic"] in d.RULES:
                label = d.RULES[r["topic"]][3][k][1]
            elif k in d.ACTIONS:
                label = d.ACTIONS[k][1]
            else:
                label = d.RECIPES[k][2]
            menu[k] = label
    prompt += json.dumps(menu, ensure_ascii=False) + "\n" + canonical(samples)
    exe = shutil.which("codex")
    if os.name == "nt":
        exe = max(
            (Path(os.environ["LOCALAPPDATA"]) / "OpenAI/Codex/bin").rglob("codex.exe"),
            key=lambda p: p.stat().st_mtime,
        )
    with tempfile.TemporaryDirectory(prefix="abstract-check-") as tmp:
        out = call(
            [
                str(exe),
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--json",
                "-c",
                'model_provider="openai"',
                "-c",
                'model_reasoning_effort="high"',
                "-c",
                'service_tier="default"',
                "--model",
                MODEL,
                "-",
            ],
            tmp,
            prompt.encode(),
            180,
        )
    events = [json.loads(s) for s in out.decode("utf-8-sig").splitlines() if s.strip()]
    require(events[-1]["type"] == "turn.completed")
    items = [e["item"] for e in events if "item" in e]
    require(all(i["type"] in ("agent_message", "reasoning") for i in items))
    decision = json.loads(
        [i["text"] for i in items if i["type"] == "agent_message"][-1]
    )
    return decision, events[-1].get("usage", {})


def refine(db, daily=False, model=classify):
    now = int(time.time())
    day = dt.date.today().isoformat()
    # Never keep a write lock while calling a model.
    records = []
    with db:
        # Never buy a second classification for evidence already covered by the semantic queue.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='windows_v3'").fetchone():
            db.execute(
                "DELETE FROM queue WHERE id IN (SELECT id FROM windows_v3 WHERE state NOT IN ('index','blocked'))"
            )
        for k, body in db.execute(
            "SELECT id,facts FROM queue WHERE queued<=? ORDER BY queued,id LIMIT 120",
            (now if daily else now - 120,),
        ).fetchall():
            r = json.loads(body)
            validate(k, r)
            if r["checks"] and r["op"] not in ("open", "withdrawn"):
                records.append((k, r))
                if len(records) >= 32:
                    break
            else:
                db.execute("DELETE FROM queue WHERE id=?", (k,))
    decisions = []
    if records:
        result, usage = model(records)
        require(type(result) is list and len(result) == len(records))
        seen = set()
        for i, state, checks in result:
            require(type(i) is int and 0 <= i < len(records) and i not in seen)
            seen.add(i)
            uid, r = records[i]
            valid_verdict(r, [state, checks])
            decisions.append((uid, state, canonical(checks), day))
        with db:
            db.executemany("INSERT OR IGNORE INTO verdict VALUES(?,?,?,?)", decisions)
            db.executemany("DELETE FROM queue WHERE id=?", [(k,) for k, _ in records])
            refresh_cards(db)
            put(db, "model", MODEL)
            put(db, "processed", int(get(db, "processed", "0")) + len(records))
            put(db, "last_batch", now)
            put(
                db,
                "usage",
                canonical({k: v for k, v in usage.items() if type(v) is int}),
            )
    if daily:
        with db:
            db.execute("DELETE FROM tail WHERE expires<?", (now,))
            db.execute("DELETE FROM queue WHERE id IN (SELECT id FROM verdict)")
            refresh_cards(db)
            put(db, "daily", day)
            put(db, "daily_groups", get(db, "card_count"))
            put(
                db,
                "reviewed",
                db.execute(
                    "SELECT count(distinct json_extract(body,'$.subject')) FROM journal"
                ).fetchone()[0],
            )
    return len(decisions)


def seed(base, area):
    # Existing evidence contains private clauses. Never select them for export.
    folder = base / area / "dialogue"
    if not folder.exists():
        return
    for p in folder.glob("*.sqlite"):
        if p.name.endswith("checks.sqlite") or not d.safe_file(p):
            continue
        loc = (p, base / POOL / "dialogue/checks.sqlite", None)
        with contextlib.closing(d.connect(loc)) as db, db:
            for uid, stamp, body in db.execute(
                "SELECT id,stamp,data FROM evidence WHERE state!='open' AND stamp>? ORDER BY stamp",
                (int(time.time() * 1000) - 120 * 86400000,),
            ):
                row = json.loads(body)
                if row.get("schema") != 2 or row.get("limited"):
                    continue
                if (
                    row["topic"] == "other"
                    and not row.get("flags")
                    and not row.get("actions")
                    and row["status"] != "withdrawn"
                    and not row.get("negative")
                ):
                    continue
                if (
                    row.get("status") == "accepted"
                    and p.stem.startswith("workspace-")
                    and row["topic"] in d.RULES
                ):
                    continue
                d.live_event(db, p.stem, uid, stamp, "工程检查", row)


def status(db):
    result = {
        k: v for k, v in db.execute("SELECT k,v FROM control") if k not in ("sent",)
    }
    for table in ("journal", "verdict", "tail", "queue"):
        result[table] = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
    return result


def cycle(base, area, job):
    with database(base, area) as db:
        now = int(time.time())
        if job == "status":
            return status(db)
        if job == "seed":
            for source in SOURCES:
                seed(base, source)
            return status(db)
        key = "sync" if job in ("sync", "reconcile") else "refine"
        with db:
            db.execute("BEGIN IMMEDIATE")
            if int(get(db, key + "_lease", "0")) > now:
                return "busy"
            put(db, key + "_lease", now + 420)
        try:
            if key == "sync":
                absorb_local(base, db)
                result = replica(base, area, db, reconcile=job == "reconcile")
            else:
                daily = job == "daily" or (
                    dt.datetime.now().hour >= 3
                    and get(db, "daily") != dt.date.today().isoformat()
                )
                from semantic_budget import charged
                result = refine(
                    db, daily, lambda rows: charged(base, MODEL, "legacy", lambda: classify(rows))
                )
            with db:
                put(db, key + "_at", int(time.time()))
                put(db, key + "_error", "")
            return result
        except Exception as exc:
            with db:
                put(db, key + "_error", type(exc).__name__)
                put(db, key + "_failure", int(time.time()))
            raise
        finally:
            with db:
                put(db, key + "_lease", 0)


def service(base, job):
    if not (base / "pause").exists():
        area = POOL
        try:
            with database(base, area) as db:
                k = "sync" if job == "sync" else "refine"
                if get(db, k + "_error") and time.time() - int(
                    get(db, k + "_failure", "0")
                ) < (90 if job == "sync" else 900):
                    return
                if job == "sync" and time.time() - int(get(db, "sync_at", "0")) < 45:
                    version = (
                        db.execute("SELECT COUNT(*) FROM journal").fetchone()[0],
                        db.execute("SELECT COUNT(*) FROM verdict").fetchone()[0],
                    )
                    if str(version) == get(db, "version"):
                        return
            cycle(base, area, job)
        except (
            OSError,
            RuntimeError,
            ValueError,
            IndexError,
            TypeError,
            KeyError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            # Do not persist CLI error output or include any submitted data.
            try:
                (base / area / ("last-" + job + "-error")).write_text(
                    str(int(time.time())) + " " + type(exc).__name__,
                    encoding="ascii",
                )
            except OSError:
                pass
    return


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "job",
        choices=[
            "sync",
            "refine",
            "daily",
            "status",
            "seed",
            "reconcile",
            "tick-sync",
            "tick-refine",
        ],
    )
    cmd = parser.parse_args().job
    if cmd.startswith("tick-"):
        service(BASE, cmd[5:])
    else:
        print(POOL, json.dumps(cycle(BASE, POOL, cmd)))
