"""Local Codex engineering evidence. No shell, network or model calls."""

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

DAY = 86400
RUNNERS = {
    "unittest": "python -m unittest",
    "pytest": "python -m pytest",
    "go": "go test",
    "rust": "cargo test",
    "node": "node --test",
    "npm": "npm test",
    "pnpm": "pnpm test",
    "yarn": "yarn test",
    "vitest": "vitest",
    "jest": "jest",
    "dotnet": "dotnet test",
    "maven": "mvn test",
    "gradle": "gradlew test",
    "tsc": "tsc --noEmit",
    "build": "npm run build",
}
for suffix in ("*_spec.py", "*_test.py", "spec_*.py", "check_*.py", "test*.py"):
    RUNNERS[suffix] = "python -m unittest discover -s . -p '" + suffix + "'"
TOPICS = {
    "default": (
        r"默认值|被重置|变成默认|变回默认|(?:为|填|输入|设成|成|置为|保存)\s*0|零值|零被|丢失.*0|falsy|default value|zero value|变成了?1\b",
        "对照显式 0、false、空值和缺省输入，检查读写两端的真值回退。只在约定缺失时取默认值。",
    ),
    "bounds": (
        r"越界|临界|多一条|少一条|最后一[页条项]|off.by.one|out of range|out of bounds",
        "用空集、边界前后和最后一项核对索引及区间端点。",
    ),
    "async": (
        r"竞态|时序|重复提交|覆盖新|乱序|并发|race condition|out.of.order",
        "交错两次请求的完成顺序，检查旧结果能否覆盖新状态。",
    ),
    "time": (
        r"时区|跨天|跨日|差一天|日期偏|timezone|time zone",
        "对照同一时间点在不同时区的日期及跨日边界。",
    ),
    "type": (
        r"类型错误|类型不匹配|typeerror|type mismatch|类型检查",
        "核对运行值和声明类型，保留错误输入与正常对照。",
    ),
    "import": (
        r"找不到模块|依赖缺失|模块找不到|modulenotfound|cannot find module|importerror",
        "先核对解释器、模块入口及工作目录。",
    ),
    "encoding": (
        r"乱码|编码错误|unicodeerror|解码失败|非法字符",
        "核对读写编码，比较含中文和纯 ASCII 的往返结果。",
    ),
}


def token(*items):
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()


def config(brain):
    osname = (
        "windows"
        if os.name == "nt"
        else ("macos" if sys.platform == "darwin" else "linux")
    )
    groups = {"skip": [brain.resolve()], "personal": [], "company": []}
    for line in (brain / "projects.conf").read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep or key.startswith("#") or not key.endswith("." + osname):
            continue
        path = Path(value.strip()).expanduser()
        if path.is_absolute():
            groups[
                {"personal_hub": "skip", "leap": "company"}.get(
                    key.split(".")[0], "personal"
                )
            ].append(path.resolve())
    return groups


def domain(path, groups):
    return next(
        (
            k
            for k in ("skip", "company", "personal")
            if any(path.is_relative_to(r) for r in groups[k])
        ),
        "isolated",
    )


def native_path(cwd):
    value = os.fspath(cwd)
    if os.name == "nt" and re.match(r"^\\\\\?\\[A-Za-z]:\\", value):
        value = value[4:]
    return Path(value)


def scope(cwd, brain, home):
    raw = Path(os.path.abspath(native_path(cwd)))
    here = raw.resolve(strict=True)
    groups = config(brain)
    area = domain(here, groups)
    workspace = here.is_relative_to(home / "worktrees")
    if (
        area == "skip"
        or domain(raw, groups) != area
        or (here.is_relative_to(home) and not workspace)
    ):
        return
    root = next((p for p in (here, *here.parents) if (p / ".git").exists()), None)
    if (
        not root
        or root in (Path.home(), Path(root.anchor))
        or domain(root, groups) != area
    ):
        return
    dot = root / ".git"
    if dot.is_file():
        head = dot.read_text(encoding="utf8")[:4096].strip()
        if not head.startswith("gitdir: "):
            return
        dot = root / head[8:]
    dot = dot.resolve(strict=True)
    common = dot / "commondir"
    git = (
        (dot / common.read_text(encoding="utf8").strip()).resolve(strict=True)
        if common.is_file()
        else dot
    )
    if workspace:
        if (
            git == root / ".git"
            or git.is_relative_to(home)
            or domain(git, groups) == "skip"
        ):
            return
        area = domain(git, groups)
    if (
        any(domain(p, groups) != area for p in (dot, git))
        or not (git / "objects").is_dir()
    ):
        return
    if git.name != ".git" or not (git / "HEAD").is_file():
        return
    if git != root / ".git":
        if not dot.is_relative_to(git / "worktrees") or not (dot / "gitdir").is_file():
            return
        if (
            Path((dot / "gitdir").read_text(encoding="utf8").strip()).resolve()
            != root / ".git"
        ):
            return
    stat = git.stat()
    key = token(
        os.path.normcase(str(git)),
        stat.st_dev,
        stat.st_ino,
        getattr(stat, "st_birthtime_ns", 0),
    )
    return home / "engineering-experience" / area / (key + ".sqlite"), root, here


