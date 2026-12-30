"""Portable Markdown experience catalog. Works without the external-brain runtime."""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from pathlib import Path

SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
META = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", re.DOTALL)


def load(base: Path) -> dict:
    """Only the reviewed generic catalog is portable. Never walk unrelated roots."""
    if base.is_symlink() or getattr(base, "is_junction", lambda: False)():
        raise ValueError("linked base")
    base = base.resolve()
    catalog = base / "experience.json"
    if catalog.is_symlink():
        raise ValueError("linked catalog")
    data = json.loads(catalog.read_text(encoding="utf8"))
    if data["schema"] != 1:
        raise ValueError("unknown catalog schema")
    result, seen = {}, set()
    for key, item in data["cards"].items():
        rel = item["path"]
        if (
            not SLUG.fullmatch(key)
            or item["scope"] != "generic"
            or not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9_-]+\.md", rel)
            or rel.split("/")[0] not in {"incidents", "codebase", "notes"}
        ):
            raise ValueError(f"ineligible card: {key}")
        file = base / rel
        if (
            file.is_symlink()
            or file.parent.is_symlink()
            or file.resolve() != file
            or file.resolve() in seen
        ):
            raise ValueError(f"invalid or duplicate path: {key}")
        seen.add(file.resolve())
        text = file.read_text(encoding="utf8")
        meta = META.match(text)
        if meta and re.search(
            r"""(?im)^(?:status:\s*['"]?(?:expired|archived|retired|draft)|scope:\s*(?![ \t]*generic\b)\S)""",
            meta[1],
        ):
            continue
        rules = item.get("when", [])
        if not isinstance(rules, list) or any(
            not isinstance(row, list)
            or len(row) < 2
            or any(not isinstance(x, str) or not all(x.split("|")) for x in row)
            for row in rules
        ):
            raise ValueError(f"invalid symptom group: {key}")
        guard = item.get("requires_any", "")
        if not isinstance(guard, str) or (guard and not all(guard.split("|"))):
            raise ValueError(f"invalid domain guard: {key}")
        result[key] = {
            "scope": "generic",
            "path": rel,
            "when": rules,
            "text": text,
            "requires_any": guard,
        }
    return result


def has_symptoms(item, query):
    q = re.sub(r"\s+", "", query.casefold())
    return any(
        all(any(t.casefold() in q for t in group.split("|")) for group in groups)
        for groups in item["when"]
    )


def eligible(cards, query):
    """Apply the same domain restrictions to lexical and symptom candidates."""
    q = query.casefold()
    return {
        key: item
        for key, item in cards.items()
        if key == q
        or not item["requires_any"]
        or any(token.casefold() in q for token in item["requires_any"].split("|"))
        or has_symptoms(item, query)
        or ("# " + q + "\n") in item["text"].casefold()
    }


def candidates(cards: dict, query: str) -> set[str]:
    """Require distinct symptom groups. A conflict never silently selects a winner."""
    q = re.sub(r"\s+", "", query.casefold())
    if q in cards:
        return {q}
    winners = set()
    for key, info in eligible(cards, query).items():
        title = re.search(r"(?m)^# (.+)$", info["text"]) or re.search(
            r"(?m)^name: (.+)$", info["text"]
        )
        if title and re.sub(r"\s+", "", title[1].casefold()) == q:
            winners.add(key)
            continue
        if has_symptoms(info, query):
            winners.add(key)
    return winners


def match(cards: dict, query: str) -> str | None:
    winners = candidates(cards, query)
    return next(iter(winners)) if len(winners) == 1 else None


def check_registry(base):
    """Validate registration separately from runtime eligibility."""
    load(base)
    data = json.loads((base / "experience.json").read_text(encoding="utf8"))
    registered = {card["path"] for card in data["cards"].values()}
    missing = [
        p.name
        for p in (base / "incidents").glob("*.md")
        if p.relative_to(base).as_posix() not in registered
    ]
    if missing:
        raise ValueError("unregistered cards: " + ", ".join(sorted(missing)))


def export(base: Path, dest: Path) -> None:
    cards = load(base)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    if not cards:
        raise ValueError("empty catalog")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "brain"
        (stage / "codebase").mkdir(parents=True)
        entries = {}
        for key, item in cards.items():
            rel = f"codebase/{key}.md"
            (stage / rel).write_text(item["text"], encoding="utf8", newline="\n")
            entries[key] = {
                "path": rel,
                "scope": "generic",
                "when": item["when"],
                "requires_any": item["requires_any"],
            }
        (stage / "index.md").write_text(
            "".join(f"- [[codebase/{k}]]\n" for k in entries), encoding="utf8"
        )
        (stage / "experience.json").write_text(
            json.dumps({"schema": 1, "cards": entries}, ensure_ascii=False, indent=2)
            + "\n",
            encoding="utf8",
        )
        if load(stage) != {
            key: dict(item, path=entries[key]["path"]) for key, item in cards.items()
        }:
            raise ValueError("export mismatch")
        stage.rename(dest)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--base", type=Path, default=Path(__file__).resolve().parents[1] / "wiki"
    )
    cli.add_argument("action", choices=["read", "lookup", "export", "check"])
    cli.add_argument("value", nargs="?")
    args = cli.parse_args()
    if args.action != "check" and not args.value:
        cli.error("missing id, query or destination")
    if args.action == "export":
        export(args.base, Path(args.value))
    else:
        cards = load(args.base)
        if args.action == "check":
            check_registry(args.base)
            print(len(cards))
        elif args.action == "lookup":
            print(match(cards, args.value) or "")
        else:
            print(cards[args.value]["text"])
