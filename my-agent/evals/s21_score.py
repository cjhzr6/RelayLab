"""Report locked S21b results separately from sensitivity checks."""
import json
from decimal import Decimal
from unittest.mock import patch

from . import s21_followup as b
from . import s21 as a


def evaluate(alt=False):
    """Recompute without mixing host subsets."""
    rows = {}
    inputs = b.jobs()
    for i, (_, brief, local, check) in enumerate(inputs):
        for arm in (["local"] if local else b.MODELS):
            r = (dict(answer=local(), seconds=0, tokens=0, cash="0", finish="stop")
                 if local else b.read(b.OUT / f"{i}-{arm}.json"))
            if not local and (r["model"] != b.MODELS[arm] or r["prompt"] != b.p.digest(brief.encode())):
                raise ValueError("mismatch")
            text = r.pop("answer")
            passed = (local is not None or a.eligible(r)) and check(text)
            rows[f"{i}-{arm}"] = dict(r, gate=passed, sha=b.p.digest(text.encode()),
                                     ok=passed and b.check(i, text, True))

    report, _ = b.verified_batch(b.calibration(), inputs, lambda i, arm, _: b.read(b.OUT/f"{i}-{arm}.json"))
    if not alt and report != b.read(b.OUT/"locked.json"):
        raise ValueError("stale")
    paths = {"online": report["trace"]}
    for arm in b.MODELS:
        for cap in (0,2):
            left = cap
            trace = []
            for i, (_, _, local, _) in enumerate(inputs):
                step = ["local"] if local else [arm]
                if not local and left and not rows[f"{i}-{arm}"]["gate"] and a.eligible(rows[f"{i}-{arm}"]):
                    step.append("D" if arm == "Q" else "Q")
                    left -= 1
                trace.append(step)
            paths[arm+str(cap)] = trace
    policies = {}
    for key, trace in paths.items():
        used = [rows[f"{i}-{m}"] for i, step in enumerate(trace) for m in step if m != "local"]
        final = [rows[f"{i}-{step[-1]}"] for i, step in enumerate(trace)]
        policies[key] = dict(trace=trace, calls=len(used), tokens=sum(r["tokens"] for r in used),
                             seconds=round(sum(r["seconds"] for r in used),3),
                             cash=str(sum(Decimal(r["cash"]) for r in used)),
                             host=[i for i,r in enumerate(final) if not r["gate"]],
                             wins=[i for i,r in enumerate(final) if r["ok"]],
                             false_pass=[i for i,r in enumerate(final) if r["gate"] and not r["ok"]])
    return dict(rows=rows, policies=policies)


def summary():
    """Score actual GPT batches and recheck original SQL overflow counterexamples."""
    data = evaluate()
    for role, ids in [("direct", list(range(12))), ("rescue", data["policies"]["online"]["host"])]:
        r = b.read(b.OUT/(role+".json"))
        ans = r.pop("answers")
        if sorted(map(int, ans)) != ids:
            raise ValueError("wrong batch")
        data[role] = dict(r, wins=[i for i in ids if all(b.check(i, ans[str(i)], h) for h in (False, True))])
    allow = b.sql.allow
    def allow_cte(action, table, column, db, trigger):
        if action == b.sql.sqlite3.SQLITE_READ and db is None and column == "":
            return b.sql.sqlite3.SQLITE_OK
        return allow(action, table, column, db, trigger)
    with patch.object(b.sql, "allow", allow_cte):
        data["cte_sensitivity"] = evaluate(True)["policies"]
    data["overflow"] = {}
    for i, result in [(0, 1), (4, 2**62)]:
        cases = [([(1, "a", 2**62), (2, "a", 2**62)], result)]
        data["overflow"][str(i)] = {arm: b.sql.valid(text, cases, strict=True) for arm, text in [
            ("Q", a.read(a.OUT/f"test-{i}-Q.json")["answer"]),
            ("direct", a.read(a.OUT/"direct.json")["answers"][str(i)])]}
    return data


if __name__ == "__main__":
    print(json.dumps(summary(), indent=2))
