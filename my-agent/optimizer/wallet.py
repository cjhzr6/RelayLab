"""One persistent school-independent cash window for Beijing text requests."""
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import requests

from . import ledger
from .beijing import BASE
from .portfolio import PAID, tariff

LIMIT = Decimal("20")


def balance(db):
    """Unknown receipts stay reserved, including crashes and timeouts."""
    if not Path(db).exists():
        return LIMIT
    with closing(sqlite3.connect(db)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='limits'").fetchone():
            return LIMIT
        if conn.execute("SELECT 1 FROM incidents").fetchone():
            return Decimal(0)
        return ledger._remaining(conn)[0]


def hold(db, job, steps):
    """Atomically reserve the combined full-context input and output price bound."""
    if not steps or len(steps) > 2 or any(s["provider"] != "beijing" or
                                          s["model"] not in PAID for s in steps):
        raise ValueError("unpriced route")
    cap = sum(tariff(s["model"], 10**6, 10**6) for s in steps)
    spec = dict(cash_limit=str(LIMIT), mode="economy",
                models=[dict(id="bundle", cash=str(cap), cap=str(cap), p=1, f=0)])
    return bool(ledger.reserve(db, job, spec)["selected"])


def bill(model, response):
    """Conservative estimate using full, uncached, peak prices or unknown."""
    info = response.get("usage") or {}
    i, o = info.get("prompt_tokens"), info.get("completion_tokens")
    if (model not in PAID or any(type(n) is not int or n < 0 for n in (i, o))
            or info.get("total_tokens") != i + o or max(i, o) > 10**6):
        return None
    return tariff(model, i, o)


def post(source, payload):
    """Only pinned text endpoint, no fallback, proxies supplied by callers or redirects."""
    url, key = source
    if url != BASE or payload["model"] not in PAID or not key or any(
            not (ch.isascii() and (ch.isalnum() or ch in "._-")) for ch in key):
        raise ValueError("invalid paid configuration")
    url += "/chat/completions"
    if sys.platform != "win32":
        response = requests.post(url, headers={"Authorization": "Bearer " + key},
                                 json=payload, timeout=(5, 75), allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("paid provider unavailable")
        return response.json()
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    # Keep both the credential and brief off the process command line.
    body = json.dumps(json.dumps(payload, ensure_ascii=True))
    config = 'header = "Authorization: Bearer ' + key + '"\n'
    config += 'header = "Content-Type: application/json"\ndata = ' + body + '\n'
    result = subprocess.run([str(curl), "-q", "-fsS", "--max-time", "75", "-K", "-", url],
                            input=config.encode(), capture_output=True, timeout=80)
    if result.returncode:
        raise ValueError("paid provider unavailable")
    return json.loads(result.stdout)
