from __future__ import annotations

import hashlib
import ipaddress
import json
import posixpath
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import (
    SplitResult,
    parse_qsl,
    quote,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)
from xml.parsers import expat

MAX_BYTES = 4 * 1024 * 1024

_ATOM_NS = "http://www.w3.org/2005/Atom"
_CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_DCTERMS_NS = "http://purl.org/dc/terms/"
_XML_NS = "http://www.w3.org/XML/1998/namespace"
_XML_BASE_ATTR = f"{{{_XML_NS}}}base"
_IANA_ALTERNATE_REL = "http://www.iana.org/assignments/relation/alternate"

_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.?$"
)
_PCT_RE = re.compile(r"%([0-9A-Fa-f]{2})")
_RSS2_VER_RE = re.compile(r"2\.0(?:\.\d+)?")
_META_CHARSET_RE = re.compile(
    r"""<meta\b[^>]*?(?:charset\s*=\s*["']?\s*([A-Za-z0-9._-]+)|content\s*=\s*["'][^"']*?charset\s*=\s*([A-Za-z0-9._-]+))""",
    re.IGNORECASE,
)
_PAGE_SLUG_RE = re.compile(r"^page[-_]?\d+(?:\.html?)?$")
_DIGITS_PAGE_RE = re.compile(r"^\d+(?:\.html?)?$")
_YEAR_RE = re.compile(r"^(?:199\d|20\d\d)$")
_MONTH_RE = re.compile(r"^(?:0[1-9]|1[0-2])$")
_DAY_RE = re.compile(r"^(?:0[1-9]|[12]\d|3[01])$")

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_PATH_SAFE = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~!$&'()*+,;=:@/"
)

_TRACKING_EXACT = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "msclkid",
        "mc_cid",
        "mc_eid",
    }
)

_NON_ARTICLE_EXTS = frozenset(
    {
        # Documents and data attachments
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".rtf",
        ".epub",
        ".mobi",
        ".csv",
        ".tsv",
        ".txt",
        ".ics",
        ".vcf",
        # Archives, packages, binaries, checksums/signatures
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".zst",
        ".7z",
        ".rar",
        ".exe",
        ".dmg",
        ".pkg",
        ".deb",
        ".rpm",
        ".apk",
        ".msi",
        ".bin",
        ".iso",
        ".whl",
        ".egg",
        ".jar",
        ".war",
        ".sig",
        ".asc",
        ".sha256",
        ".sha512",
        ".md5",
        # Images
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".bmp",
        ".avif",
        ".tif",
        ".tiff",
        ".heic",
        # Audio / Video
        ".mp3",
        ".wav",
        ".ogg",
        ".oga",
        ".m4a",
        ".aac",
        ".flac",
        ".opus",
        ".mp4",
        ".m4v",
        ".webm",
        ".mov",
        ".avi",
        ".mkv",
        ".ogv",
        # Web assets, fonts, feeds, structured files
        ".css",
        ".js",
        ".mjs",
        ".cjs",
        ".map",
        ".wasm",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".xml",
        ".rss",
        ".atom",
        ".json",
        ".jsonp",
        ".yaml",
        ".yml",
        ".toml",
        ".rdf",
        ".opml",
    }
)

_INDEX_FILENAMES = frozenset(
    {"index.html", "index.htm", "index.shtml", "index.php", "default.html"}
)
_NAV_SECTION_SEGMENTS = frozenset(
    {
        "page",
        "pages",
        "tag",
        "tags",
        "category",
        "categories",
        "topic",
        "topics",
        "label",
        "labels",
        "author",
        "authors",
        "archive",
        "archives",
        "feed",
        "feeds",
        "rss",
        "atom",
    }
)
_NAV_LEAF_SEGMENTS = frozenset(
    {
        "index",
        "default",
        "search",
        "sitemap",
        "about",
        "contact",
        "privacy",
        "terms",
        "subscribe",
        "newsletter",
        "login",
        "signin",
        "signup",
        "register",
    }
)
_NAV_REL_TOKENS = frozenset(
    {
        "next",
        "prev",
        "previous",
        "first",
        "last",
        "home",
        "index",
        "contents",
        "up",
        "top",
        "tag",
        "category",
        "author",
        "search",
        "help",
        "license",
        "privacy-policy",
        "terms-of-service",
    }
)
_NAV_ROLES = frozenset({"navigation", "banner", "contentinfo", "menu", "menubar"})
_NAV_CLASSES = frozenset(
    {
        "pagination",
        "pager",
        "breadcrumb",
        "breadcrumbs",
        "navbar",
        "topnav",
        "sidenav",
        "site-nav",
        "main-nav",
        "nav-links",
    }
)
_NAV_QUERY_KEYS = frozenset({"page", "paged", "offset", "cursor", "sort", "order"})

