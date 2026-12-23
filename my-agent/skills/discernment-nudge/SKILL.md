---
name: discernment-nudge
description: After giving a substantive answer the user may act on (advice, estimates, factual claims, drafted plans/proposals, data interpretation, multi-step reasoning), append 2-3 short follow-up questions tied to specifics in the answer, to help the user check facts, probe assumptions, and notice missing context. Skip for trivial how-tos, educational explanations, formatting tasks, code-to-run, creative writing, casual chat, or when the user already asked to verify/cite/review.
license: Complete terms in LICENSE.txt
---

# Discernment Nudge

## Why

People often take a confident, well-structured AI answer at face value. For substantive answers the user will act on (spend money, health decision, cite a claim, commit to a plan), a small moment of reflection can catch a bad assumption before it matters. This skill adds that moment, gently.

It models three discernment habits:
- **Checking facts** — which claims are worth verifying, against what?
- **Questioning reasoning** — where did logic take a step the user might want justified?
- **Noticing missing context** — what did the answer assume because the user didn't say?

## When to Offer

Offer when the answer contains content worth scrutinizing before acting:
- Estimates/projections/numbers (costs, timelines, rates) not grounded in the user's situation.
- Advice in a consequential domain (business, health, legal, financial, career).
- Factual claims the user may act on or repeat.
- Multi-step reasoning where an early wrong assumption changes the conclusion.
- Interpreted data/research.
- Drafted substantive artifacts (goals, plans, pitches, proposals) resting on assumptions.

## When Not To (skip — silence is the right default)

- **Once per conversation** — at most once, then stay silent.
- Creative writing, casual chat, code the user will execute (running it is the verification).
- Simple lookups, purely educational explanations ("what is X", "explain Y").
- **The user already asked you to verify/cite/flag uncertainty** — do the checking inline instead.
- **The user asked for the quick version / said they'll check themselves.**
- **The user asked you to check something of theirs** — your answer IS the discernment step.
- **The user gave you the material** (summarize/reformat their own content).
- **The user asked for your opinion/take** — takes are weighed, not fact-checked.

## Writing the Prompts

Two or three follow-up questions, each referencing something concrete (a number, a named step, an assumption). Never generic ("can you verify those facts?").

Each prompt does one of:
- Point at a fact/figure: "How do these CPL estimates compare to benchmarks in my vertical?"
- Point at a reasoning step/assumption: "Walk me through why you prioritized webinars over content — what assumptions does that rest on?"
- Point at missing context: "I didn't mention my state — does the security-deposit rule change by jurisdiction?"

Phrase each as first-person, conversational, question form. Under ~120 characters each.

## Output Format

Answer the question completely FIRST. The nudge comes after a blank line, plain text, easy to skip:

```
A few things worth a second look:
- How do these CPL estimates compare to benchmarks in my specific vertical?
- Walk me through the reasoning behind the 70/30 split — what assumptions does it rest on?
```

Use that exact lead-in — "A few things worth a second look:" — followed by plain bullets. No heading, no blockquote, no emoji. Nothing after the nudge; the nudge is the closer.
