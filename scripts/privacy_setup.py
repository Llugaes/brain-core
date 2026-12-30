"""Prepare the optional local privacy runtime without touching normal configs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

RUNTIME_ARCHIVE = {
    "name": "llama-b13605-bin-win-vulkan-x64.zip",
    "url": "https://github.com/ggml-org/llama.cpp/releases/download/b13605/llama-b13605-bin-win-vulkan-x64.zip",
    "sha256": "bd759724743a8cdcada1f6ba3fc907b1930265446ed9bf53bba328decd2670d4",
    "size": 31132342,
}

ARTIFACTS = (
    {
        "name": "local-Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
        "url": "https://www.modelscope.cn/models/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/master/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
        "sha256": "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
        "size": 2497281120,
    },
    {
        "name": "judge-gemma-3-4b-it-Q4_K_M.gguf",
        "url": "https://www.modelscope.cn/models/unsloth/gemma-3-4b-it-GGUF/resolve/master/gemma-3-4b-it-Q4_K_M.gguf",
        "sha256": "04a43a22e8d2003deda5acc262f68ec1005fa76c735a9962a8c77042a74a7d19",
        "size": 2489894016,
    },
)

RUNTIME_EXE_SHA256 = "0fbefd7266a18630596a27c6e266bcc5d86d6aa361f02d084c42f576f4a34873"
CONFIG_NAME = "privacy-runtime.json"
_ALLOWED_HOSTS = ("github.com", "release-assets.githubusercontent.com", "modelscope.cn")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ArtifactStatus:
    name: str
    path: str
    state: str
    sha256: str | None = None
    expected_sha256: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "name": self.name,
            "path": self.path,
            "state": self.state,
            "sha256": self.sha256,
            "expected_sha256": self.expected_sha256,
            "error": self.error,
        }


def _default_base() -> Path:
    codex_home = os.environ.get("CODEX_HOME")
    root = Path(codex_home) if codex_home else Path.home() / ".codex"
    return root / "engineering-experience"


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path.expanduser())))


def _ensure_directory(path: Path) -> None:
    if path.exists() and not path.is_dir():
        raise ValueError(f"not a directory: {path}")
    if path.is_symlink():
        raise ValueError(f"symlink directory is not allowed: {path}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _status(path: Path, expected: dict[str, object]) -> ArtifactStatus:
    if not path.exists():
        return ArtifactStatus(
            expected["name"], str(path), "missing", expected_sha256=expected["sha256"]
        )
    if not path.is_file() or path.is_symlink():
        return ArtifactStatus(
            expected["name"],
            str(path),
            "invalid",
            expected_sha256=expected["sha256"],
            error="regular file required",
        )
    actual = _sha256(path)
    state = "ready" if actual == expected["sha256"] else "invalid"
    return ArtifactStatus(
        expected["name"],
        str(path),
        state,
        actual,
        expected["sha256"],
        None if state == "ready" else "sha256 mismatch",
    )


def inspect_cache(cache: Path) -> dict[str, object]:
    """Read and hash known files. This function never creates or changes files."""

    cache = _absolute(cache)
    _ensure_directory(cache)
    model_status = [_status(cache / item["name"], item) for item in ARTIFACTS]
    exe = cache / "vulkan" / "llama-server.exe"
    runtime = {
        "name": "llama-server.exe",
        "path": str(exe),
        "state": "missing",
        "sha256": None,
        "expected_sha256": RUNTIME_EXE_SHA256,
        "error": None,
    }
    if exe.exists():
        if not exe.is_file() or exe.is_symlink():
            runtime.update(state="invalid", error="regular file required")
        else:
            actual = _sha256(exe)
            runtime.update(
                sha256=actual,
                state="ready" if actual == RUNTIME_EXE_SHA256 else "invalid",
            )
            if runtime["state"] == "invalid":
                runtime["error"] = "sha256 mismatch"
    statuses = [
        *(item.as_dict() for item in model_status),
        runtime,
    ]
    return {
        "cache": str(cache),
        "ready": all(item["state"] == "ready" for item in statuses),
        "artifacts": statuses,
    }


def _validate_url(url: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("dependency source must be public HTTPS")
    host = parsed.hostname.lower().rstrip(".")
    if not any(
        host == allowed or host.endswith("." + allowed) for allowed in _ALLOWED_HOSTS
    ):
        raise ValueError(f"unapproved dependency host: {host}")
    if parsed.fragment:
        raise ValueError("dependency source cannot contain a fragment")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _open(url: str, headers: dict[str, str]):
    _validate_url(url)
    opener = urllib.request.build_opener(_SafeRedirect)
    request = urllib.request.Request(
        url, headers={**headers, "Accept-Encoding": "identity"}
    )
    return opener.open(request, timeout=60)


def _download(
    url: str, target: Path, expected_size: int | None, expected_sha256: str
) -> None:
    """Download to a sibling .part file, resuming only with a valid range response."""

    part = target.with_name(target.name + ".part")
    if target.exists():
        if not target.is_file() or target.is_symlink():
            raise ValueError(f"invalid existing dependency: {target}")
        actual = _sha256(target)
        if actual != expected_sha256:
            raise ValueError(f"existing dependency failed validation: {target}")
        return
    if part.exists() and (not part.is_file() or part.is_symlink()):
        raise ValueError(f"invalid partial dependency: {part}")
    offset = part.stat().st_size if part.exists() else 0
    if expected_size is not None and offset > expected_size:
        raise ValueError(f"partial dependency is larger than expected: {part}")
    if expected_size is not None and offset == expected_size:
        if _sha256(part) != expected_sha256:
            raise OSError(f"partial dependency checksum mismatch: {target.name}")
        part.replace(target)
        return
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    try:
        response = _open(url, headers)
        status = getattr(response, "status", None)
        if status is None:
            status = response.getcode()
        if offset and status != 206:
            response.close()
            offset = 0
            response = _open(url, {})
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
        if status not in (200, 206):
            raise OSError(f"dependency HTTP status {status}")
        mode = "ab" if offset and status == 206 else "wb"
        with response, part.open(mode) as stream:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                stream.write(block)
    except urllib.error.URLError as exc:
        raise OSError(f"dependency download failed: {url}") from exc
    if expected_size is not None and part.stat().st_size != expected_size:
        raise OSError(f"incomplete dependency: {target.name}")
    if _sha256(part) != expected_sha256:
        raise OSError(f"dependency checksum mismatch: {target.name}")
    part.replace(target)


def _safe_extract(archive: Path, destination: Path) -> None:
    if not destination.is_dir() or any(destination.iterdir()):
        raise ValueError("runtime extraction directory must be empty")
    root = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            target = (destination / member.filename).resolve()
            if target != root and root not in target.parents:
                raise ValueError("runtime archive contains an unsafe path")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)


def _prepare_runtime(cache: Path, download: bool) -> None:
    runtime_dir = cache / "vulkan"
    exe = runtime_dir / "llama-server.exe"
    current = inspect_cache(cache)["artifacts"][-1]
    if current["state"] == "ready":
        return
    if runtime_dir.exists() and current["state"] != "ready":
        raise ValueError(f"existing runtime failed validation: {exe}")
    if not download:
        return
    archive = cache / RUNTIME_ARCHIVE["name"]
    _download(
        RUNTIME_ARCHIVE["url"],
        archive,
        RUNTIME_ARCHIVE["size"],
        RUNTIME_ARCHIVE["sha256"],
    )
    staging = Path(tempfile.mkdtemp(prefix="privacy-vulkan-", dir=cache))
    try:
        _safe_extract(archive, staging)
        extracted = staging / "llama-server.exe"
        if not extracted.exists():
            matches = list(staging.rglob("llama-server.exe"))
            if len(matches) != 1:
                raise ValueError("runtime archive has no unique llama-server.exe")
            extracted = matches[0]
        if _sha256(extracted) != RUNTIME_EXE_SHA256:
            raise ValueError("llama-server.exe failed validation")
        staging.replace(runtime_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _prepare_models(cache: Path, download: bool) -> None:
    for item in ARTIFACTS:
        target = cache / item["name"]
        state = _status(target, item)
        if state.state == "ready":
            continue
        if state.state == "invalid":
            raise ValueError(f"existing model failed validation: {target}")
        if download:
            _download(item["url"], target, item["size"], item["sha256"])


def _write_config(base: Path, cache: Path) -> bool:
    config = base / CONFIG_NAME
    if config.exists():
        if config.is_symlink() or not config.is_file():
            raise ValueError(f"invalid existing runtime config: {config}")
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"invalid existing runtime config: {config}") from exc
        configured = Path(data.get("cache", "")) if isinstance(data, dict) else Path()
        if not configured.is_absolute() or _absolute(configured) != cache:
            raise ValueError(f"existing runtime config points elsewhere: {config}")
        return False
    base.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"cache": str(cache)}, ensure_ascii=False, indent=2) + "\n"
    temporary = config.with_name(config.name + ".tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
    temporary.replace(config)
    return True


def prepare(
    cache: Path, base: Path | None = None, download: bool = False
) -> dict[str, object]:
    cache = _absolute(cache)
    base = _absolute(base or _default_base())
    _ensure_directory(cache)
    _ensure_directory(base)
    if download and not cache.exists():
        cache.mkdir(parents=True)
    _prepare_models(cache, download)
    _prepare_runtime(cache, download)
    status = inspect_cache(cache)
    config_written = False
    if status["ready"]:
        config_written = _write_config(base, cache)
    status["base"] = str(base)
    status["config"] = str(base / CONFIG_NAME)
    status["config_written"] = config_written
    status["download_requested"] = download
    return status


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="prepare the optional local privacy runtime"
    )
    parser.add_argument(
        "--cache", required=True, type=Path, help="isolated dependency cache directory"
    )
    parser.add_argument(
        "--base", type=Path, default=None, help="engineering-experience directory"
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="download missing, verified public dependencies",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    try:
        result = prepare(**vars(_parser().parse_args(argv)))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(
            json.dumps({"ready": False, "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