_HTML_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_HTML_CONTENT_CONTAINERS = frozenset({"main", "article", "section"})
_HTML_RECOGNIZED_TAGS = frozenset(
    {
        "html",
        "head",
        "body",
        "title",
        "meta",
        "link",
        "base",
        "style",
        "script",
        "main",
        "article",
        "section",
        "header",
        "footer",
        "nav",
        "aside",
        "div",
        "span",
        "p",
        "a",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "tr",
        "td",
        "th",
        "form",
        "button",
        "input",
        "label",
        "img",
        "figure",
        "figcaption",
        "time",
        "blockquote",
        "pre",
        "code",
        "strong",
        "em",
        "small",
        "br",
        "hr",
    }
)
_NON_HTML_ROOT_TAGS = frozenset(
    {
        "rss",
        "feed",
        "rdf:rdf",
        "rdf",
        "urlset",
        "sitemapindex",
        "opml",
        "svg",
        "plist",
        "xml",
    }
)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _has_forbidden_url_chars(text: str) -> bool:
    return any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in text)


def _normalize_percent_encoding(text: str, safe: str) -> str:
    out: list[str] = []
    pos = 0
    for match in _PCT_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            out.append(quote(text[pos:start], safe=safe))
        val = int(match.group(1), 16)
        ch = chr(val)
        if val < 0x80 and ch in _UNRESERVED:
            out.append(ch)
        else:
            out.append(f"%{val:02X}")
        pos = end
    if pos < len(text):
        out.append(quote(text[pos:], safe=safe))
    return "".join(out)


def _remove_dot_segments(path: str) -> str:
    if not path:
        return "/"
    buf = path
    out: list[str] = []
    while buf:
        if buf.startswith("../"):
            buf = buf[3:]
        elif buf.startswith("./"):
            buf = buf[2:]
        elif buf.startswith("/./"):
            buf = "/" + buf[3:]
        elif buf == "/.":
            buf = "/"
        elif buf.startswith("/../"):
            buf = "/" + buf[4:]
            if out:
                out.pop()
        elif buf == "/..":
            buf = "/"
            if out:
                out.pop()
        elif buf in (".", ".."):
            buf = ""
        else:
            idx = buf.find("/", 1) if buf.startswith("/") else buf.find("/")
            if idx == -1:
                out.append(buf)
                buf = ""
            else:
                out.append(buf[:idx])
                buf = buf[idx:]
    res = "".join(out)
    return res if res.startswith("/") else "/" + res


