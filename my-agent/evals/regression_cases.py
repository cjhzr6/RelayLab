"""Host-owned, deterministic acceptance of generated test data. Never execute generated code."""
import json
import re

from optimizer import evidence


SPECS = {
    "usage": ("usage(rows) sums the LAST token snapshot per job id. Each input rows is an array of "
              "[job_id string, token count] pairs. If any final count is not a nonnegative plain "
              "integer return null. A boolean is not an integer. Empty rows give zero. "
              "Cover superseded nulls, decreases, bool, negative and multiple jobs."),
    "fresh": ("fresh(rows) yields sorted task IDs whose current revision saw only passes. "
              "Rows are [task,revision,verdict] triples of strings, verdict pass/fail/unknown. "
              "Changing revision resets only that task, even returning to a previous revision. "
              "Cover interleaved tasks, unknown, revision return and a fail followed by pass."),
    "pairs": ("pairs(rows) returns counts [both true,left only,right only,both false,invalid]. "
              "Each row is a pair of booleans or invalid values. Integers, null and strings are "
              "invalid, never coerce them. Cover both mixed orderings with unequal counts, TT, FF, repeats, empty input and invalids."),
}
HINT = {
    "usage": "Check superseded invalid, 7 then 3 on same ID, two valid IDs, final true and negative.",
    "fresh": "Try a at rev1 and b at rev2 passing, also a fail then pass on same rev and 1→2→1.",
    "pairs": "Use unequal left-only and right-only counts, integers as invalid, empty, TT and FF.",
}


def brief(name):
    """Only send a standalone contract, without local code, answers, or test files."""
    return ("Generate compact regression test inputs for a Python function. " + SPECS[name] +
            " Return ONLY a JSON array of 3 to 8 cases. Each case is the rows array itself, "
            "at most 8 rows. No wrapper, outputs, comments or code. Use small values.")


def parse(name, text):
    """Fixed schema and bounded input sizes for safe fixture replay."""
    if len(text) > 6000:
        raise ValueError("oversize")
    text = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.I | re.S)
    cases = json.loads(fence[1] if fence else text)
    if not isinstance(cases, list) or not 3 <= len(cases) <= 8:
        raise ValueError("case count")
    for rows in cases:
        if not isinstance(rows, list) or len(rows) > 8:
            raise ValueError("rows")
        for row in rows:
            if not isinstance(row, list) or len(row) != (3 if name == "fresh" else 2):
                raise ValueError("arity")
            for value in row:
                if not (value is None or type(value) is bool or
                        (type(value) is int and abs(value) < 10000) or
                        (type(value) is str and 0 < len(value) <= 32)):
                    raise ValueError("scalar")
            if name == "usage" and type(row[0]) is not str:
                raise ValueError("job")
            if name == "fresh" and (not all(type(x) is str for x in row)
                                    or row[2] not in ("pass", "fail", "unknown")):
                raise ValueError("state")
    return cases


def oracle(name, rows):
    """Independent slow specification, not derived from product implementation."""
    if name == "usage":
        values = [next(v for k, v in reversed(rows) if k == job) for job in {r[0] for r in rows}]
        return sum(values) if all(type(x) is int and x >= 0 for x in values) else None
    if name == "fresh":
        passed = []
        for key in sorted({r[0] for r in rows}):
            group = [x for x in rows if x[0] == key]
            latest = group[-1][1]
            start = max([i+1 for i, r in enumerate(group) if r[1] != latest]+[0])
            if all(r[2] == "pass" for r in group[start:]):
                passed.append(key)
        return passed
    valid = [(a, b) for a, b in rows if type(a) is type(b) is bool]
    return [valid.count(pair) for pair in [(True, True), (True, False),
                                           (False, True), (False, False)]] + [len(rows)-len(valid)]


def coverage(name, rows):
    """Required regression classes. Keys are defined independently of the candidate."""
    if name == "pairs":
        tt, left, right, ff, _ = oracle(name, rows)
        return (not rows, tt > 0, ff > 0, left > 0, right > 0, left != right, any(
            type(x) is int for pair in rows for x in pair), max(tt, left, right, ff) > 1)
    if name == "usage":
        last = dict(rows)
        ok = oracle(name, rows) is not None
        return (ok and any(v is None for _, v in rows),
                ok and any(type(v) is int and v > last[k] for k, v in rows),
                ok and sum(x > 0 for x in last.values()) >= 2,
                any(type(v) is bool for v in last.values()),
                any(type(v) is int and v < 0 for v in last.values()))
    groups = [[r for r in rows if r[0] == k] for k in set(r[0] for r in rows)]
    return (len({g[-1][1] for g in groups if g[-1][0] in oracle(name, rows)}) >= 2,
            any(g[-1][2] == "unknown" for g in groups),
            any(len(g) >= 3 and g[-3][1] == g[-1][1] != g[-2][1] and g[-3][2] == "fail"
                and g[-1][2] == "pass" for g in groups),
            any(len(g) >= 2 and g[-2][1] == g[-1][1] and g[-2][2] == "fail"
                and g[-1][2] == "pass" for g in groups))


def check(name, text):
    """Tri-state verdict. A disagreement with product code needs an owner, not a model penalty."""
    try:
        cases = parse(name, text)
    except (ValueError, RecursionError):
        return False, "invalid JSON test schema", "Use only nested arrays, 3 to 8 cases."
    flags = [any(v) for v in zip(*(coverage(name, rows) for rows in cases))]
    for rows in cases:
        got = getattr(evidence, name)(iter(rows))
        if name != "usage":
            got = sorted(got) if name == "fresh" else list(got)
        if got != oracle(name, rows):
            return None, "product disagrees with oracle", ""
    return all(flags), f"{len(cases)} cases, coverage {sum(flags)}/{len(flags)}", HINT[name]
