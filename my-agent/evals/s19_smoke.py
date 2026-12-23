"""Manual campus-only adapter check. No repository text, paid route or GPT invocation."""
from .s19_value import Router, ROOT
from relay_policy import dispatch
from optimizer import personal as p
from .sql_tasks import evaluate, fixtures, RULES
import json
import re
import sys


def smoke(send):
    """Two fresh synthetic queries, plus one host-only item."""
    jobs = {"peak": RULES+"\nReturn one row with maximum paid cents or zero if there are none.",
            "refund": RULES+"\nReturn one row with number of distinct users who have any refund."}
    receipts = []

    def client(msg):
        response = send(dict(model="deepseek-v4-flash", temperature=0, max_tokens=512,
                             messages=[dict(role="user", content=msg)]))
        receipts.append(response["usage"]["total_tokens"])
        row = response["choices"][0]
        if row["finish_reason"] == "stop":
            return row["message"]["content"]

    def verify(key, raw):
        sql = re.sub(r"^`{3}(?:sql)?\s*|`{3}$", "", raw.strip(), flags=re.I).strip()
        for data in sum(fixtures(), []):
            expected = (max((c for _, _, _, c, s in data["orders"] if s == "paid"), default=0)
                        if key == "peak" else len({u for _, u, _, _, s in data["orders"] if s == "refund"}))
            if evaluate(sql, data) != [(expected,)]:
                return False
        return True

    cal = json.loads((ROOT / "docs/s18-results.json").read_text(encoding="utf8"))["rows"]["D"][:8]
    spec = dict(setup=8, calls=2, budget=0, cash_weight=1, time_weight=.02,
                models=dict(campus=dict(seconds=3, cap=0, cash=0,
                                        stats=dict(sql=dict(first=[sum(r["ok"] for r in cal), 8])))),
                tasks=[dict(id=k, verified=k in jobs, allow=["campus"] if k in jobs else [],
                            host=2, family="sql") for k in [*jobs, "private"]])
    report, _ = dispatch(spec, jobs, {"campus": client},
                         {k: (lambda text, key=k: verify(key, text)) for k in jobs})
    return dict(report, tokens=receipts)


if __name__ == "__main__" and sys.argv[1:] == ["--campus"]:
    school = p.providers()["school"]
    print(json.dumps(smoke(lambda data: p.api(school, data)), indent=2))
