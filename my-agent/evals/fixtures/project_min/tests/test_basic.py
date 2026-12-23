import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import divide  # noqa: E402


def test_divide():
    assert divide(4, 2) == 2


def test_divide_frac():
    assert abs(divide(1, 4) - 0.25) < 1e-9
