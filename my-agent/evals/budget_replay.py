"""Frozen S21b replay. Select without test labels, then score using recorded answers."""
from decimal import Decimal
import json
from pathlib import Path

from optimizer.beijing_jobs import calibration
from optimizer.call_budget import plan
from optimizer.coverage import eligible
from optimizer.beijing_batch import MODELS


def replay():
    """Compare budget envelopes with the recorded baselines, without requests."""
    cal = calibration()
    path = Path(__file__).resolve().parents[2] / "docs/s21b-results.json"
    remote = [0, 3, 4, 7, 8, 11]
    families = ["sql", "testing"] * 3
    allocations = {k: plan(cal, families, k, 2) for k in (0, 3, 4, 5, 6, 8)}
    data = json.loads(path.read_text(encoding="utf8"))
    rows = data["rows"]
    for i in remote:
        if (rows[f"{i}-Q"]["prompt"] != rows[f"{i}-D"]["prompt"] or
                any(rows[f"{i}-{a}"]["model"] != m for a, m in MODELS.items())):
            raise ValueError("mismatched replay pair")
    local = [i for i in range(12) if i not in remote and rows[f"{i}-local"]["ok"]]
    def evaluate(routes):
        """Hidden checks are read only after the gate stops each path."""
        wins, used = local.copy(), []
        for i, route in zip(remote, routes):
            for arm in route:
                row = rows[f"{i}-{arm}"]
                used.append(row)
                if not eligible(row):
                    break
                if row["gate"]:
                    if row["ok"]:
                        wins.append(i)
                    break
        return dict(wins=sorted(wins), calls=len(used),
                    cash=str(sum((Decimal(r["cash"]) for r in used), Decimal(0))),
                    seconds=round(sum(r["seconds"] for r in used), 3))
    report = {}
    for k, allocation in allocations.items():
        routes = allocation["routes"]
        report[f"cap-{k}"] = dict(routes=routes, **evaluate(routes))
    for name, policy in data["policies"].items():
        report[name] = evaluate([policy["trace"][i] for i in remote])
        if report[name]["wins"] != policy["wins"]:
            raise ValueError("baseline changed")
    return report


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
