---
name: skill-creator
description: Create new skills, modify and improve existing skills, and measure skill performance. Use when users want to create a skill from scratch, edit or optimize an existing skill, run evals to test a skill, benchmark skill performance, or optimize a skill's description for better triggering accuracy.
---

# Skill Creator

A skill for creating new skills and iteratively improving them.

## The Loop

1. Decide what the skill should do and roughly how.
2. Write a draft.
3. Create test prompts, run the agent-with-skill on them.
4. Evaluate qualitatively + quantitatively (draft evals, run benchmarks).
5. Rewrite based on feedback.
6. Repeat; expand the test set.

## Creating a Skill

### Capture Intent
Ask: 1) what should the skill enable? 2) when should it trigger? 3) expected output format? 4) test cases? (skills with objectively verifiable outputs benefit; subjective outputs often don't).

### Interview and Research
Ask about edge cases, input/output formats, example files, success criteria, dependencies. Research in parallel via subagents if useful.

### Write the SKILL.md

- **name**: identifier.
- **description**: the primary triggering mechanism. Include what it does AND specific contexts. Make it a little "pushy" — agents tend to undertrigger. Instead of "How to build a dashboard", write "How to build a dashboard... use this whenever the user mentions dashboards, data visualization, or internal metrics, even if they don't explicitly ask."
- **compatibility**: required tools/deps (rarely needed).

### Skill Anatomy
```
skill-name/
├── SKILL.md (required: YAML frontmatter name+description, Markdown instructions)
└── Bundled resources (optional): scripts/, references/, assets/
```

### Progressive Disclosure (three levels)
1. Metadata (name + description) — always in context (~100 words).
2. SKILL.md body — loaded when triggered (<500 lines ideal).
3. Bundled resources — as needed (scripts execute without loading).

Keep SKILL.md under 500 lines; reference large files (>300 lines) with a table of contents.

### Writing Patterns
- Prefer imperative form.
- Define output formats with an exact template.
- Include examples.

### Writing Style
Explain WHY things matter (not heavy-handed MUSTs). Make the skill general, not narrow.

### Test Cases
Write 2-3 realistic test prompts. Save to `evals/evals.json`. Don't write assertions yet.

## Running and Evaluating

1. Spawn all runs (with-skill AND baseline) in the same turn — parallel.
2. Draft assertions while runs progress (objectively verifiable, descriptive names).
3. Capture timing data (total_tokens, duration_ms) as each completes.
4. Grade (spawn grader or grade inline), aggregate into a benchmark, do an analyst pass, launch the viewer.
