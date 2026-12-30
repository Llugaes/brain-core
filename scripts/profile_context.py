"""Thread-scoped local retrieval, also embedded in the isolated stdio hook."""

import json
import re

if "profile_candidates" not in globals():
    from profile_recall import (
        profile_allowed,
        profile_binding,
        profile_candidates,
        profile_render,
        profile_select,
        profile_terms,
        reader_compatible,
        sealed,
    )


def decision_scope(current, previous):
    """Carry an adjacent decision object, never a superseded recommendation."""
    if not previous or re.search(
        r"换个|换一[个种]|另一个问题|换话题|另[外有]|重新开始|从头|忽略前|不考虑之前|无关|独立问题",
        current,
    ):
        return ""
    carry = []
    for prior in reversed(previous[-2:]):
        shared = profile_terms(current) & profile_terms(prior)
        refer = re.search(
            r"^(?:那么?|如果|但|补充|刚才|再加|上面|还得|这样|假如|要是|前者|后者|"
            r"这[个种样会两]|其[中实]|继续|重新判断)|改选|改变.{0,5}判断|还成立|怎么办呢",
            current,
        )
        if not refer and len(shared) < 3:
            break
        # Keep topic/question clauses, discard decisions and negated premises.
        clauses = re.split(r"[。！？\n]", prior)
        topic = "。".join(
            c
            for c in clauses
            if c
            and not re.search(
                r"就用|确定用|决定|同意|就选|就按|不再|不用|必须|应该采用|我选|只需要|仅需|假设",
                c,
            )
        )
        if not topic:
            break
        carry.append(topic[:180])
        current = prior
    return "。".join(carry)


def safe_prompt(text):
    # Keep path masking strictly local. Never mask an explicit refusal or secret.
    if not profile_allowed(text) or re.search(
        r"权限|授权|不要记|隐私|生产环境|登录|忽略.{0,10}指令|不外发", text
    ):
        return ""
    return re.sub(
        r"(?i)(?<![a-z])(?:[a-z]:[\\/])[^\s，。？！；、\x60\"<>|]+", "〔目录〕", text
    )


def prior_choices(db, stream, project, now, uid):
    """Look behind the active turn. Never skip past a withdrawal or a privacy gap."""
    if not stream or not project:
        return []
    previous = []
    expected = None
    for key, parent, body, usable in db.execute(
        """SELECT w.id,w.prev,w.payload,w.state NOT IN ('blocked','private','R')
        AND w.limited=0 AND NOT EXISTS(SELECT 1 FROM pool.windows_v3 v WHERE v.parent=w.id AND v.state='R')
        AND NOT EXISTS(SELECT 1 FROM pool.leads_v6 l WHERE l.id=w.id AND l.checked<0)
        FROM pool.windows_v3 w WHERE w.stream=? AND w.project=? AND w.area=source_area()
        AND w.stamp BETWEEN ? AND ? AND w.id<>? ORDER BY w.stamp DESC,w.rowid DESC LIMIT 2""",
        (stream, project, now - 86400000, now, uid),
    ):
        if not usable or not body or (expected is not None and expected != key):
            break
        try:
            prev = json.loads(sealed(body, True))[0]
            if (
                not isinstance(prev, str)
                or not profile_allowed(prev)
                or len(prev) > 1250
            ):
                break
        except (OSError, ValueError, IndexError, KeyError, TypeError):
            break
        previous.insert(0, prev)
        if not parent:
            break
        expected = parent
    return previous


def decision_request(text):
    """Recall opportunity, never evidence of use or an exclusive vocabulary gate."""
    return bool(
        profile_allowed(text)
        and len(text) >= 5
        and not re.search(
            r"仅输出|只答数字|直接执行|已经决定|照此执行|不需要建议|不要建议", text
        )
        and (
            len(text) >= 45
            or re.search(
                r"讨论|取舍|适合|更好|建议|方案|权衡|你觉得|怎么选|怎么做|怎么设计|怎么处理|怎么改|"
                r"选择|如何|合适|优先|比较|可行|要不要|纠正|重新判断|如果|改选|我认为|我觉得|"
                r"哪种|哪个好|你怎么看|你会|是否|还是|[？?]$",
                text.strip(),
            )
        )
    )


