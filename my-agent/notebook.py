"""记事本、任务清单、可折叠记忆（摘要 + 可召回全文）。

- Notepad：高优先级日志，记录灵感 / 踩坑 / 重要结论，始终注入上下文顶部。
- TaskList：智能体维护自己的 TODO。
- MemoryStore：可折叠记忆（S3 起落 SQLite `memory_items`，事务化、多实例并发不丢条目），
  每个条目保存 [摘要, 全文]，可 recall 展开 / collapse 折叠。
"""
import json
import os
import time

import config
import store


def _ts():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Notepad:
    """高优先级日志。"""

    def __init__(self, path):
        self.path = path

    def add(self, text, kind="note"):
        """kind: note 普通 / idea 灵感 / pitfall 踩坑"""
        markers = {"note": "📌", "idea": "💡", "pitfall": "⚠️"}
        m = markers.get(kind, "📌")
        line = f"{_ts()} {m} {text.strip()}\n"
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line)
        return f"已记录：{m} {text.strip()}"

    def read(self):
        if not os.path.exists(self.path):
            return ""
        with open(self.path, "r", encoding="utf-8") as f:
            return f.read().strip()

    def tail(self, n=20):
        lines = self.read().splitlines()
        return "\n".join(lines[-n:]) if lines else ""


class TaskList:
    """任务清单。"""

    def __init__(self, path):
        self.path = path

    def set(self, tasks):
        """tasks: list[dict] 形如 [{"id","title","status"}]，也接受 JSON 字符串。"""
        if isinstance(tasks, str):
            try:
                tasks = json.loads(tasks)
            except json.JSONDecodeError:
                tasks = [{"id": str(i), "title": t, "status": "todo"}
                         for i, t in enumerate(tasks.splitlines()) if t.strip()]
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(tasks, f, ensure_ascii=False, indent=2)
        return f"任务清单已更新（{len(tasks)} 项）"

    def read(self):
        if not os.path.exists(self.path):
            return "（空）"
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        lines = []
        for i, t in enumerate(data, 1):
            if isinstance(t, dict):
                status = t.get("status", "todo")
                lines.append(f"{i}. [{status}] {t.get('title', t.get('id', ''))}")
            else:
                lines.append(f"{i}. {t}")
        return "\n".join(lines) if lines else "（空）"


class MemoryStore:
    """可折叠记忆：summary 常驻上下文（形如 > key：一句话），recall 展开全文。

    S3 起数据落在 `state.db` 的 `memory_items` 表：写入是事务级，多个实例（主智能体、
    子代理、后台会话）并发 add 不会互相覆盖；`path` 仅用于一次性导入旧 `memory.json`。
    """

    def __init__(self, path=None):
        self.path = path or config.MEMORY_PATH
        if self.path:
            try:
                store.import_memory_json_once(self.path)
            except Exception:  # noqa: BLE001  迁移失败不能拖垮启动，旧文件保留
                pass

    def add(self, key, summary, full):
        store.memory_upsert(key, summary, full)
        return key

    def add_auto(self, summary, full):
        """事务内分配 key（并发安全），返回实际 key。"""
        return store.memory_add_auto(summary, full)

    def recall(self, key):
        e = store.memory_get(key)
        return e["full"] if e else f"未找到记忆条目：{key}"

    def collapse(self, key):
        e = store.memory_get(key)
        return e["summary"] if e else f"未找到记忆条目：{key}"

    def keys(self):
        return store.memory_keys()

    def summary_lines(self):
        return [f"> {e['key']}：{e['summary']}" for e in store.memory_all()]

    def entries(self):
        """全部条目（key/summary/full），供 UI 折叠展示。"""
        return store.memory_all()


class Roadmap:
    """项目路线图：编排器维护的「下一步」清单，让 agent 不迷失方向。"""

    def __init__(self, path):
        self.path = path

    def set(self, items):
        if isinstance(items, str):
            items = [x.strip() for x in items.splitlines() if x.strip()]
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        return f"路线图已更新（{len(items)} 条）"

    def read(self):
        if not os.path.exists(self.path):
            return "（空）"
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return "\n".join(f"- {x}" for x in data) if data else "（空）"
