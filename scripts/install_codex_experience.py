"""Install or verify only the user's reviewed, content-addressed experience hooks."""

import argparse
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from pathlib import Path

MARK = "Local engineering experience"
EVENTS = ("UserPromptSubmit", "PostToolUse", "Stop")
HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
CONFIG = HOME / "hooks.json"
SOURCE = Path(__file__).with_name("codex_experience.py").resolve()


SERVER = "local_experience_" + hashlib.sha256(str(HOME).encode()).hexdigest()[:12]
SETTINGS = HOME / "config.toml"
MY_BRAIN = "my_brain"


def _regular_file(path):
    try:
        return path.is_file() and path.resolve() == path and path.stat().st_nlink == 1
    except OSError:
        return False


def standalone_brain_config():
    """Return the owned standalone library command, or leave another install alone."""
    user = Path.home().resolve()
    if HOME != user / ".codex":
        return None
    app = user / ".mybrain-core"
    root = user / "external-brain"
    state_path = app / "installed.json"
    channel_path = app / "channel.json"
    script = root / "scripts" / "brain_library.py"
    binary = app / "python" / "python.exe"
    if (
        not app.is_dir()
        or app.resolve() != app
        or not root.is_dir()
        or root.resolve() != root
        or (root / ".git").exists()
        or not _regular_file(state_path)
        or not _regular_file(channel_path)
        or not _regular_file(script)
        or not _regular_file(binary)
    ):
        return None
    try:
        state = json.loads(state_path.read_text("utf-8-sig"))
        channel = json.loads(channel_path.read_text("utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        return None
    if (
        not isinstance(state, dict)
        or not isinstance(channel, dict)
        or state.get("schema") != "mybrain/core-v2"
        or state.get("home") != str(user)
        or state.get("removed")
        or not channel.get("key")
        or state.get("publisher") != channel.get("key")
        or not isinstance(state.get("files"), dict)
        or "external-brain/scripts/brain_library.py" not in state["files"]
    ):
        return None
    expected = {
        "command": str(binary),
        "args": [
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(script),
            "serve",
        ],
    }
    if (HOME / "engineering-experience" / "core-updating").exists():
        return expected
    try:
        if hashlib.sha256(script.read_bytes()).hexdigest() != state["files"][
            "external-brain/scripts/brain_library.py"
        ]:
            return None
    except (OSError, TypeError):
        return None
    return expected


def server_config(name=SERVER):
    if not SETTINGS.exists():
        return None
    settings = tomllib.loads(SETTINGS.read_text("utf-8-sig"))
    return settings.get("mcp_servers", {}).get(name)


def hook_fields(ev):
    fields = ["session_id", "turn_id", "cwd", "hook_event_name"]
    if ev == "UserPromptSubmit":
        fields.append("prompt")
    if ev == "PostToolUse":
        fields.extend(["tool_name", "tool_input", "tool_response", "tool_use_id"])
    return {key: "${" + key + "}" for key in fields}


def inventory(expected=None, *, update=None, updates=None):
    exe = shutil.which("codex")
    if os.name == "nt" and not exe:
        root = Path(os.environ["LOCALAPPDATA"]) / "OpenAI/Codex/bin"
        exe = max(root.rglob("codex.exe"), key=lambda p: p.stat().st_mtime, default=None)
    if not exe:
        raise RuntimeError("Codex executable not found")
    proc = subprocess.Popen(
        [exe, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    replies = queue.Queue()

    def read():
        for raw in proc.stdout:
            try:
                replies.put(json.loads(raw))
            except ValueError:
                pass

    threading.Thread(target=read, daemon=True).start()
    seq = 0

    def rpc(method, params):
        nonlocal seq
        seq += 1
        proc.stdin.write(
            (
                json.dumps({"method": method, "id": seq, "params": params}) + "\n"
            ).encode()
        )
        proc.stdin.flush()
        while True:
            msg = replies.get(timeout=25)
            if msg.get("id") == seq:
                if "error" in msg:
                    raise RuntimeError(method + " failed")
                return msg["result"]

    try:
        rpc(
            "initialize",
            {
                "clientInfo": {"name": "local_experience", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        if update is not None:
            updates = [(SERVER, *update)]
        if updates:
            for name, old, _new in updates:
                if server_config(name) != old:
                    raise RuntimeError("concurrent server edit")
            rpc(
                "config/batchWrite",
                {
                    "edits": [
                        {
                            "keyPath": "mcp_servers." + name,
                            "value": new,
                            "mergeStrategy": "replace",
                        }
                        for name, _old, new in updates
                    ]
                },
            )
            for name, _old, new in updates:
                if server_config(name) != new:
                    raise RuntimeError("local server write failed")
            return
        groups = rpc("hooks/list", {"cwds": [str(SOURCE.parents[1])]})["data"]
        ours = {}
        others = {}
        for group in groups:
            for h in group["hooks"]:
                if h.get("statusMessage") != MARK or h["source"] != "user":
                    others[h["key"]] = (
                        h["currentHash"],
                        h["enabled"],
                        h["trustStatus"],
                    )
                    continue
                event = h["eventName"]
                if Path(h["sourcePath"]).resolve() != CONFIG or event in ours:
                    raise ValueError("unexpected hook ownership")
                ours[event] = h
        if expected:
            definitions, raw, target, digest = expected
            check(ours, definitions)
            edits = []
            for h in ours.values():
                if h["trustStatus"] == "trusted" and os.name != "nt":
                    continue
                if (
                    CONFIG.read_bytes() != raw
                    or hashlib.sha256(target.read_bytes()).hexdigest() != digest
                ):
                    raise RuntimeError("concurrent edit")
                hashes = h["currentHash"].split("/")
                trust = {"trusted_hash": hashes[0]}
                if len(hashes) == 2:
                    trust["trusted_content_hash"] = hashes[1]
                # Windows Desktop and CLI can serialize the same user hook path differently.
                keys = {h["key"]}
                if os.name == "nt":
                    import tomllib

                    keys.update(
                        (h["key"].replace("\\", "/"), h["key"].replace("/", "\\"))
                    )
                    settings = tomllib.loads(
                        (HOME / "config.toml").read_text(encoding="utf-8-sig")
                    )
                    states = settings.get("hooks", {}).get("state", {})
                    if any(states.get(k, {}).get("enabled") is False for k in keys):
                        raise RuntimeError("disabled user hook")
                    keys = {
                        k
                        for k in keys
                        if not all(
                            states.get(k, {}).get(a) == v for a, v in trust.items()
                        )
                    }
                for key in sorted(keys):
                    edits.append(
                        {
                            "keyPath": "hooks.state." + json.dumps(key, ensure_ascii=False),
                            "value": trust,
                            "mergeStrategy": "upsert",
                        }
                    )
            if edits:
                rpc("config/batchWrite", {"edits": edits})
        return ours, others
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def check(ours, defs):
    if set(ours) != set(defs):
        raise RuntimeError("unexpected events " + str(list(ours)))
    for k, h in ours.items():
        spec = defs[k]["hooks"][0]
        if spec["type"] == "mcp_tool":
            match = (
                h.get("handlerType") == "mcpTool"
                and h.get("server") == SERVER
                and h.get("tool") == "observe"
            )
        else:
            match = (
                h.get("command")
                == spec["commandWindows" if os.name == "nt" else "command"]
            )
        if (
            not match
            or h["matcher"] != defs[k].get("matcher")
            or not h["enabled"]
            or h["isManaged"]
        ):
            raise RuntimeError("different or disabled hook " + k)


def atomic(path, content, prior):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(content)
    tmp = Path(out.name)
    try:
        if (path.read_bytes() if path.exists() else None) != prior:
            raise RuntimeError("concurrent change")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def windows_entry(paths):
    """One native executable token works in both PowerShell and cmd."""
    import re

    exe, *args = paths
    safe = r"[A-Za-z]:[\\/][A-Za-z0-9_.\\/-]+"
    if not re.fullmatch(safe, exe) and os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(exe, buf, len(buf))
        if 0 < size < len(buf) and Path(buf.value).samefile(exe):
            exe = buf.value
    if not re.fullmatch(r"[A-Za-z]:[\\/][A-Za-z0-9_.~\\/-]+", exe) or any(
        re.search(r'[%!"$\x60\r\n]', arg) for arg in args
    ):
        raise ValueError("unsafe native hook path")
    return exe + " -I -S -X utf8 " + " ".join('"' + arg + '"' for arg in args)


def bundle():
    source = SOURCE.read_bytes()
    marker = b"# DIALOGUE_BUNDLE"
    if source.count(marker) != 1:
        raise RuntimeError("missing dialogue adapter slot")
    pins = {
        name: hashlib.sha256(SOURCE.with_name(name).read_bytes()).hexdigest()
        for name in (
            "semantic_index.py",
            "observation_policy.py",
            "semantic_neighbors.py",
            "semantic_budget.py",
            "brain_vectors.py",
            "brain_projection.py",
        )
    }
    content = source.replace(
        marker,
        ("_VECTOR_PIN = " + repr(pins) + "\n").encode()
        + SOURCE.with_name("observation_policy.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("semantic_index.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("semantic_budget.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("profile_recall.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("profile_context.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("codex_dialogue.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("profile_excerpt.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("profile_capture.py").read_bytes()
        + b"\n"
        + SOURCE.with_name("experience_stdio.py").read_bytes(),
    )
    return content


def manage(action, shell=False):
    stdio = os.name == "nt" and not shell and action != "uninstall"
    content = bundle()
    digest = hashlib.sha256(content).hexdigest()
    target = HOME / "hooks" / ("experience-" + digest + ".py")
    paths = [
        str(sys.executable),
        target.as_posix(),
        SOURCE.parents[1].as_posix(),
        HOME.as_posix(),
    ]
    if any(any(c in p for c in '"$\x60\n\r') for p in paths):
        raise ValueError("unsafe install path")
    old = server_config()
    new = (
        {
            "command": paths[0],
            "args": ["-I", "-S", "-B", "-X", "utf8", *paths[1:], "stdio"],
        }
        if stdio
        else None
    )
    if old is not None:
        args = old.get("args", [])
        if (
            set(old) != {"command", "args"}
            or old["command"] != paths[0]
            or len(args) != 9
            or args[:5] != ["-I", "-S", "-B", "-X", "utf8"]
            or args[6:] != [*paths[2:], "stdio"]
            or Path(args[5]).parent != target.parent
            or not Path(args[5]).name.startswith("experience-")
        ):
            raise RuntimeError("unexpected server configuration")
    brain = standalone_brain_config()
    brain_old = server_config(MY_BRAIN) if brain is not None else None
    brain_new = brain_old
    if brain is not None:
        if brain_old is None:
            brain_new = brain if action != "uninstall" else None
        elif brain_old != brain:
            raise RuntimeError("my_brain server configuration is not owned")
        elif action == "uninstall":
            brain_new = None
    cmd = '"{}" -I -S -X utf8 "{}" "{}" "{}"'.format(*paths)
    orig = CONFIG.read_bytes() if CONFIG.exists() else None
    conf = json.loads(orig.decode("utf-8-sig")) if orig else {"hooks": {}}
    _before, retained = inventory()
    defs = {}
    for ev in EVENTS:
        entries = conf["hooks"].setdefault(ev, [])
        indexes = [
            i
            for i, g in enumerate(entries)
            if any(h.get("statusMessage") == MARK for h in g["hooks"])
        ]
        if len(indexes) > 1 or (indexes and len(entries[indexes[0]]["hooks"]) != 1):
            raise RuntimeError("ambiguous installation")
        if action == "uninstall":
            if indexes:
                if indexes[0] != len(entries) - 1:
                    raise RuntimeError("would renumber other hooks")
                entries.pop()
            continue
        handler = {"statusMessage": MARK, "timeout": 4}
        if stdio:
            handler.update(
                type="mcp_tool", server=SERVER, tool="observe", input=hook_fields(ev)
            )
        else:
            handler.update(
                type="command",
                command=cmd,
                commandWindows=windows_entry(paths) if os.name == "nt" else cmd,
            )
        group = {"hooks": [handler]}
        if ev == "PostToolUse":
            group["matcher"] = "^(Bash|apply_patch)$"
        defs[ev[0].lower() + ev[1:]] = group
        if indexes:
            entries[indexes[0]] = group
        else:
            entries.append(group)
    updated = (json.dumps(conf, ensure_ascii=False, indent=2) + "\n").encode()
    if action == "install":
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            atomic(target, content, None)
    if defs and (target.is_symlink() or target.read_bytes() != content):
        raise RuntimeError("installation differs")
    if action == "status" and (
        not orig
        or old != new
        or (brain is not None and brain_old != brain_new)
        or json.loads(orig.decode("utf-8-sig")) != conf
    ):
        raise RuntimeError("transport or hook definition differs")
    changed = action != "status" and updated != orig
    if changed:
        if orig:
            backup = (
                HOME
                / "hooks"
                / ("before-experience-" + hashlib.sha256(orig).hexdigest() + ".json")
            )
            if not backup.exists():
                atomic(backup, orig, None)
        atomic(CONFIG, updated, orig)
    try:
        changes = [(SERVER, old, new)]
        if brain is not None and brain_old != brain_new:
            changes.append((MY_BRAIN, brain_old, brain_new))
        if any(before != after for _name, before, after in changes):
            inventory(updates=changes)
        if action == "install":
            inventory((defs, updated, target, digest))
        ours, others = inventory()
        check(ours, defs)
        if (
            server_config() != new
            or (brain is not None and server_config(MY_BRAIN) != brain_new)
            or retained != others
            or any(h["trustStatus"] != "trusted" for h in ours.values())
        ):
            raise RuntimeError("check other hook states or trust")
    except Exception:
        if changed and orig is not None:
            atomic(CONFIG, orig, updated)
        elif changed and CONFIG.read_bytes() == updated:
            CONFIG.unlink()
        for name, before, after in reversed(changes):
            if before != after and server_config(name) == after:
                inventory(update=(after, before) if name == SERVER else None,
                          updates=None if name == SERVER else [(name, after, before)])
        raise
    print(
        json.dumps(
            {
                "action": action,
                "changed": changed or old != new or brain_old != brain_new,
                "user_library": bool(brain_new),
                "transport": "stdio" if stdio else "command",
                "sha256": digest,
                "unchanged_others": len(others),
                "enabled": {k: h["trustStatus"] for k, h in ours.items()},
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "uninstall", "status"])
    parser.add_argument(
        "--shell", action="store_true", help="use the legacy command transport"
    )
    args = parser.parse_args()
    manage(args.action, args.shell)
