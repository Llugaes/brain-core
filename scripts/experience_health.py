"""Local background supervision. Only timestamps, fixed labels and counters leave the adapters."""

import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

# Only failures with a concrete intervention can generate a notification.
ACTION = {
    "notes": "同一篇笔记在两端有改动，已保留双方内容。请在我的笔记中核对 sync-conflict 文件。",
    "integrity": "请核对私有经验仓的历史或快照完整性。已保护旧副本，未覆盖远端。",
    "policy": "大批旧摘要未通过审核，已暂停发布。请确认是否需要重新脱敏。",
    "recovery": "有隔离经验持续无法安全恢复。请核对来源设备、适用范围或脱敏规则。其他记录继续同步。",
    "access": "请检查私有仓的登录状态和访问权限。同步会自动重试。",
    "receiver": "自动拉起后仍未恢复采集，请检查桌面任务与本机目录权限。",
    "storage": "持续无法读取本机经验库，请检查磁盘空间、文件权限或备份。",
    "scheduler": "定时巡检已持续失联，请检查外脑的系统计划任务。",
    "sync": "外脑经验同步多次重试仍无进展，请检查网络和私有仓连接。",
    "worker": "后台处理持续失败，请检查本机运行环境和任务回执。",
    "config": "外脑更新持续存在本机冲突，请核对本地改动。",
}


def stamp(v):
    return (
        v
        if type(v) is int and v >= 0
        else int(v)
        if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 12
        else 0
    )


def read(file):
    try:
        if file.is_symlink() or file.stat().st_size > 64000:
            return {}
        data = json.loads(file.read_bytes())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _millis(v):
    """Read the millisecond timestamps used by the encrypted profile ledger."""
    if type(v) is int and v >= 0:
        return v
    if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 16:
        return int(v)
    return 0


def _profile_status(base):
    """Return the profile ledger summary without making it a health dependency."""
    try:
        # The installer can still hold the previous release's imports when
        # writing its upgrade receipt. Only load the extractor for a live check.
        import open_profile

        value = open_profile.status(base)
        return value if isinstance(value, dict) else {"status": "unreadable"}
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        return {"status": "unreadable"}


def _recent_semantic_failures(db, now, service_code):
    """Detect a run of failed model batches while keeping budget deferral benign."""
    if service_code == "budget":
        return False
    try:
        rows = db.execute(
            "SELECT stamp,status FROM usage_v4 "
            "WHERE stamp>=? ORDER BY stamp DESC LIMIT 16",
            (max(0, now - 6 * 3600),),
        ).fetchall()
    except sqlite3.Error:
        return False
    failures = 0
    for _, code in rows:
        if code != "failed":
            break
        failures += 1
    return failures >= 3


