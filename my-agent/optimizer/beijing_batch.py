"""Two paid Beijing configurations. Never discover, read or fall back to school."""
from decimal import Decimal
from uuid import uuid4
import time

from . import wallet, ledger
from .beijing import BASE
from .coverage import eligible, estimate

MODELS = {"Q": "qwen3.8-flash", "D": "deepseek-v4-flash-0731"}


def request(db, key, arm, prompt, send=wallet.post):
    """One text request. Full reservation stays in place if identity/usage is uncertain."""
    model = MODELS[arm]
    if not key or not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= 4096:
        raise ValueError("missing key or invalid brief")
    ident = "bj-"+uuid4().hex
    body = dict(model=model, messages=[dict(role="user", content=prompt)],
                temperature=0, max_tokens=1536, enable_thinking=False)
    if not wallet.hold(db, ident, [dict(provider="beijing", model=model)]):
        raise RuntimeError("reservation unavailable")
    start = time.monotonic()
    response = send((BASE, key), body)
    cost = wallet.bill(model, response)
    if response.get("model") != model or cost is None:
        raise ValueError("unverified receipt")
    if not ledger.settle(db, ident, str(cost), "0"):
        raise ValueError("unsettled receipt")
    choice = response["choices"][0]
    usage = response["usage"]
    answer = choice["message"].get("content") if choice["finish_reason"] == "stop" else ""
    return dict(model=model, seconds=round(time.monotonic()-start, 4), cash=str(cost),
                tokens=usage["total_tokens"], inputs=usage["prompt_tokens"],
                outputs=usage["completion_tokens"], finish=choice["finish_reason"],
                reasoning=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                answer=answer if isinstance(answer, str) else "")


def score(samples, family):
    """Estimate benefit net of latency and peak price, based on observed arms only."""
    prob, delay = estimate(samples, family)
    price = sum(float(r["cash"]) for r in samples)/max(1, len(samples))
    return prob - .01*delay - 10*price


def schedule(cal, families, observe, *, online=True, first=None, cap=3, priority=True):
    """Select first attempts and then allocate scarce retries. No hidden labels."""
    if not cal["Q"] or len(cal["Q"]) != len(cal["D"]):
        raise ValueError("paired evidence required")
    for x, y in zip(cal["Q"], cal["D"]):
        if (x["prompt"], x["family"]) != (y["prompt"], y["family"]):
            raise ValueError("unpaired calibration")
    history = {k: list(cal[k]) for k in MODELS}
    trace, pending = [], []
    for i, family in enumerate(families):
        a = first or max(MODELS, key=lambda k: score(history[k], family))
        b = "D" if a == "Q" else "Q"
        r = observe(i, a)
        trace.append(a)
        if online:
            history[a].append(dict(r, family=family))
        if not eligible(r) or r["gate"]:
            continue
        trials = [y for x, y in zip(cal[a], cal[b]) if eligible(x) and not x["gate"]]
        value = score(trials, family) if trials else score(history[b], family)
        pending.append((-value if priority else 0, i, b))
    for _, i, b in sorted(pending)[:cap]:
        observe(i, b)
        trace[i] += b
    return trace


def verified_batch(cal, jobs, invoke, *, cap=2, max_calls=None):
    """Use local handlers first. Only approved briefs reach a trusted paid client.

    jobs are (family, brief, local_handler_or_None, independent_check).
    Uncertain answers or checks fail closed. Never forward generated text.
    """
    from .batch_tools import extract
    if type(cap) is not int or not 0 <= cap <= len(jobs):
        raise ValueError("bad retry budget")
    remote, accepted, paths = [], {}, [[] for _ in jobs]
    for i, (family, brief, local, check) in enumerate(jobs):
        if not callable(check):
            continue
        if local is not None:
            paths[i].append("local")
            answer = local()
            if check(answer) is True:
                accepted[i] = answer
        elif isinstance(brief, str) and brief.strip():
            remote.append(i)

    def observe(j, arm):
        idx = remote[j]
        family, brief, _, check = jobs[idx]
        paths[idx].append(arm)
        row = invoke(idx, arm, brief)
        if row["model"] != MODELS[arm]:
            raise ValueError("unexpected response")
        answer = extract(row["answer"], family)
        ok = check(answer) if eligible(row) and answer else None
        if ok is True:
            accepted[idx] = answer
        return dict(gate=ok is True, family=family, seconds=row["seconds"], cash=row["cash"],
                    finish=row["finish"] if type(ok) is bool else "unknown")

    if remote and max_calls is not None:
        from .call_budget import plan
        routes = plan(cal, [jobs[i][0] for i in remote], max_calls, cap)["routes"]
        for j, route in enumerate(routes):
            for arm in route:
                row = observe(j, arm)
                if row["gate"] or not eligible(row):
                    break
    elif remote:
        schedule(cal, [jobs[i][0] for i in remote], observe, cap=cap)
    return dict(trace=paths, host=[i for i in range(len(jobs)) if i not in accepted]), accepted
