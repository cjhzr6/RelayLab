"""S10 实测暴露的两个缺陷的回归测试（不联网）：

1. 质检员的评论曾经直接当成 `answer` 返回——用户看到的会是「检查不通过…」这种批评文本。
2. 网关把推理结束标记 `</think>` 留在正文开头，脏了答案和历史消息。
"""
import types

import agent as agent_mod


def _ns(**kw):
    return types.SimpleNamespace(**kw)


class _Fake:
    """流式给正文；非流式（质检员）返回一段「批评」，用来验证它不会冒充 answer。"""

    def __init__(self, content="这是模型自己的回答。", critique="检查不通过：该回答存在以下问题…"):
        self.content = content
        self.critique = critique
        self.chat = _ns(completions=_ns(create=self._create))

    def _create(self, **kw):
        if not kw.get("stream"):
            return _ns(choices=[_ns(message=_ns(content=self.critique))], usage=None)
        return iter([
            _ns(choices=[_ns(delta=_ns(content=self.content, tool_calls=None))], usage=None),
            _ns(choices=[], usage=None),
        ])


def _agent(fake, monkeypatch, tmp_path):
    import sessions
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    ag = agent_mod.CognitiveAgent(session="answer-contract")
    ag.client = fake
    return ag


def test_finalize_keeps_model_answer_and_separates_self_check(monkeypatch, tmp_path):
    fake = _Fake()
    ag = _agent(fake, monkeypatch, tmp_path)
    out = ag._finalize("这是模型自己的回答。")
    assert out["answer"] == "这是模型自己的回答。", "质检评论不能冒充最终回答"
    assert out["status"] == "done"
    assert "检查不通过" in (out.get("self_check") or ""), "质检意见仍要保留，只是不再顶替 answer"


def test_strip_think_removes_leading_reasoning_tag():
    assert agent_mod.strip_think("</think>--- 结论") == "--- 结论"
    assert agent_mod.strip_think("  </thinking>\n\n答案") == "答案"
    assert agent_mod.strip_think("</THINK></think>结果") == "结果"
    # 正文中间出现的同名串不能被误删
    src = "如果你看到 </think> 这个标记，说明网关没清理干净。"
    assert agent_mod.strip_think(src) == src
    assert agent_mod.strip_think("") == ""
    assert agent_mod.strip_think(None) == ""


def test_stream_call_returns_clean_content(monkeypatch, tmp_path):
    fake = _Fake(content="</think>已把 MAX_STEPS 改成 32。")
    ag = _agent(fake, monkeypatch, tmp_path)
    content, tool_calls = ag._stream_call()
    assert content == "已把 MAX_STEPS 改成 32。"
    assert tool_calls == []
