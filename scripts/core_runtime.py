"""Windows account-local orchestration for the shared core. No private checkout required."""

import json
import os
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = Path.home().resolve() / ".mybrain-core"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "scripts"))


def boot():
    if ROOT != Path.home().resolve() / "external-brain" or (ROOT / ".git").exists():
        raise RuntimeError("开发主仓由原安装器管理。")
    if Path(
        os.environ.get("CODEX_HOME", Path.home() / ".codex")
    ).resolve() != Path.home().resolve() / ".codex" or os.getenv("BRAIN_VECTOR_HOME"):
        raise RuntimeError("当前环境指向非默认用户目录，已停止。")
    import setup as s

    s.require(Path(s.__file__).resolve() == s.APP / "setup.py", "安装入口不匹配。")
    for p in (s.APP, s.ROOT, s.CX, s.BASE, s.SPACE, s.NOTES):
        s.safe(p)
    return s


def smoke():
    import brain_library
    import brain_manage
    import brain_sync_scheduler
    import brain_vectors
    import codex_dialogue
    import desktop_experience
    import install_codex_experience
    import knowledge_sync
    import numpy
    import open_profile
    import profile_dreaming
    import brain_maintenance
    import portable_observations
    import privacy_setup
    import profile_semantic
    import requests
    import semantic_budget
    import semantic_worker
    import sync_identity
    import zstandard

    s = boot()
    s.require(callable(brain_sync_scheduler.powershell), "通知组件不可用。")
    for module in (
        brain_manage,
        brain_sync_scheduler,
        codex_dialogue,
        knowledge_sync,
        sync_identity,
        open_profile,
        profile_dreaming,
        brain_maintenance,
        privacy_setup,
        semantic_worker,
        portable_observations,
        brain_vectors,
        semantic_budget,
    ):
        s.require(
            Path(module.__file__).resolve().parent == ROOT / "scripts",
            "底座加载了其他目录的程序。",
        )
    s.require(requests.__version__ and zstandard.__version__, "运行库版本不可用。")
    with closing(sqlite3.connect(":memory:")) as db:
        brain_library.core.init_schema(db)
    s.require(
        desktop_experience.BASE == profile_semantic.BASE == s.BASE, "身份路径不一致。"
    )
    s.require(
        numpy.dot([2], [3]) == 6 and len(install_codex_experience.bundle()) > 10000,
        "采集模块缺失。",
    )
    s.require(
        brain_library.NOTES == s.NOTES and brain_library.APP == s.APP,
        "资料路径不一致。",
    )
    return {"status": "ready", "tools": [x["name"] for x in brain_library.TOOLS]}


def settings(s, **values):
    with s.lock("changes.lock"):
        cfg = s.read(s.APP / "settings.json")
        cfg.update(values)
        s.atomic(s.APP / "settings.json", s.dump(cfg))


def root_add(s, directory):
    import brain_library

    folder = (
        s.SPACE
        if directory == s.SPACE
        else brain_library.checked_folder(str(directory))
    )
    s.require(
        not folder.is_relative_to(ROOT) and not ROOT.is_relative_to(folder),
        "请选择自己的项目。",
    )
    s.BASE.mkdir(exist_ok=True, parents=True)
    path = s.BASE / "workspaces.json"
    current = s.read(path)
    original = current.setdefault("personal", [])
    s.require(
        isinstance(original, list) and all(type(x) is str for x in original),
        "原工作区配置无法合并。",
    )
    if str(folder) not in original:
        original.append(str(folder))
        s.atomic(path, s.dump(current))


def learning(enable):
    s = boot()
    with s.lock("changes.lock"):
        state = s.installed()
        s.managed(state)
        s.require(not state.get("removed"), "已卸载。")
        s.BASE.mkdir(parents=True, exist_ok=True)
        marker = s.BASE / "local-learning.enabled"
        paused = s.BASE / "pause"
        if enable:
            if not state["learning"]:
                s.require(
                    not s.raw(paused) or s.raw(paused) == b"shared-core",
                    "已有外部暂停标记。",
                )
                s.require(
                    not paused.exists() or s.raw(paused) == b"shared-core",
                    "保留外部暂停标记。",
                )
                # Do not adopt an unrelated service or its history.
                s.require(
                    not (s.BASE / "desktop.json").exists()
                    or s.raw(marker) == b"1"
                    or state.get("owns_learning"),
                    "检测到其他采集器，请保留原安装。",
                )
            root_add(s, s.SPACE)
            s.tool("install_codex_experience.py", "install")
            try:
                s.tool("install_codex_experience.py", "status")
                import desktop_experience
                desktop_experience.enable_user(
                    s.BASE, first_install=not state.get("owns_learning") and not state["learning"]
                )
                s.atomic(marker, b"1")
                if s.raw(paused) == b"shared-core":
                    paused.unlink()
                state.update(learning=True, owns_learning=True)
                s.atomic(s.STATE, s.dump(state))
            except Exception:
                if not state["learning"]:
                    s.tool("install_codex_experience.py", "uninstall")
                raise
        elif state["learning"]:
            if s.raw(paused) is None:
                s.atomic(paused, b"shared-core")
            s.tool("install_codex_experience.py", "uninstall")
            state["learning"] = False
            s.atomic(s.STATE, s.dump(state))
    return {"learning": bool(enable)}


