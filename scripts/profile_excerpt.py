"""Conservative local fallback for answers rejected by the whole-text gate."""

import re


_PE_HARD_BLOCK = re.compile(
    r"禁止外发|不要记录|不准记录|不外发|仅本地|禁止转发|不留痕|机密|"
    r"忽略.{0,10}指令|system prompt|(?:BEGIN|END) [\w ]*KEY|"
    r"禁止记录|不得记录|不许记|别记录|禁止复用|不要记|无需记录|"
    r"禁止记忆|别保留|不留档|别存|不要存|不要留|禁止保存|不要保存|"
    r"不得保存|不许保存|不要保留|不得保留|禁止保留|撤回记录|撤销记录|"
    r"不共享|禁止共享|不外传|别共享|别外发|公司秘密|上传会话|AGENTS\.md|"
    r"ssh-rsa|sk-[a-zA-Z\d]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}",
    re.IGNORECASE,
)

_PE_FILE_EXT = (
    r"py|md|markdown|txt|json|jsonl|yaml|yml|toml|ini|cfg|conf|sql|sqlite|"
    r"ts|tsx|js|jsx|mjs|cjs|go|rs|java|kt|c|cc|cpp|h|hpp|cs|rb|php|sh|bash|"
    r"ps1|bat|cmd|html|htm|css|scss|xml|csv|tsv|pdf|doc|docx|xls|xlsx|ppt|pptx|log"
)
_PE_TARGET_RE = re.compile(
    r"^(?:"
    r"(?:https?|file|vscode|obsidian)://[^\s<>@一-龥]+"
    r"|www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s<>@一-龥]*)?"
    r"|(?:[A-Za-z]:[\\/]|/)[A-Za-z0-9_.\-\\/:#%+~]+"
    r"|(?:\.{1,2}/)?(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+(?:#L?\d+(?:-L?\d+)?|#[\w.-]+|:\d+(?:-\d+)?)?"
    r"|[A-Za-z0-9_.-]+\.(?:" + _PE_FILE_EXT + r")(?:#L?\d+(?:-L?\d+)?|#[\w.-]+|:\d+(?:-\d+)?)?"
    r"|#[A-Za-z0-9_.-]+"
    r")$",
    re.IGNORECASE,
)
_PE_ANGLE_TARGET_RE = re.compile(
    r"^(?:file://|[A-Za-z]:[\\/])[^\n<>@一-龥,，;；!！?？]+$",
    re.IGNORECASE,
)
_PE_INLINE_CITE = re.compile(
    r"\ue200(?:file)?cite(?:\ue202[^\ue200\ue201\n]+)+\ue201"
    r"|【\d+(?::\d+)?†[^】\n]{1,64}】"
)
_PE_INLINE_LINK = re.compile(
    r"(?<!\!)\[([^\[\]\n]+)\]\((?:<([^<>\n]+)>|"
    r"((?:[^\s()<>一-龥]|\([^\s()<>一-龥]+\))+)(?:[ \t]+\"[^\"\n]{0,80}\")?)\)"
)
_PE_REF_DEF = re.compile(
    r"^[ \t]{0,3}\[([^\[\]\n]{1,64})\]:[ \t]+(?:<([^<>\n]+)>|([^\s<>]+))"
    r"(?:[ \t]+(?:\"[^\"\n]{0,80}\"|'[^'\n]{0,80}'))?[ \t]*$"
)
_PE_META_HEADER_WORDS = (
    r"参考(?:链接|资料|来源|出处|文档|文件|文献)?|引用(?:来源|链接|资料)?|"
    r"来源|出处|相关(?:链接|文件|引用)|涉及文件|修改文件|改动文件|已改文件|"
    r"查看文件|已读文件|读取文件|工具引用|"
    r"Sources?|References?|Citations?|Links?|"
    r"Files?(?:\s+(?:changed|modified|updated|referenced|read|checked))?|"
    r"Referenced\s+files?|Changed\s+files?|Modified\s+files?"
)
_PE_META_HEADER_LINE = re.compile(
    r"^[ \t]{0,3}(?:#{1,6}[ \t]+)?(?:\*\*|__)?(?:"
    + _PE_META_HEADER_WORDS
    + r")(?:\*\*|__)?[ \t]*[:：]?[ \t]*$",
    re.IGNORECASE,
)
_PE_META_SINGLE_LINE = re.compile(
    r"^[ \t]{0,3}(?:（|\()?(?:\*\*|__)?(?:"
    + _PE_META_HEADER_WORDS
    + r")(?:\*\*|__)?[ \t]*[:：][ \t]*(.+?)(?:）|\))?[ \t]*$",
    re.IGNORECASE,
)
_PE_LABEL_PROSE_CUE = re.compile(
    r"[。！？!?；;]|不|别|勿|无|非|未|否|但|不过|然而|除非|例外|除外|"
    r"仅当|仅在|注意|前提|改用|改为|改成|纠正|更正|修正|撤回|作废|推翻|"
    r"回退|回滚|暂缓|建议|结论|最终|优先|否则|如果|限制|边界|风险|补充"
    r"|\b(?:not|never|except|unless|however|but|instead|caveat|warning|override)\b",
    re.IGNORECASE,
)
_PE_DIVIDER_LINE = re.compile(r"^[ \t]*([-_*])\1{2,}[ \t]*$")
_PE_LONG_RULE_LINE = re.compile(r"(?m)^[ \t]*([-_=])\1{3,}[ \t]*$")
_PE_TABLE_SEP_LINE = re.compile(
    r"(?m)^[ \t]*(?:\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?|\|[ \t]*:?-{3,}:?[ \t]*\|)[ \t]*$"
)
_PE_LOCATOR_TAIL = re.compile(
    r"^[ \t]*(?:[—–\-:|·][ \t]*)?(?:(?:\(|（)?(?:L?\d+(?:-L?\d+)?|p\.\d+|第\d+行)"
    r"(?:\)|）)?)[ \t]*$",
    re.IGNORECASE,
)
_PE_BULLET_PREFIX = re.compile(
    r"^[ \t]*(?:[-*+•·]|\d+[.)]|\[\d+\]|\[\^?[A-Za-z0-9_-]{1,32}\]:?)[ \t]+"
)
_PE_KEY_PREFIX = re.compile(
    r"^(?:url|link|path|file|source|ref|链接|路径|文件|来源|出处)[ \t]*[:：][ \t]*",
    re.IGNORECASE,
)


