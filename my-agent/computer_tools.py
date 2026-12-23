# -*- coding: utf-8 -*-
"""电脑操作能力（Computer Use）：让智能体像人一样「看见并操作整个 Windows 桌面」。

与 browser_tools 的区别：browser_* 只能操作智能体自己的 Chromium；cu_* 基于 Windows
UI Automation，可操作任意桌面软件（记事本/资源管理器/浏览器/IDE/系统对话框……）。

工作循环（与 Trae 内置电脑控制一致）：
  cu_list_apps 找窗口 → cu_focus 聚焦 → cu_inspect 读控件树（返回 eid）+ 截图
  → cu_click/cu_type/cu_press/cu_set_value/cu_action 按 eid 操作
  → cu_see 截图并交给视觉模型亲眼复核。

约定：
- 坐标 x/y 是窗口内 0–1000 的相对分数（0,0 左上角，500,500 中心，1000,1000 右下角），不是像素；
- eid 是 cu_inspect 输出的临时控件编号，只在下一次 cu_inspect 前有效，禁止凭旧编号盲点；
- 所有写操作（点击/输入/启动应用/拖拽/设值/关窗）都经过哨兵审查，ask 模式会先弹框请你批准；
- 每个 owner 一把锁，同一智能体的电脑操作串行，避免多线程抢鼠标键盘。
"""
import ctypes
import os
import shutil
import subprocess
import threading
import time

import config
import contracts
import visual_tools

try:
    import uiautomation as uia
    uia.SetGlobalSearchTimeout(5)
except Exception:  # noqa: BLE001  导入失败延迟到调用时报错（不影响应用启动）
    uia = None

try:
    from PIL import ImageGrab
except Exception:  # noqa: BLE001
    ImageGrab = None

SHOT_DIR = os.path.join(config.PROJECT_DIR, "computer_shots")

# 控件类型 → 可执行动作提示（避免对每个控件逐一 COM 查询，inspect 更快）
_TYPE_ACTIONS = {
    "ButtonControl": "invoke",
    "SplitButtonControl": "invoke",
    "HyperlinkControl": "invoke",
    "MenuItemControl": "invoke",
    "ListItemControl": "select",
    "TreeItemControl": "select",
    "RadioButtonControl": "select",
    "CheckBoxControl": "toggle",
    "ComboBoxControl": "expand",
    "EditControl": "value",
    "DocumentControl": "value",
    "ThumbControl": "drag",
}
_INTERACTIVE = set(_TYPE_ACTIONS) | {
    "TabItemControl", "SliderControl", "SpinnerControl", "DataItemControl",
    "ScrollBarControl", "CalendarControl", "MenuBarControl",
}
_MAX_DEPTH = 6
_MAX_NODES = 300

# 键名 → uiautomation SendKeys 特殊键记号
_KEY_MAP = {
    "enter": "Enter", "return": "Enter", "esc": "Esc", "escape": "Esc",
    "tab": "Tab", "space": "Space", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right", "home": "Home", "end": "End",
    "pagedown": "PgDn", "pageup": "PgUp", "backspace": "Back",
    "delete": "Delete", "del": "Delete", "insert": "Insert",
    "win": "Win", "windows": "Win", "meta": "Win",
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4", "f5": "F5",
    "f6": "F6", "f7": "F7", "f8": "F8", "f9": "F9", "f10": "F10",
    "f11": "F11", "f12": "F12",
}
_MODS = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift"}

_coinit_local = threading.local()


def _coinit():
    """每个使用 UIA 的线程初始化一次 COM（comtypes 要求）。"""
    if getattr(_coinit_local, "ok", False):
        return
    try:
        # 0x2 = COINIT_APARTMENTTHREADED；已初始化时返回 RPC_E_CHANGED_MODE，忽略即可
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)
    except Exception:  # noqa: BLE001
        pass
    _coinit_local.ok = True


def _rect(r):
    return {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom,
            "w": r.right - r.left, "h": r.bottom - r.top}


def _fraction_to_px(r, x, y):
    x = max(0, min(1000, float(x)))
    y = max(0, min(1000, float(y)))
    return int(r.left + (r.right - r.left) * x / 1000.0), int(r.top + (r.bottom - r.top) * y / 1000.0)


