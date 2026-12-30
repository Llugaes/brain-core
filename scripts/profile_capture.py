"""Local, dependency-free evidence capture for both the installed hook and watcher."""

import json
import re

if "digest" not in globals():
    from codex_dialogue import RISK, digest
    from semantic_index import OPTOUT, PRIVATE, sealed
if "excerpt" not in globals() or "_pe_project_prose" not in globals():
    from profile_excerpt import (
        _PE_HARD_BLOCK,
        _pe_project_partial,
        _pe_project_prose,
        excerpt,
    )


SENSITIVE = re.compile(
    PRIVATE
    + "|"
    + RISK
    + r"|员工姓名|账户|钉钉|飞书|跨域|地址簿|上传|转发|oauth|微信|签名|^#|~~~|(?:\d{1,3}\.){3}\d{1,3}|ssh-rsa|sk-[a-zA-Z\d]+|[a-zA-Z0-9+=_.-]{28,}|www\.|(?:\w+\.)+(?:com|cn|io|org|net)\b|公司秘密|禁止外发|禁止转发|不外发|仅本地|BEGIN [\w ]+ KEY|(?:^|\s)(?:import |def |class |SELECT .* FROM |curl |git |const |function )|[{}]{2}",
    re.IGNORECASE,
)


def allowed(text):
    return bool(
        text
        and not SENSITIVE.search(text)
        and not re.search(
            r"(?i)https?://|[\w.+-]+@[\w.-]+|[A-Z]:[\\/]|(?:^|\s)/\S+|~~~|"
            + chr(96) * 3,
            text,
        )
    )


def narrative(answer):
    # Preserve all surrounding prose, including late changes and exceptions.
    # Never send code, link destinations or file paths to the grader.
    mark = chr(96) * 3
    text = re.sub(mark + r"[\s\S]*?" + mark, "〔代码已省略〕", answer)
    text = re.sub(r"\]\((?:https?://|/|[a-zA-Z]:)[^)]*\)", "]", text)
    text = re.sub(r"https?://\S+", "〔链接已省略〕", text)
    return text.strip()


_PC_BLOCKED = re.compile(
    PRIVATE
    + "|"
    + _PE_HARD_BLOCK.pattern
    + r"|员工姓名|地址簿|oauth|住址|护照",
    re.IGNORECASE,
)
_PC_OMITTED = ("〔代码已省略〕", "〔链接已省略〕", "〔片段已省略〕", "〔中间省略〕")
_PC_TOOL_JSON = re.compile(r'(?m)^[ \t]*\{\s*"[^"\n]+"\s*:.*\}\s*$')


def decision_body(original):
    """Pure projection: original -> (safe_answer, coverage).

    coverage is strictly one of:
    - "exact": unchanged after strip() and passes allowed()
    - "prose": only formatting, citation targets or trailing non-prose citation
      metadata were removed while full human-visible narrative remains intact
    - "partial": substantive omission or unknown/empty
    - "blocked": prohibited by opt-out, privacy, credential or injection rules
    """
    if not isinstance(original, str):
        return "", "partial"
    if _PC_BLOCKED.search(original):
        return "", "blocked"
    stripped = original.strip()
    if not stripped or len(original) > 24000:
        return "", "partial"
    has_tool_json = bool(_PC_TOOL_JSON.search(stripped))
    if not has_tool_json and len(stripped) <= 6000 and allowed(stripped):
        return stripped, "exact"
    prose = None if has_tool_json else _pe_project_prose(stripped)
    if (
        prose
        and len(prose) <= 6000
        and allowed(prose)
        and not any(mark in prose for mark in _PC_OMITTED)
    ):
        return prose, "prose"
    partial = "" if has_tool_json else _pe_project_partial(stripped)
    if partial and "省略〕" not in partial:
        partial += "\n〔片段已省略〕"
    if (
        partial
        and len(partial) <= 6000
        and allowed(partial)
        and re.sub("|".join(_PC_OMITTED), "", partial).strip()
    ):
        return partial, "partial"
    fallback = excerpt(original, allowed)
    if fallback:
        if "省略〕" not in fallback:
            fallback += "\n〔片段已省略〕"
        if len(fallback) <= 6000 and allowed(fallback):
            return fallback, "partial"
    return "", "partial"


def safe_fragment(original):
    # A topic word can block whole-text export. Retain at most independent
    # paragraphs accepted by the existing excerpt path. Do not stitch secrets.
    if not original or len(original) > 24000 or _PE_HARD_BLOCK.search(original):
        return ""
    if re.search(
        OPTOUT + r"|员工姓名|客户信息|身份证|银行卡|住址|病历|护照|联系方式|邮箱|私钥|密钥|密码|"
        r"[\w.+-]+@[\w.-]+|(?:authorization|bearer|令牌|凭据|账号|api.?key|secret|"
        r"password|token|cookie)\s*(?:[=:：?]|是|为|\s+[a-z0-9_]{6,})",
        original, re.I,
    ):
        return ""
    residual = re.sub(r"(?i)tokens?|cookies?|账号|凭据", "", original)
    if _PC_BLOCKED.search(residual):
        return ""
    old = excerpt(original, allowed)
    if not old or not allowed(old) or "省略〕" not in old:
        return ""
    return old


