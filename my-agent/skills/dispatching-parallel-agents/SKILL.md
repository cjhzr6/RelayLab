---
name: dispatching-parallel-agents
description: Use when facing 2+ independent tasks that can be worked on without shared state or sequential dependencies
---

# Dispatching Parallel Agents

## Overview

When you have multiple unrelated failures (different test files, different subsystems, different bugs), investigating them sequentially wastes time. Each investigation is independent and can happen in parallel.

**Core principle:** Dispatch one agent per independent problem domain. Let them work concurrently.

## When to Use

**Use when:**
- 3+ test files failing with different root causes
- Multiple subsystems broken independently
- Each problem can be understood without context from others
- No shared state between investigations

**Don't use when:**
- Failures are related (fix one might fix others)
- Need to understand full system state
- Agents would interfere with each other

## The Pattern

### 1. Identify Independent Domains
Group failures by what's broken. Each domain is independent.

### 2. Create Focused Agent Tasks
Each agent gets: specific scope (one file/subsystem), clear goal, constraints (don't change other code), expected output (summary of findings/fixes).

### 3. Dispatch in Parallel
Issue all subagent dispatches in the same response — they run in parallel. Multiple dispatch calls in one response = parallel execution; one per response = sequential.

### 4. Review and Integrate
Read each summary, verify fixes don't conflict, run the full test suite, integrate all changes.

## Agent Prompt Structure
Good agent prompts are: 1) focused (one problem domain), 2) self-contained (all context), 3) specific about output.

## Common Mistakes
- ❌ Too broad ("fix all the tests") → ✅ specific ("fix file A")
- ❌ No context → ✅ paste error messages and test names
- ❌ No constraints → ✅ "do NOT change production code"
- ❌ Vague output → ✅ "return summary of root cause and changes"

## Verification
1. Review each summary. 2. Check for conflicts (did agents edit same code?). 3. Run full suite. 4. Spot check for systematic errors.