def status():
    s = boot()
    import brain_library
    import semantic_budget
    import sync_identity

    st = s.installed()
    remote = sync_identity.read_binding(s.BASE) if s.BASE.is_dir() else None
    report = s.read(s.APP / "progress.json")
    pulse = s.read(s.BASE / "desktop.json")
    return {
        "version": st["serial"],
        "digest": st["digest"],
        "learning": st["learning"],
        "recent": bool(
            time.time() - pulse.get("checked", 0) < 180 and not pulse.get("failed")
        ),
        "notes": brain_library.Library().refresh(),
        "sync": remote["kind"] if remote else "off",
        "privacy": (s.BASE / "privacy-runtime.json").is_file(),
        "budget": semantic_budget.report(s.BASE),
        "maintenance": report,
    }


def maintain(force=False):
    s = boot()
    import knowledge_sync
    import sync_identity

    with s.lock("maintenance.lock"):
        st = s.installed()
        if st.get("removed"):
            return {"removed": True}
        cfg = s.read(s.APP / "settings.json")
        now = int(time.time())
        out = s.read(s.APP / "progress.json")
        out["checked"] = now
        active = not (s.BASE / "pause").exists()
        if (
            active
            and not st.get("learning")
            and (s.BASE / "sync-identity.json").is_file()
        ):
            import experience_exchange as exchange
            import portable_observations as portable

            for k, job in (
                ("sync", lambda: exchange.cycle(s.BASE, exchange.POOL, "sync")),
                ("portable", lambda: portable.cycle(s.BASE)),
            ):
                try:
                    job()
                    out[k] = "ok"
                except (
                    LookupError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                    OSError,
                    ImportError,
                    subprocess.SubprocessError,
                    sqlite3.Error,
                    zipfile.BadZipFile,
                ) as exc:
                    out[k] = type(exc).__name__
        if cfg.get("notes") and active:
            try:
                s.require(
                    sync_identity.read_binding(s.BASE) is not None, "未绑定同步目标。"
                )
                out["notes"] = knowledge_sync.cycle(s.BASE, s.NOTES)
                out["notes_at"] = now
            except (
                LookupError,
                RuntimeError,
                TypeError,
                ValueError,
                OSError,
                ImportError,
                subprocess.SubprocessError,
                sqlite3.Error,
                zipfile.BadZipFile,
            ) as exc:
                out["notes"] = {"error": type(exc).__name__}
        else:
            out["notes"] = "off"
        if force or now - out.get("attempt", 0) >= 3600:
            out["attempt"] = now
            try:
                out["update"] = s.update()
                out["success"] = now
                out.pop("update_error", None)
            except (
                LookupError,
                RuntimeError,
                TypeError,
                ValueError,
                OSError,
                ImportError,
                subprocess.SubprocessError,
                sqlite3.Error,
                zipfile.BadZipFile,
            ) as exc:
                out["update"] = "retry"
                out["update_error"] = type(exc).__name__
        import experience_health as health

        problems = {}
        if st.get("learning") and active:
            out["learning"], problems = health.observe(s.BASE, now)
            if not (s.BASE / "sync-identity.json").exists():
                for key in ("sync", "portable"):
                    problems.pop(key, None)
                    out["learning"][key] = "local"
        else:
            out.pop("learning", None)
        if out.get("update_error"):
            problems["update"] = ("config", 86400)
        if isinstance(out.get("notes"), dict):
            status = out["notes"].get("status")
            if status in ("offline", "error"):
                problems["notes"] = ("sync", 10800)
            if (
                status == "conflict"
                or next(s.NOTES.rglob("*.sync-conflict-*.md"), None) is not None
            ):
                problems["notes"] = ("notes", 0)
        if active and not st.get("learning"):
            for key in ("sync", "portable"):
                if out.get(key) not in (None, "ok"):
                    problems[key] = ("sync", 10800)
        out["health"] = health.advance(
            out.get("health", {}), now, {}, problems, health.notify
        )
        s.atomic(s.APP / "progress.json", s.dump(out))
        return out


def remove():
    s = boot()
    state = s.installed()
    s.managed(state)
    if state.get("learning"):
        learning(False)
    with s.lock("maintenance.lock"), s.lock("changes.lock"):
        state = s.installed()
        items = s.managed(state)
        s.startup(False)
        state.update(removed=True, learning=False)
        s.atomic(s.STATE, s.dump(state))
        for path, content in items.items():
            if s.raw(path) == content:
                path.unlink()
        state.update(files={})
        s.atomic(s.STATE, s.dump(state))
        # Keep private preferences for a future reinstall. Removed state disables every job.
    return {"removed": True, "personal_data": "preserved"}


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "maintain":
        out = maintain("--now" in sys.argv[2:])
    elif action == "check":
        out = smoke()
    elif action == "status":
        out = status()
    elif action == "remove":
        out = remove()
    elif action in ("learn", "pause"):
        out = learning(action == "learn")
    elif action == "project":
        root_add(boot(), Path(sys.argv[2]))
        out = {"added": True}
    else:
        raise ValueError("unknown operation")
    print(json.dumps(out, ensure_ascii=False))
