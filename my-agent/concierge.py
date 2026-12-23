# -*- coding: utf-8 -*-
"""忙时接待台（Concierge）：主智能体工作时，由审查员接住用户的每一次插话。

三条通道（审查员 route_while_busy 裁决）：
- inject：对当前任务的补充/修正/叫停 → 实时注入主智能体，它带着新信息继续手头工作；
- spawn：独立需求 → 立即另开一个并行智能体（quick-N 会话），开工前注入「项目实时进度
  快照」，让它知道主智能体和其他子智能体在干什么，避免重复劳动和文件冲突；
- queue：必须等当前任务产出才有意义 → 排队，主任务一结束自动接续。

并行智能体复用 BackgroundRunner（左栏可见）、共享潜意识记忆流水；
哨兵的 block 硬拦截对子智能体同样生效（安全底线不变），warn 不弹审批框，
避免与主会话的审批弹框互相串台。
"""
import queue
import threading

from agent import CognitiveAgent
import sessions


class Concierge:
    def __init__(self, human, main_agent, ui):
        """ui 回调集：
        - on_route(action, target, reason)：裁决结果反馈到聊天流；
        - on_sub_status(name, msg)：并行智能体的实时状态；
        - on_sub_result(name, result)：并行智能体最终产出；
        - recent_logs()：最近状态日志列表（拼进度快照用）。
        """
        self.human = human
        self.agent = main_agent
        self.ui = ui
        self._inq = queue.Queue()
        # 排队等待主任务结束的需求（FIFO）：启动即从磁盘恢复，任何变更立即落盘，
        # 应用关闭时没轮到的排队需求重启后依然在
        self._followups = sessions.load_followups()
        self._fu_lock = threading.Lock()
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._live = set()            # 正在工作的并行智能体会话名
        self._live_lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True, name="concierge").start()

    # ---------- 对外接口 ----------
    def submit(self, msg):
        """用户在主智能体忙时发来插话（UI 层调用，立即返回不阻塞）。"""
        self._inq.put(msg)

    def _persist_followups(self):
        """排队队列变更立即落盘（best-effort，失败不影响主流程）。"""
        try:
            sessions.save_followups(self._followups)
        except Exception:  # noqa: BLE001
            pass

    def pop_followup(self):
        """主任务结束后取出第一个排队需求（无则 None）。"""
        with self._fu_lock:
            item = self._followups.pop(0) if self._followups else None
            self._persist_followups()
            return item

    def has_followups(self):
        with self._fu_lock:
            return len(self._followups)

    def parallel_active(self):
        """当前并行智能体会话名列表（供 UI/快照使用）。"""
        with self._live_lock:
            return sorted(self._live)

    # ---------- 路由循环（串行：裁决顺序确定，也避免 LLM 并发竞争） ----------
    def _loop(self):
        while True:
            msg = self._inq.get()
            try:
                self._route(msg)
            except Exception as e:  # noqa: BLE001  接待台任何故障都不能吞掉用户消息
                with self._fu_lock:
                    self._followups.append(msg)
                    self._persist_followups()
                self._emit("route", "", "", f"审查员路由异常（{e}），需求已排队，主任务结束后执行")

    def _route(self, msg):
        recent = []
        try:
            recent = self.ui.get("recent_logs", lambda: [])()
        except Exception:  # noqa: BLE001
            pass
        snapshot = self.human.project_snapshot(self.agent, recent)
        decision = self.human.route_while_busy(msg, snapshot)
        action = decision.get("action", "spawn")
        reason = decision.get("reason", "")
        hint = decision.get("hint", "")

        if action == "inject":
            self.agent.inject(msg)
            self._emit("route", "", "", f"审查员已把补充实时注入正在工作的主智能体（{reason}）")
        elif action == "queue":
            with self._fu_lock:
                self._followups.append(msg)
                self._persist_followups()
                n = len(self._followups)
            self._emit("route", "", "", f"审查员：此需求需等主任务完成，已排队（第 {n} 个，完成后自动开始）")
        else:
            name = self._next_name()
            self._emit("route", name, reason,
                       f"审查员另开智能体「{name}」与主任务并行处理（{reason or '独立需求'}）")
            self._spawn(name, msg, snapshot, hint)

    # ---------- 并行智能体 ----------
    def _next_name(self):
        with self._seq_lock:
            self._seq += 1
            return f"quick-{self._seq}"

    def _spawn(self, name, msg, snapshot, hint):
        origin = self.agent.session_name

        def run_fn(target, task):
            sub = CognitiveAgent(session=target)
            # 子智能体继承审查员的审批模式与回调（父级 ask 则子级 ask），审批 id 各自独立
            sub.set_approval_mode(self.agent._approval_mode, self.agent._approve_fn)
            sub.set_status(lambda m, _n=target: self._emit("sub_status", _n, "", m))
            brief = self._brief(snapshot, origin, hint)
            sub.messages.append({"role": "system", "content": brief})
            with self._live_lock:
                self._live.add(target)
            try:
                result = sub.start_task(task)
            except Exception as e:  # noqa: BLE001
                result = {"status": "error", "answer": f"并行智能体执行出错：{e}"}
            finally:
                with self._live_lock:
                    self._live.discard(target)
            self._emit("sub_result", target, "", result)
            return result

        # 走主智能体的 BackgroundRunner：左栏「后台会话」自动可见，完成自动投递结果回主会话
        self.agent.background.dispatch(origin, name, msg, run_fn)

    @staticmethod
    def _brief(snapshot, origin, hint):
        return (
            f"{snapshot}\n\n"
            "【你的身份与纪律】\n"
            f"你是审查员临时派出的并行智能体。主会话「{origin}」正忙于另一个任务，"
            "用户的这条新需求由你立即独立完成，不要等待任何人。\n"
            "1. 不要打断、不要要求主智能体停工；快照里有它正在做的事、任务清单和最近进展，"
            "直接复用这些信息，不要重复它已经完成的劳动。\n"
            "2. 避免修改主智能体此刻正在写的文件；确实需要协调时，"
            f"用 send_to_session 给「{origin}」留言即可（它完成手头工作后会看到）。\n"
            "3. 危险操作仍由哨兵自动拦截；你在项目目录权限内自主完成全部工作。\n"
            "4. 你有一双真实的眼睛：browser_open 打开页面、browser_see 截图看图、"
            "browser_click/browser_type 操作页面——凡是网页/界面类成果，交付前必须亲眼检查。\n"
            "5. 【强制汇报】通信不是可选的：取得阶段成果时用 report_round 汇报；"
            "你的最终输出就是给审查员的正式工作汇报，必须包含：做了什么、产出文件/URL、"
            "如何验证、遗留问题。你一轮结束后系统也会自动把汇报送达审查员。\n"
            + (f"6. 审查员协作提示：{hint}\n" if hint else "")
        )

    # ---------- UI 回调 ----------
    def _emit(self, kind, target, reason, payload):
        cb = self.ui
        try:
            if kind == "route":
                cb.get("on_route", lambda *a: None)(payload)
            elif kind == "sub_status":
                cb.get("on_sub_status", lambda *a: None)(target, payload)
            elif kind == "sub_result":
                cb.get("on_sub_result", lambda *a: None)(target, payload)
        except Exception:  # noqa: BLE001
            pass
