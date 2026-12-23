"""Local typed tools plus opt-in, verified Beijing calls. GPT handoff stays local."""
import argparse
from decimal import Decimal
from getpass import getpass
import json
from itertools import combinations
import os
from pathlib import Path
import sys

from . import personal as p, wallet
from .batch_tools import ci_plan, reconcile
from .beijing_batch import MODELS, request, verified_batch
from .call_budget import plan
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


def verify_local(item, raw):
    """Recheck trusted typed inputs independently of the producer."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return False
    if item["type"] == "billing":
        seen, invalid, total = set(), [], 0
        for key, amount in reversed(item["rows"]):
            if key in seen:
                continue
            seen.add(key)
            if type(amount) is int and amount >= 0:
                total += amount
            else:
                invalid.append(key)
        return (isinstance(value, list) and len(value) == 2 and type(value[0]) is int
                and value == [total, sorted(invalid)])
    if item["type"] != "planning":
        return False
    checks = item["checks"]
    if (len(checks) > 18 or not isinstance(value, list)
            or any(type(i) is not int for i in value)):
        return False
    # Independent subset enumeration checks feasibility, optimum and both tie breaks.
    best = (0, 0, ())
    for size in range(1, len(checks) + 1):
        for ids in combinations(range(len(checks)), size):
            cost = sum(checks[i][0] for i in ids)
            if cost > item["seconds"] or any(
                    checks[i][2] != -1 and checks[i][2] not in ids for i in ids):
                continue
            best = min(best, (-sum(checks[i][1] for i in ids), cost, ids))
    return tuple(value) == best[2]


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
        jobs.append((kind, "", lambda s=output: s, lambda s, src=item: verify_local(src, s)))
    return jobs


def main():
    """Previews do not contact any provider. A live ID cannot be spent twice."""
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--checker", type=Path, help="trusted local verifier for sql/testing")
    parser.add_argument("--live-id", help="unique explicit approval to spend on Beijing")
    parser.add_argument("--retries", type=int, default=0, choices=range(4))
    parser.add_argument("--max-calls", type=int, choices=range(25),
                        help="plan the whole batch under a hard API call limit, including retries")
    args = parser.parse_args()
    data = json.loads(args.file.read_text(encoding="utf-8-sig"))
    jobs = prepare(data, checker(args.checker) if args.checker else None)
    remote = [i for i, (_, _, f, check) in enumerate(jobs) if check and not f]
    cap = min(len(remote),args.retries)
    allocation = None
    maximum = len(remote) + cap
    selected = remote
    if args.max_calls is not None and remote:
        cal = calibration()
        allocation = plan(cal, [jobs[i][0] for i in remote], args.max_calls, cap)
        allocation["indices"] = remote
        selected = [i for i, route in zip(remote, allocation["routes"]) if route]
        maximum = allocation["max_calls"]
    if not args.live_id or not selected:
        local = {}
        for i, (_, _, produce, check) in enumerate(jobs):
            if produce:
                output = produce()
                if check(output) is True:
                    local[i] = output
        host = [i for i in range(len(jobs)) if i not in local and i not in selected]
        print(json.dumps(dict(local_results=local, remote_ids=selected, host=host, calls=0,
                              max_paid_calls=maximum, allocation=allocation)))
        return
    pool = p.fallback().get("shortlist", [])
    if not set(MODELS.values()) <= set(pool):
        parser.error("Beijing account catalog required")
    if allocation is None:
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
        if len(calls) >= maximum:
            raise RuntimeError("call limit reached")
        r = request(db, key, arm, brief)
        receipt = {k:v for k,v in r.items() if k != "answer"}
        receipt.update(index=i, sha=p.digest(r["answer"].encode()))
        p.save(directory/f"{i}-{arm}.json",receipt)
        calls.append(receipt)
        return r

    try:
        trace, results = verified_batch(cal, jobs, invoke, cap=cap, max_calls=args.max_calls)
    except Exception:
        parser.error("stopped, no automatic retry. Inspect receipts and remaining reservations")
    local = {i: v for i, v in results.items() if jobs[i][2]}
    summary = dict(trace, allocation=allocation, local_results=local,
                   verified={i:v for i,v in results.items() if i in remote},
                   calls=len(calls), estimated_cny=str(sum(Decimal(r["cash"]) for r in calls)),
                   remaining_cny=str(wallet.balance(db)), directory=str(directory))
    p.save(directory/"summary.json",summary)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
