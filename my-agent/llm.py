"""统一的模型客户端工厂：带 429/超时/5xx 退避重试。

为什么需要（S10 实测暴露）：本机网关（校园 newapi）对账号有「1 分钟内最多
30 次请求」的硬限额。批量评测并发跑三臂时必然撞 429，而 SDK 自带的
`max_retries`（默认 2）是指数退避、秒级打完，对「分钟级窗口」的限额没有意义
——第一次 S10 全量跑出来 198 条 trial 全是 429，数字完全不可用。

所以这里做一层很薄的代理：
- 只包 `client.chat.completions.create`，其余属性原样透传；
- 命中限流/超时/5xx 时按「retry-after 头 → 固定阶梯」退避重试；
- 重试次数可用 `AGENT_LLM_MAX_RETRIES` 覆盖（默认 6），设 0 等于关掉。

注意：流式调用只对「建立连接」这一步重试；流建立之后再出错不重试（否则
会出现重复输出），这类错误应交由上层按 unknown 处理。
"""
import random
import time

from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

import config
import tracing

# 固定退避阶梯（秒）。网关窗口是 60s，所以单次要睡够一个窗口的一部分。
_LADDER = (5, 15, 25, 40, 55, 60)
_RETRYABLE = (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)


def _max_retries():
    try:
        return max(0, int(config.__dict__.get("LLM_MAX_RETRIES", 6)))
    except Exception:  # noqa: BLE001  配置坏了就按默认
        return 6


def _retry_after(exc):
    """网关建议的等待秒数（封顶 120s，防止 retry-after: 3600 睡一小时）；读不到返回 None。"""
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    try:
        return min(120.0, max(0.0, float(raw)))
    except (TypeError, ValueError):
        return None


def _retry_window():
    """所有重试的累计等待窗口上限（秒，默认 300，config.LLM_RETRY_WINDOW 可覆盖）。"""
    try:
        return max(0.0, float(config.__dict__.get("LLM_RETRY_WINDOW", 300.0)))
    except Exception:  # noqa: BLE001  配置坏了就按默认
        return 300.0


def _call(fn, *args, **kwargs):
    retries = _max_retries()
    window = _retry_window()
    attempt = 0
    waited = 0.0
    while True:
        try:
            return fn(*args, **kwargs)
        except _RETRYABLE as e:
            if attempt >= retries:
                raise
            wait = _retry_after(e)
            if wait is None:
                wait = _LADDER[min(attempt, len(_LADDER) - 1)]
                wait += random.uniform(0, 2.5)      # 抖动，避免多进程同时醒来
            if waited + wait > window:
                raise                                # 累计等待超过总窗口，不再继续退避
            attempt += 1
            waited += wait
            tracing.record("llm_retry", attempt=attempt, wait=round(wait, 3),
                           error_type=type(e).__name__)
            time.sleep(wait)


class _CompletionsProxy:
    def __init__(self, inner):
        self._inner = inner

    def create(self, *args, **kwargs):
        return _call(self._inner.create, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _ChatProxy:
    def __init__(self, inner):
        self._inner = inner
        self.completions = _CompletionsProxy(inner.completions)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class RetryingClient:
    """OpenAI 客户端的薄代理：只给 chat.completions.create 加重试。"""

    def __init__(self, inner):
        self._inner = inner
        self.chat = _ChatProxy(inner.chat)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def make_client(timeout=None, **kwargs):
    """构造带重试的客户端。参数与 openai.OpenAI 一致，额外接 timeout。"""
    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY，请在 .env 中填入密钥。")
    kw = {"api_key": config.DEEPSEEK_API_KEY, "base_url": config.DEEPSEEK_BASE_URL}
    if timeout is not None:
        kw["timeout"] = timeout
    kw.update(kwargs)
    # SDK 自己的重试关掉：两套退避叠在一起会翻倍等待时间。
    # 必须放在 update 之后，否则调用方传入的 max_retries 会把它覆盖回去。
    kw["max_retries"] = 0
    return RetryingClient(OpenAI(**kw))