class ComputerSession:
    def __init__(self, owner):
        self.owner = owner
        self._lock = threading.RLock()
        self._elements = []   # cu_inspect 后的控件缓存：eid -> UIA 控件
        self._window = None   # 最近一次检视/聚焦的顶层窗口
        os.makedirs(SHOT_DIR, exist_ok=True)

    # ---------- 窗口定位 ---------- #
    def _top_windows(self):
        _coinit()
        out = []
        for w in uia.GetRootControl().GetChildren():
            try:
                if not w.Name or w.IsOffscreen:
                    continue
                r = w.BoundingRectangle
                if r.right - r.left < 40 or r.bottom - r.top < 40:
                    continue
                out.append(w)
            except Exception:  # noqa: BLE001
                continue
        return out

    def _resolve_window(self, spec=""):
        """按 pid / 标题子串定位窗口；spec 为空时用当前聚焦窗口。找不到返回 None。"""
        spec = str(spec or "").strip()
        wins = self._top_windows()
        if not spec:
            try:
                fc = uia.GetFocusedControl()
                top = fc.GetTopLevelControl() if fc else None
                if top is not None and top.Name:
                    return top
            except Exception:  # noqa: BLE001
                pass
            if self._window is not None:
                return self._window
            return None
        if spec.isdigit():
            pid = int(spec)
            for w in wins:
                if w.ProcessId == pid:
                    return w
        low = spec.lower()
        for w in wins:  # 精确包含优先
            if low in w.Name.lower():
                return w
        return None

    def list_apps(self):
        with self._lock:
            import psutil
            proc_names = {}
            lines = []
            for w in self._top_windows():
                pid = w.ProcessId
                if pid not in proc_names:
                    try:
                        proc_names[pid] = psutil.Process(pid).name()
                    except Exception:  # noqa: BLE001
                        proc_names[pid] = "?"
                r = w.BoundingRectangle
                lines.append(f"pid={pid}｜{proc_names[pid]}｜窗口「{w.Name[:60]}」"
                             f"｜{r.right - r.left}×{r.bottom - r.top}")
            return "当前可见的桌面窗口（cu_focus 的 window 参数可填 pid 或标题关键词）：\n" + (
                "\n".join(lines) if lines else "（未枚举到可见窗口）")

    def launch(self, app):
        with self._lock:
            app = str(app or "").strip()
            if not app:
                return "未提供要启动的应用名/路径。"
            exe = shutil.which(app)
            if exe:
                p = subprocess.Popen([exe], close_fds=True)
                return f"已启动应用：{app}（pid={p.pid}）"
            try:
                os.startfile(app)  # ShellExecute：可执行文件/文档/开始菜单别名
            except OSError as e:
                return f"启动失败：{app}（{e}）。可改用 run_command 启动，或先 cu_list_apps 确认。"
            return f"已通过系统关联启动：{app}（1–2 秒后用 cu_list_apps 找到它再 cu_focus）"

    def focus(self, spec=""):
        with self._lock:
            w = self._resolve_window(spec)
            if w is None:
                return f"找不到窗口：{spec or '（当前无聚焦窗口）'}。先调用 cu_list_apps 查看可用窗口。"
            self._window = w
            try:
                w.SetFocus()
            except Exception:  # noqa: BLE001
                pass
            r = w.BoundingRectangle
            return f"已聚焦窗口「{w.Name[:80]}」（pid={w.ProcessId}，{r.right - r.left}×{r.bottom - r.top}）"

    def wait_window(self, title, timeout=10):
        with self._lock:
            deadline = time.time() + max(1, int(timeout))
            while time.time() < deadline:
                w = self._resolve_window(title)
                if w is not None:
                    self._window = w
                    return f"窗口已出现：「{w.Name[:80]}」（pid={w.ProcessId}）"
                time.sleep(0.5)
            return f"等待 {timeout}s 后仍未出现标题含「{title}」的窗口。"

    def close_window(self, spec=""):
        with self._lock:
            w = self._resolve_window(spec)
            if w is None:
                return f"找不到窗口：{spec}"
            hwnd = w.NativeWindowHandle
            WM_CLOSE = 0x0010
            ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            return f"已向窗口「{w.Name[:60]}」发送关闭请求（WM_CLOSE，等价点右上角 ×）。"

    # ---------- 观察 ---------- #
    def _shot(self, w, tag):
        if ImageGrab is None:
            return ""
        r = w.BoundingRectangle
        fn = f"{tag}_{self.owner}_{int(time.time())}.png"
        path = os.path.join(SHOT_DIR, fn)
        try:
            img = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom))
            img.save(path)
            return os.path.relpath(path, config.PROJECT_DIR)
        except Exception:  # noqa: BLE001
            return ""

    def inspect(self, spec="", max_depth=_MAX_DEPTH):
        with self._lock:
            w = self._resolve_window(spec)
            if w is None:
                return f"找不到窗口：{spec or '（当前无聚焦窗口）'}。先 cu_list_apps 再 cu_focus。"
            self._window = w
            self._elements = []
            lines = []
            truncated = [False]
            try:
                w.SetFocus()
            except Exception:  # noqa: BLE001
                pass

            def walk(c, depth, prefix=""):
                if len(self._elements) >= _MAX_NODES:
                    truncated[0] = True
                    return
                try:
                    ctype = c.ControlTypeName
                    name = (c.Name or "").replace("\n", " ")[:60]
                    aids = (c.AutomationId or "")[:30]
                    enabled = c.IsEnabled
                    focusable = c.IsKeyboardFocusable
                    r = c.BoundingRectangle
                    ww, hh = r.right - r.left, r.bottom - r.top
                except Exception:  # noqa: BLE001
                    return
                interactive = ctype in _INTERACTIVE
                structural = bool(name) and ctype in ("WindowControl", "PaneControl", "GroupControl",
                                                      "TabControl", "MenuBarControl", "ToolBarControl",
                                                      "TitleBarControl", "CustomControl")
                if not (interactive or structural or focusable):
                    # 无名字、不可交互的容器：只继续下钻，不占 eid
                    for ch in c.GetChildren():
                        walk(ch, depth + 1, prefix)
                    return
                eid = len(self._elements)
                self._elements.append(c)
                tags = []
                act = _TYPE_ACTIONS.get(ctype)
                if act:
                    tags.append(act)
                if not enabled:
                    tags.append("disabled")
                if aids:
                    tags.append(f"id={aids}")
                tag_s = (" (" + "/".join(tags) + ")") if tags else ""
                nm = f"「{name}」" if name else ""
                lines.append(f"{prefix}[{eid}] {ctype.replace('Control', '')}{nm}{tag_s} {ww}×{hh}")
                if depth < max_depth:
                    children = c.GetChildren()
                    for i, ch in enumerate(children):
                        walk(ch, depth + 1, prefix + "  ")

            walk(w, 0)
            shot = self._shot(w, "inspect")
            r = w.BoundingRectangle
            head = (f"【窗口】「{w.Name[:80]}」pid={w.ProcessId} "
                    f"{r.right - r.left}×{r.bottom - r.top}｜可交互/命名控件 {len(self._elements)} 个"
                    f"{'（已截断，加大 max_depth 或缩小范围）' if truncated[0] else ''}\n")
            tail = ("\n截图：" + shot + "\n操作时用 [eid] 指定控件；坐标 x/y 为窗口 0–1000 分数；"
                    "操作后请 cu_see 亲眼复核。" if shot else
                    "\n（截图不可用，仅控件树）")
            return head + "\n".join(lines[:_MAX_NODES + 5]) + tail

    def see(self, spec="", prompt=""):
        with self._lock:
            w = self._resolve_window(spec)
            if w is None:
                return f"找不到窗口：{spec}"
            rel = self._shot(w, "see")
            if not rel:
                return "截图失败（PIL ImageGrab 不可用），可改用 cu_inspect 读控件树。"
            ask = prompt or (
                "你是智能体的眼睛，正在看一个真实桌面软件窗口。客观描述：窗口标题与所属软件、"
                "主要区域和文字、可见按钮/输入框/菜单、当前状态、有无报错弹窗；"
                "如果在操作流程中，指出下一步最该点击的控件（描述其可见文字/位置）。"
            )
            desc = contracts.to_model_text(visual_tools.look_at_image(rel, ask))
            return f"【桌面所见 · 截图 {rel}】\n{desc}"

    # ---------- 操作 ---------- #
    def _el(self, eid):
        try:
            i = int(eid)
        except (TypeError, ValueError):
            return None
        if 0 <= i < len(self._elements):
            return self._elements[i]
        return None

    @staticmethod
    def _send_literal(text, submit=False):
        """向当前聚焦控件输入：含非 ASCII/换行时走剪贴板粘贴，否则 SendKeys。"""
        text = str(text)
        if any(ord(ch) > 127 or ch == "\n" for ch in text):
            uia.SetClipboardText(text)
            uia.SendKeys("{Ctrl}v{Ctrl}", interval=0.01, waitTime=0.05)
        else:
            safe = text.replace("{", "{{").replace("}", "}}")
            uia.SendKeys(safe, interval=0.01, waitTime=0.05)
        if submit:
            uia.SendKeys("{Enter}", waitTime=0.05)

    def click(self, eid=None, x=None, y=None, button="left", clicks=1, spec=""):
        with self._lock:
            el = self._el(eid) if eid is not None else None
            w = el.GetTopLevelControl() if el is not None else self._resolve_window(spec)
            if w is None and self._window is not None:
                w = self._window
            if el is None and w is None:
                return "没有可点击目标：请先 cu_inspect 获取 eid，或 cu_focus 指定窗口后给 x/y 坐标。"
            try:
                if el is not None:
                    el.SetFocus()
                if el is not None and x is None and y is None:
                    if str(button) == "right":
                        el.RightClick(waitTime=0.05)
                        return f"已右键控件 [{eid}]「{(el.Name or '')[:40]}」"
                    if int(clicks) >= 2:
                        el.DoubleClick(waitTime=0.05)
                        return f"已双击控件 [{eid}]「{(el.Name or '')[:40]}」"
                    el.Click(0.5, 0.5, waitTime=0.05)
                    return f"已点击控件 [{eid}]「{(el.Name or '')[:40]}」"
                r = w.BoundingRectangle
                px, py = _fraction_to_px(r, x if x is not None else 500, y if y is not None else 500)
                if str(button) == "right":
                    uia.RightClick(px, py, waitTime=0.05)
                    return f"已在窗口坐标 ({x},{y}) 右键单击"
                if int(clicks) >= 2:
                    uia.Click(px, py, waitTime=0.05)
                    uia.Click(px, py, waitTime=0.05)
                    return f"已在窗口坐标 ({x},{y}) 双击"
                uia.Click(px, py, waitTime=0.05)
                return f"已在窗口坐标 ({x},{y}) 单击"
            except Exception as e:  # noqa: BLE001
                return f"点击失败：{e}（控件可能已变化，重新 cu_inspect）"

    def type_text(self, text, eid=None, submit=False):
        with self._lock:
            el = self._el(eid) if eid is not None else None
            try:
                if el is not None:
                    el.SetFocus()
                    el.Click(0.5, 0.5, waitTime=0.03)
                elif self._window is not None:
                    self._window.SetFocus()
                self._send_literal(text, submit=bool(submit))
                return f"已输入文字（{len(str(text))} 字符{'，并回车' if submit else ''}）"
            except Exception as e:  # noqa: BLE001
                return f"输入失败：{e}（请重新 cu_inspect 并用有效 eid）"

    def press(self, key, modifiers=None):
        with self._lock:
            k = str(key or "").strip().lower()
            token = _KEY_MAP.get(k, k.upper() if len(k) == 1 else "")
            if not token:
                return f"不支持的键：{key}"
            mods = [_MODS.get(str(m).strip().lower()) for m in (modifiers or [])]
            mods = [m for m in mods if m]
            combo = "".join("{" + m + "}" for m in mods) + "{" + token + "}" + "".join("{" + m + "}" for m in mods)
            try:
                uia.SendKeys(combo, waitTime=0.05)
                return f"已按键：{'+'.join([m.lower() for m in mods] + [k])}"
            except Exception as e:  # noqa: BLE001
                return f"按键失败：{e}"

    def set_value(self, eid, value):
        with self._lock:
            el = self._el(eid)
            if el is None:
                return f"eid {eid} 已失效，重新 cu_inspect。"
            try:
                pat = el.GetPattern(uia.PatternId.ValuePattern)
                if pat is None:
                    return f"控件 [{eid}] 不支持直接设值（ValuePattern），可改用 cu_click + cu_type。"
                el.SetFocus()
                pat.SetValue(str(value))
                return f"已把控件 [{eid}] 的值设置为：{str(value)[:80]}"
            except Exception as e:  # noqa: BLE001
                return f"设值失败：{e}"

    def action(self, eid, act):
        """控件的可访问性动作：invoke / toggle / select / expand / collapse。"""
        with self._lock:
            el = self._el(eid)
            if el is None:
                return f"eid {eid} 已失效，重新 cu_inspect。"
            act = str(act or "").strip().lower()
            try:
                el.SetFocus()
                if act == "invoke":
                    p = el.GetPattern(uia.PatternId.InvokePattern)
                    if p is None:
                        return f"控件 [{eid}] 不支持 invoke。"
                    p.Invoke()
                elif act == "toggle":
                    p = el.GetPattern(uia.PatternId.TogglePattern)
                    if p is None:
                        return f"控件 [{eid}] 不支持 toggle。"
                    p.Toggle()
                elif act == "select":
                    p = el.GetPattern(uia.PatternId.SelectionItemPattern)
                    if p is None:
                        return f"控件 [{eid}] 不支持 select。"
                    p.Select()
                elif act == "expand":
                    p = el.GetPattern(uia.PatternId.ExpandCollapsePattern)
                    if p is None:
                        return f"控件 [{eid}] 不支持 expand。"
                    p.Expand()
                elif act == "collapse":
                    p = el.GetPattern(uia.PatternId.ExpandCollapsePattern)
                    if p is None:
                        return f"控件 [{eid}] 不支持 collapse。"
                    p.Collapse()
                else:
                    return f"不支持的动作 {act}（可选 invoke/toggle/select/expand/collapse）。"
                return f"已对控件 [{eid}] 执行动作：{act}"
            except Exception as e:  # noqa: BLE001
                return f"动作失败：{e}"

    def scroll(self, direction="down", pages=1, eid=None, spec=""):
        with self._lock:
            el = self._el(eid) if eid is not None else (self._resolve_window(spec) or self._window)
            if el is None:
                return "没有滚动目标：先 cu_focus/cu_inspect。"
            n = max(1, int(pages))
            try:
                if str(direction) == "up":
                    el.WheelUp(n, waitTime=0.05)
                    return f"已向上滚动 {n} 格"
                el.WheelDown(n, waitTime=0.05)
                return f"已向下滚动 {n} 格"
            except Exception:  # noqa: BLE001
                try:
                    r = el.BoundingRectangle
                    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
                    uia.MoveTo(cx, cy)
                    (uia.WheelUp if str(direction) == "up" else uia.WheelDown)(n)
                    return f"已在窗口中部向{direction}滚动 {n} 格（全局滚轮兜底）"
                except Exception as e:  # noqa: BLE001
                    return f"滚动失败：{e}"

    def drag(self, from_x, from_y, to_x, to_y, spec=""):
        with self._lock:
            w = self._resolve_window(spec) or self._window
            if w is None:
                return "没有拖拽目标窗口：先 cu_focus。"
            try:
                r = w.BoundingRectangle
                x1, y1 = _fraction_to_px(r, from_x, from_y)
                x2, y2 = _fraction_to_px(r, to_x, to_y)
                uia.DragDrop(x1, y1, x2, y2, waitTime=0.15)
                return f"已从 ({from_x},{from_y}) 拖拽到 ({to_x},{to_y})"
            except Exception as e:  # noqa: BLE001
                return f"拖拽失败：{e}"


