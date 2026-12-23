"""Project-side implementations must pass both smoke and boundary checks."""
import pytest

from evals.handoff_checks import check
from evals.handoff_tasks import TASKS
from optimizer import evidence


@pytest.mark.parametrize("name", TASKS)
def test_contract(name):
    assert check(name, getattr(evidence, name)) == []


def test_non_plain_meter():
    class Count(int):
        pass

    assert evidence.usage([("a", Count(1))]) is None
    assert evidence.usage([("a", Count(1)), ("a", 0)]) == 0
    with pytest.raises(ValueError):
        evidence.interval(Count(1), 2)
