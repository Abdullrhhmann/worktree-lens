"""Must-block / must-allow table for scripts/guard.py. Run: python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

GUARD = os.path.join(os.path.dirname(__file__), "..", "scripts", "guard.py")


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def make_repo(root, worktrees=()):
    repo = os.path.join(root, "repo")
    os.makedirs(repo)
    sh(repo, "git", "init", "-q", "-b", "main")
    sh(repo, "git", "config", "user.email", "t@example.com")
    sh(repo, "git", "config", "user.name", "t")
    sh(repo, "git", "config", "commit.gpgsign", "false")
    with open(os.path.join(repo, "a.txt"), "w") as f:
        f.write("a\n")
    sh(repo, "git", "add", "a.txt")
    sh(repo, "git", "commit", "-q", "-m", "init")
    for name in worktrees:
        sh(repo, "git", "worktree", "add", "-q", "-b", f"feat/{name}", os.path.join(root, name))
    return repo


def run_guard(tool, tool_input, cwd, env=None):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": cwd}
    r = subprocess.run([sys.executable, GUARD], input=json.dumps(payload), capture_output=True,
                       text=True, env={**os.environ, **(env or {})})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if r.stdout.strip() else None


class MultiWorktree(unittest.TestCase):
    """Two worktrees share the repo, so strict mode is on by default."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(cls.tmp.name)
        cls.repo = make_repo(root, worktrees=["one", "two"])
        cls.one = os.path.join(root, "one")
        cls.two = os.path.join(root, "two")
        cls.outside = os.path.join(root, "outside.txt")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def bash(self, command, cwd=None):
        return run_guard("Bash", {"command": command}, cwd or self.one)

    def test_must_block(self):
        cases = [
            "git add .",
            "git add -A",
            "git add --all",
            "git add -u",
            "git add -- .",
            "git -C . add .",
            "echo hi && git add .",
            "git status; git add -A",
            "git commit -a -m x",
            "git commit -am x",
            "git commit --all -m x",
            "git commit -qam x",
            "FOO=1 git commit -am x",
            "git push --force",
            "git push -f origin feat/one",
            "git push origin +feat/one",
            "git push -uf origin feat/one",
            "git add -A 2>&1",
            "git add -u >/dev/null",
            "git add -A 2>&1 | tail -1",
            "git add . &>/dev/null",
        ]
        for c in cases:
            with self.subTest(c):
                self.assertIsNotNone(self.bash(c), c)

    def test_must_allow(self):
        cases = [
            "git add a.txt",
            "git add ./a.txt src/b.py",
            "git add -p a.txt",
            "git commit -m x",
            "git commit -m 'use git commit -a carefully'",
            "git commit -m x && ls -la",
            "git commit -ma",              # -m takes "a" as its message
            "git commit --amend --no-edit",
            "git commit -F msg.txt",
            "git push --force-with-lease",
            "git push --force-with-lease=feat/one origin feat/one",
            "git push -u origin feat/one",
            "git status",
            "echo 'git add .'",
            "cat > notes.md <<'EOF'\ngit add .\ngit commit -a\nEOF",
            "git commit -m 'unbalanced",   # unparseable: fail open
            "ls -la",
            "git add a.txt 2>&1",
            "git commit -m \"$(cat <<'EOF'\nFix \"ls -la\" parsing\n\nExplain \"git commit -a\"\nEOF\n)\"",
            "git commit -m `cat msg.txt`",
            "git log --format='%h' | head -1",
        ]
        for c in cases:
            with self.subTest(c):
                self.assertIsNone(self.bash(c), c)

    def test_commit_on_main(self):
        self.assertIn("on `main`", self.bash("git commit -m x", cwd=self.repo))
        self.assertIn("on `main`", self.bash(f"cd {self.repo} && git commit -m x"))
        self.assertIn("on `main`", self.bash(f"git -C {self.repo} commit -m x"))
        self.assertIsNone(self.bash("git commit -m x", cwd=self.one))
        heredoc = "git commit -m \"$(cat <<'EOF'\nFix \"ls -la\"\nEOF\n)\""
        self.assertIn("on `main`", self.bash(heredoc, cwd=self.repo))

    def test_strict_off_per_repo(self):
        sh(self.repo, "git", "config", "lens.strict", "false")
        try:
            self.assertIsNone(self.bash("git add ."))
            self.assertIsNone(self.bash("git commit -m x", cwd=self.repo))
            self.assertIsNotNone(self.bash("git push --force"))  # always on
        finally:
            sh(self.repo, "git", "config", "--unset", "lens.strict")

    def test_env_off(self):
        self.assertIsNone(run_guard("Bash", {"command": "git add ."}, self.one, {"LENS_GUARD": "off"}))

    def test_sibling_write(self):
        for tool in ("Edit", "Write"):
            with self.subTest(tool):
                self.assertIn("another worktree", run_guard(tool, {"file_path": os.path.join(self.two, "a.txt")}, self.one))
                self.assertIn("another worktree", run_guard(tool, {"file_path": os.path.join(self.repo, "a.txt")}, self.one))
                # a session in the main checkout coordinates the others: not confined
                self.assertIsNone(run_guard(tool, {"file_path": os.path.join(self.one, "a.txt")}, self.repo))
                self.assertIsNone(run_guard(tool, {"file_path": os.path.join(self.one, "a.txt")}, self.one))
                self.assertIsNone(run_guard(tool, {"file_path": self.outside}, self.one))
                self.assertIsNone(run_guard(tool, {"file_path": "/tmp/scratch.txt"}, self.one))
        self.assertIn("another worktree",
                      run_guard("NotebookEdit", {"notebook_path": os.path.join(self.two, "n.ipynb")}, self.one))


class NestedWorktree(unittest.TestCase):
    """A worktree inside the main checkout (like .claude/worktrees/x) owns its own files."""

    def test_nested(self):
        with tempfile.TemporaryDirectory() as t:
            root = os.path.realpath(t)
            repo = make_repo(root)
            nested = os.path.join(repo, ".claude", "worktrees", "x")
            sh(repo, "git", "worktree", "add", "-q", "-b", "feat/x", nested)
            self.assertIsNone(run_guard("Write", {"file_path": os.path.join(nested, "new.txt")}, nested))
            self.assertIn("another worktree", run_guard("Write", {"file_path": os.path.join(repo, "a.txt")}, nested))


class SingleCheckout(unittest.TestCase):
    """One checkout, no parallel agents: only the always-on rules apply."""

    def test_relaxed(self):
        with tempfile.TemporaryDirectory() as t:
            repo = make_repo(os.path.realpath(t))
            self.assertIsNone(run_guard("Bash", {"command": "git add ."}, repo))
            self.assertIsNone(run_guard("Bash", {"command": "git commit -am x"}, repo))
            self.assertIsNone(run_guard("Bash", {"command": "git commit -m x"}, repo))
            self.assertIsNotNone(run_guard("Bash", {"command": "git push -f"}, repo))
            sh(repo, "git", "config", "lens.strict", "true")
            self.assertIsNotNone(run_guard("Bash", {"command": "git add ."}, repo))

    def test_not_a_repo_and_bad_payload(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(run_guard("Bash", {"command": "git add ."}, t))
            r = subprocess.run([sys.executable, GUARD], input="not json", capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