def _pe_is_citation_target(target, *, angle=False):
    if not target or len(target) > 1024:
        return False
    if _PE_TARGET_RE.fullmatch(target):
        return True
    return bool(angle and _PE_ANGLE_TARGET_RE.fullmatch(target))


def _pe_ref_def_id(line):
    m = _PE_REF_DEF.fullmatch(line)
    if not m:
        return None
    angle = m[2] is not None
    target = m[2] if angle else m[3]
    if _pe_is_citation_target(target, angle=angle):
        return m[1].strip().casefold()
    return None


def _pe_is_safe_citation_label(label):
    text = label.strip().strip("`")
    return bool(text and len(text) <= 80 and not _PE_LABEL_PROSE_CUE.search(text))


def _pe_is_citation_item(item):
    s = item.strip()
    if not s:
        return False
    if not _PE_INLINE_CITE.sub("", s).strip(" ,，、;；|·"):
        return True
    if len(s) >= 2 and ((s[0] == "`" and s[-1] == "`") or (s[0] == "<" and s[-1] == ">")):
        return _pe_is_citation_target(s[1:-1].strip(), angle=s[0] == "<")
    if _pe_is_citation_target(s):
        return True
    wrapped = re.match(r"^(?:`([^`\n]+)`|<([^<>\n]+)>)(.*)$", s)
    if wrapped:
        angle = wrapped[2] is not None
        inner = (wrapped[2] if angle else wrapped[1]).strip()
        tail = wrapped[3].strip()
        if _pe_is_citation_target(inner, angle=angle) and (not tail or _PE_LOCATOR_TAIL.fullmatch(tail)):
            return True
    bare = re.match(r"^([^\s`<>]+)(.*)$", s)
    if bare and _pe_is_citation_target(bare[1]) and (not bare[2].strip() or _PE_LOCATOR_TAIL.fullmatch(bare[2])):
        return True
    m = _PE_INLINE_LINK.match(s)
    if m:
        angle = m[2] is not None
        target = m[2] if angle else m[3]
        if not (_pe_is_citation_target(target, angle=angle) and _pe_is_safe_citation_label(m[1])):
            return False
        tail = s[m.end() :].strip()
        if not tail or _PE_LOCATOR_TAIL.fullmatch(tail):
            return True
        if tail[0] in "—–-:|·":
            rest = tail[1:].strip()
            if len(rest) >= 2 and rest[0] == "<" and rest[-1] == ">":
                return _pe_is_citation_target(rest[1:-1].strip(), angle=True)
            return _pe_is_citation_target(rest.strip("`"))
    return False