def _normalize_netloc(parts: SplitResult) -> str | None:
    netloc = parts.netloc
    if (
        not netloc
        or "@" in netloc
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None

    host = parts.hostname
    if not host:
        return None
    if _has_forbidden_url_chars(host):
        return None

    if "[" in netloc or "]" in netloc:
        if not netloc.startswith("[") or ":" not in host:
            return None
        try:
            ip = ipaddress.IPv6Address(host)
        except ValueError:
            return None
        norm_host = f"[{ip.compressed}]"
    else:
        if ":" in host:
            return None
        try:
            norm_host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
        if (
            not norm_host
            or len(norm_host) > 253
            or not _HOSTNAME_RE.fullmatch(norm_host)
        ):
            return None

    if port is None or port == 443:
        return norm_host
    return f"{norm_host}:{port}"


def _is_tracking_param(name: str) -> bool:
    low = name.lower()
    return low.startswith("utm_") or low in _TRACKING_EXACT


def _normalize_https_url(
    raw_url: str,
    base_url: str | None = None,
) -> tuple[str, str, str, str] | None:
    if not isinstance(raw_url, str):
        return None
    s = raw_url.strip()
    if not s or s.startswith("#") or _has_forbidden_url_chars(s):
        return None

    try:
        resolved = urljoin(base_url, s) if base_url is not None else s
    except ValueError:
        return None
    if _has_forbidden_url_chars(resolved):
        return None

    try:
        parts = urlsplit(resolved)
    except ValueError:
        return None
    if parts.scheme.lower() != "https":
        return None

    norm_netloc = _normalize_netloc(parts)
    if norm_netloc is None:
        return None

    raw_path = parts.path or "/"
    norm_path = _remove_dot_segments(_normalize_percent_encoding(raw_path, _PATH_SAFE))

    if parts.query:
        pairs = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _is_tracking_param(k)
        ]
        pairs.sort(key=lambda kv: kv[0])
        norm_query = urlencode(pairs, doseq=False, quote_via=quote)
    else:
        norm_query = ""

    canonical = urlunsplit(("https", norm_netloc, norm_path, norm_query, ""))
    return canonical, norm_netloc, norm_path, norm_query


def _validate_data(data: bytes) -> None:
    if not isinstance(data, bytes):
        raise TypeError("data must be bytes")
    if not data or not data.strip():
        raise ValueError("empty document")
    if len(data) > MAX_BYTES:
        raise ValueError("document exceeds maximum allowed size")


def _validate_base_url(url: str) -> tuple[str, str, str, str]:
    if not isinstance(url, str) or url != url.strip() or not url:
        raise ValueError("invalid base url")
    norm = _normalize_https_url(url)
    if norm is None:
        raise ValueError("base url must be a valid absolute https URL without userinfo")
    return norm


def _validate_prefix(prefix: str) -> str:
    if not isinstance(prefix, str) or not prefix.startswith("/"):
        raise ValueError("prefix must be a path starting with '/'")
    if (
        prefix.startswith("//")
        or "?" in prefix
        or "#" in prefix
        or _has_forbidden_url_chars(prefix)
    ):
        raise ValueError("invalid prefix")
    encoded = _normalize_percent_encoding(prefix, _PATH_SAFE)
    segs = [seg for seg in encoded.split("/") if seg]
    if any(seg in (".", "..") for seg in segs):
        raise ValueError("prefix must not contain dot segments")
    if encoded == "/":
        return "/"
    return encoded.rstrip("/") + "/"


