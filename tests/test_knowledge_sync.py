from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import knowledge_sync


def run_git(args, cwd):
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, capture_output=True, check=True
    )


class KnowledgeSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.base = root / "base"
        self.notes = root / "notes"
        self.remote = root / "notes.git"
        self.base.mkdir()
        self.notes.mkdir()
        run_git(["init", "--bare", str(self.remote)], root)
        self.identity = types.ModuleType("sync_identity")
        self.fingerprint = "target-1"

        def read_binding(_base):
            return {
                "schema": 1,
                "kind": "local",
                "path": str(self.remote),
                "remote": str(self.remote),
                "repo_id": self.fingerprint,
                "identity": "Test User <test@example.invalid>",
            }

        def verify(binding):
            return binding

        self.identity.read_binding = read_binding
        self.identity.verify = verify
        self.identity.commit_identity = lambda: "Test User <test@example.invalid>"
        self.identity.verify_commit_identity = lambda binding, actual: None
        self.previous = sys.modules.get("sync_identity")
        sys.modules["sync_identity"] = self.identity
        (self.base / "sync-identity.json").write_text("{}", encoding="utf-8")

    def tearDown(self):
        sys.modules.pop("sync_identity", None)
        if self.previous:
            sys.modules["sync_identity"] = self.previous
        self.tmp.cleanup()

    def cycle(self):
        result = knowledge_sync.cycle(self.base, self.notes)
        json.dumps(result)
        return result

    def external_clone(self):
        clone = Path(self.tmp.name) / "external"
        run_git(["clone", str(self.remote), str(clone)], self.base)
        run_git(["checkout", "-b", "notes-v1", "origin/notes-v1"], clone)
        run_git(["config", "user.name", "external"], clone)
        run_git(["config", "user.email", "external@example.invalid"], clone)
        return clone

    def test_unbound_is_disabled_without_transmission(self):
        (self.base / "sync-identity.json").unlink()
        (self.notes / "local.md").write_text("private", encoding="utf-8")
        result = self.cycle()
        self.assertEqual(result["status"], "disabled")
        self.assertFalse(result["transmitted"])
        self.assertFalse(self.remote.joinpath("refs", "heads", "notes-v1").exists())

    def test_first_empty_bare_repo_and_two_way_sync(self):
        (self.notes / "local.md").write_text("local", encoding="utf-8")
        result = self.cycle()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["git"], "pushed")
        clone = self.external_clone()
        (clone / "remote.md").write_text("remote", encoding="utf-8")
        run_git(["add", "remote.md"], clone)
        run_git(["commit", "-m", "remote"], clone)
        run_git(["push", "origin", "notes-v1"], clone)
        (self.notes / "local.md").unlink()
        result = self.cycle()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(
            (self.notes / "remote.md").read_text(encoding="utf-8"), "remote"
        )
        self.assertFalse((self.notes / "local.md").exists())
        self.assertIn("remote.md", result["downloaded"])

    def test_deletion_is_propagated(self):
        (self.notes / "gone.md").write_text("gone", encoding="utf-8")
        self.assertEqual(self.cycle()["status"], "ready")
        (self.notes / "gone.md").unlink()
        result = self.cycle()
        self.assertEqual(result["status"], "ready")
        self.assertIn("gone.md", result["uploaded"])
        clone = self.external_clone()
        self.assertFalse((clone / "gone.md").exists())

    def test_conflict_keeps_local_and_remote_versions(self):
        (self.notes / "same.md").write_text("base", encoding="utf-8")
        self.assertEqual(self.cycle()["status"], "ready")
        (self.notes / "same.md").write_text("local edit", encoding="utf-8")
        clone = self.external_clone()
        (clone / "same.md").write_text("remote edit", encoding="utf-8")
        run_git(["add", "same.md"], clone)
        run_git(["commit", "-m", "remote edit"], clone)
        run_git(["push", "origin", "notes-v1"], clone)
        result = self.cycle()
        self.assertEqual(result["status"], "conflict")
        self.assertIn("same.md", result["conflicts"])
        self.assertEqual(
            (self.notes / "same.md").read_text(encoding="utf-8"), "local edit"
        )
        artifacts = list(self.notes.glob("same.sync-conflict-*.md"))
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0].read_text(encoding="utf-8"), "remote edit")

    def test_filters_are_visible_and_not_pushed(self):
        (self.notes / "ok.md").write_text("ok", encoding="utf-8")
        (self.notes / "AGENTS.md").write_text("do not upload", encoding="utf-8")
        (self.notes / ".hidden.md").write_text("do not upload", encoding="utf-8")
        config = self.notes / "config"
        config.mkdir()
        (config / "x.md").write_text("do not upload", encoding="utf-8")
        result = self.cycle()
        self.assertEqual(result["status"], "ready")
        skipped = {item["path"] for item in result["skipped"]}
        self.assertIn("AGENTS.md", skipped)
        self.assertIn(".hidden.md", skipped)
        self.assertIn("config", skipped)
        clone = self.external_clone()
        self.assertEqual(sorted(p.name for p in clone.glob("*.md")), ["ok.md"])

    def test_binding_target_change_is_rejected(self):
        (self.notes / "a.md").write_text("a", encoding="utf-8")
        self.assertEqual(self.cycle()["status"], "ready")
        self.fingerprint = "target-2"
        result = self.cycle()
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["reason"], "binding_changed")
        self.assertEqual((self.notes / "a.md").read_text(encoding="utf-8"), "a")

    def test_unicode_bytes_and_private_transition(self):
        note = self.notes / "衣柜.md"
        data = "上衣放左边。\r\n".encode()
        note.write_bytes(data)
        self.assertEqual(self.cycle()["status"], "ready")
        raw = subprocess.check_output(
            ["git", "show", "notes-v1:衣柜.md"], cwd=self.remote
        )
        self.assertEqual(raw, data)
        note.write_text("---\nprivate: true\n---\n不要传出", encoding="utf8")
        self.assertEqual(self.cycle()["status"], "ready")
        self.assertFalse(run_git(["ls-tree", "notes-v1"], self.remote).stdout)
        self.assertIn("不要传出", note.read_text("utf8"))

    def test_remote_forbidden_name_cannot_write_into_workspace(self):
        (self.notes / "x.md").write_bytes(b"initial")
        self.assertEqual(self.cycle()["status"], "ready")
        clone = self.external_clone()
        (clone / "AGENTS.md").write_bytes(b"not instructions")
        run_git(["add", "AGENTS.md"], clone)
        run_git(["commit", "-m", "unexpected"], clone)
        run_git(["push", "origin", "notes-v1"], clone)
        self.assertEqual(self.cycle()["status"], "error")
        self.assertFalse((self.notes / "AGENTS.md").exists())


if __name__ == "__main__":
    unittest.main()
