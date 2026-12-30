"""Opt in to Codex learning on macOS and Linux. Run with python3 -I."""

import argparse
import hashlib
import io
import json
import os
import shlex
import shutil
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
sys.path[:0] = [str(SOURCE), str(SOURCE / "scripts")]

if sys.platform not in ("darwin", "linux") or sys.version_info < (3, 11):
    sys.exit("Codex 自动学习需要 macOS 或 Linux、Python 3.11+。Windows x64 请用安装包。")

import fcntl
import codex_dialogue as dialogue
import desktop_experience as desktop
import install_codex_experience as hooks
import learning_hook as host

MARK = "MyBrain Codex learning"
EVENTS = ("UserPromptSubmit", "Stop")
MODULES = (
    "codex_dialogue", "codex_experience", "desktop_experience", "experience_exchange",
    "observation_policy", "profile_capture", "profile_context", "profile_excerpt",
    "profile_recall", "semantic_budget", "semantic_history", "semantic_index",
    "semantic_privacy", "semantic_raw", "semantic_worker", "sync_identity", "user_profile",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def runtime():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py"), (SOURCE / "learning_hook.py").read_bytes())
        for module in MODULES:
            name = module + ".py"
            archive.writestr(zipfile.ZipInfo(name), (SOURCE / "scripts" / name).read_bytes())
    return data.getvalue()


def setup(previous):
    from cryptography.fernet import Fernet

    host.BASE.mkdir(exist_ok=True)
    host.private_dir(host.BASE)
    registry = host.ROOT / "projects.conf"
    if not previous:
        host.PAUSE.touch()
        if not registry.exists():
            hooks.atomic(registry, b"", None)
        if not host.KEY.exists():
            require(not host.POOL.exists(), "学习密钥缺失，请恢复原密钥。")
            hooks.atomic(host.KEY, Fernet.generate_key(), None)
    require(not host.read_private(registry), "独立安装的项目表应为空。")
    key_id = hashlib.sha256(host.read_private(host.KEY)).hexdigest()
    if previous:
        require(previous["key_id"] == key_id, "学习密钥已变化。")
        require(dialogue.user_service(host.BASE), "学习授权记录缺失，请恢复原设置。")
    host.cipher(key_id)
    desktop.enable_user(host.BASE, first_install=True)
    binary = shutil.which("codex")
    require(binary and Path(binary).is_absolute(), "请先安装 Codex CLI 并登录。")
    paths = [str(Path(binary).parent)]
    node = shutil.which("node")
    if node and Path(node).is_absolute():
        paths.append(str(Path(node).parent))
    paths.extend(("/usr/bin", "/bin", "/usr/sbin", "/sbin"))
    content = runtime()
    name = hashlib.sha256(content).hexdigest() + ".pyz"
    target = host.ROOT / name
    if not target.exists():
        hooks.atomic(target, content, None)
    require(host.read_private(target) == content, "学习程序校验失败。")
    return {"version": 1, "runtime": str(target), "python": sys.executable,
            "key_id": key_id, "codex": binary, "path": os.pathsep.join(paths)}


def definition(config):
    args = [config["python"], "-I", "-B", "-X", "utf8", config["runtime"], "hook"]
    return {"hooks": [{"type": "command", "command": shlex.join(args),
                       "statusMessage": MARK, "timeout": 4}]}


def verify(installed, expected):
    hooks.check(installed, expected)
    require(all(h["trustStatus"] == "trusted" for h in installed.values()),
            "请在 Codex 中核对这两条 MyBrain Hook 的信任状态。")


def register(previous, config):
    # Reuse Codex's own inventory, hash and trust check. Never accept a
    # similarly named hook without the exact command this account installed.
    hooks.MARK = MARK
    require(dialogue.safe_file(hooks.CONFIG) and dialogue.safe_file(hooks.SETTINGS),
            "请先检查 Codex 配置文件的链接。")
    original = hooks.CONFIG.read_bytes() if hooks.CONFIG.exists() else None
    doc = json.loads(original.decode("utf-8-sig")) if original is not None else {}
    groups = doc.setdefault("hooks", {})
    _, others = hooks.inventory()
    expected = {}
    for event in EVENTS:
        entries = groups.setdefault(event, [])
        found = [i for i, group in enumerate(entries)
                 if any(h.get("statusMessage") == MARK for h in group["hooks"])]
        require(len(found) <= 1, "已有重名 Hook。")
        if found:
            index = found[0]
            require(previous and entries[index] == definition(previous),
                    "Hook 已被他人修改，请核对。")
            if config is None:
                require(index == len(entries) - 1, "移除会影响后续 Hook 的编号，请先核对顺序。")
                entries.pop()
            else:
                entries[index] = definition(config)
        elif config:
            entries.append(definition(config))
        if config:
            expected[event[0].lower() + event[1:]] = definition(config)
    updated = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
    if original != updated:
        hooks.atomic(hooks.CONFIG, updated, original)
    try:
        if config:
            target = Path(config["runtime"])
            hooks.inventory((expected, updated, target, target.stem))
        installed, retained = hooks.inventory()
        verify(installed, expected)
        require(retained == others, "其他 Hook 状态有变化，请检查 Codex 配置。")
    except Exception:
        if original is not None:
            hooks.atomic(hooks.CONFIG, original, updated)
        elif hooks.CONFIG.read_bytes() == updated:
            hooks.CONFIG.unlink()
        raise


def discard_pending(folder=None, key_id=None):
    if not host.POOL.exists():
        return
    require(dialogue.safe_file(host.POOL), "请核对学习库。")
    with closing(sqlite3.connect(host.POOL)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='incoming'").fetchone():
            return
        if folder is None:
            db.execute("DELETE FROM incoming")
            db.execute("UPDATE windows_v3 SET state='blocked',payload=NULL WHERE state='pending'")
            return
        unseal = host.cipher(key_id)
        ids = [(uid,) for uid, source in db.execute("SELECT id,folder FROM incoming")
               if Path(os.fsdecode(unseal(source, True))).is_relative_to(folder)]
        db.executemany("DELETE FROM incoming WHERE id=?", ids)
        db.executemany("""UPDATE windows_v3 SET state='blocked',payload=NULL
                          WHERE id=? AND state='pending'""", ids)


def pause():
    host.PAUSE.touch()
    discard_pending()


def status(config):
    if not config:
        return {"installed": False, "enabled": False}
    hooks.MARK = MARK
    target = Path(config["runtime"])
    require(target.parent == host.ROOT and
            hashlib.sha256(host.read_private(target)).hexdigest() == target.stem,
            "学习程序校验失败，请检查安装。")
    host.cipher(config["key_id"])
    policy = dialogue.user_service(host.BASE)
    require(policy, "学习授权记录缺失。")
    require(Path(config["python"]).is_file() and Path(config["codex"]).is_file(),
            "找不到安装时的 Python 或 Codex，请重新运行 enable。")
    installed, _ = hooks.inventory()
    verify(installed, {event[0].lower() + event[1:]: definition(config) for event in EVENTS})
    result = {"installed": True, "enabled": not host.PAUSE.exists(),
              "hooks": {key: h["trustStatus"] for key, h in installed.items()},
              "excluded": len(policy["exclude"]),
              "learned": 0, "pending": 0, "offered": 0, "last_batch": None}
    if host.POOL.is_file() and dialogue.safe_file(host.POOL):
        with closing(sqlite3.connect(host.POOL.as_uri() + "?mode=ro", uri=True)) as db:
            result["learned"] = db.execute("""SELECT count(*) FROM windows_v3 w
                WHERE state IN ('D','F') AND NOT EXISTS(SELECT 1 FROM windows_v3 n
                WHERE n.parent=w.id AND n.state IN ('D','F','R'))""").fetchone()[0]
            result["pending"] = db.execute(
                "SELECT count(*) FROM windows_v3 WHERE state='pending'").fetchone()[0]
            result["offered"] = db.execute(
                "SELECT count(*) FROM quality_v6 WHERE offers>0").fetchone()[0]
            latest = db.execute("SELECT status FROM usage_v4 ORDER BY stamp DESC LIMIT 1").fetchone()
            result["last_batch"] = latest[0] if latest else None
    error = host.ROOT / "last-error"
    if error.is_file():
        result["last_error"] = host.read_private(error).decode("ascii")
    return result


def manage(action, folder):
    require(host.HOME_DIR == hooks.HOME and host.HOME_DIR.is_absolute(),
            "请用没有符号链接的 Codex 主目录。")
    if action == "enable":
        require(not (hooks.HOME / "engineering-experience").exists()
                and not (Path.home() / "external-brain").exists(),
                "检测到另一套外脑，请沿用已有安装。")
        hooks.HOME.mkdir(exist_ok=True)
        host.ROOT.mkdir(exist_ok=True)
    if action in ("status", "uninstall") and not host.ROOT.exists():
        return status(None)
    host.private_dir(host.ROOT)
    with (host.ROOT / "settings.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = host.read_private(host.OWNER) if host.OWNER.exists() else None
        config = json.loads(prior) if prior else None
        if action == "status":
            return status(config)
        if action == "enable":
            new = setup(config)
            register(config, new)
            hooks.atomic(host.OWNER, json.dumps(new).encode(), prior)
            if not config:
                host.PAUSE.unlink()
            config = new
        elif action == "uninstall":
            if config:
                pause()
                register(config, None)
                host.OWNER.unlink()
            return status(None)
        else:
            require(config, "请先运行 enable。")
            if action == "pause":
                pause()
                return {"installed": True, "enabled": False}
            if action == "resume":
                status(config)
                host.PAUSE.unlink(missing_ok=True)
            else:
                require(folder.is_absolute() and folder.is_dir() and folder.resolve() == folder,
                        "请指定已存在、没有符号链接的绝对目录。")
                if action == "exclude":
                    paused = host.PAUSE.exists()
                    host.PAUSE.touch()
                    discard_pending(folder, config["key_id"])
                    desktop.exclude_folder(host.BASE, folder)
                    if not paused:
                        host.PAUSE.unlink()
                else:
                    desktop.exclude_folder(host.BASE, folder, resume=True)
        return status(config)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("enable", "status", "pause", "resume", "uninstall"):
        actions.add_parser(name)
    for name in ("exclude", "include"):
        actions.add_parser(name).add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        result = manage(args.action, getattr(args, "folder", None))
    except (ValueError, RuntimeError) as exc:
        sys.exit(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
