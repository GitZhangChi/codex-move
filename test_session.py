import sys
import unittest
from unittest.mock import patch
from pathlib import Path
import session


class Transfer(unittest.TestCase):
    def test_hosts(self):
        for name in ("-option", "a b", "a/b", "a;id", ""):
            self.assertFalse(session.valid_host(name))
        self.assertTrue(session.valid_host("studio-2"))

    def test_directory(self):
        self.assertEqual(session.cwd_for("ignored", str(Path.cwd())), str(Path.cwd()))
        with self.assertRaises((RuntimeError, ValueError)):
            session.cwd_for("ignored", "relative")

    def simulate(self, state, expected):
        thread = "a" * 36
        with (
            patch.object(sys, "argv", ["session.py", "move", "desk", "studio", thread]),
            patch.object(
                session,
                "call",
                side_effect=[["hash"], [3, "/project", "target"], state, {thread: "ok"}],
            ) as rpc,
        ):
            try:
                session.main()
            finally:
                self.assertEqual([c.args[1] for c in rpc.call_args_list], expected)

    def test_changed_target_preserves_source(self):
        with self.assertRaises((RuntimeError, ValueError)):
            self.simulate([0, "changed", False], ["export", "import", "state"])

    def test_archive_only_after_verification(self):
        self.simulate([0, "target", False], ["export", "import", "state", "batch"])
