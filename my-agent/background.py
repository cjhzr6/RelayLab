"""后台任务执行器：把派发到子会话的任务放到后台线程跑，完成后投递回发起会话（自动唤醒）。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import sessions


class BackgroundRunner:
    def __init__(self, max_workers=4):
        self._pool = ThreadPoolExecutor(max_workers=max_workers)
        self._futures = []
        self._active = {}  # target -> {"task":..., "start":...}
        self._lock = threading.Lock()
        self.on_finish = None  # 回调 (origin, target, task, result)：每轮结束的强制汇报钩子

    def dispatch(self, origin, target, task, run_fn):
        """后台执行 target 的任务；完成后把结果投递回 origin 的收件箱（唤醒它）。

        同名目标已在运行时自动加 -2/-3 序号，保证同一角色可以有多个并发实例。
        返回实际使用的目标会话名。target 来自模型输出，落盘前必须过白名单校验。
        """
        target = sessions.validate_name(target)   # 非法名字直接抛 ValueError，不落盘
        with self._lock:
            unique = target
            n = 2
            while unique in self._active:
                unique = f"{target}-{n}"
                n += 1
            actual = unique
            self._active[actual] = {"task": (task or "")[:60], "start": time.time()}

        def _job():
            try:
                result = run_fn(actual, task)
                answer = (result or {}).get("answer", "") or ""
                sessions.send_to(origin, f"[子会话「{actual}」已完成]\n{answer}", actual)
                # 强制汇报钩子：无论结果成败，一轮工作结束必须通知相关人员
                try:
                    if self.on_finish:
                        self.on_finish(origin, actual, task, result)
                except Exception:  # noqa: BLE001
                    pass
            except Exception as e:  # noqa: BLE001
                err = {"status": "error", "answer": f"执行出错：{e}"}
                sessions.send_to(origin, f"[子会话「{actual}」执行出错] {e}", actual)
                try:
                    if self.on_finish:
                        self.on_finish(origin, actual, task, err)
                except Exception:  # noqa: BLE001
                    pass
            finally:
                with self._lock:
                    self._active.pop(actual, None)

        fut = self._pool.submit(_job)
        self._futures.append(fut)
        return actual

    def active(self):
        """当前运行中的子智能体列表（[{name, task, elapsed}]）。"""
        with self._lock:
            return [
                {"name": t, "task": info["task"], "elapsed": int(time.time() - info["start"])}
                for t, info in self._active.items()
            ]

    def wait(self, timeout=300):
        """等待所有后台任务完成。"""
        for fut in self._futures:
            try:
                fut.result(timeout=timeout)
            except Exception:
                pass
        self._futures = []