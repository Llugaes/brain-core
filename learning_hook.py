"""POSIX Codex command hooks and a short-lived, single-account extraction worker."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

HOME_DIR = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
ROOT = HOME_DIR / "mybrain-learning"
BASE = ROOT / "engineering-experience"
POOL = BASE / "unified/dialogue/checks.sqlite"
OWNER = ROOT / "install.json"
KEY = ROOT / "vault.key"
PAUSE = BASE / "pause"
RUNNING = "MYBRAIN_EXTRACTING"


def private_dir(path):
    info = path.lstat()
    if (not path.is_dir() or path.resolve() != path or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise ValueError("expected a private, owned directory")


def read_private(path):
    info = path.lstat()
    if (not path.is_file() or path.resolve() != path or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise ValueError("unsafe private file")
    return path.read_bytes()


def cipher(key_id):
    from cryptography.fernet import Fernet

    value = read_private(KEY)
    if hashlib.sha256(value).hexdigest() != key_id:
        raise ValueError("different vault key")
    vault = Fernet(value)

    def sealed(data, opening=False):
        return vault.decrypt(data) if opening else vault.encrypt(data)

    return sealed


def enabled():
    from codex_dialogue import user_service

    return (not PAUSE.exists() and not PAUSE.is_symlink()
            and not (BASE / "core-updating").exists()
            and read_private(OWNER) == installation and user_service(BASE))


def location(folder, session):
    import codex_dialogue as dialogue
    import codex_experience as engine

    if not folder.is_absolute() or folder.resolve() != folder or not folder.is_dir():
        return
    if folder.is_relative_to(HOME_DIR) or read_private(ROOT / "projects.conf"):
        return
    # A separate, empty registry keeps this adapter out of other installations.
    loc = dialogue.bind_scratch(dialogue.location(folder, ROOT, ROOT, vars(engine)), session)
    if not loc or loc[1] != POOL:
        return
    if loc[0].parent.parent.name not in ("personal", "scratch"):
        return
    return loc


def eligible(value):
    import codex_dialogue as dialogue
    from profile_capture import allowed

    text = dialogue.clean(value)
    if (text and len(text) <= 1600 and allowed(text)
            and not dialogue.hits(dialogue.SCRATCH_PRIVATE, text)
            and not any(c in text for c in ("/", "\\", chr(96), "<", ">"))):
        return text
    return ""


def observe(event):
    import codex_dialogue as dialogue
    import semantic_index as index

    name = event.get("hook_event_name")
    if name not in ("UserPromptSubmit", "Stop") or event.get("agent_id"):
        return
    sid, tid = event.get("session_id"), event.get("turn_id")
    if not all(isinstance(v, str) and v for v in (sid, tid, event.get("cwd"))):
        return
    folder = Path(event["cwd"])
    loc = location(folder, sid)
    if not loc:
        return
    owner = dialogue.ExperienceSession(loc, "codex", sid)
    uid = dialogue.digest(owner.stream, tid)
    project = loc[0].stem
    scratch = project.startswith("workspace-scratch-")
    stamp = int(time.time() * 1000)
    hint = None
    with closing(dialogue.connect(loc, timeout=0.35)) as db, db:
        policy = enabled()
        if not policy or dialogue.excluded_folder(folder, policy):
            return
        db.execute("""CREATE TABLE IF NOT EXISTS pool.incoming(
            id TEXT PRIMARY KEY, stamp INTEGER, folder BLOB, prompt BLOB)""")
        db.execute("DELETE FROM pool.incoming WHERE prompt IS NOT NULL AND stamp<?",
                   (stamp - 86400000,))
        db.execute("""DELETE FROM pool.incoming WHERE prompt IS NULL AND NOT EXISTS
                      (SELECT 1 FROM pool.windows_v3 WHERE id=incoming.id AND state='pending')""")
        if name == "UserPromptSubmit":
            prompt = eligible(event.get("prompt"))
            if scratch and not dialogue.scratch_relevant(
                db, prompt, dialogue.scratch_prior(db, owner.stream, stamp)
            ):
                return
            if not prompt or db.execute(
                "SELECT 1 FROM pool.windows_v3 WHERE id=?", (uid,)
            ).fetchone():
                return
            if not db.execute(
                "INSERT OR IGNORE INTO pool.incoming VALUES(?,?,?,?)",
                (uid, stamp, index.sealed(os.fsencode(folder)), index.sealed(prompt.encode())),
            ).rowcount:
                return
            hint = index.semantic_offer(db, project, prompt, uid, stamp, owner.stream)
        else:
            row = db.execute(
                "SELECT folder,prompt FROM pool.incoming WHERE id=? AND prompt IS NOT NULL", (uid,)
            ).fetchone()
            if not row or index.sealed(row[0], True) != os.fsencode(folder):
                return
            prompt = index.sealed(row[1], True).decode()
            # Keep just the sealed origin until extraction, so a folder can
            # be excluded while its model call is in flight.
            db.execute("UPDATE pool.incoming SET prompt=NULL WHERE id=?", (uid,))
            answer = eligible(event.get("last_assistant_message"))
            if len(answer) > 300:
                answer = ""
            index.capture_v3(db, project, owner.stream, uid, stamp, prompt, answer)
            # The portable core emits index-only rows on POSIX. Promote only
            # that state, in this transaction, after sealing the screened input.
            body = index.sealed(json.dumps([prompt, answer], ensure_ascii=False).encode())
            db.execute("""UPDATE pool.windows_v3 SET payload=?,state='pending',
                          limited=CASE WHEN area='scratch' THEN limited ELSE 1 END
                          WHERE id=? AND state='index' AND payload IS NULL""", (body, uid))
            db.execute("""UPDATE pool.windows_v3 SET state='blocked',payload=NULL
                          WHERE state='pending' AND id=(SELECT parent FROM pool.windows_v3
                          WHERE id=? AND state='R')""", (uid,))
            db.execute("INSERT OR REPLACE INTO streams VALUES(?,0,?)",
                       (owner.stream, json.dumps({"id": uid, "scratch_at": stamp})))
        pending = db.execute(
            "SELECT 1 FROM pool.windows_v3 WHERE state='pending' AND next_try<=? LIMIT 1",
            (int(time.time()),),
        ).fetchone()
    if pending and enabled():
        subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", sys.argv[0], "worker"],
                         cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    if hint and enabled():
        return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": hint}}


def work(config):
    import fcntl
    import semantic_budget as budget
    import semantic_raw as raw
    import semantic_worker as worker
    from semantic_history import open_index

    # The hook's working directory and PATH can come from a different project.
    exe = Path(config["codex"])
    if not exe.is_file() or not os.access(exe, os.X_OK):
        raise ValueError("missing Codex")
    os.environ["PATH"] = config["path"]
    os.environ[RUNNING] = "1"
    with (ROOT / "worker.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with closing(open_index(POOL)) as db:
            while enabled():
                now = int(time.time())
                rows = db.execute("""SELECT id,project FROM pool.windows_v3
                    WHERE state='pending' AND next_try<=? ORDER BY stamp LIMIT 20""",
                    (now,)).fetchall()
                if not rows:
                    return
                if not worker.budget(db, now):
                    count, last = db.execute("""SELECT count(*), max(stamp)
                        FROM pool.usage_v4 WHERE stamp>?""", (now - 86400,)).fetchone()
                    if count >= 8:
                        return
                    while time.time() < last + 90 and enabled():
                        time.sleep(min(2, max(0, last + 90 - time.time())))
                    continue
                group = {uid for uid, project in rows if project == rows[0][1]}
                batch = next(raw.batches(db, selected=group), None)
                if not batch:
                    return
                selected = {uid for _, refs in batch for uid, _, _ in refs}
                try:
                    raw.drain(db, lambda data, prompt: extract(db, data, prompt, selected),
                              selected, (*worker.TERRA, "codex"))
                except budget.Deferred:
                    return


def extract(db, data, prompt, selected):
    import semantic_budget as budget
    import semantic_worker as worker

    def check():
        if not enabled() or len(json.dumps(data, ensure_ascii=False).encode()) > 42000:
            raise budget.Deferred()
        for uid in selected:
            if not db.execute("""SELECT 1 FROM pool.windows_v3 WHERE id=? AND state='pending'
                    AND NOT EXISTS (SELECT 1 FROM pool.windows_v3 WHERE parent=?
                    AND state IN ('D','F','R'))""", (uid, uid)).fetchone():
                raise budget.Deferred()

    def invoke():
        with db:
            db.execute("BEGIN IMMEDIATE")
            check()
            # Keep a process crash from sending the same batch again immediately.
            db.executemany("UPDATE pool.windows_v3 SET next_try=? WHERE id=?",
                           [(int(time.time()) + 420, uid) for uid in selected])
        return worker.invoke(data, prompt, model=budget.TERRA, isolated=True)

    check()
    result = budget.charged(BASE, budget.TERRA, "codex", invoke)
    # Keep this transaction through the core's apply_batch. A pause or
    # withdrawal during inference must also stop a late result.
    db.execute("BEGIN IMMEDIATE")
    check()
    return result


def main():
    global installation
    if RUNNING in os.environ or PAUSE.exists() or not OWNER.is_file():
        return
    private_dir(ROOT)
    private_dir(BASE)
    installation = read_private(OWNER)
    config = json.loads(installation)
    if (config["runtime"] != sys.argv[0] or config["python"] != sys.executable
            or config["version"] != 1):
        return
    # Bind the storage primitive once, before the shared modules import it.
    # This is a fresh isolated interpreter for the POSIX hook only.
    import semantic_index
    semantic_index.sealed = cipher(config["key_id"])
    if not enabled():
        return
    if sys.argv[1:] == ["worker"]:
        work(config)
    elif sys.argv[1:] == ["hook"]:
        return observe(json.loads(sys.stdin.buffer.read(2_000_000)))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        reply = main()
    except Exception as exc:
        # Hook failures must neither block the session nor print private input.
        reply = None
        try:
            private_dir(ROOT)
            from tempfile import NamedTemporaryFile
            with NamedTemporaryFile(dir=ROOT, delete=False) as f:
                f.write(type(exc).__name__.encode("ascii"))
            Path(f.name).replace(ROOT / "last-error")
        except (OSError, ValueError):
            pass
    if sys.argv[1:] == ["hook"]:
        print(json.dumps(reply or {}, ensure_ascii=False))