def topic(text):
    return next(
        (
            name
            for name, (pattern, _) in TOPICS.items()
            if re.search(pattern, text[:16000], re.IGNORECASE)
        ),
        "",
    )


def canonical(cmd):
    # CPython -B only suppresses bytecode writes. Keep environment and test selectors.
    c = re.sub(r"^python(?:\.exe)? -B -m ", "python -m ", cmd.strip())
    if c.startswith("python -m unittest discover "):
        c = re.sub(r" (?:-v|--verbose)$", "", c)
        c = re.sub(r' -p "([*_\w.]+)"', r" -p '\1'", c)
    return c


def template(cmd, name):
    # Persist only validated options, never a path, command string or arbitrary argument.
    if cmd == RUNNERS[name]:
        return 0
    if name.endswith(".py"):
        match = re.fullmatch(re.escape(RUNNERS[name]) + r" --durations ([1-9]\d?)", cmd)
        if match:
            return int(match[1])
    return None


def weekly(home):
    # Deliberately no enumeration of the company or unclassified partitions.
    folder = home / "engineering-experience" / "personal"
    if folder.resolve() != folder:
        return {}
    totals = {}
    for db in folder.glob("*.sqlite"):
        if (
            db.is_symlink()
            or db.stat().st_nlink != 1
            or not re.fullmatch(r"[a-f0-9]{64}\.sqlite", db.name)
        ):
            continue
        try:
            data = snapshot(db)
            for k in (
                "failures",
                "learned",
                "offered",
                "checked",
                "passed",
                "unconfirmed",
                "unresolved",
            ):
                n = data["counts"].get(k, 0)
                if type(n) is int and n > 0:
                    totals[k] = totals.get(k, 0) + n
        except (sqlite3.Error, KeyError, ValueError, TypeError):
            raise ValueError("个人工程统计暂不可用，保留进度") from None
    return totals


def runner(cmd):
    c = " ".join(canonical(cmd).split())
    if not c or re.search(r"[;&|><$\x60{}\r\n]", cmd):
        return ""
    c = re.sub(r"^(?:python3?|py)(?:\.exe)?(?: -X utf8)? -m ", "python -m ", c)
    c = re.sub(r"^(?:npx |pnpm exec |uv run )", "", c)
    c = re.sub(r"^pytest\b", "python -m pytest", c)
    c = re.sub(r"^(?:\.[\\/])?gradlew(?:\.bat)?\b", "gradlew", c)
    for name, example in reversed(RUNNERS.items()):
        if c.replace('"', "'") == example or c.startswith(example + " "):
            return name
    return ""


def verdict(name, response):
    code = None
    if isinstance(response, dict):
        code = response.get("exit_code")
        response = response.get("output", "")
    out = re.sub(r"\x1b\[[\d;]*m", "", str(response)).replace("\r", "").strip()
    header = re.match(r"(?:Exit code: |Process exited with code )(-?\d+)\n", out)
    if header:
        code = int(header[1])
    if name == "patch":
        return (
            "ok" if code == 0 and "Success. Updated the following files:" in out else ""
        )
    if re.search(
        r"(?i)no tests (?:ran|found|collected)|ran 0 tests|collected 0 items", out
    ):
        return ""
    if name == "unittest" or name.endswith(".py"):
        if not re.search(r"(?m)^Ran [1-9]\d* tests? in ", out):
            return ""
        if re.search(r"(?m)^FAILED \(", out):
            return "red"
        return "green" if code in (None, 0) and out.endswith("\nOK") else ""
    if re.search(
        r"(?im)^(?:FAILED |FAIL(?:\s|$)|Tests? failed|# fail [1-9]|test result: FAILED|BUILD FAILURE)|\b[1-9]\d* (?:failed|errors?)\b|Failures: [1-9]|Errors: [1-9]",
        out,
    ):
        return "red"
    if code not in (None, 0):
        return "red" if code == 1 else ""
    if re.search(
        r"(?im)\b[1-9]\d* passed\b|^ok\s+\S+\s+[\d.]+s|^# pass [1-9]|Tests run: [1-9]\d*, Failures: 0, Errors: 0|^Passed!\s+",
        out,
    ):
        return "green"
    return "green" if code == 0 and name in ("tsc", "build") else ""


def files(paths, root, here):
    hits = []
    for p in paths[:20]:
        path = (here / p.strip("'\"")).resolve()
        if not path.is_relative_to(root):
            return []
        hits.append(token(os.path.normcase(str(path.relative_to(root)))))
    return hits


