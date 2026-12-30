#!/usr/bin/env python3
"""Read a bounded Markdown target from external-brain."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ReadResult:
    path: str
    line_start: int
    line_end: int
    heading: str
    text: str
    truncated: bool
    search_only_blocks_removed: int


FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
EXPIRED_STATUS_RE = re.compile(r"""^status:[ \t]*(?:expired|'expired'|"expired")(?:[ \t]+#.*)?[ \t]*$""", re.MULTILINE)
TRIP_BLOCK_RE = re.compile(r"```memory-(?:trip-test|route)\s*\n.*?\n```", re.DOTALL)


def extract_frontmatter(text: str) -> tuple[str, int]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return "", 1
    line_no = text[: match.end()].count("\n") + 1
    return match.group(1), line_no


def is_expired(frontmatter: str) -> bool:
    return EXPIRED_STATUS_RE.search(frontmatter) is not None


def redact_search_only_blocks(text: str) -> tuple[str, int]:
    """Hide benchmark expectations from normal reads while keeping line numbers stable."""
    removed = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal removed
        removed += 1
        return "\n" * match.group(0).count("\n")

    return TRIP_BLOCK_RE.sub(replace, text), removed


def resolve_target(root: Path, rel: str) -> Path:
    root = root.resolve()
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"path escapes root: {rel}") from exc
    if not target.exists():
        raise FileNotFoundError(rel)
    if not target.is_file():
        raise ValueError(f"not a file: {rel}")
    return target


def heading_level(line: str) -> int:
    return len(line) - len(line.lstrip("#"))


def find_heading_range(lines: list[str], heading: str) -> tuple[int, int, str]:
    wanted = heading.strip().lower()
    for idx, line in enumerate(lines):
        if not line.startswith("#"):
            continue
        title = line.lstrip("#").strip()
        if title.lower() != wanted:
            continue
        level = heading_level(line)
        end = len(lines)
        for next_idx in range(idx + 1, len(lines)):
            next_line = lines[next_idx]
            if next_line.startswith("#") and heading_level(next_line) <= level:
                end = next_idx
                break
        return idx + 1, end, title
    raise ValueError(f"heading not found: {heading}")


def read_target(
    root: Path,
    rel: str,
    heading: str | None,
    max_lines: int | None,
    include_search_only: bool = False,
) -> ReadResult:
    target = resolve_target(root, rel)
    text = target.read_text(encoding="utf-8", errors="replace")
    search_only_blocks_removed = 0
    if not include_search_only:
        text, search_only_blocks_removed = redact_search_only_blocks(text)
    lines = text.splitlines()
    if heading:
        start, end, title = find_heading_range(lines, heading)
    else:
        start, end, title = 1, len(lines), ""

    selected = lines[start - 1 : end]
    truncated = False
    if max_lines is not None and len(selected) > max_lines:
        selected = selected[:max_lines]
        end = start + len(selected) - 1
        truncated = True

    return ReadResult(
        path=target.relative_to(root.resolve()).as_posix(),
        line_start=start,
        line_end=end,
        heading=title,
        text="\n".join(selected),
        truncated=truncated,
        search_only_blocks_removed=search_only_blocks_removed,
    )


def result_to_dict(result: ReadResult) -> dict[str, object]:
    return {
        "path": result.path,
        "line_start": result.line_start,
        "line_end": result.line_end,
        "heading": result.heading,
        "text": result.text,
        "truncated": result.truncated,
        "search_only_blocks_removed": result.search_only_blocks_removed,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Read external-brain markdown by path and optional heading.")
    parser.add_argument("path", help="relative Markdown path under external-brain")
    parser.add_argument("--root", default=None, help="external-brain repo root")
    parser.add_argument("--heading", default=None, help="exact heading title to read")
    parser.add_argument("--max-lines", type=int, default=200, help="maximum lines to emit; use 0 for no limit")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument(
        "--include-search-only",
        action="store_true",
        help="include memory-trip-test blocks for memory maintenance only",
    )
    args = parser.parse_args(argv)

    root = Path(args.root or Path(__file__).resolve().parents[1]).resolve()
    max_lines = None if args.max_lines == 0 else args.max_lines
    try:
        result = read_target(root, args.path, args.heading, max_lines, args.include_search_only)
    except Exception as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False, sort_keys=True))
        else:
            print(f"memory-read: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result_to_dict(result), ensure_ascii=False, sort_keys=True))
    else:
        print(result.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
