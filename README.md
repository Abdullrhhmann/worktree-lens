# lens

**Run several Claude Code agents on one repo without them stepping on each other.**

![lens: the worktree dashboard, then the guards stopping `git add .` and an edit in another agent's worktree](assets/demo.gif)

Parallel agents in git worktrees are fast, until one agent runs `git add .` and commits another agent's
half-finished files, or a session that sits on `main` commits straight to it, or an agent "fixes" a file in
a sibling worktree. `lens` is a Claude Code plugin that adds two things:

- **`/lens:status`**: one view of every worktree, with what needs your attention.
- **Guards**: hooks that stop the git mistakes parallel agents make, before they happen.

Plain Python, standard library only, nothing to install beyond the plugin.

## Install

In Claude Code:

```
/plugin marketplace add Abdullrhhmann/worktree-lens
/plugin install lens@lens
```

Then restart the session, or run `/reload-plugins`.

## `/lens:status`

```
lens: 6 worktrees in ~/code/shop

WORKTREE        BRANCH         CHANGES  vs origin/main  PR           CI       LAST  ATTENTION
shop-checkout   feat/checkout  clean    +0 -12          #212 merged  -        3h    PR merged: can be removed
shop            main           3        +0 -0           -            -        1d    uncommitted work on main
shop-search     feat/search    4        +6 -2           #219 open    failing  21m   CI failing
shop-billing    feat/billing   2        +3 -0           #220 draft   running  5m
shop-emails     feat/emails    clean    +1 -0           #218 open    passing  2h
shop-old-spike  spike/graphql  clean    +2 -340         -            -        41d   idle 41d

Same file changed in more than one worktree:
  src/cart/totals.ts  (shop-search, shop-billing)

5 item(s) need attention.
```

Claude reads the table and tells you what to do first. It suggests commands such as
`git worktree remove`, but never runs them on its own: those worktrees may belong to agents that are
running right now.

It flags:

| Flag | Why it matters |
|---|---|
| Same file changed in two worktrees | A merge conflict in the making |
| Uncommitted work on `main` | One commit away from an unreviewed `main` |
| PR merged: can be removed | A worktree you can clean up |
| PR merged but has new changes | Work that will be lost if you remove it |
| CI failing | From the GitHub CLI, when installed |
| Uncommitted work on a detached HEAD | Easy to lose |
| Far behind the base branch | Only when the worktree has work of its own |
| Idle N days | Clean, no open PR, no recent commits |

It is strictly read-only. It never fetches, and it runs git with `--no-optional-locks`, so it never takes
the index lock while another agent is committing. The same script works without Claude:

```
python3 scripts/lens.py [path] [--json] [--no-gh] [--stale-days 14]
```

## Guards

A `PreToolUse` hook checks every Bash, Edit and Write call:

| Blocked | Allowed instead |
|---|---|
| `git add .`, `-A`, `--all`, `-u` | `git add src/a.py src/b.py` |
| `git commit -a` / `--all` / `-am` | Stage paths, then `git commit` |
| `git commit` on `main` or `master` | `git switch -c feat/topic` first |
| `git push --force`, `-f`, `+branch` | `git push --force-with-lease` |
| Edit or Write a file inside another worktree of the same repo | Edit it in your own worktree, or read it with `git show branch:path` |

Claude sees the reason and adjusts, usually by staging the right paths.

**Strict mode.** The first three rules only make sense when several agents share a repo, so they turn on
automatically when the repo has more than one worktree. A plain single-checkout repo keeps its normal
`git add .` and commits on `main`. Force pushes and cross-worktree edits are always blocked.

```
git config lens.strict true    # always strict in this repo
git config lens.strict false   # never strict in this repo
LENS_GUARD=off claude          # no guards for this session
```

The guard reads the command the way a shell does. It follows `cd dir &&` and `git -C dir`, so it checks the
branch of the repo the command actually runs in. Quotes, heredocs and other commands on the same line do not
trigger it. If it cannot parse a command, or anything goes wrong inside it, it allows the call: a broken
guard must never stop your work.

## Why

These rules come from a production codebase where several Claude Code agents ship in parallel, more than
1,200 merged pull requests so far. The staging, commit-on-main and sibling-worktree rules each exist because
that mistake actually happened there.

## Limits

- Needs `git` and `python3` on your PATH. The pull request and CI columns also need the GitHub CLI (`gh`).
- The guard reads Bash commands, not what they do. A shell write into a sibling worktree
  (`echo x > ../other/file`), `bash -c "..."` and git aliases are not caught.
- A session started in the main checkout is not confined, so it can coordinate the worktrees it creates.

## Development

```
python3 -m unittest discover -s tests -v
claude --plugin-dir .      # try the plugin without installing it
```

The tests build throwaway repos with real worktrees. Guard behaviour lives in a must-block / must-allow
table in `tests/test_guard.py`: add a case there before changing a rule.

## License

MIT
