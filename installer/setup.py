"""Tiny Windows trust anchor. The per-user code tree never owns private content."""

import base64
import hashlib
import io
import json
import msvcrt
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

KIT = Path(__file__).resolve().parent
HOME = Path.home().resolve()
ROOT = HOME / "external-brain"
APP = HOME / ".mybrain-core"
SPACE = HOME / "MyBrain"
NOTES = SPACE / "我的笔记"
CX = HOME / ".codex"
BASE = CX / "engineering-experience"
STATE = APP / "installed.json"
KEY = APP / "channel.json"
BIN = APP / "python/python.exe"
NO_WINDOW = 0x08000000
SCHEMA = "mybrain/core-v2"
REPOSITORY_ID = 1517540434
REPOSITORY = "Llugaes/brain-core"
OWNER_ID = 43494187
# Only the two shipped launchers may switch channels. Keep the publisher pinned.
LEGACY_CHANNEL = "2e533acac642449fceb4cc8ff7f913d6142db5028b7b8e875d62e462fae909ef"
LEGACY_LAUNCHERS = {
    "1054ca95478ef2ebda65d077ea8eff37621220eafe9795569206973424404278",
    "d96ab91f3092bca63a79b256033b860b5a16da024c535a9ca62b116130d8aef9",
}
STARTUP = (
    Path(os.environ["APPDATA"])
    / "Microsoft/Windows/Start Menu/Programs/Startup/MyBrain Core.lnk"
)
PREVIOUS = HOME / ".mybrain-runtime"
PS = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(info.st_file_attributes & 0x400)


def safe(p, root=HOME):
    require(
        p.is_relative_to(root) and ".." not in p.parts and p.resolve() == p,
        "目录包含链接或不在本账户下。",
    )
    for x in [p, *p.parents]:
        if os.path.lexists(x):
            require(
                not link(x)
                and (x.is_dir() or (x == p and x.is_file() and x.stat().st_nlink == 1)),
                "拒绝链接或非常规文件。",
            )
        if x == root:
            break
    return p


def raw(p):
    safe(p)
    return p.read_bytes() if p.exists() else None


