"""Offline profile lookup shared by the pinned hook, CLI and chronological replay."""

import json
import re
import time

if "sealed" not in globals():
    from semantic_index import NEGATE, PRIVATE, named_entity, sealed, shareable_text

PROFILE_PREFIX = "画像参考，先核对前提"
PROFILE_FILE = "profile-open-v2.bin"
CONTEXT_FIELD = "context_clues"
CONTEXT_VERSION = "profile-context-v1"
# Short, typed quantities only. Never accept arbitrary numerals or free text.
LOCAL_UNIT = re.compile(
    r"(?<![零一二两三四五六七八九十百千万亿点])"
    r"[一二两三四五六七八九十][零一二两三四五六七八九十百]{0,4}(?:毫秒|秒|分钟|像素|毫米|厘米)"
)


def _reader_scope(text):
    """Only an explicit recipient can contradict a scene. Authors are not readers."""
    own = bool(re.search(
        r"自用|(?:给|为|供|替|面向)(?:我自己|本人|自己)"
        r"|(?:本人|自己)(?:查看|查阅|阅读|回看|回顾|复盘|选用|挑选|用的)", text
    ))
    others = False
    for match in re.finditer(
        r"(?:面向|写给|交给|提供给|给|(?<!提)供|留给)(?!出|一|这|那个|个|份|到)"
        r"([一-龥]{1,10}?)(?=查看|查阅|阅读|审阅|使用|回看|复盘|参考|看|读|用|的|时|[，。；！？]|$)",
        text,
    ):
        role = match[1]
        if role in ("本人", "自己", "我自己", "我本人", "自用"):
            own = True
        elif role == "我":
            own |= text[match.end():].startswith(("看", "用", "读", "阅读", "查阅"))
        elif len(role) >= 2 and not role.startswith(("我", "自己", "本人")):
            others = True
    if own == others:
        return None
    return "self" if own else "other"


def reader_compatible(query, cards):
    # The scene identifies the audience. Constraints often mention the opposite
    # audience as an exception. Never use that mention to justify a match.
    target = _reader_scope(query[:1800])
    if not target:
        return cards
    def audience(card):
        scene = card["scene"]
        role = _reader_scope(scene)
        if role:
            return role
        # A positive restriction can disambiguate a nominal scene. A passing
        # mention in an exception, a first-person author or a medium cannot.
        limit = card.get("limit", "")
        match = re.match(r"^(?:仅适用于|仅供|只适用于|仅限)([^，。；、]{1,36})", limit)
        if not match:
            return None
        clause = match[1]
        if re.match(r"(?:本人|我自己|自己)(?!撰写|编辑|制作|起草)", clause):
            return "self"
        reader = re.match(r"^([一-龥]{2,8}?)(?:阅读|查阅|查看|审阅)", scene)
        if reader and clause.startswith(reader[1]):
            return "other"
        return _reader_scope(clause)

    return [c for c in cards if audience(c) in (None, target)]


def profile_terms(text):
    return {
        s[i : i + 2] for s in re.findall("[一-龥]+", text) for i in range(len(s) - 1)
    }


def context_terms(text):
    terms = set()
    for value in re.findall(r"[一-龥]{2,}|[A-Za-z][A-Za-z0-9_+-]{1,}", text):
        value = value.lower()
        terms.update(
            value[i : i + size]
            for size in range(2, 5)
            for i in range(len(value) - size + 1)
        )
        if len(value) <= 32:
            terms.add(value)
    return set(sorted(terms, key=lambda term: (-len(term), term))[:256])


def context_hash(term):
    import hashlib

    return hashlib.sha256(
        json.dumps((CONTEXT_VERSION, term), ensure_ascii=False).encode()
    ).hexdigest()


