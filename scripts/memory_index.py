#!/usr/bin/env python3
"""Local rebuildable SQLite/FTS index for external-brain."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from memory_read import extract_frontmatter, is_expired


INDEX_VERSION = "3"
DEFAULT_INDEX_REL = ".local/memory-index.sqlite3"
# Audit history is explicitly readable, but must not revive retired instructions.
ROOT_FILES = ("AGENTS.md", "INDEX.md")
ADAPTER_FILES = ("adapters/codex.md", "adapters/claude-code/CLAUDE.md")
SEARCH_DIRS = (
    "preferences",
    "conventions",
    "memory-projects",
    "wiki",
    "adapters/claude-code/commands",
    "adapters/claude-code/skills",
    "adapters/codex-skills",
)
SKIP_DIRS = {".git", ".obsidian", ".local", "__pycache__", "_archive", "archived"}
TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")
FRONTMATTER_NAME_RE = re.compile(r"^name:\s*(.+?)\s*$", re.MULTILINE)
TRIGGER_LINE_RE = re.compile(r"^\s*(trigger_keywords|trigger_scenarios)\s*:\s*(.+?)\s*$", re.MULTILINE)
SEARCH_ONLY_BLOCK_RE = re.compile(r"```memory-(?:trip-test|route)\s*\n.*?\n```", re.DOTALL)


@dataclass
class Chunk:
    path: str
    line_no: int
    heading: str
    title: str
    kind: str
    triggers: str
    body: str
    mtime_ns: int
    size: int


@dataclass
class IndexStats:
    path: Path
    file_count: int
    chunk_count: int
    fingerprint: str
    elapsed_sec: float


@dataclass
class SearchHit:
    score: float
    path: str
    line_no: int
    heading: str
    snippet: str


def default_index_path(root: Path) -> Path:
    return root / DEFAULT_INDEX_REL


def iter_markdown_files(root: Path):
    for rel in ROOT_FILES:
        path = root / rel
        if path.exists():
            yield path

    for rel in ADAPTER_FILES:
        path = root / rel
        if path.exists():
            yield path

    for dirname in SEARCH_DIRS:
        base = root / dirname
        if not base.exists():
            continue
        for path in base.rglob("*.md"):
            if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
                continue
            yield path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def strip_search_only_blocks(text: str) -> str:
    """Keep verification case definitions out of normal retrieval.

    Verification and compiled-route fenced blocks are machine inputs, not
    model guidance. Preserve line counts so indexed line numbers stay meaningful.
    """

    def replace_with_blank_lines(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    return SEARCH_ONLY_BLOCK_RE.sub(replace_with_blank_lines, text)


def tokenize(query: str) -> list[str]:
    return [token.lower() for token in TOKEN_RE.findall(query) if token.strip()]


def fts_query(tokens: list[str]) -> str:
    quoted = [f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens]
    return " OR ".join(quoted)


def infer_kind(rel: str) -> str:
    if rel == "INDEX.md":
        return "root-index"
    if rel.startswith("preferences/"):
        return "preference"
    if rel.startswith("conventions/"):
        return "convention"
    if rel.startswith("memory-projects/"):
        return "project-memory"
    if rel.startswith("wiki/incidents/"):
        return "incident"
    if rel.startswith("wiki/playbooks/"):
        return "playbook"
    if rel.startswith("wiki/domains/"):
        return "domain"
    if rel.startswith("wiki/"):
        return "wiki"
    if rel.startswith("adapters/"):
        return "adapter"
    return "markdown"


def extract_title(rel: str, text: str, frontmatter: str) -> str:
    match = FRONTMATTER_NAME_RE.search(frontmatter)
    if match:
        return match.group(1).strip().strip('"').strip("'")
    for line in text.splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return rel


def extract_triggers(frontmatter: str, text: str) -> str:
    values: list[str] = []
    for match in TRIGGER_LINE_RE.finditer(frontmatter):
        values.append(match.group(2).strip())
    for line in text.splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if "trigger" in lower or "触发" in stripped:
            values.append(stripped)
    return " ".join(values[:20])


def iter_chunks(root: Path, path: Path):
    return chunks_from_text(root, path, read_text(path))


def chunks_from_text(root: Path, path: Path, text: str):
    rel = path.relative_to(root).as_posix()
    stat = path.stat()
    frontmatter, body_start_line = extract_frontmatter(text)
    if is_expired(frontmatter):
        return
    searchable_text = strip_search_only_blocks(text)
    title = extract_title(rel, searchable_text, frontmatter)
    triggers = extract_triggers(frontmatter, searchable_text)
    kind = infer_kind(rel)

    current_heading = title
    current_line = body_start_line
    current_lines: list[str] = []
    saw_heading = False

    for idx, line in enumerate(searchable_text.splitlines(), start=1):
        if idx < body_start_line:
            continue
        if line.startswith("#"):
            if current_lines:
                yield Chunk(
                    path=rel,
                    line_no=current_line,
                    heading=current_heading,
                    title=title,
                    kind=kind,
                    triggers=triggers,
                    body="\n".join(current_lines).strip(),
                    mtime_ns=stat.st_mtime_ns,
                    size=stat.st_size,
                )
            saw_heading = True
            current_heading = line.lstrip("#").strip() or title
            current_line = idx
            current_lines = [line]
        else:
            current_lines.append(line)

    if current_lines:
        yield Chunk(
            path=rel,
            line_no=current_line,
            heading=current_heading,
            title=title,
            kind=kind,
            triggers=triggers,
            body="\n".join(current_lines).strip(),
            mtime_ns=stat.st_mtime_ns,
            size=stat.st_size,
        )
    elif not saw_heading:
        yield Chunk(
            path=rel,
            line_no=1,
            heading=title,
            title=title,
            kind=kind,
            triggers=triggers,
            body=text.strip(),
            mtime_ns=stat.st_mtime_ns,
            size=stat.st_size,
        )


def source_fingerprint(root: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    for path in iter_markdown_files(root):
        rel = path.relative_to(root).as_posix()
        stat = path.stat()
        digest.update(f"{rel}\0{stat.st_mtime_ns}\0{stat.st_size}\n".encode("utf-8"))
        count += 1
    return digest.hexdigest(), count


def connect(index_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(str(index_path))


def ensure_fts5(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE VIRTUAL TABLE temp.__fts5_check USING fts5(x)")
    conn.execute("DROP TABLE temp.__fts5_check")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL,
            line_no INTEGER NOT NULL,
            heading TEXT NOT NULL,
            title TEXT NOT NULL,
            kind TEXT NOT NULL,
            triggers TEXT NOT NULL,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL
        );
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            path,
            heading,
            title,
            triggers,
            body,
            tokenize='unicode61'
        );
        """
    )


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def rebuild_index(root: Path, index_path: Path | None = None) -> IndexStats:
    root = root.resolve()
    index_path = (index_path or default_index_path(root)).resolve()
    index_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = index_path.with_name(f"{index_path.name}.tmp-{os.getpid()}-{time.time_ns()}")
    if temp_path.exists():
        temp_path.unlink()

    start = time.perf_counter()
    fingerprint, file_count = source_fingerprint(root)
    chunk_count = 0
    conn = connect(temp_path)
    try:
        ensure_fts5(conn)
        init_schema(conn)
        set_meta(conn, "index_version", INDEX_VERSION)
        set_meta(conn, "root", str(root))
        set_meta(conn, "source_fingerprint", fingerprint)
        set_meta(conn, "built_at", str(int(time.time())))
        for path in iter_markdown_files(root):
            for chunk in iter_chunks(root, path):
                cursor = conn.execute(
                    """
                    INSERT INTO chunks(path, line_no, heading, title, kind, triggers, mtime_ns, size)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk.path,
                        chunk.line_no,
                        chunk.heading,
                        chunk.title,
                        chunk.kind,
                        chunk.triggers,
                        chunk.mtime_ns,
                        chunk.size,
                    ),
                )
                rowid = cursor.lastrowid
                conn.execute(
                    """
                    INSERT INTO chunks_fts(rowid, path, heading, title, triggers, body)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (rowid, chunk.path, chunk.heading, chunk.title, chunk.triggers, chunk.body),
                )
                chunk_count += 1
        set_meta(conn, "file_count", str(file_count))
        set_meta(conn, "chunk_count", str(chunk_count))
        conn.commit()
    finally:
        conn.close()
    last_error: PermissionError | None = None
    for attempt in range(20):
        try:
            temp_path.replace(index_path)
            last_error = None
            break
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
    if last_error is not None:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise last_error
    return IndexStats(index_path, file_count, chunk_count, fingerprint, time.perf_counter() - start)