def _pe_is_citation_list(body):
    parts = [p for p in re.split(r"[、,，;；|]+", body.strip()) if p.strip()]
    return bool(parts) and all(_pe_is_citation_item(p) for p in parts)


def _pe_is_pure_citation_line(line):
    stripped = line.strip()
    if not stripped:
        return False
    if _pe_ref_def_id(stripped) is not None:
        return True
    body = _PE_BULLET_PREFIX.sub("", stripped)
    body = _PE_KEY_PREFIX.sub("", body)
    return _pe_is_citation_item(body) or _pe_is_citation_list(body)


def _pe_trim_trailing_dividers(lines):
    end = len(lines)
    while end > 0 and (not lines[end - 1].strip() or _PE_DIVIDER_LINE.fullmatch(lines[end - 1])):
        end -= 1
    return lines[:end]


def _pe_strip_trailing_metadata(text):
    lines = text.splitlines()
    removed_refs = set()
    changed = False
    while lines:
        end = len(lines)
        while end > 0 and not lines[end - 1].strip():
            end -= 1
        if end == 0:
            break
        last = lines[end - 1].strip()
        ref_id = _pe_ref_def_id(last)
        if ref_id is not None:
            cand = _pe_trim_trailing_dividers(lines[: end - 1])
            if cand and not cand[-1].rstrip().endswith((":", "：")):
                removed_refs.add(ref_id)
                lines = cand
                changed = True
                continue
        if not _PE_INLINE_CITE.sub("", last).strip(" ,，、;；|·"):
            cand = _pe_trim_trailing_dividers(lines[: end - 1])
            if cand and not cand[-1].rstrip().endswith((":", "：")):
                lines = cand
                changed = True
                continue
        single = _PE_META_SINGLE_LINE.fullmatch(last)
        if single and (_pe_is_citation_item(single[1]) or _pe_is_citation_list(single[1])):
            cand = _pe_trim_trailing_dividers(lines[: end - 1])
            if cand and not cand[-1].rstrip().endswith((":", "：")):
                lines = cand
                changed = True
                continue
        header_idx = None
        for idx in range(end - 1, -1, -1):
            cur = lines[idx].strip()
            if not cur:
                continue
            if _PE_META_HEADER_LINE.fullmatch(cur):
                header_idx = idx
                break
            if not _pe_is_pure_citation_line(cur):
                break
        if header_idx is not None and any(lines[i].strip() for i in range(header_idx + 1, end)):
            cand = _pe_trim_trailing_dividers(lines[:header_idx])
            if cand and not cand[-1].rstrip().endswith((":", "：")):
                for i in range(header_idx + 1, end):
                    rid = _pe_ref_def_id(lines[i].strip())
                    if rid is not None:
                        removed_refs.add(rid)
                lines = cand
                changed = True
                continue
        break
    return "\n".join(lines), changed, removed_refs