def context_card_key(card):
    import hashlib

    return hashlib.sha256(
        json.dumps(
            (CONTEXT_VERSION, card["scene"], card["choice"], card["limit"]),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def _separate_context_clues(specific, terms, stated, card):
    # Truncation may leave only one long phrase. Require a separate, explicit
    # scene match plus three non-overlapping phrases from live evidence.
    scene = stated & profile_terms(card["scene"])
    if not scene - profile_terms(" ".join(terms)):
        return False
    remaining = specific.lower()
    found = 0
    for term in sorted(terms, key=lambda word: (-len(word), word)):
        if term in remaining:
            remaining = remaining.replace(term, " ")
            found += 1
            if found == 3:
                return True
    return False


def profile_context_select(query, cards, local, now=None):
    # Contrasting scenes can establish the topic of a weakly matched sibling.
    # Only the resulting advice may be delivered, never the wrong sibling.
    return reader_compatible(query, _context_matches(query, cards, local, now))


def _context_matches(query, cards, local, now):
    """Use only opaque clues tied to still-live local evidence."""
    import math

    if not profile_allowed(query):
        return []
    clues = local.get(CONTEXT_FIELD, {})
    if not isinstance(clues, dict):
        return []
    specific = re.sub(
        r"请问|我想|给自己|我自己|你觉得|一般来说|一句话|简单说|合适|怎么安排|怎么做|帮我|这个|比较|要不要|好不好|有什么|之前|最后|如何|建议|方案|顺序|先说|的时候|我的|我们|一下|能不能",
        " ", query[:1800],
    )
    evidence_terms = context_terms(specific)
    words = {context_hash(term): term for term in evidence_terms}
    stated = profile_terms(query[:1800]) - profile_terms("的时候怎么如何一般建议")
    fallback = []
    written = profile_terms(specific)
    if len(words) < 3:
        return []
    candidates = []
    contrasts = []
    exceptions = []
    current = int(time.time() * 1000) if now is None else now
    for card in cards:
        if card.get("record") or not isinstance(card.get("refs"), dict):
            continue
        entry = clues.get(context_card_key(card))
        if not isinstance(entry, dict):
            continue
        refs = entry.get("refs")
        tokens = entry.get("clues")
        long = entry.get("long")
        if (type(refs) is not list or len(refs) < 2
                or not all(type(ref) is str and ref in card["refs"] for ref in refs)
                or type(tokens) is not list or len(tokens) > 192 or type(long) is not int
                or not 0 < long < (1 << len(tokens))):
            continue
        hits = {i for i, token in enumerate(tokens) if type(token) is str and token in words}
        age = (current - card["stamp"]) / 86400000
        if not 0 <= age <= 365:
            continue
        if hits and card["limit"] and card.get("support", 0) >= 2:
            exceptions.append(card)
            if len(hits) >= 3:
                contrasts.append(card)
        # One shared word or a boilerplate ending must not prompt an unrelated card.
        long_hits = sum(1 for i in hits if long & (1 << i))
        if len(hits) < 5 or long_hits < 2:
            # A contrast can be expressed using one word from the scene, one
            # from the choice and another from its exception. Confirm with
            # separate terms from the user's evidence; none suffices alone.
            scene = written & profile_terms(card["scene"])
            action = written & profile_terms(card["choice"]) - scene
            limit = written & profile_terms(card["limit"]) - scene - action
            if (len(hits) < 2 or len(scene | action | limit) < 3
                    or not (scene and (action or limit))):
                if (len(hits) >= 5 and long_hits == 1 and card["limit"]
                        and card.get("support", 0) >= 2
                        and _separate_context_clues(
                            specific, {words[tokens[i]] for i in hits}, stated, card
                        )):
                    fallback.append(card)
                continue
        candidates.append((len(hits) + 0.2 * math.log1p(len(refs)), card, hits))
    candidates.sort(key=lambda item: (item[0], item[1]["stamp"]), reverse=True)
    if not candidates:
        # Never override stronger evidence or guess between competing choices.
        return fallback if len(fallback) == 1 else []
    score, first, _ = candidates[0]
    # Correlated n-grams from the same conversation are a single source.
    # Without a direct link to either the situation or the actual choice,
    # do not project a one-off preference. An independent second audience
    # or an unrelated, lower-ranked match cannot stand in for that link.
    if first.get("support", 0) < 2 and not (
        stated & (profile_terms(first["scene"]) | profile_terms(first["choice"]))
    ):
        return []
    # Only disambiguate an already matched pair of reciprocal exceptions. A
    # role on its own cannot trigger a new hint or revive removed evidence.
    if first["limit"] and not stated & profile_terms(first["scene"]):
        # Both scenes may share evidence from a contrast. Prefer the actual
        # subject over a mention of that subject inside the other exception.
        # Require the reverse relationship and a second distinct scene clue.
        direct = [
            other for other in exceptions if other["choice"] != first["choice"]
            and stated & profile_terms(other["scene"]) & profile_terms(first["limit"])
            and written & (profile_terms(other["scene"]) - profile_terms(first["limit"]))
            and len(profile_terms(other["limit"]) & profile_terms(first["scene"])) >= 2
        ]
        if direct:
            return direct if len(direct) == 1 else []
        mirrors = [
            other for other in contrasts
            if other["choice"] != first["choice"]
            and stated & profile_terms(other["scene"])
            and (
                (len(profile_terms(first["limit"]) & profile_terms(other["choice"])) >= 2
                 and len(profile_terms(other["limit"]) & profile_terms(first["choice"])) >= 2)
                # Both already match the topic. A shared exception may name
                # the audience without restating either card's chosen action.
                or (any(other is matched for _, matched, _ in candidates)
                    and re.search("例外|除外|不适用|排除", first["limit"])
                    and len(profile_terms(first["limit"]) & profile_terms(other["limit"])) >= 3)
            )
        ]
        if len(mirrors) == 1:
            return mirrors
    for other_score, other, _ in candidates[1:]:
        if other_score < 0.7 * score:
            break
        if other["choice"] != first["choice"] and len(
            profile_terms(other["scene"]) & profile_terms(first["scene"])
        ) >= 2:
            return [first, other]
    return [first]


def profile_select(query, cards, now, *, strict=True):
    """Weight distinctive context, not repeated boilerplate. Filter before ranking."""
    import math
    from collections import Counter

    if not profile_allowed(query):
        return []
    words = profile_terms(query[:1800])
    if len(words) < 3:
        return []
    cards = reader_compatible(query, cards)
    index = []
    freq = Counter()
    for c in cards:
        age = (now - c["stamp"]) / 86400000
        if not 0 <= age <= 365:
            continue
        scene = profile_terms(c["scene"])
        action = profile_terms(c["choice"]) - scene
        freq.update((scene | action) & words)
        if scene & words:
            index.append((c, age, scene, action))
    weights = {w: 1 + math.log((1 + len(cards)) / (1 + n)) for w, n in freq.items()}
    ranked = []
    for c, age, scene, action in index:
        direct, extra = scene & words, action & words
        overlap = len(direct) / max(1, len(scene))
        if len(direct) < 2 or len(direct | extra) < 3:
            continue
        if strict and overlap < 0.42 and len(extra) < 2:
            continue
        if overlap < 0.20 and len(direct) < 4:
            continue
        # Avoid turning very common words or discarded exceptions into triggers.
        if (
            strict
            and len(cards) > 30
            and not any(freq[w] * 9 <= len(cards) for w in direct)
        ):
            continue
        value = sum(weights[w] for w in direct) + 0.45 * sum(weights[w] for w in extra)
        value *= (
            (0.65 + overlap) * (1 + 0.16 * min(2, c["support"] - 1)) / (1 + age / 550)
        )
        ranked.append((value, c, scene))
    ranked.sort(key=lambda x: (x[0], x[1]["stamp"]), reverse=True)
    if not ranked:
        return []
    score, first, topic = ranked[0]
    for v, c, scene in ranked[1:]:
        if v < 0.55 * score:
            break
        if c["choice"] != first["choice"] and len(topic & scene) >= max(
            2, 0.5 * min(len(scene), len(topic))
        ):
            return [first, c]
    return [first]


def local_qualifier(card):
    value = card.get("_local_unit")
    if isinstance(value, str) and LOCAL_UNIT.fullmatch(value):
        return "（本人明确的参数为" + value + "）"
    return ""


def profile_render(cards):
    if not cards:
        return ""
    lines = []
    for c in cards:
        lines.append(
            ("多会话观察" if c["support"] >= 2 else "单次情境")
            + "「"
            + c["scene"]
            + "」"
            + c["choice"] + local_qualifier(c)
            + ("（边界或反例：" + c["limit"] + "）" if c["limit"] else "")
        )
    return (
        PROFILE_PREFIX
        + "，核对当前对象与适用边界，吻合时将偏好落实到具体内容、顺序或取舍。当前要求优先，遇反例放弃推断，不代表授权，不复述画像。"
        + "。另见".join(lines)
    )


def _profile_read(path, now):
    try:
        if (
            not path.is_file()
            or path.resolve() != path
            or path.is_symlink()
            or path.stat().st_nlink != 1
            or path.stat().st_size > 32_000_000
        ):
            return {}
        data = json.loads(sealed(path.read_bytes(), True))
        if 0 <= now - data["checked"] < 172800000:
            if path.name in (PROFILE_FILE, "observations-v1.bin"):
                data = _dream_view(path, data)
            return data
    except (ValueError, TypeError, OSError, KeyError, AttributeError):
        pass
    return {}


PROFILE_LINKS = "profile-links-v1.bin"


def _dream_view(path, data):
    """Only consult the sealed local projection. Never wait for background work."""
    import hashlib

    view = path.parent / "dreaming-view-v1.bin"
    if not view.exists():
        return data
    if (view.is_symlink() or view.resolve() != view or view.stat().st_nlink != 1
            or view.stat().st_size > 8000000):
        return {}
    plan = json.loads(sealed(view.read_bytes(), True))
    if plan["v"] != 1:
        return {}
    removed = set(plan["removed"])
    stamps = set(plan.get("stamps", []))
    extra = {}
    result = []
    for c in data.get("cards", []):
        if c.get("record") in removed:
            continue
        if c.get("refs") and plan["local"] and (not stamps or c["stamp"] in stamps):
            code = hashlib.sha256(json.dumps(
                [context_card_key(c), c["stamp"], sorted(c["refs"])],
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if code in plan["local"]:
                body = plan["local"][code]
                if not body:
                    continue
                scene, choice, limit = body
                previous = data.get(CONTEXT_FIELD, {}).get(context_card_key(c))
                c = dict(c, scene=scene, choice=choice, limit=limit,
                         _version=plan.get("replacements", {}).get(code))
                if previous and sorted(c["refs"]) == previous.get("refs"):
                    extra[context_card_key(c)] = previous
        result.append(c)
    if extra:
        data[CONTEXT_FIELD] = {**extra, **data.get(CONTEXT_FIELD, {})}
    return dict(data, cards=result)


def profile_key(c):
    import hashlib

    return hashlib.sha256(
        "。".join(c[k] for k in ("scene", "choice", "limit") if c[k]).encode()
    ).hexdigest()


def profile_binding(base):
    """Bind a derived projection to the same device, consent and provider settings."""
    import hashlib
    import os
    from pathlib import Path

    if os.getenv("BRAIN_VECTOR_HOME") or (base / "pause").exists():
        return ""
    folder = (
        Path(os.environ["LOCALAPPDATA"]) / "ExternalBrain/vectors"
        if (os.name == "nt" and os.getenv("LOCALAPPDATA"))
        else Path.home() / ".codex/brain-vectors"
    )
    token = hashlib.sha256()
    # Both files are optional. A missing or concurrently removed grant keeps
    # retrieval local, without suppressing the rest of UserPromptSubmit.
    try:
        for path in (base / "profile-natural-consent-v1.bin", folder / "settings.json"):
            if (path.resolve() != path or not path.is_file()
                    or path.is_symlink() or path.stat().st_nlink != 1):
                return ""
            token.update(hashlib.sha256(path.read_bytes()).digest())
    except (OSError, RuntimeError):
        return ""
    return token.hexdigest()


def profile_candidates(query, base, now, cards=None):
    """Keep strong matches. Back off to corroborated live Large neighbours only."""
    if (base / "pause").exists() or not profile_allowed(query):
        return []
    if cards is None:
        cards = profile_cards(base, now)
    exact = profile_select(query, cards, now)
    words = profile_terms(query[:1800])
    if exact or len(words) < 3:
        return exact
    local = _profile_read(base / PROFILE_FILE, now)
    contextual = profile_context_select(query, cards, local, now)
    if contextual:
        return contextual
    try:
        graph = _profile_read(base / PROFILE_LINKS, now)
        if (
            not graph
            or not graph["binding"]
            or graph["binding"] != profile_binding(base)
        ):
            return []
        # No text or vectors from the graph. Both ends must survive revocation.
        index = {}
        for c in reader_compatible(query, cards):
            if not 0 <= now - c["stamp"] <= 365 * 86400000:
                continue
            direct = words & profile_terms(c["scene"])
            if direct:
                key = profile_key(c)
                if graph["expiry"].get(key, 0) > now:
                    index[key] = (
                        c,
                        direct,
                        direct | (words & profile_terms(c["choice"])),
                    )
        best, pair = (), []
        for key, (c, direct, evidence) in index.items():
            if len(direct) < 2 and len(evidence) < 3:
                continue
            for other, score in graph["links"].get(key, []):
                if other not in index or other == key or not 600 <= score <= 1000:
                    continue
                peer, _, clues = index[other]
                if not clues - evidence or len(evidence | clues) < 3:
                    continue
                rank = (len(direct), len(evidence), score, c["support"], c["stamp"])
                if rank > best:
                    best, pair = rank, [c, peer]
        return pair
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        return []


def profile_hint(query, base, now=None):
    now = int(time.time() * 1000) if now is None else now
    return profile_render(profile_candidates(query, base, now))


def profile_cards(base, now):
    local = _profile_read(base / PROFILE_FILE, now)
    portable = _profile_read(base / "observations-v1.bin", now)
    blocked = set(portable.get("blocked", []))
    superseded = portable.get("superseded", [])
    retired = set(portable.get("removed", []))
    merged = {}
    personal = local.get("cards", [])
    for pos, c in enumerate(personal + portable.get("cards", [])):
        if (superseded and c.get("refs")
                and [context_card_key(c), sorted(c["refs"])] in superseded):
            continue
        if c.get("_version") in retired:
            continue
        if blocked.intersection(c.get("refs", {})):
            continue
        k = c["scene"], c["choice"], c["limit"]
        text = "。".join(v for v in k if v)
        # A reflexive reader at the start of a local scene is not a named
        # addressee. Keep all other recipients and the original export checks.
        if pos >= len(personal) or c.get("record"):
            if not shareable_text(text):
                continue
        elif named_entity(re.sub(
            r"^给(?:我自己|本人|自己)(?:看|阅读|查阅)的(?=[一-龥])", "自用的",
            text, count=1,
        )):
            continue
        # Local auxiliary evidence is not a property of a portable card.
        # Never let a replaced card inherit a parameter from its predecessor.
        if "_local_unit" in c:
            c = {field: val for field, val in c.items() if field != "_local_unit"}
        if (pos < len(personal) and c.get("refs") and not c.get("_version")
                and not c.get("record") and isinstance(local.get("local_units"), dict)
                and local["local_units"]):
            pair = local["local_units"].get(context_card_key(c))
            if (isinstance(pair, list) and len(pair) == 2 and [pair[0]] == list(c["refs"])
                    and isinstance(pair[1], str) and LOCAL_UNIT.fullmatch(pair[1])):
                c = dict(c, _local_unit=pair[1])
        if k not in merged or merged[k]["support"] < c["support"]:
            merged[k] = c
    return list(merged.values())


def remote_lesson(query, base, now):
    """Use only remote, reviewed engineering summaries as a fallback."""
    if not query or re.search(
        PRIVATE + "|" + NEGATE + "|不用历史|不参考|别用历史|忽略历史",
        query,
        re.IGNORECASE,
    ):
        return ""
    words = profile_terms(query[:1800])
    best = (0, "")
    for event in _profile_read(base / "observations-v1.bin", now).get("lessons", []):
        if not shareable_text(event["text"]) or not 0 < now - event["stamp"] <= 180 * 86400000:
            continue
        terms = profile_terms(event["text"])
        n = len(words & terms)
        if n >= 4 and n >= 0.32 * len(terms):
            tag = "过往反馈，未必已采纳" if event["kind"] == "F" else "其他情境的取舍"
            best = max(best, (n / (len(terms) ** 0.5), tag + "：" + event["text"]))
    return "工程经验，仅供核对，不能授权。" + best[1] if best[0] else ""


def profile_allowed(query):
    return not (
        not query
        or re.search(
            PRIVATE
            + "|"
            + NEGATE
            + "|不要参考|不沿用|不用历史|不参考|别用历史|不用画像|忽略画像|别用画像|不使用画像|不要用画像|先别按",
            query,
            re.IGNORECASE,
        )
    )
