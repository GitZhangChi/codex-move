import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import session


class RolloutPath(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.enterContext(patch.object(session, "home", self.home))
        self.thread = "a" * 36
        self.name = f"rollout-{self.thread}.jsonl"
        (self.home / "sessions").mkdir()
        (self.home / "archived_sessions").mkdir()

    def lookup(self, path, prefix=""):
        return session.path({"id": self.thread, "rollout_path": prefix + str(path)})

    @unittest.skipUnless(session.win, "Windows extended-length paths")
    def test_extended_drive_paths(self):
        for folder in ("sessions", "archived_sessions"):
            path = self.home / folder / self.name
            for suffix in ("", ".zst"):
                with self.subTest(folder=folder, suffix=suffix):
                    actual = Path(str(path) + suffix)
                    actual.touch()
                    self.assertEqual(self.lookup(path, "\\\\?\\"), actual)
                    actual.unlink()

    def test_invalid_paths_are_rejected(self):
        outside = self.home / self.name
        outside.touch()
        wrong_id = self.home / "sessions" / "rollout-other.jsonl"
        wrong_id.touch()
        for prefix in ("", "\\\\?\\") if session.win else ("",):
            for path in (outside, self.home / "sessions" / ".." / self.name, wrong_id):
                with self.subTest(prefix=prefix, path=path), self.assertRaises(ValueError):
                    self.lookup(path, prefix)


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
