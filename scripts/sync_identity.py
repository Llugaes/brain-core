"""Resolve the explicit private repository used by the two sync channels.

The binding is device-local.  A missing binding deliberately keeps sync local,
except for an existing legacy installation whose remote anchor and trusted
external-brain origin identify the old private repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile

import codex_dialogue as dialogue

FILE = "sync-identity.json"
SCHEMA = 1
CHANNELS = {"experience", "portable"}
GITHUB_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_SSH_RE = re.compile(r"^git@github\.com:([^/]+)/([^/]+?)(?:\.git)?$")
GITHUB_HTTPS_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$")
IDENTITY_RE = re.compile(r"^.+ <[^<>\s]+>$")
LOCAL_ID_KEY = "codex.syncIdentityId"


class IdentityError(RuntimeError):
    """A binding is missing, malformed, retargeted, or unauthorized."""


def _require(condition, message="invalid sync identity"):
    if not condition:
        raise IdentityError(message)


def _base_path(base):
    value = Path(base).expanduser().resolve()
    _require(value.is_absolute())
    value.mkdir(parents=True, exist_ok=True)
    return value


def _identity_file(base):
    path = _base_path(base) / FILE
    _require(dialogue.safe_file(path), "unsafe sync identity path")
    return path


def _normalize_identity(value):
    value = str(value).strip()
    _require(bool(IDENTITY_RE.fullmatch(value)), "invalid commit identity")
    return value


def _canonical_github_remote(name):
    _require(bool(GITHUB_RE.fullmatch(name)), "invalid GitHub repository")
    return f"git@github.com:{name}.git"


def _github_name(value):
    value = str(value).strip()
    match = GITHUB_SSH_RE.fullmatch(value) or GITHUB_HTTPS_RE.fullmatch(value)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    return value


def _validate(data):
    _require(type(data) is dict and data.get("schema") == SCHEMA)
    kind = data.get("kind")
    _require(kind in {"github", "local"})
    _normalize_identity(data.get("identity", ""))
    repo_id = str(data.get("repo_id", ""))
    _require(1 <= len(repo_id) <= 256)
    if kind == "github":
        name = data.get("name")
        _require(type(name) is str and bool(GITHUB_RE.fullmatch(name)))
        _require(data.get("remote") == _canonical_github_remote(name))
        _require(type(data.get("private")) is bool and data["private"])
    else:
        path = Path(str(data.get("path", ""))).expanduser()
        _require(path.is_absolute() and path == path.resolve())
        _require(data.get("remote") == str(path))
    return data


def read_binding(base):
    """Read and validate the device-local binding, returning ``None`` if absent."""

    path = _identity_file(base)
    if not path.exists():
        return None
    _require(path.stat().st_size <= 64_000, "sync identity is too large")
    try:
        data = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError) as exc:
        raise IdentityError("invalid sync identity file") from exc
    return dict(_validate(data))


def write_binding(base, binding):
    """Atomically save a validated device-local binding."""

    data = _validate(dict(binding))
    path = _identity_file(base)
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", delete=False, mode="w", encoding="utf8"
    ) as temp:
        temp.write(encoded)
        temporary = Path(temp.name)
    temporary.replace(path)
    return data


def _run(args, cwd=None, *, input=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    result = subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input,
        capture_output=True,
        check=False,
        timeout=35,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise IdentityError("command failed: " + str(args[0]))
    return result.stdout


def commit_identity(root=None):
    """Return the independent author/committer identity used for sync commits."""

    root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    author = (
        _run(["git", "var", "GIT_AUTHOR_IDENT"], root).decode().split(">", 1)[0] + ">"
    )
    committer = (
        _run(["git", "var", "GIT_COMMITTER_IDENT"], root).decode().split(">", 1)[0]
        + ">"
    )
    _require(author == committer, "author and committer identities differ")
    return _normalize_identity(author)


def _existing_binding(base, candidate, rebind=False):
    current = read_binding(base)
    if current is None:
        return None
    if current == candidate:
        return current
    _require(rebind is True, "sync identity already bound")
    raise IdentityError("rebinding is disabled until the old mirror is migrated")


def _github_info(repo):
    _require(type(repo) is str and bool(GITHUB_RE.fullmatch(repo)))
    _require(
        repo.split("/")[1].lower()
        not in ("brain-core", "external-brain", "personal-hub", ".", ".."),
        "dedicated data repo required",
    )
    try:
        login = _run(["gh", "api", "user", "--jq", ".login"]).decode().strip()
    except UnicodeError as exc:
        raise IdentityError("invalid GitHub account response") from exc
    _require(login == repo.split("/", 1)[0], "GitHub account does not own repository")
    try:
        payload = json.loads(
            _run(
                [
                    "gh",
                    "repo",
                    "view",
                    repo,
                    "--json",
                    "id,nameWithOwner,visibility",
                ]
            )
        )
    except (ValueError, UnicodeError) as exc:
        raise IdentityError("invalid GitHub repository response") from exc
    _require(payload.get("nameWithOwner") == repo, "GitHub repository changed")
    _require(payload.get("visibility") == "PRIVATE", "GitHub repository is not private")
    repo_id = str(payload.get("id", ""))
    _require(repo_id, "GitHub repository has no stable ID")
    return repo_id


def bind_github(base, repo, *, root=None, rebind=False):
    """Bind a new device to a verified private GitHub repository."""

    name = _github_name(repo)
    repo_id = _github_info(name)
    candidate = {
        "schema": SCHEMA,
        "kind": "github",
        "name": name,
        "remote": _canonical_github_remote(name),
        "repo_id": repo_id,
        "private": True,
        "identity": commit_identity(root),
    }
    existing = _existing_binding(base, candidate, rebind=rebind)
    return existing or write_binding(base, candidate)


def _bare_repo(path):
    path = Path(path).expanduser().resolve()
    _require(path.is_absolute())
    _require(
        _run(["git", "rev-parse", "--is-bare-repository"], path).strip() == b"true",
        "local sync target must be a bare repository",
    )
    return path


def _local_marker(path):
    try:
        return (
            _run(["git", "config", "--local", "--get", LOCAL_ID_KEY], path)
            .decode()
            .strip()
        )
    except IdentityError:
        return ""


def _local_owner(path, identity, *, create=False):
    digest = hashlib.sha256(identity.encode()).hexdigest()
    name = "codex.syncIdentityOwner"
    if create:
        _run(["git", "config", "--local", name, digest], path)
    owner = _run(["git", "config", "--local", "--get", name], path).decode().strip()
    _require(owner == digest, "local repository belongs to a different identity")


def bind_local(base, bare_path, *, root=None, rebind=False):
    """Bind a new device to a marked local bare repository."""

    path = _bare_repo(bare_path)
    marker = _local_marker(path)
    repo_id = marker or "local-" + uuid.uuid4().hex
    if marker and not rebind:
        current = read_binding(base)
        _require(
            current is not None and current.get("repo_id") == marker,
            "local target belongs to another binding",
        )
    candidate = {
        "schema": SCHEMA,
        "kind": "local",
        "path": str(path),
        "remote": str(path),
        "repo_id": repo_id,
        "identity": commit_identity(root),
    }
    existing = _existing_binding(base, candidate, rebind=rebind)
    if not marker:
        _require(
            not _run(["git", "for-each-ref", "--count=1"], path).strip(),
            "require an empty data repository",
        )
        _run(["git", "config", "--local", LOCAL_ID_KEY, repo_id], path)
        _require(_local_marker(path) == repo_id)
    _local_owner(path, candidate["identity"], create=not marker)
    if existing:
        return existing
    return write_binding(base, candidate)


def verify(binding):
    """Recheck the target identity before a sync operation."""

    _validate(binding)
    if binding["kind"] == "github":
        _require(
            _github_info(binding["name"]) == binding["repo_id"],
            "GitHub repository was retargeted",
        )
    else:
        path = _bare_repo(binding["path"])
        _local_owner(path, binding["identity"])
        _require(
            _local_marker(path) == binding["repo_id"],
            "local sync target was retargeted",
        )
    return binding


def verify_commit_identity(binding, actual):
    _require(
        _normalize_identity(actual) == binding.get("identity"),
        "sync commit identity changed",
    )


def _trusted_external_origin(external_root=None):
    root = (
        Path(
            external_root
            or os.environ.get("CODEX_EXTERNAL_BRAIN")
            or (Path.home() / "external-brain")
        )
        .expanduser()
        .resolve()
    )
    if not root.is_dir():
        return None
    try:
        raw = (
            _run(["git", "config", "--get", "remote.origin.url"], root).decode().strip()
        )
    except IdentityError:
        return None
    name = _github_name(raw)
    if not name.lower().endswith("/external-brain"):
        return None
    owner = name.split("/", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner):
        return None
    return owner


def legacy_binding(base, channel, *, anchor=False, external_root=None, root=None):
    """Derive the old private target only from a real legacy anchor and trusted origin."""

    _require(channel in CHANNELS)
    if not anchor:
        return None
    _require(
        type(anchor) is str and bool(re.fullmatch(r"[0-9a-f]{40}", anchor)),
        "invalid legacy remote anchor",
    )
    if (Path(base) / "local-learning.enabled").exists() or not (
        Path(root or Path(__file__).resolve().parents[1]) / ".git"
    ).exists():
        raise IdentityError("saved sync target unavailable")
    owner = _trusted_external_origin(external_root)
    if not owner:
        return None
    bound_identity = commit_identity(root)
    _require(
        bound_identity.split(" <", 1)[0].lower() == owner.lower(),
        "legacy origin and commit identity differ",
    )
    return {
        "schema": SCHEMA,
        "kind": "github",
        "name": owner + "/brain-experience",
        "remote": f"git@github.com:{owner}/brain-experience.git",
        "repo_id": "legacy:" + owner + "/brain-experience",
        "private": True,
        "identity": bound_identity,
        "legacy": True,
    }


def resolve(
    base, channel, *, anchor=False, test_remote=None, external_root=None, root=None
):
    """Resolve a channel target. ``test_remote`` preserves the test-only contract."""

    _require(channel in CHANNELS)
    if test_remote is not None:
        path = Path(test_remote).expanduser().resolve()
        _require(path.is_absolute())
        return {"schema": SCHEMA, "kind": "test", "remote": str(path), "legacy": False}
    binding = read_binding(base)
    if binding is not None:
        verify_commit_identity(binding, commit_identity(root))
        return verify(binding)
    return legacy_binding(
        base,
        channel,
        anchor=anchor,
        external_root=external_root,
        root=root,
    )


def display(binding):
    """Return a redacted status object suitable for CLI output."""

    if binding is None:
        return {"mode": "local-only"}
    return {
        "mode": binding.get("kind"),
        "repo_id": binding.get("repo_id"),
        "legacy": bool(binding.get("legacy")),
    }


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "bind-github", "bind-local"])
    parser.add_argument(
        "--base",
        type=Path,
        default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        / "engineering-experience",
    )
    parser.add_argument("--repo")
    parser.add_argument("--path", type=Path)
    options = parser.parse_args(argv)
    if options.command == "status":
        print(
            json.dumps(
                display(read_binding(options.base)), ensure_ascii=False, sort_keys=True
            )
        )
    elif options.command == "bind-github":
        _require(options.repo, "--repo is required")
        print(
            json.dumps(
                display(bind_github(options.base, options.repo)),
                ensure_ascii=False,
                sort_keys=True,
            )
        )
    else:
        _require(options.path, "--path is required")
        print(
            json.dumps(
                display(bind_local(options.base, options.path)),
                ensure_ascii=False,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
