"""No opt-in, no prior dialogue, no private installation."""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import profile_recall as profile
import profile_context as context
import user_profile as up


class EmptyUser(unittest.TestCase):
    def test_unconfigured_vectors_do_not_break_prompt_hook(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(os, "environ", dict(os.environ, LOCALAPPDATA=folder)),
        ):
            os.environ.pop("BRAIN_VECTOR_HOME", None)
            root = Path(folder).resolve()
            self.assertEqual(profile.profile_binding(root), "")
            self.assertFalse(context.can_query(root))
            (root / "profile-natural-consent-v1.bin").write_bytes(b"fixture")
            if os.name == "nt":
                self.assertEqual(profile.profile_binding(root), "")
            self.assertFalse(context.can_query(root))

    def test_background_sync_before_first_chat(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            p = base / "unified/dialogue/checks.sqlite"
            p.parent.mkdir(parents=True)
            with sqlite3.connect(p) as db:
                db.execute("CREATE TABLE journal(id TEXT)")
            db.close()
            self.assertEqual(up.history(base), [])
            with sqlite3.connect(p) as db:
                db.execute("CREATE TABLE windows_v3(id TEXT)")
                db.execute("INSERT INTO windows_v3 VALUES ('already-present')")
            db.close()
            with self.assertRaises(sqlite3.OperationalError):
                up.history(base)
