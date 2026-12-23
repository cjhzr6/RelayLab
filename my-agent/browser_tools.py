# -*- coding: utf-8 -*-
"""浏览器操作能力：让智能体像人一样「看见并操作」一个真实的 Chromium。

- 每个 owner（主智能体 / 子智能体 / 审查员）拥有一个持久浏览器会话，页面状态跨工具保持；
- 默认弹出可见窗口（开发者能看到 AI 的操作过程），可用环境变量 AGENT_BROWSER_HEADLESS=1 无头；
- browser_see 会截图并交给读图模型，返回「它看到了什么」——这是智能体的眼睛；
- 每个会话自带锁，即使智能体并行调用多个浏览器工具也不会踩 Playwright 线程约束。
"""
import os
import threading
import time

from playwright.sync_api import sync_playwright

import config
import contracts
import visual_tools

SHOT_DIR = os.path.join(config.PROJECT_DIR, "browser_shots")
_HEADLESS = os.getenv("AGENT_BROWSER_HEADLESS", "0") == "1"


def _resolve_target(target):
    """URL 原样；本地文件相对项目目录解析为 file:/// URL。"""
    if target.startswith(("http://", "https://", "file://", "about:")):
        return target
    p = os.path.abspath(os.path.join(config.PROJECT_DIR, target))
    return "file:///" + p.replace("\\", "/")


def _locate(page, selector):
    """支持 CSS 选择器与 text=xxx 文本定位。"""
    if selector.startswith("text="):
        return page.get_by_text(selector[5:].strip()).first
    return page.locator(selector).first


