"""原生桌面版启动器：把 Gradio 界面装进本地原生窗口（pywebview）。

用法：
    python desktop.py            # 打开原生桌面窗口
    python desktop.py --port=7860

与 run.py 的区别：run.py 是浏览器网页 + 热重载（开发用）；
desktop.py 是独立桌面窗口，像原生应用一样有标题栏、任务栏图标（日常用）。
"""
import os
import sys
import threading
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
os.chdir(_HERE)

import gradio_app as app  # noqa: E402  构建 demo + 启动后台执行线程
import pidfile  # noqa: E402
import webview  # noqa: E402

ICON_PATH = os.path.join(_HERE, "app.ico")
TITLE = "认知智能体"

PORT = 7860
for a in sys.argv[1:]:
    if a.startswith("--port="):
        PORT = int(a.split("=", 1)[1])

URL = f"http://127.0.0.1:{PORT}/"


def _serve():
    app.demo.launch(
        theme=app.theme, server_name="127.0.0.1", server_port=PORT,
        show_error=True,
    )


PID_PATH = pidfile.path_for(_HERE)


def _cleanup_stale():
    """结束上次由 desktop.py/run.py 记录的实例（只认 run.pid，不再按命令行通配杀 python*）。

    旧实现用 `*desktop.py*` / `*gradio_app.py*` / `*mcp_servers*` 通配，会误杀用户
    在其他终端跑的调试实例、甚至其他项目的 MCP 服务。现在只杀自己写下 PID 的那个进程，
    并且先校验它的命令行包含本项目目录。
    """
    killed = pidfile.kill_stale(PID_PATH, hint=_HERE)
    if killed:
        print(f"[desktop] 已结束残留实例（PID {killed}）")
    # 本进程就是服务进程：登记自己，供下次启动（含 run.py）清理
    pidfile.write(os.getpid(), PID_PATH)


def _set_window_icon():
    """把窗口左上角的 Python 默认图标换成自定义 app.ico（Windows）。"""
    if not os.path.isfile(ICON_PATH):
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        WM_SETICON = 0x0080
        ICON_SMALL, ICON_BIG = 0, 1
        LR_LOADFROMFILE = 0x0010
        for _ in range(100):
            hwnd = user32.FindWindowW(None, TITLE)
            if hwnd:
                break
            time.sleep(0.2)
        if hwnd:
            hicon = user32.LoadImageW(None, ICON_PATH, 1, 32, 32, LR_LOADFROMFILE)
            if hicon:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon)
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon)
    except Exception:
        pass  # 图标设置失败不影响启动


def main():
    _cleanup_stale()
    threading.Thread(target=_serve, daemon=True).start()
    # 等服务器就绪
    for _ in range(120):
        try:
            urllib.request.urlopen(URL, timeout=1)
            break
        except Exception:
            time.sleep(0.25)

    window = webview.create_window(
        TITLE, URL, width=1440, height=900,
        min_size=(1000, 640), background_color="#141414",
    )

    def _on_window_closed():
        # 关窗瞬间把聊天记录/工作进度强制落盘（进程随后退出，atexit 未必来得及）
        try:
            app.flush_persistence()
        except Exception:
            pass
        # 正常退出：清掉自己的 pid 记录，下一次启动不需要去杀一个已死的 PID
        if pidfile.read(PID_PATH) == os.getpid():
            pidfile.clear(PID_PATH)

    window.events.closed += _on_window_closed
    # 后台线程：窗口出现后把图标换成自定义图标
    threading.Thread(target=_set_window_icon, daemon=True).start()
    webview.start()
    # webview 主循环结束后再兜底刷一次
    try:
        app.flush_persistence()
    except Exception:
        pass
    if pidfile.read(PID_PATH) == os.getpid():
        pidfile.clear(PID_PATH)


if __name__ == "__main__":
    main()
