"""Local, hook-only MCP transport, bundled into the reviewed experience program."""

import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from itertools import chain
from pathlib import Path


def service_destination(ev, home):
    loc = globals()["location"](ev["cwd"], Path(sys.argv[1]), home, globals())
    if not loc:
        return
    base = home / "engineering-experience"
    file = loc[1]
    if (
        file.parts[-3:] == ("unified", "dialogue", "checks.sqlite")
        and file.is_relative_to(base)
        and (
            file.parents[2] == base
            or globals()["is_trial"](loc)
            or globals()["desktop_run"](file.parents[2])
        )
        and file.is_file()
        and globals()["safe_file"](file)
    ):
        return file


def write_service_stage(path, value):
    # One exclusive write preserves the first delivery across duplicate events.
    try:
        with path.open("x", encoding="ascii") as out:
            out.write(str(value))
    except FileExistsError:
        pass


def read_service_stage(path, destination=None):
    # An interrupted or unidentifiable event leaves the sample incomplete.
    if not globals()["safe_file"](path):
        raise ValueError("unsafe timing event")
    with path.open(encoding="ascii") as raw:
        value = raw.read(85 if destination else 20)
    if destination:
        key, _, value = value.partition("\n")
        if key != destination:
            raise ValueError("different timing destination")
    if not value.isdecimal() or len(value) >= 20:
        raise ValueError("incomplete timing event")
    return int(value)


def clear_service_turn(folder):
    if not folder.is_symlink() and folder.resolve() == folder:
        for stage in folder.iterdir():
            if stage.name == "submit" or re.fullmatch(
                r"(?:stop|post)\.(?:[0-9a-f]{64}|unknown)", stage.name
            ):
                stage.unlink(missing_ok=True)
        if not any(folder.iterdir()):
            folder.rmdir()


def flush_service(file, current, key):
    # Retry a bounded number of finished turns in the same destination. This
    # covers a locked database or a collector that had not written entry_v13 yet.
    others = (folder for folder in current.parent.iterdir() if folder != current)
    stale = time.time() - 86400
    samples = []
    for folder in chain((current,), others):
        if not re.fullmatch(r"[0-9a-f]{64}", folder.name):
            continue
        try:
            if folder != current and folder.stat().st_mtime < stale:
                # No matching entry (e.g. a non-engineering chat), or an
                # interrupted event. Keep the missing count, never invent data.
                clear_service_turn(folder)
                continue
            stop_path = folder / ("stop." + key)
            if not stop_path.is_file():
                continue
            submit = read_service_stage(folder / "submit", key)
            stop = read_service_stage(stop_path)
            posts = [read_service_stage(p) for p in folder.glob("post.*")]
        except (OSError, ValueError):
            continue
        samples.append((folder, submit, sum(posts), stop, len(posts)))
        if len(samples) == 5:
            break
    if not samples:
        return
    flushed = []
    with (
        closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=0.05)) as db,
        db,
    ):
        for folder, submit, post, stop, tools in samples:
            db.execute(
                """INSERT OR IGNORE INTO service_v16
                SELECT turn,?,?,?,? FROM entry_v13 WHERE turn=?""",
                (submit, post, stop, tools, folder.name),
            )
            if db.execute(
                "SELECT 1 FROM service_v16 WHERE turn=?", (folder.name,)
            ).fetchone():
                flushed.append(folder)
    for folder in flushed:
        try:
            clear_service_turn(folder)
        except OSError:
            continue


def record_service(ev, start):
    # The staging files hold only digests and timings. A tool callback does
    # no scope lookup or database work, even when it arrives in another process.
    elapsed = round((time.perf_counter() - start) * 1000)
    digest = globals()["digest"]
    uid = digest(digest(ev["session_id"]), ev["turn_id"])
    home = Path(sys.argv[2])
    root = home / "engineering-experience/.service-v16-timing"
    folder = root / uid
    kind = ev["hook_event_name"]
    if kind == "PostToolUse":
        if not folder.is_dir() or folder.resolve() != folder:
            return
        tool = ev.get("tool_use_id")
        if not isinstance(tool, str) or not tool or tool == "${tool_use_id}":
            write_service_stage(folder / "post.unknown", "")
        else:
            write_service_stage(folder / ("post." + digest(tool)), elapsed)
        return
    file = service_destination(ev, home)
    if not file:
        return
    key = digest(str(file))
    if folder.resolve() != folder:
        return
    if kind == "UserPromptSubmit":
        folder.mkdir(parents=True, exist_ok=True)
        write_service_stage(folder / "submit", f"{key}\n{elapsed}")
    elif root.is_dir():
        try:
            read_service_stage(folder / "submit", key)
        except (OSError, ValueError):
            pass
        else:
            write_service_stage(folder / ("stop." + key), elapsed)
        flush_service(file, folder, key)


def invoke_local(params, process):
    ev = params["arguments"]
    kind = ev.get("hook_event_name")
    if (
        params.get("name") != "observe"
        or not ev.get("session_id")
        or ev["session_id"] != params.get("_meta", {}).get("threadId")
        or not ev.get("turn_id")
        or not ev.get("cwd")
        or kind not in ("UserPromptSubmit", "PostToolUse", "Stop")
        or (
            kind == "PostToolUse" and ev.get("tool_name") not in ("Bash", "apply_patch")
        )
    ):
        raise ValueError("unexpected event")
    start = time.perf_counter()
    data = process(ev) or {}
    if "digest" in globals() and 1798083000 <= time.time() < 1799292600:
        try:
            record_service(ev, start)
        except Exception:  # noqa: BLE001, S110 - aggregate timing must not suppress a successful hook
            pass
    return {"content": [{"type": "text", "text": json.dumps(data)}]}


def serve_hooks(process):
    # No listening socket, log, transcript cache, or model-facing tools.
    for line in sys.stdin.buffer:
        req = {}
        try:
            req = json.loads(line)
            if not isinstance(req, dict) or "id" not in req:
                continue
            method = req.get("method")
            if method == "initialize":
                result = {
                    "protocolVersion": req["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "local-experience", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": []}
            elif method == "tools/call":
                result = invoke_local(req["params"], process)
            elif method == "ping":
                result = {}
            else:
                raise ValueError("unknown method")
            reply = {"result": result}
        except Exception:  # noqa: BLE001 - isolate a failed event without logging its payload
            reply = {"error": {"code": -32603, "message": "local hook failed"}}
        print(json.dumps({"jsonrpc": "2.0", "id": req.get("id"), **reply}), flush=True)
