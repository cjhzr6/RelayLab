"""一键启动器：把「清理残留 → 固定端口启动 → 崩溃自动拉起 → 改代码自动重启」全自动化。

用法：
    python run.py              # 清理残留进程后启动（监听代码改动，自动热重启）
    python run.py --no-watch   # 只启动，不改代码自动重启
    python run.py --port=7860  # 指定端口

为什么需要它：之前每次「停止」只杀掉了 PowerShell 外壳，真正的 python 子进程
没退出，导致端口被旧进程占用、改代码不生效。本脚本在启动前会先清掉上次
自己留下的实例（run.pid 里记录的那一个），再拉起唯一一个干净实例。
"""
import atexit
import os
import subprocess
import sys
import time

import pidfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "gradio_app.py")
PID_PATH = pidfile.path_for(HERE)

# 只监听源代码改动（不监听 agent 运行时会写入的 notepad/tasks/memory 等）
WATCH_EXTS = (".py",)


def kill_stale(wait=0.6):
    """只结束上次记录在 run.pid 里的那个实例（校验命令行归属后才杀）。

    S7 之前这里用 PowerShell 通配 `*gradio_app.py*` / `*mcp_servers*`，会把用户
    其他终端里的调试实例、其他项目的 MCP 服务一起杀掉。现在只认自己写的 PID。
    """
    killed = pidfile.kill_stale(PID_PATH, hint=HERE)
    if killed:
        print(f"[启动器] 已结束上次的残留实例（PID {killed}）")
    time.sleep(wait)
    return killed


def _snapshot():
    files = {}
    for root, dirs, names in os.walk(HERE):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", "sessions", ".git")]
        for n in names:
            if n.endswith(WATCH_EXTS):
                p = os.path.join(root, n)
                try:
                    files[p] = os.path.getmtime(p)
                except OSError:
                    pass
    return files


_launched = []


def _launch(port):
    env = dict(os.environ, AGENT_PORT=str(port))
    proc = subprocess.Popen([sys.executable, APP], cwd=HERE, env=env)
    # 记录真正在跑服务的那个进程：下次启动、崩溃重启都靠这个 PID，不再靠通配匹配
    pidfile.write(proc.pid, PID_PATH)
    _launched.append(proc)
    return proc


def _stop(proc):
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    # 进程已经没了：把 pid 文件一起清掉，别让下次启动去杀一个可能被复用的 PID
    if proc is None or proc.poll() is not None:
        if pidfile.read(PID_PATH) == (proc.pid if proc else None):
            pidfile.clear(PID_PATH)


@atexit.register
def _cleanup_on_exit():
    """兜底：进程被信号打断/异常退出时，也别把子进程和 pid 文件留成孤儿。"""
    for p in _launched:
        try:
            _stop(p)
        except Exception:  # noqa: BLE001
            pass


def main():
    args = sys.argv[1:]
    port = 7860
    watch = True
    for a in args:
        if a == "--no-watch":
            watch = False
        elif a.startswith("--port="):
            port = int(a.split("=", 1)[1])

    print("[启动器] 清理残留进程 ...")
    kill_stale()

    proc = _launch(port)
    print(f"[启动器] 已启动：http://127.0.0.1:{port}  （PID {proc.pid}）" + ("　监听源码改动" if watch else ""))

    if not watch:
        try:
            proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            _stop(proc)
            print("[启动器] 已退出")
        return

    before = _snapshot()
    try:
        while True:
            time.sleep(2)
            if proc.poll() is not None:
                print("[启动器] 进程退出，自动拉起 ...")
                proc = _launch(port)
                before = _snapshot()
                continue
            after = _snapshot()
            changed = [p for p in before if p in after and before[p] != after[p]]
            added = [p for p in after if p not in before]
            if changed or added:
                names = [os.path.relpath(p, HERE) for p in (changed + added)]
                print(f"[启动器] 检测到改动 {names}，自动重启 ...")
                _stop(proc)
                proc = _launch(port)
                before = after
    except KeyboardInterrupt:
        pass
    finally:
        _stop(proc)
        print("[启动器] 已退出")


if __name__ == "__main__":
    main()
