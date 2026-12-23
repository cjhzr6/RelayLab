---
name: webapp-testing
description: Toolkit for interacting with and testing local web applications using Playwright. Supports verifying frontend functionality, debugging UI behavior, capturing browser screenshots, and viewing browser logs.
license: Complete terms in LICENSE.txt
---

# Web Application Testing

To test local web applications, write native Python Playwright scripts.

**Helper scripts** (`scripts/with_server.py` manages server lifecycle). Always run scripts with `--help` first; treat them as black boxes rather than reading their source (they can be large).

## Decision Tree

```
User task → Is it static HTML?
 ├─ Yes → Read HTML directly to identify selectors → write Playwright script
 └─ No (dynamic) → Is the server already running?
    ├─ No → use scripts/with_server.py + write simplified Playwright script
    └─ Yes → Reconnaissance-then-action:
       1. Navigate + wait for networkidle
       2. Screenshot or inspect DOM
       3. Identify selectors from rendered state
       4. Execute actions with discovered selectors
```

## Playwright pattern

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto('http://localhost:5173')
    page.wait_for_load_state('networkidle')  # CRITICAL for dynamic apps
    # ... automation logic
    browser.close()
```

## Reconnaissance-Then-Action

1. Inspect rendered DOM (`page.screenshot`, `page.content()`, `page.locator('button').all()`).
2. Identify selectors.
3. Execute actions.

## Common Pitfall

❌ Inspect DOM before `networkidle` on dynamic apps.
✅ Wait for `page.wait_for_load_state('networkidle')` first.

## Best Practices

- Use bundled scripts as black boxes (`--help` first).
- Use `sync_playwright()`, always close the browser.
- Use descriptive selectors (`text=`, `role=`, CSS, IDs).
- Add appropriate waits (`wait_for_selector`, `wait_for_timeout`).
