"""Reproduce numeric claims without a network connection or credentials."""
import json
from pathlib import Path
from hashlib import sha256

import pytest

from evals import swe_replay as swe, check_usage_sql
from optimizer.frontier import calibrate, contextual

ROOT = Path(__file__).resolve().parents[1]


def test_independent_snapshot():
    report = swe.full_report()
    stored = json.loads((ROOT.parent / "docs/swe-results.json").read_text(encoding="utf-8-sig"))
    assert report == stored
    assert report["test_n"] == 300
    assert report["external"]["n"] == 296
    assert report["test"]["calibrated"]["solved"] == 230
    assert sum(r["n"] for r in report["repo_holdout"].values()) == 500
    assert all(sum(x["selection"].values()) == 300 for x in report["test"].values())


def test_do_not_use_incomplete_or_invalid_data():
    with pytest.raises(ValueError):
        swe.validate([])
    with pytest.raises(ValueError):
        swe.external([], swe.MODELS[0])
    with pytest.raises(ValueError):
        calibrate([{"x": (1, 1)}, {"y": (1, 1)}])
    with pytest.raises(ValueError):
        calibrate([{"x": (1, -1)}])


def test_override_requires_paired_support():
    a = ("large", {"x": (1, .01), "y": (0, 1)})
    b = ("small", {"x": (0, .01), "y": (1, 1)})
    assert contextual([a]*80+[b]*19) == ("x", {})
    assert contextual([a]*80+[b]*20) == ("x", {"small": "y"})


def test_school_sql():
    data = (ROOT / "evals/usage_report.sql").read_bytes()
    receipt = json.loads((ROOT / "evals/usage_receipt.json").read_text())
    assert sha256(data).hexdigest() == receipt["candidate_sha256"]
    assert check_usage_sql.valid(data.decode())