class BrowserSession:
    def __init__(self, owner):
        self.owner = owner
        self._lock = threading.RLock()
        self._pw = None
        self._browser = None
        self._page = None
        # Playwright 的 sync API 绑定在创建它的线程/事件循环上：跨线程调用会直接崩
        # （"Cannot switch to a different thread"）。这里锁定归属线程，越界调用给明确错误。
        self._thread_id = threading.get_ident()
        os.makedirs(SHOT_DIR, exist_ok=True)

    def owns_current_thread(self):
        return threading.get_ident() == self._thread_id

    def _check_thread(self):
        if not self.owns_current_thread():
            raise RuntimeError(
                f"浏览器会话「{self.owner}」属于线程 {self._thread_id}，当前线程 "
                f"{threading.get_ident()} 不能直接使用（Playwright sync API 跨线程会崩）。"
                "请在创建会话的线程里调用，或改用 screenshot_web / look_at_image 等无状态工具。")

    # ---------- 生命周期 ----------
    def _ensure(self):
        if self._page is not None:
            try:
                _ = self._page.url  # 探测连接是否还活着
                return self._page
            except Exception:  # noqa: BLE001
                self.close()
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=_HEADLESS,
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        ctx = self._browser.new_context(viewport={"width": 1366, "height": 820}, no_viewport=False)
        self._page = ctx.new_page()
        return self._page

    def close(self):
        with self._lock:
            for obj, attr in ((self._browser, "close"), (self._pw, "stop")):
                try:
                    if obj is not None:
                        getattr(obj, attr)()
                except Exception:  # noqa: BLE001
                    pass
            self._page, self._browser, self._pw = None, None, None

    # ---------- 操作 ----------
    def open(self, url):
        with self._lock:
            page = self._ensure()
            full = _resolve_target(url)
            page.goto(full, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:  # noqa: BLE001
                pass
            return f"已打开 {full}｜标题：{page.title()[:80]}"

    def see(self, prompt=""):
        """截图 + 读图模型描述，返回智能体能理解的视觉观察。"""
        with self._lock:
            page = self._ensure()
            fn = f"see_{self.owner}_{int(time.time())}.png"
            path = os.path.join(SHOT_DIR, fn)
            page.screenshot(path=path, full_page=False)
        ask = prompt or (
            "你是智能体的眼睛。请客观描述当前浏览器画面：页面标题/URL、主要区域和文字、"
            "可见的按钮输入框、当前状态、是否有报错或明显布局问题；如果在操作流程中，"
            "指出下一步最可能要点击的元素及其 CSS 选择器或可见文字。"
        )
        rel = os.path.relpath(path, config.PROJECT_DIR)
        desc = contracts.to_model_text(visual_tools.look_at_image(rel, ask))
        return f"【浏览器所见 · 截图 {rel}】\n{desc}"

    def click(self, selector):
        with self._lock:
            page = self._ensure()
            el = _locate(page, selector)
            el.wait_for(state="visible", timeout=8000)
            el.click(timeout=8000)
            page.wait_for_timeout(500)
            return f"已点击 {selector}｜当前 URL：{page.url}"

    def type(self, selector, text, submit=False):
        with self._lock:
            page = self._ensure()
            el = _locate(page, selector)
            el.wait_for(state="visible", timeout=8000)
            el.click(timeout=8000)
            el.fill(str(text), timeout=8000)
            if submit:
                el.press("Enter")
                page.wait_for_timeout(800)
            return f"已在 {selector} 输入文字{'并回车' if submit else ''}"

    def press(self, key):
        with self._lock:
            page = self._ensure()
            page.keyboard.press(key)
            page.wait_for_timeout(300)
            return f"已按键 {key}"

    def wait(self, target):
        with self._lock:
            page = self._ensure()
            if target.isdigit():
                page.wait_for_timeout(int(target))
                return f"已等待 {target}ms"
            page.locator(target).first.wait_for(state="visible", timeout=15000)
            return f"元素已出现：{target}"

    def eval_js(self, js):
        with self._lock:
            page = self._ensure()
            val = page.evaluate(js)
            text = str(val)
            return text[:3000] + ("…（已截断）" if len(text) > 3000 else "")

    def get_text(self, selector="body"):
        with self._lock:
            page = self._ensure()
            txt = _locate(page, selector).inner_text(timeout=8000)
            return txt[:4000] + ("…（已截断）" if len(txt) > 4000 else "")

    def scroll(self, direction="down"):
        mapping = {"down": "PageDown", "up": "PageUp"}
        with self._lock:
            page = self._ensure()
            page.keyboard.press(mapping.get(direction, "PageDown"))
            return f"已向{direction}滚动一屏"


# ---------- 会话注册表（owner -> session） ----------
_sessions = {}
_reg_lock = threading.Lock()


def close_session(owner):
    """关闭并移除某个 owner 的浏览器会话（取消 run / 退出时调用，避免线程残留）。"""
    with _reg_lock:
        s = _sessions.pop(owner, None)
    if s is not None:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
    return s is not None


def get_session(owner):
    created = False
    with _reg_lock:
        s = _sessions.get(owner)
        if s is None:
            s = BrowserSession(owner)
            _sessions[owner] = s
            created = True
    if created:
        # 登记到当前 run：取消/退出时把浏览器会话一起关掉，不留残留线程
        try:
            import runtime
            import tracing
            runtime.register_browser(tracing.current_run_id(), owner)
        except Exception:  # noqa: BLE001
            pass
    return s


# ---------- 给 agent 用的统一入口：call_tool(owner, name, args) ----------
# 副作用分类（S6 恢复矩阵用）：只读操作可安全重放，点击/输入/打开属于外部动作
_READ_ONLY = {"browser_see", "browser_eval", "browser_get_text", "browser_wait"}


def call_tool(owner, name, args):
    s = get_session(owner)
    args = args or {}
    side = "read" if name in _READ_ONLY else "external"
    if not s.owns_current_thread():
        # 跨线程 = 必崩，提前给可判定的失败，不让 Playwright 抛底层异常
        return contracts.failure(
            "browser_thread_conflict",
            f"浏览器会话「{owner}」由线程 {s._thread_id} 创建，当前线程不能使用"
            "（Playwright 同步 API 跨线程会崩溃）。请在原线程调用，或改用 screenshot_web。",
            retryable=False, side_effect=side)
    try:
        if name == "browser_open":
            return contracts.success(s.open(args.get("url", "")), side_effect=side)
        if name == "browser_see":
            return contracts.success(s.see(args.get("prompt", "")), side_effect=side)
        if name == "browser_click":
            return contracts.success(s.click(args.get("selector", "")), side_effect=side)
        if name == "browser_type":
            return contracts.success(
                s.type(args.get("selector", ""), args.get("text", ""), bool(args.get("submit"))),
                side_effect=side)
        if name == "browser_press":
            return contracts.success(s.press(args.get("key", "")), side_effect=side)
        if name == "browser_wait":
            return contracts.success(s.wait(str(args.get("target", "500"))), side_effect=side)
        if name == "browser_eval":
            return contracts.success(s.eval_js(args.get("js", "")), side_effect=side)
        if name == "browser_get_text":
            return contracts.success(s.get_text(args.get("selector", "body")), side_effect=side)
        if name == "browser_scroll":
            return contracts.success(s.scroll(args.get("direction", "down")), side_effect=side)
        if name == "browser_close":
            s.close()
            return contracts.success("浏览器会话已关闭", side_effect=side)
    except Exception as e:  # noqa: BLE001
        return contracts.failure("browser_error", f"浏览器操作失败：{e}", retryable=True,
                                 side_effect=side)
    return contracts.failure("unknown_tool", f"未知浏览器工具：{name}")


TOOL_NAMES = {
    "browser_open", "browser_see", "browser_click", "browser_type", "browser_press",
    "browser_wait", "browser_eval", "browser_get_text", "browser_scroll", "browser_close",
}


BROWSER_TOOL_DECLS = [
    {"type": "function", "function": {"name": "browser_open",
        "description": "在你专属的可见 Chromium 浏览器中打开 URL 或本地 HTML 文件（相对路径基于项目目录）。页面状态会保持，供后续 browser_click/browser_type 操作。",
        "parameters": {"type": "object", "properties": {"url": {"type": "string", "description": "http(s):// 地址，或本地 .html 文件相对路径，如 mypage.html"}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "browser_see",
        "description": "立刻看一眼当前浏览器画面：自动截图并用视觉模型描述你看到的内容（布局/文字/按钮/报错/下一步建议）。做完网页或怀疑界面有问题时，用它亲眼确认，而不是凭空猜测。",
        "parameters": {"type": "object", "properties": {"prompt": {"type": "string", "description": "想重点看什么，如『按钮是否居中、表单能否提交』（可选）"}}, "required": []}}},
    {"type": "function", "function": {"name": "browser_click",
        "description": "点击页面元素。selector 用 CSS 选择器；也支持 text=按钮文字 直接按可见文字点击。",
        "parameters": {"type": "object", "properties": {"selector": {"type": "string"}}, "required": ["selector"]}}},
    {"type": "function", "function": {"name": "browser_type",
        "description": "向输入框填入文字。selector 支持 CSS 或 text=标签文字；submit=true 则填完按回车。",
        "parameters": {"type": "object", "properties": {"selector": {"type": "string"}, "text": {"type": "string"},
                       "submit": {"type": "boolean", "description": "是否自动回车提交，默认 false"}},
                       "required": ["selector", "text"]}}},
    {"type": "function", "function": {"name": "browser_press",
        "description": "在页面上按键盘键，如 Enter / Escape / Tab / Control+A。",
        "parameters": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}}},
    {"type": "function", "function": {"name": "browser_wait",
        "description": "等待：传毫秒数字（如 1000）固定等待；传 CSS 选择器则等待该元素出现。",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}}},
    {"type": "function", "function": {"name": "browser_eval",
        "description": "在页面执行只读/安全的 JavaScript，返回结果（最多 3000 字符）。用于读取 DOM 状态做判断。",
        "parameters": {"type": "object", "properties": {"js": {"type": "string"}}, "required": ["js"]}}},
    {"type": "function", "function": {"name": "browser_get_text",
        "description": "读取页面或某元素的可见文本（默认整个 body），用于核对页面实际显示了什么。",
        "parameters": {"type": "object", "properties": {"selector": {"type": "string", "description": "CSS 选择器，默认 body"}}, "required": []}}},
    {"type": "function", "function": {"name": "browser_scroll",
        "description": "滚动页面一屏，direction: down（默认）/ up。",
        "parameters": {"type": "object", "properties": {"direction": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {"name": "browser_close",
        "description": "关闭你的浏览器会话（下次调用会重新开一个干净的）。",
        "parameters": {"type": "object", "properties": {}}}},
]