def _parse_xml_strict(data: bytes) -> ET.Element:
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True
    if hasattr(parser, "SetParamEntityParsing"):
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    builder = ET.TreeBuilder()

    def _convert_name(name: str) -> str:
        if " " in name:
            uri, local = name.rsplit(" ", 1)
            return f"{{{uri}}}{local}"
        return name

    def _forbid_dtd(*_args: object) -> None:
        raise ValueError("XML DTD or entity declaration is not allowed")

    depth = 0

    def _start_elem(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > 96:
            raise ValueError("excessive XML nesting")
        conv_attrs = {_convert_name(k): v for k, v in attrs.items()}
        builder.start(_convert_name(name), conv_attrs)

    def _end_elem(name: str) -> None:
        nonlocal depth
        depth -= 1
        builder.end(_convert_name(name))

    parser.StartDoctypeDeclHandler = _forbid_dtd
    parser.EntityDeclHandler = _forbid_dtd
    parser.UnparsedEntityDeclHandler = _forbid_dtd
    parser.NotationDeclHandler = _forbid_dtd
    parser.ExternalEntityRefHandler = _forbid_dtd
    parser.ElementDeclHandler = _forbid_dtd
    parser.AttlistDeclHandler = _forbid_dtd
    parser.StartElementHandler = _start_elem
    parser.EndElementHandler = _end_elem
    parser.CharacterDataHandler = builder.data

    try:
        parser.Parse(data, True)
    except ValueError:
        raise
    except (expat.ExpatError, LookupError) as exc:
        raise ValueError(f"malformed XML: {exc}") from exc

    root = builder.close()
    if root is None:
        raise ValueError("empty XML document")
    return root


def _resolve_xml_base(parent_base: str, elem: ET.Element) -> str:
    raw_base = elem.attrib.get(_XML_BASE_ATTR)
    if raw_base is None:
        return parent_base
    s = raw_base.strip()
    if not s or _has_forbidden_url_chars(s):
        return ""
    try:
        return urljoin(parent_base, s) if parent_base else s
    except ValueError:
        return ""


def _canonical_node(elem: ET.Element) -> list[object]:
    return [
        elem.tag,
        sorted(elem.attrib.items()),
        (elem.text or "").replace("\r\n", "\n").replace("\r", "\n"),
        [_canonical_node(child) for child in elem],
        (elem.tail or "").replace("\r\n", "\n").replace("\r", "\n"),
    ]


def _extract_elem_content(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    lead = (elem.text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not len(elem):
        return lead
    nodes = [_canonical_node(child) for child in elem]
    nodes[-1][4] = str(nodes[-1][4]).rstrip()
    return json.dumps([lead, nodes], ensure_ascii=False, separators=(",", ":"))


def _item_digest(
    canonical_url: str,
    *,
    title: str = "",
    summary: str = "",
    content: str = "",
    updated: str = "",
    published: str = "",
) -> str:
    payload = {
        "content": content,
        "published": published,
        "summary": summary,
        "title": title,
        "updated": updated,
        "url": canonical_url,
    }
    raw = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    return _sha256_hex(raw)


def _finalize_feed_digests(buckets: dict[str, list[str]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for canonical_url, digests in buckets.items():
        unique = sorted(set(digests))
        if len(unique) == 1:
            result[canonical_url] = unique[0]
        else:
            result[canonical_url] = _sha256_hex("\n".join(unique).encode("utf-8"))
    return result


def _select_atom_link(entry: ET.Element, entry_base: str) -> str | None:
    best_rank = 99
    best_url: str | None = None
    link_tag = f"{{{_ATOM_NS}}}link"

    for child in entry:
        if child.tag != link_tag:
            continue
        rel = (child.attrib.get("rel") or "alternate").strip().lower()
        if rel not in ("alternate", _IANA_ALTERNATE_REL):
            continue
        href = child.attrib.get("href")
        if not href:
            continue
        mime = (child.attrib.get("type") or "").split(";", 1)[0].strip().lower()
        if mime in ("text/html", "application/xhtml+xml", "html", "xhtml"):
            rank = 0
        elif mime == "":
            rank = 1
        elif mime in ("text/plain", "text/markdown"):
            rank = 2
        else:
            continue

        link_base = _resolve_xml_base(entry_base, child)
        if not link_base and not href.strip().lower().startswith("https://"):
            continue
        norm = _normalize_https_url(href, link_base or None)
        if norm is None:
            continue
        if rank < best_rank:
            best_rank = rank
            best_url = norm[0]
            if best_rank == 0:
                break

    return best_url


def _extract_rss2(root: ET.Element, base_url: str) -> dict[str, str]:
    version = (root.attrib.get("version") or "").strip()
    if not _RSS2_VER_RE.fullmatch(version):
        raise ValueError("unsupported RSS version")

    channels = [child for child in root if child.tag == "channel"]
    if len(channels) != 1:
        raise ValueError("RSS2 feed must contain exactly one channel")

    rss_base = _resolve_xml_base(base_url, root)
    channel = channels[0]
    channel_base = _resolve_xml_base(rss_base, channel)

    content_tag = f"{{{_CONTENT_NS}}}encoded"
    dc_date_tag = f"{{{_DC_NS}}}date"
    dcterms_mod_tag = f"{{{_DCTERMS_NS}}}modified"
    atom_updated_tag = f"{{{_ATOM_NS}}}updated"

    buckets: dict[str, list[str]] = {}
    for item in channel:
        if item.tag != "item":
            continue
        item_base = _resolve_xml_base(channel_base, item)
        link_el = item.find("link")
        canonical_url: str | None = None

        if link_el is not None and (link_el.text or "").strip():
            link_base = _resolve_xml_base(item_base, link_el)
            raw_link = (link_el.text or "").strip()
            if link_base or raw_link.lower().startswith("https://"):
                norm = _normalize_https_url(raw_link, link_base or None)
                if norm is not None:
                    canonical_url = norm[0]
        else:
            canonical_url = _select_atom_link(item, item_base)
            if canonical_url is None:
                guid_el = item.find("guid")
                if guid_el is not None:
                    is_perma = (
                        (guid_el.attrib.get("isPermaLink") or "true").strip().lower()
                    )
                    guid_text = (guid_el.text or "").strip()
                    if is_perma != "false" and guid_text.lower().startswith("https://"):
                        norm = _normalize_https_url(guid_text)
                        if norm is not None:
                            canonical_url = norm[0]

        if canonical_url is None:
            continue

        title = _extract_elem_content(item.find("title"))
        summary = _extract_elem_content(item.find("description"))
        content = _extract_elem_content(item.find(content_tag))
        pub_date = _extract_elem_content(item.find("pubDate"))
        dc_date = _extract_elem_content(item.find(dc_date_tag))
        atom_updated = _extract_elem_content(item.find(atom_updated_tag))
        dcterms_mod = _extract_elem_content(item.find(dcterms_mod_tag))

        published = pub_date or dc_date
        updated = (
            atom_updated
            or dcterms_mod
            or (dc_date if pub_date and dc_date != pub_date else "")
        )

        digest = _item_digest(
            canonical_url,
            title=title,
            summary=summary,
            content=content,
            updated=updated,
            published=published,
        )
        buckets.setdefault(canonical_url, []).append(digest)

    return _finalize_feed_digests(buckets)


def _extract_atom(root: ET.Element, base_url: str) -> dict[str, str]:
    feed_base = _resolve_xml_base(base_url, root)
    entry_tag = f"{{{_ATOM_NS}}}entry"
    title_tag = f"{{{_ATOM_NS}}}title"
    summary_tag = f"{{{_ATOM_NS}}}summary"
    content_tag = f"{{{_ATOM_NS}}}content"
    updated_tag = f"{{{_ATOM_NS}}}updated"
    published_tag = f"{{{_ATOM_NS}}}published"

    buckets: dict[str, list[str]] = {}
    for entry in root:
        if entry.tag != entry_tag:
            continue
        entry_base = _resolve_xml_base(feed_base, entry)
        canonical_url = _select_atom_link(entry, entry_base)
        if canonical_url is None:
            continue

        title = _extract_elem_content(entry.find(title_tag))
        summary = _extract_elem_content(entry.find(summary_tag))
        content_el = entry.find(content_tag)
        content = _extract_elem_content(content_el)
        if content_el is not None and not content and content_el.attrib.get("src"):
            content = content_el.attrib["src"].strip()
        updated = _extract_elem_content(entry.find(updated_tag))
        published = _extract_elem_content(entry.find(published_tag))

        digest = _item_digest(
            canonical_url,
            title=title,
            summary=summary,
            content=content,
            updated=updated,
            published=published,
        )
        buckets.setdefault(canonical_url, []).append(digest)

    return _finalize_feed_digests(buckets)


def parse_feed(data: bytes, url: str) -> dict[str, str]:
    """Parse an RSS 2.0 or Atom 1.0 feed into {canonical_https_url: sha256_hex}."""
    _validate_data(data)
    base_url, _, _, _ = _validate_base_url(url)
    root = _parse_xml_strict(data)

    if root.tag == "rss":
        return _extract_rss2(root, base_url)
    if root.tag == f"{{{_ATOM_NS}}}feed":
        return _extract_atom(root, base_url)
    raise ValueError(f"unsupported feed root element: {root.tag}")


def _decode_html(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ValueError("invalid UTF-16 HTML") from exc
    else:
        if b"\x00" in data:
            raise ValueError("binary or null byte found in HTML")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            head = data[:4096].decode("ascii", errors="ignore")
            match = _META_CHARSET_RE.search(head)
            if not match:
                raise ValueError("invalid UTF-8 HTML") from exc
            charset = (match.group(1) or match.group(2) or "").strip()
            try:
                text = data.decode(charset)
            except (LookupError, UnicodeDecodeError) as inner:
                raise ValueError(
                    f"unable to decode HTML with charset {charset!r}"
                ) from inner

    if "\x00" in text or not text.strip():
        raise ValueError("empty or invalid HTML document")
    return text


def _canonical_page_path(path: str) -> str:
    stripped = path.rstrip("/") or "/"
    parts = stripped.rsplit("/", 1)
    if len(parts) == 2 and parts[1].lower() in _INDEX_FILENAMES:
        return parts[0] or "/"
    return stripped


def _is_non_article_path(rel_path: str, query: str) -> bool:
    segs = [seg for seg in rel_path.strip("/").split("/") if seg]
    if not segs:
        return True

    low_segs = [seg.lower() for seg in segs]
    last = low_segs[-1]

    if len(low_segs) == 1 and last in _INDEX_FILENAMES:
        return True

    _, ext = posixpath.splitext(last)
    if ext in _NON_ARTICLE_EXTS:
        return True

    first_stem = re.sub(r"\.html?$", "", low_segs[0])
    if first_stem in _NAV_SECTION_SEGMENTS:
        return True
    if len(low_segs) == 1 and (
        first_stem in _NAV_LEAF_SEGMENTS or _PAGE_SLUG_RE.fullmatch(last)
    ):
        return True

    if (
        len(low_segs) >= 2
        and low_segs[-2] in ("page", "pages")
        and _DIGITS_PAGE_RE.fullmatch(last)
    ):
        return True

    if _YEAR_RE.fullmatch(low_segs[0]):
        if len(low_segs) == 1:
            return True
        if len(low_segs) == 2 and _MONTH_RE.fullmatch(low_segs[1]):
            return True
        if (
            len(low_segs) == 3
            and _MONTH_RE.fullmatch(low_segs[1])
            and _DAY_RE.fullmatch(low_segs[2])
        ):
            return True

    if query:
        for k, _ in parse_qsl(query, keep_blank_values=True):
            if k.lower() in _NAV_QUERY_KEYS:
                return True

    return False


class _BlogHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.saw_doctype = False
        self.saw_xml_pi = False
        self.first_tag: str | None = None
        self.has_html_tag = False
        self.base_href: str | None = None
        self.links: list[str] = []
        self._stack: list[tuple[str, bool]] = []

    def _in_excluded_context(self) -> bool:
        return any(excluded for _, excluded in self._stack)

    def _in_content_container(self) -> bool:
        return any(tag in _HTML_CONTENT_CONTAINERS for tag, _ in self._stack)

    def _is_excluded_element(self, tag: str, attr_map: dict[str, str | None]) -> bool:
        if tag in ("nav", "template", "svg"):
            return True
        if tag in ("header", "footer") and not self._in_content_container():
            return True
        role = (attr_map.get("role") or "").strip().lower()
        if role in _NAV_ROLES:
            return True
        cls_tokens = set((attr_map.get("class") or "").lower().split())
        if cls_tokens & _NAV_CLASSES:
            return True
        elem_id = (attr_map.get("id") or "").strip().lower()
        return elem_id in _NAV_CLASSES

    def _handle_element(
        self, tag: str, attrs: list[tuple[str, str | None]], *, push: bool
    ) -> None:
        low_tag = tag.lower()
        if self.first_tag is None:
            self.first_tag = low_tag
        if low_tag in _HTML_RECOGNIZED_TAGS:
            self.has_html_tag = True

        attr_map: dict[str, str | None] = {}
        for k, v in attrs:
            lk = k.lower()
            if lk not in attr_map:
                attr_map[lk] = v

        if (
            low_tag == "base"
            and self.base_href is None
            and not self._in_excluded_context()
        ):
            href = attr_map.get("href")
            if href is not None and href.strip():
                self.base_href = href.strip()

        if low_tag == "a" and not self._in_excluded_context():
            href = attr_map.get("href")
            if href is not None and "download" not in attr_map:
                aria_cur = (attr_map.get("aria-current") or "").strip().lower()
                rel_tokens = set((attr_map.get("rel") or "").lower().split())
                mime = (attr_map.get("type") or "").split(";", 1)[0].strip().lower()
                mime_ok = mime in ("", "text/html", "application/xhtml+xml")
                if (
                    aria_cur != "page"
                    and not (rel_tokens & _NAV_REL_TOKENS)
                    and mime_ok
                ):
                    self.links.append(href)

        if push and low_tag not in _HTML_VOID_TAGS:
            self._stack.append((low_tag, self._is_excluded_element(low_tag, attr_map)))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_element(tag, attrs, push=True)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_element(tag, attrs, push=False)

    def handle_endtag(self, tag: str) -> None:
        low_tag = tag.lower()
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == low_tag:
                del self._stack[idx:]
                break

    def handle_decl(self, decl: str) -> None:
        stripped = decl.strip()
        low = stripped.lower()
        if not low.startswith("doctype"):
            raise ValueError("XML/SGML declaration is not allowed")
        if "[" in stripped or "<!entity" in low:
            raise ValueError("DTD internal subset or entity declaration is not allowed")
        parts = low.split()
        if len(parts) < 2 or parts[1] != "html":
            raise ValueError("unsupported DOCTYPE")
        self.saw_doctype = True

    def unknown_decl(self, data: str) -> None:
        if not data.startswith("CDATA["):
            raise ValueError("unsupported or malformed declaration")

    def handle_pi(self, data: str) -> None:
        if data.lstrip().lower().startswith("xml"):
            self.saw_xml_pi = True


def parse_blog(data: bytes, url: str, prefix: str) -> dict[str, str]:
    """Parse a static blog listing HTML page into {canonical_https_url: sha256_of_url}."""
    _validate_data(data)
    page_url, page_netloc, page_path, _ = _validate_base_url(url)
    prefix_dir = _validate_prefix(prefix)
    text = _decode_html(data)

    if not text.lstrip().startswith("<"):
        raise ValueError("document is not HTML")

    parser = _BlogHTMLParser()
    parser.feed(text)
    if parser.rawdata and parser.rawdata.lstrip().startswith("<"):
        raise ValueError("truncated or malformed HTML")
    parser.close()

    if parser.saw_xml_pi and parser.saw_doctype:
        raise ValueError("XML DTD is not allowed")
    if parser.first_tag in _NON_HTML_ROOT_TAGS:
        raise ValueError(f"unsupported non-HTML root tag: {parser.first_tag}")
    if not parser.has_html_tag:
        raise ValueError("document does not contain valid HTML")

    effective_base = page_url
    if parser.base_href is not None and not _has_forbidden_url_chars(parser.base_href):
        try:
            effective_base = urljoin(page_url, parser.base_href)
        except ValueError:
            effective_base = page_url

    page_path_canon = _canonical_page_path(page_path)
    result: dict[str, str] = {}

    for raw_href in parser.links:
        norm = _normalize_https_url(raw_href, effective_base)
        if norm is None:
            continue
        cand_url, cand_netloc, cand_path, cand_query = norm

        if cand_netloc != page_netloc:
            continue
        if not cand_path.startswith(prefix_dir) or cand_path == prefix_dir:
            continue
        if cand_url == page_url or _canonical_page_path(cand_path) == page_path_canon:
            continue

        rel_path = cand_path[len(prefix_dir) :]
        if _is_non_article_path(rel_path, cand_query):
            continue

        if cand_url not in result:
            result[cand_url] = _sha256_hex(cand_url.encode("utf-8"))

    return result
