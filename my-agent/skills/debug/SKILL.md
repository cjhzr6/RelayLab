---
name: debug
description: Diagnose and fix a reported bug or failing test. Use when the user reports an error, a crash, or a failing test.
---

# Debug

When debugging:

1. Reproduce: read the error, locate the failing file/function.
2. Hypothesize: list 2-3 likely causes before editing.
3. Verify: add a minimal test or run the command to confirm the fix.
4. Log pitfalls with `log_pitfall` so they are not repeated.

Do not guess blindly; always base the fix on evidence (error message, stack trace, logs).
