"""Dashboard tests for scripts/lens.py. Run: python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

from test_guard import make_repo, sh

LENS = os.path.join(os.path.dirname(__file__), "..", "scripts", "lens.py")


def lens(path, *args):
    r = subprocess.run([sys.executable, LENS, path, "--no-gh", *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(self.tmp.name)
        self.repo = make_repo(root, worktrees=["one", "two"])
        self.one, self.two = os.path.join(root, "one"), os.path.join(root, "two")

    def tearDown(self):
        self.tmp.cleanup()

    def data(self, path=None):
        return json.loads(lens(path or self.repo, "--json"))

    def test_lists_every_worktree(self):
        d = self.data(self.one)  # works from any worktree
        self.assertEqual(sorted(t["branch"] for t in d["worktrees"]), ["feat/one", "feat/two", "main"])
        self.assertEqual(d["repo"], self.repo)
        self.assertTrue(all(t["changed"] == [] for t in d["worktrees"]))

    def test_overlap_and_changes(self):
        for wt in (self.one, self.two):
            with open(os.path.join(wt, "a.txt"), "a") as f:
                f.write("edit\n")
        d = self.data()
        self.assertEqual(list(d["overlaps"]), ["a.txt"])
        self.assertEqual(sorted(os.path.basename(n) for n in d["overlaps"]["a.txt"]), ["one", "two"])
        text = lens(self.repo)
        self.assertIn("Same file changed in more than one worktree", text)

    def test_detached_with_changes_is_flagged(self):
        sh(self.two, "git", "switch", "-q", "--detach")
        with open(os.path.join(self.two, "b.txt"), "w") as f:
            f.write("new\n")
        two = next(t for t in self.data()["worktrees"] if t["path"].endswith("two"))
        self.assertIn("uncommitted work on a detached HEAD", two["flags"])

    def test_uncommitted_work_on_main_is_flagged(self):
        with open(os.path.join(self.repo, "a.txt"), "a") as f:
            f.write("edit\n")
        main = next(t for t in self.data()["worktrees"] if t["branch"] == "main")
        self.assertIn("uncommitted work on main", main["flags"])

    def test_missing_worktree(self):
        sh(self.repo, "rm", "-rf", self.two)
        two = next(t for t in self.data()["worktrees"] if t["path"].endswith("two"))
        self.assertTrue(two["missing"])
        self.assertTrue(two["flags"][0].startswith("missing on disk"))

    def test_read_only(self):
        before = subprocess.run(["git", "-C", self.repo, "status", "--porcelain"], capture_output=True, text=True).stdout
        lens(self.repo)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".git", "index.lock")))
        after = subprocess.run(["git", "-C", self.repo, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(before, after)

    def test_not_a_repo(self):
        with tempfile.TemporaryDirectory() as t:
            r = subprocess.run([sys.executable, LENS, t, "--no-gh"], capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not inside a git repository", r.stderr)


if __name__ == "__main__":
    unittest.main()