def is_index_stale(root: Path, index_path: Path | None = None) -> bool:
    root = root.resolve()
    index_path = (index_path or default_index_path(root)).resolve()
    if not index_path.exists():
        return True
    conn: sqlite3.Connection | None = None
    try:
        conn = connect(index_path)
        if get_meta(conn, "index_version") != INDEX_VERSION:
            return True
        if get_meta(conn, "root") != str(root):
            return True
        current, _file_count = source_fingerprint(root)
        return get_meta(conn, "source_fingerprint") != current
    except sqlite3.Error:
        return True
    finally:
        if conn is not None:
            conn.close()


def status(root: Path, index_path: Path | None = None) -> dict[str, str]:
    root = root.resolve()
    index_path = (index_path or default_index_path(root)).resolve()
    result = {
        "path": str(index_path),
        "exists": str(index_path.exists()).lower(),
        "stale": "true",
        "file_count": "0",
        "chunk_count": "0",
        "built_at": "",
    }
    if not index_path.exists():
        return result
    conn: sqlite3.Connection | None = None
    try:
        conn = connect(index_path)
        result["file_count"] = get_meta(conn, "file_count") or "0"
        result["chunk_count"] = get_meta(conn, "chunk_count") or "0"
        result["built_at"] = get_meta(conn, "built_at") or ""
        result["stale"] = str(is_index_stale(root, index_path)).lower()
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    finally:
        if conn is not None:
            conn.close()
    return result