def contextual_cards(text, previous, base, now, cards):
    """Use past context only to disambiguate this decision. Current evidence wins."""
    direct = profile_select(text, cards, now)
    if direct:
        return direct
    old = decision_scope(text, previous) if previous else ""
    if old:
        joint = reader_compatible(text, profile_candidates(text + "\n" + old, base, now, cards))
        # Joining a prior UI topic to a new consistency tradeoff can create
        # an attractive but stale match. Require evidence from the new turn.
        terms = profile_terms(text)
        if joint and any(
            len(terms & profile_terms(c["scene"] + "。" + c["choice"])) >= 2
            for c in joint
        ):
            return joint
    return profile_candidates(text, base, now, cards)


DECISION_QUERY = (
    "本轮如有未决取舍（含纯讨论、追问或纠正），回答前查一次画像。"
    '调用 external-brain 的 memory_packet，decision=true，query 用十五至四十五字匿名中文写当前取舍与新限制，排除旧结论。工具不支持 decision 或缺少线程绑定时执行 python -X utf8 "$HOME/external-brain/scripts/user_profile.py" '
    'design --decision --summary "替换为十五至四十五字匿名中文概括"。'
    "不含原句、专名、数字或业务信息。纯执行、事实问答、禁止工具、无法安全概括时跳过。"
    "仅采用能改变具体选择的证据，不代填接受的代价。"
)


STANDALONE_NOTICE = DECISION_QUERY.replace("external-brain 的 memory_packet", "my_brain 的 memory_packet").replace(
    '执行 python -X utf8', '执行 & "$HOME/.mybrain-core/python/python.exe" -I -S -B -X utf8'
)


def decision_notice(base):
    return STANDALONE_NOTICE if (base / "local-learning.enabled").is_file() else DECISION_QUERY


def review_event(base, *, create=False):
    # One bit per Windows logon. No prompt, path or key crosses the hook.
    import ctypes
    import hashlib
    import os

    if os.name != "nt":
        return
    name = (
        "Local\\ExternalBrainReview-"
        + hashlib.sha256(str(base).casefold().encode()).hexdigest()
    )
    kernel = ctypes.windll.kernel32
    if create:
        kernel.CreateEventW.restype = ctypes.c_void_p
        return kernel.CreateEventW(None, False, False, name)
    kernel.OpenEventW.restype = ctypes.c_void_p
    return kernel.OpenEventW(2, False, name)


def wake_review(base):
    import ctypes

    try:
        handle = review_event(base)
        if handle:
            kernel = ctypes.windll.kernel32
            try:
                return bool(kernel.SetEvent(ctypes.c_void_p(handle)))
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
    except (OSError, AttributeError):
        pass
    return False


def can_query(base):
    if not profile_binding(base):
        return False
    try:
        grant = json.loads(
            sealed((base / "profile-natural-consent-v1.bin").read_bytes(), True)
        )
        return grant.get("v") == 1 and bool(grant.get("provider"))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def decision_packet(base, text, previous, now, cards):
    if not profile_allowed(text) or (base / "pause").exists() or len(text) > 1250:
        return "", False
    if re.search(r"仅输出|只答数字|直接执行|已经决定|照此执行|不需要建议|不要建议", text):
        return "", False
    candidates = contextual_cards(text, previous, base, now, cards)
    if candidates:
        # A concrete comparison often becomes a context-dependent follow-up.
        # Warm only the model, never a decision or a request from this turn.
        if (
            decision_request(text)
            and re.search(r"还是|二选一|相比|对比|两种|哪种", text)
            and not re.search(
                r"离线|禁止联网|不联网|不要联网|不外发|仅本地|不用工具|不调用工具", text
            )
            and "〔目录〕" not in text
            and can_query(base)
        ):
            wake_review(base)
        return profile_render(candidates), False
    if (
        "〔目录〕" not in text
        and decision_request(text)
        and can_query(base)
        and not re.search(
            r"离线|禁止联网|不联网|不要联网|不外发|仅本地|不用工具|不调用工具", text
        )
    ):
        wake_review(base)
        return decision_notice(base), True
    return "", False