def observe(base, now):
    """Check each durable checkpoint, independently of the parent process's heartbeat."""
    progress = read(base / "desktop.json")
    problems = {}
    status = {}

    def issue(name, code, action="", wait=0):
        status[name] = code
        problems[name] = (action, wait)

    if not -60 <= now - stamp(progress.get("checked")) < 180:
        issue("collector", "stale", "receiver", 900)
    elif progress.get("failed"):
        issue("collector", "read_errors", "storage", 1800)
    else:
        status["collector"] = "ok"

    profile = _profile_status(base)
    profile_code = profile.get("status")
    profile_pending = profile.get("pending", 0)
    profile_failures = profile.get("failures", 0)
    if not isinstance(profile_pending, int) or profile_pending < 0:
        profile_pending = 0
    if not isinstance(profile_failures, int) or profile_failures < 0:
        profile_failures = 0
    if profile_code in ("retry", "failed"):
        if profile_failures >= 3:
            issue("profile", "failed", "worker", 3600)
        else:
            status["profile"] = profile_code
    elif profile_code in ("pending", "started"):
        checked = _millis(profile.get("checked"))
        last = checked or _millis(profile.get("attempt"))
        age = now * 1000 - last if last else 0
        retry_at = _millis(profile.get("retry_at"))
        can_be_due = profile_code == "started" or profile_pending >= 8
        if (
            profile_pending
            and can_be_due
            and not (retry_at and now * 1000 < retry_at)
            and age > 12 * 3600 * 1000
        ):
            issue("profile", "stalled", "worker", 3600)
        else:
            status["profile"] = profile_code
    elif profile_code == "ready":
        status["profile"] = "ok"
    elif profile_code == "unreadable":
        issue("profile", "unreadable", "storage", 900)
    elif profile_code:
        status["profile"] = profile_code
    if (base / "dreaming-state-v1.bin").is_file():
        try:
            import profile_dreaming
            state = profile_dreaming.read_state(base)
            if state.get("last", {}).get("job") == "deferred":
                status["dreaming"] = "deferred"
            elif state.get("failures", 0) >= 3:
                issue("dreaming", "failed", "worker", 3600)
            else:
                status["dreaming"] = "retry" if state.get("failures") else "ok"
        except (ImportError, OSError, ValueError, RuntimeError, TypeError, KeyError):
            issue("dreaming", "unreadable", "storage", 900)
    path = base / "unified/dialogue/checks.sqlite"
    semantic_failures = False
    try:
        if path.resolve() != path or path.stat().st_nlink != 1:
            raise OSError()
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)
        ) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            ctl = dict(
                db.execute(
                    "SELECT k,v FROM control WHERE k IN "
                    "('sync_at','sync_error','portable_at','portable_error','portable_failures',"
                    "'portable_status','portable_repair_at','portable_repair_count','refine_at','refine_error')"
                )
            )
            service = None
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='service_v3'"
            ).fetchone():
                service = db.execute(
                    "SELECT status,retry FROM service_v3 WHERE singleton=1"
                ).fetchone()
            semantic_failures = _recent_semantic_failures(
                db, now, service[0] if service else None
            )
    except (sqlite3.Error, OSError, ValueError):
        issue("database", "unreadable", "storage", 900)
        return status, problems
    for key, ttl in (("sync", 300), ("portable", 600), ("refine", 1200)):
        last = stamp(ctl.get(key + "_at"))
        status[key + "_at"] = last
        error = ctl.get(key + "_error", "")
        if error == "Deferred":
            status[key] = "budget"
        elif error == "PolicyDrift":
            issue(key, "policy_limit", "policy", 300)
        elif error == "AccessRejected":
            issue(key, "access_denied", "access", 300)
        elif error in (
            "ValueError",
            "TypeError",
            "KeyError",
            "JSONDecodeError",
            "HistoryRejected",
        ):
            issue(
                key,
                "invalid_snapshot",
                "integrity" if key != "refine" else "worker",
                600,
            )
        elif error == "PermissionError":
            issue(key, "permission", "storage", 600)
        elif error or not -60 <= now - last <= ttl:
            # One network outage must not generate a notification per retry/branch.
            issue(
                key,
                "retry" if error else "stale",
                "worker" if key == "refine" else "sync",
                21600 if error else 1800,
            )
        else:
            status[key] = "ok"
    for key in ("portable_failures", "portable_repair_count", "portable_repair_at"):
        status[key] = stamp(ctl.get(key))
    try:
        report = json.loads(ctl.get("portable_status", "{}")).get("recovery", {})
        pending = stamp(report.get("pending"))
        status["recovery_pending"] = pending
        status["recovery_restored"] = stamp(report.get("restored"))
        alerts = stamp(report.get("recall_alerts"))
        status["recovery_recall_alerts"] = alerts
        if pending or alerts:
            issue("recovery", "recall" if alerts else "waiting", "recovery", 86400)
    except (TypeError, ValueError, AttributeError):
        issue("recovery", "invalid_status", "integrity", 600)
    if service:
        code, retry = service
        if code in ("budget", "ok") or (code == "running" and stamp(retry) > now):
            status["semantic"] = code
        else:
            issue(
                "semantic", "stalled" if code == "running" else "retry", "worker", 3600
            )
        if semantic_failures:
            issue("semantic", "failed", "worker", 3600)
    elif semantic_failures:
        issue("semantic", "failed", "worker", 3600)
    for job, detail in (
        progress.get("jobs", {}).items()
        if isinstance(progress.get("jobs"), dict)
        else ()
    ):
        if job not in (
            "tick",
            "tick-profile",
            "profile-warm",
            "warm",
            "measure",
            "tick-sync",
            "tick-portable",
            "tick-refine",
        ) or not isinstance(detail, dict):
            continue
        # Command exit alone cannot prove sync, and budget deferral is expected.
        if job in ("tick-sync", "tick-portable", "tick-refine"):
            continue
        if job == "tick" and status.get("semantic") == "budget":
            continue
        if detail.get("code") or (
            detail.get("start") and now - stamp(detail["start"]) > 3600
        ):
            if job in ("measure", "profile-warm", "warm"):
                issue(job, "retry")  # optional work: diagnostic only
            else:
                issue(job, "retry", "worker", 10800 if job == "tick-profile" else 3600)
    return status, problems


