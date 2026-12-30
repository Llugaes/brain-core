"""Private profile projection. Only explicit design summaries use optional remote retrieval."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import codex_dialogue as dialogue
from semantic_raw import SENSITIVE, unpack

ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
BASE = HOME / "engineering-experience"
MASTER = "preferences/user-profile.md"
VERSION = 1
DAY = 86400000

# Only these abstractions may leave the process. They are facets, not choices.
FACETS = {
    "交互体验": "用户体验|交互|界面|布局|按钮|弹窗|操作流程|易用|视觉|对齐|样式|点击|控件|UI|UX",
    "证据验证": "实测|验证|验收|回归|复现|对照|测试|样本|准确率|召回率|证据|实际效果",
    "原因分析": "原因|根因|定位|归因|排查|为什么|查清|找出|导致|究竟",
    "成本效率": "开销|效率|预算|延迟|性能|耗时|成本|速度|占用|便宜|节省",
    "结构取舍": "架构|维护|扩展性|解耦|耦合|替换|依赖|兼容|复用|重构|抽象|通用性",
    "自动执行": "自动|人工|手动|自行|主动|无人值守|定时|触发",
    "适用边界": "边界|范围|例外|前提|条件|只允许|仅限|权限|隔离|隐私|授权",
}
VOICE = (
    "我觉得",
    "我希望",
    "我理解",
    "我记得",
    "我看",
    "我想",
    "我需要",
    "我发现",
    "我还是",
    "我的意思",
    "是不是",
    "你觉得",
    "有没有",
    "能不能",
    "为什么",
    "怎么",
    "比如",
    "其实",
    "另外",
    "还有",
    "似乎",
    "看一下",
    "帮我",
    "我认为",
    "我建议",
    "能否",
    "直接",
    "就按",
    "我好奇",
    "我寻思",
)
# Opposing evidence is retained independently, never converted into permission.
HOLD = r"先别|先不(?:要|用|做|改|动|写|实施|执行|开发|上线)|暂不|暂时不|不要(?:动|改|写|实施|上线)|只(?:做|要)?(?:分析|讨论|调研|看看|排查|读)"
GO = r"就按|按你(?:说|的|这个|提)|按这个方案|可以(?:开始|执行|实施|落地|改|做|上线)|开始(?:执行|实施|落地|开发)|直接(?:改|做|执行|实施|落地|修复|提交|上线)|采纳|同意(?:执行|实施|这|你)"
STUDY = r"分析一下|研究一下|查一下|排查|归因|先看|调研|找一下|查清|讨论一下|看看原因|评估一下|先给方案|你觉得|为什么"
ACT = r"帮我(?:改|做|加|把|修|更新|添加|创建|实现|提交)|修改一下|实现一下|落地|优化一下|继续(?:迭代|执行|开发|推进)|提交一下|修复一下|更新一下|调整一下|改一下"
REFUSAL = r"(?:不|别|勿|无须|无需|不用|不能|不可|没法|不要|暂缓|反对|拒绝).{0,6}(?:直接|就按|按你|按这个|继续|采纳|改|做|执行|实施|落地|修复|提交|上线)"
STYLES = {
    "追问依据": "为什么|怎么证明|依据是什么|原因|怎么判断|是否真的|能代表|怎么确保|如何确保",
    "举例澄清": "比如|举个例子|举例|举一个例子|举个例|假设|例如",
    "比较备选": "相比|对比|对照|比较|优缺点|哪个更|优劣|取舍|有没有更好|差多少",
    "纠正前提": "不太理解|理解错|我的意思|说的不是|不合理|不太对|我说的是|我指的是|不应该|搞错",
    "界定条件": "前提|除非|只有|仅限|不代表|不意味着|不影响|不牺牲|条件下|情况下",
}


def facets(text):
    return {
        name
        for name, pattern in FACETS.items()
        if re.search(pattern, text, re.IGNORECASE)
    }


def mode(user, strict=False):
    if re.search(
        "假设|比如|例如|举例|如果|能不能|可不可以|是不是|是否|要不要|[？?]|[「『“]",
        user,
    ):
        return ""
    hold = bool(re.search(HOLD, user))
    go = bool(re.search(GO, user))
    if re.search(REFUSAL, user):
        return "查证" if hold and not go else ""
    a = hold or (not strict and bool(re.search(STUDY, user)))
    b = go or (not strict and bool(re.search(ACT, user)))
    return "" if a == b else "查证" if a else "推进"


@dataclass
class Row:
    uid: str
    area: str
    stream: str
    project: str
    stamp: int
    prev: str
    state: str
    text: str
    answer: str = ""
    facts: tuple = ()
    parent: str = ""
    limited: bool = False
    axes: tuple = ()


def verified(user, detail):
    if not detail:
        return ()
    data = unpack(detail)
    items = data[3] if len(data) > 3 else [("F", data[0], data[1])]
    result = []
    for status, claim, pos in items:
        if status not in ("F", "D") or not claim or not pos or SENSITIVE.search(claim):
            continue
        start, n = pos
        if 0 <= start < start + n <= len(user):
            result.append(claim)
    return tuple(result)


def safe(user):
    return bool(
        user.strip()
        and len(user) <= 3000
        and not SENSITIVE.search(user)
        and not re.search(
            r"(?i)<[a-z_/]|^#|~~~|^[-*] role:|^\s*\[|^请在当前任务|^<|(?:用户|助手|user|assistant)[:：]|[\x60]{3}",
            user,
        )
    )


def history(base=BASE, end=None):
    path = base / "unified/dialogue/checks.sqlite"
    if not path.is_file():
        return []
    if not dialogue.safe_file(path):
        raise ValueError("unsafe index")
    # The scheduled reader can outlast a concurrent projection commit. Keep
    # foreground lookups on their original short deadline.
    import sys
    wait = 45 if sys.argv[1:2] == ["tick-profile"] else 2
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=wait)
    ) as db:
        # Sync may create its journal before the first completed user turn.
        # Do not hide schema errors in an initialized store.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='windows_v3'"
        ).fetchone():
            return []
        # Release the reader before decrypting. No writer transactions or cursor changes.
        records = db.execute(
            """SELECT w.id,w.area,w.stream,w.project,w.stamp,w.prev,w.state,w.payload,
        r.detail,w.parent,w.limited,l.checked FROM windows_v3 w LEFT JOIN raw_v4 r USING(id)
        LEFT JOIN leads_v6 l USING(id) WHERE w.area IN ('personal','company') AND w.stamp<?
        ORDER BY w.stamp,w.id""",
            (end or 2**62,),
        ).fetchall()
        tags = collections.defaultdict(list)
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='profile_signals_v1'"
        ).fetchone():
            for uid, axis, start, n in db.execute(
                "SELECT id,axis,offset,size FROM profile_signals_v1"
            ):
                tags[uid].append((axis, start, n))
    rows = []
    for (
        uid,
        area,
        stream,
        project,
        stamp,
        prev,
        state,
        body,
        detail,
        parent,
        limited,
        checked,
    ) in records:
        if (
            state not in ("D", "F", "N", "pending", "R")
            or (checked or 0) < 0
            or not body
        ):
            if parent and state in ("D", "F", "R"):
                rows.append(
                    Row(uid, area, stream, project, stamp, prev, "R", "", parent=parent)
                )
            continue
        user, answer = unpack(body)
        if state == "R" or not safe(user):
            if parent:
                rows.append(
                    Row(uid, area, stream, project, stamp, prev, "R", "", parent=parent)
                )
            continue
        facts = verified(user, detail) if state in ("D", "F") else ()
        axes = [
            k
            for k, start, n in tags[uid]
            if k in HISTORIC
            and start >= 0
            and 2 <= n <= 40
            and start + n <= len(user)
            and re.search(AXES[k[0]][2], user[start : start + n])
        ]
        rows.append(
            Row(
                uid,
                area,
                stream,
                project,
                stamp,
                prev,
                state,
                user,
                answer if safe(answer) else "",
                facts,
                parent,
                bool(limited),
                tuple(axes) or legacy_axes(user, facts),
            )
        )
    return rows


def active(rows):
    retired = {
        (x.area, x.project, x.stream, x.parent)
        for x in rows
        if x.parent and x.state in ("D", "F", "R")
    }
    return [
        x
        for x in rows
        if x.state != "R" and (x.area, x.project, x.stream, x.uid) not in retired
    ]


def themes(row):
    return facets(row.text) & set().union(*(facets(c) for c in row.facts))


def general_sources(home=HOME):
    """Only user-created Codex scratch chats. No project, agent or personal-hub scan."""
    import codex_experience as e

    base = home / "engineering-experience"
    policy = dialogue.user_service(base)
    root = Path.home() / "Documents/Codex"
    if not root.is_dir() or root.resolve() != root:
        return
    with closing(dialogue.host(home)) as db:
        rows = db.execute("""SELECT id,rollout_path,cwd FROM threads WHERE source='vscode'
          AND originator='Codex Desktop' AND thread_source='user'""").fetchall()
    for sid, path, cwd in rows:
        folder = e.native_path(cwd)
        if not folder.is_relative_to(root) or len(folder.parts) != len(root.parts) + 2:
            continue
        if dialogue.excluded_folder(folder, policy):
            continue
        if dialogue.scratch_trial(home / "engineering-experience", folder).exists():
            continue
        if (
            not re.fullmatch(r"\d{4}-\d\d-\d\d", folder.parent.name)
            or folder.resolve() != folder
            or (folder / ".git").exists()
        ):
            continue
        src = dialogue.transcript(home, path, sid, cwd, vars(e))
        if src:
            yield sid, folder, src


def turns(sid, folder, src, include_reply=False):
    import codex_experience as e

    # Keep existing users' evidence. New installations collect from consent onward.
    floor = dialogue.user_service(HOME / "engineering-experience").get("profile_since", 0)

    with dialogue.lines(src) as f:
        m = json.loads(f.readline(2000000))
        meta = m["payload"]
        if (
            m.get("type") != "session_meta"
            or meta.get("id") != sid
            or meta.get("thread_source") != "user"
            or meta.get("originator") != "Codex Desktop"
            or meta.get("source") != "vscode"
            or e.native_path(meta["cwd"]) != folder
        ):
            return
        tid = prior = None
        stream = dialogue.digest(sid)
        for line in f:
            if b'"event_msg"' not in line or not line.endswith(b"\n"):
                continue
            event = json.loads(line)
            if event.get("type") != "event_msg":
                continue
            data = event.get("payload") or {}
            kind = data.get("type")
            if kind == "task_started":
                trigger = (data.get("turn_attribution") or {}).get("turn_trigger")
                tid = (
                    data.get("turn_id")
                    if trigger in (None, "composer", "remote_ios", "edit_user_message")
                    else None
                )
                if not tid:
                    prior = None
                text = answer = ""
            if not tid or tid != data.get("turn_id"):
                continue
            if kind == "item_completed" and data.get("thread_id") == sid:
                item = data.get("item") or {}
                if item.get("type") == "UserMessage":
                    text = (text + "\n" + dialogue.message(item)).strip()
                elif (
                    include_reply
                    and item.get("type") == "AgentMessage"
                    and item.get("phase") == "final_answer"
                ):
                    candidate = dialogue.message(item)[:300]
                    answer = candidate if safe(candidate) else ""
            if kind in ("task_complete", "turn_aborted"):
                uid = dialogue.digest(stream, tid)
                if kind == "task_complete" and safe(text):
                    stamp = int(
                        float(
                            data.get("completed_at")
                            or dt.datetime.fromisoformat(event["timestamp"]).timestamp()
                        )
                        * 1000
                    )
                    if stamp < floor:
                        prior = tid = None
                        continue
                    from semantic_index import withdrawal

                    if withdrawal(text):
                        yield Row(
                            uid,
                            "desktop",
                            stream,
                            "",
                            stamp,
                            prior,
                            "R",
                            "",
                            parent=prior,
                        )
                        prior = None
                    else:
                        yield Row(
                            uid, "desktop", stream, "", stamp, prior, "U", text, answer
                        )
                        prior = uid
                else:
                    prior = None
                tid = None


# Backfill only when previously extracted facts and direct user wording support the same direction.
HISTORIC = {
    "A+": "自动(?:化|完成|执行|处理|同步|更新|触发|生成|识别)|自主|自行|无需人工|不用我|不需要我|不用人工",
    "A-": "问我|等我确认|我来确认|先确认|手动触发|人工确认",
    "B+": "尽量简单|精简|简化|简单一点|简单点|好维护|易于维护|易维护|降低复杂",
    "B-": "功能优先|功能完整优先|优先保证完整|优先保证功能",
    "C+": "低成本|降低成本|控制成本|省钱|减少消耗|节省|成本控制",
    "C-": "效果优先|优先保证效果|准确率优先|不考虑成本|成本不重要",
    "D+": "先.{0,6}(?:验证|对照|测试|体验|试用|实测|回归|演示)",
    "D-": "先.{0,4}(?:上线|实施|落地|执行)|直接(?:上线|实施|落地)",
    "E+": "只要结果|直接给结果|简洁|精简|不用汇报|不要汇报|不需要汇报",
    "E-": "详细(?:解释|说明|介绍)|展开说|给我依据|具体解释",
    "F+": "解耦|可替换|复用现有|复用已有|尽量复用|减少耦合",
    "F-": "统一集成|紧密结合|统一到一起|统一整合",
}


def legacy_axes(user, facts):
    if not facts or not re.search(
        r"我(?:的要求|希望|更|觉得|倾向|需要|喜欢|想要)|优先|尽量|默认|应该", user
    ):
        return ()

    def present(value, pattern):
        return any(
            re.search(pattern, part)
            and not re.search(
                "不|别|禁止|避免|无需|没必要|如果|假设|比如|能否|是否|[?？]", part
            )
            for part in re.split("[，,。；;]", value)
        )

    return tuple(
        k
        for k, pat in HISTORIC.items()
        if present(user, pat) and any(present(f, pat) for f in facts)
    )


PROMPT_NOTE = "画像由独立的增量归并处理，此处只输出工程经验。"


def separate(data, raw):
    """Optional extra records cannot change extraction, scope, status or authorization."""
    items = json.loads(raw)
    if not isinstance(items, list) or not items:
        return raw, {}
    ordinary = [items[0]]
    extra = {}
    for r in items[1:]:
        if not isinstance(r, list) or len(r) < 2 or r[1] != "P":
            ordinary.append(r)
            continue
        if len(r) != 6:
            continue
        i, _, quote, code, _, _ = r
        if (
            type(i) != int
            or not 1 <= i <= len(data)
            or not isinstance(code, str)
            or code not in HISTORIC
        ):
            continue
        text = data[i - 1][1]
        if not isinstance(quote, str) or not 2 <= len(quote) <= 40 or quote not in text:
            continue
        from semantic_index import LOCAL

        if not safe(text) or re.search(
            LOCAL + "|如果|假设|比如|举例|是否|能否|[?？]|别记|撤回", text
        ):
            continue
        if not re.search(
            "我希望|我更|我倾向|我喜欢|我习惯|以后|今后|默认|通常|每次|平时|一直|一般|优先",
            quote,
        ):
            continue
        if not re.search(AXES[code[0]][2], quote) or re.search(
            HISTORIC[code[0] + ("-" if code[1] == "+" else "+")], quote
        ):
            continue
        if re.search("不|别|禁止|没|无需|反对", text):
            continue
        extra.setdefault(i, set()).add((code, text.index(quote), len(quote)))
    return json.dumps(ordinary, ensure_ascii=False), extra


def save_axes(db, batch, extra):
    if not extra:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS pool.profile_signals_v1(
        id TEXT PRIMARY KEY,axis TEXT,offset INTEGER,size INTEGER)""")
    for i, signals_set in extra.items():
        if len(signals_set) != 1:
            continue
        for uid, _, _ in batch[i - 1][1]:
            db.execute(
                """INSERT OR REPLACE INTO pool.profile_signals_v1
                SELECT id,?,?,? FROM pool.windows_v3 WHERE id=? AND limited=0
                AND state IN ('F','D','N') AND area IN ('company','personal')""",
                (*next(iter(signals_set)), uid),
            )


