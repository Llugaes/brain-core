import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_codex_experience as installer
import brain_library as library


class UserNotes(unittest.TestCase):
    def make_install(self, root, *, script=b"library", state_hash=None):
        app = root / ".mybrain-core"
        source = root / "external-brain" / "scripts" / "brain_library.py"
        source.parent.mkdir(parents=True)
        source.write_bytes(script)
        (root / "external-brain" / "projects.conf").write_text("# local\n")
        (app / "python").mkdir(parents=True)
        (app / "python" / "python.exe").write_bytes(b"python")
        key = "publisher-key"
        (app / "channel.json").write_text(json.dumps({"key": key}))
        digest = state_hash or hashlib.sha256(script).hexdigest()
        (app / "installed.json").write_text(
            json.dumps(
                {
                    "schema": "mybrain/core-v2",
                    "home": str(root),
                    "publisher": key,
                    "serial": 4,
                    "files": {"external-brain/scripts/brain_library.py": digest},
                }
            )
        )
        return app, source

    def test_owned_install_gets_user_level_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            self.make_install(root)
            with patch.object(installer.Path, "home", return_value=root), patch.object(
                installer, "HOME", root / ".codex"
            ):
                self.assertEqual(
                    installer.standalone_brain_config(),
                    {
                        "command": str(root / ".mybrain-core/python/python.exe"),
                        "args": [
                            "-I",
                            "-S",
                            "-B",
                            "-X",
                            "utf8",
                            str(root / "external-brain/scripts/brain_library.py"),
                            "serve",
                        ],
                    },
                )

    def test_maintainer_checkout_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            self.make_install(root)
            (root / "external-brain/.git").mkdir()
            with patch.object(installer.Path, "home", return_value=root), patch.object(
                installer, "HOME", root / ".codex"
            ):
                self.assertIsNone(installer.standalone_brain_config())

    def test_signed_upgrade_accepts_old_state_while_payload_is_refreshing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            old = b"old library"
            app, source = self.make_install(root, script=old)
            source.write_bytes(b"new library")
            marker = root / ".codex/engineering-experience/core-updating"
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b"update")
            with patch.object(installer.Path, "home", return_value=root), patch.object(
                installer, "HOME", root / ".codex"
            ):
                self.assertIsNotNone(installer.standalone_brain_config())
            with (
                patch.object(library.Path, "home", return_value=root),
                patch.object(library, "APP", app),
                patch.object(library, "HOME", root / ".codex"),
            ):
                self.assertTrue(library.standalone_install_owned())

    def test_server_rejects_unowned_library(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            app, source = self.make_install(root)
            with patch.object(library.Path, "home", return_value=root), patch.object(
                library, "APP", app
            ):
                self.assertTrue(library.standalone_install_owned())
                (app / "installed.json").write_text(
                    json.dumps({"schema": "mybrain/core-v2", "home": str(root)})
                )
                self.assertFalse(library.standalone_install_owned())

    def test_unowned_server_conflict_fails_before_hook_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            self.make_install(root)
            config = root / ".codex/config.toml"
            config.parent.mkdir(parents=True)
            config.write_text('[mcp_servers.my_brain]\ncommand = "someone-else"\n')
            hooks = root / ".codex/hooks.json"
            with (
                patch.object(installer.Path, "home", return_value=root),
                patch.object(installer, "HOME", root / ".codex"),
                patch.object(installer, "CONFIG", hooks),
                patch.object(installer, "SETTINGS", config),
                patch.object(
                    installer,
                    "server_config",
                    side_effect=lambda name=installer.SERVER: (
                        {"command": "someone-else"} if name == installer.MY_BRAIN else None
                    ),
                ),
                patch.object(installer, "bundle", return_value=b"bundle"),
            ):
                with self.assertRaisesRegex(RuntimeError, "not owned"):
                    installer.manage("install", shell=True)
            self.assertFalse(hooks.exists())


if __name__ == "__main__":
    unittest.main()
