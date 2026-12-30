"""Local interactive controls. Changing a reference never edits its files."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain_library import APP, NOTES, SOURCE, SPACE, Library, checked_folder, normal


def bind(value):
    if (
        not normal(APP, True)
        or not normal(SOURCE)
        or not normal(SPACE, True)
        or not normal(NOTES, True)
    ):
        raise ValueError("请先安装外脑。")
    new = str(checked_folder(value)) if value else ""
    old = SOURCE.read_bytes()
    with tempfile.NamedTemporaryFile(dir=APP, delete=False) as f:
        f.write(new.encode("utf8"))
        staged = Path(f.name)
    try:
        if not normal(SOURCE) or SOURCE.read_bytes() != old:
            raise ValueError("设置已改变，请重新选择。")
        staged.replace(SOURCE)
    finally:
        if staged.exists():
            staged.unlink()


def status():
    stats = Library().refresh()
    print(f"\n  我的笔记  {stats['notes']} 篇")
    if stats["library"] == "connected":
        print(f"  只读参考  {stats['reference']} 篇    {SOURCE.read_text('utf8')}")
    elif stats["library"] == "off":
        print("  只读参考  未连接")
    else:
        print("  只读参考  无法访问，请检查目录或重新连接。")
    if stats["unreadable"] or stats["oversize"]:
        print(
            f"  无法读取 {stats['unreadable']} 项，超过 2 MiB {stats['oversize']} 篇。"
        )
    return stats


def print_status():
    import core_runtime as r
    import sync_identity

    s = r.boot()
    status()
    state = s.installed()
    binding = sync_identity.read_binding(s.BASE) if s.BASE.is_dir() else None
    cfg = s.read(APP / "settings.json")
    rec = s.read(APP / "progress.json")
    last = s.read(s.BASE / "desktop.json")
    import time

    pulse = (
        "最近运行正常"
        if time.time() - last.get("checked", 0) < 180 and not last.get("failed")
        else "等待启动或需要检查"
    )
    print("  自动学习  " + (pulse if state["learning"] else "未启用或已暂停"))
    print(
        "  个人同步  "
        + (
            binding.get("name", binding.get("path", "个人仓"))
            if binding
            else "仅在本机"
        )
    )
    print("  笔记同步  " + ("已允许" if cfg.get("notes") and binding else "关闭"))
    print(
        "  隐私审核  "
        + ("已配置" if (s.BASE / "privacy-runtime.json").is_file() else "未配置")
    )
    print(
        "  程序更新  {}  {}  {}".format(
            state["serial"],
            cfg.get("feed") or "私有发布仓",
            {
                "current": "已是最新",
                "updated": "已更新",
                "retry": "暂不可用，将重试",
            }.get(rec.get("update"), "等待检查"),
        )
    )
    if rec.get("notes") and type(rec["notes"]) is dict:
        print("  笔记同步结果", rec["notes"])
    if rec.get("health", {}).get("state") in ("action_required", "recovering"):
        print("  近期运行状态", rec.get("learning", {}), rec["health"]["state"])
    return s


def authorize(prompt):
    return input(prompt + " 输入 Y 确认，其他键取消  ").strip().casefold() == "y"


def personal_sync(s):
    import core_runtime as rt
    import sync_identity as ident

    print("每人独享一个空的私有数据仓。经验、画像经过本机审核，笔记另行授权。")
    where = (
        input("填自己的 GitHub 用户名/仓名 或独享的本机 Git 裸仓绝对路径，回车取消  ")
        .strip()
        .strip('"')
    )
    if not where:
        return
    s.require(
        s.safe(s.BASE / "privacy-runtime.json").is_file(), "请先从菜单设置隐私审核。"
    )
    if not authorize("确认此仓仅供本人使用并允许自动同步经验和画像？"):
        return
    with s.lock("changes.lock"):
        if Path(where).is_absolute():
            existing = ident._local_marker(Path(where))
            if (
                existing
                and not ident.read_binding(s.BASE)
                and not authorize(
                    "检测到本机已有同步仓。确认这是你本人在另一端绑定过的仓？"
                )
            ):
                return
            ident.bind_local(s.BASE, where, rebind=bool(existing))
        else:
            ident.bind_github(s.BASE, where)
    rt.settings(s, notes=authorize("也同步我的笔记正文到这个私有仓的明文 Git 历史？"))
    print("个人仓绑定完成。运行中将自动同步，暂停状态请先恢复。")


def main():
    import core_runtime as rt

    while True:
        print("\n  我的外脑")
        s = print_status()
        print("""
  1  打开我的笔记      2  搜索资料       3  连接只读目录    4  断开参考
  5  开启自动学习      6  登记工程目录   7  暂停学习和同步  8  隐私审核
  9  绑定个人同步     10  笔记同步      11  向量配置页面   12  画像语义授权
 13  设置更新来源     14  立即检查      15  打开使用说明    0  退出菜单
 16  排除目录          17  恢复目录学习""")
        try:
            choice = input("  选择  ").strip()
            if choice in ("", "0"):
                return
            if choice == "1":
                os.startfile(NOTES)
            elif choice == "2":
                for hit in Library().packet(input("关键词  "))["sources"]:
                    print(hit["path"], hit["line"], "\n", hit["text"])
            elif choice == "3":
                bind(input("本机只读 Markdown 文件夹  ").strip().strip('"'))
            elif choice == "4":
                bind("")
            elif choice == "5":
                print(
                    "采集本人 Codex 桌面工程讨论、默认对话的适用轮次与工具事件。本机存储，使用本人的 Codex 账号提交必要片段进行提炼，消耗本人的额度。若有已绑定的个人同步会一并恢复。"
                )
                if authorize("同意在本账户的默认聊天和新项目自动学习经验与偏好，并启用全局笔记检索？"):
                    rt.learning(True)
                    s.launch()
                    print("已启用。请用新任务继续工作。")
            elif choice in ("16", "17"):
                import desktop_experience
                target = Path(input("目录绝对路径  ").strip().strip('"'))
                desktop_experience.exclude_folder(s.BASE, target, resume=choice == "17")
                print("已更新此目录后续的采集与自动召回设置。已有历史未删除。")
            elif choice == "6":
                rt.root_add(s, Path(input("本机工程目录  ").strip().strip('"')))
            elif choice == "7":
                rt.learning(False)
                if s.raw(s.BASE / "pause") is None:
                    s.atomic(s.BASE / "pause", b"shared-core")
            elif choice == "8":
                import privacy_setup

                directory = input("本地审核缓存位置，回车使用默认  ").strip().strip('"')
                cache = Path(directory) if directory else s.APP / "privacy"
                download = authorize(
                    "允许从公开来源下载缺少的依赖？约 5 GB，请先确认接受各模型的使用条款。选否只验证现有缓存。"
                )
                result = privacy_setup.prepare(cache, s.BASE, download)
                print("可用" if result["ready"] else "尚缺依赖")
            elif choice == "9":
                personal_sync(s)
            elif choice == "10":
                import sync_identity

                s.require(sync_identity.read_binding(s.BASE), "请先绑定自己的私有仓。")
                rt.settings(
                    s,
                    notes=authorize(
                        "将有效笔记原文同步至个人 Git 仓，关闭不会清除远端历史。开启？"
                    ),
                )
            elif choice == "11":
                print(
                    "复制下面的一次性本机链接到浏览器，设置完成后按 Ctrl+C 返回。不要分享链接。"
                )
                import brain_settings

                brain_settings.main()
            elif choice == "12":
                import profile_semantic

                profile_semantic.enable(
                    s.BASE,
                    authorize(
                        "允许向当前 Large 服务发送已在本机审核的画像和问题摘要？选否关闭。"
                    ),
                )
            elif choice == "13":
                value = (
                    input("共享更新目录绝对路径，回车恢复默认 GitHub 私有发布仓  ")
                    .strip()
                    .strip('"')
                )
                if value:
                    p = Path(value)
                    s.require(
                        p.is_absolute() and (p / "core-v2.json").is_file(),
                        "缺少版本包。",
                    )
                    s.decode(s.read_feed(p / "core-v2.json"), s.read(s.KEY)["key"])
                rt.settings(s, feed=value)
                print("已设置。")
            elif choice == "14":
                print("本次检查", rt.maintain(True).get("update", "等待中"))
            elif choice == "15":
                os.startfile(s.SPACE / "开始使用.txt")
        except EOFError:
            return
        except KeyboardInterrupt:
            print("已取消")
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
            print(
                str(exc)
                if isinstance(exc, (RuntimeError, ValueError))
                else "未更改该项，请检查安装、本人登录和权限。" + type(exc).__name__
            )


if __name__ == "__main__":
    main()