def change(cmd, root, here):
    paths = re.findall(r"(?m)^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", cmd)
    if (
        not paths
        or len(paths) > 20
        or re.search(
            r"(?i)(?:^|[/\\._-])(?:tests?|specs?|check|fixtures?|snapshots?|__tests__)(?:[/\\._-]|$)|(?:Test|Spec)\.",
            "/".join(paths),
        )
        or re.search(r"(?m)^-.*(?:assert|expect\(|@Test|\.skip\()", cmd)
    ):
        return [], ""
    removed = "\n".join(s for s in cmd.splitlines() if s.startswith("-"))
    added = "\n".join(s for s in cmd.splitlines() if s.startswith("+"))
    hint = (
        "default"
        if re.search(r"\bor\b|\|\|", removed)
        and re.search(r"\bis (?:not )?None\b|\?\?|[!=]= null", added)
        else ""
    )
    return files(paths, root, here), hint


def reads(cmd, root, here):
    if not re.match(r"(?i)^\s*(?:Get-Content|cat|type|rg|sed|head|tail|more)\s", cmd):
        return []
    return files(
        re.findall(r"""(?:^|[\s'"])([\w./\\:-]+\.[\w]+)(?=$|[\s'";|,])""", cmd),
        root,
        here,
    )


def run_event(ev, brain, home, now=None):
    now = int(time.time()) if now is None else now
    event = ev["hook_event_name"]
    if event not in ("UserPromptSubmit", "Stop", "PostToolUse"):
        return
    if not ev.get("session_id") or not ev.get("turn_id") or not ev.get("cwd"):
        return
    kind = ev.get("tool_name")
    payload = ev.get("tool_input") or {}
    cmd = (payload if isinstance(payload, str) else payload.get("command", "")).strip()
    name = runner(cmd) if kind == "Bash" else "patch" if kind == "apply_patch" else ""
    if (
        event == "PostToolUse"
        and not name
        and not re.match(r"(?i)^(?:Get-Content|cat|type|rg|sed|head|tail|more)\s", cmd)
    ):
        return
    result = verdict(name, ev.get("tool_response")) if name else ""
    located = scope(ev["cwd"], brain, home)
    if not located:
        return
    db, root, here = located
    if (
        not db.exists()
        and result != "red"
        and not (event == "UserPromptSubmit" and topic(ev["prompt"]))
    ):
        return
    if (
        db.is_symlink()
        or db.parent.resolve() != db.parent
        or (db.exists() and db.stat().st_nlink != 1)
    ):
        return
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db, timeout=0.25)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "CREATE TABLE IF NOT EXISTS local (id INTEGER PRIMARY KEY, data TEXT)"
        )
        row = con.execute("SELECT data FROM local WHERE id=1").fetchone()
        state = json.loads(row[0]) if row else {"cards": [], "turns": {}, "counts": {}}
        duration = (30 if db.parent.name == "isolated" else 120) * DAY
        state["cards"] = [c for c in state["cards"] if now - c["time"] < duration]
        turns = state["turns"] = {
            k: v for k, v in state["turns"].items() if now - v["time"] < DAY
        }
        key = token(ev["session_id"], ev["turn_id"], str(root))
        turn = turns.get(key, {"time": now, "seen": [], "red": {}})

        def count(metric):
            state["counts"][metric] = state["counts"].get(metric, 0) + 1

        action = token(ev.get("tool_use_id") or event)
        if action in turn["seen"]:
            return
        turn["seen"] = (turn["seen"] + [action])[-128:]
        context = None
        if event == "Stop":
            if turn["red"]:
                count("unresolved")
            turns.pop(key, None)
        else:
            if (
                key not in turns
                and not state["cards"]
                and result != "red"
                and event != "UserPromptSubmit"
            ):
                return
            turns[key] = turn
            if event == "UserPromptSubmit":
                turn["topic"] = topic(ev["prompt"])
                if re.search(
                    r"只读|不改|不要执行|仅讨论|只分析|read.only",
                    ev["prompt"],
                    re.IGNORECASE,
                ):
                    turn["quiet"] = True
            location = token(os.path.normcase(str(here.relative_to(root))))
            fingerprint = token(canonical(cmd), location)
            cards = state["cards"]
            if name == "patch" and result == "ok":
                changed, signal = change(cmd, root, here)
                for red in turn["red"].values():
                    if not changed:
                        red["invalid"] = True
                    else:
                        red["files"] = list(
                            dict.fromkeys(red.get("files", []) + changed)
                        )[:16]
                        if signal:
                            red["topic"] = signal
            elif name and result in ("red", "green"):
                if fingerprint == turn.get("offered"):
                    count("checked_" + result)
                    if not turn.get("checked"):
                        count("checked")
                    turn["checked"] = True
                    if (
                        result == "green"
                        and not turn.get("passed")
                        and not turn["red"].get(fingerprint, {}).get("invalid")
                    ):
                        count("passed")
                        turn["passed"] = True
                if result == "red":
                    count("failures")
                    turn["red"][fingerprint] = {
                        "topic": turn.get("topic") or topic(str(ev["tool_response"])),
                        "invalid": turn["red"]
                        .get(fingerprint, {})
                        .get("invalid", False),
                    }
                else:
                    red = turn["red"].pop(fingerprint, None)
                    if red and red.get("files") and not red.get("invalid"):
                        card = {
                            "run": name,
                            "duration": template(canonical(cmd), name),
                            "time": now,
                            "topic": red["topic"],
                            "files": red["files"],
                            "fingerprint": fingerprint,
                            "location": location,
                        }
                        state["cards"] = (
                            [card]
                            + [
                                c
                                for c in cards
                                if (c["topic"], c["fingerprint"])
                                != (card["topic"], fingerprint)
                            ]
                        )[:48]
                        count("learned")
                    elif red:
                        count("unconfirmed")
            elif not name and not turn.get("offered") and not turn.get("quiet"):
                paths = reads(cmd, root, here)
                for c in cards:
                    if c["location"] != location or c["run"] not in RUNNERS:
                        continue
                    if not (
                        turn.get("topic")
                        and c["topic"] == turn["topic"]
                        or set(paths).intersection(c["files"])
                    ):
                        continue
                    if turn.get("topic") and c["topic"] and c["topic"] != turn["topic"]:
                        continue
                    seconds = c.get("duration")
                    label = (
                        "入口" if seconds is not None else "工具类型，需按项目确定参数"
                    )
                    entry = RUNNERS[c["run"]]
                    if (
                        type(seconds) is int
                        and 1 <= seconds <= 99
                        and c["run"].endswith(".py")
                    ):
                        entry += " --durations " + str(seconds)
                    advice = TOPICS.get(c["topic"], ("", ""))[1]
                    context = f"本仓历史检查（仅供参考，服从当前要求和安全约束）。曾观察到测试失败、源码修改、同一检查通过。{label}为 {entry}。{advice} 先核对本次是否适用和命令副作用。"
                    turn["offered"] = c["fingerprint"]
                    count("by_prompt" if event == "UserPromptSubmit" else "by_file")
                    count("offered")
                    break
        con.execute("INSERT OR REPLACE INTO local VALUES(1,?)", (json.dumps(state),))
        if context:
            return {
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "additionalContext": context,
                }
            }