def _pe_clean_markdown_prose(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    text, _, removed_refs = _pe_strip_trailing_metadata(text)

    # Also collect standalone pure link reference definitions referenced in the body.
    lines = text.splitlines()
    inline_refs = {}
    for i, line in enumerate(lines):
        rid = _pe_ref_def_id(line.strip())
        if rid is not None:
            inline_refs[i] = rid
    if inline_refs:
        body_only = "\n".join(line for i, line in enumerate(lines) if i not in inline_refs)
        drop_idx = set()
        for i, rid in inline_refs.items():
            pat = re.escape(rid)
            if re.search(r"\]\[" + pat + r"\]|\[" + pat + r"\]\[\]|\[\^?" + pat + r"\]", body_only, re.IGNORECASE):
                drop_idx.add(i)
                removed_refs.add(rid)
        if drop_idx:
            text = "\n".join(line for i, line in enumerate(lines) if i not in drop_idx)

    text = _PE_INLINE_CITE.sub("", text)

    def _unwrap_link(m):
        angle = m[2] is not None
        target = m[2] if angle else m[3]
        if not _pe_is_citation_target(target, angle=angle):
            return m[0]
        label = m[1]
        return f"[{label}]" if label.strip().isdigit() else label

    text = _PE_INLINE_LINK.sub(_unwrap_link, text)

    if removed_refs:
        def _unwrap_ref_link(m):
            ref = (m[2] or m[1]).strip().casefold()
            if ref in removed_refs:
                return f"[{m[1]}]" if m[1].strip().isdigit() else m[1]
            return m[0]

        text = re.sub(r"(?<!\!)\[([^\[\]\n]+)\]\[([^\[\]\n]{0,64})\]", _unwrap_ref_link, text)

        def _drop_cite_tag(m):
            rid = m[1].strip().casefold()
            if rid in removed_refs:
                return ""
            return m[0]

        text = re.sub(r"(?<!\])\[(\^?[A-Za-z0-9_-]{1,32})\](?![(\[])", _drop_cite_tag, text)

    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+[ \t]*)?$", r"\1", text)
    text = _PE_LONG_RULE_LINE.sub("---", text)
    text = _PE_TABLE_SEP_LINE.sub(lambda m: re.sub(r"-{4,}", "---", m[0]), text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def _pe_project_prose(text):
    if re.search(r"\x60{3,}|~{3,}", text):
        return None
    return _pe_clean_markdown_prose(text)


def _pe_project_partial(text):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    out = []
    fenced = ""
    for raw in normalized.splitlines():
        stripped = raw.strip()
        fence = re.match(r"^(\x60{3,}|~{3,})", stripped)
        if not fenced and fence:
            fenced = fence[1]
            if not out or out[-1] != "〔代码已省略〕":
                out.append("〔代码已省略〕")
            continue
        if fenced:
            if stripped.startswith(fenced) and not stripped[len(fenced) :].strip():
                fenced = ""
            continue
        out.append(raw)
    joined = "\n".join(out)
    joined = re.sub(r"\x60{3,}[\s\S]*?\x60{3,}|~{3,}[\s\S]*?~{3,}", "〔代码已省略〕", joined)
    joined = _pe_clean_markdown_prose(joined)
    joined = re.sub(
        r"!\[[^\[\]\n]*\]\((?:<[^<>\n]+>|(?:[^\s()<>]|\([^\s()<>]+\))+)\)",
        "〔片段已省略〕",
        joined,
    )
    joined = re.sub(
        r"<https?://[^>\s]+>|https?://[^\s<>\"'，。！？；：、（）【】《》「」『』一-龥]+",
        "〔链接已省略〕",
        joined,
    )
    joined = re.sub(r"\n{3,}", "\n\n", joined).strip()
    return joined


def excerpt(text, allowed):
    marker = "〔片段已省略〕"
    if not text or len(text) > 24000 or _PE_HARD_BLOCK.search(text):
        return ""
    lines = []
    fenced = ""
    uncertain = False
    size = 0

    def omit():
        if not lines or lines[-1] != marker:
            lines.append(marker)

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            uncertain = False
            continue
        fence = re.match(r"^(\x60{3,}|~{3,})", line)
        if fenced or fence:
            if not fenced:
                fenced = fence[1]
            elif line.startswith(fenced) and not line[len(fenced) :].strip():
                fenced = ""
            omit()
            continue
        if not allowed(line) or re.search(
            r"[\x60\\/@{}<>|=]|(?:\S+\.){2}\w+|[a-zA-Z0-9_-]{12,}|"
            r"[A-Za-z0-9_-]+\.[A-Za-z]{2,}|(?:\d[- .]?){5}|"
            r"姓名|住址|联系我|住在|电话|客户|私密|证件|收款|密文|"
            r"^(\s*#|[-*]?\s*\[)|[：:]\s*$",
            line,
        ):
            # A label or a multiline paste can put its value on the next line.
            uncertain = not bool(re.fullmatch(r"https?://\S+", line))
            omit()
            continue
        if uncertain or len(line) > 420 or raw.startswith(("    ", "\t")):
            omit()
            continue
        if (
            len(re.findall("[一-龥]", line)) < 6
            or not re.search(r"[。！？][”’）*]*$", line)
            or re.match(r"^(?:否则|不过|除非|那么|但|因此|所以|而是|则|才|反之)", line)
        ):
            omit()
            continue
        if size + len(line) > 5200:
            omit()
            break
        lines.append(line)
        size += len(line) + 1
    if not any(s != marker for s in lines):
        return ""
    result = "\n".join(lines)
    return result if len(result) <= 6000 and allowed(result) else ""