# Opposing poles. The stable profile suggests questions only, never enforces either side.
AXES = {
    "A": (
        "自主推进",
        "先确认",
        "自动|主动|自主|自行|自己|人工|确认|同意|询问|问我|打扰",
    ),
    "B": ("简单可维护", "功能优先", "简单|简化|精简|维护|复杂|功能|能力|全面"),
    "C": ("成本优先", "效果优先", "低成本|开销|费用|消耗|成本|效果|质量|精度|准确"),
    "D": ("先验证", "先实施", "验收|验证|对照|测试|试用|实测|体验|落地|实施|执行"),
    "E": ("直接结论", "展开依据", "直接|结果|汇报|简短|简洁|详细|理由|依据|解释|展开"),
    "F": ("复用解耦", "统一集成", "复用|可替换|解耦|独立|耦合|绑定|整合|集成|统一"),
}


def signals(r):
    text = r.text
    data = ["表达/" + v for v in VOICE if v in text]
    data += ["推理/" + k for k, pattern in STYLES.items() if re.search(pattern, text)]
    if not r.limited:
        data += ["关注/" + k for k in sorted(themes(r))]
        m = mode(text, True)
        if m:
            data.append("指令/" + m)
        for axis in r.axes:
            data.append("取舍/" + axis)
    return [r.stamp, dialogue.digest(text.strip()), r.state, data]


