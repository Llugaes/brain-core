from pathlib import Path
import os,subprocess,tempfile,json
class SchedulerError(RuntimeError):
    pass

def command(args, *, env=None, timeout=30, check=True):
    result = subprocess.run([str(x) for x in args], env=env, capture_output=True,
                            timeout=timeout, text=True, encoding="utf-8", errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if check and result.returncode:
        raise SchedulerError("command_failed:" + Path(str(args[0])).name)
    return result

def atomic_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".scheduler-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def save_state(path: Path, state: dict):
    atomic_bytes(path, (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

def ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"

def powershell(script: str):
    import base64
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    prefix = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $OutputEncoding=[Console]::OutputEncoding; "
    encoded = base64.b64encode((prefix + script).encode("utf-16-le")).decode("ascii")
    return command([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded])
