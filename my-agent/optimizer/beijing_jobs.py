"""Local typed tools plus opt-in, verified Beijing calls. GPT handoff stays local."""
import argparse
from decimal import Decimal
from getpass import getpass
import json
import os
from pathlib import Path
import sys

from . import personal as p, wallet
from .batch_tools import ci_plan, reconcile
from .beijing_batch import MODELS, request, verified_batch
from .verified import checker
from evals import regression_cases as rc


def calibration():
    """Use the public S21 signal only. A model change requires recalibration."""
    report = Path(__file__).resolve().parents[2]/"docs/s21-results.json"
    raw = json.loads(report.read_text(encoding="utf8"))
    pairs = {}
    for a, model in MODELS.items():
        records = raw["cal"][a]+raw["rows"][a]
        if any(r["model"] != model for r in records):
            raise ValueError("model mismatch")
        pairs[a] = [{k: r[k] for k in ("prompt","family","finish","seconds","cash","gate")}
                    for r in records if r["family"] in ("sql","testing")]
    return pairs


def prepare(items, custom=None):
    """Only typed handlers use local data. Arbitrary code paths are never read from JSON."""
    if type(items) is not list or not 1 <= len(items) <= 12:
        raise ValueError("expected 1..12 items")
    jobs = []
    for item in items:
        kind = item["type"]
        if kind == "billing":
            output = json.dumps(reconcile(item["rows"]))
        elif kind == "planning":
            output = json.dumps(ci_plan(item["seconds"], item["checks"]))
        elif kind in rc.SPECS:
            jobs.append(("testing", rc.brief(kind), None,
                         lambda text, k=kind: rc.check(k, text)[0]))
            continue
        elif kind in ("sql", "testing") and custom:
            brief = item["brief"]
            if not brief.strip() or len(brief.encode()) > 4096 or p.classify(brief) == "local":
                raise ValueError("brief is not approved for external use")
            jobs.append((kind, brief, None, lambda text: custom(text)[0]))
            continue
        else:
            jobs.append(("host", "", None, None))
            continue
        # Typed computations are local results, not independent model verification.
        jobs.append((kind, "", lambda s=output: s, lambda s, ref=output: s == ref))
    return jobs


def main():
    """Previews do not contact any provider. A live ID cannot be spent twice."""
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--checker", type=Path, help="trusted local verifier for sql/testing")
    parser.add_argument("--live-id", help="unique explicit approval to spend on Beijing")
    parser.add_argument("--retries", type=int, default=0, choices=range(4))
    args = parser.parse_args()
    data = json.loads(args.file.read_text(encoding="utf-8-sig"))
    jobs = prepare(data, checker(args.checker) if args.checker else None)
    local = {i: f() for i, (_, _, f, _) in enumerate(jobs) if f}
    remote = [i for i, (_, _, f, check) in enumerate(jobs) if check and not f]
    host = [i for i, (_, _, _, check) in enumerate(jobs) if not check]
    cap = min(len(remote),args.retries)
    if not args.live_id or not remote:
        print(json.dumps(dict(local_results=local, remote_ids=remote, host=host, calls=0,
                              max_paid_calls=len(remote)+cap)))
        return
    pool = p.fallback().get("shortlist", [])
    if not set(MODELS.values()) <= set(pool):
        parser.error("Beijing account catalog required")
    cal = calibration()
    directory = p.HOME / "beijing-jobs" / p.digest(args.live_id.encode())[:32]
    if directory.exists():
        parser.error("already reserved, inspect local receipts instead of repeating")
    key = os.environ.get("RELAY_BEIJING_KEY")
    if not key and sys.stdin.isatty():
        key = getpass("Beijing key (hidden): ")
    if not key:
        parser.error("set RELAY_BEIJING_KEY locally")
    directory.mkdir(parents=True, exist_ok=False)
    db = p.HOME / "budget.sqlite"
    calls = []

    def invoke(i, arm, brief):
        r = request(db, key, arm, brief)
        receipt = {k:v for k,v in r.items() if k != "answer"}
        receipt.update(index=i, sha=p.digest(r["answer"].encode()))
        p.save(directory/f"{i}-{arm}.json",receipt)
        calls.append(receipt)
        return r

    try:
        trace, results = verified_batch(cal, jobs, invoke, cap=cap)
    except Exception:
        parser.error("stopped, no automatic retry. Inspect receipts and remaining reservations")
    summary = dict(trace, local_results=local, verified={i:v for i,v in results.items() if i in remote},
                   calls=len(calls), estimated_cny=str(sum(Decimal(r["cash"]) for r in calls)),
                   remaining_cny=str(wallet.balance(db)), directory=str(directory))
    p.save(directory/"summary.json",summary)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()

