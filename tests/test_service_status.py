import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import brain_library as api


class ServiceStatus(unittest.TestCase):
    def test_isolated_readiness(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            app = home / ".mybrain-core"
            base = home / ".codex/engineering-experience"
            base.mkdir(parents=True)
            app.mkdir()
            library = Mock()
            library.refresh.return_value = {"notes": 0}
            with patch.object(api, "HOME", home), patch.object(api, "APP", app):

                def report():
                    answer = api.reply(
                        {
                            "method": "tools/call",
                            "id": 1,
                            "params": {"name": "memory_status", "arguments": {}},
                        },
                        library,
                    )
                    return json.loads(answer["result"]["content"][0]["text"])

                info = {"serial": 22, "home": str(home / "someone"), "learning": True}
                state = app / "installed.json"
                state.write_text(json.dumps(info))
                self.assertEqual(report(), {"notes": 0})
                info["home"] = str(home)
                state.write_text(json.dumps(info))
                self.assertEqual(report()["learning"], "unconfirmed")
                (base / "local-learning.enabled").write_bytes(b"1")
                now = int(time.time())
                pulse = base / "desktop.json"
                pulse.write_text(json.dumps({"checked": now - 400, "failed": 0}))
                self.assertEqual(report()["learning"], "unconfirmed")
                pulse.write_text(json.dumps({"checked": now, "failed": 1}))
                self.assertEqual(report()["learning"], "unconfirmed")
                pulse.write_text(json.dumps({"checked": now, "failed": 0}))
                progress = app / "progress.json"
                progress.write_text(
                    json.dumps(
                        {"success": now, "attempt": now, "secret": "never-return"}
                    )
                )
                self.assertEqual(
                    report(),
                    {
                        "program_version": 22,
                        "notes": 0,
                        "learning": "active",
                        "update": "checked",
                    },
                )
                progress.write_text(
                    json.dumps(
                        {"success": now, "attempt": now, "update_error": "not public"}
                    )
                )
                self.assertEqual(report()["update"], "retry")
                (base / "pause").touch()
                self.assertEqual(report()["learning"], "paused")
                state.write_text(json.dumps({**info, "learning": False}))
                self.assertEqual(report()["learning"], "off")
