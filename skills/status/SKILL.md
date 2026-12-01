---
name: status
description: Show every git worktree of this repo with its branch, uncommitted changes, sync with the main branch, pull request and CI state, and what needs attention (merged PRs to clean up, the same file edited in two worktrees, uncommitted work on main). Use when the user asks what is in flight, which agents or worktrees exist, or what can be cleaned up.
allowed-tools: Bash(python3 *)
---

## Worktrees right now

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/lens.py" 2>&1 || true`

## What to do with it

Summarize the table above for the user:

1. Lead with the ATTENTION column and the "same file changed in more than one worktree" list. Those are the
   things that can lose work or cause a merge conflict.
2. Then a one-line count of the rest (for example "12 worktrees are clean and idle").
3. For each item, suggest the command that fixes it, such as `git worktree remove <path>` for a merged PR
   with no changes, or `git switch -c <branch>` for uncommitted work on main.

Never remove a worktree, delete a branch, prune, reset or stash on your own. These worktrees may belong to
other agents that are running right now. Suggest the command and wait for the user to say yes.
