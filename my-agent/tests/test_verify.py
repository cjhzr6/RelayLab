"""S5：验收三态矩阵——异常/非法 JSON/非法字段/越界分数一律不通过，只有 pass 算完成。"""
import types
from pathlib import Path

import pytest

import config
import contracts
import handoff
import human as human_mod
import sessions
import store


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    store.close_all()
    yield
    store.close_all()


def _resp(text):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=text))],
        usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5))


class FakeClient:
    def __init__(self, text=None, exc=None):
        self.text, self.exc, self.calls = text, exc, 0
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls += 1
        if self.exc:
            raise self.exc
        return _resp(self.text)


def _human(monkeypatch, text=None, exc=None):
    h = human_mod.Human()
    h.client = FakeClient(text, exc)
    monkeypatch.setattr(h, "_look_at_results", lambda *a, **k: ("", []))
    return h


DONE = {"status": "done", "answer": "产物已生成：out.html"}


def _v(h, result=None):
    return h.verify("做点东西", result or DONE, {})


def test_exception_is_unverified(monkeypatch):
    h = _human(monkeypatch, exc=RuntimeError("验收服务炸了"))
    v = _v(h)
    assert v["verdict"] == "unverified" and v["score"] == 0
    assert any("验收模型调用失败" in e for e in v["evidence"])


def test_invalid_json_is_unverified(monkeypatch):
    v = _v(_human(monkeypatch, text="我觉得挺好的，通过。"))
    assert v["verdict"] == "unverified"


def test_accepted_string_false_with_high_score_is_unverified(monkeypatch):
    v = _v(_human(monkeypatch, text='{"accepted": "false", "score": 90, "feedback": ""}'))
    assert v["verdict"] == "unverified"      # 字符串不是布尔值，不能当通过


def test_score_out_of_range_is_unverified(monkeypatch):
    assert _v(_human(monkeypatch, text='{"accepted": true, "score": 1000}'))["verdict"] == "unverified"
    assert _v(_human(monkeypatch, text='{"accepted": true, "score": -5}'))["verdict"] == "unverified"


def test_empty_object_is_unverified(monkeypatch):
    assert _v(_human(monkeypatch, text="{}"))["verdict"] == "unverified"


def test_stopped_is_not_pass(monkeypatch):
    h = _human(monkeypatch, text='{"accepted": true, "score": 100}')
    v = _v(h, {"status": "stopped", "answer": "（已停止）"})
    assert v["verdict"] == "fail"
    assert h.client.calls == 0                # 根本没进验收


def test_pass_and_fail_thresholds(monkeypatch):
    v = _v(_human(monkeypatch, text='{"accepted": true, "score": 90, "feedback": ""}'))
    assert v["verdict"] == "pass" and v["score"] == 90

    v = _v(_human(monkeypatch, text='{"accepted": true, "score": 50, "feedback": "太糙"}'))
    assert v["verdict"] == "fail" and v["feedback"] == "太糙"

    # accepted=false 即使 99 分也不通过
    v = _v(_human(monkeypatch, text='{"accepted": false, "score": 99, "feedback": "缺一半"}'))
    assert v["verdict"] == "fail"


def test_verdict_contract_keys(monkeypatch):
    v = _v(_human(monkeypatch, text='{"accepted": true, "score": 88}'))
    assert set(v) >= {"verdict", "score", "evidence", "feedback", "seen"}
    assert isinstance(v["evidence"], list)
    assert v["verdict"] in (s.value for s in contracts.VerifyVerdict)


def test_empty_visual_description_not_counted_as_seen(monkeypatch, tmp_path):
    h = human_mod.Human()   # 不替换 _look_at_results，测的就是它本身
    shot = Path(config.PROJECT_DIR) / "review_shot.png"
    shot.write_bytes(b"not a real png")

    monkeypatch.setattr(human_mod.visual_tools, "look_at_image",
                        lambda *a, **k: contracts.failure("vision_error", "失败：看图超时"))
    evidence, seen = h._look_at_results("看看成果", "见 review_shot.png")
    assert seen == []                          # 失败描述不得进 seen
    assert isinstance(evidence, str) and "失败" in evidence

    monkeypatch.setattr(human_mod.visual_tools, "look_at_image",
                        lambda *a, **k: contracts.success("页面渲染正常，按钮居中"))
    evidence, seen = h._look_at_results("看看成果", "见 review_shot.png")
    assert seen == ["review_shot.png"]
    assert "页面渲染正常" in evidence
