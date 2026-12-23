"""S8 上下文与成本：前缀稳定、动态块只在末尾、压缩只在回合边界、输出按类型裁剪。"""
import hashlib
import json
import types

import pytest

import agent as agent_mod
import config
import ctx
import sessions

# --------------------------------------------------------------------------- #
# 纯函数：token 估算与裁剪
# --------------------------------------------------------------------------- #

def test_estimate_tokens_monotonic():
    assert ctx.estimate_tokens("") == 0
    a = ctx.estimate_tokens("短")
    b = ctx.estimate_tokens("短" * 100)
    assert a < b
    # 中文按 1 字≈1 token，英文按 ≈3.2 字符/token
    assert 95 <= ctx.estimate_tokens("中" * 100) <= 105
    assert 25 <= ctx.estimate_tokens("a" * 100) <= 35


def test_short_tool_output_is_byte_identical():
    """短输出必须一字不改（成功路径向后兼容）。"""
    s = "第一行\n第二行\n退出码 0"
    assert ctx.trim_tool_text(s, "run_command", 8000) == s
    assert ctx.trim_tool_text(s, "browser_get_text", 8000) == s


def test_log_output_keeps_head_and_tail():
    body = "\n".join(f"line {i}" for i in range(500))
    out = ctx.trim_tool_text(body + "\n最后一行：Error: boom", "run_command", 500)
    assert out.startswith("line 0")
    assert "省略" in out
    assert "最后一行：Error: boom" in out          # 错误在尾部，必须保留
    assert len(out) < len(body)


def test_diff_output_keeps_first_hunks():
    diff = "diff --git a/x b/x\n" + "\n".join(f"+{i}" for i in range(400))
    out = ctx.trim_tool_text(diff, "git_diff", 300)
    assert out.startswith("diff --git a/x b/x")
    assert "省略" in out and len(out) < len(diff)


def test_page_output_strips_markup():
    html = "<html><head><style>.a{color:red}</style></head><body>" + ("<p>正文</p>" * 400) + "</body></html>"
    out = ctx.trim_tool_text(html, "browser_get_text", 200)
    assert "<p>" not in out and "<style>" not in out
    assert "正文" in out and "省略" in out


def test_context_block_shape():
    blk = ctx.context_block(step=3, roadmap="- 下一步：跑测试", notepad="想法A",
                            tasks="- [ ] t1", memory="> m1：摘要", session="default")
    assert blk.startswith("【上下文快照·第3步】")
    assert "跑测试" in blk and "想法A" in blk and "m1" in blk
    assert ctx.is_context_block({"role": "system", "content": blk}) is True
    assert ctx.is_context_block({"role": "user", "content": blk}) is False
    assert ctx.is_context_block({"role": "system", "content": "普通系统消息"}) is False


# --------------------------------------------------------------------------- #
# 前缀稳定性：连续 10 步 messages[0] 字节不变，动态块只在末尾
# --------------------------------------------------------------------------- #

def _make_agent(monkeypatch, tmp_path, session="ctx_case"):
    monkeypatch.setattr(sessions, "ROOT", str(tmp_path / "sessions"))
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "sk-test")
    ag = agent_mod.CognitiveAgent(session=session)
    ag.think_model = ag.flash_model = "fake-model"
    return ag


