import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import experience_exchange as exchange
import portable_observations as portable
import sync_identity as identity


class SyncIdentity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name) / "engineering-experience"
        self.base.mkdir()

    def test_missing_binding_is_local_only_and_does_not_probe_remote(self):
        with patch.object(identity, "_trusted_external_origin", return_value=None):
            self.assertIsNone(identity.resolve(self.base, "experience"))
            self.assertEqual(
                identity.display(identity.read_binding(self.base)),
                {"mode": "local-only"},
            )

    def test_github_binding_checks_login_private_repo_id_and_redacts_status(self):
        visibility = "PRIVATE"

        def fake_run(args, cwd=None, input=None):
            if args[:3] == ["gh", "auth", "status"]:
                return b""
            if args[:4] == ["gh", "api", "user", "--jq"]:
                return b"alice\n"
            if args[:3] == ["gh", "repo", "view"]:
                return json.dumps(
                    {
                        "id": "R_123",
                        "nameWithOwner": "alice/brain-experience",
                        "visibility": visibility,
                    }
                ).encode()
            if args[:2] == ["git", "var"]:
                return b"Alice <alice@example.test> 0 +0000\n"
            raise AssertionError(args)

        with patch.object(identity, "_run", side_effect=fake_run):
            binding = identity.bind_github(
                self.base, "alice/brain-experience", root=self.base
            )
        self.assertEqual(binding["repo_id"], "R_123")
        self.assertNotIn(
            "alice/brain-experience", json.dumps(identity.display(binding))
        )
        self.assertEqual(identity.read_binding(self.base), binding)
        visibility = "PUBLIC"
        with patch.object(identity, "_run", side_effect=fake_run):
            with self.assertRaisesRegex(identity.IdentityError, "not private"):
                identity.bind_github(self.base, "alice/brain-experience", root=self.base)
        self.assertEqual(identity.read_binding(self.base), binding)

    def test_local_marker_cannot_be_claimed_by_another_base(self):
        remote = Path(self.temp.name) / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
        first = Path(self.temp.name) / "first"
        first.mkdir()
        identity.bind_local(first, remote, root=self.base)
        second = Path(self.temp.name) / "second"
        second.mkdir()
        with self.assertRaises(identity.IdentityError):
            identity.bind_local(second, remote, root=self.base)

    def test_rebinding_existing_config_fails_closed(self):
        binding = {
            "schema": 1,
            "kind": "github",
            "name": "alice/brain-experience",
            "remote": "git@github.com:alice/brain-experience.git",
            "repo_id": "R_123",
            "private": True,
            "identity": "Alice <alice@example.test>",
        }
        identity.write_binding(self.base, binding)
        with (
            patch.object(identity, "_github_info", return_value="R_456"),
            patch.object(identity, "commit_identity", return_value=binding["identity"]),
            self.assertRaises(identity.IdentityError),
        ):
            identity.bind_github(self.base, "alice/other", root=self.base)

    def test_experience_replica_without_binding_never_opens_remote(self):
        with (
            exchange.database(self.base, "unified") as db,
            patch.object(exchange, "call", side_effect=AssertionError("remote probe")),
        ):
            self.assertEqual(exchange.replica(self.base, "unified", db), "local-only")

    def test_portable_sync_without_binding_stays_local(self):
        with (
            exchange.database(self.base, "unified") as db,
            patch.object(exchange, "call", side_effect=AssertionError("remote probe")),
        ):
            result = portable.sync(self.base, db)
        self.assertTrue(result["local_only"])
        self.assertEqual(result["head"], "")


if __name__ == "__main__":
    unittest.main()
