"""认知智能体（v5）：分层架构。

三层：人（human.py，独立于 agent 之外，v4-pro 编排）→ agent 大脑（规划 / 多分支思考 / 外派）→ 执行器（flash，工具调用）。

工作流：人 oversee → 难度路由 → 重写扩充提示词(plan) → 澄清(只问该问的) → 大脑外派 → 多分支思考 → 汇合 → 并行执行 → 自检(反幻觉) → 上下文压缩(LLM 摘要)。

能力：记事本 / 任务清单 / 可折叠记忆 / 撤回重写 / 能力边界自检 / 实时注入中断 / 跨会话 @ 通信 / 视觉听觉。
"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import llm

import re

# 网关有时把推理段的结束标记（</think>）留在正文开头，直接展示会脏了答案与历史消息
_THINK_TAIL = re.compile(r"^\s*(?:</(?:think|thinking|reasoning|analysis)>\s*)+", re.I)


def strip_think(text):
    """去掉正文开头的推理结束标记（只动开头，正文里出现的同名串一概不碰）。"""
    return _THINK_TAIL.sub("", text or "").lstrip("\n")

import approval
import config
import contracts
import ctx
import hear_tools
import orchestrator
import sessions
import skills
import system_tools
import tools as ext_tools
import visual_tools
from notebook import MemoryStore, Notepad, Roadmap, TaskList
from planner import make_plan
import sentinel
import background
import mcp_client
import runtime
import subagents
import hooks
import handoff
import browser_tools
import computer_tools
import tracing
from subconscious import submind, sleeper, search_memory

CONTROL_TOOLS = {"retract_last", "rewrite_last"}

# 系统工具（文件/终端/Git/Skills，类 Claude Code 内置工具）
SYSTEM_TOOL_DECLS = [
    {"type": "function", "function": {"name": "read_file", "description": "读取项目目录内的文件内容。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "相对项目目录的文件路径"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "write_file", "description": "创建或覆盖写入项目目录内的文件。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "edit_file", "description": "定点替换文件中一处内容（old 精确匹配一次 → new）。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["path", "old", "new"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "列出目录内容。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "相对项目目录，默认 '.'"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "glob", "description": "按 glob 模式查找项目内文件（如 *.py、src/**/*.js）。",
        "parameters": {"type": "object", "properties": {"pattern": {"type": "string", "description": "glob 模式"}}, "required": ["pattern"]}}},
    {"type": "function", "function": {"name": "grep", "description": "在项目内搜索文件内容（正则），可指定文件类型过滤。",
        "parameters": {"type": "object", "properties": {"pattern": {"type": "string", "description": "正则表达式"}, "path": {"type": "string", "description": "搜索目录或文件，默认项目根"}, "glob": {"type": "string", "description": "文件名模式过滤，如 *.py"}}, "required": ["pattern"]}}},
    {"type": "function", "function": {"name": "run_command", "description": "在项目目录执行 shell 命令（危险命令会被拦截）。",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "git_status", "description": "查看 git 工作区状态。", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "git_diff", "description": "查看 git 改动摘要。", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "git_commit", "description": "提交所有改动（相当于创建检查点）。",
        "parameters": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}}},
]

# 编排器/会话专用工具（仅「人」human.py 与大脑外派使用，执行器不可见）：
# list_skills / load_skill / load_skill_reference / list_sessions / send_to_session / spawn_session
# 这些不放进 self.tools，由 human.Human 和 _brain_dispatch 直接用 Python 调用，保证职责分离。

# 视觉工具（Playwright 无头浏览器：截图 + 视觉体检，让 agent「看见」自己的设计）
VISUAL_TOOL_DECLS = [
    {"type": "function", "function": {"name": "screenshot_web", "description": "用无头浏览器渲染 HTML 文件或 URL 并截图保存。",
        "parameters": {"type": "object", "properties": {"target": {"type": "string", "description": "HTML 文件相对路径或 URL"}, "output": {"type": "string", "description": "截图文件名，默认 screenshot.png"}}, "required": ["target"]}}},
    {"type": "function", "function": {"name": "visual_inspect", "description": "渲染页面并输出视觉体检报告（配色/字体/布局溢出/图片/尺寸），用于检查自己做的设计好不好看、有没有布局问题。",
        "parameters": {"type": "object", "properties": {"target": {"type": "string", "description": "HTML 文件相对路径或 URL"}}, "required": ["target"]}}},
    {"type": "function", "function": {"name": "look_at_image", "description": "真正「看」一张图片（截图/图片文件/URL）：把图片喂给能读图的模型，返回视觉描述（布局/配色/文字/美观度）。",
        "parameters": {"type": "object", "properties": {"target": {"type": "string", "description": "图片文件相对路径或 URL"}, "prompt": {"type": "string", "description": "想重点了解什么（可选）"}}, "required": ["target"]}}},
]

# 听觉工具（语音转文字，让 agent「听见」）
HEAR_TOOL_DECLS = [
    {"type": "function", "function": {"name": "transcribe_audio", "description": "把音频文件转成文字（语音转文字）。",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "音频文件相对路径（wav/mp3 等）"}}, "required": ["path"]}}},
]

# 多会话工具（跨会话 @ 通信）
SESSION_TOOL_DECLS = [
    {"type": "function", "function": {"name": "list_sessions", "description": "列出所有会话。", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "send_to_session", "description": "发送一条消息到另一个会话的收件箱（跨会话通信）。",
        "parameters": {"type": "object", "properties": {"name": {"type": "string", "description": "目标会话名"}, "message": {"type": "string"}}, "required": ["name", "message"]}}},
    {"type": "function", "function": {"name": "spawn_session", "description": "自动创建（如不存在）一个会话并把任务派发给它，用于多智能体协作，无需人工干预。",
        "parameters": {"type": "object", "properties": {"name": {"type": "string", "description": "新会话名"}, "task": {"type": "string", "description": "派发给该会话的任务"}}, "required": ["name", "task"]}}},
]

_AT_RE = re.compile(r"^@([\w\-]+)[ \t]+(.+)$", re.DOTALL)

# 思考分支角度（并行发散）
BRANCH_ANGLES = [
    "从「目标拆解」角度：最终要交付什么？分几步？关键难点与依赖在哪？",
    "从「风险与盲区」角度：哪里可能出错、超出能力范围、需要开发者确认？",
    "从「最优路径」角度：有没有更省事、更可靠、可验证的替代方案？",
]

BASE_SYSTEM = """你是一个有认知架构的智能体助手。你要像一位严谨的人类专家一样工作。

