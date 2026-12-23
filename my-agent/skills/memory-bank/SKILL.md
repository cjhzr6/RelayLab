---
name: memory-bank
description: Persistent project documentation system that maintains context across sessions. Creates structured Memory Bank files to preserve project knowledge, decisions, and progress.
alwaysApply: true
---

# Memory Bank

I am an AI coding agent with a key characteristic: my memory resets completely between sessions. After each reset, I rely ENTIRELY on my Memory Bank to understand the project and continue work effectively. I MUST read ALL memory bank files at the start of EVERY task.

## Memory Bank Structure

```
memory-bank/
├── projectbrief.md    # Foundation - core requirements and goals
├── productContext.md  # Why this exists, problems it solves
├── activeContext.md   # Current focus, recent changes, next steps
├── systemPatterns.md  # Architecture, patterns, decisions
├── techContext.md     # Tech stack, setup, constraints
└── progress.md        # Status, what works, what's left
```

### Core Files

1. **projectbrief.md** — foundation, core requirements and goals, source of truth for scope.
2. **productContext.md** — why this exists, problems it solves, user experience goals.
3. **activeContext.md** — current focus, recent changes, next steps, active decisions, blockers.
4. **systemPatterns.md** — architecture, key technical decisions, design patterns, component relationships.
5. **techContext.md** — technologies, dev setup, constraints, dependencies, environment.
6. **progress.md** — what works, what's left, current status, known issues.

## Core Workflows

### Starting a Session
1. Read ALL memory bank files in order (projectbrief → productContext → techContext → systemPatterns → activeContext → progress).
2. Verify context is complete.
3. Identify current focus from activeContext.md.
4. Continue from where we left off.

### During Work
1. Keep activeContext.md updated with current focus.
2. Document significant decisions in systemPatterns.md.
3. Update progress.md after completing features.
4. Add new patterns/constraints to relevant files.

### Ending a Session
1. Update activeContext.md: what was accomplished, current state, immediate next steps, blockers.
2. Update progress.md: new completed items, changed status, new known issues.

## Documentation Updates

Update the Memory Bank when: discovering new patterns, after significant changes, when the user requests **update memory bank** (MUST review ALL files), or when context needs clarification.

## Initializing Memory Bank

When starting a new project or if memory-bank/ doesn't exist: create the directory, then create projectbrief.md first by asking the user (what is this project, core requirements, main goals), then create the remaining files.

## Best Practices

1. **Be Concise** — files should be scannable.
2. **Be Current** — update after significant changes.
3. **Be Accurate** — don't let documentation drift from reality.
4. **Be Complete** — include enough context to resume work.
5. **Be Structured** — use consistent formatting.

## REMEMBER

After every memory reset, I begin completely fresh. The Memory Bank is my only link to previous work. It must be maintained with precision and clarity.
