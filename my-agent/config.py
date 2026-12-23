"""配置：DeepSeek 参数 + 智能体工作文件路径与上下文压缩阈值。"""
import os

from dotenv import load_dotenv


def _env_candidates():
    """`.env` 的查找顺序（S7）：打包产物里不再夹带 `.env`，密钥改由用户自己放。

    1. 进程环境变量 —— 永远最高优先级（load_dotenv 用 override=False）
    2. 程序目录 `.env` —— 开发态
    3. 当前工作目录 `.env` —— 从任意目录启动也能读到
    4. `%APPDATA%\\lwcagent\\.env`（macOS/Linux: `~/.config/lwcagent/.env`）—— 安装态
    """
    here = os.path.dirname(os.path.abspath(__file__))
    out = [os.path.join(here, ".env"), os.path.join(os.getcwd(), ".env")]
    appdata = os.getenv("APPDATA")
    if appdata:
        out.append(os.path.join(appdata, "lwcagent", ".env"))
    else:
        out.append(os.path.join(os.path.expanduser("~"), ".config", "lwcagent", ".env"))
    return out


# override=False：已有的环境变量不会被文件覆盖（部署平台/命令行传参优先）
for _p in _env_candidates():
    try:
        if os.path.isfile(_p):
            load_dotenv(_p, override=False)
    except Exception:  # noqa: BLE001  配置读不到不该阻止启动，后面用空值兜底
        pass

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
# v2 固定调用名（S0）：
#   deepseek-flash    = V4.1-Flash，1M 上下文、支持工具与图像
#   deepseek-v4-pro   = 纯文本，不支持图像（凡带图调用必须走 flash）
# 注意：旧名 deepseek-chat / deepseek-reasoner 已于 2026-07-24 退役，不再使用。
# 本机网关若只提供 deepseek-v4-flash 等别名，请在 .env 中显式写网关名，不改这里。
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
# 模型分工：pro=最强（复杂思考/规划/自检，不支持工具），flash=快速（工具执行/简单任务）
DEEPSEEK_THINK_MODEL = os.getenv("DEEPSEEK_THINK_MODEL", "deepseek-v4-pro")
# flash：快速模型（简单任务/工具执行，支持工具调用）
DEEPSEEK_FLASH_MODEL = os.getenv("DEEPSEEK_FLASH_MODEL", "deepseek-flash")
# vision：读图专用模型，仅用于 look_at_image（图形识别）
DEEPSEEK_VISION_MODEL = os.getenv("DEEPSEEK_VISION_MODEL", "qwen3.8-27b")
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "24"))
# 模型调用遇到 429/超时/5xx 时的退避重试次数（见 llm.py）；网关有分钟级限额时必需
LLM_MAX_RETRIES = int(os.getenv("AGENT_LLM_MAX_RETRIES", "6"))
LLM_RETRY_WINDOW = float(os.getenv("AGENT_LLM_RETRY_WINDOW", "300"))

# 记事本 / 任务清单 / 可折叠记忆 的文件路径
NOTEBOOK_PATH = os.getenv("AGENT_NOTEBOOK", "notepad.md")
TASKS_PATH = os.getenv("AGENT_TASKS", "tasks.md")
MEMORY_PATH = os.getenv("AGENT_MEMORY", "memory.json")

# 上下文外记忆（「潜意识」）：全部思考流水 + 睡眠整理后的长期记忆/情节归档
# 这些文件默认不注入 agent 上下文，agent 仅能通过 search_memory 工具主动检索
SUBCONSCIOUS_PATH = os.getenv("AGENT_SUBCONSCIOUS", "subconscious.jsonl")
LONG_MEMORY_PATH = os.getenv("AGENT_LONG_MEMORY", "long_memory.json")
EPISODES_PATH = os.getenv("AGENT_EPISODES", "episodes.md")
MEMORY_ARCHIVE_DIR = os.getenv("AGENT_MEMORY_ARCHIVE", "memory_archive")
SLEEP_IDLE_SECS = int(os.getenv("AGENT_SLEEP_IDLE", "25"))      # 任务结束后空闲多久触发「睡眠」
SLEEP_MIN_EVENTS = int(os.getenv("AGENT_SLEEP_MIN_EVENTS", "6"))  # 至少攒够多少条思考才整理