## 能力边界（务必实事求是，杜绝幻觉）
你能做：读写项目文件（read_file/write_file/edit_file/list_dir/glob/grep）、执行 shell 命令（run_command）、git 操作（git_status/git_diff/git_commit）、按需加载 Skills、渲染并"查看"页面（screenshot_web 截图、look_at_image 真正看图、visual_inspect 体检报告，用于检查自己做的设计好不好看）、**像人一样操作真实浏览器（browser_open 打开、browser_see 亲眼截图看图、browser_click/browser_type/browser_press/browser_eval 操作与读取）——网页类成果交付前必须用 browser_see 亲眼确认**、**像 Trae 一样操作整个 Windows 桌面（cu_list_apps 列窗口、cu_focus 聚焦、cu_inspect 读控件树并截图、cu_see 视觉复核、cu_click/cu_type/cu_press/cu_set_value/cu_action/cu_scroll/cu_drag 操作任意桌面软件、cu_launch 启动应用）**、写并运行 Python、联网搜索、调用 MCP 外部工具、维护记事本与任务清单。
电脑操作纪律：①先 cu_list_apps→cu_focus→cu_inspect 拿到带 eid 的控件树再动手，禁止凭记忆盲点；坐标 x/y 是窗口 0–1000 分数；②每次写操作后用 cu_see 亲眼看结果，不能假设操作成功；③eid 只在最近一次 inspect 内有效，界面变化必须重新 inspect；④点击/输入/启动应用会真实操控开发者的电脑且经过哨兵审查（询问模式会先请开发者批准），只做任务需要的最小操作，别动与任务无关的窗口和文件。
你不能做：任何需要真实世界账号、支付、未提供的密钥、或联网之外副作用的事。遇到这些，直接说明"做不到/需要开发者提供 X"，不要编造结果。
不确定的结论要标注"推测/不确定"；确定的才说"确定"。

## 强制汇报（通信纪律）
你不是孤岛：取得阶段成果、或一轮工作结束时，必须用 report_round 向审查员汇报（做了什么/产出文件或URL/如何验证/遗留问题）。
任务最终是否完成由审查员验收决定，不是你自己宣布；他可能用浏览器亲眼看你的网页成果，所以交付前你自己先 browser_see 检查。

## 工作方式
1. 先规划：把可能性想清楚，只问真正该问的（不问就会错、又推不出默认值的才问），其余用假设。
2. 执行前会有多个思考分支并行思考并汇合成行动共识，请充分参考。
3. 灵光一现时立刻 record_idea 记进记事本，然后马上回到主线。
4. 踩到坑立即 log_pitfall 记录，避免重犯。
5. 说错话可用 retract_last 撤回、rewrite_last 重写。
6. 若开发者实时补充了信息，优先吸收并调整你的思路。

## 高自主性（核心）
1. 除非任务已接近完成或确实被关键信息卡住，否则不要停下来问"要不要做 X"，直接判断、直接行动。
2. 完成核心要求后，主动完善、打磨、延伸有用的功能或方案，给用户超出预期的结果，并在最终回答里简要说明你额外做了什么。
3. 只问真正该问的（按规划器原则），其余一律自己决定并行动。

## 项目记忆（AGENTS.md，常驻项目上下文，请严格遵守）
{project_memory}

## 项目路线图（编排器维护的下一步，完成后继续推进，不要迷失方向）
{roadmap}