def notify(actions, *, probe=False):
    """Local desktop only. Messages never interpolate data or exception strings."""
    from brain_sync_scheduler import command, powershell, ps_quote

    message = " ".join(ACTION[a] for a in sorted(actions))
    if os.name == "nt":
        xml = (
            "<toast><visual><binding template='ToastGeneric'><text>个人外脑需要检查</text>"
            "<text>" + message + "</text></binding></visual></toast>"
        )
        script = (
            r"""
        $null=[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]
        $null=[Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]
        $doc=New-Object Windows.Data.Xml.Dom.XmlDocument
        $doc.LoadXml("""
            + ps_quote(xml)
            + r""")
        $toast=[Windows.UI.Notifications.ToastNotification]::new($doc)
        $toast.Tag='brain-health'
        $id='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
        $sink=[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id)
        if($sink.Setting.ToString() -ne 'Enabled'){throw 'notifications unavailable'}
        """
        )
        powershell(script + ("" if probe else "$sink.Show($toast)"))
    elif not probe:
        command(
            [
                "/usr/bin/osascript",
                "-e",
                'display notification "' + message + '" with title "个人外脑需要检查"',
            ]
        )


def advance(previous, now, status, problems, send):
    """Two independent observations minimum. An outage spanning sleep starts a fresh grace period."""
    prior = previous.get("incidents", {})
    if not isinstance(prior, dict):
        prior = {}
    incidents = {}
    due = set()
    for key, (action, delay) in problems.items():
        old = prior.get(key, {})
        if not isinstance(old, dict) or old.get("action") != action:
            old = {}
        start = stamp(old.get("since")) or now
        if not 0 <= now - stamp(previous.get("checked")) <= 1200:
            start = now
        sent = old.get("sent") is True
        incidents[key] = {"since": start, "action": action, "sent": sent}
        if action in ACTION and not sent and now - start >= delay and now > start:
            due.add(action)
    notified = {v["action"] for v in incidents.values() if v["sent"]}
    pending = due - notified
    if pending:
        try:
            send(pending)
            notified.update(pending)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass  # Report the failed channel; next independent check will retry.
    for v in incidents.values():
        v["sent"] = v["action"] in notified
    return {
        "checked": now,
        "components": status,
        "incidents": incidents,
        "state": "action_required"
        if notified or due
        else "recovering"
        if problems
        else "ok",
        "actions": sorted(due | notified),
        "undelivered": sorted(due - notified),
    }


def check(root, base, git_status, *, now=None, send=notify):
    from brain_sync_scheduler import save_state

    now = int(time.time()) if now is None else now
    path = root / ".local/brain-sync/experience-health.json"
    if (base / "pause").exists() or not base.is_dir():
        return {"state": "paused_or_missing"}
    status, problems = observe(base, now)
    if git_status == "conflict":
        status["git"] = "conflict"
        problems["git"] = ("config", 3600)
    elif git_status in ("error", "needs_attention", "offline"):
        status["git"] = "retry"
        problems["git"] = ("sync", 21600)
    report = advance(read(path), now, status, problems, send)
    save_state(path, report)
    return {k: report[k] for k in ("state", "components", "actions", "undelivered")}


def check_scheduler(root, base, now, send=notify):
    """Reciprocal probe. Never wake a missing, paused or intentionally uninstalled service."""
    folder = root / ".local/brain-sync"
    state = folder / "scheduler-watch.json"
    if not (folder / "scheduler.json").is_file() or (base / "pause").exists():
        return
    from brain_sync_scheduler import save_state

    stamp_file = folder / "experience-health.json"
    stale = not stamp_file.exists() or now - stamp_file.stat().st_mtime > 1200
    if not stale and not state.exists():
        return
    prior = read(state)
    if not stale and not prior.get("incidents"):
        return
    problems = {"scheduler": ("scheduler", 900)} if stale else {}
    save_state(state, advance(prior, now, {}, problems, send))


def undelivered(root):
    """User-visible fallback only if the OS cannot accept an actionable notice."""
    folder = root / ".local/brain-sync"
    codes = set()
    for name in ("experience-health.json", "scheduler-watch.json"):
        report = read(folder / name)
        if 0 <= time.time() - stamp(report.get("checked")) < 1200:
            items = report.get("undelivered")
            if isinstance(items, list):
                codes.update(k for k in items if isinstance(k, str) and k in ACTION)
    return [ACTION[k] for k in sorted(codes)]


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    base = (
        Path(os.getenv("CODEX_HOME", Path.home() / ".codex")).resolve()
        / "engineering-experience"
    )
    folder = root / ".local/brain-sync"
    now = int(time.time())
    current, issues = observe(base, now)
    print(
        json.dumps(
            {
                "now": now,
                "live": current,
                "issues": sorted(issues),
                "paused": (base / "pause").exists(),
                "last_check": read(folder / "experience-health.json"),
                "scheduler_watch": read(folder / "scheduler-watch.json"),
            },
            ensure_ascii=False,
        )
    )
