"""Portable SDK, failure isolation and independent Bellman checks."""
from copy import deepcopy
from itertools import product
import json

import pytest
from evals.s19_value import Router, SKILL, synthetic, ROOT, replay
from relay_policy import dispatch


def example():
    """Use the actual shipped configuration."""
    return json.loads((SKILL/"references/example.json").read_text(encoding="utf8"))["spec"]


def test_replay_rejects_stale_and_unknown():
    router = Router(example())
    first = router.preview([])["next"]
    for item in [{}, dict(first, model="bad", passed=True), dict(first, task="bad", passed=True),
                 dict(first, passed=1), first]:
        with pytest.raises(ValueError):
            router.preview([item])
    stale = router.preview([dict(first, passed=None)])
    assert stale["stopped"] and stale["host"] == ["first", "second"]
    with pytest.raises(ValueError):
        router.preview([dict(first, passed=None)]*2)


def test_all_paths():
    """Exhaust all possible verdict streams in this three-call batch."""
    spec = example()
    for tape in product([False, True, None], repeat=3):
        stream = iter(tape)
        router = Router(spec)
        report = router.execute(lambda *args: next(stream))
        assert report["reserved"] <= spec["budget"]
        assert len(report["events"]) <= 3
        assert len(report["accepted"]+report["host"]) == 2
        assert router.preview(report["events"]) == report
        learned = router.learn(report["events"])
        assert learned is not spec and spec == example()


def test_private_and_unknown():
    spec = example()
    spec["tasks"][0].pop("verified")
    sent = []
    def client(text):
        sent.append(text)
        return "untrusted"
    report, answers = dispatch(spec, {"second":"public"}, dict(campus=client, fast=client),
                               {"second": lambda _: "pass"})
    assert report["stopped"] and sent == ["public"] and not answers
    assert report["host"] == ["first", "second"]
    spec["tasks"][1]["family"] = "no evidence"
    assert Router(spec).preview([])["events"] == []


def test_separate_batch_fee_and_correlation():
    """One large fixed cost may justify a retry only if no prior handoff exists."""
    spec = example()
    spec["tasks"][0]["verified"] = False
    spec["tasks"][1]["allow"] = ["campus"]
    spec["models"]["campus"]["seconds"] = 30
    # Marginal benefit below 3, while (setup + marginal) times p exceeds 3.
    assert Router(spec).preview([])["events"] == []
    spec["tasks"].pop(0)
    spec["calls"] = 2
    assert Router(spec).preview([])["next"]["model"] == "campus"
    spec["dependence"] = "worst"
    with pytest.raises(ValueError):
        Router(spec)
    spec["aligned"] = True
    router = Router(spec)
    assert router.probs["sql", "campus", "fast"] == 0
    assert router.probs["sql", "fast", "campus"] == pytest.approx(.25)
    with pytest.raises(ValueError):
        router.learn([])


def test_validation_and_limits():
    for key, value in [("budget",-1), ("setup",float("nan")), ("calls",True)]:
        with pytest.raises(ValueError):
            Router(dict(example(), **{key:value}))
    with pytest.raises(ValueError):
        Router(example(), state_limit=1)


def test_independent_outcome_enumeration():
    saved = json.loads((ROOT/"docs/s19-results.json").read_text(encoding="utf8"))
    for nested, key, strategy in [(False,"exact","full"), (True,"exact_nested","worst")]:
        stats = synthetic(nested, True)
        assert stats == saved[key]
        assert stats[strategy]["mean_loss"] == pytest.approx(stats[strategy]["bellman_loss"])
    assert json.loads(json.dumps(replay())) == saved["s18"]
