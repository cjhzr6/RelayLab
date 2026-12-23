"""Post hoc sensitivity check for an unsupported SQLite builtin. Original gate unchanged."""
import json
from unittest.mock import patch

from . import sql_tasks
from .s18 import load, OUT, path, paths, passed, summarize, host


def run():
    """Recheck every SQL answer with native floor permitted, no other changes."""
    data = load(OUT / "actions.json")
    rows = data["rows"]
    authorize = sql_tasks._authorize

    def allow_floor(action, table, column, db, trigger):
        if action == sql_tasks.sql.SQLITE_FUNCTION and column == "floor":
            return sql_tasks.sql.SQLITE_OK
        return authorize(action, table, column, db, trigger)

    changes = []
    with patch.object(sql_tasks, "_authorize", allow_floor):
        for a, arm in rows.items():
            for i, row in enumerate(arm[:8]):
                ans = load(path("test", a, i))["answer"]
                gate = passed(i, ans)
                if gate != row["gate"]:
                    changes.append([a, i, gate])
                row["gate"] = gate
        plans = paths(data["cal"], rows, data["selected"])
        for a, arm in rows.items():
            for i, row in enumerate(arm):
                row["ok"] = row["gate"] and passed(i, load(path("test", a, i))["answer"], True)
        tests = {}
        for k, trace in plans.items():
            result = summarize(rows, trace)
            result["independent"] = [i for i, t in enumerate(trace) if rows[t[-1]][i]["ok"]]
            tests[k] = result
        return dict(changes=changes, plans=tests, direct=host("direct", range(12)))


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