# ---------- 会话注册表 ---------- #
_sessions = {}
_reg_lock = threading.Lock()


def get_session(owner):
    with _reg_lock:
        s = _sessions.get(owner)
        if s is None:
            s = ComputerSession(owner)
            _sessions[owner] = s
        return s


# ---------- 统一入口 ---------- #
# 副作用分类（S6 恢复矩阵）：只读操作可安全重放，其余是外部动作
_READ_ONLY = {"cu_list_apps", "cu_focus", "cu_wait_window", "cu_inspect", "cu_see"}


def call_tool(owner, name, args):
    if uia is None:
        return contracts.failure("uia_missing", "电脑操作不可用：uiautomation 未安装（pip install uiautomation）。")
    s = get_session(owner)
    a = args or {}
    side = "read" if name in _READ_ONLY else "external"
    try:
        if name == "cu_list_apps":
            return contracts.success(s.list_apps(), side_effect=side)
        if name == "cu_launch":
            return contracts.success(s.launch(a.get("app", "")), side_effect=side)
        if name == "cu_focus":
            return contracts.success(s.focus(a.get("window", "")), side_effect=side)
        if name == "cu_wait_window":
            return contracts.success(s.wait_window(a.get("title", ""), int(a.get("timeout", 10))),
                                     side_effect=side)
        if name == "cu_close_window":
            return contracts.success(s.close_window(a.get("window", "")), side_effect=side)
        if name == "cu_inspect":
            return contracts.success(s.inspect(a.get("window", ""), int(a.get("max_depth", _MAX_DEPTH))),
                                     side_effect=side)
        if name == "cu_see":
            return contracts.success(s.see(a.get("window", ""), a.get("prompt", "")), side_effect=side)
        if name == "cu_click":
            return contracts.success(
                s.click(a.get("eid"), a.get("x"), a.get("y"),
                        a.get("button", "left"), int(a.get("clicks", 1)), a.get("window", "")),
                side_effect=side)
        if name == "cu_type":
            return contracts.success(s.type_text(a.get("text", ""), a.get("eid"), bool(a.get("submit"))),
                                     side_effect=side)
        if name == "cu_press":
            return contracts.success(s.press(a.get("key", ""), a.get("modifiers")), side_effect=side)
        if name == "cu_set_value":
            return contracts.success(s.set_value(a.get("eid"), a.get("value", "")), side_effect=side)
        if name == "cu_action":
            return contracts.success(s.action(a.get("eid"), a.get("action", "")), side_effect=side)
        if name == "cu_scroll":
            return contracts.success(
                s.scroll(a.get("direction", "down"), int(a.get("pages", 1)),
                         a.get("eid"), a.get("window", "")),
                side_effect=side)
        if name == "cu_drag":
            return contracts.success(
                s.drag(a.get("from_x"), a.get("from_y"), a.get("to_x"), a.get("to_y"),
                       a.get("window", "")),
                side_effect=side)
    except Exception as e:  # noqa: BLE001  电脑控制异常不允许炸掉主循环
        return contracts.failure("computer_error", f"电脑操作出错：{e}", retryable=True,
                                 side_effect=side)
    return contracts.failure("unknown_tool", f"未知电脑操作工具：{name}")


