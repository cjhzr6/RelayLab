"""429/超时退避重试的单元测试（S10 实测暴露：网关有分钟级限额）。

测试不联网：用假的 completions 对象抛 RateLimitError，断言重试次数与不重试的分支。
"""
import httpx
import pytest
from openai import BadRequestError, InternalServerError, RateLimitError

import llm


def _rate_limit():
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    resp = httpx.Response(429, request=req, headers={"retry-after": "0"})
    return RateLimitError("rate limited", response=resp, body=None)


def _bad_request():
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    return BadRequestError("bad", response=resp, body=None)


class _Flaky:
    """前 n 次抛 429，之后返回一个哨兵对象。"""

    def __init__(self, n, exc_factory=_rate_limit):
        self.n = n
        self.calls = 0
        self._exc = exc_factory

    def create(self, **kwargs):
        self.calls += 1
        if self.calls <= self.n:
            raise self._exc()
        return {"ok": True, "calls": self.calls}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: slept.append(s))
    return slept


def test_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(llm.config, "LLM_MAX_RETRIES", 3, raising=False)
    inner = _Flaky(2)
    proxy = llm._CompletionsProxy(inner)
    out = proxy.create(model="m", messages=[])
    assert out == {"ok": True, "calls": 3}


def test_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setattr(llm.config, "LLM_MAX_RETRIES", 2, raising=False)
    inner = _Flaky(5)
    proxy = llm._CompletionsProxy(inner)
    with pytest.raises(RateLimitError):
        proxy.create(model="m", messages=[])
    assert inner.calls == 3          # 1 次原始 + 2 次重试


def test_non_retryable_passes_through(monkeypatch):
    monkeypatch.setattr(llm.config, "LLM_MAX_RETRIES", 3, raising=False)
    inner = _Flaky(5, _bad_request)
    proxy = llm._CompletionsProxy(inner)
    with pytest.raises(BadRequestError):
        proxy.create(model="m", messages=[])
    assert inner.calls == 1


def test_retry_after_header_is_honoured(monkeypatch, _no_sleep):
    monkeypatch.setattr(llm.config, "LLM_MAX_RETRIES", 2, raising=False)
    proxy = llm._CompletionsProxy(_Flaky(1))
    proxy.create(model="m", messages=[])
    # 响应头写着 retry-after: 0，所以睡 0 秒，不该走固定阶梯
    assert _no_sleep == [0.0]


def test_ladder_when_no_header(monkeypatch, _no_sleep):
    monkeypatch.setattr(llm.config, "LLM_MAX_RETRIES", 2, raising=False)

    def _no_header():
        req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
        return InternalServerError("boom", response=httpx.Response(500, request=req), body=None)

    proxy = llm._CompletionsProxy(_Flaky(2, _no_header))
    proxy.create(model="m", messages=[])
    assert len(_no_sleep) == 2
    assert _no_sleep[0] >= 5 and _no_sleep[1] >= 15     # 阶梯递增，且带抖动
