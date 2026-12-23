"""结构化 trace（S1 埋点）：把一次运行拆成 OTel GenAI 风格的 span，追加写 JSONL。

三类 span（与 OpenTelemetry GenAI 语义约定对齐）：

- ``invoke_agent``：一次完整任务（规划 → 执行 → 自检）
- ``chat``：一次模型调用，``stage`` 标注用途（classify/plan/orchestrate/think/merge/stream/finalize/verify/...）
- ``execute_tool``：一次工具调用

设计约束：

1. **埋点不能改业务行为**：span 只观测，异常原样向外抛；写文件失败一律吞掉。
2. **字段固定**：``ts, run_id, step_id, span, model, input_tokens, output_tokens,
   cache_read_tokens, duration_ms, status, tool, args_hash, error_type``，全部存在，
   缺失填 ``None`` / ``""``，便于后续聚合。
3. **run_id / step_id 用线程局部绑定**（``bind``），工作线程需显式绑定一次；
   未绑定时回落到 ``anonymous``，不会抛异常。

用法::

    with tracing.span("chat", stage="plan", model="deepseek-flash") as s:
        resp = client.chat.completions.create(...)
        s.set(**tracing.usage_fields(resp))
"""
import hashlib
import json
import os
import threading
import time
import uuid

import config

FIELDS = (
    "ts", "run_id", "step_id", "span", "model", "input_tokens", "output_tokens",
    "cache_read_tokens", "duration_ms", "status", "tool", "args_hash", "error_type",
)

_lock = threading.RLock()
_ctx = threading.local()
_default_run_id = ""


# ---------- 路径与上下文 ---------- #
def path():
    """trace 文件路径：优先环境变量（测试隔离用），其次 config。"""
    return os.getenv("AGENT_TRACE_PATH") or getattr(config, "TRACE_PATH", "traces.jsonl")


def new_run_id(session=""):
    """S6 之前没有 runtime：用 ``session:uuid4`` 作为临时 run_id。"""
    return f"{session or 'session'}:{uuid.uuid4().hex}"


def bind(run_id=None, step_id=None):
    """把 run_id / step_id 绑到当前线程（工作线程开头调用一次）。"""
    global _default_run_id
    if run_id is not None:
        _ctx.run_id = run_id
        _default_run_id = run_id
    if step_id is not None:
        _ctx.step_id = step_id


def current_run_id():
    return getattr(_ctx, "run_id", None) or _default_run_id


def current_step_id():
    return getattr(_ctx, "step_id", None) or ""


def reset():
    """清空线程绑定（任务结束/测试 teardown）。"""
    global _default_run_id
    for k in ("run_id", "step_id"):
        if hasattr(_ctx, k):
            delattr(_ctx, k)
    _default_run_id = ""


# ---------- 工具函数 ---------- #
def canonical(value):
    """规范化序列化（与审批 action_hash 同一口径，S4 复用）。"""
    try:
        return json.dumps(value or {}, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def args_hash(args):
    return hashlib.sha256(canonical(args).encode("utf-8")).hexdigest()


def _usage_get(usage, *names):
    for n in names:
        v = usage.get(n) if isinstance(usage, dict) else getattr(usage, n, None)
        if v is not None:
            return v
    return None


def usage_fields(resp):
    """从响应里取 token 计数；字段不存在则不写（保持"存在即记"）。"""
    usage = getattr(resp, "usage", None)
    if usage is None and isinstance(resp, dict):
        usage = resp.get("usage")
    if usage is None:
        return {}
    out = {}
    prompt = _usage_get(usage, "prompt_tokens", "input_tokens")
    completion = _usage_get(usage, "completion_tokens", "output_tokens")
    cache = _usage_get(usage, "prompt_cache_hit_tokens", "cache_read_input_tokens")
    if cache is None:
        details = _usage_get(usage, "prompt_tokens_details")
        if details is not None:
            cache = _usage_get(details, "cached_tokens")
    for key, val in (("input_tokens", prompt), ("output_tokens", completion),
                     ("cache_read_tokens", cache)):
        if val is not None:
            try:
                out[key] = int(val)
            except (TypeError, ValueError):
                pass
    return out


def _now():
    ms = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ms)) + f".{int(ms * 1000) % 1000:03d}"


def _write(record):
    try:
        p = path()
        d = os.path.dirname(os.path.abspath(p))
        if d:
            os.makedirs(d, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with _lock:
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:  # noqa: BLE001  埋点失败绝不影响主流程
        pass


# ---------- span ---------- #
class Span:
    """上下文管理器：进入记开始时间，退出记 duration/status 并落一行 JSONL。"""

    def __init__(self, name, **fields):
        self.name = name
        self.fields = dict(fields)
        self.status = fields.pop("status", None)
        self.error_type = ""
        self._t0 = time.perf_counter()

    def set(self, **kw):
        self.fields.update(kw)
        return self

    def annotate(self, status=None, error_type=None):
        if status:
            self.status = status
        if error_type:
            self.error_type = error_type
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            name = getattr(exc_type, "__name__", "Exception")
            self.error_type = name
            # 中断是正常控制流，不算错误
            self.status = "interrupted" if name == "Interrupted" else "error"
        rec = {k: None for k in FIELDS}
        rec.update({
            "ts": _now(),
            "span": self.name,
            "run_id": self.fields.pop("run_id", None) or current_run_id() or "anonymous",
            "step_id": self.fields.pop("step_id", None) or current_step_id() or "",
            "status": self.status or "ok",
            "error_type": self.error_type or "",
            "duration_ms": round((time.perf_counter() - self._t0) * 1000, 3),
        })
        rec.update(self.fields)
        _write(rec)
        return False


def span(name, **fields):
    return Span(name, **fields)


def record(name, **fields):
    """一次性记录（无耗时可测的场景，如状态迁移）。"""
    with span(name, **fields):
        pass
