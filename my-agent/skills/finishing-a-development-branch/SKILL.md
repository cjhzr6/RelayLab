---
name: finishing-a-development-branch
description: Use when implementation is complete, all tests pass, and you need to decide how to integrate the work
---

# Finishing a Development Branch

## Overview

**Core principle:** Verify tests → Detect environment → Present options → Execute choice → Clean up.

**Announce at start:** "I'm using the finishing-a-development-branch skill to complete this work."

## Step 1: Verify Tests

Run the project's full test suite (`npm test` / `cargo test` / `pytest` / `go test ./...`).

**If tests fail**, report the failures and stop — the menu comes after a green suite.

## Step 2: Detect Environment

```bash
GIT_DIR=$(cd "$(git rev-parse --git-dir)" 2>/dev/null && pwd -P)
GIT_COMMON=$(cd "$(git rev-parse --git-common-dir)" 2>/dev/null && pwd -P)
WORKTREE_PATH=$(git rev-parse --show-toplevel)
```

| State | Menu | Cleanup |
|-------|------|---------|
| `GIT_DIR == GIT_COMMON` (normal repo) | Standard 3 options | No worktree to clean up |
| `GIT_DIR != GIT_COMMON`, named branch | Standard 3 options | Provenance-based |
| `GIT_DIR != GIT_COMMON`, detached HEAD | Reduced 2 options (no merge) | Externally managed |

## Step 3: Determine Base Branch

The base branch is whatever this work forked from. If not known, ask and confirm before merging (merging into the wrong base is expensive to undo).

## Step 4: Present Options

**Normal repo / named-branch worktree — exactly 3 options:**
```
1. Merge back to <base-branch> locally
2. Push and create a Pull Request
3. Keep the branch as-is (I'll handle it later)
```

**Detached HEAD — exactly 2 options:**
```
1. Push as new branch and create a Pull Request
2. Keep as-is (I'll handle it later)
```

Wait for their answer; the integration decision is theirs. Discard happens only on explicit request.

## Step 5: Execute Choice

**Option 1 (Merge locally):** merge first, verify tests on the merged result, THEN clean up the worktree and delete the branch. If merged tests fail, stop — nothing pushed, local and recoverable.

**Option 2 (Push + PR):** push, create PR against base, keep the worktree (PR feedback gets fixed there).

**Option 3 (Keep as-is):** report, keep branch and worktree.

**Discard (explicit request only):** require typed `discard` confirmation first, then force-delete.

## Step 6: Cleanup Workspace

- `GIT_DIR == GIT_COMMON`: normal repo, nothing to clean.
- Worktree under `.worktrees/` or `worktrees/`: we own cleanup — `git worktree remove` + `git worktree prune`. Never `--force` on your own initiative: if removal is refused, show the uncommitted files and ask.

## Quick Reference

| Option | Merge | Push | Keep Worktree | Cleanup Branch |
|--------|-------|------|---------------|----------------|
| 1. Merge locally | yes | - | - | yes |
| 2. Create PR | - | yes | yes | - |
| 3. Keep as-is | - | - | yes | - |
| Discard (explicit only) | - | - | - | yes (force) |

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "Tests passed earlier this session" | Run the suite on the tree you are about to integrate. |
| "They obviously want it merged" | Integration is your human partner's decision. |
| "'Yeah, get rid of it' counts as confirmation" | Only the typed word `discard` authorizes deletion. |
| "Removal refused — `--force` is just finishing cleanup" | The refusal means files exist only in that worktree. Show and ask. |
| "The base branch is obviously main" | Confirm the fork point or ask. |
