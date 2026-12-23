"""交互式 CLI（异步）：任务在后台线程执行，可实时打断并注入补充。

- 输入任务开始；执行中直接输入文字 = 实时打断并注入该补充。
- 澄清问题用 || 分隔一次性回答。
- /help 查看命令。
"""
import threading

from agent import CognitiveAgent
from human import Human
import approval
import config

HELP = """可用命令：
  /inject <内容>   实时注入补充（执行中会立即打断并注入）
  /notepad         查看记事本
  /tasks           查看任务清单
  /memory          查看折叠记忆
  /recall <key>    展开某个记忆条目
  /reset           重置对话与计划
  /help            显示帮助
  quit / exit      退出
"""


def main():
    try:
        agent = CognitiveAgent()
        human = Human()
    except RuntimeError as e:
        print(f"[错误] {e}")
        return

    if config.APPROVAL_MODE == "ask":
        def _approve(handle):
            """CLI 审批：展示绑定到本次动作的句柄，回填决定后等消费结果。"""
            try:
                ans = input(
                    f"\n⚠️ 待确认操作：{handle.get('shown', handle.get('tool'))}\n"
                    f"原因：{handle.get('reason', '')}\n是否继续执行？(y/n): "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                approval.submit(handle["id"], False)
                return approval.await_decision(handle, timeout=5)
            approval.submit(handle["id"], ans in ("y", "yes", "是"))
            return approval.await_decision(handle, timeout=5)

        agent.set_approval(_approve)

    print("认知智能体就绪。")
    print("输入任务开始；执行中可直接输入文字来实时打断并注入；/help 查看命令。")

    state = {"v": "idle"}  # idle / running / clarify

    def worker(task):
        try:
            result = human.run(agent, task)
        except Exception as e:  # noqa: BLE001
            print(f"\n[出错] {e}")
            state["v"] = "idle"
            return
        _finish(result, state)

    def answer_worker(answers):
        try:
            result = agent.answer_clarification(answers)
        except Exception as e:  # noqa: BLE001
            print(f"\n[出错] {e}")
            state["v"] = "idle"
            return
        _finish(result, state)

    while True:
        try:
            raw = input("\n你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            break

        if not raw:
            continue
        if raw.lower() in {"quit", "exit", "q"}:
            print("再见！")
            break
        if raw.startswith("/"):
            _command(agent, raw)
            continue
        if state["v"] == "running":
            # 实时打断并注入
            print(agent.inject(raw))
            continue
        if state["v"] == "clarify":
            answers = [a.strip() for a in raw.split("||")]
            state["v"] = "running"
            threading.Thread(target=answer_worker, args=(answers,), daemon=True).start()
            continue

        # 空闲 → 新任务
        state["v"] = "running"
        print("\nAgent 正在规划并多分支思考 ...")
        threading.Thread(target=worker, args=(raw,), daemon=True).start()


def _finish(result, state):
    if result["status"] == "need_clarification":
        plan = result["plan"]
        print(f"\n目标：{plan.get('goal', '')}")
        if plan.get("assumptions"):
            print("假设：")
            for a in plan["assumptions"]:
                print(f"  - {a}")
        if plan.get("steps"):
            print("计划步骤：")
            for s in plan["steps"]:
                print(f"  {s.get('id', '')}. {s.get('description', '')}")
        print("\n在行动前，我想先和你确认：")
        for i, q in enumerate(result["questions"], 1):
            print(f"  Q{i}. {q['q']}  （原因：{q.get('why', '')}）")
        print("\n请用 || 分隔一次性回答所有问题（例如：答案1||答案2）：")
        state["v"] = "clarify"
    else:
        print(f"\nAgent: {result['answer']}")
        state["v"] = "idle"


def _command(agent, raw):
    parts = raw.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else ""

    if cmd == "/inject":
        if arg:
            print(agent.inject(arg))
        else:
            print("用法：/inject <内容>")
    elif cmd == "/notepad":
        print("----- 记事本 -----\n" + (agent.notepad.read() or "（空）"))
    elif cmd == "/tasks":
        print("----- 任务清单 -----\n" + agent.tasks.read())
    elif cmd == "/memory":
        print("----- 折叠记忆 -----\n" + ("\n".join(agent.memory.summary_lines()) or "（无）"))
    elif cmd == "/recall":
        if arg:
            print("----- 展开记忆 -----\n" + agent.memory.recall(arg))
        else:
            print("用法：/recall <key>")
    elif cmd == "/reset":
        agent.reset()
        print("已重置对话。")
    elif cmd == "/help":
        print(HELP)
    else:
        print(f"未知命令：{cmd}\n" + HELP)


if __name__ == "__main__":
    main()