# 被动观察类（哨兵直接放行）
PASSIVE_TOOLS = {"cu_list_apps", "cu_focus", "cu_wait_window", "cu_inspect", "cu_see"}
# 真实操控类（哨兵 warn：ask 模式弹审批框，auto 模式审计后放行）
MUTATING_TOOLS = {"cu_click", "cu_type", "cu_press", "cu_set_value", "cu_action",
                  "cu_scroll", "cu_drag", "cu_launch", "cu_close_window"}

TOOL_NAMES = PASSIVE_TOOLS | MUTATING_TOOLS


COMPUTER_TOOL_DECLS = [
    {"type": "function", "function": {"name": "cu_list_apps",
        "description": "列出桌面上所有可见窗口（pid、进程名、窗口标题、尺寸），是电脑操作的第一步。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "cu_focus",
        "description": "把指定窗口置前聚焦。window 填 cu_list_apps 里的 pid 或标题关键词；之后 inspect/操作默认针对它。",
        "parameters": {"type": "object", "properties": {"window": {"type": "string", "description": "pid 或标题关键词"}}}}},
    {"type": "function", "function": {"name": "cu_inspect",
        "description": "读取目标窗口的 UI 控件树并截图。返回带 [eid] 的控件清单和截图路径；点击/输入等操作必须用这里拿到的 eid。eid 仅本次有效，界面变化后必须重新 inspect。",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string", "description": "pid 或标题关键词；省略=当前聚焦窗口"},
            "max_depth": {"type": "integer", "description": "控件树深度 1-12，默认 6（层级过深时调大）"}}}}},
    {"type": "function", "function": {"name": "cu_see",
        "description": "对目标窗口截图并交给视觉模型描述（你的眼睛）。每次写操作后都应用它亲眼确认结果，而不是凭空假设成功。",
        "parameters": {"type": "object", "properties": {
            "window": {"type": "string"},
            "prompt": {"type": "string", "description": "想重点确认什么（可选）"}}}}},
    {"type": "function", "function": {"name": "cu_launch",
        "description": "启动桌面应用（应用名如 notepad、calc，或可执行文件完整路径/文档路径）。",
        "parameters": {"type": "object", "properties": {"app": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "cu_click",
        "description": "鼠标点击。优先用 cu_inspect 得到的 eid 点控件；没有合适控件时给窗口相对坐标 x/y（0-1000 分数）。",
        "parameters": {"type": "object", "properties": {
            "eid": {"type": "integer", "description": "cu_inspect 输出的控件编号"},
            "x": {"type": "number", "description": "窗口横向 0-1000"},
            "y": {"type": "number", "description": "窗口纵向 0-1000"},
            "button": {"type": "string", "description": "left（默认）/right"},
            "clicks": {"type": "integer", "description": "1=单击（默认），2=双击"},
            "window": {"type": "string", "description": "坐标点击时的窗口 pid/标题（省略用已聚焦窗口）"}}}}},
    {"type": "function", "function": {"name": "cu_type",
        "description": "向控件输入文字（中文/多行自动走剪贴板粘贴）。eid 省略时输入到当前聚焦窗口；submit=true 输完按回车。",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"}, "eid": {"type": "integer"},
            "submit": {"type": "boolean"}}}}},
    {"type": "function", "function": {"name": "cu_press",
        "description": "按键，如 enter / esc / tab / space / up/down/pagedown；modifiers 传 [\"ctrl\"]/[\"alt\"]/[\"shift\"] 组合键。Win 系统键被安全策略禁止。",
        "parameters": {"type": "object", "properties": {
            "key": {"type": "string"},
            "modifiers": {"type": "array", "items": {"type": "string"}}}}}},
    {"type": "function", "function": {"name": "cu_set_value",
        "description": "通过系统 Value 接口直接设置输入框/单元格的值（比模拟键入快，不支持的控件会提示改用 cu_click+cu_type）。",
        "parameters": {"type": "object", "properties": {"eid": {"type": "integer"}, "value": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "cu_action",
        "description": "执行控件的系统动作：invoke（按钮/菜单/链接）、toggle（勾选框）、select（单选/列表项）、expand、collapse。",
        "parameters": {"type": "object", "properties": {
            "eid": {"type": "integer"},
            "action": {"type": "string", "description": "invoke/toggle/select/expand/collapse"}}}}},
    {"type": "function", "function": {"name": "cu_scroll",
        "description": "滚动鼠标滚轮。direction=down（默认）/up，pages=滚动格数。",
        "parameters": {"type": "object", "properties": {
            "direction": {"type": "string"}, "pages": {"type": "integer"},
            "eid": {"type": "integer"}, "window": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "cu_drag",
        "description": "在窗口内拖拽：from_x/from_y → to_x/to_y，均为 0-1000 窗口相对坐标。",
        "parameters": {"type": "object", "properties": {
            "from_x": {"type": "number"}, "from_y": {"type": "number"},
            "to_x": {"type": "number"}, "to_y": {"type": "number"},
            "window": {"type": "string"}}}}},
    {"type": "function", "function": {"name": "cu_wait_window",
        "description": "等待指定标题的窗口出现（启动应用后用），timeout 秒。",
        "parameters": {"type": "object", "properties": {"title": {"type": "string"}, "timeout": {"type": "integer"}}}}},
    {"type": "function", "function": {"name": "cu_close_window",
        "description": "请求关闭窗口（等价点右上角 ×，若有未保存内容系统会自己弹保存确认）。",
        "parameters": {"type": "object", "properties": {"window": {"type": "string"}}}}},
]