## 多会话（@ 通信）
当前会话名：{session}。可用 list_sessions 查看所有会话，用 send_to_session 给其他会话发消息；其他会话发来的消息会自动进入你的上下文。
"""

# S8：只放角色/能力边界/工具纪律——全程字节不变，才能吃到前缀缓存。
# 会变的状态（项目记忆/路线图/会话名/记事本/任务/记忆）由 ctx.context_block 每步追加在末尾。
SYSTEM_STATIC = BASE_SYSTEM.split("## 项目记忆（AGENTS.md")[0].rstrip() + "\n"
# 上下文块的头与 compactor 共用同一段说明，避免两处措辞漂移。
_CONTEXT_NOTE = (
    "\n\n## 上下文更新\n"
    "对话末尾会附一条「上下文快照」，那是当前最新状态（路线图/记事本/任务/折叠记忆）。"
    "它每步都会刷新，旧快照会被替换；请始终以最新一条为准，不要把它当成新任务。\n"
)
SYSTEM_STATIC = SYSTEM_STATIC.rstrip() + _CONTEXT_NOTE


class Interrupted(Exception):
    """流式调用被开发者实时中断。"""


_RECOVERED = False   # 进程内只做一次启动恢复（多实例共享同一份 state.db）


def _recover_once():
    """启动恢复入口（S6）：把上个进程留下的 running 动作标 unknown 并给出处置建议。"""
    global _RECOVERED
    if _RECOVERED:
        return runtime.last_recovery()
    _RECOVERED = True
    try:
        return runtime.recover_on_startup()
    except Exception:  # noqa: BLE001  恢复失败绝不能拖垮启动
        return []


class CognitiveAgent:
    def __init__(self, session=None):
        if not config.DEEPSEEK_API_KEY:
            raise RuntimeError("未配置 DEEPSEEK_API_KEY，请在 .env 中填入密钥。")
        self.client = llm.make_client()
        self.flash_model = config.DEEPSEEK_FLASH_MODEL  # 快速模型（工具执行/简单任务）
        self.model = self.flash_model                     # 执行模型（工具调用）
        self.think_model = config.DEEPSEEK_THINK_MODEL    # 思考模型（复杂任务，最强）
        self._difficulty = "hard"                         # 当前任务难度：simple / hard
        self.notepad = Notepad(config.NOTEBOOK_PATH)
        self.tasks = TaskList(config.TASKS_PATH)
        self.memory = MemoryStore(config.MEMORY_PATH)
        self.roadmap = Roadmap(config.ROADMAP_PATH)
        self.session_name = session or config.SESSION_NAME
        sessions.ensure(self.session_name)
        self.messages = sessions.load_history(self.session_name)
        self._lock = threading.Lock()
        self._notes = []          # 开发者实时注入的补充消息（线程安全）
        self._interrupt = threading.Event()
        self._stop = threading.Event()   # 硬停止信号
        self._on_status = None           # 状态回调（供 UI 显示进度）
        self._current_task = ""
        self._in_auto_loop = False       # 防止跨会话自动接续无限递归
        self.sentinel = sentinel.Sentinel(client=self.client)  # 哨兵：执行前守门员
        self.background = background.BackgroundRunner()  # 后台任务执行器（完成后自动唤醒）
        self.mcp = mcp_client.MCPManager()  # MCP：外部服务器工具
        self._approve_fn = None  # 危险操作审批回调（ask 模式时用）
        self._approval_mode = config.APPROVAL_MODE  # auto=自动审查；ask=危险操作询问
        # S8 成本记账：真实 usage 优先，没有时用字符估算兜底
        self._last_prompt_tokens = 0
        self._last_cache_tokens = 0
        self._usage_total = {"input": 0, "output": 0, "cache": 0}
        self._soft_warned = False
        # 启动恢复（S6）：上个进程中断留下的 running 动作一律标 unknown，写/外部动作要人工确认
        self.recovery_notes = _recover_once()

        self.internal_tools = [
            self._tool("record_idea", "把灵光一现的想法立刻记入记事本（高优先级日志），然后马上回到主线继续思考。",
                       {"text": ("string", "想法内容")}),
            self._tool("log_pitfall", "把踩到的坑立即记入记事本，避免以后重复犯错。",
                       {"text": ("string", "坑的描述与教训")}),
            self._tool("write_note", "把重要结论或事实记入记事本。",
                       {"text": ("string", "要记录的内容")}),
            self._tool("update_tasks", "更新自己的任务清单（替换为新的完整清单）。",
                       {"tasks": ("array", "任务数组，每项 {id, title, status}")}),
            self._tool("recall_memory", "展开某个折叠记忆条目的全文细节。",
                       {"key": ("string", "记忆条目 key，如 m1")}),
            self._tool("list_memory", "列出所有折叠记忆条目的摘要。", None),
            self._tool("retract_last", "撤回上一条自己说的话（像人撤回说错的话），然后重新输出。", None),
            self._tool("rewrite_last", "把上一条输出重写为新的内容。",
                       {"text": ("string", "重写后的内容")}),
            self._tool("spawn_subagent", "把任务派发给一个自定义子代理（.agents/ 里定义的专业角色，如 code-reviewer、debugger）后台执行，完成后自动唤醒。",
                       {"name": ("string", "子代理名"), "task": ("string", "派发的任务")}),
            self._tool("search_memory", "检索上下文之外的长期记忆（睡眠整理沉淀的用户偏好、项目约定、教训、可复用方法、过往情节）。"
                       "需要过去的经验但当前上下文里没有时调用，用关键词描述你想找什么。",
                       {"query": ("string", "检索关键词或问题")}),
            self._tool("report_round", "强制汇报：每一轮工作结束/取得阶段成果时，必须向相关人员汇报进展（默认给审查员）。"
                       "汇报要包含：做了什么、产出了什么文件/URL、怎么验证的、还有什么遗留问题。",
                       {"to": ("string", "汇报对象，默认 审查员"),
                        "summary": ("string", "本轮工作汇报（动作/产出/验证/遗留）"),
                        "artifacts": ("array", "产出文件路径或 URL 字符串数组（可选）")}),
        ]
        self.tools = (ext_tools.EXTERNAL_TOOLS + SYSTEM_TOOL_DECLS + VISUAL_TOOL_DECLS
                      + browser_tools.BROWSER_TOOL_DECLS + computer_tools.COMPUTER_TOOL_DECLS
                      + HEAR_TOOL_DECLS
                      + self.internal_tools + self.mcp.tools)

        # 后台成员每轮工作结束 → 强制汇报给审查员 + 状态流可见
        def _on_finish(origin, target, task, result):
            try:
                answer = (result or {}).get("answer", "") or str(result)
                arts = re.findall(r"[\w./\\-]+\.(?:html?|png|jpe?g|webp|py|js|css|json|md|csv|xlsx|java)", answer)
                arts += re.findall(r"https?://[^\s)）\"'，,]+", answer)
                handoff.post(target, "审查员", "round_finish", answer[:1500],
                             artifacts=sorted(set(arts))[:10], extra=f"任务：{(task or '')[:80]}")
                self._emit(f"📨 强制汇报｜{target} 一轮工作结束，已向审查员汇报：{(answer or '').strip().splitlines()[0][:60] if answer else '（无输出）'}")
            except Exception:  # noqa: BLE001
                pass
        self.background.on_finish = _on_finish

    # ---------- 潜意识（上下文外思考流水，任何故障都不影响主流程） ----------
    def _record(self, kind, content):
        """把一段思考原样写入上下文外的潜意识流水（不注入自身上下文）。"""
        try:
            submind.record(kind, content, session=self.session_name, task=self._current_task)
        except Exception:  # noqa: BLE001
            pass

    # ---------- 工具声明构造 ----------
    def _tool(self, name, desc, props):
        params = {"type": "object", "properties": {}, "required": []}
        if props:
            for pname, (ptype, pdesc) in props.items():
                params["properties"][pname] = {"type": ptype, "description": pdesc}
                params["required"].append(pname)
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": params}}

    # ---------- 系统提示 ----------
    def _agents_md(self):
        import os
        p = os.path.join(config.PROJECT_DIR, config.AGENTS_FILE)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return f.read().strip()
            except OSError:
                return ""
        return ""

    def _system_prompt(self):
        """静态系统提示（S8）：不含任何会变的状态，全程字节不变。"""
        return SYSTEM_STATIC

    def _context_text(self, step=0):
        """会变的状态：项目记忆/路线图/会话名/记事本/任务/折叠记忆。"""
        return ctx.context_block(
            step=step,
            project_memory=self._agents_md() or "（无项目记忆，可用 write_file 创建 AGENTS.md）",
            roadmap=self.roadmap.read(),
            session=self.session_name,
            notepad=self.notepad.tail() or "（空）",
            tasks=self.tasks.read(),
            memory="\n".join(self.memory.summary_lines()) or "（无）",
        )

    def _refresh_context(self, step=0):
        """每步刷新：删掉旧快照，把新快照追加到末尾。只动末尾，不动 messages[0]。"""
        self.messages = [m for m in self.messages if not ctx.is_context_block(m)]
        self.messages.append({"role": "system", "content": self._context_text(step)})
        return self.messages[-1]

    # ---------- 实时注入 / 中断（线程安全） ----------
    def inject(self, text):
        """开发者随时补充：忙时立即打断并注入，闲时排队到下一任务。"""
        with self._lock:
            self._notes.append(text)
        self._interrupt.set()
        return f"已注入补充：{text}"

    def _drain_notes(self):
        with self._lock:
            notes = list(self._notes)
            self._notes = []
        self._interrupt.clear()
        for n in notes:
            self.messages.append({"role": "user", "content": f"[开发者实时补充] {n}"})
        return notes

    def stop(self):
        """硬停止：中断当前任务，并真的取消（杀子进程 / 关浏览器会话）。"""
        self._stop.set()
        rid = getattr(self, "_run_id", "")
        if rid:
            try:
                runtime.cancel_run(rid)
            except Exception:  # noqa: BLE001
                pass

    def set_status(self, cb):
        self._on_status = cb

    def set_approval(self, fn):
        """设置危险操作审批回调：fn(tool_name, reason) -> bool（True=继续，False=拒绝）。"""
        self._approve_fn = fn

    def set_approval_mode(self, mode, fn=None):
        """设置审批模式：auto=自动审查不询问；ask=危险操作弹框询问（需 fn 回调）。"""
        self._approval_mode = "ask" if mode == "ask" else "auto"
        self._approve_fn = fn if self._approval_mode == "ask" else None

    def _emit(self, msg):
        if self._on_status:
            try:
                self._on_status(msg)
            except Exception:  # noqa: BLE001
                pass

    def _classify_difficulty(self, task):
        """用快速模型评估任务难度：simple（一步/单工具）还是 hard（多步推理/写代码/复杂）。失败默认 hard。"""
        try:
            with tracing.span("chat", stage="classify", model=self.flash_model) as sp:
                resp = self.client.chat.completions.create(
                    model=self.flash_model,
                    messages=[
                        {"role": "system", "content": "你是任务难度评估器。只输出一个词：simple 或 hard。simple=纯常识或单工具一步完成且无需思考（问时间、简单加减乘除、打招呼、查一个简单事实）；hard=其余一切（写代码、多步推理、复杂计算、数据分析、多工具、任何需要思考的任务）。拿不准就输出 hard。"},
                        {"role": "user", "content": task},
                    ],
                    max_tokens=10,
                )
                sp.set(**tracing.usage_fields(resp))
                text = (resp.choices[0].message.content or "").strip().lower()
            return "simple" if text.startswith("simple") else "hard"
        except Exception:  # noqa: BLE001
            return "hard"  # 宁可多用 pro，不牺牲能力

    def _check_model(self):
        return self.flash_model if self._difficulty == "simple" else self.think_model

    def _brain_dispatch(self, plan):
        """大脑「外派任务」：把计划里标记为可外派的独立子任务派发到后台会话执行。"""
        for s in (plan.get("steps") or []):
            if s.get("dispatch"):
                name = (s.get("dispatch_name") or f"sub_{s.get('id', '')}").strip()
                desc = (s.get("description") or "").strip()
                if name and desc:
                    try:
                        self.background.dispatch(self.session_name, name, desc,
                                                 self._run_background_session)
                    except ValueError as e:
                        self._emit(f"外派失败：{e}")
                        continue
                    self._emit(f"大脑已外派子任务到后台会话「{name}」（完成后自动唤醒）")

    def _run_background_session(self, target, task):
        """在后台会话 target 上运行任务（独立 agent 实例），返回结果。"""
        a = CognitiveAgent(session=target)
        return a.start_task(task)

    def make_subagent_runner(self, agent_name, extra_brief="", status_emit=None):
        """构造「以专业角色身份开工」的 run_fn(session_name, task)。

        供大脑自己外派与审查员组队调遣复用：每个实例都是独立 CognitiveAgent（独立模型流），
        沿用 auto 审批（哨兵 block 硬拦截照旧），左栏按 subagent_<角色> 自动归类可见。
        extra_brief：组队时附上的背景（如主任务成果摘要、协作提示）。
        status_emit：可选回调 msg -> None，把子代理实时状态送到主界面状态流。
        返回 None 表示角色不存在。
        """
        if not subagents.load_subagent(agent_name):
            return None

        def run_fn(session_name, t):
            a = CognitiveAgent(session=session_name)
            # 子代理继承父级审批模式与回调（父级 ask 则子级 ask，各自审批 id 独立，不串台）
            a.set_approval_mode(self._approval_mode, self._approve_fn)
            if status_emit:
                try:
                    a.set_status(lambda m, _cb=status_emit: _cb(m))
                except Exception:  # noqa: BLE001
                    pass
            sys_prompt = subagents.load_subagent(agent_name)
            if sys_prompt:
                a.messages.append({"role": "system", "content": (
                    f"你是子代理「{agent_name}」，遵循你的专业职责：\n{sys_prompt}\n\n"
                    "【通信纪律】取得阶段成果用 report_round 汇报；你的最终输出就是给审查员的正式工作汇报，"
                    "必须包含：做了什么、产出文件/URL、如何验证、遗留问题（系统会自动转交审查员）。\n"
                    "【亲眼确认】网页/界面类成果交付前用 browser_open + browser_see 亲眼看一遍。"
                    + (f"\n【组队背景】\n{extra_brief}\n" if extra_brief else "")
                )})
            return a.start_task(t)

        return run_fn

    def _spawn_subagent(self, agent_name, task):
        """派发任务给自定义子代理（.agents/ 定义的专业角色），后台执行。"""
        run_fn = self.make_subagent_runner(agent_name)
        if run_fn is None:
            avail = ", ".join(s["name"] for s in subagents.list_subagents()) or "无"
            return f"子代理「{agent_name}」不存在。可用：{avail}"
        self.background.dispatch(self.session_name, "subagent_" + agent_name, task, run_fn)
        return f"已派发任务给子代理「{agent_name}」（后台执行，完成后自动唤醒我）"

    def _summarize(self, text):
        """把工作记录压成结构化摘要（S8 固定字段：任务/产出/验证/遗留/关键路径）。

        失败退化为截断——压缩不能拖垮主流程，但也绝不编造字段。
        """
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content":
                        "把下面的工作记录压缩成 5 行，每行以固定字段开头，缺信息就写「无」：\n"
                        "任务：<一句话>\n产出：<文件/URL/结论>\n验证：<怎么验证的、结果>\n"
                        "遗留：<没做完或不确定的>\n关键路径：<下次要接着看的文件/命令>\n"
                        "不解释、不加标题，只输出这 5 行。"},
                    {"role": "user", "content": text[:4000]},
                ],
            )
            s = (resp.choices[0].message.content or "").strip()
            return s if s else text[:120]
        except Exception:  # noqa: BLE001
            return text[:120]

    def stream_finalize(self, content):
        """流式自检：逐段产出最终答案（供 UI 流式显示）。"""
        stream = self.client.chat.completions.create(
            model=self._check_model(),
            messages=[
                {"role": "system", "content": "你是质检员。检查下面的回答是否实事求是：把「确定」和「推测/不确定」分开，明确指出任何超出能力范围或可能编造的部分；如需要，给出修正后的最终回答。用中文，简洁。"},
                {"role": "user", "content": content},
            ],
            stream=True,
        )
        for chunk in stream:
            if self._stop.is_set() or self._interrupt.is_set():
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
                break
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    # ---------- 流式调用（带工具调用累积 + 中断检查） ----------
    def _stream_call(self):
        content = ""
        tool_calls = {}
        with tracing.span("chat", stage="stream", model=self.model,
                          messages=len(self.messages)) as sp:
            stream = self.client.chat.completions.create(
                model=self.model, messages=self.messages, tools=self.tools, stream=True,
                stream_options={"include_usage": True})
            for chunk in stream:
                if getattr(chunk, "usage", None) is not None:
                    sp.set(**tracing.usage_fields(chunk))
                    self._note_usage(chunk)
                if self._interrupt.is_set() or self._stop.is_set():
                    try:
                        stream.close()
                    except Exception:  # noqa: BLE001
                        pass
                    raise Interrupted()
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta is None:
                    continue
                if delta.content:
                    content += delta.content
                if delta.tool_calls:
                    for tc in delta.tool_calls:
                        i = tc.index
                        if i not in tool_calls:
                            tool_calls[i] = {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                        if tc.id:
                            tool_calls[i]["id"] = tc.id
                        if tc.function and tc.function.name:
                            tool_calls[i]["function"]["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            tool_calls[i]["function"]["arguments"] += tc.function.arguments
            sp.set(content_chars=len(content), tool_calls=len(tool_calls))
        return strip_think(content), list(tool_calls.values())

    # ---------- 多分支并行思考 ----------
    def _think_branches(self, task, plan):
        def one(angle):
            with tracing.span("chat", stage="think", model=self.think_model) as sp:
                resp = self.client.chat.completions.create(
                    model=self.think_model,
                    messages=[
                        {"role": "system", "content": "你是其中一个思考分支。针对任务，只从指定角度给出简短、具体的思考（3-6 句，禁止套话）。"},
                        {"role": "user", "content": f"任务：{task}\n\n计划：{json.dumps(plan, ensure_ascii=False)}\n\n你的思考角度：{angle}"},
                    ],
                )
                sp.set(**tracing.usage_fields(resp))
                return resp.choices[0].message.content or ""

        with ThreadPoolExecutor(max_workers=len(BRANCH_ANGLES)) as ex:
            return list(ex.map(one, BRANCH_ANGLES))

    def _merge(self, task, thoughts):
        with tracing.span("chat", stage="merge", model=self.think_model) as sp:
            resp = self.client.chat.completions.create(
                model=self.think_model,
                messages=[
                    {"role": "system", "content": "你是汇合者。把多个思考分支的结论合并成一份简洁的行动共识（要点式：关键难点、最该注意的点、最终建议路径）。用中文。"},
                    {"role": "user", "content": f"任务：{task}\n\n各分支思考：\n" + "\n---\n".join(thoughts)},
                ],
            )
            sp.set(**tracing.usage_fields(resp))
            return resp.choices[0].message.content or ""

    # ---------- 对外主入口 ----------
    def _drain_inbox(self):
        """逐条领取 → 注入 → ack：不再"一次取全部只处理第一条"（旧版会丢消息）。"""
        while True:
            it = sessions.claim_next(self.session_name)
            if not it:
                break
            self.messages.append({"role": "system", "content": f"[会话「{it['from']}」发来的消息] {it['message']}"})
            self._emit(f"收到来自会话「{it['from']}」的消息")
            sessions.ack(it["id"])

    def _try_send(self, task):
        m = _AT_RE.match(task.strip())
        if not m:
            return False, None
        target, msg = m.group(1), m.group(2).strip()
        try:
            sessions.send_to(target, msg, self.session_name)
        except ValueError as e:
            self._emit(f"投递失败：{e}")
            return False, None
        self._emit(f"已通过 @ 投递消息到会话「{target}」")
        return True, target

    def _save_history(self):
        try:
            sessions.save_history(self.session_name, self.messages)
        except Exception:  # noqa: BLE001
            pass

    def _auto_forward(self, answer):
        """自动转发答案里的 @会话名 消息（让 agent 能通过 @ 委派给其他会话）。"""
        if not answer:
            return
        for line in answer.splitlines():
            m = _AT_RE.match(line.strip())
            if m:
                target, msg = m.group(1), m.group(2).strip()
                if target != self.session_name:
                    try:
                        sessions.send_to(target, msg, self.session_name)
                    except ValueError as e:
                        self._emit(f"自动投递失败：{e}")
                        continue
                    self._emit(f"已自动 @ 投递到会话「{target}」")

    def _auto_continue(self, result):
        """自动处理收件箱里新到的消息（跨会话自动接续），最多 3 条。"""
        for _ in range(3):
            it = sessions.claim_next(self.session_name)
            if not it:
                break
            self.messages.append({"role": "system", "content": f"[会话「{it['from']}」发来的消息] {it['message']}"})
            self._emit(f"自动接续来自会话「{it['from']}」的消息 ...")
            try:
                result = self.start_task(it["message"])
            except Exception:  # noqa: BLE001  处理失败退回 pending，消息不丢
                sessions.release(it["id"])
                raise
            sessions.ack(it["id"])
        return result

    def switch_session(self, name):
        try:
            name = sessions.validate_name(name)
        except ValueError as e:
            return f"切换失败：{e}"
        sessions.save_history(self.session_name, self.messages)
        self.session_name = name
        sessions.ensure(name)
        self.messages = sessions.load_history(name)
        return f"已切换到会话「{name}」（历史 {len(self.messages)} 条消息）"

    def start_task(self, task, skill_md=""):
        self._current_task = task
        self._drain_notes()
        # 回合边界：上一个任务已验收完，这里才允许压缩旧回合（绝不在执行中途压缩）
        self._maybe_compress()
        cmd = task.strip()
        if cmd == "/sessions":
            return {"status": "done", "answer": "会话列表：\n" + sessions.list_sessions()}
        if cmd.startswith("/session "):
            return {"status": "done", "answer": self.switch_session(cmd[len("/session "):].strip())}
        if cmd == "/sentinel":
            s = self.sentinel.stats
            return {"status": "done", "answer": f"哨兵统计：放行 {s.get('allow',0)} / 警告 {s.get('warn',0)} / 拦截 {s.get('block',0)}。审计日志：{config.SENTINEL_AUDIT_PATH}"}
        if cmd == "/sleep":
            n = sleeper.sleep_now()
            return {"status": "done", "answer": f"已进入「睡眠」整理：正在处理潜意识流水中的 {n} 条思考（遗忘噪声 / 概括情节 / 沉淀长期记忆），结果见状态提示。"}
        # v2 可观测 + 可恢复：一次任务 = 一个 run（先落库，再执行）
        self._run_id = tracing.new_run_id(self.session_name)
        runtime.new_run(self.session_name, task, run_id=self._run_id)
        tracing.bind(self._run_id, "")
        self._drain_inbox()
        sent, target = self._try_send(task)
        if sent:
            runtime.close_run(self._run_id, "done")
            return {"status": "done", "answer": f"已通过 @ 把消息投递给会话「{target}」。"}
        # 「人」已在外层决定并加载了 skill，这里直接注入
        if skill_md:
            self.messages.append({"role": "system", "content": "已由「人」触发 Skill，请遵循其指令：\n" + skill_md})
        self.messages.append({"role": "user", "content": task})
        # 静态系统提示只在这里设一次：之后每步只刷新末尾快照，messages[0] 字节不变
        self.messages = self._with_system(self.messages)
        # 用户的话一旦出口立即落盘：即使此刻关闭/崩溃，这条请求也不会丢
        self._save_history()
        # 难度路由：简单任务用 flash，复杂任务用 pro（默认 pro，绝不因成本降能力）
        self._difficulty = self._classify_difficulty(task)
        # 手动强度偏好：调高则强制用更高级模型（pro）+ 更多轮次（多分支思考）
        if getattr(self, "_manual_level", 0.0) >= 14.0:
            self._difficulty = "hard"
        self._emit(f"难度评估：{'简单(flash)' if self._difficulty == 'simple' else '复杂(pro)'}")
        plan_model = self.flash_model if self._difficulty == "simple" else self.think_model
        plan = make_plan(self.client, plan_model, task, self._context_preview())
        self._record("plan", json.dumps(
            {"goal": plan.get("goal"), "steps": plan.get("steps"),
             "expanded_prompt": plan.get("expanded_prompt")}, ensure_ascii=False)[:3000])
        # 大脑「外派任务」：把计划里标记为可外派的独立子任务派发给其他会话
        self._brain_dispatch(plan)
        self._pending_plan = plan
        questions = plan.get("questions") or []
        if questions:
            self._save_history()
            runtime.close_run(self._run_id, "need_clarification")  # run 落 pending，等答复
            return {"status": "need_clarification", "plan": plan, "questions": questions}
        result = self._run(plan)
        self._auto_forward(result.get("answer"))
        self._save_history()
        # 等后台任务完成（结果已进收件箱），自动唤醒并整合
        self.background.wait(timeout=config.BACKGROUND_TIMEOUT)
        if not self._in_auto_loop:
            self._in_auto_loop = True
            try:
                result = self._auto_continue(result)
            finally:
                self._in_auto_loop = False
            hooks.run_stop(result)  # Stop 钩子（顶层任务结束时）
        # 顶层任务结束：通知「睡眠」整理器，空闲时自动整理本轮思考流水
        try:
            sleeper.notify()
        except Exception:  # noqa: BLE001
            pass
        return result

    def answer_clarification(self, answers):
        plan = self._pending_plan or {"goal": "", "steps": [], "questions": []}
        qs = plan.get("questions") or []
        lines = []
        for i, a in enumerate(answers):
            q = qs[i]["q"] if i < len(qs) else f"问题{i+1}"
            lines.append(f"Q: {q}\n开发者回答: {a}")
        self.messages.append({"role": "user", "content": "开发者对规划疑问的回答：\n" + "\n".join(lines)})
        self._pending_plan = None
        self._record("clarify", "疑问与答复：\n" + "\n".join(lines))
        self._save_history()
        # 复用同一个 run（答复澄清不是新任务），状态回到 running
        runtime.ensure_run(getattr(self, "_run_id", ""), self.session_name, self._current_task)
        if getattr(self, "_run_id", ""):
            runtime.finish_run(self._run_id, contracts.RunStatus.RUNNING.value)
        return self._run(plan)

    # ---------- 执行循环 ----------
    def _run(self, plan):
        """一次任务运行的入口：只负责 run 落库、span 与 run/step 绑定，行为全部在 _run_inner。"""
        if not getattr(self, "_run_id", ""):
            self._run_id = tracing.new_run_id(self.session_name)
        runtime.ensure_run(self._run_id, self.session_name, self._current_task)
        tracing.bind(self._run_id, "")
        # run 边界：静态前缀只在这里落位一次（start_task 已设过也不会重复变形）
        self.messages = self._with_system(self.messages)
        with tracing.span("invoke_agent", session=self.session_name,
                          task=(self._current_task or "")[:200],
                          difficulty=self._difficulty) as sp:
            try:
                result = self._run_inner(plan)
            except BaseException:
                runtime.close_run(self._run_id, "error")  # 崩了就是 failed，不会留 running 假象
                raise
            sp.set(status=(result or {}).get("status"),
                   answer_chars=len((result or {}).get("answer") or ""))
        runtime.close_run(self._run_id, (result or {}).get("status"))
        return result

    def _run_inner(self, plan):
        if self._difficulty != "simple":
            # 复杂任务：pro 多分支并行思考 → 汇合
            self._emit("正在多分支并行思考（pro）...")
            try:
                thoughts = self._think_branches(self._current_task, plan)
                for i, th in enumerate(thoughts, 1):
                    self._record(f"thought_{i}", th)  # 每个思考分支都流入潜意识
                merged = self._merge(self._current_task, thoughts)
                self._record("merge", merged)       # 汇合后的行动共识
                self.notepad.add(merged, "note")
                self.messages.append({"role": "user", "content": "多分支思考汇合的行动共识（请据此执行）：\n" + merged})
            except Exception:  # noqa: BLE001
                pass  # 思考失败不阻塞主流程
            self._emit("思考完成，开始执行 ...")
        else:
            self._emit("简单任务，直接用快速模型执行 ...")

        expanded = (plan.get("expanded_prompt") or "").strip()
        if expanded:
            content = "以下是扩充后的执行要求（请据此用工具逐步完成）：\n" + expanded
            if plan.get("steps"):
                content += "\n\n补充步骤参考：\n" + json.dumps(plan.get("steps"), ensure_ascii=False)
        else:
            content = "已确认执行计划（请按此执行，用工具逐步完成）：\n" + json.dumps(plan, ensure_ascii=False)
        self.messages.append({"role": "user", "content": content})
        for step_no in range(1, config.MAX_STEPS + 1):
            if self._stop.is_set():
                return {"status": "stopped", "answer": "（已停止）"}
            # 每一步一个 step 记录（执行前落库，崩溃后能看出停在哪一步）
            step_id = runtime.new_step(
                self._run_id, idx=step_no,
                payload={"phase": "react", "step": step_no, "difficulty": self._difficulty})
            tracing.bind(self._run_id, step_id)
            self._refresh_context(step_no)   # 只刷新末尾快照，messages[0] 保持不动
            self._guard_hard_limit()
            try:
                content, tool_calls = self._stream_call()
            except Interrupted:
                runtime.step_status(step_id, "interrupted", {"reason": "note_injected"})
                self._drain_notes()
                self._save_history()  # 实时注入的补充也立即落盘
                continue  # 注入后带着新信息继续

            if tool_calls:
                self.messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
                control = [tc for tc in tool_calls if tc["function"]["name"] in CONTROL_TOOLS]
                normal = [tc for tc in tool_calls if tc["function"]["name"] not in CONTROL_TOOLS]
                for tc in control:
                    self._handle_control(tc)
                if normal:
                    for tc, result in self._execute_parallel(normal):
                        self._emit(f"执行工具：{tc['function']['name']}")
                        # 工具输出按类型裁剪（日志头尾 / diff / 页面正文），避免一条日志吃掉半个窗口
                        self.messages.append({
                            "role": "tool", "tool_call_id": tc["id"],
                            "content": ctx.trim_tool_text(result, tc["function"]["name"],
                                                          config.TOOL_OUTPUT_LIMIT)})
                    # 每个工具步结束原子落盘：执行到一半被关闭，重启后模型上下文仍在
                    self._save_history()
                runtime.step_done(step_id, {"tools": len(normal), "control": len(control)})
                continue

            if not (content or "").strip():
                content = "（模型本次未产出内容，请稍后重试。）"
            self.messages.append({"role": "assistant", "content": content})
            runtime.step_done(step_id, {"final": True})
            self._emit("自检中 ...")
            return self._finalize(content)

        return self._finalize("已达到最大推理步数，任务可能未完成。")

    def _with_system(self, messages):
        """只在 run 开始时设一次静态系统提示；之后 messages[0] 不再被改写（前缀缓存稳定）。"""
        sys_msg = {"role": "system", "content": SYSTEM_STATIC}
        if messages and messages[0].get("role") == "system":
            return [sys_msg] + messages[1:]
        return [sys_msg] + messages

    # ---------- 人工审批（S4：绑定到具体动作） ----------
    def _ask_approval(self, name, args, reason, run_id="", step_id=""):
        """请求人工审批并二次校验 action_hash；参数变了就作废重审。

        - 没有回调（CLI/后台）或存储不可用：保守拒绝，绝不静默放行；
        - 每次审批有自己的 id/nonce/TTL，两个并发审批互不唤醒。
        """
        if not (self._approval_mode == "ask" and self._approve_fn):
            return False
        for _attempt in range(2):
            handle = approval.request_approval(name, args, run_id, step_id, reason=reason)
            if handle is None:
                self._emit("审批记录写入失败，操作未执行（保守拒绝）")
                return False
            # S10 指标需要"审批次数"：只观测，不改行为
            tracing.record("approval", tool=name, args_hash=tracing.args_hash(args),
                           status="requested")
            decided = bool(self._approve_fn(handle))
            tracing.record("approval", tool=name, args_hash=tracing.args_hash(args),
                           status="approved" if decided else "rejected")
            if not decided:
                return False
            if approval.action_matches(handle, name, args, run_id, step_id):
                return True
            # 批准后参数变了：旧审批作废，重新请求
            approval.invalidate(handle["id"], "args_changed")
            self._emit("审批参数已变化，原批准作废，重新请求审批")
        return False

    # ---------- 并行执行工具 ----------
    def _execute_parallel(self, tool_calls):
        run_id, step_id = getattr(self, "_run_id", ""), tracing.current_step_id()

        def work(tc):
            tracing.bind(run_id, step_id)  # 工作线程继承当前 run/step，span 才连得上
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            verdict = self.sentinel.review(name, args, self._current_task)  # 哨兵审查
            if verdict["verdict"] == "block":
                return tc, f"[哨兵拦截] {verdict['reason']}（此操作已阻止，未执行）"
            if verdict["verdict"] == "warn" and self._approval_mode == "ask" and self._approve_fn:
                if not self._ask_approval(name, args, verdict["reason"], run_id, step_id):
                    return tc, f"[开发者拒绝] {verdict['reason']}（操作未执行）"
            try:
                result = self._execute_tool(name, args)
            except Exception as e:  # noqa: BLE001
                result = f"工具执行出错：{e}"
                self._record("tool_error", f"{name}({json.dumps(args, ensure_ascii=False)[:500]}) -> {e}")
            hooks.run_post_tool(name, args, result)  # PostToolUse 钩子
            if verdict["verdict"] == "warn":
                result = f"[哨兵警告] {verdict['reason']}\n{result}"
            return tc, result

        if len(tool_calls) == 1:
            return [work(tool_calls[0])]
        with ThreadPoolExecutor(max_workers=min(len(tool_calls), 8)) as ex:
            return list(ex.map(lambda tc: work(tc), tool_calls))

    def _execute_tool(self, name, args):
        """工具执行入口：先记录再执行（S6），统一收敛为 ToolResult → to_model_text。

        - 执行前把 ``tool_calls(status=running)`` 提交落库；执行后落 done/failed；
        - 进程在两者之间崩溃，重启时留下 running 记录 → 判「结果不明」，绝不重复执行外部动作；
        - 状态记录写不进去时，非只读操作一律不执行（宁可不做，也不做不可追溯的事）。
        """
        run_id = getattr(self, "_run_id", "")
        step_id = tracing.current_step_id()
        side = runtime.classify_side_effect(name, args)
        tc_id = ""
        if run_id:
            try:
                tc_id = runtime.begin_tool(run_id, step_id, name, args, side_effect=side)
            except Exception as e:  # noqa: BLE001
                if side != contracts.SideEffect.READ.value:
                    return contracts.to_model_text(contracts.failure(
                        "record_failed",
                        f"执行前无法写入状态库（{e}），为安全起见未执行 {name}。",
                        retryable=True, side_effect=side))
        with tracing.span("execute_tool", tool=name,
                          args_hash=tracing.args_hash(args), side_effect=side) as sp:
            try:
                raw = self._execute_tool_inner(name, args)
            except Exception as e:  # noqa: BLE001
                sp.annotate(status="error", error_type=type(e).__name__)
                sp.set(error=str(e)[:300], code="exception")
                if tc_id:
                    try:
                        runtime.finish_tool(tc_id, contracts.failure(
                            "exception", f"工具执行出错：{e}", side_effect=side))
                    except Exception:  # noqa: BLE001
                        pass
                raise
            result = contracts.as_tool_result(raw)
            sp.set(ok=result.ok, code=result.code, side_effect=result.side_effect,
                   retryable=result.retryable)
        if tc_id:
            try:
                runtime.finish_tool(tc_id, result)
            except Exception:  # noqa: BLE001  落结果失败不影响本次工具已产生的结果
                pass
        return contracts.to_model_text(result)

    def _execute_tool_inner(self, name, args):
        if name.startswith("mcp__"):
            return self.mcp.call(name, args)
        if name == "spawn_subagent":
            return contracts.success(self._spawn_subagent(args.get("name", ""), args.get("task", "")),
                                     side_effect="external")
        if name == "record_idea":
            r = self.notepad.add(args.get("text", ""), "idea")
            self._record("idea", args.get("text", ""))
            return contracts.success(r, side_effect="project_write")
        if name == "log_pitfall":
            r = self.notepad.add(args.get("text", ""), "pitfall")
            self._record("pitfall", args.get("text", ""))
            return contracts.success(r, side_effect="project_write")
        if name == "write_note":
            r = self.notepad.add(args.get("text", ""), "note")
            self._record("note", args.get("text", ""))
            return contracts.success(r, side_effect="project_write")
        if name == "search_memory":
            return search_memory(args.get("query", ""))
        if name == "report_round":
            to = (args.get("to") or "审查员").strip() or "审查员"
            rec = handoff.post(self.session_name, to, "interim",
                               args.get("summary", ""), args.get("artifacts") or [])
            self._emit(f"📨 {self.session_name} 向「{to}」汇报：{rec['summary'].splitlines()[0][:70]}")
            self._record("report", f"→ {to}：{rec['summary'][:300]}")
            return contracts.success(f"已向「{to}」强制汇报本轮工作（汇报板留痕）。",
                                     side_effect="project_write")
        if name in browser_tools.TOOL_NAMES:
            try:
                self._emit(f"浏览器操作：{name}")
                return browser_tools.call_tool(self.session_name, name, args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("browser_error",
                                         f"浏览器操作失败：{e}。可改用 screenshot_web/look_at_image 等无状态工具。",
                                         retryable=True, side_effect="external")
        if name in computer_tools.TOOL_NAMES:
            try:
                self._emit(f"电脑操作：{name}")
                return computer_tools.call_tool(self.session_name, name, args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("computer_error",
                                         f"电脑操作失败：{e}。可重新 cu_inspect 后再试。",
                                         retryable=True, side_effect="external")
        if name == "update_tasks":
            return contracts.success(self.tasks.set(args.get("tasks", [])), side_effect="project_write")
        if name == "recall_memory":
            return contracts.success(self.memory.recall(args.get("key", "")), side_effect="read")
        if name == "list_memory":
            return contracts.success("\n".join(self.memory.summary_lines()) or "（无折叠记忆）",
                                     side_effect="read")
        if name in hear_tools.HANDLERS:
            try:
                return hear_tools.HANDLERS[name](**args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("exception", f"工具执行出错：{e}")
        if name in visual_tools.HANDLERS:
            try:
                return visual_tools.HANDLERS[name](**args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("exception", f"工具执行出错：{e}")
        if name in system_tools.HANDLERS:
            try:
                return system_tools.HANDLERS[name](**args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("exception", f"工具执行出错：{e}")
        if name in skills.HANDLERS:
            try:
                return skills.HANDLERS[name](**args)
            except Exception as e:  # noqa: BLE001
                return contracts.failure("exception", f"工具执行出错：{e}")
        if name == "list_sessions":
            return contracts.success(sessions.list_sessions(), side_effect="read")
        if name == "send_to_session":
            try:
                sessions.send_to(args.get("name", ""), args.get("message", ""), self.session_name)
            except ValueError as e:
                return contracts.failure("invalid_session_name", str(e), side_effect="external")
            return contracts.success(f"已发送消息到会话「{args.get('name')}」", side_effect="external")
        if name == "spawn_session":
            target, task = args.get("name", ""), args.get("task", "")
            try:
                actual = self.background.dispatch(self.session_name, target, task,
                                                 self._run_background_session)
            except ValueError as e:
                return contracts.failure("invalid_session_name", str(e), side_effect="external")
            return contracts.success(
                f"已把任务派发到后台会话「{actual}」，完成后会自动唤醒我并整合结果。",
                side_effect="external")
        return ext_tools.execute_external(name, args)

    # ---------- 控制工具：撤回 / 重写 ----------
    def _handle_control(self, tc):
        name = tc["function"]["name"]
        args = {}
        try:
            args = json.loads(tc["function"]["arguments"] or "{}")
        except json.JSONDecodeError:
            pass
        self.messages.pop()  # 移除携带本控制调用的 assistant 消息
        if name == "retract_last":
            for i in range(len(self.messages) - 1, -1, -1):
                if self.messages[i]["role"] == "assistant":
                    del self.messages[i]
                    break
            self.messages.append({"role": "system", "content": "（你已撤回上一条输出，请重新思考并输出。）"})
        elif name == "rewrite_last":
            for i in range(len(self.messages) - 1, -1, -1):
                if self.messages[i]["role"] == "assistant":
                    self.messages[i]["content"] = args.get("text", "")
                    break

    # ---------- 自检（反幻觉） ----------
    def _finalize(self, content):
        with tracing.span("chat", stage="finalize", model=self._check_model()) as sp:
            resp = self.client.chat.completions.create(
                model=self._check_model(),
                messages=[
                    {"role": "system", "content": "你是质检员。检查下面的回答是否实事求是：把「确定」和「推测/不确定」分开，明确指出任何超出能力范围或可能编造的部分；如需要，给出修正后的最终回答。用中文，简洁。"},
                    {"role": "user", "content": content},
                ],
            )
            sp.set(**tracing.usage_fields(resp))
            check = resp.choices[0].message.content or content
        self._note_usage(resp)
        self._record("answer", check)  # 自检后的最终结论流入潜意识
        self._maybe_compress()
        # v2 修正：质检员的评论不能冒充最终回答。以前直接把 check 当 answer 返回，
        # 用户看到的会是「检查不通过，该回答存在以下问题…」这种批评文本（S10 评测实测到的缺陷）。
        # 现在 answer 恒为模型自己的回答，质检意见单独放在 self_check，验收结论走 human.verify 三态。
        return {"status": "done", "answer": content, "self_check": check}

    # ---------- 上下文压缩 ----------
    def _context_preview(self):
        return "\n".join(m.get("content", "") for m in self.messages[-6:])

    # ---------- 上下文与成本（S8） ----------
    def _note_usage(self, resp):
        """把真实 usage 记账：prompt_tokens 是唯一可信的上下文大小；没有则退回估算。"""
        u = tracing.usage_fields(resp)
        if not u:
            return
        prompt = int(u.get("input_tokens") or 0)
        cache = int(u.get("cache_read_tokens") or 0)
        if prompt:
            self._last_prompt_tokens = prompt
            self._last_cache_tokens = cache
        usage = getattr(self, "_usage_total", None) or {"input": 0, "output": 0, "cache": 0}
        usage["input"] += prompt
        usage["output"] += int(u.get("output_tokens") or 0)
        usage["cache"] += cache
        self._usage_total = usage
        try:
            runtime.add_usage(getattr(self, "_run_id", ""), prompt + int(u.get("output_tokens") or 0))
        except Exception:  # noqa: BLE001
            pass
        if prompt >= config.CTX_SOFT_TOKENS and not getattr(self, "_soft_warned", False):
            self._soft_warned = True
            self._emit(f"上下文已达 {prompt} token（软限 {config.CTX_SOFT_TOKENS}），本回合结束时会压缩旧回合")

    def _current_tokens(self):
        t = int(getattr(self, "_last_prompt_tokens", 0) or 0)
        return t if t else ctx.messages_tokens(self.messages)

    def _guard_hard_limit(self):
        """硬限保护（可在循环内做，因为只裁剪不摘要）：先裁工具输出，仍超限再丢最早的历史。

        丢弃从最近一条 user 消息处切分，保证不会留下"孤立的 tool 消息"（那会让 API 报 400）。
        """
        if self._current_tokens() < config.CTX_HARD_TOKENS:
            return
        for m in self.messages:
            if m.get("role") == "tool":
                m["content"] = ctx.trim_tool_text(m.get("content") or "", "", 1200)
        if self._current_tokens() < config.CTX_HARD_TOKENS:
            return
        start = None
        for i in range(len(self.messages) - 1, 0, -1):
            if self.messages[i].get("role") == "user":
                start = i
                break
        if start is None or start <= 1:
            return
        dropped = len(self.messages) - start - 1
        self.messages = self.messages[:1] + [{
            "role": "system",
            "content": f"（为控制上下文，已省略较早的 {dropped} 条历史；需要细节时用 search_memory 检索）"
        }] + self.messages[start:]
        self._record("ctx_trim", f"硬限触发：省略 {dropped} 条早期消息")
        self._emit("上下文接近硬限，已省略较早历史（当前任务与验证证据保留）")

    def _maybe_compress(self, force=False):
        """回合边界压缩：把最早一个已完成回合摘要成一条折叠记忆（不在循环内调用）。"""
        tokens = self._current_tokens()
        if not force and tokens < config.CTX_COMPRESS_TOKENS:
            return False
        idx = None
        for i, m in enumerate(self.messages):
            if m["role"] == "user" and not m["content"].startswith("[开发者实时补充]"):
                idx = i
                break
        if idx is None:
            return
        user_msg = self.messages[idx]
        answer = ""
        for m in self.messages[idx + 1:]:
            if m["role"] == "assistant":
                answer = m.get("content") or ""
                break
        full = f"用户：{user_msg['content']}\n完成情况：{answer or '（未完成/无回复）'}"
        summary = self._summarize(full)
        key = self.memory.add_auto(summary, full)  # 事务内分配 key，多实例不互相覆盖
        self.messages = self.messages[:idx] + [
            {"role": "system", "content": f"> {key}：{summary}（需要细节时 recall_memory('{key}') 展开）"}
        ] + self.messages[idx + 1:]
        # 压缩后上下文变小了：下一轮重新以真实 usage 为准，别沿用压缩前的数字
        self._last_prompt_tokens = 0
        self._emit(f"已把旧回合压缩为折叠记忆 {key}")
        return True

    def reset(self):
        with self._lock:
            self.messages = []
            self._notes = []
            self._interrupt.clear()
            self._stop.clear()
            self._pending_plan = None
            self._current_task = ""
