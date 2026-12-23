"""Offline replay. Never issue model requests and never print generated SQL."""
import argparse
import json
from pathlib import Path

from .sql_tasks import ORDER, fixtures, judge
from .sql_compare import FIXED, SECOND, compare


def arms_for(rows):
    return ("fixed", "auto", "v4") if any(r["arm"] == "v4" for r in rows) else ("fixed", "auto")


def audit(rows):
    """Replay all released answers and validate pairing / logical accounting."""
    public, hidden = fixtures()
    arms = arms_for(rows)
    if [(r["task"], r["arm"]) for r in rows] != [(t, a) for t in ORDER for a in arms]:
        raise ValueError("incomplete or duplicate pairs")
    records = iter(a for r in rows for a in r["attempts"] if not a["shared"])

    def replay(model, prompt):
        a = next(records)
        if a["model"] != model:
            raise ValueError("model decision mismatch")
        return {k: a[k] for k in ("sql", "seconds", "tokens", "finish")}

    from io import StringIO
    from contextlib import redirect_stdout
    with redirect_stdout(StringIO()):
        if compare(replay, StringIO(), secondary="v4" in arms) != rows or next(records, None) is not None:
            raise ValueError("inconsistent replay")
    for r in rows:
        if r["released"] and r["correct"] != (judge(r["task"], r["attempts"][-1]["sql"], public+hidden) == "pass"):
            raise ValueError("oracle drift")


def metrics(group):
    correct = sum(r["correct"] for r in group)
    tokens = sum(r["tokens"] for r in group)
    attempts = [a for r in group for a in r["attempts"]]
    return dict(n=len(group), correct=correct, tokens=tokens,
                per_correct=round(tokens / correct, 2) if correct else None,
                seconds=round(sum(r["seconds"] for r in group), 3),
                false_release=sum(r["released"] and not r["correct"] for r in group),
                calls=len(attempts), truncated=sum(a["finish"] == "length" for a in attempts))


def summarize(rows):
    audit(rows)
    physical = [a for r in rows for a in r["attempts"] if not a["shared"]]
    details = []
    arms = arms_for(rows)
    for task in ORDER:
        def describe(row):
            return {"models": [x["model"] for x in row["attempts"]],
                    "checks": [x["public"] for x in row["attempts"]],
                    **{k: row[k] for k in ("tokens", "seconds", "correct", "released")}}
        details.append({"task": task, **{r["arm"]: describe(r) for r in rows if r["task"] == task}})
    return {"baseline": FIXED, "secondary": SECOND if "v4" in arms else None,
            "physical_calls": len(physical),
            "physical_tokens": sum(a["tokens"] for a in physical),
            "results": {arm: {level: metrics([r for r in rows if r["arm"] == arm and
                        (level == "all" or r["task"].startswith(level))])
                        for level in ("E", "M", "H", "all")} for arm in arms},
            "tasks": details}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("path", type=Path)
    cli.add_argument("--save", type=Path)
    args = cli.parse_args()
    report = summarize([json.loads(line) for line in args.path.read_text(encoding="utf8").splitlines()])
    if args.save:
        with args.save.open("x", encoding="utf8") as out:
            json.dump(report, out, indent=2)
            out.write("\n")
    print(json.dumps(report["results"], indent=2))
