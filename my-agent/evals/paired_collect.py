"""Explicit live collection. Freeze every response before scoring holdouts."""
import argparse
import getpass
import json
import os
import time
from uuid import uuid4

from optimizer import personal as p, wallet
from .paired_cases import TASKS, check
from .paired_host import OUT

MODELS = {"D": "deepseek-v4-flash", "Q": "qwen3.8-flash"}
DB = p.HOME / "budget.sqlite"


def read(name):
    """Read one private receipt."""
    return json.loads(location(name).read_text(encoding="utf8"))


def location(name):
    """S17b paid receipts must never come from the interrupted default run."""
    return OUT / (("fast-" if name[3:4] == "Q" else "") + name + ".json")


def collect(arm, stage, hints_hash):
    """Record one call per unique prompt. Never retry unknown billing."""
    paid = arm == "Q"
    hints = read("hint")["answers"]
    if hints_hash != p.digest(json.dumps(hints, sort_keys=True).encode()):
        raise ValueError("review hints before transfer")
    source = ((p.BEIJING, os.getenv("RELAY_BEIJING_KEY") or getpass.getpass("Beijing key (hidden): "))
              if paid else p.providers()["school"])
    model = MODELS[arm]
    for i, task in enumerate(TASKS):
        for guided in (i % 2, 1-i % 2):
            key = f"{i}-{guided}"
            reasons = [""]
            if stage in ("repair", "self"):
                rows = [read(key+a) for a in ([arm] if stage == "self" else MODELS)]
                reasons = sorted({r["public"] for r in rows if r["public"] not in ("pass", "missing")})
            for reason in reasons:
                name = key + arm + reason
                path = location(name)
                if path.exists():
                    if paid and read(name).get("cash") is None:
                        raise RuntimeError("unsettled")
                    continue
                msg = task + ("\nStrategy: "+hints[str(i)] if guided else "")
                if reason:
                    msg += "\nPrevious attempt failed: " + reason + ". Solve again from scratch."
                job = "s17-" + uuid4().hex
                if paid and not wallet.hold(DB, job, [dict(provider="beijing", model=model)]):
                    raise RuntimeError("budget")
                row = dict(prompt=p.digest(msg.encode()), public="missing", answer="", tokens=None,
                           cash=None if paid else "0", model=model)
                with path.open("x", encoding="utf8") as file:
                    json.dump(row, file)
                start = time.monotonic()
                try:
                    payload = dict(model=model, max_tokens=2048, temperature=0,
                                   messages=[dict(role="user", content=msg)])
                    if paid:
                        payload["enable_thinking"] = False
                    response = (wallet.post if paid else p.api)(source, payload)
                    if paid:
                        price = wallet.bill(model, response)
                        if price is None or not p.ledger.settle(DB, job, str(price), "0"):
                            raise ValueError("unsettled")
                        row["cash"] = str(price)
                    row["tokens"] = response["usage"]["total_tokens"]
                    choice = response["choices"][0]
                    row["finish"] = choice["finish_reason"]
                    if choice["finish_reason"] == "stop" and choice["message"].get("content"):
                        row["answer"] = choice["message"]["content"]
                        row["public"] = check(i, row["answer"])
                except Exception as e:
                    row["error"] = type(e).__name__
                row["seconds"] = round(time.monotonic()-start, 2)
                path.write_text(json.dumps(row), encoding="utf8")
                print(name, row["tokens"], row["seconds"], row.get("error", ""), flush=True)
                if paid and row["cash"] is None:
                    raise RuntimeError("unsettled")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("arm", choices=MODELS)
    parser.add_argument("stage", choices=["first", "self", "repair"])
    parser.add_argument("--reviewed-hints", required=True)
    args = parser.parse_args()
    collect(args.arm, args.stage, args.reviewed_hints)
