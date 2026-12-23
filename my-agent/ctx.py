"""上下文卫生（S8）：token 估算、工具输出按类型裁剪、上下文块渲染。

为什么单独成模块：这些都是纯函数，不依赖 agent 状态，能独立测。
压缩（把旧回合摘要成一句）留在 agent 里，因为要读写记忆库。
"""
import re

# 每条工具结果的硬裁剪上限（字符）。超过后按类型裁剪，而不是整条丢掉：
# 整条丢掉会让模型以为"工具没返回东西"，裁剪并标注省略量才不会造成误判。
TOOL_OUTPUT_LIMIT = 8000


def estimate_tokens(text):
    """粗估 token：中文约 1 字 1 token，英文约 4 字符 1 token，混合按 2.6 字符/token。

    只在没有真实 usage（离线/假客户端/第一步之前）时兜底用；真实记账一律用 usage.prompt_tokens。
    """
    if not text:
        return 0
    text = str(text)
    cjk = len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff]", text))
    other = len(text) - cjk
    return int(cjk + other / 3.2) + 1


def messages_tokens(messages):
    """整段消息的 token 估算（含 tool_calls 的 arguments）。"""
    total = 0
    for m in messages or []:
        total += estimate_tokens(m.get("content") or "")
        for tc in m.get("tool_calls") or []:
            total += estimate_tokens((tc.get("function") or {}).get("arguments") or "")
        total += 8  # 每条消息的 role/结构开销
    return total


def _head_tail(text, head_lines, tail_lines):
    lines = text.splitlines()
    if len(lines) <= head_lines + tail_lines + 1:
        return text
    omitted = len(lines) - head_lines - tail_lines
    return "\n".join(
        lines[:head_lines]
        + [f"…（省略 {omitted} 行）…"]
        + lines[-tail_lines:]
    )


def _strip_html(text):
    """页面正文：把标签压掉、空白归一，保留可读文本。"""
    no_tags = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    no_tags = re.sub(r"(?s)<[^>]+>", " ", no_tags)
    return re.sub(r"[ \t\u00a0]+", " ", no_tags).strip()


_LOG_TOOLS = {"run_command", "run_python", "git_diff", "git_status", "git_log"}
_PAGE_TOOLS = {"browser_get_text", "browser_see", "screenshot_web", "visual_inspect",
               "look_at_image", "cu_inspect", "cu_see"}


def trim_tool_text(text, tool_name="", limit=TOOL_OUTPUT_LIMIT):
    """按工具类型裁剪过长输出；短输出原样返回（保证成功路径字节不变）。

    - 命令/日志（run_command、run_python…）：保留头 60 行 + 尾 40 行（错误通常在尾部）；
    - diff：保留头部（文件列表/首个 hunk）+ 尾部；
    - 页面/截图描述：先压标签再按段落截断；
    - 其余：头尾各半。
    """
    if not text:
        return text
    s = str(text)
    if len(s) <= limit:
        return s
    name = (tool_name or "").strip()

    if name in _PAGE_TOOLS:
        plain = _strip_html(s) if "<" in s else s
        if len(plain) > limit:
            plain = plain[: int(limit * 0.7)] + f"\n…（页面正文过长，已省略 {len(plain) - int(limit * 0.7)} 字符）…"
        return plain

    if name == "git_diff" or s.lstrip().startswith(("diff --git", "--- a/")):
        return _head_tail(s, 80, 20)

    if name in _LOG_TOOLS:
        return _head_tail(s, 60, 40)

    return _head_tail(s, 50, 50)


CONTEXT_HEADER = "【上下文快照·第{step}步】"


def context_block(step, project_memory="", roadmap="", session="", notepad="",
                  tasks="", memory="", extra=""):
    """渲染每步追加在末尾的上下文块（S8）。

    只放"会变的状态"：项目记忆/路线图/会话名/记事本/任务/折叠记忆。角色与工具纪律
    留在 SYSTEM_STATIC 里，保证 messages[0] 全程字节不变（前缀缓存命中）。
    """
    parts = [CONTEXT_HEADER.format(step=step),
             "以下是当前最新状态，请以此为准（不是新任务）："]
    if project_memory:
        parts.append(f"## 项目记忆（AGENTS.md）\n{project_memory}")
    if roadmap:
        parts.append(f"## 项目路线图\n{roadmap}")
    if session:
        parts.append(f"## 当前会话\n{session}（可用 send_to_session 与其它会话通信）")
    if notepad:
        parts.append(f"## 记事本\n{notepad}")
    if tasks:
        parts.append(f"## 任务清单\n{tasks}")
    if memory:
        parts.append(f"## 折叠记忆（> 为摘要，recall_memory('key') 展开）\n{memory}")
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


_BLOCK_RE = re.compile(r"^【上下文快照·第\d+步】")


def is_context_block(message):
    """判断一条消息是不是我们追加的上下文块（用于每步替换，避免越堆越长）。"""
    return (message.get("role") == "system"
            and bool(_BLOCK_RE.match(str(message.get("content") or ""))))
