---
name: web-artifacts-builder
description: Suite of tools for creating elaborate, multi-component HTML artifacts using modern frontend technologies (React, Tailwind CSS, shadcn/ui). Use for complex artifacts requiring state management, routing, or shadcn/ui components - not for simple single-file HTML.
license: Complete terms in LICENSE.txt
---

# Web Artifacts Builder

To build powerful frontend artifacts: 1) initialize the repo with `scripts/init-artifact.sh`, 2) develop by editing the generated code, 3) bundle to a single HTML file with `scripts/bundle-artifact.sh`, 4) display the artifact.

**Stack**: React 18 + TypeScript + Vite + Parcel (bundling) + Tailwind CSS + shadcn/ui.

## Design & Style Guidelines

VERY IMPORTANT: avoid "AI slop" — no excessive centered layouts, no purple gradients, no uniform rounded corners, no Inter font.

## Quick Start

1. `bash scripts/init-artifact.sh <project-name>` — creates React+TS+Vite project with Tailwind, path aliases, 40+ shadcn/ui components.
2. Develop by editing generated files.
3. `bash scripts/bundle-artifact.sh` — produces `bundle.html`, a self-contained artifact with all JS/CSS/deps inlined.
4. Share the bundled HTML.
5. (Optional) Test with Playwright/Puppeteer — test later, after presenting, to avoid latency.

## Reference

- shadcn/ui components: https://ui.shadcn.com/docs/components
