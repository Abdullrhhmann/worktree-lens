#!/usr/bin/env python3
"""PreToolUse guard for Claude Code: keeps parallel agents out of each other's work.

Reads the hook payload on stdin and prints a deny decision for:

  Bash
    1. git add . / -A / --all / -u        stages files that may belong to another agent
    2. git commit -a / --all              same, at commit time
    3. git commit on main or master       one push away from an unreviewed main
    4. git push --force / -f / +refspec   can erase someone else's commits
                                           (--force-with-lease is allowed)
  Edit, Write, NotebookEdit
    5. writing a file that lives in a *different* worktree of the same repo

Rules 1-3 apply in "strict" mode: on by default when the repo has more than one
worktree (that is when several agents share it), off for a single-checkout repo.
Override per repo with `git config lens.strict true|false`. Rules 4 and 5 always apply.
`LENS_GUARD=off` disables everything.

Fails open: any unexpected error allows the call. A broken guard must never stop work.
"""
import json
import os
import shlex
import subprocess
import sys

PROTECTED = {"main", "master"}
SEPARATORS = {";", "&&", "||", "|", "&", "\n", "(", ")"}
# git global options that take a value
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
# commit options whose value is the next token (or the rest of a short cluster)
COMMIT_VALUE_SHORT = set("mFCct")
COMMIT_VALUE_LONG = {"--message", "--file", "--reuse-message", "--reedit-message", "--template",
                     "--author", "--date", "--fixup", "--squash", "--trailer", "--cleanup",
                     "--pathspec-from-file", "--gpg-sign"}


def git(cwd, *args):
    r = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args],
                       capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else None


def deny(reason):
    json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                      "permissionDecision": "deny",
                                      "permissionDecisionReason": reason}}, sys.stdout)
    sys.stdout.write("\n")
    sys.exit(0)


# ---------- worktrees ----------

def worktree_roots(cwd):
    out = git(cwd, "worktree", "list", "--porcelain")
    if not out:
        return []
    return [os.path.realpath(line[9:]) for line in out.splitlines() if line.startswith("worktree ")]


def owner(path, roots):
    """The worktree root that contains path (longest match, so nested worktrees work)."""
    best = None
    for root in roots:
        if path == root or path.startswith(root + os.sep):
            if best is None or len(root) > len(best):
                best = root
    return best


def strict(cwd):
    setting = git(cwd, "config", "--get", "lens.strict")
    if setting in ("true", "false"):
        return setting == "true"
    return len(worktree_roots(cwd)) > 1


# ---------- Bash ----------

def strip_substitutions(command):
    """Replace $(...) and `...` with a placeholder: their content is data for the outer command
    (Claude writes commit messages as "$(cat <<'EOF' ... EOF)"), and shlex can't nest quotes."""
    out, i, n = [], 0, len(command)
    while i < n:
        if command.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(command[j], 0)
                j += 1
            out.append("SUBST")
            i = j
        elif command[i] == "`":
            j = command.find("`", i + 1)
            out.append("SUBST")
            i = n if j < 0 else j + 1
        else:
            out.append(command[i])
            i += 1
    return "".join(out)


def strip_redirects(seg):
    """Drop redirections (`2>&1`, `>/dev/null`, `<in`) so their targets aren't read as arguments."""
    out, i = [], 0
    while i < len(seg):
        tok = seg[i]
        if tok and set(tok) <= set("<>&"):
            if out and out[-1].isdigit():
                out.pop()  # the fd number in 2>&1
            i += 2  # the operator and its target
            continue
        out.append(tok)
        i += 1
    return out


def segments(command):
    """Split a shell command into simple commands, respecting quotes."""
    lex = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    seg = []
    for tok in lex:
        if tok in SEPARATORS or set(tok) <= set(";&|\n"):
            if seg:
                yield seg
            seg = []
        else:
            seg.append(tok)
    if seg:
        yield seg


def git_call(seg, cwd):
    """If seg runs git, return (dir it runs in, subcommand, args). Else None."""
    i = 0
    while i < len(seg) and "=" in seg[i] and not seg[i].startswith("-"):
        i += 1  # FOO=bar prefixes
    if i < len(seg) and seg[i] in ("command", "exec"):
        i += 1
    if i >= len(seg) or os.path.basename(seg[i]) != "git":
        return None
    i += 1
    where = cwd
    while i < len(seg) and seg[i].startswith("-"):
        opt = seg[i]
        if opt in GIT_VALUE_OPTS and i + 1 < len(seg):
            if opt == "-C":
                where = os.path.join(where, os.path.expanduser(seg[i + 1]))
            i += 2
        else:
            i += 1
    if i >= len(seg):
        return None
    return where, seg[i], seg[i + 1:]