def atomic(p, data):
    safe(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
        f.write(data)
        temp = Path(f.name)
    try:
        temp.replace(p)
    finally:
        temp.unlink(missing_ok=True)


def dump(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf8")


def read(p):
    return json.loads(raw(p) or b"{}")


@contextmanager
def lock(name):
    p = safe(APP / name)
    with p.open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("已有任务运行中。") from exc
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def run(args, timeout=70, body=b"", cwd=None, env=None):
    p = subprocess.run(
        [str(a) for a in args],
        capture_output=True,
        input=body,
        timeout=timeout,
        cwd=cwd,
        env=env,
        creationflags=NO_WINDOW,
        check=False,
    )
    if p.returncode:
        raise RuntimeError(
            "组件执行未通过 " + Path(args[0]).name + " " + str(p.returncode)
        )
    return p.stdout


def ps(code, body=b"", env=None):
    return run(
        [
            PS,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$ErrorActionPreference='Stop';" + code,
        ],
        body=body,
        env=env,
    )


def verify(data, signature, key):
    # Standard .NET RSA/SHA256; no downloaded commands, parameters or filenames on the command line.
    script = """$p=([Console]::In.ReadToEnd()|ConvertFrom-Json)
$r=[System.Security.Cryptography.RSACryptoServiceProvider]::new()
$r.PersistKeyInCsp=$false
try{
$r.FromXmlString('<RSAKeyValue><Modulus>'+$p.modulus+'</Modulus><Exponent>AQAB</Exponent></RSAKeyValue>')
if ($r.KeySize -lt 3072 -or -not $r.VerifyData([Convert]::FromBase64String($p.data),'SHA256',[Convert]::FromBase64String($p.sig))){exit 12}
}finally{$r.Dispose()}"""
    require(
        len(data) <= 4_000_000 and re.fullmatch("[A-Za-z0-9+/=]{512}", key),
        "无效的发布者信息。",
    )
    ps(
        script,
        dump(
            {"modulus": key, "sig": signature, "data": base64.b64encode(data).decode()}
        ),
    )


def decode(blob, key):
    require(len(blob) < 5_000_000, "版本包过大。")
    notice = json.loads(blob)
    payload = base64.b64decode(notice["data"], validate=True)
    verify(payload, notice["signature"], key)
    obj = json.loads(payload)
    require(
        obj.get("schema") == SCHEMA
        and type(obj["serial"]) is int
        and obj["serial"] > 0,
        "版本格式不兼容。",
    )
    archive = base64.b64decode(obj["zip"], validate=True)
    files = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        require(
            0 < len(z.infolist()) <= 125
            and sum(x.file_size for x in z.infolist()) <= 8_000_000,
            "安装包大小异常。",
        )
        for info in z.infolist():
            n = info.filename
            require(
                re.fullmatch(
                    r"scripts/(?:[a-z][a-z_0-9]*\.py|brain_settings_ui/(?:index\.html|settings\.(?:css|js)))|templates/(?:rules|start)\.txt",
                    n,
                )
                and n not in files
                and not info.is_dir(),
                "不允许写入此路径。",
            )
            files[n] = z.read(info)
            if n.endswith(".py"):
                compile(files[n], n, "exec")
    require(
        {
            "scripts/core_runtime.py",
            "scripts/brain_library.py",
            "scripts/brain_manage.py",
            "templates/rules.txt",
            "templates/start.txt",
        }
        <= set(files),
        "版本内容不完整。",
    )
    hashes = {k: sha(v) for k, v in files.items()}
    require(sha(dump(hashes)) == obj["digest"], "版本校验不符。")
    return obj["serial"], obj["digest"], files


def installed():
    s = read(STATE)
    require(
        s.get("schema") == SCHEMA
        and s.get("home") == str(HOME)
        and s.get("publisher") == read(KEY).get("key"),
        "安装记录与当前账户不一致。",
    )
    return s


def manifest(files):
    config = {
        "command": str(BIN),
        "args": [
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(ROOT / "scripts/brain_library.py"),
            "serve",
        ],
    }
    toml = "[mcp_servers.my_brain]\n" + "".join(
        k + " = " + json.dumps(v, ensure_ascii=False) + "\n" for k, v in config.items()
    )
    require(
        tomllib.loads(toml)["mcp_servers"]["my_brain"] == config, "项目配置不兼容。"
    )
    result = {ROOT / n: v for n, v in files.items() if n.startswith("scripts/")}
    result.update(
        {
            SPACE / "AGENTS.md": files["templates/rules.txt"],
            SPACE / "开始使用.txt": files["templates/start.txt"],
            SPACE / ".codex/config.toml": toml.encode(),
            SPACE / "管理外脑.cmd": (
                '@echo off\r\nsetlocal\r\nchcp 65001 >nul\r\n"%USERPROFILE%\\.mybrain-core\\python\\python.exe" -I -S -B -X utf8 "%USERPROFILE%\\external-brain\\scripts\\brain_manage.py"\r\nif errorlevel 1 pause\r\n'
            ).encode("ascii"),
        }
    )
    return result


def managed(s):
    result = {}
    for k, v in s.get("files", {}).items():
        require(
            re.fullmatch(
                r"external-brain/scripts/(?:[a-z][a-z_0-9]*\.py|brain_settings_ui/(?:index\.html|settings\.(?:css|js)))|MyBrain/(?:AGENTS\.md|开始使用\.txt|管理外脑\.cmd|\.codex/config\.toml)",
                k,
            ),
            "安装清单路径异常。",
        )
        p = safe(HOME / k)
        data = raw(p)
        require(data is not None and sha(data) == v, "检测到本地改动，未覆盖 " + k)
        result[p] = data
    return result


def v1(targets):
    old = read(PREVIOUS / "owner.json")
    if not old or not old.get("installed"):
        return {}
    require(
        old.get("product") == "my-brain.local.v1" and old.get("home") == str(HOME),
        "旧版归属不符。",
    )
    original = {}
    for f in targets:
        if not f.is_relative_to(SPACE):
            continue
        data = raw(f)
        require(
            data is not None
            and old["hashes"].get(f.relative_to(HOME).as_posix()) == sha(data),
            "旧版文件有改动，已保留。",
        )
        original[f] = data
    return original


def startup(enable):
    # Only the current user's startup folder. Never register in the machine-wide menu.
    path = safe(STARTUP)
    if not enable and not path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    script = """$ws=New-Object -ComObject WScript.Shell
$old=Test-Path -LiteralPath $env:MB_LINK
$s=$ws.CreateShortcut($env:MB_LINK)
if ($old -and ($s.TargetPath -ne $env:MB_EXE -or $s.Arguments -ne $env:MB_ARGS)){exit 11}
if ($env:MB_ON -eq '1') {
$s.TargetPath=$env:MB_EXE
$s.Arguments=$env:MB_ARGS
$s.WorkingDirectory=$env:MB_HOME
$s.WindowStyle=7
$s.Description='MyBrain Core'
$s.Save()
}"""
    env = dict(
        os.environ,
        MB_LINK=str(path),
        MB_EXE=str(BIN.with_name("pythonw.exe")),
        MB_ARGS='-I -S -B -X utf8 "' + str(APP / "setup.py") + '" supervise',
        MB_HOME=str(APP),
        MB_ON=str(int(enable)),
    )
    ps(script, env=env)
    if not enable:
        path.unlink()
    else:
        require(path.is_file(), "登录启动项未注册。")


def tool(*args, timeout=90):
    return run(
        [BIN, "-I", "-S", "-B", "-X", "utf8", ROOT / "scripts" / args[0], *args[1:]],
        timeout=timeout,
        cwd=ROOT,
    )


JOURNAL = APP / "upgrade.pending"


def recover():
    """Interrupted signed update. Reconstruct both sides only from verified archives."""
    if not JOURNAL.exists():
        return
    state = installed()
    key = read(KEY)["key"]
    frozen = read(JOURNAL)
    a, b = (
        base64.b64decode(frozen[name], validate=True) for name in ("before", "after")
    )
    seq0, d0, f0 = decode(a, key)
    seq1, d1, f1 = decode(b, key)
    require(
        seq0 < seq1 and (state["serial"], state["digest"]) in ((seq0, d0), (seq1, d1)),
        "恢复记录不匹配。",
    )
    committed = state["serial"] == seq1
    before, after = manifest(f0), manifest(f1)
    current = after if committed else before
    changed = {p: raw(p) for p in before.keys() | after.keys()}
    for p, data in changed.items():
        require(data in (before.get(p), after.get(p)), "恢复期间发现额外改动，已保留。")
    for p, data in changed.items():
        if current.get(p) == data:
            continue
        require(raw(p) == data, "文件在恢复期间发生变化。")
        if p in current:
            atomic(p, current[p])
        else:
            p.unlink()
    managed(state)
    atomic(APP / "release.json", b if committed else a)
    tool("core_runtime.py", "check")
    if state.get("learning"):
        tool("install_codex_experience.py", "install")
        tool("install_codex_experience.py", "status")
    (BASE / "core-updating").unlink(missing_ok=True)
    JOURNAL.unlink()


def arm(before, after):
    atomic(
        JOURNAL,
        dump(
            {
                "before": base64.b64encode(before).decode(),
                "after": base64.b64encode(after).decode(),
            }
        ),
    )


def activate(blob, initial=False):
    key = read(KEY)["key"]
    serial, digest, files = decode(blob, key)
    old = {} if initial else installed()
    require(serial >= old.get("serial", 0), "拒绝旧版本。")
    before = managed(old)
    target = manifest(files)
    if initial and SPACE.exists() and any(SPACE.iterdir()):
        before = v1(target)
        require(
            before or all(p == NOTES for p in SPACE.iterdir()),
            "MyBrain 已存在，未覆盖。",
        )
    if serial == old.get("serial"):
        require(digest == old["digest"], "同一版本对应两个不同发布包。")
        if not old.get("removed"):
            return "current"
    for p in target.keys() - before.keys():
        require(raw(p) is None, "目标已存在，未覆盖 " + p.name)
    changed = []
    old_blob = raw(APP / "release.json")
    old_state = raw(STATE)
    learning = bool(old.get("learning"))
    marker = BASE / "core-updating"
    armed = bool(old_blob and not old.get("removed"))
    if armed:
        require(
            decode(old_blob, key)[:2] == (old["serial"], old["digest"]),
            "本地恢复版本不一致。",
        )
        arm(old_blob, blob)
    if learning:
        atomic(marker, b"update")
    try:
        for p, data in target.items():
            if data != before.get(p):
                require(raw(p) == before.get(p), "安装期间文件发生变化。")
                atomic(p, data)
                changed.append(p)
        for p in before.keys() - target.keys():
            require(raw(p) == before[p], "安装期间文件发生变化。")
            p.unlink()
            changed.append(p)
        hashes = {p.relative_to(HOME).as_posix(): sha(d) for p, d in target.items()}
        new = {
            **old,
            "home": str(HOME),
            "schema": SCHEMA,
            "files": hashes,
            "serial": serial,
            "digest": digest,
            "publisher": key,
            "learning": learning,
            "automatic": old.get("automatic", True),
        }
        new.pop("removed", None)
        managed(new)
        tool("core_runtime.py", "check")
        if learning:
            tool("install_codex_experience.py", "install")
            tool("install_codex_experience.py", "status")
        if old_blob:
            atomic(APP / "previous.json", old_blob)
        atomic(APP / "release.json", blob)
        atomic(STATE, dump(new))
        if learning:
            marker.unlink(missing_ok=True)
        if armed:
            JOURNAL.unlink()
        return "installed" if initial else "updated"
    except Exception:
        for p in reversed(changed):
            if p in before:
                atomic(p, before[p])
            elif raw(p) == target.get(p):
                p.unlink()
        if old_blob:
            atomic(APP / "release.json", old_blob)
        if old_state:
            atomic(STATE, old_state)
        if learning:
            tool("install_codex_experience.py", "install")
        if learning:
            marker.unlink(missing_ok=True)
        if armed:
            JOURNAL.unlink(missing_ok=True)
        raise


def read_feed(filename=None):
    user = read(APP / "settings.json")
    folder = user.get("feed")
    if filename or folder:
        path = Path(filename) if filename else Path(folder) / "core-v2.json"
        require(
            path.is_absolute() and path.is_file() and path.stat().st_size <= 5_000_000,
            "共享更新目录不可用。",
        )
        return path.read_bytes()
    channel = read(KEY)
    require(channel["id"] == REPOSITORY_ID, "请用新版安装器迁移更新来源。")
    gh = shutil.which("gh")
    require(gh is not None, "没有可用的 GitHub CLI。")
    remote = json.loads(
        run(
            [
                gh,
                "api",
                "--hostname",
                "github.com",
                "repositories/" + str(channel["id"]),
            ]
        )
    )
    require(
        remote["id"] == REPOSITORY_ID
        and remote["full_name"] == REPOSITORY
        and remote["owner"]["id"] == OWNER_ID
        and remote["default_branch"] == "main"
        and remote["private"] is False
        and remote["fork"] is False,
        "升级仓身份或访问范围不匹配。",
    )
    return run(
        [
            gh,
            "api",
            "--hostname",
            "github.com",
            "repositories/" + str(REPOSITORY_ID) + "/contents/core-v2.json?ref=main",
            "-H",
            "Accept: application/vnd.github.raw+json",
        ]
    )


def update(filename=None):
    state = installed()
    require(not state.get("removed"), "外脑已卸载。")
    blob = read_feed(filename)
    with lock("changes.lock"):
        recover()
        if blob == raw(APP / "release.json"):
            managed(installed())
            return "current"
        return activate(blob)


def runtime_payload():
    info = json.loads((KIT / "runtime.json").read_bytes())
    for name, h in info.items():
        rel = PurePosixPath(name)
        require(
            rel.parts[0] in {"python", "vendor"}
            and len(rel.parts) > 1
            and not any(":" in x or "\\" in x or x == ".." for x in rel.parts),
            "运行时路径错误。",
        )
        f = KIT / name
        require(
            f.is_file()
            and not link(f)
            and f.resolve() == f
            and sha(f.read_bytes()) == h,
            "运行库校验失败。",
        )
        yield APP / name, f.read_bytes()


@contextmanager
def migrate_launcher(source, old):
    """Run under changes.lock. A retry can finish an interrupted two-file switch."""
    if not old:
        require(not STATE.exists(), "安装状态已改变，请重试。")
        yield
        return
    require(installed() == old, "安装状态已改变，请重试。")
    recover()
    before = raw(KEY)
    current = json.loads(before)
    target = json.loads(source)
    require(current["key"] == target["key"], "发布者有变化，请核对。")
    if current == target:
        yield
        return
    require(sha(dump(current)) == LEGACY_CHANNEL, "已有更新来源与发行记录不符。")
    local = managed(old)
    if not old.get("removed"):
        release = raw(APP / "release.json")
        require(release, "缺少本地签名版本，已保留原文件。")
        serial, digest, files = decode(release, current["key"])
        require(
            (serial, digest) == (old["serial"], old["digest"])
            and manifest(files) == local,
            "本地安装与已签名版本不一致，已保留原文件。",
        )
    else:
        require(not local, "旧版卸载尚未完成。")
    path = APP / "setup.py"
    previous = raw(path)
    launcher = Path(__file__).read_bytes()
    require(
        previous and (previous == launcher or sha(previous) in LEGACY_LAUNCHERS),
        "旧启动器与发行记录不符，已保留原文件。",
    )
    try:
        atomic(path, launcher)
        atomic(KEY, source)
        yield
    except Exception:
        if raw(KEY) == source:
            atomic(KEY, before)
        if raw(KEY) == before and raw(path) == launcher:
            atomic(path, previous)
        raise


def install(autostart=True):
    require(
        Path(os.getenv("CODEX_HOME", CX)).resolve() == CX
        and not os.getenv("BRAIN_VECTOR_HOME"),
        "请使用独立 Windows 账户与默认用户目录。",
    )
    require(KIT != APP and not KIT.is_relative_to(SPACE), "从完整解压目录运行安装器。")
    safe(APP)
    safe(ROOT)
    safe(SPACE)
    safe(CX)
    safe(BASE)
    source = (KIT / "channel.json").read_bytes()
    channel = json.loads(source)
    require(channel["id"] == REPOSITORY_ID, "安装包来源与程序仓不符。")
    blob = (KIT / "core-v2.json").read_bytes()
    old = read(STATE)
    if old:
        installed()
        require(read(KEY)["key"] == channel["key"], "发布者有变化，请核对。")
    else:
        require(
            not APP.exists() or all(p.name == "changes.lock" for p in APP.iterdir()),
            "运行目录已被占用。",
        )
        require(
            not ROOT.exists() or not any(ROOT.iterdir()),
            "检测到已有外脑，未覆盖。已有开发主仓请使用原升级入口。",
        )
    require(not (ROOT / ".git").exists(), "受 Git 管理的外脑请由原入口升级。")
    _, _, payload = decode(blob, channel["key"])
    first = not old
    if first and SPACE.exists() and any(SPACE.iterdir()):
        require(
            v1(manifest(payload))
            or all(p == NOTES for p in SPACE.iterdir()),
            "已有同名项目，未覆盖。",
        )
    if first:
        require(
            not BASE.exists() or not any(BASE.iterdir()),
            "检测到其他经验库，已保留原配置。",
        )
    for f in (
        ROOT / "projects.conf",
        ROOT / "preferences/user-profile.md",
        NOTES,
        SPACE / ".codex",
        APP / "library.txt",
    ):
        safe(f)
    APP.mkdir(exist_ok=True)
    with lock("changes.lock"), migrate_launcher(source, old):
        created = []
        try:
            for f, data in [
                *runtime_payload(),
                (APP / "setup.py", Path(__file__).read_bytes()),
                (KEY, source),
            ]:
                prior = raw(f)
                if prior is None:
                    atomic(f, data)
                    created.append(f)
                else:
                    require(
                        prior == data,
                        "运行库已改变，保留原安装，请在管理菜单更新。",
                    )
            for folder in (ROOT, NOTES):
                folder.mkdir(exist_ok=True, parents=True)
            for f, data in [
                (
                    APP / "library.txt",
                    raw(PREVIOUS / "library.txt") or b""
                    if first and read(PREVIOUS / "owner.json").get("installed")
                    else b"",
                ),
                (ROOT / "projects.conf", b"# Device-local paths\n"),
                (ROOT / "preferences/user-profile.md", "# 通用个性化偏好\n".encode()),
            ]:
                if raw(f) is None:
                    atomic(f, data)
                    created.append(f)
            if autostart:
                startup(True)
            result = activate(blob, first)
            if old.get("removed"):
                state = installed()
                state.pop("removed", None)
                atomic(STATE, dump(state))
        except Exception:
            if first or old.get("removed"):
                if autostart and STARTUP.exists():
                    try:
                        startup(False)
                    except (
                        RuntimeError,
                        ValueError,
                        OSError,
                        subprocess.SubprocessError,
                    ):
                        print("启动项归属或权限已变化，保留原项。")
                for f in reversed(created):
                    if f.is_file():
                        f.unlink()
            raise
    if autostart:
        launch()
    print("外脑已安装。打开下列文件夹并按 Codex 提示核对项目。")
    print(SPACE)
    return result


def launch():
    subprocess.Popen(
        [
            str(BIN.with_name("pythonw.exe")),
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(APP / "setup.py"),
            "supervise",
        ],
        cwd=APP,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )


def supervise():
    with lock("runner.lock"):
        watcher = None
        step = None
        next_time = 0
        while True:
            if JOURNAL.exists():
                try:
                    with lock("changes.lock"):
                        recover()
                except (
                    ValueError,
                    RuntimeError,
                    OSError,
                    KeyError,
                    TypeError,
                    subprocess.SubprocessError,
                    zipfile.BadZipFile,
                ) as err:
                    atomic(
                        APP / "runner-error.json",
                        dump({"at": int(time.time()), "error": type(err).__name__}),
                    )
                    time.sleep(30)
                    continue
            s = installed()
            if s.get("removed"):
                return
            if (
                s.get("learning")
                and not (BASE / "core-updating").exists()
                and not (BASE / "pause").exists()
                and (watcher is None or watcher.poll() is not None)
            ):
                watcher = subprocess.Popen(
                    [
                        str(BIN.with_name("pythonw.exe")),
                        "-E",
                        "-s",
                        "-B",
                        "-X",
                        "utf8",
                        str(ROOT / "scripts/desktop_experience.py"),
                        "watch",
                    ],
                    cwd=APP,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=NO_WINDOW,
                )
            if time.monotonic() >= next_time and (
                step is None or step.poll() is not None
            ):
                step = subprocess.Popen(
                    [
                        str(BIN),
                        "-I",
                        "-S",
                        "-B",
                        "-X",
                        "utf8",
                        str(ROOT / "scripts/core_runtime.py"),
                        "maintain",
                        # A new login also checks for releases after an offline interval.
                        *(["--now"] if next_time == 0 else []),
                    ],
                    cwd=APP,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=NO_WINDOW,
                )
                next_time = time.monotonic() + 90
            time.sleep(5)


if __name__ == "__main__":
    try:
        mode = sys.argv[1:]
        if mode == ["supervise"]:
            supervise()
        elif mode == ["install"]:
            install()
        elif mode == ["update"]:
            print(update())
        elif mode == ["remove"]:
            print(tool("core_runtime.py", "remove").decode("utf8").strip())
        elif not mode:
            install()
            raise SystemExit(
                subprocess.call(
                    [
                        str(BIN),
                        "-I",
                        "-S",
                        "-B",
                        "-X",
                        "utf8",
                        str(ROOT / "scripts/brain_manage.py"),
                    ]
                )
            )
        else:
            raise ValueError("未知操作。")
    except (
        ValueError,
        RuntimeError,
        OSError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as exc:
        if sys.argv[1:] == ["supervise"]:
            if not isinstance(exc, RuntimeError):
                atomic(
                    APP / "runner-error.json",
                    dump({"at": int(time.time()), "error": type(exc).__name__}),
                )
        else:
            print(
                str(exc)
                if isinstance(exc, (ValueError, RuntimeError))
                else "操作未完成，请检查目录、版本或运行环境。" + type(exc).__name__
            )
        raise SystemExit(1)
