"""v2 显式契约：run 状态、验收结论、工具结果。

S2 起所有工具入口返回 ``ToolResult``，agent 统一用 ``to_model_text`` 渲染给模型：

- **成功路径文本与旧版逐字节一致**（兼容现有提示词与历史会话）；
- **失败路径一定带 ``ok=false code=...``**，模型不会再"把错误字符串当成成功结果"；
- ``side_effect`` / ``retryable`` 供 S3 落库、S6 恢复矩阵使用。

``VerifyVerdict`` 是验收三态（S5 使用）：异常、非法 JSON、字段非法一律 ``unverified``，
不再是"异常即通过"。
"""
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any


class RunStatus(str, Enum):
    """run 状态机（S6 落库用）。"""

    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    UNKNOWN = "unknown"      # 执行了但结果不明（崩溃/外部副作用），需人工确认
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


class VerifyVerdict(str, Enum):
    """验收三态。只有 PASS 才算通过；unverified 表示"没验成"，绝不放行。"""

    PASS = "pass"
    FAIL = "fail"
    UNVERIFIED = "unverified"


class SideEffect(str, Enum):
    NONE = "none"
    READ = "read"
    PROJECT_WRITE = "project_write"
    EXTERNAL = "external"


SIDE_EFFECTS = tuple(s.value for s in SideEffect)


@dataclass
class ToolResult:
    """工具结果契约。"""

    ok: bool
    code: str = "ok"
    data: Any = None
    error: str = ""
    retryable: bool = False
    side_effect: str = "none"

    def __post_init__(self):
        if self.side_effect not in SIDE_EFFECTS:
            self.side_effect = SideEffect.NONE.value


def success(data="", side_effect=SideEffect.READ.value, code="ok"):
    return ToolResult(ok=True, code=code, data=data, side_effect=side_effect)


def failure(code, error, retryable=False, side_effect=SideEffect.NONE.value, data=None):
    return ToolResult(ok=False, code=code or "error", data=data, error=str(error),
                      retryable=bool(retryable), side_effect=side_effect)


def _render(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def as_tool_result(value, side_effect=SideEffect.READ.value):
    """把任何历史返回值收敛成 ToolResult（字符串视为成功，保证向后兼容）。"""
    if isinstance(value, ToolResult):
        return value
    if value is None:
        return success("", side_effect=side_effect)
    return success(_render(value), side_effect=side_effect)


def to_model_text(result):
    """统一渲染给模型：失败必须可判定。"""
    r = as_tool_result(result)
    body = _render(r.data)
    if r.ok:
        return body if body else "(无输出)"
    parts = [f"[ok=false code={r.code}]"]
    if r.error:
        parts.append(r.error)
    if body:
        parts.append(body)
    if r.retryable:
        parts.append("（可重试）")
    return "\n".join(parts)
