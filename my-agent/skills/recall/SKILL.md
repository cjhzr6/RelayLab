---
name: recall
description: Search past sessions, observations, and learnings about a topic using hybrid search. Use when the user says "recall", "what did we do about", "did we ever", "have we seen", or needs context from past sessions.
user-invocable: true
---

# Recall

The user wants to recall past context.

## Why
Only surface what the search actually returned. Never fabricate an observation, a session id, or an importance score. If nothing comes back, say so.

## Workflow
1. Search past memories with the user's text as the query, limit 10. Scope to a project when the user specifies one.
2. Group results by session. When results conflict on provenance, prefer `user` over `agent` inference.
3. For each observation show its type, title, and narrative.
4. Lead with high-signal observations (importance >= 7).
5. If there are no matches, suggest 2-3 alternative search terms and stop. Do not guess.

## Anti-patterns
- WRONG: results are empty, so you write "We probably discussed token expiry last week" from assumption.
- RIGHT: "No memories matched that query. Try `refresh token`, `session expiry`, or `auth rotation`."

## Checklist
- Every observation shown came from the search response.
- Results grouped by session, high-importance first.
- Empty results trigger alternative-term suggestions, not invention.
- No session id or score was paraphrased or rounded.
