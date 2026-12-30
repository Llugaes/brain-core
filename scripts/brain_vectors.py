"""Optional embedding providers. Imports and status checks do not load a model."""

from __future__ import annotations

import atexit
import base64
import hashlib
import http.client
import ipaddress
import json
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from brain_projection import ProjectionError, _acquire_lock
from semantic_index import sealed

LOCAL_MODEL = "BAAI/bge-small-zh-v1.5"
REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
MODEL_SOURCE = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}"
MODEL_DIR = f"bge-small-zh-v1.5-{REVISION[:7]}"
PACKAGES = ("onnxruntime==1.23.2", "tokenizers==0.22.2")
ARTIFACTS = {
    "model_int8.onnx": (
        "onnx/model_int8.onnx",
        23_903_394,
        "b9837c19ce154ff0726d398ee77abbc03a7faf0476c6f93016c84e531be7ebb5",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        439_125,
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
}
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
MAX_BATCH = 32
MAX_RESPONSE = 8 * 1024 * 1024
REMOTE_TIMEOUT = 7
LOCAL_TIMEOUT = 15
PROBE = "本地检索配置验证"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BASE_SETTINGS = {"mode": "off", "base_url": "", "model": "", "benchmark": False}


class VectorError(RuntimeError):
    """A user-facing error that carries no URL, request content or credentials."""


def _home() -> Path:
    if override := os.environ.get("BRAIN_VECTOR_HOME"):
        return Path(override).expanduser().resolve()
    if os.name == "nt" and (appdata := os.environ.get("LOCALAPPDATA")):
        return Path(appdata) / "ExternalBrain" / "vectors"
    return Path.home() / ".codex" / "brain-vectors"


def _read(name: str, default):
    try:
        return json.loads((_home() / name).read_bytes())
    except (OSError, ValueError):
        return default


def _write(name: str, value) -> None:
    home = _home()
    try:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(
            dir=home, prefix=".vectors-", delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(
                    json.dumps(value, ensure_ascii=False, allow_nan=False).encode(
                        "utf-8"
                    )
                )
                handle.close()
                temporary.replace(home / name)
            finally:
                handle.close()
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        raise VectorError("无法保存本机向量设置。") from None


def _base_url(raw: str) -> str:
    try:
        value = raw.strip()
        if not value or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\?#]", value):
            raise ValueError
        parts = urllib.parse.urlsplit(value)
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii")
        port = parts.port
        if port == 0:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
            host = address.compressed
            loopback = address.is_loopback
            if address.version == 6:
                host = f"[{host}]"
        except ValueError:
            loopback = host == "localhost"
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                raise ValueError from None
        if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
            raise ValueError
        if any(ord(char) > 127 for char in parts.path):
            raise ValueError
        if port not in (None, 443 if parts.scheme == "https" else 80):
            host += f":{port}"
        return f"{parts.scheme}://{host}{parts.path.rstrip('/')}"
    except (ValueError, UnicodeError, AttributeError):
        raise VectorError(
            "填写有效的 HTTPS 或 HTTP 回环地址，地址中不能包含凭据、查询参数或片段。"
        ) from None


def _settings() -> dict:
    data = _read("settings.json", {})
    if not isinstance(data, dict):
        return BASE_SETTINGS.copy()
    settings = {**BASE_SETTINGS, "benchmark": data.get("benchmark") is True}
    if data.get("mode") == "local":
        return {**settings, "mode": "local", "model": LOCAL_MODEL}
    if data.get("mode") != "remote":
        return settings
    try:
        base = _base_url(data.get("base_url", ""))
        model = _model_name(data.get("model"))
    except VectorError:
        return settings
    key = data.get("protected_key", "")
    dimensions = data.get("dimensions")
    return {
        **settings,
        "mode": "remote",
        "base_url": base,
        "model": model,
        "protected_key": key if isinstance(key, str) else "",
        "dimensions": dimensions
        if type(dimensions) is int and 0 < dimensions <= 8192
        else None,
    }


def _model_name(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise VectorError("填写远程 embedding 模型名。")
    return value.strip()


def _key_value(value) -> str:
    if not isinstance(value, str):
        raise VectorError("填写有效的 API Key。")
    value = value.strip()
    if len(value) > 4096 or any(not 33 <= ord(char) <= 126 for char in value):
        raise VectorError("填写有效的 API Key。")
    return value


def _protect_key(base: str, value: str) -> str:
    try:
        data = json.dumps([base, value]).encode("ascii")
        return base64.b64encode(sealed(data)).decode("ascii")
    except (AttributeError, OSError, ValueError):
        raise VectorError("本机无法使用系统保护保存 API Key。") from None


def _open_key(settings: dict) -> str:
    if not (value := settings.get("protected_key")):
        return ""
    try:
        base, key = json.loads(sealed(base64.b64decode(value, validate=True), True))
        if base != settings["base_url"]:
            raise ValueError
        return _key_value(key)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, VectorError):
        raise VectorError("无法解锁此地址的 API Key，请重新输入。") from None


def _runtime_python(home: Path) -> Path:
    return (
        home / "runtime-1" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )


def _runtime_ready(home: Path) -> bool:
    try:
        return _runtime_python(home).is_file() and (
            home / "runtime-1" / ".ready"
        ).read_text(encoding="utf-8").splitlines() == list(PACKAGES)
    except OSError:
        return False


def _asset_present(home: Path, name: str) -> bool:
    try:
        return (home / MODEL_DIR / name).stat().st_size == ARTIFACTS[name][1]
    except OSError:
        return False


def _local_ready(home: Path) -> bool:
    return _runtime_ready(home) and all(
        _asset_present(home, name) for name in ARTIFACTS
    )


def status() -> dict:
    settings = _settings()
    return {
        "mode": settings["mode"],
        "base_url": settings["base_url"],
        "model": settings["model"],
        "has_key": bool(settings.get("protected_key")),
        "benchmark": settings["benchmark"],
        "local_ready": _local_ready(_home()),
    }


def comparison() -> list:
    data = _read("comparison.json", [])
    return data if isinstance(data, list) else []


def save_comparison(rows: list) -> None:
    if not isinstance(rows, list):
        raise VectorError("对照结果须为列表。")
    _write("comparison.json", rows)


def fingerprint(local: bool = False, *, snapshot=None) -> str:
    if local:
        mode, base, model = "local", "", LOCAL_MODEL
    else:
        settings = _settings() if snapshot is None else snapshot
        mode, base, model = (settings[key] for key in ("mode", "base_url", "model"))
    if mode == "off":
        return "off"
    identity = [mode, base, model]
    if mode == "local":
        identity.extend(
            (REVISION, ARTIFACTS["model_int8.onnx"][2], QUERY_PREFIX, "cls-l2-512")
        )
    else:
        identity.append(settings["dimensions"])
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _HttpsDownload(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _remote_call(
    settings: dict, key: str, texts: list[str], deadline: float
) -> tuple[list, int | None]:
    base = settings["base_url"]
    url = base if base.endswith("/embeddings") else f"{base}/embeddings"
    parts = urllib.parse.urlsplit(url)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if parts.scheme == "http" and parts.hostname == "localhost":
        # Keep plaintext requests on loopback even if localhost resolution is overridden.
        headers["Host"] = parts.netloc
        url = urllib.parse.urlunsplit(
            parts._replace(netloc=parts.netloc.replace("localhost", "127.0.0.1"))
        )
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = json.dumps({"input": texts, "model": settings["model"]}).encode("utf-8")
    request = urllib.request.Request(url, body, headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(
            request, timeout=_budget(deadline, REMOTE_TIMEOUT)
        ) as response:
            contents = bytearray()
            while chunk := response.read1(65536):
                contents.extend(chunk)
                if len(contents) > MAX_RESPONSE or time.perf_counter() > deadline:
                    raise ValueError
        payload = json.loads(contents)
        rows = payload["data"]
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise ValueError
        vectors = [None] * len(texts)
        for row in rows:
            index = row["index"]
            if (
                type(index) is not int
                or not 0 <= index < len(vectors)
                or vectors[index] is not None
            ):
                raise ValueError
            vectors[index] = row["embedding"]
        usage = payload.get("usage")
        tokens = (
            usage.get("prompt_tokens", usage.get("total_tokens"))
            if isinstance(usage, dict)
            else None
        )
        return _validated(vectors, len(texts)), tokens if type(
            tokens
        ) is int and tokens >= 0 else None
    except urllib.error.HTTPError as exc:
        with exc:
            raise VectorError(f"远程 embedding 请求失败（HTTP {exc.code}）。") from None
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        OverflowError,
        http.client.HTTPException,
    ):
        raise VectorError("远程 embedding 请求超时、连接失败或返回无效结果。") from None


_remote_slots = threading.BoundedSemaphore(4)


def _budget(deadline: float | None, default: float) -> float:
    remaining = (
        default if deadline is None else min(default, deadline - time.perf_counter())
    )
    if remaining <= 0:
        raise VectorError("embedding 请求超时。")
    return remaining


def _remote(
    settings: dict, key: str, texts: list[str], deadline: float | None = None
) -> tuple[list, int | None]:
    # DNS and socket inactivity timeouts alone do not bound total request time.
    wait = _budget(deadline, REMOTE_TIMEOUT)
    deadline = time.perf_counter() + wait
    if not _remote_slots.acquire(blocking=False):
        raise VectorError("远程 embedding 请求繁忙。")
    result = queue.Queue(maxsize=1)

    def run():
        try:
            result.put(_remote_call(settings, key, texts, deadline))
        except VectorError as exc:
            result.put(VectorError(str(exc)))
        finally:
            _remote_slots.release()

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _remote_slots.release()
        raise VectorError("远程 embedding 请求无法启动。") from None
    try:
        response = result.get(timeout=_budget(deadline, REMOTE_TIMEOUT))
    except queue.Empty:
        raise VectorError("远程 embedding 请求超时。") from None
    if isinstance(response, VectorError):
        raise response
    return response


def _validated(vectors, count: int) -> list[list[float]]:
    if not isinstance(vectors, list) or len(vectors) != count:
        raise ValueError
    normalized = []
    dimensions = len(vectors[0]) if vectors and isinstance(vectors[0], list) else 0
    if not 0 < dimensions <= 8192:
        raise ValueError
    for vector in vectors:
        if (
            not isinstance(vector, list)
            or len(vector) != dimensions
            or any(
                type(value) not in (int, float) or not math.isfinite(value)
                for value in vector
            )
            or not any(vector)
        ):
            raise ValueError
        normalized.append([float(value) for value in vector])
    return normalized


def _valid_asset(path: Path, name: str) -> bool:
    _, size, expected = ARTIFACTS[name]
    try:
        with path.open("rb") as handle:
            if path.stat().st_size != size:
                return False
            digest = hashlib.sha256()
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
            return digest.hexdigest() == expected
    except OSError:
        return False


def _install_asset(path: Path, name: str) -> None:
    if _valid_asset(path, name):
        return
    source, limit, _ = ARTIFACTS[name]
    opener = urllib.request.build_opener(_HttpsDownload())
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".asset-", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            remaining = limit
            deadline = time.monotonic() + 180
            with opener.open(f"{MODEL_SOURCE}/{source}", timeout=15) as response:
                while chunk := response.read1(65536):
                    remaining -= len(chunk)
                    if remaining < 0 or time.monotonic() > deadline:
                        raise ValueError
                    handle.write(chunk)
            handle.close()
            if not _valid_asset(temporary, name):
                raise ValueError
            temporary.replace(path)
        finally:
            handle.close()
            temporary.unlink(missing_ok=True)


def _process_env() -> dict:
    names = {
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "PATH",
        "USERPROFILE",
        "HOME",
        "LOCALAPPDATA",
        "APPDATA",
        "SYSTEMDRIVE",
        "PROGRAMDATA",
        "LANG",
        "LC_ALL",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in names}


def _install_dependencies(home: Path) -> None:
    runtime = home / "runtime-1"
    options = {
        "env": _process_env(),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "creationflags": NO_WINDOW,
    }
    if not _runtime_python(home).is_file():
        subprocess.run(
            (["py", "-3.13"] if (Path(sys.executable).parent / "python314._pth").exists()
             else [sys.executable]) + ["-I", "-m", "venv", "--without-pip", str(runtime)],
            check=True,
            timeout=120,
            **options,
        )
    python = str(_runtime_python(home))
    subprocess.run(
        [python, "-I", "-m", "ensurepip", "--upgrade"],
        check=True,
        timeout=90,
        **options,
    )
    subprocess.run(
        [
            python,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--index-url",
            "https://pypi.org/simple",
            "--only-binary=:all:",
            "--timeout",
            "15",
            "--retries",
            "1",
            *PACKAGES,
        ],
        check=True,
        timeout=240,
        **options,
    )
    subprocess.run(
        [python, "-I", "-c", "import onnxruntime, tokenizers"],
        check=True,
        timeout=20,
        **options,
    )
    (runtime / ".ready").write_text("\n".join(PACKAGES), encoding="utf-8")


def install_local() -> None:
    """Install the fixed CPU model without choosing it as the active provider."""
    home = _home()
    try:
        models = home / MODEL_DIR
        models.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _acquire_lock(home / "install.lock"):
            for name in ARTIFACTS:
                _install_asset(models / name, name)
            if not _runtime_ready(home):
                _install_dependencies(home)
    except ProjectionError:
        raise VectorError("本机向量模型正在安装或安装目录不可用。") from None
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
        raise VectorError("本机向量模型或 CPU 依赖安装失败。") from None


class _LocalWorker:
    def __init__(self, home: Path):
        self.home = home
        self.process = subprocess.Popen(
            [
                str(_runtime_python(home)),
                "-u",
                "-E",
                "-s",
                str(Path(__file__).resolve()),
                "--worker",
                str(home),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=NO_WINDOW,
            env=_process_env(),
        )
        self.replies = queue.Queue(maxsize=2)
        threading.Thread(target=self._read_replies, daemon=True).start()

    def _read_replies(self):
        with self.process.stdout as stdout:
            while line := stdout.readline(MAX_RESPONSE + 1):
                if len(line) > MAX_RESPONSE or not line.endswith(b"\n"):
                    break
                try:
                    self.replies.put_nowait(line)
                except queue.Full:
                    return
        try:
            self.replies.put_nowait(b"")
        except queue.Full:
            pass

    def call(self, texts, query, wait) -> tuple[list, int]:
        # The writer is bounded with the reader so a wedged child cannot block the caller in write().
        line = json.dumps([texts, query]).encode("utf-8") + b"\n"

        def send():
            try:
                self.process.stdin.write(line)
                self.process.stdin.flush()
            except (OSError, ValueError):
                try:
                    self.replies.put_nowait(b"")
                except queue.Full:
                    pass

        threading.Thread(target=send, daemon=True).start()
        raw = json.loads(self.replies.get(timeout=wait))
        vectors = _validated(raw["vectors"], len(texts))
        tokens = raw["input_tokens"]
        if len(vectors[0]) != 512 or type(tokens) is not int or tokens < 1:
            raise ValueError
        return vectors, tokens

    def stop(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=2)
        self.process.stdin.close()


_local_lock = threading.Lock()
_local_worker: _LocalWorker | None = None


def _stop(worker: _LocalWorker) -> None:
    try:
        worker.stop()
    except (OSError, subprocess.SubprocessError):
        pass


@atexit.register
def _close_local(wait: bool = True) -> None:
    global _local_worker
    if worker := _local_worker:
        _local_worker = None
        if wait:
            _stop(worker)
        else:
            threading.Thread(target=_stop, args=(worker,), daemon=True).start()


def _local(
    texts: list[str], query: bool, deadline: float | None = None
) -> tuple[list, int]:
    global _local_worker
    if not _local_lock.acquire(timeout=_budget(deadline, LOCAL_TIMEOUT)):
        raise VectorError("本机 embedding 模型繁忙。")
    try:
        home = _home()
        if not _local_ready(home):
            raise VectorError("本机 embedding 模型未安装。")
        if (
            _local_worker is None
            or _local_worker.home != home
            or _local_worker.process.poll() is not None
        ):
            _close_local(wait=False)
            _budget(deadline, LOCAL_TIMEOUT)
            _local_worker = _LocalWorker(home)
        return _local_worker.call(texts, query, _budget(deadline, LOCAL_TIMEOUT))
    except (OSError, KeyError, TypeError, ValueError, queue.Empty, OverflowError):
        _close_local(wait=False)
        raise VectorError("本机 embedding 推理失败或超时。") from None
    finally:
        _local_lock.release()


def _worker(home: Path) -> None:
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    model = home / MODEL_DIR
    if not all(_valid_asset(model / name, name) for name in ARTIFACTS):
        return
    tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(model / "model_int8.onnx"), options, providers=["CPUExecutionProvider"]
    )
    for line in sys.stdin.buffer:
        texts, query = json.loads(line)
        batch = tokenizer.encode_batch(
            [QUERY_PREFIX + text for text in texts] if query else texts
        )
        feeds = {
            "input_ids": np.asarray([row.ids for row in batch], dtype=np.int64),
            "attention_mask": np.asarray(
                [row.attention_mask for row in batch], dtype=np.int64
            ),
            "token_type_ids": np.asarray(
                [row.type_ids for row in batch], dtype=np.int64
            ),
        }
        rows = session.run(["last_hidden_state"], feeds)[0][:, 0, :]
        vectors = (rows / np.linalg.norm(rows, axis=1, keepdims=True)).tolist()
        result = {
            "vectors": vectors,
            "input_tokens": int(feeds["attention_mask"].sum()),
        }
        sys.stdout.buffer.write(
            json.dumps(result, allow_nan=False).encode("ascii") + b"\n"
        )
        sys.stdout.buffer.flush()


def configure(payload: dict, save: bool) -> dict:
    if not isinstance(payload, dict):
        raise VectorError("向量设置格式无效。")
    mode = payload.get("mode")
    settings = {
        **BASE_SETTINGS,
        "mode": mode,
        "benchmark": payload.get("benchmark") is True,
    }
    started = time.perf_counter()
    vectors = []
    key = ""
    if mode == "remote":
        base = _base_url(payload.get("base_url", ""))
        model = _model_name(payload.get("model"))
        key = _key_value(payload.get("key", ""))
        settings.update(base_url=base, model=model)
        if not key and payload.get("reuse_key") is True:
            previous = _settings()
            if previous["mode"] != "remote" or previous["base_url"] != base:
                raise VectorError(
                    "地址变更后请明确输入新地址使用的 API Key，或选择无需密钥。"
                )
            key = _open_key(previous)
            settings["protected_key"] = previous.get("protected_key", "")
        if key and save and not settings.get("protected_key"):
            settings["protected_key"] = _protect_key(base, key)
        vectors, _ = _remote(settings, key, [PROBE])
    elif mode == "local":
        settings["model"] = LOCAL_MODEL
        install_local()
        started = time.perf_counter()
        vectors, _ = _local([PROBE], query=True)
    elif mode != "off":
        raise VectorError("向量检索模式无效。")
    dimensions = len(vectors[0]) if vectors else 0
    if save:
        if mode == "remote":
            settings["dimensions"] = dimensions
        _write("settings.json", settings)
    return {
        "dimensions": dimensions,
        "ms": round((time.perf_counter() - started) * 1000, 2),
    }


def embed_with_usage(
    texts: list[str],
    query: bool = False,
    local: bool = False,
    *,
    timeout: float | None = None,
    benchmark: bool = False,
    expected: str | None = None,
) -> tuple[list[list[float]], dict]:
    started = time.perf_counter()
    deadline = None if timeout is None else started + timeout
    if not isinstance(texts, list) or any(
        not isinstance(text, str) or len(text) > 32_000 for text in texts
    ):
        raise VectorError("向量输入须为短文本列表。")
    if not texts:
        return [], {"ms": 0.0, "input_tokens": 0}
    settings = {"mode": "local"} if local else _settings()
    if settings["mode"] == "off":
        raise VectorError("向量检索未启用。")
    if (benchmark and not settings.get("benchmark")) or (
        expected and fingerprint(local=local, snapshot=settings) != expected
    ):
        raise VectorError("配置或历史对照授权已变更。")
    key = _open_key(settings)
    vectors = []
    tokens: int | None = 0
    for start in range(0, len(texts), MAX_BATCH):
        batch = texts[start : start + MAX_BATCH]
        if settings["mode"] == "local":
            rows, used = _local(batch, query, deadline)
        else:
            rows, used = _remote(settings, key, batch, deadline)
            if (
                settings["dimensions"] is not None
                and len(rows[0]) != settings["dimensions"]
            ):
                raise VectorError("远程模型的向量维度已变化，请重新测试配置。")
        if vectors and len(rows[0]) != len(vectors[0]):
            raise VectorError("同一次 embedding 请求返回了不同维度的向量。")
        vectors.extend(rows)
        tokens = used + tokens if used is not None and tokens is not None else None
    return vectors, {
        "ms": round((time.perf_counter() - started) * 1000, 2),
        "input_tokens": tokens,
    }


def embed(
    texts: list[str],
    query: bool = False,
    local: bool = False,
    *,
    timeout: float | None = None,
) -> list[list[float]]:
    return embed_with_usage(texts, query=query, local=local, timeout=timeout)[0]


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--worker":
    _worker(Path(sys.argv[2]))
