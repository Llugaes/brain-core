"""The source checkout, the signed distribution and a fresh install must agree."""

import base64
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cryptography.exceptions import InvalidSignature
from tools import release as r


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class ProgramChannel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("launcher", r.ROOT / "installer/setup.py")
        cls.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.launcher)

    def test_only_the_pinned_public_main_can_supply_program_updates(self):
        app = self.launcher
        channel = r.channel()
        self.assertEqual(channel["id"], app.REPOSITORY_ID)
        remote = dict(id=channel["id"], full_name=app.REPOSITORY, owner={"id": app.OWNER_ID},
                      private=False, fork=False, default_branch="main")
        with patch.object(app, "read", side_effect=lambda p: channel if p == app.KEY else {}), \
                patch.object(app.shutil, "which", return_value="gh"):
            for change in (dict(id=42), dict(private=True), dict(fork=True), dict(owner={"id": 42}),
                           dict(full_name="other/brain-core"), dict(default_branch="other")):
                with self.subTest(change=change), patch.object(app, "run", return_value=r.dump({**remote, **change})) as api:
                    with self.assertRaisesRegex(ValueError, "升级仓身份"):
                        app.read_feed()
                    api.assert_called_once()
            with patch.object(app, "run", side_effect=[r.dump(remote), b"signed"]) as api:
                self.assertEqual(app.read_feed(), b"signed")
                self.assertIn(f"repositories/{channel['id']}/contents/core-v2.json?ref=main",
                              api.call_args.args[0])

    def test_launcher_migration_rollback_and_retry(self):
        app = self.launcher
        old, new = b"old launcher", Path(app.__file__).read_bytes()
        before = r.dump(dict(id=12, key="same publisher"))
        after = r.dump(dict(id=app.REPOSITORY_ID, key="same publisher"))
        state = {"serial": 4, "digest": "verified"}
        safe = app.safe
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            script = root / "setup.py"
            key = root / "channel.json"
            script.write_bytes(old)
            key.write_bytes(before)
            (root / "release.json").write_bytes(b"signed release")
            with (
                patch.object(app, "APP", root),
                patch.object(app, "KEY", key),
                patch.object(app, "safe", side_effect=lambda p: safe(p, root)),
                patch.object(app, "installed", return_value=state),
                patch.object(app, "managed", return_value={}),
                patch.object(app, "decode", return_value=(4, "verified", {})),
                patch.object(app, "manifest", return_value={}) as manifest,
                patch.object(app, "recover"),
                patch.object(app, "LEGACY_CHANNEL", r.sha(before)),
                patch.object(app, "LEGACY_LAUNCHERS", {r.sha(old)}),
            ):
                manifest.return_value = {script: b"extra"}
                with self.assertRaisesRegex(ValueError, "本地安装"), app.migrate_launcher(after, state):
                    self.fail("unverified installation accepted")
                manifest.return_value = {}
                key.write_bytes(r.dump(dict(id=13, key="same publisher")))
                with self.assertRaisesRegex(ValueError, "更新来源"), app.migrate_launcher(after, state):
                    self.fail("unknown channel accepted")
                key.write_bytes(before)
                with self.assertRaisesRegex(RuntimeError, "failed"):
                    with app.migrate_launcher(after, state):
                        self.assertEqual((script.read_bytes(), key.read_bytes()), (new, after))
                        raise RuntimeError("failed")
                self.assertEqual((script.read_bytes(), key.read_bytes()), (old, before))
                script.write_bytes(b"manual changes")
                with self.assertRaisesRegex(ValueError, "旧启动器"), app.migrate_launcher(after, state):
                    self.fail("modified launcher accepted")
                self.assertEqual(script.read_bytes(), b"manual changes")
                script.write_bytes(new)
                with app.migrate_launcher(after, state):
                    self.assertEqual(key.read_bytes(), after)
                with app.migrate_launcher(after, state):
                    self.assertEqual(script.read_bytes(), new)


class Release(unittest.TestCase):
    def setUp(self):
        self.blob = (r.ROOT / r.NAME).read_bytes()
        self.files = r.content(True)

    def test_payload_matches_and_has_no_private_source_dependency(self):
        r.verify_feed(self.blob, self.files)
        self.assertTrue(
            {"scripts/core_runtime.py", "templates/rules.txt"} <= self.files.keys()
        )
        self.assertNotIn("scripts/core_release.py", self.files)
        self.assertNotIn(
            b"program_channel", self.files["scripts/brain_sync_scheduler.py"]
        )
        self.assertEqual(set(r.channel()), {"id", "key"})
        self.assertEqual(
            set(self.files),
            {
                p.relative_to(r.ROOT).as_posix()
                for top in ("scripts", "templates")
                for p in (r.ROOT / top).rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            },
        )

    def test_tampering_and_source_drift(self):
        notice = json.loads(self.blob)
        data = bytearray(base64.b64decode(notice["data"]))
        data[52] ^= 1
        notice["data"] = base64.b64encode(data).decode()
        with self.assertRaises(InvalidSignature):
            r.verify_feed(r.dump(notice), self.files)
        self.files["templates/start.txt"] += b"unreviewed"
        with self.assertRaisesRegex(ValueError, "Source drift"):
            r.verify_feed(self.blob, self.files)

    def test_nonprogram_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(r, "ROOT", root):
                for bad in ("C:/Users/Someone", "sk-" + "0" * 32, "me@example.org"):
                    (root / "entry.txt").write_text(bad, encoding="utf8")
                    with self.assertRaisesRegex(ValueError, "Blocked source"):
                        r.source("entry.txt", True)
                (root / "tools").mkdir()
                (root / "tools/payload.json").write_text('["../notes/private.txt"]')
                with self.assertRaisesRegex(ValueError, "Unexpected path"):
                    r.content(True)