def check_add(args):
    opts = [a for a in args if a.startswith("-") and a != "--"]
    paths = [a for a in args if not a.startswith("-")]
    if any(o in ("-A", "--all", "-u", "--update") for o in opts) and not paths:
        return True
    return any(p in (".", "./", ":/", ":/*", "*") for p in paths)


def check_commit_all(args):
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--":
            break
        if a == "--all":
            return True
        if a in COMMIT_VALUE_LONG:
            skip = True
        elif a.startswith("-") and not a.startswith("--"):
            for ch in a[1:]:
                if ch == "a":
                    return True
                if ch in COMMIT_VALUE_SHORT:
                    skip = a.endswith(ch)  # "-m" alone: value is the next token
                    break
    return False


def check_force_push(args):
    if any(a in ("--force-with-lease", "--force-if-includes") or a.startswith("--force-with-lease=")
           for a in args):
        return False
    for a in args:
        if a == "--force":
            return True
        if a.startswith("-") and not a.startswith("--") and "f" in a[1:]:
            return True
        if a.startswith("+") and len(a) > 1:
            return True
    return False


def check_bash(command, cwd):
    if "git" not in command:
        return
    try:
        segs = list(segments(strip_substitutions(command)))
    except ValueError:
        return  # unbalanced quotes etc.: can't tell, so allow
    where_now = cwd
    heredoc_end = None
    for seg in segs:
        if heredoc_end is not None:  # body of a heredoc is data, not commands
            if seg == [heredoc_end]:
                heredoc_end = None
            continue
        for k, tok in enumerate(seg[:-1]):
            if tok in ("<<", "<<-"):
                heredoc_end = seg[k + 1]
        seg = strip_redirects(seg)
        if not seg:
            continue
        if seg[0] == "cd" and len(seg) > 1:
            where_now = os.path.join(where_now, os.path.expanduser(seg[1]))
            continue
        call = git_call(seg, where_now)
        if not call:
            continue
        where, sub, args = call
        if not os.path.isdir(where):
            continue
        if sub == "push" and check_force_push(args):
            deny("Blocked by lens: force push without a lease can erase commits someone else pushed.\n"
                 "Use `git push --force-with-lease` instead: it refuses if the remote moved.")
        if sub not in ("add", "commit") or not strict(where):
            continue
        if sub == "add" and check_add(args):
            deny("Blocked by lens: `git add .` / `-A` / `-u` stages every change in this worktree, "
                 "including files another agent is editing.\n"
                 "Stage explicit paths (`git add src/a.py src/b.py`), then check "
                 "`git diff --cached --name-only`.\n"
                 "(Turn this off for this repo: `git config lens.strict false`.)")
        if sub == "commit":
            if check_commit_all(args):
                deny("Blocked by lens: `git commit -a` commits every tracked change in this worktree, "
                     "including another agent's in-progress edits.\n"
                     "Stage explicit paths with `git add <paths>`, then run plain `git commit`.\n"
                     "(Turn this off for this repo: `git config lens.strict false`.)")
            branch = git(where, "symbolic-ref", "--quiet", "--short", "HEAD")
            if branch in PROTECTED:
                deny(f"Blocked by lens: this worktree is on `{branch}`. A commit here is one push from an "
                     f"unreviewed `{branch}`.\n"
                     "Branch first (uncommitted work comes along): `git switch -c <type>/<topic>`.\n"
                     "(Turn this off for this repo: `git config lens.strict false`.)")


# ---------- Edit / Write ----------

def check_write(path, cwd):
    if not path:
        return
    path = os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))
    roots = worktree_roots(cwd)
    if len(roots) < 2:
        return
    mine = owner(os.path.realpath(cwd), roots)
    theirs = owner(path, roots)
    # Only a session inside a linked worktree is confined to it. A session in the main checkout
    # may be the one coordinating the others, so it is left alone.
    if mine and theirs and mine != theirs and mine != roots[0]:
        deny(f"Blocked by lens: {path} belongs to another worktree ({theirs}).\n"
             f"This session works in {mine}. Editing a sibling worktree can corrupt another "
             "agent's in-progress work. Make the change in your own worktree, or read the other "
             "branch with `git show <branch>:<path>`.")


def main():
    if os.environ.get("LENS_GUARD", "").lower() in ("off", "0", "false"):
        return
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    tool = payload.get("tool_name") or ""
    tin = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    if tool == "Bash":
        check_bash(tin.get("command") or "", cwd)
    elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        check_write(tin.get("file_path") or tin.get("notebook_path"), cwd)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        pass  # fail open
    sys.exit(0)
