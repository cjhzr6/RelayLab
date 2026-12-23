"""No paid or live calls during regression."""
import json

import pytest

from optimizer import personal as p

SOURCES = {"school": (p.SCHOOL, "fake-key"), "extra": ("https://example.test/v1", "other-key")}


def catalog():
    def models(src):
        ids = ["deepseek-v4-flash", "qwen3.8-27b", "a-Reranker", "test-embedding"] if (
            src == SOURCES["school"]) else ["other-1", "other-2"]
        return {"data": [{"id": model} for model in ids]}
    return p.discover(SOURCES, models)


def test_catalog_and_local():
    c = catalog()
    assert len(c["school"]["models"]) == 2
    assert not p.choose("密码处理", "quality", c, [])["steps"]
    assert not p.choose("任务", "balanced", {}, [])["steps"]
    assert len(p.choose("简短说明", "balanced", c, [])["steps"]) == 1
    assert len(p.choose("并发测试", "economy", c, [])["steps"]) == 1
    assert len(p.choose("简短说明", "quality", c, [])["steps"]) == 2


def test_paired_and_feedback(tmp_path):
    c = catalog()
    seen = []

    def respond(source, body):
        seen.append((source[0], body["model"]))
        return {"usage": {"total_tokens": 610}, "choices": [
            {"finish_reason": "stop", "message": {"content": "draft"}}]}

    plan = p.choose("并发测试", "balanced", c, [])
    out = p.run(tmp_path, "并发测试", plan, SOURCES, c, respond)
    assert len(seen) == 2 and seen[0][0] == seen[1][0] and seen[0][1] != seen[1][1]
    assert out["usage"]["total_tokens"] == 1220 and out["status"] == "unverified"
    assert "fake-key" not in json.dumps(out)
    p.feedback(tmp_path, out["job"], False)
    with pytest.raises(FileExistsError):
        p.feedback(tmp_path, out["job"], True)
    history = list(p.observations(tmp_path))
    assert len(history) == 2 and "accepted" not in history[1]
    new = p.choose("并发测试", "balanced", c, history)
    assert new["steps"][0]["model"] != seen[0][1]
    assert new["steps"][0]["provider"] == "school"
    # When both school writers have a rejection, the other provider wins.
    history.append(dict(history[0], model=seen[1][1]))
    extra = p.choose("并发测试", "balanced", c, history)
    assert [s["provider"] for s in extra["steps"]] == ["extra", "extra"]
    assert p.choose("文档", "balanced", c, history)["steps"][0]["model"] == seen[0][1]


def test_no_label_on_change(tmp_path):
    from pathlib import Path
    c = catalog()
    out = p.run(tmp_path, "note", p.choose("note", "balanced", c, []), SOURCES, c,
                lambda *_: {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})
    Path(out["worker"]).write_text("changed")
    with pytest.raises(ValueError):
        p.feedback(tmp_path, out["job"], True)
    assert out["usage"]["total_tokens"] is None


def test_failure_stops_review(tmp_path):
    c = catalog()
    plan = p.choose("并发任务", "balanced", c, [])
    result = p.run(tmp_path, "并发任务", plan, SOURCES, c, lambda *_: {})
    assert result["usage"]["calls"] == 1
    assert "review" not in result and "worker" not in result
    assert not list(p.observations(tmp_path))[0].get("accepted")


def test_endpoint_change(monkeypatch):
    monkeypatch.setenv("RELAY_PREPAID_BASE", "http://example.test/v1")
    with pytest.raises(ValueError):
        p.providers()
    monkeypatch.setenv("RELAY_PREPAID_BASE", "https://example.test/v1")
    monkeypatch.setenv("RELAY_PREPAID_KEY", "other-key")
    assert p.providers()["extra"] == SOURCES["extra"]


def test_review_outage(tmp_path):
    import time
    c = {"school": catalog()["school"]}
    plan = p.choose("并发任务", "balanced", c, [])

    def api(_, body):
        if body["model"] == plan["steps"][1]["model"]:
            raise p.requests.ReadTimeout()
        return {"choices": [{"finish_reason": "stop", "message": {"content": "draft"}}]}

    result = p.run(tmp_path, "并发任务", plan, SOURCES, c, api)
    assert result["next"] == "host_review_missing" and "worker" in result
    history = list(p.observations(tmp_path))
    assert len(p.choose("并发任务", "balanced", c, history)["steps"]) == 1
    history[1]["finished"] = time.time() - 301
    assert len(p.choose("并发任务", "balanced", c, history)["steps"]) == 2
