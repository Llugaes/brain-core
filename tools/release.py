"""Maintainer-only release builder. Export reviewed code, never a working directory."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "mybrain/core-v2"
NAME = "core-v2.json"
EMBED = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
sys.path.insert(0, str(ROOT / "scripts"))
BLOCK = re.compile(
    r"(?im)(?:[a-z]:[\\/](?:Users|_Projects)[\\/]|[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}|gh[pours]_[a-z0-9_]{20,}|sk-[a-z0-9_-]{18,}|-----BEGIN .*PRIVATE KEY|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def dump(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf8")


def must(cond, msg):
    if not cond:
        raise ValueError(msg)


def call(args, body=None):
    p = subprocess.run(
        args, cwd=ROOT, capture_output=True, input=body, timeout=120, check=False
    )
    if p.returncode:
        raise RuntimeError(str(args[0]) + " failed " + str(p.returncode))
    return p.stdout


def source(name, work=False):
    raw = (ROOT / name).read_bytes() if work else call(["git", "show", "HEAD:" + name])
    raw = raw.replace(b"\r\n", b"\n")
    scan = raw.decode("utf-8").replace("git@github.com:", "")
    if name == "scripts/experience_health.py":
        scan = scan.replace("{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}", "")
    must(not BLOCK.search(scan), "Blocked source: " + name)
    if name.endswith(".py"):
        compile(raw, name, "exec")
    return raw


def content(work=False):
    paths = json.loads((ROOT / "tools/payload.json").read_bytes())
    must(paths == sorted(set(paths)), "Bad payload list")
    must(
        all(
            re.fullmatch(
                r"scripts/(?:[a-z][a-z_0-9]*\.py|brain_settings_ui/(?:index\.html|settings\.(?:css|js)))|templates/(?:rules|start)\.txt",
                n,
            )
            for n in paths
        ),
        "Unexpected path",
    )
    return {name: source(name, work) for name in paths}


def pack(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, data in sorted(files.items()):
            zi = zipfile.ZipInfo(n, (2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
    return buf.getvalue()


def signing_key(folder):
    from cryptography.hazmat.primitives import serialization as ser
    from semantic_index import sealed

    path = folder / "publisher.bin"
    must(
        path.resolve() == path.absolute() and not path.is_symlink(),
        "Invalid signing key location",
    )
    must(path.stat().st_nlink == 1, "Unsafe key file")
    return ser.load_der_private_key(sealed(path.read_bytes(), True), None)


def public(key):
    return base64.b64encode(
        key.public_key().public_numbers().n.to_bytes(384, "big")
    ).decode()


def sign(files, serial, key):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    digest = sha(dump({k: sha(v) for k, v in files.items()}))
    raw = dump(
        {
            "schema": SCHEMA,
            "serial": serial,
            "digest": digest,
            "zip": base64.b64encode(pack(files)).decode(),
        }
    )
    sig = key.sign(raw, padding.PKCS1v15(), hashes.SHA256())
    key.public_key().verify(sig, raw, padding.PKCS1v15(), hashes.SHA256())
    return dump(
        {
            "data": base64.b64encode(raw).decode(),
            "signature": base64.b64encode(sig).decode(),
        }
    ), digest


def runtime(embed, wheel_dir):
    must(sha(embed.read_bytes()) == EMBED, "Unexpected embedded Python")
    with zipfile.ZipFile(embed) as z:
        data = {"python/" + name: z.read(name) for name in z.namelist()}
    data["python/python314._pth"] = (
        b"python314.zip\n.\n../vendor\n../../external-brain/scripts\n"
    )
    pins = json.loads((ROOT / "installer/wheels.json").read_bytes())
    for name, digest in pins.items():
        p = wheel_dir / name
        must(sha(p.read_bytes()) == digest, "Unexpected wheel: " + name)
        with zipfile.ZipFile(p) as z:
            for f in z.namelist():
                if f.endswith("/"):
                    continue
                must(
                    not f.startswith("/")
                    and "\\" not in f
                    and ".." not in Path(f).parts
                    and ":" not in f
                    and not f.endswith(".pth"),
                    "Unsafe wheel",
                )
                must("vendor/" + f not in data, "Conflicting dependency")
                data["vendor/" + f] = z.read(f)
    return data


def installer(blob, channel, embed, wheels, out, work=False):
    files = runtime(embed, wheels)
    files["runtime.json"] = dump({k: sha(v) for k, v in files.items()})
    files[NAME] = blob
    files["channel.json"] = dump({"id": channel["id"], "key": channel["key"]})
    for name in ("setup.py", "先读我.txt"):
        files[name] = source("installer/" + name, work)
    for name, action in (("安装外脑.cmd", ""), ("卸载.cmd", " remove")):
        files[name] = (
            '@echo off\r\nsetlocal\r\nchcp 65001 >nul\r\n"%~dp0python\\python.exe" -I -S -B -X utf8 "%~dp0setup.py"'
            + action
            + '\r\nset "rc=%errorlevel%"\r\n'
            + ("pause" if action else 'if not "%rc%"=="0" pause')
            + "\r\nexit /b %rc%\r\n"
        ).encode()
    archive = pack({"MyBrain-Setup/" + k: v for k, v in files.items()})
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        must(
            z.testzip() is None and len(z.namelist()) == len(files), "Archive mismatch"
        )
    out.write_bytes(archive)
    return sha(archive)


def channel():
    return json.loads((ROOT / "installer/channel.json").read_bytes())


def verify_feed(blob, files):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    item = json.loads(blob)
    data = base64.b64decode(item["data"], validate=True)
    number = int.from_bytes(base64.b64decode(channel()["key"]), "big")
    key = rsa.RSAPublicNumbers(65537, number).public_key()
    must(key.key_size == 3072, "Wrong public key")
    key.verify(
        base64.b64decode(item["signature"], validate=True),
        data,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    doc = json.loads(data)
    must(
        doc["schema"] == SCHEMA and type(doc["serial"]) is int and doc["serial"] > 0,
        "Bad version",
    )
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(doc["zip"], validate=True))) as z:
        must(sorted(z.namelist()) == sorted(files), "Payload list mismatch")
        must(all(z.read(p) == raw for p, raw in files.items()), "Source drift")
    digest = sha(dump({n: sha(raw) for n, raw in files.items()}))
    must(doc["digest"] == digest, "Digest mismatch")
    return {"serial": doc["serial"], "digest": digest, "count": len(files)}


def main():
    parser = argparse.ArgumentParser(
        description="Verify or build a reviewed signed release."
    )
    parser.add_argument(
        "action", choices=("check", "prepare", "kit"), default="check", nargs="?"
    )
    parser.add_argument("--publisher", type=Path)
    parser.add_argument("--serial", type=int)
    parser.add_argument("--evidence", type=Path, help="External quality receipt for prepare")
    parser.add_argument("--embed", type=Path)
    parser.add_argument("--wheels", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    feed = ROOT / NAME
    if args.action == "check":
        print(json.dumps(verify_feed(feed.read_bytes(), content(True))))
        return
    must(
        args.publisher and not args.publisher.resolve().is_relative_to(ROOT),
        "Use external publisher storage",
    )
    must(
        not call(["git", "status", "--porcelain"]),
        "Commit reviewed sources before signing",
    )
    must(not call(["git", "ls-files", "-m"]), "Dirty tree")
    config = channel()
    files = content()
    blob = feed.read_bytes()
    if args.action == "prepare":
        # The signed baseline is also present in HEAD. Do not accept a substituted feed.
        previous = json.loads(base64.b64decode(json.loads(blob)["data"]))
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(previous["zip"]))) as z:
            prev = verify_feed(blob, {n: z.read(n) for n in z.namelist()})
        must(args.serial and args.serial > prev["serial"], "Version must increase")
        if __package__:
            from . import quality_gate as gate
        else:
            import quality_gate as gate
        must(args.evidence and not args.evidence.resolve().is_relative_to(ROOT),
             "Use external quality evidence")
        candidate = sha(dump({n: sha(raw) for n, raw in files.items()}))
        revision = call(["git", "rev-parse", "HEAD"]).decode().strip()
        evidence = gate.read(args.evidence)
        audit = gate.verify(evidence, prev, candidate, revision, args.serial)
        controls = (gate.control_report(evidence["plan"], evidence["answers"])
                    if audit == "candidate" else None)
        key = signing_key(args.publisher)
        must(config["key"] == public(key), "Wrong publisher")
        blob, _ = sign(files, args.serial, key)
        proof = verify_feed(blob, files)
        must(proof["digest"] != prev["digest"], "No payload change")
        proof["quality"] = audit
        if controls is not None:
            proof["stable_vs_guide"] = controls
        from tempfile import NamedTemporaryFile

        with NamedTemporaryFile(dir=ROOT, delete=False) as f:
            f.write(blob)
        Path(f.name).replace(feed)
    else:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        proof = verify_feed(blob, files)
        must(args.embed and args.wheels and args.out, "Supply --embed --wheels --out")
        must(
            not args.out.resolve().is_relative_to(ROOT),
            "Keep kits outside the source checkout",
        )
        key = signing_key(args.publisher)
        must(config["key"] == public(key), "Wrong publisher")
        args.out.mkdir(exist_ok=True, parents=True)
        target = args.out / "MyBrain-Windows-x64.zip"
        proof["sha256"] = installer(blob, config, args.embed, args.wheels, target)
        signature = key.sign(target.read_bytes(), padding.PKCS1v15(), hashes.SHA256())
        key.public_key().verify(
            signature, target.read_bytes(), padding.PKCS1v15(), hashes.SHA256()
        )
        target.with_suffix(".zip.sig").write_bytes(signature)
    print(json.dumps(proof))


if __name__ == "__main__":
    main()
