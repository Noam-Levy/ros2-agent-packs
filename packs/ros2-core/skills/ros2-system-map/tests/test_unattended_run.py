"""Run the command as an unattended job does, and check its exit status, its messages, and the source revision."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


sys.path[:0] = [str(Path(__file__).parents[1] / "scripts"), str(Path(__file__).parent)]

from test_symbol_index import embedded, run  # noqa: E402


class UnattendedRunTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.root, self.page, self.todo = (self.folder / name for name in ("ws", "map.html", "todo.json"))
        self.root.mkdir()
        (self.root / "a.py").write_text("def a():\n    pass\ndef b():\n    pass\n")

    def git(self, *arguments, folder=None):
        return subprocess.run(["git", "-C", str(folder or self.root), "-c", "user.name=N", "-c", "user.email=n@example.com", *arguments],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "Text")
        return self.git("rev-parse", "HEAD")

    def describe(self, *names):
        batch = self.folder / "batch.json"
        batch.write_text(json.dumps({f"a.py::{name}": "Text." for name in names}))
        return batch

    def test_missing_descriptions_fail_only_on_request(self):
        self.assertEqual(run(self.root, self.page).returncode, 0)
        self.page.write_text("the page of an earlier run")
        result = run(self.root, self.page, "--require-descriptions", "--descriptions", self.describe("a"))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("1 of 2 symbols have no description", result.stderr)
        self.assertIn("--undescribed", result.stderr)
        self.assertNotIn("Wrote", result.stdout)
        self.assertEqual(self.page.read_text(), "the page of an earlier run")

    def test_the_list_of_missing_descriptions_is_written_when_the_run_fails(self):
        result = run(self.root, self.page, "--require-descriptions", "--descriptions", self.describe("a"), "--undescribed", self.todo)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(str(self.todo), result.stderr)
        self.assertEqual([item["id"] for item in json.loads(self.todo.read_text())], ["a.py::b"])
        self.assertFalse(self.page.exists())

    def test_reused_and_new_descriptions_together_are_complete(self):
        run(self.root, self.page, "--descriptions", self.describe("a"))
        earlier = self.page.rename(self.folder / "earlier.html")
        result = run(self.root, self.page, "--require-descriptions", "--earlier", earlier, "--descriptions", self.describe("b"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(all(symbol["description"] for symbol in embedded(self.page)["symbols"]))

    def test_a_shallow_checkout_with_a_detached_head_has_its_commit(self):
        self.commit()
        commit = self.commit()
        origin, self.root = self.root, self.folder / "checkout"
        self.git("clone", "-q", "--depth", "1", origin.as_uri(), str(self.root), folder=self.folder)
        self.git("checkout", "-q", "--detach")
        result = run(self.root, self.page)
        self.assertEqual(embedded(self.page)["revision"]["repositories"], [{"folder": ".", "commit": commit, "uncommitted": False}])
        self.assertNotIn("git", result.stderr)

    def test_a_checkout_of_another_user_has_a_visibly_unknown_commit(self):
        self.commit()
        programs = self.folder / "bin"
        programs.mkdir()
        # The command removes GIT_ variables, so a program in front of git sets the one that simulates the other owner.
        (programs / "git").write_text(f'#!/bin/sh\nGIT_TEST_ASSUME_DIFFERENT_OWNER=1 exec "{shutil.which("git")}" "$@"\n')
        (programs / "git").chmod(0o755)
        part = self.root / "part"
        part.mkdir()
        (self.root / "a.py").rename(part / "a.py")
        for root in (self.root, part):
            with self.subTest(root.name), mock.patch.dict(os.environ, PATH=f"{programs}{os.pathsep}{os.environ['PATH']}"):
                result = run(root, self.page)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(embedded(self.page)["revision"]["repositories"], [{"folder": ".", "commit": None, "uncommitted": None}])
                self.assertIn(f"warning: git gives no commit for {root.resolve()}", result.stderr)


if __name__ == "__main__":
    unittest.main()
