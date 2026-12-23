"""Sensitivity analysis on fixed S17b receipts. No paid calls or new labels."""
from collections import Counter
from itertools import permutations
import json
from pathlib import Path

from .paired_score import TASKS, p, schedule

DOCS = Path(__file__).resolve().parents[2] / "docs"


def summarize(rows, orders):
    """Vary order only. Count actual wins after freezing every routing trace."""
    wins, paid, first = Counter(), Counter(), Counter()
    for order in orders:
        trace = schedule(rows, "auto", 0, "none", order=order)
        accepted = sum(int(bool(path) and rows[path[0]]["ok"]) for path in trace)
        q_count = sum(bool(path) and path[0].endswith("Q") for path in trace)
        wins[accepted] += 1
        paid[q_count] += 1
        first[order[0], accepted] += 1
    return dict(success_histogram=dict(wins), q_calls_histogram=dict(paid),
                mean_success_by_first={i: round(sum(k*n for (j, k), n in first.items() if j == i)
                    / sum(n for (j, k), n in first.items() if j == i), 4)
                    for i in sorted({j for j, _ in first})})


def run():
    """Compute the ex post ceiling separately. Never feed it into selection."""
    rows = json.loads((DOCS / "s17-results.json").read_text(encoding="utf8"))["receipts"]
    ids = range(len(TASKS))
    ceiling = [i for i in ids if any(rows[f"{i}-0{a}"]["ok"] for a in "DQ")]
    return dict(kinds=[p.classify(t) for t in TASKS], oracle_ids=ceiling,
                **summarize(rows, permutations(ids)))


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
