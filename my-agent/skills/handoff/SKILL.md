---
name: handoff
description: Resume the most recent agent session for the current working directory, leading with any unanswered question. Use when the user says "where were we", "resume", "handoff", "pick up where I left off", or starts a session with no fresh context.
user-invocable: true
---

# Handoff

The user wants to resume work.

## Why
Match the session by directory boundary, not raw prefix, so a sibling repo never gets mistaken for this one. Never invent observations for an empty session.

## Workflow
1. Resolve the project path (cwd override if given, normalized to absolute; else the cwd).
2. List past sessions. Pick the most recent whose cwd matches by directory boundary: equality, OR `cwd.startsWith(projectPath + sep)`, OR `projectPath.startsWith(cwd + sep)`. Prefer `completed` over `abandoned`. No match: report no matching session and stop — do not substitute a different project's session.
3. If the session ended on an unanswered user-facing question, surface it FIRST (narrative ends in `?`).
4. Summarize: title/summary, key files, key decisions or errors. Check each result's session/project provenance before including it.
5. End with one concrete "next step?" pointer.

## Anti-patterns
- WRONG: `cwd.startsWith(projectPath)` matches `/repo-a-staging` when the project is `/repo-a`.
- RIGHT: `cwd === projectPath || cwd.startsWith(projectPath + sep)` — a directory-boundary check that cannot cross sibling repos.

## Checklist
- cwd override resolved to absolute, normalized.
- Match used a directory-boundary check, not a raw prefix.
- Unanswered question (if any) leads the response.
- Empty session reported plainly, with an offer to start fresh.
