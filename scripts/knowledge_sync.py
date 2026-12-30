"""Synchronise an explicitly bound user's Markdown notes through Git.

The synchroniser deliberately keeps identity verification in sync_identity.
This module only consumes a verified binding and never treats the binding JSON
as proof by itself.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

BRANCH = "notes-v1"
STATE_NAME = ".knowledge-sync-state.json"
IDENTITY_NAME = "sync-identity.json"
SCHEMA = 1
_REPARSE_POINT = 0x400
_INSTRUCTION_NAMES = {
    "agents.md",
    "agents.override.md",
    "skill.md",
    "claude.md",
    "codex.md",
    "gemini.md",
    "instructions.md",
    "prompt.md",
    "system.md",
    "config.md",
    "credentials.md",
    "secrets.md",
    "tokens.md",
}
_SENSITIVE_PARTS = {
    "config",
    "configs",
    "credential",
    "credentials",
    "secret",
    "secrets",
    "token",
    "tokens",
    "state",
    "chat",
    "chats",
    "session",
    "sessions",
    "conversation",
    "conversations",
    "history",
    "transcript",
    "raw",
}


class SyncError(Exception):
    """A local binding, repository, or safety error."""


def _is_reparse(path: Path) -> bool:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def _is_link(path: Path) -> bool:
    return (
        path.is_symlink()
        or _is_reparse(path)
        or bool(getattr(path, "is_junction", lambda: False)())
    )


def _validate_root(path: Path, label: str) -> Path:
    if _is_link(path):
        raise SyncError(f"{label}_linked")
    if not path.is_dir():
        raise SyncError(f"{label}_missing")
    return path.resolve()


def _safe_relative_path(value: str) -> str | None:
    if not value or "\\" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        return None
    if not path.parts or path.suffix.casefold() != ".md":
        return None
    from brain_library import SKIP

    if any(
        part.startswith((".", "~", "$"))
        or ":" in part
        or part.casefold() in SKIP
        or part.rstrip(". ") != part
        or (hasattr(os.path, "isreserved") and os.path.isreserved(part))
        for part in path.parts
    ):
        return None
    names = {part.casefold() for part in path.parts}
    if path.name.casefold() in _INSTRUCTION_NAMES or names & _SENSITIVE_PARTS:
        return None
    return path.as_posix()


def _eligible_name(path: Path | PurePosixPath) -> bool:
    return _safe_relative_path(path.as_posix()) is not None


def _scan_notes(root: Path) -> tuple[dict[str, bytes], list[dict[str, str]]]:
    files: dict[str, bytes] = {}
    skipped: list[dict[str, str]] = []

    def walk(folder: Path, relative: str = "") -> None:
        try:
            entries = sorted(folder.iterdir(), key=lambda item: item.name.casefold())
        except OSError as exc:
            raise SyncError(f"notes_read_failed:{exc.__class__.__name__}") from exc
        for entry in entries:
            rel = f"{relative}/{entry.name}" if relative else entry.name
            if _is_link(entry):
                skipped.append({"path": rel.replace("\\", "/"), "reason": "linked"})
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                skipped.append({"path": rel.replace("\\", "/"), "reason": "unreadable"})
                continue
            hidden = bool(getattr(info, "st_file_attributes", 0) & 0x2)
            if entry.is_dir():
                if (
                    hidden
                    or entry.name.startswith(".")
                    or entry.name.casefold() in _SENSITIVE_PARTS
                ):
                    skipped.append(
                        {"path": rel.replace("\\", "/"), "reason": "hidden_or_config"}
                    )
                    continue
                walk(entry, rel)
                continue
            if hidden:
                skipped.append(
                    {"path": rel.replace("\\", "/"), "reason": "hidden_or_config"}
                )
                continue
            if not entry.is_file() or not _eligible_name(PurePosixPath(rel)):
                if entry.name.casefold().endswith(".md"):
                    skipped.append(
                        {"path": rel.replace("\\", "/"), "reason": "ineligible"}
                    )
                continue
            if info.st_nlink > 1:
                skipped.append({"path": rel.replace("\\", "/"), "reason": "hardlink"})
                continue
            try:
                content = (
                    entry.read_bytes() if info.st_size <= 2 * 1024 * 1024 else None
                )
                if content is None or not _public_note(content):
                    skipped.append({"path": rel, "reason": "excluded"})
                else:
                    files[rel] = content
            except OSError as exc:
                raise SyncError(f"notes_read_failed:{exc.__class__.__name__}") from exc

    walk(root)
    return files, skipped


def _sha(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _safe_local_file(root: Path, rel: str) -> Path:
    if _safe_relative_path(rel) != rel:
        raise SyncError("unsafe_path")
    target = root.joinpath(*PurePosixPath(rel).parts)
    current = root
    for part in PurePosixPath(rel).parts[:-1]:
        current = current / part
        if current.exists() and _is_link(current):
            raise SyncError("local_parent_linked")
    if target.exists() and _is_link(target):
        raise SyncError("local_target_linked")
    try:
        if target.exists() and target.stat(follow_symlinks=False).st_nlink > 1:
            raise SyncError("local_target_hardlink")
    except OSError as exc:
        raise SyncError("local_target_unreadable") from exc
    return target


def _local_current(root: Path, rel: str) -> bytes | None:
    target = _safe_local_file(root, rel)
    if not target.exists():
        return None
    if not target.is_file():
        raise SyncError("local_target_not_file")
    return target.read_bytes()


def _write_local(root: Path, rel: str, data: bytes) -> None:
    target = _safe_local_file(root, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_local_file(target, data)


def _write_local_file(target, data):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        handle.write(data)
        temp = Path(handle.name)
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def _delete_local(root: Path, rel: str) -> None:
    target = _safe_local_file(root, rel)
    if target.exists():
        target.unlink()


def _conflict_name(path: str, content: bytes, occupied: set[str]) -> str:
    pure = PurePosixPath(path)
    stem = pure.stem + ".sync-conflict-" + _sha(content)[:12]
    candidate = str(pure.with_name(stem + pure.suffix))
    index = 2
    while candidate in occupied:
        candidate = str(pure.with_name(f"{stem}-{index}{pure.suffix}"))
        index += 1
    return candidate


def _merge(
    local: dict[str, bytes], remote: dict[str, bytes], state_files: dict[str, Any]
) -> tuple[dict[str, bytes], dict[str, bytes], list[str]]:
    desired_local, desired_remote = dict(local), dict(remote)
    conflicts: list[str] = []
    for rel in sorted(set(local) | set(remote) | set(state_files)):
        ldata, rdata = local.get(rel), remote.get(rel)
        entry = state_files.get(rel) if isinstance(state_files.get(rel), dict) else {}
        baseline_local = entry.get("local", "__missing__")
        baseline_remote = entry.get("remote", "__missing__")
        if baseline_local == "__missing__" and baseline_remote == "__missing__":
            local_changed, remote_changed = ldata is not None, rdata is not None
        else:
            local_changed = _sha(ldata) != baseline_local
            remote_changed = _sha(rdata) != baseline_remote
        if ldata is not None and rdata is not None and ldata == rdata:
            continue
        if local_changed and not remote_changed:
            if ldata is None:
                desired_remote.pop(rel, None)
            else:
                desired_remote[rel] = ldata
        elif remote_changed and not local_changed:
            if rdata is None:
                desired_local.pop(rel, None)
            else:
                desired_local[rel] = rdata
        elif local_changed and remote_changed:
            conflicts.append(rel)
            if ldata is not None and rdata is not None:
                artifact = _conflict_name(
                    rel, rdata, set(desired_local) | set(desired_remote)
                )
                desired_local[artifact], desired_remote[artifact] = rdata, rdata
                desired_remote[rel] = ldata
            elif ldata is None and rdata is not None:
                desired_local[rel] = rdata
            elif ldata is not None and rdata is None:
                desired_remote[rel] = ldata
    return desired_local, desired_remote, conflicts


def _apply_local(
    root: Path, before: dict[str, bytes], desired: dict[str, bytes]
) -> tuple[list[str], list[str]]:
    writes: list[str] = []
    deletes: list[str] = []
    for rel in sorted(set(before) | set(desired)):
        current = _local_current(root, rel)
        if current != before.get(rel):
            raise SyncError("local_changed_during_sync")
        target = desired.get(rel)
        if target is None:
            if current is not None:
                _delete_local(root, rel)
                deletes.append(rel)
        elif current != target:
            _write_local(root, rel, target)
            writes.append(rel)
    return writes, deletes


def _public_note(data):
    import re

    from brain_library import MAX_BYTES, PRIVATE, core, md

    if len(data) > MAX_BYTES or b"\0" in data:
        return False
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return False
    fm, start = core.extract_frontmatter(text)
    if (
        PRIVATE.search(fm)
        or core.is_expired(fm)
        or text.startswith("---\n")
        and start == 1
        and re.search(r"(?im)^(?:private|status)\s*:", text[:2048])
    ):
        return False
    if md.redact_search_only_blocks(text)[1]:
        return False
    # Unreviewed secrets are not suitable for a note replica.
    return not re.search(
        r"(?im)(-{5}BEGIN [^-\n]*PRIVATE KEY-{5}|\b(?:gh[pours]_|github_pat_|sk-)[\w-]{16,}|\b(?:password|access_token|api[_-]?key|authorization)\s*[:=]\s*\S+)",
        text,
    )


def _exchange(work, binding, state, local, result, identity, notes):
    """No working-tree checkout, hooks or Git filters. Compare opaque bytes, including line endings."""
    from experience_exchange import call

    url = binding["remote"]

    def git(*args, body=b""):
        return call(
            ["git", "-c", "core.hooksPath=" + str(work / ".disabled"), *args],
            work,
            body,
        )

    git("init", "--bare", "-q")
    if git("ls-remote", "--get-url", url).decode().strip() != url:
        raise SyncError("remote_redirect")
    ref = "refs/heads/" + BRANCH
    previous = state.get("head", "")
    old = {}
    head = ""
    if git("ls-remote", url, ref).strip():
        git("fetch", "--quiet", "--no-tags", url, ref)
        head = git("rev-parse", "FETCH_HEAD").decode().strip()
        if previous and previous != head:
            git("merge-base", "--is-ancestor", previous, head)
        names = set()
        for item in git("ls-tree", "-z", "-rl", head).split(b"\0"):
            if not item:
                continue
            header, raw = item.split(b"\t", 1)
            mode, kind, oid, size = header.split()
            name = raw.decode("utf8")
            if (
                mode != b"100644"
                or kind != b"blob"
                or int(size) > 2 * 1024 * 1024
                or _safe_relative_path(name) != name
                or name.casefold() in names
            ):
                raise SyncError("ineligible_remote_entry")
            names.add(name.casefold())
            raw = git("cat-file", "blob", oid.decode("ascii"))
            if not _public_note(raw):
                raise SyncError("private_remote_entry")
            old[name] = raw
    elif previous:
        raise SyncError("missing_remote_history")
    result["transmitted"] = True
    want, remote, conflicts = _merge(local, old, state.get("files", {}))
    result["conflicts"] = conflicts
    if len({k.casefold() for k in want}) != len(want):
        raise SyncError("case_collision")
    # Complete every local guard before trying a non-forced push.
    for rel in set(local) | set(want):
        if _local_current(notes, rel) != local.get(rel):
            raise SyncError("local_changed_during_sync")
    result["git"] = "unchanged"
    if remote != old:
        index = []
        for name, data in sorted(remote.items()):
            oid = git("hash-object", "-w", "--stdin", body=data).strip()
            index.append(b"100644 " + oid + b"\t" + name.encode() + b"\0")
        git("read-tree", "--empty")
        if index:
            git("update-index", "-z", "--index-info", body=b"".join(index))
        tree = git("write-tree").decode().strip()
        person = binding["identity"]
        name, email = person[:-1].rsplit(" <", 1)
        msg = "chore: 同步个人知识库"
        revision = (
            git(
                "-c",
                "user.name=" + name,
                "-c",
                "user.email=" + email,
                "commit-tree",
                tree,
                *(["-p", head] if head else []),
                body=(msg + "\n").encode(),
            )
            .decode()
            .strip()
        )
        if git(
            "log", "-1", "--format=%an <%ae>%n%cn <%ce>%n%B", revision
        ).decode().strip().splitlines() != [person, person, msg]:
            raise SyncError("commit_identity_mismatch")
        if identity.verify(binding) != binding:
            raise SyncError("identity_changed")
        git("push", "--quiet", url, revision + ":" + ref)
        if git("ls-remote", url, ref).decode().split()[0] != revision:
            raise SyncError("remote_not_confirmed")
        head = revision
        result["git"] = "pushed"
        result["uploaded"] = sorted(
            k for k in set(remote) | set(old) if remote.get(k) != old.get(k)
        )
    return want, remote, head


def cycle(base: Path, notes: Path):
    import sync_identity as identity

    result = {
        "status": "disabled",
        "transmitted": False,
        "branch": BRANCH,
        "uploaded": [],
        "downloaded": [],
        "deleted": [],
        "skipped": [],
        "conflicts": [],
    }
    try:
        base = _validate_root(base, "base")
        notes = _validate_root(notes, "notes")
        if not (base / IDENTITY_NAME).is_file():
            return result
        binding = identity.read_binding(base)
        if not binding:
            return result
        identity.verify_commit_identity(binding, identity.commit_identity())
        if identity.verify(binding) != binding:
            raise SyncError("identity_rejected")
        key = _sha(
            json.dumps(
                [binding["repo_id"], binding["remote"], binding["identity"]]
            ).encode()
        )
        path = base / STATE_NAME
        state = (
            json.loads(path.read_bytes())
            if os.path.lexists(path)
            and not _is_link(path)
            and path.stat().st_nlink == 1
            else {}
        )
        if os.path.lexists(path) and (
            not isinstance(state, dict)
            or state.get("schema") != SCHEMA
            or state.get("binding_key") != key
        ):
            raise SyncError("binding_changed")
        local, result["skipped"] = _scan_notes(notes)
        with tempfile.TemporaryDirectory(prefix="notes-") as temp:
            wanted, remote, head = _exchange(
                Path(temp), binding, state, local, result, identity, notes
            )
        writes, deletes = _apply_local(notes, local, wanted)
        result.update(downloaded=writes, deleted=deletes)
        wanted_state = {
            "schema": SCHEMA,
            "binding_key": key,
            "head": head,
            "files": {
                k: {"local": _sha(wanted.get(k)), "remote": _sha(remote.get(k))}
                for k in sorted(set(wanted) | set(remote))
            },
        }
        if wanted_state != state:
            _write_local_file(path, json.dumps(wanted_state, sort_keys=True).encode())
        result["status"] = "conflict" if result["conflicts"] else "ready"
    except SyncError as exc:
        result.update(status="error", reason=str(exc))
    except (
        OSError,
        subprocess.SubprocessError,
        RuntimeError,
        ValueError,
        AttributeError,
        TypeError,
        KeyError,
    ) as exc:
        result.update(
            status="offline"
            if isinstance(exc, (OSError, subprocess.SubprocessError))
            else "error",
            reason=type(exc).__name__,
        )
    return result