def summarize(groups, now):
    totals = collections.Counter()
    by = collections.defaultdict(list)
    seen = set()
    for area, thread, entries in groups:
        for stamp, h, state, items in entries:
            if not 0 < stamp <= now or h in seen:
                continue
            seen.add(h)
            totals[area] += 1
            if state in ("F", "D"):
                totals[state] += 1
            for key in set(items):
                by[key].append((stamp, thread))
    info = {}
    for key, items in sorted(by.items()):
        recent = [(ts, s) for ts, s in items if ts > now - 90 * DAY]
        streams = len({s for _, s in recent})
        days = len({(t + 28800000) // DAY for t, _ in recent})
        level = "观察" if streams >= 3 and days >= 3 and len(recent) >= 5 else "候选"
        if not recent:
            level = "过期"
        info[key] = {
            "all": len(items),
            "recent": len(recent),
            "threads": streams,
            "days": days,
            "last": max(t for t, _ in items),
            "level": level,
        }
    for k in AXES:
        a, b = [info.get("取舍/" + k + side) for side in "+-"]
        if a and b and min(a["recent"], b["recent"]):
            a["level"] = b["level"] = "有分歧"
    return {"totals": dict(totals), "patterns": info}


def load_cache(base=BASE):
    from semantic_index import sealed

    path = base / "profile-v1.bin"
    if path.is_file() and dialogue.safe_file(path):
        result = json.loads(sealed(path.read_bytes(), True))
        if result.get("version") == VERSION:
            return result
    return {}


def refresh(base=BASE, sources=None):
    from tempfile import NamedTemporaryFile

    from semantic_index import sealed

    path = base / "profile-v1.bin"
    if not dialogue.safe_file(path):
        raise ValueError("unsafe cache")
    now = int(time.time() * 1000)
    try:
        old = load_cache(base).get("desktop", {})
    except (ValueError, OSError):
        old = {}
    cache = {}
    groups = []
    errors = 0
    for entry in general_sources() if sources is None else sources:
        sid, _, src = entry
        key = dialogue.digest(sid)
        try:
            stat = src.stat()
            version = [stat.st_size, stat.st_mtime_ns]
            if old.get(key, {}).get("v") == version:
                item = old[key]
            else:
                item = {
                    "v": version,
                    "entries": [signals(r) for r in active(list(turns(*entry)))],
                }
            cache[key] = item
            groups.append(("desktop", key, item["entries"]))
        except (ValueError, OSError, KeyError, TypeError):
            errors += 1
    for r in active(history(base)):
        groups.append((r.area, r.stream, [signals(r)]))
    report = summarize(groups, now)
    report.update(checked=now, errors=errors)
    blob = sealed(
        json.dumps(
            {"version": VERSION, "desktop": cache, "report": report}, ensure_ascii=False
        ).encode()
    )
    with NamedTemporaryFile(dir=base, delete=False) as f:
        f.write(blob)
    Path(f.name).replace(path)
    return report


def current(base=BASE):
    try:
        report = load_cache(base).get("report", {})
        if 0 <= int(time.time() * 1000) - report.get("checked", 0) < 2 * DAY:
            return report
    except (OSError, ValueError, TypeError):
        pass
    return {}


def ranked(report, kind, n=4):
    pairs = [
        (v["threads"], v["recent"], k.split("/", 1)[1])
        for k, v in report.get("patterns", {}).items()
        if k.startswith(kind + "/") and v["level"] == "观察"
    ]
    return [k for _, _, k in sorted(pairs, reverse=True)[:n]]


def summary(base=BASE):
    from open_profile import status

    r = current(base)
    if not r:
        return {"status": "no_recent_snapshot", "open": status(base)}
    return {
        "status": "partial" if r["errors"] else "ready",
        "open": status(base),
        "checked": r["checked"],
        "errors": r["errors"],
        "totals": r["totals"],
        "levels": dict(collections.Counter(x["level"] for x in r["patterns"].values())),
        "legacy_attention": ranked(r, "关注", 3),
        "reasoning": ranked(r, "推理"),
        "legacy_tradeoffs": ranked(r, "取舍"),
    }


def priorities(report, context):
    """Prefer explicitly mentioned dimensions; only use history to break ties."""
    candidates = facets(context)
    focus = ranked(report, "关注", 3)
    order = sorted(
        FACETS,
        key=lambda name: (
            name not in candidates,
            focus.index(name) if name in focus else len(focus),
        ),
    )
    return [name for name in order if name in candidates or name in focus][:3]


def scene_hint(query, base=BASE):
    from profile_recall import PROFILE_FILE, profile_hint

    if (base / PROFILE_FILE).exists() or (base / "observations-v1.bin").exists():
        return profile_hint(query, base)
    # Read-only compatibility for installations without an open projection.
    if not re.search(
        "方案|权衡|取舍|优缺点|你觉得|如何选择|架构|选型|比较|评估", query
    ):
        return ""
    report = current(base)
    if not ranked(report, "关注", 3):
        return ""
    return (
        "个人画像仅供讨论，优先核对"
        + "、".join(priorities(report, query))
        + "。以当轮约束为准，不代表采纳或授权。"
    )


def brief(report, scene="all"):
    parts = []
    for kind, scenes in (
        ("表达", ("voice",)),
        ("推理", ("voice", "design")),
        ("关注", ("design",)),
        ("取舍", ("design", "voice")),
    ):
        if kind in ("关注", "取舍") or (scene != "all" and scene not in scenes):
            continue
        keys = ranked(report, kind, 3 if kind == "关注" else 4)
        if kind == "取舍":
            keys = [AXES[k[0]][int(k[1] == "-")] for k in keys]
        if keys:
            label = {
                "表达": "常用措辞有",
                "推理": "讨论时常见",
                "关注": "近期反复关注",
                "取舍": "多次偏向",
            }[kind]
            parts.append(label + "、".join(keys))
    return "。".join(parts) + "。仅供核对，当前要求优先。" if parts else ""


def read(root=ROOT, base=BASE, scene="all"):
    path = root / MASTER
    if not dialogue.safe_file(path):
        raise ValueError("unsafe master")
    content = path.read_text(encoding="utf-8-sig").strip()
    if not content.startswith("# 通用个性化偏好"):
        raise ValueError("invalid master")
    report = current(base) if root.resolve() == ROOT else {}
    tail = (
        brief(report, "voice" if scene == "all" else scene) if scene != "design" else ""
    )
    if tail:
        content += "\n\n## 本机近九十天观察\n\n" + tail
    return {
        "source": "personal_brain",
        "scope": "general_personalization",
        "path": MASTER,
        "content": content,
        "observed_at": report.get("checked"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "tick-profile",
            "refresh",
            "status",
            "read",
            "design",
            "voice",
            "stats",
        ),
    )
    parser.add_argument("--query")
    parser.add_argument(
        "--decision", action="store_true", help="focus on one conditional preference"
    )
    parser.add_argument(
        "--summary", help="anonymous collaboration context for opt-in Large retrieval"
    )
    args = parser.parse_args()
    action = args.action
    binding = {}
    if args.decision and (action != "design" or not (args.query or args.summary)):
        parser.error("--decision requires design with --query or --summary")
    if args.summary is not None:
        if action != "design" or args.query:
            parser.error("--summary is only valid with design and without --query")
        try:
            from profile_semantic import suggest

            result = suggest(BASE, args.summary, decision=args.decision, binding=binding)
        except (
            ImportError,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            TypeError,
            sqlite3.Error,
        ):
            result = ""
    elif action in ("tick-profile", "refresh"):
        refresh()
        if action == "tick-profile":
            from open_profile import tick

            tick(BASE)
        result = summary()
    elif args.decision:
        from profile_decision import local

        result = local(args.query, BASE)
    elif args.query and action in ("read", "design", "voice"):
        from profile_recall import profile_hint

        result = profile_hint(args.query, BASE)
    elif action == "stats":
        result = current()
    elif action == "status":
        result = summary()
    else:
        result = read(scene="all" if action == "read" else action)["content"]
    if args.decision:
        try:
            from profile_evaluation import issue
            from profile_semantic import current_text
            live = {}
            text = current_text(live)
            if text and (not args.summary or (
                binding.get("uid") == live["uid"] and binding.get("request") == live["request"]
            )):
                route = binding.get("route", "local") if args.summary else "offline"
                if args.summary and binding.get("agent_stream") == live.get("agent_stream"):
                    issue(BASE, binding, result, route)
                elif not args.summary and "agent_stream" not in live:
                    issue(BASE, live, result, route)
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, sqlite3.Error):
            pass  # Measurement must not change a usable answer.
    print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False))
