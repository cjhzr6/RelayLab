"""Offline smoke and delivery checks for FrugalAgent."""
import json
from pathlib import Path

from optimizer.studio import MODES, SCENES, build, decision, run_sql


def test_console(tmp_path):
    page = tmp_path / "demo.html"
    build(page)
    text = page.read_text(encoding="utf8")
    assert "__DATA__" not in text and "SUFE_API_KEY" not in text
    for scene in SCENES:
        for mode in MODES:
            d = decision(scene, mode)
            if d["best"] and d["fixed"]:
                assert d["best"]["cost"] <= d["fixed"]["cost"]


def test_roles_and_stop():
    def forbidden(*args):
        raise AssertionError("unexpected call")

    for scene, signal in [("blind_spot", "ready"), ("base", None), ("base", "blocked")]:
        r = run_sql("H2", scene, "balanced", signal, forbidden)
        assert not r["attempts"] and r["status"] == "unverified"
    assert run_sql("H2", "base", "balanced", "ready")["reason"] == "worker disabled"


def test_actual_candidate_replay():
    path = Path(__file__).resolve().parents[2] / "docs/studio-run.json"
    receipt = json.loads(path.read_text(encoding="utf8"))

    def replay(prompt, index):
        assert index == 0 and "Verified calendar" in prompt
        return receipt["sql"], receipt["attempts"][0]["tokens"]

    assert run_sql("H2", "base", "balanced", "ready", replay) == receipt
    assert run_sql("H2", "base", "balanced", "blocked", host_sql=receipt["sql"])["status"] == "pass"


def test_untrusted_output():
    for sql, expected in [(None, "unverified"), ("DROP TABLE orders", "fail")]:
        result = run_sql("H2", "base", "balanced", "ready", lambda *_: (sql, None))
        assert result["status"] == expected
        assert len(result["attempts"]) == 1
