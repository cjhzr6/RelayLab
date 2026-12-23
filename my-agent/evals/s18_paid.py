"""Optional S18 paid arm. No recovery or retry on missing usage."""
from getpass import getpass
import json
import os
import time
from uuid import uuid4

from optimizer import personal as p, wallet
from .s18_cases import TASKS
from .s18_collect import OUT, path


def run():
    """Reserve a worst-case amount before each sequential call."""
    db = p.HOME / "budget.sqlite"
    model = "qwen3.8-flash"
    key = os.getenv("RELAY_BEIJING_KEY") or getpass("Key (hidden): ")
    OUT.mkdir(parents=True, exist_ok=True)
    for i, msg in enumerate(TASKS):
        file = path("test", "Q", i)
        digest = p.digest(msg.encode())
        if file.exists():
            prior = json.loads(file.read_text(encoding="utf8"))
            if prior["prompt"] != digest or prior["cash"] is None:
                raise ValueError("unsettled or changed")
            continue
        ident = "s18-"+uuid4().hex
        if not wallet.hold(db, ident, [dict(provider="beijing", model=model)]):
            raise RuntimeError("budget")
        row = dict(model=model, answer="", finish="unknown", prompt=digest, tokens=None,
                   cash=None, seconds=0)
        with file.open("x", encoding="utf8") as f:
            json.dump(row, f)
        start = time.monotonic()
        try:
            data = wallet.post((p.BEIJING, key), dict(model=model, temperature=0, max_tokens=2048,
                                enable_thinking=False, messages=[dict(role="user", content=msg)]))
            price = wallet.bill(model, data)
            if price is None or not p.ledger.settle(db, ident, str(price), "0"):
                raise ValueError("unsettled")
            row["cash"] = str(price)
            row["tokens"] = data["usage"]["total_tokens"]
            choice = data["choices"][0]
            row["finish"] = choice["finish_reason"]
            if row["finish"] == "stop":
                row["answer"] = choice["message"].get("content") or ""
        except Exception as exc:
            row["finish"] = type(exc).__name__
        row["seconds"] = round(time.monotonic()-start, 2)
        file.write_text(json.dumps(row), encoding="utf8")
        print(i, row["seconds"], row["cash"], flush=True)
        if row["cash"] is None:
            raise RuntimeError("unsettled")


if __name__ == "__main__":
    run()
