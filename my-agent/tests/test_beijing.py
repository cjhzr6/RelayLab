"""No network or secret required."""
import json
from types import SimpleNamespace

import pytest

from optimizer import beijing as b
from optimizer import personal as p


def test_catalog_and_quotes(monkeypatch):
    data = {"data": [{"id": "other"}, {"id": "qwen3.8-flash"}, {"id": "other"}]}

    def fake_curl(cmd, **kw):
        assert cmd[-1] == b.BASE + "/models" and "dummy-key" not in str(cmd)
        assert kw["input"] == b"Authorization: Bearer dummy-key\n"
        return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode())

    monkeypatch.setattr(b.subprocess, "run", fake_curl)
    monkeypatch.setattr(b.requests, "get", lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: data))
    ids = b.catalog("dummy-key")
    assert ids == ["other", "qwen3.8-flash"]
    assert b.compare(ids=ids)["estimated_cny"] == {"qwen3.8-flash": "0.0059"}
    assert b.compare(ids=[])["estimated_cny"] == {}
    with pytest.raises(ValueError):
        b.catalog("bad\nHeader")


def test_shortlist(tmp_path):
    cache = tmp_path / "ids.json"
    cache.write_text(json.dumps(["glm-5.4", "qwen-image-3.0", "qwen3.8-flash"]))
    data = b.fallback(cache)
    assert data["count"] == 3 and data["shortlist"] == ["qwen3.8-flash", "glm-5.4"]
    assert data["estimated_cny"] == {"qwen3.8-flash": "0.0059"}
    assert not data["inference_enabled"]


def test_provider_separation(monkeypatch):
    monkeypatch.setenv("RELAY_PREPAID_BASE", b.BASE + "/")
    with pytest.raises(ValueError):
        p.providers()
    assert not p.choose("写函数", "balanced", {}, [])["fallback_quote"]["inference_enabled"]
    assert "fallback_quote" not in p.choose("密码", "balanced", {}, [])
    assert b.compare()["estimated_cny"]["qwen3.8-max"] == "0.084"