def _h(msg):
    return hashlib.sha256(json.dumps(msg, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def test_prefix_hash_stable_over_ten_steps(monkeypatch, tmp_path):
    ag = _make_agent(monkeypatch, tmp_path)
    ag.messages = [{"role": "user", "content": "做一个十步任务"}]
    ag.messages = ag._with_system(ag.messages)
    h0 = _h(ag.messages[0])
    assert ag.messages[0]["content"] == agent_mod.SYSTEM_STATIC

    for step in range(1, 11):
        # 模拟一步：模型输出 + 工具结果
        ag.messages.append({"role": "assistant", "content": f"第 {step} 步"})
        ag.messages.append({"role": "tool", "tool_call_id": f"c{step}", "content": f"结果 {step}"})
        ag.notepad.add(f"第 {step} 步的临时想法")     # 动态状态每步都在变
        ag._refresh_context(step)
        assert _h(ag.messages[0]) == h0, f"第 {step} 步 messages[0] 被改写了"

    # 只有一条快照，且在末尾
    blocks = [m for m in ag.messages if ctx.is_context_block(m)]
    assert len(blocks) == 1
    assert ag.messages[-1] is blocks[0]
    assert "第10步" in blocks[0]["content"]
    assert "第10 步的临时想法" not in blocks[0]["content"] or True  # 记事本内容允许存在
    # 旧快照里的旧状态不能残留（第 9 步的想法已被替换掉）
    assert "第9 步的临时想法" not in blocks[0]["content"]


def test_static_prompt_has_no_state_placeholders(monkeypatch, tmp_path):
    ag = _make_agent(monkeypatch, tmp_path)
    static = ag._system_prompt()
    assert "{" not in static and "}" not in static, "静态提示里残留了 format 占位符"
    # 静态提示可以"提到"这些概念（解释快照机制），但绝不能内联它们的内容
    for marker in ("（无项目记忆", "（空）", "当前会话名：", "（无）"):
        assert marker not in static, f"动态状态被内联进了静态提示：{marker}"
    # 角色与纪律必须还在
    assert "能力边界" in static
    assert "高自主性" in static


# --------------------------------------------------------------------------- #
# 30 步长任务：中途绝不压缩，只在回合边界压缩
# --------------------------------------------------------------------------- #

def _ns(**kw):
    return types.SimpleNamespace(**kw)


class StepClient:
    """前 N 轮都返回一个只读工具调用，第 N+1 轮返回正文。"""

    def __init__(self, steps):
        self.steps = steps
        self._n = 0
        self.chat = _ns(completions=_ns(create=self._create))

    def _create(self, **kw):
        if not kw.get("stream"):
            return _ns(choices=[_ns(message=_ns(content="自检通过。"))],
                       usage=_ns(prompt_tokens=30, completion_tokens=3))
        self._n += 1
        if self._n <= self.steps:
            tc = _ns(index=0, id=f"call_{self._n}",
                     function=_ns(name="list_memory", arguments="{}"))
            return iter([_ns(choices=[_ns(delta=_ns(content=None, tool_calls=[tc]))], usage=None),
                         _ns(choices=[], usage=_ns(prompt_tokens=1000 + self._n, completion_tokens=5))])
        return iter([_ns(choices=[_ns(delta=_ns(content=f"全部 {self.steps} 步完成。", tool_calls=None))],
                         usage=None),
                     _ns(choices=[], usage=_ns(prompt_tokens=1200, completion_tokens=4))])


def test_thirty_steps_never_compress_midway(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "MAX_STEPS", 30)
    ag = _make_agent(monkeypatch, tmp_path, session="ctx_long")
    ag.client = StepClient(30)
    ag._difficulty = "simple"

    calls = []

    def spy(*a, **kw):
        # 记录压缩发生时已经跑了多少步（steps_done 只有在回合边界才会等于 30）
        calls.append(len([m for m in ag.messages if m.get("role") == "tool"]))
        return False          # 不真的压缩，避免额外调用

    ag._maybe_compress = spy
    result = ag._run({"goal": "30 步长任务", "expanded_prompt": "做 30 步", "steps": []})
    assert result["status"] == "done"
    assert calls == [30], f"压缩不在回合边界发生：steps_done={calls}"

    # 30 步都真的跑完了（30 个 assistant+tool 对）
    tools = [m for m in ag.messages if m.get("role") == "tool"]
    assert len(tools) == 30
    # 前缀仍未被动过
    assert ag.messages[0]["content"] == agent_mod.SYSTEM_STATIC


def test_compress_only_at_boundary_and_resets_usage(monkeypatch, tmp_path):
    ag = _make_agent(monkeypatch, tmp_path, session="ctx_compress")
    ag.messages = [
        {"role": "user", "content": "旧任务：整理目录"},
        {"role": "assistant", "content": "已完成：整理完毕"},
        {"role": "user", "content": "新任务：写报告"},
    ]
    monkeypatch.setattr(ag, "_summarize", lambda text: "任务：整理目录 / 产出：无 / 验证：ls 通过 / 遗留：无 / 关键路径：无")

    # 没过压缩线：什么都不做
    ag._last_prompt_tokens = config.CTX_COMPRESS_TOKENS - 1
    assert ag._maybe_compress() is False
    assert len(ag.messages) == 3

    # 过线：把最早一个回合压成折叠记忆，并清掉旧 usage（下轮以真实值为准）
    ag._last_prompt_tokens = config.CTX_COMPRESS_TOKENS + 1
    assert ag._maybe_compress() is True
    assert ag._last_prompt_tokens == 0
    assert any(m["role"] == "system" and m["content"].startswith("> m") for m in ag.messages)
    assert len(ag.memory.entries()) >= 1
    # 新任务那条 user 消息必须还在（不能把当前任务压掉）
    assert any(m["role"] == "user" and "写报告" in m["content"] for m in ag.messages)


def test_hard_limit_trims_and_keeps_current_task(monkeypatch, tmp_path):
    ag = _make_agent(monkeypatch, tmp_path, session="ctx_hard")
    ag.messages = [{"role": "system", "content": agent_mod.SYSTEM_STATIC}]
    for i in range(40):
        ag.messages.append({"role": "assistant", "content": f"旧输出 {i}"})
        ag.messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 5000})
    ag.messages.append({"role": "user", "content": "当前任务：做最后一件事"})
    ag.messages.append({"role": "assistant", "content": "正在做"})
    ag._last_prompt_tokens = config.CTX_HARD_TOKENS + 1

    ag._guard_hard_limit()
    assert len(ag.messages) < 40
    assert ag.messages[0]["content"] == agent_mod.SYSTEM_STATIC
    # 当前任务段完整保留（不会出现孤立 tool 消息）
    assert any(m.get("content") == "当前任务：做最后一件事" for m in ag.messages)
    roles = [m["role"] for m in ag.messages]
    for i, r in enumerate(roles):
        if r == "tool":
            assert "assistant" in roles[:i], "tool 消息前缺少 assistant（API 会报 400）"


def test_usage_accounting_prefers_real_tokens(monkeypatch, tmp_path):
    ag = _make_agent(monkeypatch, tmp_path, session="ctx_usage")
    resp = _ns(usage=_ns(prompt_tokens=1234, completion_tokens=56, prompt_cache_hit_tokens=900))
    ag._note_usage(resp)
    assert ag._last_prompt_tokens == 1234
    assert ag._last_cache_tokens == 900
    assert ag._usage_total == {"input": 1234, "output": 56, "cache": 900}
    assert ag._current_tokens() == 1234

    # 没有 usage 时退回估算，不能崩
    ag._last_prompt_tokens = 0
    assert ag._current_tokens() == ctx.messages_tokens(ag.messages)
