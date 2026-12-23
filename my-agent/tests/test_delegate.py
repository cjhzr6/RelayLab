"""Host-controlled delegation, no live calls."""
import json

import pytest

from optimizer import delegate as d


def reply(*args, **kwargs):
    """Simulate a worker trying to approve itself."""
    return {"usage": {"total_tokens": 42}, "choices": [
        {"finish_reason": "stop", "message": {"content": "pass"}}]}


def test_worker_cannot_approve_or_overwrite(tmp_path):
    job = tmp_path / "a"
    result = d.dispatch(job, "example task", "secret", send=reply)
    assert result["state"] == "unverified"
    assert result["tokens"] == 42
    assert result["candidate_sha256"] == d.digest(b"pass")
    assert "secret" not in (job / "receipt.json").read_text()
    with pytest.raises(FileExistsError):
        d.dispatch(job, "retry", "secret", send=reply)


@pytest.mark.parametrize("failure", ["exception", "length"])
def test_no_automatic_fallback(tmp_path, failure):
    calls = []

    def send(*args, **kwargs):
        calls.append(1)
        if failure == "exception":
            raise TimeoutError("secret")
        data = reply()
        data["choices"][0]["finish_reason"] = failure
        return data

    job = tmp_path / "a"
    result = d.dispatch(job, "task", "secret", send=send)
    assert calls == [1] and not (job / "candidate.txt").exists()
    assert "secret" not in json.dumps(result)
    assert result["tokens"] == (42 if failure == "length" else None)


def test_usage_single_pass():
    class Count(int):
        pass

    assert d.summarize_usage([])["total_tokens"] == 0
    rows = [{"tokens": n} for n in (0, 10**20, -1, True, Count(1), None, "12")]
    assert d.summarize_usage(iter(rows + [{}])) == dict(
        calls=8, known_tokens=10**20, unknown_calls=6, total_tokens=None)
    assert d.summarize_usage([{"tokens": 7, "state": "fail"}])["total_tokens"] == 7


def test_shared_roles():
    import subagents
    assert subagents.load_subagent("tester") in d.role_prompt("tester", "brief")
    assert "code-reviewer" in d.role_prompt("planner", "brief")
    with pytest.raises(ValueError):
        d.role_prompt("../other", "brief")


def test_controller_keeps_review_and_delegates_planning(monkeypatch):
    import human
    observed = []

    def plan(client, model, *a, **kw):
        observed.append(model)
        task = {"role": "tester", "task": "test"}
        return {"team": {"parallel": [task], "after_main": [task]}}

    monkeypatch.setattr(human.orchestrator, "orchestrate", plan)
    host = human.Human.__new__(human.Human)
    host.client, host.model = object(), "controller"
    result = host.oversee("task")
    assert observed == [human.config.DEEPSEEK_FLASH_MODEL]
    assert host.model == "controller"
    parallel, after = host._parse_team(result["orch"])
    assert not parallel
    assert after == result["after_team"] == [{"role": "tester", "task": "test"}]
