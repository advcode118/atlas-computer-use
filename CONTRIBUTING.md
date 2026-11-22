# Working together on this repo

How we use branches, pull requests and the GitHub remote so that two people (and their agents) can work in parallel without overwriting each other. Agents follow this too: `AGENTS.md` points here.

## The short version

1. **GitHub is the source of truth**: `github.com/advcode118/atlas-computer-use`, branch `main`.
2. **Never commit on `main`.** Every change goes on its own branch and lands through a PR.
3. **One task = one branch = one worktree = one draft PR.** Open the draft PR as soon as you push, so the other person can see what you're working on.
4. **Sync before you start, and before you ask for review:** `git fetch`, fast-forward `main`, merge `main` into your branch.
5. **Merge, don't rebase, shared branches.** No force-push, ever.
6. **No paid model run without Alex's go.** Spend ledgers are per machine, so neither of us can see the other's spend.

## Remotes

| Remote name | Where it points | Use |
|---|---|---|
| `github` (Alex's clone) or `origin` (a fresh clone) | `github.com/advcode118/atlas-computer-use` | Push, pull and PRs. |
| `origin` in Alex's clone | Cursor mirror | Don't push or pull here. |

The commands below say `github`. If you cloned straight from GitHub, your remote is called `origin`: swap the name, or rename it once with `git remote rename origin github`.

## One-time setup

```sh
git clone https://github.com/advcode118/atlas-computer-use.git cuo
cd cuo
git remote rename origin github                # optional: matches the commands in this file
git config pull.ff only                        # `git pull` never makes a surprise merge commit
git config fetch.prune true                    # drop branches that were deleted on GitHub
gh repo set-default advcode118/atlas-computer-use
```

Then do the project setup in `AGENTS.md` (Python 3.11+, `pip install -e '.[dev]'`, `playwright install chromium`, `node` on PATH).

## Pulling changes from GitHub

### At the start of every session

```sh
git fetch github
git switch main
git pull --ff-only github main
```

If `--ff-only` refuses, you have local commits on `main`. Don't merge them in. Move them to a branch and reset `main` to GitHub:

```sh
git branch my-stray-work                       # keeps your commits safe on a new branch
git reset --keep github/main                   # main is back in sync (refuses if you have uncommitted changes)
```

Then push `my-stray-work` and open a PR from it as usual.

### When `main` moves while your branch is open

```sh
git fetch github
git switch <your-branch>
git merge github/main                          # fix any conflicts, run the tests, commit
git push
```

Do this before you mark a PR ready for review, and whenever someone else's merged PR touches files you're also changing. Merge, don't rebase. Rebasing rewrites history, and pushing that needs a force-push, which breaks anyone else who checked out the branch.

### When someone else pushed to a branch you also have

```sh
git fetch github
git switch <branch>
git pull --ff-only                             # works if you have nothing new
git pull --no-rebase                           # if both of you committed: merge their commits in
```

### Trying someone's PR locally

```sh
git fetch github
git worktree add ../cuo-pr-123 github/<their-branch>    # a separate folder, so it doesn't touch your work
# or, inside an existing clean worktree:
gh pr checkout 123
```

Remove the folder when you're done: `git worktree remove ../cuo-pr-123`.

## Starting a task

1. **Check nobody else is already on it.** Run `gh pr list` and read the titles. If something overlaps, talk first.
2. **Make a branch from fresh `main`, in its own worktree:**

   ```sh
   git fetch github
   git worktree add -b <handle>/<topic> ../cuo-<topic> github/main
   cd ../cuo-<topic>
   git branch --unset-upstream                  # so a plain `git push -u` sets the right upstream
   ```

   A worktree is a separate folder with its own checkout. You can keep several tasks open at once and never stash or switch branches mid-task.

3. **Push early and open a draft PR.** The draft PR is your claim on the task.

   ```sh
   git push -u github <handle>/<topic>
   gh pr create --draft --base main --fill
   ```

### Branch names

`<handle>/<short-topic>`, e.g. `alex/atlas-retry` or `nobel/stats-filters`. Lowercase, hyphens.

| Prefix | Owner |
|---|---|
| `t3/`, `devin/`, `cursor/` | Alex's agents |
| `alex/` | Alex |
| your GitHub handle | you and your agents |

Don't push to a branch that has someone else's prefix unless they've asked you to.

## Pull requests

- **Small and single-purpose.** One task per PR. If you notice an unrelated fix, open a separate branch for it.
- **Draft until it's ready.** Mark it ready with `gh pr ready` once CI is green and `main` is merged in.
- **The PR description says:**
  - **What** changed and **why**, in a few lines.
  - **How it was tested**: the exact command, and the pass/fail counts it printed.
  - **Numbers**: for any eval, the set, the arm, the model, the score, mean and p90 wall time, and dollars spent.
  - **Anything you didn't do** or aren't sure about.
- **CI must pass.** It runs on every PR (`.github/workflows/ci.yml`: ruff and pytest). Run the same commands locally before you push.
- **Review.** Each PR needs one approval from the other person before it merges. An agent's review doesn't count as the approval.
- **Who merges.** The author merges once the PR is approved and green, using **"Create a merge commit"** (not squash: squash breaks branches that build on this one). Agents never merge.
- **After merge.** Leave the branch on GitHub (we don't delete branches without asking). Remove your local worktree with `git worktree remove ../cuo-<topic>`.

### PRs that depend on other PRs (stacking)

Avoid this if you can. If you must:

1. Branch from the parent branch, not `main`, and open the PR with `--base <parent-branch>`.
2. Put "Stacked on #N" at the top of the description.
3. When the parent merges: `gh pr edit <n> --base main`, then `git merge github/main` and push.

## Files that conflict often

| Files | Rule |
|---|---|
| Logs and scoreboards: `docs/HISTORY.md`, `docs/TEST_RESULTS.md`, `NOTES.md`, `atlas/LOG.md` | Add your entry as a new dated section at the bottom. Never edit or reorder someone else's entry. When they conflict, keep both entries. |
| Generated data: `atlas/generated/`, `atlas/data/`, `atlas/maps/`, `data/atlas.ts` | Don't hand-merge. Take `main`'s version and rerun the generator. Only one open PR at a time regenerates a given site: say so in the PR. |
| `package-lock.json` | Take `main`'s version, then run `npm install` and commit the result. |
| `bench/grade.py` and its sha256 pin | Frozen. Changing it needs a new pin, a full offline re-grade and an agreement in the PR first (see `AGENTS.md`). |
| `README.md`, `AGENTS.md`, `CONTRIBUTING.md` | Edit in a small PR of its own, so it merges quickly and doesn't sit in conflict. |

## Paid runs and secrets

- **No live or paid model run without Alex's go for that specific run.** The caps and models are in `AGENTS.md`.
- **Spend ledgers live in `~/.cu-optimisation/` on each machine.** They don't sync, so the code only enforces the cap against your own spend. Write the dollars spent in the PR description, so the shared total is in one place.
- **Keys stay out of git.** They live in `~/.cu-optimisation/` or in environment variables. Never commit `.env`, keys or tokens. If one gets committed, tell the other person straight away and rotate it: removing it in a later commit doesn't remove it from history.

## Quick reference

```sh
# start of session
git fetch github && git switch main && git pull --ff-only github main

# new task
git worktree add -b <handle>/<topic> ../cuo-<topic> github/main
cd ../cuo-<topic> && git branch --unset-upstream
git push -u github <handle>/<topic> && gh pr create --draft --base main --fill

# bring your branch up to date with main
git fetch github && git merge github/main && git push

# ready for review
gh pr ready

# see what everyone's working on
gh pr list
git worktree list
```