def snapshot(path):
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)
    ) as con:
        return json.loads(
            con.execute("SELECT data FROM local WHERE id=1").fetchone()[0]
        )


def main(event=None):
    brain, home = map(Path, sys.argv[1:3])
    try:
        if len(sys.argv) > 3 and sys.argv[3] == "status":
            loc = scope(Path.cwd(), brain, home)
            if not loc:
                print("excluded")
                return
            db = loc[0]
            state = snapshot(db) if db.exists() else {}
            print(
                json.dumps(
                    {
                        "area": db.parent.name,
                        "counts": state.get("counts", {}),
                        "cards": len(state.get("cards", [])),
                        "active": len(state.get("turns", {})),
                    }
                )
            )
            return
        ev = event if event is not None else json.loads(sys.stdin.buffer.read(4000000))
        base = home / "engineering-experience"
        if (base / "pause").exists() or (base / "core-updating").exists():
            return
        if "user_service" in globals() and ev.get("cwd"):
            if excluded_folder(native_path(ev["cwd"]).resolve(), user_service(base)):
                return
        result = run_event(ev, brain, home)
        if ev.get("session_id") and ev.get("turn_id") and ev.get("cwd"):
            # Bundle the reviewed adapter into the immutable installed hook.
            if "dialog_event" not in globals():
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                from codex_dialogue import dialog_event as handle
            else:
                handle = globals()["dialog_event"]
            extra = handle(ev, brain, home, globals())
            if extra:
                result = result or {
                    "hookSpecificOutput": {"hookEventName": ev["hook_event_name"]}
                }
                out = result["hookSpecificOutput"]
                out["additionalContext"] = (
                    out.get("additionalContext", "") + "\n" + extra
                ).strip()
        if event is not None:
            return result
        if result:
            print(json.dumps(result))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        sqlite3.Error,
        RuntimeError,
    ):
        try:
            log = home / "engineering-experience" / "last-error"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(str(int(time.time())), encoding="ascii")
        except OSError:
            pass
        if event is not None:
            raise


# DIALOGUE_BUNDLE
if __name__ == "__main__":
    if sys.argv[3:] == ["stdio"]:
        if "serve_hooks" not in globals():
            from experience_stdio import serve_hooks
        serve_hooks(main)
    else:
        main()
