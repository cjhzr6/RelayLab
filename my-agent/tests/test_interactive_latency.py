"""No live traffic. Check timing priors, drift, stream parsing and protocol boundaries."""
import json

import pytest

from optimizer import latency, personal as p


NOW = 1_800_000_000
CAT = {"school": {"origin": "school", "models": ["slow", "quick"]}}


def observation(model, seconds, age=4000, **extra):
    return dict(model=model, seconds=seconds, finished=NOW-age, kind="code", role="worker",
                origin="school", **extra)


def test_prior_is_not_an_observation():
    rows = [observation("quick", 1.672)]
    stats = latency.profile(rows, "school", "quick", "code", "worker", NOW)
    assert stats["estimate"] == 1.672
    assert stats["median"] == 1.672 and stats["p95"] is None
    assert latency.profile(rows, "other", "quick", "code", "worker", NOW)["samples"] == 0
    assert latency.profile(rows, "school", "quick", "code", "worker", NOW+31*86400)["samples"] == 0


def test_recent_spike_and_recovery(monkeypatch):
    monkeypatch.setattr(latency.time, "time", lambda: NOW)
    rows = [observation("quick", 2) for _ in range(20)]+[observation("slow", 8)]
    def pick():
        return p.choose("python test", "balanced", CAT, [], timings=rows)["steps"][0]
    assert pick()["model"] == "quick"
    rows.append(observation("quick", 55, 100))
    assert pick()["model"] == "slow"
    rows.extend(observation("quick", 2, i) for i in range(10))
    assert pick()["model"] == "quick"
    assert pick()["latency"]["p95"] == 2


def test_live_does_not_pollute_quality(monkeypatch):
    monkeypatch.setattr(latency.time, "time", lambda: NOW)
    history = [observation("quick", 1.67, accepted=False, candidate_sha256="a"),
               observation("slow", 33, accepted=True, candidate_sha256="b"),
               observation("slow", 22, accepted=True, candidate_sha256="c")]
    timings = history + [observation("slow", 75, experiment=True, reason="ReadTimeout")
                         for _ in range(3)] + [observation("quick", 2, experiment=True)]
    assert p.choose("Python test","balanced",CAT,history)["steps"][0]["model"] == "slow"
    plan = p.choose("Python test", "balanced", CAT, history, timings=timings)
    best = plan["steps"][0]
    assert best["model"] == "quick" and best["samples"] == 1
    assert best["latency"]["experiment"] == 1 and best["target_seconds"] == 5
    assert plan["alternatives"][0]["steps"][0]["latency"]["timeout_rate"] > 0
    for bad in [0, -1, float("nan")]:
        with pytest.raises(ValueError):
            p.choose("code", "balanced", CAT, [], timings=[], target_seconds=bad)


def test_stream_no_reasoning_text_or_duplicate_requests(monkeypatch):
    class Reply:
        status_code = 200
        headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def iter_lines(self, chunk_size):
            for part in [dict(choices=[dict(delta={"reasoning_content": "never-log-this"})]),
                         dict(choices=[dict(delta={"content":"ok"}, finish_reason="stop")]),
                         dict(choices=[], usage={"completion_tokens": 11})]:
                yield b"data: "+json.dumps(part).encode()
            yield b"data: [DONE]"
    clock = iter([10, 12, 13, 14, 15])
    calls = []
    monkeypatch.setattr(p.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(p.requests, "post", lambda *a, **kw: calls.append(kw) or Reply())
    telemetry = {}
    data = p.campus_stream((p.SCHOOL, "fake"), {}, telemetry)
    assert len(calls) == 1 and calls[0]["allow_redirects"] is False
    assert telemetry == {"ttft": 2, "output_tps": 10}
    assert data["choices"][0]["message"]["content"] == "ok"
    assert "never-log-this" not in str(data)
