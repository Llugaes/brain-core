#!/usr/bin/env python3
"""Read one Markdown notebook from the command line or a local stdio MCP client."""

import argparse
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile

try:
    import sqlite3
except ImportError:
    sys.exit("请使用带 SQLite 和 FTS5 的 Python 3.10 或更新版本。")

ENTRY = Path(__file__).resolve()
sys.dont_write_bytecode = True
sys.path.insert(0, str(ENTRY.parent / "scripts"))
import brain_library as brain


def inside(path, root):
    # APFS can treat different spellings as the same directory even when
    # pathlib's POSIX comparison does not. Also check existing ancestors by ID.
    if path.is_relative_to(root):
        return True
    if not root.is_dir():
        return False
    identity = root.stat()
    return any(
        parent.is_dir() and os.path.samestat(identity, parent.stat())
        for parent in (path, *path.parents)
    )


def notebook(path, create):
    if path != brain.NOTES:
        brain.checked_folder(path)
    elif not brain.normal(Path.home(), True) or Path.home() != brain.HOME:
        raise ValueError("主目录使用了链接，请用 --notes 指定独立的本机目录。")
    if inside(path, ENTRY.parent) or inside(ENTRY.parent, path):
        raise ValueError("请把笔记和程序放在不同的目录。")
    if inside(brain.HOME, path) or inside(path, brain.HOME / "external-brain"):
        raise ValueError("请选择独立的笔记目录。")
    if path != brain.NOTES:
        return path
    for folder in (brain.SPACE, brain.NOTES):
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
        if not brain.normal(folder, True) or folder.resolve() != folder:
            raise ValueError("请先运行 mybrain.py init，并确认笔记目录没有使用链接。")
    return path


class Notebook(brain.Library):
    def __init__(self, notes, settings):
        super().__init__()
        self.identity = notes.stat()
        # The shared reader uses process-wide paths. Each CLI/stdio process owns
        # one notebook and an empty reference binding, never the desktop account's.
        brain.SPACE = notes.parent
        brain.NOTES = notes
        brain.APP = settings
        brain.SOURCE = settings / "library.txt"
        brain.SOURCE.touch(exist_ok=False)

    def refresh(self):
        # A long-running client must not follow a moved or replaced notebook.
        if brain.NOTES.resolve() != brain.NOTES or not os.path.samestat(
            self.identity, brain.NOTES.stat()
        ):
            raise ValueError("笔记目录已更换，请重新连接。")
        return super().refresh()


def config(notes):
    args = ["-I", "-S", "-B", "-X", "utf8", str(ENTRY)]
    if notes != brain.NOTES:
        args.extend(["--notes", str(notes)])
    args.append("serve")
    server = {"command": sys.executable, "args": args}
    return {"mcpServers": {"mybrain_notes": server}}


# The desktop decision option reads learned preferences. Only expose arguments
# belonging to the selected notebook, both in discovery and at dispatch.
FIELDS = {"memory_packet": ("query",), "memory_read": ("path", "line"), "memory_status": ()}
TOOLS = []
for tool in brain.TOOLS:
    name = tool["name"]
    if name in FIELDS:
        spec = deepcopy(tool)
        schema = spec["inputSchema"]
        schema["properties"] = {key: schema["properties"][key] for key in FIELDS[name]}
        if name == "memory_status":
            spec["description"] = "查看当前笔记目录的收录和跳过数量。"
        TOOLS.append(spec)


def error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def reply(msg, lib):
    if (
        not isinstance(msg, dict)
        or msg.get("jsonrpc") != "2.0"
        or not isinstance(msg.get("method"), str)
    ):
        return error(None, -32600, "Invalid request")
    if "id" not in msg:
        return None
    params = msg.get("params", {})
    if not isinstance(params, dict):
        return error(msg["id"], -32602, "Invalid params")
    if msg["method"] == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        if (
            not isinstance(name, str)
            or name not in FIELDS
            or not isinstance(args, dict)
            or not set(args).issubset(FIELDS[name])
        ):
            return error(msg["id"], -32602, "Invalid tool or arguments")
    answer = brain.reply(msg, lib)
    if msg["method"] == "initialize":
        info = answer["result"]
        info["serverInfo"]["name"] = "mybrain_notes"
        if info["protocolVersion"] not in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            info["protocolVersion"] = "2025-11-25"
    elif msg["method"] == "tools/list":
        answer["result"]["tools"] = TOOLS
    return answer


def serve(lib):
    for line in sys.stdin.buffer:
        try:
            answer = reply(json.loads(line.decode("utf8")), lib)
        except (ValueError, RecursionError):
            answer = error(None, -32700, "Parse error")
        if answer is not None:
            print(json.dumps(answer, separators=(",", ":")), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notes", type=Path, default=brain.NOTES, help="已有笔记目录的绝对路径")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="创建默认笔记目录")
    commands.add_parser("status", help="查看收录数量")
    search = commands.add_parser("search", help="按关键词查找笔记")
    search.add_argument("query", nargs="+")
    read = commands.add_parser("read", help="按检索结果中的 path 和行号回读")
    read.add_argument("path")
    read.add_argument("--line", type=int, default=1)
    commands.add_parser("config", help="输出本机 MCP 配置")
    commands.add_parser("serve", help="运行只读 stdio MCP 服务")
    args = parser.parse_args()

    with closing(sqlite3.connect(":memory:")) as conn:
        brain.core.ensure_fts5(conn)
    notes = notebook(args.notes, args.action == "init")
    if args.action == "init":
        return {"directory": str(notes)}
    if args.action == "config":
        return config(notes)

    with tempfile.TemporaryDirectory(prefix="mybrain-") as folder:
        lib = Notebook(notes, Path(folder))
        if args.action == "status":
            return lib.refresh()
        if args.action == "search":
            return lib.packet(" ".join(args.query))
        if args.action == "read":
            return lib.read(args.path, args.line)
        serve(lib)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    sys.stderr.reconfigure(encoding="utf8")
    try:
        result = main()
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except sqlite3.Error:
        sys.exit("无法建立内存索引，请检查 Python 的 SQLite 是否支持 FTS5。")
    except (ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
    except OSError:
        sys.exit("无法访问笔记或临时目录，请检查路径和权限。")
