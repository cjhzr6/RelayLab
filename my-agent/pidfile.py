"""run.pid：只杀「自己记录的那一个进程」，替代按命令行通配杀 `python*`。

旧实现用 PowerShell 匹配 `CommandLine -like '*gradio_app.py*'` 杀掉所有同名进程：
- 会把用户另一个终端里正在跑的调试实例一起干掉；
- `*mcp_servers*` 通配还会误伤其他项目的 MCP 服务；
- 匹配是子串，命令里恰好提到这些文件名（比如 `vim gradio_app.py`）也会被杀。

新策略（S7）：
1. 启动时把**真正的服务进程** PID 写进 `run.pid`；
2. 下次启动只读这个 PID，并且先校验它的命令行确实包含本项目路径（防止 PID 被系统复用后误杀无关进程）；
3. 校验不通过就**不杀**（保守），只覆盖 pid 文件。
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PID_PATH = os.path.join(HERE, "run.pid")


def path_for(directory=None):
    return os.path.join(directory or HERE, "run.pid")


def write(pid=None, path=None):
    """原子写入 PID（先写临时文件再 replace，避免读到半个数字）。"""
    p = path or PID_PATH
    pid = os.getpid() if pid is None else int(pid)
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="ascii") as f:
        f.write(str(pid))
    os.replace(tmp, p)
    return pid


def read(path=None):
    """读 PID；文件不存在/内容非法返回 None（不抛异常，启动流程不该被坏文件卡死）。"""
    p = path or PID_PATH
    try:
        with open(p, "r", encoding="ascii") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def clear(path=None):
    try:
        os.remove(path or PID_PATH)
    except OSError:
        pass


def alive(pid):
    """进程是否还活着（不依赖 psutil）。"""
    if not pid or pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False
    except Exception:  # noqa: BLE001
        return False


def cmdline(pid):
    """取进程命令行；拿不到返回 None（拿不到就当作「无法确认」，不杀）。"""
    if not pid:
        return None
    if sys.platform == "win32":
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 f"(Get-CimInstance Win32_Process -Filter \"ProcessId={int(pid)}\").CommandLine"],
                capture_output=True, text=True, errors="replace", timeout=15,
            )
            text = (out.stdout or "").strip()
            return text or None
        except Exception:  # noqa: BLE001
            return None
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip() or None
    except OSError:
        return None


def is_ours(pid, hint=None):
    """PID 活着、不是自己、且命令行包含本项目路径 → 才认为是「我们上次留下的实例」。"""
    if not pid or pid == os.getpid():
        return False
    if not alive(pid):
        return False
    cmd = cmdline(pid)
    if not cmd:
        return False          # 无法确认来源：保守不杀
    hint = os.path.normcase(hint or HERE)
    return hint in os.path.normcase(cmd)


def kill(pid, tree=True):
    """结束进程；Windows 上 `tree=True` 连子进程（MCP 服务）一起收掉。

    只对已经通过 `is_ours` 校验的 PID 调用。
    """
    if not pid:
        return False
    try:
        if sys.platform == "win32":
            args = ["taskkill", "/F", "/PID", str(int(pid))]
            if tree:
                args.insert(2, "/T")
            subprocess.run(args, capture_output=True, text=True, timeout=15)
        else:
            import signal
            os.kill(int(pid), signal.SIGTERM)
        return True
    except Exception:  # noqa: BLE001
        return False


def kill_stale(path=None, hint=None):
    """读 pid 文件 → 校验 → 杀掉；无论成败都清掉 pid 文件。返回被杀掉的 PID 或 None。"""
    p = path or PID_PATH
    pid = read(p)
    killed = None
    if pid and is_ours(pid, hint):
        if kill(pid):
            killed = pid
    clear(p)
    return killed
