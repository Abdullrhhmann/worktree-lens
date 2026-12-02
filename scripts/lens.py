#!/usr/bin/env python3
"""lens: one view of every git worktree in a repo, and what needs your attention.

    python3 lens.py [path] [--json] [--no-gh] [--stale-days N]

Strictly read-only: never fetches, never takes the index lock (--no-optional-locks),
so it is safe to run while other agents are committing. Pull request and CI columns
come from the GitHub CLI (`gh`) when it is installed and the remote is on GitHub.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor


def git(cwd, *args, timeout=20):
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def list_worktrees(repo):
    out = git(repo, "worktree", "list", "--porcelain")
    if out is None:
        sys.exit(f"lens: {repo} is not inside a git repository")
    trees, cur = [], {}
    for line in out.splitlines() + [""]:
        if not line:
            if cur:
                trees.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur["path"] = val
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key in ("detached", "bare", "locked", "prunable"):
            cur[key] = True
    return [t for t in trees if not t.get("bare")]


def base_branch(repo):
    ref = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if ref:
        return ref
    for name in ("origin/main", "origin/master", "main", "master"):
        if git(repo, "rev-parse", "--verify", "--quiet", name) is not None:
            return name
    return None


def inspect(tree, base):
    path = tree["path"]
    info = {"path": path, "branch": tree.get("branch"), "detached": bool(tree.get("detached")),
            "missing": not os.path.isdir(path), "changed": [], "ahead": None, "behind": None,
            "last_commit": None}
    if info["missing"]:
        return info
    status = git(path, "status", "--porcelain=v1", "--untracked-files=normal")
    if status:
        info["changed"] = [line[3:].split(" -> ")[-1].strip('"') for line in status.splitlines()]
    if base:
        counts = git(path, "rev-list", "--left-right", "--count", f"{base}...HEAD")
        if counts:
            behind, ahead = counts.split()
            info["ahead"], info["behind"] = int(ahead), int(behind)
    stamp = git(path, "log", "-1", "--format=%ct")
    info["last_commit"] = int(stamp) if stamp else None
    return info


def github_prs(repo):
    """{branch: {number, state, ci, url}} from gh, newest PR per branch. {} if gh is unavailable."""
    def gh(*args):
        try:
            r = subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []

    prs = {}
    for pr in gh("pr", "list", "--state", "all", "--limit", "300",
                 "--json", "number,headRefName,state,isDraft,url,isCrossRepository"):
        if pr.get("isCrossRepository"):
            continue  # a fork's branch name says nothing about our worktrees
        if pr["headRefName"] not in prs:  # gh lists newest first
            prs[pr["headRefName"]] = {"number": pr["number"], "url": pr["url"],
                                      "state": "DRAFT" if pr["isDraft"] and pr["state"] == "OPEN" else pr["state"],
                                      "ci": None}
    for pr in gh("pr", "list", "--state", "open", "--limit", "100", "--json", "headRefName,statusCheckRollup"):
        if pr["headRefName"] in prs:
            prs[pr["headRefName"]]["ci"] = ci_state(pr.get("statusCheckRollup") or [])
    return prs


def ci_state(checks):
    if not checks:
        return None
    states = {(c.get("conclusion") or c.get("state") or c.get("status") or "").upper() for c in checks}
    if states & {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}:
        return "failing"
    if states & {"PENDING", "IN_PROGRESS", "QUEUED", "WAITING", "EXPECTED", ""}:
        return "running"
    return "passing"


def flags_for(t, base_short, now, stale_days):
    flags = []
    if t["missing"]:
        return ["missing on disk (git worktree prune)"]
    if t["detached"] and t["changed"]:
        flags.append("uncommitted work on a detached HEAD")
    if t["branch"] in ("main", "master", base_short) and t["changed"]:
        flags.append(f"uncommitted work on {t['branch']}")
    pr = t.get("pr") or {}
    if pr.get("state") == "MERGED":
        flags.append("PR merged: can be removed" if not t["changed"] else "PR merged but has new changes")
    if pr.get("ci") == "failing":
        flags.append("CI failing")
    has_work = bool(t["changed"]) or bool(t["ahead"])
    if has_work and t["behind"] and t["behind"] >= 100:
        flags.append(f"{t['behind']} behind {base_short}")
    idle = (now - t["last_commit"]) / 86400 if t["last_commit"] else None
    if idle and idle > stale_days and not t["changed"] and pr.get("state") not in ("OPEN", "DRAFT"):
        flags.append(f"idle {int(idle)}d")
    return flags


def ago(ts, now):
    if not ts:
        return "-"
    s = int(now - ts)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{s // size}{unit}"
    return "now"


def render(rows, overlaps, base, repo, color):
    def c(code, text):
        return f"\033[{code}m{text}\033[0m" if color else text

    now = time.time()
    table = [("WORKTREE", "BRANCH", "CHANGES", f"vs {base or '-'}", "PR", "CI", "LAST", "ATTENTION")]
    for t in rows:
        pr = t.get("pr") or {}
        sync = "-" if t["ahead"] is None else f"+{t['ahead']} -{t['behind']}"
        table.append((t["name"], t["branch"] or "(detached)", str(len(t["changed"])) if t["changed"] else "clean",
                      sync, f"#{pr['number']} {pr['state'].lower()}" if pr else "-", pr.get("ci") or "-",
                      ago(t["last_commit"], now), "; ".join(t["flags"])))
    widths = [min(max(len(r[i]) for r in table), 48) for i in range(len(table[0]))]
    lines = []
    for n, r in enumerate(table):
        cells = [(v if len(v) <= widths[i] else v[: widths[i] - 1] + "~").ljust(widths[i]) for i, v in enumerate(r)]
        line = "  ".join(cells).rstrip()
        if n == 0:
            line = c("1", line)
        elif r[-1]:
            line = c("33", line)
        lines.append(line)
    attention = sum(1 for t in rows if t["flags"]) + len(overlaps)
    home = os.path.expanduser("~")
    where = "~" + repo[len(home):] if repo.startswith(home + os.sep) else repo
    out = [c("1", f"lens: {len(rows)} worktrees in {where}"), ""] + lines
    if overlaps:
        out += ["", c("31;1", "Same file changed in more than one worktree:")]
        for f, names in sorted(overlaps.items()):
            out.append(f"  {f}  ({', '.join(names)})")
    out += ["", c("32", "Nothing needs attention.") if not attention else c("33", f"{attention} item(s) need attention.")]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="One view of every git worktree in a repo.")
    ap.add_argument("path", nargs="?", default=".")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--no-gh", action="store_true", help="skip the GitHub pull request lookup")
    ap.add_argument("--stale-days", type=int, default=14)
    a = ap.parse_args(argv)

    start = os.path.abspath(a.path)
    common = git(start, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is None:
        sys.exit(f"lens: {start} is not inside a git repository")
    trees = list_worktrees(start)
    main_path = trees[0]["path"] if trees else start
    base = base_branch(main_path)
    base_short = base.split("/", 1)[-1] if base else "main"

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda t: inspect(t, base), trees))
        prs = {} if a.no_gh else pool.submit(github_prs, main_path).result()

    now = time.time()
    names = {t["path"]: os.path.relpath(t["path"], os.path.dirname(main_path)) for t in rows}
    for t in rows:
        t["name"] = names[t["path"]]
        t["is_main_checkout"] = t["path"] == main_path
        t["pr"] = prs.get(t["branch"]) if t["branch"] and t["branch"] not in (base_short, "main", "master") else None
        t["flags"] = flags_for(t, base_short, now, a.stale_days)

    seen = {}
    for t in rows:
        for f in t["changed"]:
            seen.setdefault(f, []).append(t["name"])
    overlaps = {f: n for f, n in seen.items() if len(n) > 1}

    rows.sort(key=lambda t: (not t["flags"], -(t["last_commit"] or 0)))
    if a.json:
        json.dump({"repo": main_path, "base": base, "worktrees": rows, "overlaps": overlaps}, sys.stdout, indent=2)
        print()
    else:
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        print(render(rows, overlaps, base, main_path, color))


if __name__ == "__main__":
    main()
