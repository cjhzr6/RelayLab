"""pytest 公共隔离：所有数据路径指向临时目录，绝不碰真实用户数据、不发真实 API 请求。

在 import config 之前设置环境变量（config 用 load_dotenv(override=False)，
已有环境变量优先），保证：
- 记事本 / 任务 / 记忆 / 路线图 / 潜意识 / trace 全部落在临时目录；
- DEEPSEEK_API_KEY 用假值，任何漏网的模型调用都会立即失败而不是花钱。
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="lwc_v2_test_"))

_ENV = {
    "DEEPSEEK_API_KEY": "dummy-test-placeholder",
    "DEEPSEEK_BASE_URL": "http://127.0.0.1:9/v1",
    "AGENT_PROJECT_DIR": str(_TMP),
    "AGENT_AGENTS_FILE": "AGENTS.md",
    "AGENT_NOTEBOOK": str(_TMP / "notepad.md"),
    "AGENT_TASKS": str(_TMP / "tasks.md"),
    "AGENT_MEMORY": str(_TMP / "memory.json"),
    "AGENT_ROADMAP": str(_TMP / "roadmap.md"),
    "AGENT_SUBCONSCIOUS": str(_TMP / "subconscious.jsonl"),
    "AGENT_LONG_MEMORY": str(_TMP / "long_memory.json"),
    "AGENT_EPISODES": str(_TMP / "episodes.md"),
    "AGENT_MEMORY_ARCHIVE": str(_TMP / "memory_archive"),
    "AGENT_SENTINEL_AUDIT": str(_TMP / "sentinel_audit.jsonl"),
    "AGENT_TRACE_PATH": str(_TMP / "traces.jsonl"),
    "AGENT_STATE_DB": str(_TMP / "state.db"),
    "AGENT_HOOKS": str(_TMP / "hooks.json"),
    "AGENT_SUBAGENTS_DIR": str(_TMP / "agents"),
    "AGENT_MCP_CONFIG": str(_TMP / "mcp_servers.json"),
    "AGENT_APPROVAL": "auto",
    "AGENT_SLEEP_IDLE": "999999",
}
for _k, _v in _ENV.items():
    os.environ[_k] = _v

(_TMP / "AGENTS.md").write_text("测试项目记忆：仅用于 pytest。\n", encoding="utf-8")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_sessions(monkeypatch):
    """所有用例的会话目录都指向临时目录：绝不往真实 sessions/ 里生成测试会话。"""
    import sessions
    monkeypatch.setattr(sessions, "ROOT", str(_TMP / "sessions"))
    yield
