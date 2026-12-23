---
name: doc-coauthoring
description: Guide users through a structured workflow for co-authoring documentation. Use when user wants to write documentation, proposals, technical specs, decision docs, or similar structured content. Trigger on "write a doc", "draft a proposal", "create a spec", PRD, RFC, design doc, decision doc.
---

# Doc Co-Authoring Workflow

A structured workflow for collaborative document creation, in three stages: Context Gathering, Refinement & Structure, and Reader Testing.

## Stage 1: Context Gathering

Ask meta-context: document type, primary audience, desired impact, template/format, constraints. Then encourage the user to dump all context (background, discussions, alternatives, org context, timelines, architecture, stakeholder concerns) — stream-of-consciousness, links, or point to channels. Then ask 5-10 clarifying questions based on gaps.

Exit: when questions show understanding (edge cases and trade-offs can be asked without basics).

## Stage 2: Refinement & Structure

Build the document section by section. For each section:
1. Ask clarifying questions.
2. Brainstorm 5-20 options.
3. User curates (keep/remove/combine with justifications).
4. Gap check.
5. Draft the section (edit in place, never reprint the whole doc).
6. Iterative refinement (surgical edits based on feedback).

Start with the section with the most unknowns (core decision/proposal). Summaries last. Use a scaffold with placeholders, then fill each section.

Quality check: after 3 iterations with no substantial changes, ask if anything can be removed.

## Stage 3: Reader Testing

Test the document with a fresh reader (no context bleed) to catch blind spots:
1. Predict 5-10 questions readers would ask.
2. Test each with a fresh instance (sub-agent) holding only the document + question.
3. Run additional checks: ambiguity, false assumptions, contradictions.
4. Report issues, loop back to fix gaps.

Exit: when the reader consistently answers correctly with no new gaps.

## Final Review

Recommend a final read-through by the author, double-check facts/links, verify impact.

## Tips

- Be direct and procedural; explain rationale briefly.
- Handle deviations: offer to skip stages / work freeform.
- Use surgical edits (`str_replace`), never reprint the whole doc.
- Quality over speed — each iteration should make meaningful improvement.
