"""Opt-in calibration on synthetic config changes. No repo data or generated code sent."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from .execution import Check, Receipt, execute
from .router import plan

ENDPOINT = "https://newapi.sufe.edu.cn/v1/chat/completions"
MODELS = ("deepseek-v4.1-flash", "qwen3.8-27b", "deepseek-v4-flash")
CASES = {
    "steps": ("Raise MAX_STEPS from 24 by 8.", {"MAX_STEPS": 32}),
    "timeout": ("Add TIMEOUT equal to half a minute in seconds.", {"TIMEOUT": 30}),
    "both": ("Double MAX_STEPS from 24 and set TIMEOUT to 2 minutes in seconds.",
             {"MAX_STEPS": 48, "TIMEOUT": 120}),
}
VERSION = "sufe/config-json-v1"
INSTRUCTION = "Return only a JSON object of changed Python settings with integer values. "
OUTPUT_LIMIT = 160
# Accounting units for the isolated demo are tokens, never currency.
TOKEN_ENVELOPE = 1024


def observe(path, events=()):
    """Store only outcomes and usage, with separate priors for initial and repair steps."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS probes (
            version TEXT, model TEXT, previous TEXT, verdict TEXT, tokens INTEGER)""")
        db.executemany("INSERT INTO probes VALUES (?,?,?,?,?)",
                       [(VERSION, e["model"], e["previous"], e["verdict"], e["tokens"])
                        for e in events])
        rows = db.execute("""SELECT model, previous, count(*), sum(verdict='pass'),
                           sum(verdict='fail'), sum(tokens), count(tokens)
                           FROM probes WHERE version=? GROUP BY model, previous""", (VERSION,))
        return {(model, previous): stats for model, previous, *stats in rows}


def profile(history, mode):
    """Smoothed proxy for token ranking. No probes, trusted tariffs or Plus assumed."""
    def estimate(model, previous):
        n, good, bad, tokens, measured = history.get((model, previous), (0, 0, 0, 0, 0))
        # Initial pseudo-counts 3 pass, 1 repairable failure, 0 unknown.
        # An interrupted call counts toward unavailability, never toward a repair.
        expected = min(TOKEN_ENVELOPE, ((tokens or 0) + 2 * 160) / (measured + 2))
        row = dict(id=model, cash=round(expected, 6), cap=TOKEN_ENVELOPE)
        rate = (good + 3) / (n + 4)
        if previous:
            return dict(row, r=round(rate, 8))
        return dict(row, p=round(rate, 8), f=round((bad + 1) / (n + 4), 8),
                    repairs=[estimate(m, model) for m in MODELS if m != model])

    minimum = {"economy": "0.60", "balanced": "0.80", "quality": "0.90"}
    return dict(mode=mode, cash_limit=2 * TOKEN_ENVELOPE, min_success=minimum[mode],
                models=[estimate(m, "") for m in MODELS])


def request(key, model, prompt, *, limit=OUTPUT_LIMIT):
    """Send an explicit brief only. Never retry, redirect or fall back to paid APIs."""
    if model not in MODELS or not key or not 1 <= limit <= 4096:
        raise ValueError("unsupported provider or missing key")
    response = requests.post(
        ENDPOINT, headers={"Authorization": "Bearer " + key},
        json={"model": model, "messages": [{"role": "user", "content": prompt}],
              "max_tokens": limit, "temperature": 0},
        timeout=(5, 90 if limit > OUTPUT_LIMIT else 45), allow_redirects=False,
    )
    if response.status_code != 200:
        raise RuntimeError("school service unavailable")
    return response.json()


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate field")
    return dict(pairs)


def _judge(choice, expected, path):
    if choice.get("finish_reason") != "stop":
        return Check("unverified", "incomplete")
    content = choice["message"]["content"]
    if not isinstance(content, str):
        return Check("unverified", "missing message")
    try:
        patch = json.loads(content, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return Check("fail", "invalid JSON")
    if not isinstance(patch, dict) or set(patch) != set(expected):
        return Check("fail", "unexpected keys")
    if any(type(v) is not int or not 1 <= v <= 999 for v in patch.values()):
        return Check("fail", "expected bounded integers")
    # Apply data only, in a temporary directory. Never import the generated file.
    path.write_text("".join(f"{k} = {v}\n" for k, v in sorted(patch.items())), encoding="utf8")
    actual = path.read_text(encoding="utf8")
    target = "".join(f"{k} = {v}\n" for k, v in sorted(expected.items()))
    if actual != target:
        return Check("fail", "incorrect value")
    return Check("pass", "verified config fragment")


def run_case(path, case, mode, send=None):
    """Plan offline if send is None. Otherwise execute at most two physical requests."""
    task, expected = CASES[case]
    history = observe(path)
    spec = profile(history, mode)
    route = plan(spec)["selected"]
    summary = dict(case=case, mode=mode, cash_yuan=None, history_size=sum(v[0] for v in history.values()),
                   first=route and route["first"], repair=route and route["repair"],
                   estimated_tokens=route and route["cash"], estimated_pass=route and route["success"])
    if send is None or not route:
        return dict(summary, attempts=[], verdict="unverified",
                    reason="offline preview" if route else "no feasible plan")
    events = []
    prompt = INSTRUCTION + task
    with TemporaryDirectory() as tmp:
        def worker(model, feedback, *_):
            event = dict(model=model, previous=events[0]["model"] if events else "",
                         tokens=None, verdict="unverified")
            events.append(event)
            started = time.monotonic()
            try:
                query = prompt if not feedback else prompt + " Previous check failed: " + feedback
                payload = send(model, query)
                tokens = (payload.get("usage") or {}).get("total_tokens")
                if type(tokens) is not int or tokens <= 0:
                    return Receipt(None, None)
                event["tokens"] = tokens
                event["choice"] = payload["choices"][0]
                return Receipt(str(tokens), "0")
            finally:
                event["seconds"] = round(time.monotonic() - started, 3)

        def check():
            return _judge(events[-1]["choice"], expected, Path(tmp) / "patch.txt")

        # Reuse reservation arithmetic, in a private token-only window for this one task.
        result = execute(spec, Path(tmp) / "tokens.db", "case", worker, check)
    for event, attempt in zip(events, result["attempts"]):
        event.pop("choice", None)
        event["verdict"] = attempt["verdict"]
    observe(path, events)
    total = sum(e["tokens"] for e in events) if all(e["tokens"] for e in events) else None
    return dict(summary, attempts=events, tokens=total, verdict=result["verdict"],
                reason=result["reason"], verified_changes=expected if result["verdict"] == "pass" else None)