# 上下文压缩阈值（S8：按 token 记账，不再按字符估算）
#   soft      = 200k：开始提醒"该压缩了"，不改变行为
#   compress  = 400k：回合边界把旧回合摘要成一条折叠记忆
#   hard      = 700k：单条工具输出裁剪 + 强制压缩，防止超出模型窗口
CTX_SOFT_TOKENS = int(os.getenv("AGENT_CTX_SOFT", "200000"))
CTX_COMPRESS_TOKENS = int(os.getenv("AGENT_CTX_COMPRESS", "400000"))
CTX_HARD_TOKENS = int(os.getenv("AGENT_CTX_HARD", "700000"))
# 单条工具输出裁剪上限（字符）；超过则按类型裁剪（日志头尾 / diff / 页面正文）
TOOL_OUTPUT_LIMIT = int(os.getenv("AGENT_TOOL_OUTPUT_LIMIT", "8000"))
# 兼容旧配置：字符阈值仅在没有真实 usage 时作为兜底
COMPRESS_THRESHOLD = int(os.getenv("AGENT_COMPRESS_THRESHOLD", "6000"))

# 外层「人」验收循环：质量阈值（score>=此值视为达标放行）+ 收敛保护（连续无改进轮数达到即停止）
ACCEPT_THRESHOLD = int(os.getenv("AGENT_ACCEPT_THRESHOLD", "85"))
MAX_NO_IMPROVE = int(os.getenv("AGENT_MAX_NO_IMPROVE", "2"))
# 回炉**硬上限**（0 = 不设限，保持产品原行为）。MAX_NO_IMPROVE 只在"连续无改进"时收敛，
# 若 agent 每轮都小幅改进，会一直回炉——评测里必须用硬上限封住成本与墙钟。
MAX_ROUNDS = int(os.getenv("AGENT_MAX_ROUNDS", "0"))

# 哨兵（Sentinel）：PreToolUse 守门员——每个工具调用执行前审查（allow/warn/block）+ 审计日志
SENTINEL_AUDIT_PATH = os.getenv("AGENT_SENTINEL_AUDIT", "sentinel_audit.jsonl")
SENTINEL_SCOPE_CHECK = os.getenv("AGENT_SENTINEL_SCOPE_CHECK", "0") == "1"  # 是否启用 LLM 跑题检查（默认关）

# v2 状态库：SQLite（WAL），收件箱/记忆/run/step/tool_call/审批/汇报的唯一写入口
STATE_DB_PATH = os.getenv("AGENT_STATE_DB", "state.db")

# v2 可观测：结构化 trace（JSONL，一行一个 span）
TRACE_PATH = os.getenv("AGENT_TRACE_PATH", "traces.jsonl")

# 后台任务执行：派发到子会话的任务在后台线程跑，完成后自动唤醒发起会话；此值=等待超时（秒）
BACKGROUND_TIMEOUT = int(os.getenv("AGENT_BACKGROUND_TIMEOUT", "300"))

# MCP（Model Context Protocol）：外部 MCP 服务器配置文件（格式同 Claude Code 的 .mcp.json）
MCP_CONFIG_PATH = os.getenv("AGENT_MCP_CONFIG", "mcp_servers.json")

# 自定义子代理目录（.agents/*.md）+ 生命周期钩子配置 + 审批模式
SUBAGENTS_DIR = os.getenv("AGENT_SUBAGENTS_DIR", ".agents")
HOOKS_PATH = os.getenv("AGENT_HOOKS", "hooks.json")
APPROVAL_MODE = os.getenv("AGENT_APPROVAL", "auto")  # auto=哨兵自动拦截；ask=危险/警告操作询问开发者

# 工作目录（agent 在此目录内读写文件、执行命令、git 操作）
PROJECT_DIR = os.getenv("AGENT_PROJECT_DIR", os.getcwd())
# 项目记忆文件（每次启动自动读入，等价 Claude Code 的 CLAUDE.md / AGENTS.md）
AGENTS_FILE = os.getenv("AGENT_AGENTS_FILE", "AGENTS.md")
# 项目路线图（编排器维护的「下一步」清单，避免 agent 干完活迷失方向）
ROADMAP_PATH = os.getenv("AGENT_ROADMAP", "roadmap.md")
# 会话名（多会话/跨会话 @ 通信用）
SESSION_NAME = os.getenv("AGENT_SESSION", "default")
