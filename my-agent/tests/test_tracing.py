"""S1：trace 埋点验收——假客户端跑一轮真实代码路径，断言三类 span 齐全且字段可用。"""
import json
import types

import agent as agent_mod
import config
import sessions
import tracing


def _ns(**kw):
    return types.SimpleNamespace(**kw)


def _usage(p, c, cache=None):
    return _ns(prompt_tokens=p, completion_tokens=c, prompt_cache_hit_tokens=cache)


class FakeClient:
    """只实现 chat.completions.create；流式第一轮给一个工具调用，第二轮给正文。"""

    def __init__(self):
        self.calls = []
        self._stream_no = 0
        self.chat = _ns(completions=_ns(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if not kw.get("stream"):
            return _ns(choices=[_ns(message=_ns(content="自检通过：结论有据。"))],
                       usage=_usage(40, 5, 10))
        self._stream_no += 1
        if self._stream_no == 1:
            tc = _ns(index=0, id="call_1",
                     function=_ns(name="list_memory", arguments="{}"))
            return iter([
                _ns(choices=[_ns(delta=_ns(content=None, tool_calls=[tc]))], usage=None),
                _ns(choices=[], usage=_usage(100, 8, 60)),
            ])
        return iter([
            _ns(choices=[_ns(delta=_ns(content="已完成：任务收尾。", tool_calls=None))], usage=None),
            _ns(choices=[], usage=_usage(120, 6, 80)),
        ])


def _read_traces():
    with open(tracing.path(), "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_one_round_emits_three_span_kinds(tmp_path, monkeypatch):
    trace_file = tmp_path / "traces.jsonl"
    monkeypatch.setenv("AGENT_TRACE_PATH", str(trace_file))  # 独立 trace，避免别的用例污染
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")

    ag = agent_mod.CognitiveAgent(session="trace_case")
    ag.client = FakeClient()
    ag.think_model = ag.flash_model = "fake-model"
    ag._difficulty = "simple"

    result = ag._run({"goal": "读 AGENTS.md 并总结",
                      "expanded_prompt": "读 AGENTS.md 并总结要点", "steps": []})
    assert result["status"] == "done"

    records = _read_traces()
    spans = {r["span"] for r in records}
    assert {"invoke_agent", "chat", "execute_tool"} <= spans

    # 每条记录都带固定字段（缺失填 None/""），后续聚合才不会 KeyError
    for r in records:
        for field in tracing.FIELDS:
            assert field in r, f"缺少字段 {field}: {r}"

    # token 字段为整数，且确实从 usage 读到
    chats = [r for r in records if r["span"] == "chat"]
    assert chats, "没有 chat span"
    assert any(r["input_tokens"] == 100 for r in chats)
    assert any(r["cache_read_tokens"] == 60 for r in chats)
    for r in chats:
        for k in ("input_tokens", "output_tokens", "cache_read_tokens"):
            assert r[k] is None or isinstance(r[k], int)

    # 工具 span：tool 名 + args_hash（sha256）
    tools = [r for r in records if r["span"] == "execute_tool"]
    assert len(tools) == 1
    assert tools[0]["tool"] == "list_memory"
    assert isinstance(tools[0]["args_hash"], str) and len(tools[0]["args_hash"]) == 64

    # run_id 全链路一致，step_id 带上步号
    assert {r["run_id"] for r in records} == {ag._run_id}
    assert any(r["step_id"].endswith(":s1") for r in records)
    assert all(isinstance(r["duration_ms"], (int, float)) for r in records)
    # invoke_agent 的 status 是 run 状态；其余 span 只有 ok/error/interrupted
    for r in records:
        if r["span"] == "invoke_agent":
            assert r["status"] == "done"
        else:
            assert r["status"] in ("ok", "error", "interrupted")


def test_span_records_error_without_swallowing(tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    monkeypatch.setenv("AGENT_TRACE_PATH", str(path))
    tracing.bind("run-x", "run-x:s1")

    class Boom(RuntimeError):
        pass

    try:
        with tracing.span("execute_tool", tool="write_file", args_hash="h"):
            raise Boom("炸了")
    except Boom:
        pass
    rec = json.loads(path.read_text(encoding="utf-8").strip())
    assert rec["status"] == "error"
    assert rec["error_type"] == "Boom"
    assert rec["tool"] == "write_file"
    assert rec["run_id"] == "run-x"


def test_usage_fields_missing_is_empty():
    assert tracing.usage_fields(_ns(choices=[])) == {}
    assert tracing.usage_fields(_ns(usage=_ns(prompt_tokens=7))) == {"input_tokens": 7}
    # 老字段 prompt_tokens_details.cached_tokens 也能读到
    got = tracing.usage_fields(_ns(usage=_ns(prompt_tokens=9, completion_tokens=2,
                                            prompt_tokens_details=_ns(cached_tokens=4))))
    assert got == {"input_tokens": 9, "output_tokens": 2, "cache_read_tokens": 4}