def search_index(root: Path, query: str, limit: int, index_path: Path | None = None, *, sections: bool = False) -> list[SearchHit]:
    tokens = tokenize(query)
    if not tokens:
        return []
    index_path = (index_path or default_index_path(root)).resolve()
    if not index_path.exists():
        return []

    match_query = fts_query(tokens)
    if not match_query:
        return []

    conn = connect(index_path)
    try:
        return search_connection(conn, tokens, limit, sections=sections)
    finally:
        conn.close()


def search_connection(conn: sqlite3.Connection, tokens: list[str], limit: int, *, sections: bool = True) -> list[SearchHit]:
    """Use the same FTS ranker for persistent and per-process private indexes."""
    if not tokens:
        return []
    match_query = fts_query(tokens)
    rows = conn.execute(
        """
        SELECT
            chunks.path,
            chunks.line_no,
            chunks.heading,
            chunks.title,
            chunks.kind,
            chunks.triggers,
            snippet(chunks_fts, 4, '', '', '...', 18) AS snippet,
            bm25(chunks_fts, 2.0, 3.0, 4.0, 5.0, 1.0) AS rank
        FROM chunks_fts
        JOIN chunks ON chunks.id = chunks_fts.rowid
        WHERE chunks_fts MATCH ?
            -- Explicitly reused older caches may still contain the audit log.
            AND chunks.path <> 'LOG.md'
        ORDER BY rank
        LIMIT ?
        """,
        (match_query, max(limit * 25, 100)),
    ).fetchall()

    hits: list[SearchHit] = []
    for path, line_no, heading, title, kind, triggers, snippet, rank in rows:
        haystacks = {
            "path": path.lower(),
            "heading": heading.lower(),
            "title": title.lower(),
            "triggers": triggers.lower(),
        }
        boost = 0.0
        if path == "INDEX.md":
            boost += 12.0
        if kind in {"convention", "preference", "playbook", "project-memory"}:
            boost += 2.0
        heading_hits = 0
        title_hits = 0
        for token in tokens:
            if token in haystacks["path"]:
                boost += 2.0
            if token in haystacks["heading"]:
                boost += 3.0
                heading_hits += 1
            if token in haystacks["title"]:
                boost += 3.0
                title_hits += 1
            if token in haystacks["triggers"]:
                boost += 4.0
        if heading_hits == len(tokens):
            boost += 10.0
        if title_hits == len(tokens):
            boost += 10.0
        score = boost - float(rank)
        text = " ".join((snippet or "").split())
        if not text:
            text = heading
        hits.append(SearchHit(score=score, path=path, line_no=int(line_no), heading=heading, snippet=text))

    hits.sort(key=lambda hit: (-hit.score, hit.path, hit.line_no))
    unique_hits: list[SearchHit] = []
    seen_sections: set[tuple[str, int]] = set()
    path_counts: dict[str, int] = {}
    for hit in hits:
        section = (hit.path, hit.line_no if sections else 0)
        if section in seen_sections:
            continue
        # Bound per-file candidates so long documents cannot crowd out others.
        if sections and path_counts.get(hit.path, 0) >= 3:
            continue
        seen_sections.add(section)
        path_counts[hit.path] = path_counts.get(hit.path, 0) + 1
        unique_hits.append(hit)
        if len(unique_hits) >= limit:
            break
    return unique_hits


