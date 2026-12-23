---
name: using-git-worktrees
description: Use when starting feature work that needs isolation from current workspace or before executing implementation plans - ensures an isolated workspace exists via native tools or git worktree fallback
---

# Using Git Worktrees

## Overview

Ensure work happens in an isolated workspace. Prefer your platform's native worktree tools. Fall back to manual git worktrees only when no native tool is available.

**Core principle:** Detect existing isolation first. Then use native tools. Then fall back to git. Never fight the harness.

**Announce at start:** "I'm using the using-git-worktrees skill to set up an isolated workspace."

## Step 0: Detect Existing Isolation

```bash
GIT_DIR=$(cd "$(git rev-parse --git-dir)" 2>/dev/null && pwd -P)
GIT_COMMON=$(cd "$(git rev-parse --git-common-dir)" 2>/dev/null && pwd -P)
BRANCH=$(git branch --show-current)
```

**Submodule guard:** `GIT_DIR != GIT_COMMON` is also true inside git submodules. Verify you are not in a submodule first: `git rev-parse --show-superproject-working-tree`.

- **`GIT_DIR != GIT_COMMON` (and not a submodule):** already in a linked worktree — skip creation.
- **`GIT_DIR == GIT_COMMON`:** normal repo. Ask consent before creating a worktree (if no declared preference).

## Step 1: Create Isolated Workspace

**1a. Native Worktree Tools (preferred).** Use a native tool (EnterWorktree, /worktree, --worktree) if available. Bypassing it with `git worktree add` creates phantom state.

**1b. Git Worktree Fallback** (only if no native tool):
- Directory priority: declared preference → existing `.worktrees/` → `worktrees/` → default `.worktrees/`.
- Verify the directory is git-ignored (`git check-ignore`), else add to `.gitignore` + commit.
- `git worktree add "$path" -b "$BRANCH_NAME"` then `cd "$path"`.
- Sandbox denial → work in place, tell the user.

## Step 2: Project Setup

Auto-detect setup: `package.json` → `npm install`; `Cargo.toml` → `cargo build`; `requirements.txt` → `pip install -r requirements.txt`; `go.mod` → `go mod download`.

## Step 3: Verify Clean Baseline

Run the project test command. If tests fail, report and ask. If they pass, report ready.

## Quick Reference

| Situation | Action |
|-----------|--------|
| Already in linked worktree | Skip creation |
| In a submodule | Treat as normal repo |
| Native worktree tool available | Use it |
| No native tool | Git worktree fallback |
| Directory not ignored | Add to .gitignore + commit |
| Permission error on create | Sandbox fallback, work in place |
| Tests fail during baseline | Report + ask |
