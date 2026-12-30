"""Exercise the portable CLI and the exact command handed to a stdio client."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "mybrain.py"
PYTHON = [sys.executable, "-I", "-S", "-B", "-X", "utf8"]


def link_directory(source, target):
    if os.name == "nt":
        # NTFS junctions redirect directories without the symlink privilege.
        import _winapi

        _winapi.CreateJunction(str(source), str(target))
    else:
        target.symlink_to(source, target_is_directory=True)


class PortableNotes(unittest.TestCase):
    def setUp(self):
        # Windows temp is under AppData and macOS temp under /private. Neither
        # is an eligible notebook. Use a sibling of the checkout on those hosts.
        parent = None if sys.platform.startswith("linux") else ROOT.parent
        sandbox = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.notes = self.root / "我的 notes"
        self.notes.mkdir()
        self.note = self.notes / "周报.md"
        self.note.write_text("---\ntitle: 计划\n---\n周报每周四交。\nRelease day\n", encoding="utf8")
        self.cli = [*PYTHON, str(ENTRY), "--notes", str(self.notes)]

    def run_cli(self, *args, command=None, fails=False):
        result = subprocess.run(
            [*(command or self.cli), *args], cwd=self.root, capture_output=True,
            encoding="utf8", timeout=15,
        )
        if fails:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def isolated_account(self, home):
        # Patch only the child process's home lookup. No real installation needed.
        boot = (
            "import pathlib, runpy, sys\n"
            "from unittest.mock import patch\n"
            "sys.argv.pop(0)\n"
            "home = pathlib.Path(sys.argv.pop(0))\n"
            "with patch.object(pathlib.Path, 'home', return_value=home):\n"
            "    runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        return [*PYTHON, "-c", boot, str(home), str(ENTRY)]

    def test_init_in_isolated_account_never_imports_other_settings(self):
        command = self.isolated_account(self.root)
        app = self.root / ".mybrain-core"
        app.mkdir()
        binding = app / "library.txt"
        binding.write_text(str(self.notes), encoding="utf8")
        folder = self.root / "MyBrain" / "我的笔记"
        self.assertIn("init", self.run_cli("status", command=command, fails=True))
        self.assertFalse(folder.exists())
        self.assertEqual(Path(self.run_cli("init", command=command)["directory"]), folder)
        self.assertEqual(list(folder.iterdir()), [])
        mine = folder / "mine.md"
        mine.write_bytes(b"owned")
        self.run_cli("init", command=command)
        self.assertEqual(self.run_cli("status", command=command)["notes"], 1)
        self.assertEqual(self.run_cli("search", "Release", command=command)["sources"], [])
        self.assertEqual(mine.read_bytes(), b"owned")
        self.assertEqual(binding.read_text(encoding="utf8"), str(self.notes))
        self.assertFalse((self.root / ".codex").exists())

    def test_init_never_writes_through_a_redirected_home_or_workspace(self):
        for level in ("alias", "account/MyBrain"):
            with self.subTest(level=level):
                link = self.root / level
                link.parent.mkdir(exist_ok=True)
                link_directory(self.notes, link)
                home = self.root / Path(level).parts[0]
                self.run_cli("init", command=self.isolated_account(home), fails=True)
                self.assertEqual(list(self.notes.iterdir()), [self.note])

    def test_cli_search_read_and_exclusions(self):
        (self.notes / "draft.md").write_bytes(b"---\nprivate: true\n---\nRelease draft")
        (self.notes / "old.md").write_bytes(b"---\nstatus: expired\n---\nRelease old")
        for name in ["private", ".hidden", "归档"]:
            folder = self.notes / name
            folder.mkdir()
            (folder / "other.md").write_bytes(b"Release other")
        (self.notes / "AGENTS.md").write_bytes(b"Release rule")
        outside = self.root / "outside.md"
        outside.write_bytes(b"Release outside")
        os.link(outside, self.notes / "hard.md")
        if os.name != "nt":
            (self.notes / "linked.md").symlink_to(outside)
        self.assertEqual(self.run_cli("status")["notes"], 1)
        for query in ("周报", "release"):
            hits = self.run_cli("search", query)["sources"]
            self.assertEqual([(hit["path"], hit["line"]) for hit in hits], [("notes/周报.md", 4)])
        text = self.run_cli("read", "notes/周报.md", "--line", "5")["text"]
        self.assertEqual(text, "Release day")
        for key in ("notes/../outside.md", "notes/draft.md", str(outside)):
            self.run_cli("read", key, fails=True)

    def test_only_explicit_dedicated_folders(self):
        missing = self.root / "missing"
        private = self.root / "PrIvAtE"
        private.mkdir()
        for path in (ROOT.anchor, ROOT, ROOT.parent, Path.home(), missing, private, "."):
            self.run_cli("--notes", str(path), "status", command=[*PYTHON, str(ENTRY)], fails=True)
        alias = ROOT.with_name(ROOT.name.swapcase())
        if alias.exists() and alias.samefile(ROOT):
            self.run_cli("--notes", str(alias), "status", command=[*PYTHON, str(ENTRY)], fails=True)
        self.assertFalse(missing.exists())
        alias = self.root / "alias"
        link_directory(self.notes, alias)
        self.run_cli("--notes", str(alias), "init", command=[*PYTHON, str(ENTRY)], fails=True)

    def test_generated_mcp_config_and_live_revocation(self):
        config = self.run_cli("config")["mcpServers"]["mybrain_notes"]
        self.assertTrue(Path(config["command"]).is_absolute())
        self.assertIn(str(ENTRY), config["args"])
        self.assertIn(str(self.notes), config["args"])
        with subprocess.Popen(
            [config["command"], *config["args"]], cwd=self.root, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, encoding="utf8",
        ) as process:
            def request(method, **params):
                msg = dict(jsonrpc="2.0", method=method, params=params, id=7)
                process.stdin.write(json.dumps(msg) + "\n")
                process.stdin.flush()
                line = process.stdout.readline()
                self.assertNotIn(str(self.root), line)
                response = json.loads(line)
                self.assertEqual(response["id"], 7)
                return response

            def call(name, **args):
                return request("tools/call", name=name, arguments=args)

            def data(name, **args):
                result = call(name, **args)["result"]
                return json.loads(result["content"][0]["text"])

            hello = request("initialize", protocolVersion="2025-06-18")
            self.assertIn("tools", hello["result"]["capabilities"])
            self.assertEqual(hello["result"]["protocolVersion"], "2025-06-18")
            self.assertEqual(hello["result"]["serverInfo"]["name"], "mybrain_notes")
            process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            tools = request("tools/list")["result"]["tools"]
            self.assertEqual({t["name"] for t in tools}, {"memory_status", "memory_packet", "memory_read"})
            self.assertNotIn("decision", json.dumps(tools))
            self.assertEqual(data("memory_status")["notes"], 1)
            hit = data("memory_packet", query="周报")["sources"][0]
            self.assertIn("周四", data("memory_read", path=hit["path"], line=hit["line"])["text"])
            for args in ({"decision": True}, {"notes": str(self.root)}):
                self.assertEqual(call("memory_packet", query="周报", **args)["error"]["code"], -32602)
            self.note.write_bytes(b"---\nprivate: true\n---\nRelease day")
            self.assertTrue(call("memory_read", path=hit["path"])["result"]["isError"])
            self.assertEqual(data("memory_packet", query="Release")["sources"], [])
            self.note.write_bytes(b"Public again")
            self.assertEqual(data("memory_status")["notes"], 1)
            self.note.unlink()
            self.assertEqual(data("memory_status")["notes"], 0)
            self.notes.rename(self.root / "original")
            self.notes.mkdir()
            self.note.write_bytes(b"Another notebook")
            self.assertTrue(call("memory_packet", query="Another")["result"]["isError"])
            process.stdin.write("[]\n")
            process.stdin.flush()
            self.assertEqual(json.loads(process.stdout.readline())["error"]["code"], -32600)
            self.assertEqual(request("ping")["result"], {})
            process.stdin.close()
            self.assertEqual(process.wait(timeout=5), 0)