def print_status(values: dict[str, str]) -> None:
    for key in ("path", "exists", "stale", "file_count", "chunk_count", "built_at", "error"):
        if key in values:
            print(f"{key}: {values[key]}")


def hit_to_dict(hit: SearchHit) -> dict[str, object]:
    return {
        "score": hit.score,
        "path": hit.path,
        "line_no": hit.line_no,
        "heading": hit.heading,
        "snippet": hit.snippet,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Build/query local SQLite FTS index for external-brain.")
    parser.add_argument("--root", default=None, help="external-brain repo root")
    parser.add_argument("--index", default=None, help="SQLite index path")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("rebuild", help="rebuild the local index from Markdown")
    sub.add_parser("status", help="show local index status")
    query_parser = sub.add_parser("query", help="query the local index")
    query_parser.add_argument("query", nargs="+")
    query_parser.add_argument("--limit", type=int, default=12)

    args = parser.parse_args(argv)
    root = Path(args.root or Path(__file__).resolve().parents[1]).resolve()
    index_path = Path(args.index).resolve() if args.index else default_index_path(root)

    if args.command == "rebuild":
        stats = rebuild_index(root, index_path)
        if args.json:
            print(
                json.dumps(
                    {
                        "path": str(stats.path),
                        "file_count": stats.file_count,
                        "chunk_count": stats.chunk_count,
                        "fingerprint": stats.fingerprint,
                        "elapsed_sec": stats.elapsed_sec,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        print(
            "memory-index: rebuilt "
            f"{stats.file_count} file(s), {stats.chunk_count} chunk(s) -> {stats.path} "
            f"({stats.elapsed_sec:.2f}s)"
        )
        return 0

    if args.command == "status":
        values = status(root, index_path)
        if args.json:
            print(json.dumps(values, ensure_ascii=False, sort_keys=True))
        else:
            print_status(values)
        return 0

    if args.command == "query":
        if is_index_stale(root, index_path):
            rebuild_index(root, index_path)
        hits = search_index(root, " ".join(args.query), args.limit, index_path)
        if not hits:
            if args.json:
                print(
                    json.dumps(
                        {"query": " ".join(args.query), "hits": [], "source": "index"},
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
                return 1
            print("memory-index: no hits")
            return 1
        if args.json:
            print(
                json.dumps(
                    {
                        "query": " ".join(args.query),
                        "source": "index",
                        "hits": [hit_to_dict(hit) for hit in hits],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        for hit in hits:
            prefix = f"{hit.path}:{hit.line_no}"
            if hit.heading:
                print(f"{prefix}: {hit.heading} — {hit.snippet}")
            else:
                print(f"{prefix}: {hit.snippet}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