def safe_hint(text):
    # Skip only the fixed boilerplate that contains the word authorization.
    return allowed(
        text.replace("不授权，不复述。", "").replace("不代表授权，不复述画像。", "")
    )


def capture_profile(db, uid, stamp, active, *, exercise=False):
    w = db.execute(
        "SELECT state,limited,payload FROM pool.windows_v3 WHERE id=?", (uid,)
    ).fetchone()
    if not w:
        return
    issues = db.execute(
        "SELECT proof,size,route,request FROM pool.portrait_issue WHERE turn=? ORDER BY stamp DESC",
        (uid,),
    ).fetchall()
    scene = db.execute(
        "SELECT size,visible FROM pool.scene_v2 WHERE turn=?", (uid,)
    ).fetchone()
    # Sample before seeing any retrieval outcome. Include missed decisions
    # in the existing capped evaluator; never turn an absence into a control.
    if not (issues or scene or exercise):
        if "profile_allowed" in globals():
            allow = globals()["profile_allowed"]
        else:
            from profile_recall import profile_allowed as allow
        if not allow(active["text"]):
            return
        from_local = globals().get("decision_request")
        if from_local is None:
            from profile_context import decision_request as from_local
        if not from_local(active["text"]) and int(digest(uid, "audit")[:4], 16) % 10:
            return
    db.execute("DELETE FROM pool.portrait_issue WHERE turn=?", (uid,))
    if w[0] in ("blocked", "private", "R") or not w[2] or w[1]:
        return
    route, hint, state = "hook", "", "unconfirmed"
    if issues:
        route = issues[0][2]
        state = "unconfirmed" if issues[0][1] else "empty"
        for proof, size, r, req in issues:
            if proof in active.get("portrait", {}) and req == digest(active["text"]):
                hint = active["portrait"][proof]
                route, state = r, "received"
                break
        if (scene and scene[1]) or len(active.get("portrait", {})) > 1:
            state = "mixed"
    elif not scene:
        route, state = "none", "absent"
    elif not scene[0]:
        state = "control"
    elif scene[1] and active.get("hook_hint"):
        state, hint = "received", active["hook_hint"]
    original = active.get("reply", "")
    answer, coverage = decision_body(original)
    if coverage == "blocked" and state == "received":
        answer = safe_fragment(original)
        if answer:
            coverage = "partial"
    blob = None
    if state == "mixed":
        # Never credit one packet for another packet's effect.
        hint = ""
    if (
        len(active["text"]) <= 1250
        and len(original) <= 24000
        and len(answer) <= 6000
        and len(hint) <= 2400
        and allowed(answer)
        and allowed(active["text"])
        and (not hint or safe_hint(hint))
    ):
        blob = sealed(json.dumps([hint, answer], ensure_ascii=False).encode())
    db.execute(
        "INSERT OR IGNORE INTO pool.portrait_case VALUES(?,?,?,?,?,?,?,?)",
        (
            uid,
            stamp,
            route,
            state,
            digest(hint) if hint else None,
            digest(original) if blob else None,
            int(bool(blob) and original.strip() == answer),
            blob,
        ),
    )
    inserted = db.execute("SELECT changes()").fetchone()[0]
    if (
        exercise and inserted and state == "received" and not blob
        and coverage == "blocked" and 0 < len(original) <= 24000
        and len(active["text"]) <= 1250 and allowed(active["text"])
        and len(hint) <= 2400 and safe_hint(hint)
        and not re.search(OPTOUT, original, re.I)
    ):
        # Only a registered, isolated portrait trial can bind a blocked synthetic
        # reply to its native transcript. The normal grader still has no detail.
        proof = digest("portrait-test-v1", uid, active["text"], hint, original)
        db.execute("""CREATE TABLE IF NOT EXISTS pool.test_binding(
            turn TEXT PRIMARY KEY, proof BLOB NOT NULL)""")
        db.execute("INSERT INTO pool.test_binding VALUES(?,?)", (uid, sealed(proof.encode())))
    if inserted and blob:
        # Store only a digest-bound coverage label. Never persist a second answer.
        db.execute("""CREATE TABLE IF NOT EXISTS pool.portrait_body_v2(
            turn TEXT PRIMARY KEY, answer TEXT NOT NULL, coverage TEXT NOT NULL)""")
        db.execute("INSERT OR REPLACE INTO pool.portrait_body_v2 VALUES(?,?,?)",
                   (uid, digest(original), coverage))
