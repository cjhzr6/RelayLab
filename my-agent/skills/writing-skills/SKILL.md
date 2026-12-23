---
name: writing-skills
description: Use when creating new skills, editing existing skills, or verifying skills work before deployment
---

# Writing Skills

## Overview

**Writing skills IS Test-Driven Development applied to process documentation.**

You write test cases (pressure scenarios with subagents), watch them fail (baseline behavior), write the skill (documentation), watch tests pass (agents comply), and refactor (close loopholes).

**Core principle:** If you didn't watch an agent fail without the skill, you don't know if the skill teaches the right thing.

**REQUIRED BACKGROUND:** You MUST understand test-driven-development before using this skill.

## What is a Skill?

A **skill** is a reference guide for proven techniques, patterns, or tools.

**Skills are:** Reusable techniques, patterns, tools, reference guides.
**Skills are NOT:** Narratives about how you solved a problem once.

## TDD Mapping for Skills

| TDD Concept | Skill Creation |
|-------------|----------------|
| Test case | Pressure scenario with subagent |
| Production code | Skill document (SKILL.md) |
| Test fails (RED) | Agent violates rule without skill |
| Test passes (GREEN) | Agent complies with skill present |
| Refactor | Close loopholes while maintaining compliance |

## When to Create a Skill

**Create when:** technique wasn't intuitive, you'd reference it again, pattern applies broadly, others would benefit.
**Don't create for:** one-off solutions, standard well-documented practices, project-specific conventions, mechanical constraints (automate those).

## SKILL.md Structure

**Frontmatter (YAML):** two required fields `name` and `description`.
- `name`: letters, numbers, hyphens only.
- `description`: third-person, describes ONLY when to use (NOT what it does). Start with "Use when...". Keep under 500 chars.

```markdown
---
name: skill-name-with-hyphens
description: Use when [specific triggering conditions and symptoms]
---
# Skill Name
## Overview
## When to Use
## Core Pattern
## Quick Reference
## Implementation
## Common Mistakes
```

## Skill Discovery Optimization (SDO)

### 1. Rich Description Field — the description should ONLY describe triggering conditions, NOT summarize the process/workflow.

**Why:** when a description summarizes the workflow, an agent may follow the description instead of reading the full skill. A description saying "code review between tasks" caused an agent to do ONE review when the skill's flowchart showed TWO.

```yaml
# ❌ BAD: summarizes workflow
description: Use when executing plans - dispatches subagent per task with code review between tasks
# ✅ GOOD: triggering conditions only
description: Use when executing implementation plans with independent tasks in the current session
```

### 2. Keyword Coverage — use words an agent would search for: error messages, symptoms, synonyms, tool names.

### 3. Descriptive Naming — active voice, verb-first: `creating-skills` not `skill-creation`; `condition-based-waiting` not `async-test-helpers`.

### 4. Token Efficiency — frequently-loaded skills <200 words; others <500 words. Move details to tool help; cross-reference other skills; compress examples.

### 5. Cross-Referencing — use skill name with explicit markers:
- ✅ `**REQUIRED SUB-SKILL:** Use superpowers:test-driven-development`
- ❌ `@skills/testing/test-driven-development/SKILL.md` (force-loads, burns context)

## The Iron Law (Same as TDD)

```
NO SKILL WITHOUT A FAILING TEST FIRST
```

This applies to NEW skills AND EDITS. Write/edit a skill without testing? Delete it. Start over.

## Testing Skill Types

- **Discipline-enforcing skills** (TDD, verification): test with pressure scenarios + rationalization counters.
- **Technique skills** (how-to): test with application + variation + missing-information scenarios.
- **Pattern skills** (mental models): test with recognition + application + counter-example scenarios.
- **Reference skills** (docs/APIs): test with retrieval + application + gap scenarios.

## Common Rationalizations for Skipping Testing

| Excuse | Reality |
|--------|---------|
| "Skill is obviously clear" | Clear to you ≠ clear to other agents. Test it. |
| "It's just a reference" | References can have gaps. Test retrieval. |
