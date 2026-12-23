---
name: mcp-builder
description: Guide for creating high-quality MCP (Model Context Protocol) servers that enable LLMs to interact with external services through well-designed tools. Use when building MCP servers, in Python (FastMCP) or Node/TypeScript (MCP SDK).
license: Complete terms in LICENSE.txt
---

# MCP Server Development Guide

Create MCP servers that enable LLMs to interact with external services through well-designed tools. Quality is measured by how well it enables LLMs to accomplish real-world tasks.

## High-Level Workflow (four phases)

### Phase 1: Research and Planning

**API Coverage vs. Workflow Tools:** balance comprehensive API coverage with specialized workflow tools. When uncertain, prioritize comprehensive API coverage.

**Tool Naming:** clear, descriptive, consistent prefixes (`github_create_issue`, `github_list_repos`), action-oriented.

**Context Management:** concise descriptions, filter/paginate results, return focused data.

**Actionable Error Messages:** guide agents toward solutions with specific suggestions.

**Study the MCP spec:** start at `https://modelcontextprotocol.io/sitemap.xml`, fetch pages with `.md` suffix.

**Recommended stack:** TypeScript (SDK quality + model generation quality), streamable HTTP for remote / stdio for local. Python FastMCP also fine.

### Phase 2: Implementation

- Input schema: Zod (TS) or Pydantic (Python), with constraints + examples.
- Output schema: define `outputSchema` / `structuredContent` where possible.
- Tool description: concise summary + parameter descriptions + return type.
- Annotations: `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`.

### Phase 3: Review and Test

- No duplicated code, consistent error handling, full types, clear descriptions.
- TypeScript: `npm run build` + `npx @modelcontextprotocol/inspector`. Python: `python -m py_compile` + MCP Inspector.

### Phase 4: Create Evaluations

Create 10 evaluation questions (independent, read-only, complex, realistic, verifiable, stable). Output as XML `<qa_pair><question>…</question><answer>…</answer></qa_pair>`.

## Reference Files

Load as needed: MCP best practices, SDK docs (Python/TypeScript), language guides, evaluation guide.
