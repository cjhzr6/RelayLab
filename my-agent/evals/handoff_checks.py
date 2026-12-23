"""Host checks for manually reviewed Python functions. No generated source loading here."""
from itertools import product
from math import isclose

CASES = {
    "pairs": [
        ([(True, False), (False, False)], (0, 1, 0, 1, 0)),
        ([], (0, 0, 0, 0, 0)),
        (list(product((False, True, 0, 1, None), repeat=2)), (1, 1, 1, 1, 21)),
        ([(False, True)] * 3 + [(True, False)], (0, 1, 3, 0, 0))],
    "usage": [
        ([("a", 2), ("b", 4)], 6), ([], 0),
        ([("a", None), ("b", 0), ("a", 5)], 5),
        ([("a", 7), ("a", 3)], 3),
        *[([("a", 1), ("a", x)], None) for x in (None, True, -1, "1", 1.0)]],
    "fresh": [
        ([("a", "1", "pass")], {"a"}), ([], set()),
        ([("a", "b", "pass"), ("a", "a", "fail")], set()),
        ([("a", "1", "fail"), ("b", "1", "pass"), ("a", "1", "pass")], {"b"}),
        ([("a", "1", "unknown"), ("a", "2", "fail"), ("a", "1", "pass")], {"a"}),
        ([("b", "2", "pass"), ("b", "2", "?")], set()),
        ([("a", "1", "pass"), ("b", "2", "pass")], {"a", "b"})],
    "interval": [
        ((5, 10), (0.2365895936154873, 0.7634104063845127)),
        ((0, 0), None), ((0, 4), (0, 3.8416 / 7.8416)),
        ((4, 4), (4 / 7.8416, 1)),
        ((1, 4), (0.045586062644636216, 0.6993639475573634)),
        *[(pair, ValueError) for pair in [(True, 1), (0, False), (0, 1.0), (-1, 1), (2, 1)]]],
}


def check(name, fn):
    """Return failed indices. Index zero is the smoke check."""
    failures = []
    for i, (args, expected) in enumerate(CASES[name]):
        try:
            actual = fn(*args) if name == "interval" else fn(iter(args))
            ok = type(actual) is type(expected) and actual == expected
            if name == "interval" and isinstance(expected, tuple):
                ok = (type(actual) is tuple and len(actual) == 2 and
                      all(x == y if y in (0, 1) else isclose(x, y, rel_tol=1e-9)
                          for x, y in zip(actual, expected)))
        except ValueError:
            ok = expected is ValueError
        except Exception:
            ok = False
        if not ok:
            failures.append(i)
    return failures
