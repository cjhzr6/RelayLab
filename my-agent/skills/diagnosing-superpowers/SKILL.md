---
name: diagnosing-superpowers
description: Use when a superpowers session went wrong and your human partner wants to know why — repeated work, ignored plans, stumbles, poor results, a skill that didn't fire, "it took too long", "why is it so expensive" — or wants to build a bug report for the superpowers maintainers, on any harness.
---

# Diagnosing Superpowers

## Overview

Pin down with your human partner what went wrong in a session, read the transcripts on disk, and report what happened with evidence. You report; you do not diagnose superpowers.

**Core principle:** Every finding cites `path:line`. No citation, no finding. Every number comes from the transcript or a command you ran, never from memory.

## Workflow

1. **Problem intake.** Ask one question at a time until you can write a statement naming the session(s), the turn range, what your partner expected, what happened, and the observable they care about (wall-clock, tokens, repeated actions). "It took too long" is a complaint, not a problem statement.
2. **Locate.** Resolve each session to absolute paths. Confirm a past session by quoting its first prompt and timestamp. Create a case directory and fill the case template.
3. **Triage.** Read the region around the problem yourself, then dispatch one analyst subagent per dimension in parallel (skill-timeline, plan-adherence, repeated-work, stumbles, quality-evidence, request-conflicts, cost-and-time). Discard any finding without `path:line`.
4. **Report.** Fill the report template in order, write it, show it, give the path.
5. **GitHub issues** — only when the report says possible/likely, or your partner asks. Show the exact text and create the issue only after approval.
6. **Export** — only when your partner asks for a bundle. Ask the redaction level, build it, scrub + audit until CLEAN, archive only after approval.
7. **Similar sessions** — when asked. Turn findings into a signature, list candidates, dispatch per-candidate analysis in parallel.

## Hard rules

- **Context safety.** One transcript line can be a megabyte. Follow context-safety rules on every session file.
- **Read-only.** Never modify, move, or delete a session file.
- **Exact paths to subagents.** A subagent's "current session" is its own; pass absolute paths and ids.
- **Human prompts only.** Hook output, system reminders, and tool results are not your partner's words.
- **No superpowers diagnosis.** Report §7 states involvement and stops. Never name a defect in a skill or propose a change.
- **Approval gates.** No archive before the scrub log is seen; no issue before the exact text is approved.
- **Intake before analysis.** Nothing in steps 2–7 starts until your partner has answered.

## Red Flags

| Thought | Reality |
|---------|---------|
| "The problem is obvious, skip intake" | The problem statement scopes everything. Ask. |
| "They're away, so I'll reconstruct the statement" | You cannot reconstruct what they wanted. Write the questions and stop. |
| "They want a bug report, so I'll build the bundle now" | Build the bundle only when they ask. |
| "The price per token is well known" | Numbers you did not compute are invented. Cite or drop. |
