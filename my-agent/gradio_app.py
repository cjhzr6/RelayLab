"""认知智能体 · 网页界面（Gradio 6.x）。

设计：现代、克制、精美的暗色界面。
- 用户可见：优雅的对话流 + 精致的顶栏 + 圆角输入框。
- AI 内部（记事本 / 任务清单 / 折叠记忆 / 实时日志）收进底部默认折叠的次要区。
- 语音输入 + 图片上传作为紧凑的辅助输入。
"""
import base64
import html
import json
import os
import queue
import re
import sys
import threading
import time

import gradio as gr

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(_HERE, ".env"))

from agent import CognitiveAgent
from subconscious import sleeper
from concierge import Concierge
from human import Human  # noqa: E402
import approval  # noqa: E402
import config  # noqa: E402
import hear_tools  # noqa: E402
import sessions  # noqa: E402
import subagents  # noqa: E402

ACCENT = "#2dd4bf"

# --------------------------------------------------------------------------- #
# 全局状态
# --------------------------------------------------------------------------- #
# 回到上次关闭时所在的会话（会话名持久化在 sessions/_app.json），而不是每次都从 default 开始
_BOOT_SESSION = sessions.last_session(config.SESSION_NAME)
sessions.ensure(_BOOT_SESSION)
agent = CognitiveAgent(session=_BOOT_SESSION)
human = Human()

# 危险操作审批（ask 模式）：每次待审动作一条独立记录（approval id + nonce + TTL），
# UI 按队列逐个展示；批准只唤醒对应 id，不再使用全局单 Event（旧实现会两个审批串台）。
_approval_queue = []   # [handle, ...]
_approval_lock = threading.Lock()


def _approve_callback(handle):
    """后台工具线程调用：把句柄交给 UI 排队，然后只等这一个 id 的决定。"""
    with _approval_lock:
        _approval_queue.append(handle)
    return approval.await_decision(handle)


# 审批模式（auto/ask）：由状态栏按钮动态切换
_approval_mode = config.APPROVAL_MODE
agent.set_approval_mode(_approval_mode, _approve_callback)

in_q = queue.Queue()
out_q = queue.Queue()
tool_log = []
log_lock = threading.Lock()

state = {"busy": False, "clarify": False}
chat = []
chat_lock = threading.Lock()
PENDING = None

_chat_version = 0
_served_version = -1

# 思考流：结构化活动时间线 + 多智能体窗口 + 预览截图
feed_entries = []          # list of {time, cat, text}
agent_windows = {}         # 会话名 -> 状态
_preview_mtime = 0.0
_preview_path = None

THINKING = "思考中 …"

# --------------------------------------------------------------------------- #
# 聊天记录持久化：界面聊天流是 ui_chat.json 的镜像
# （用户消息/智能体答复/思考步骤/审查员通知全部落盘，关闭后原样恢复）
# --------------------------------------------------------------------------- #
_ui_session = agent.session_name   # 当前聊天流绑定的会话（/session 切换时随之迁移）
_chat_dirty = False
_last_chat_save = 0.0
_CHAT_SAVE_INTERVAL = 1.0          # 思考步骤高频刷新时限流，用户发消息/收到答复时强制即写


def _persist_chat_locked(force=False):
    """把当前聊天流落盘。调用方必须已持有 chat_lock。"""
    global _chat_dirty, _last_chat_save
    now = time.time()
    if not force and (not _chat_dirty or now - _last_chat_save < _CHAT_SAVE_INTERVAL):
        return
    try:
        sessions.save_ui_chat(_ui_session, chat)
        _chat_dirty = False
        _last_chat_save = now
        sessions.save_app_state({"last_session": _ui_session, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:  # noqa: BLE001  落盘失败绝不能拖垮界面
        pass


def _mark_runtime_busy(task):
    try:
        sessions.save_runtime(_ui_session, {
            "busy": True, "task": (task or "")[:500],
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    except Exception:  # noqa: BLE001
        pass


def _mark_runtime_idle():
    try:
        sessions.save_runtime(_ui_session, {"busy": False, "task": ""})
    except Exception:  # noqa: BLE001
        pass


def _interrupt_note(task_desc):
    t = (task_desc or "").strip()
    tail = f"（未完成任务：{t[:80]}）" if t else ""
    return f"（应用上次在任务执行过程中被关闭，该轮已中断{tail}；需要继续请重新发送任务）"


_ACTION_CN = {
    "replay": "只读操作，可安全重放",
    "already_applied": "已确认生效（按文件 sha256 对账）",
    "re_execute": "未生效，需要重新执行",
    "unknown": "结果不明，需人工确认",
}


def _recovery_note(records):
    """启动恢复提示（S6）：上个进程中断留下的动作结果不明 → 明确列出，绝不假装完成。"""
    if not records:
        return ""
    lines = []
    for rec in records:
        items = rec.get("items") or []
        task = (rec.get("task") or "").strip().replace("\n", " ")[:60]
        lines.append(f"⚠️ **上次运行中断**：「{task}」有 {len(items)} 个动作未确认结果")
        for it in items:
            lines.append(f"- `{it.get('tool')}`：{_ACTION_CN.get(it.get('action'), it.get('action'))}")
        if rec.get("requires_confirmation"):
            lines.append("- 结论：**未验证**，需要你确认后再继续，系统不会自动重试外部动作。")
        lines.append("")
    return "\n".join(lines).strip()


def _restore_chat_at_boot():
    """启动恢复：把上次的聊天记录原样装回对话流；上次若在任务中被关，留下中断标记。"""
    global chat, state
    items = sessions.load_ui_chat(_ui_session)
    rt = sessions.load_runtime(_ui_session)
    interrupted = False
    if items and items[-1].get("content") == THINKING:
        items[-1] = {"role": "assistant", "content": _interrupt_note(rt.get("task", ""))}
        interrupted = True
    elif rt.get("busy"):
        items.append({"role": "assistant", "content": _interrupt_note(rt.get("task", ""))})
        interrupted = True
    # S6：state.db 里 running 的动作说明上次进程是硬崩/被杀，逐个列出结果不明的动作
    note = _recovery_note(getattr(agent, "recovery_notes", None))
    if note:
        items.append({"role": "assistant", "content": note})
        interrupted = True
    with chat_lock:
        chat = items
        if interrupted:
            _persist_chat_locked(force=True)
    _mark_runtime_idle()
    state["busy"] = False  # 新进程永远从空闲态起步，绝不自动重跑上次的任务


_restore_chat_at_boot()

# --------------------------------------------------------------------------- #
# 梁氏强度变阻器（背景）：随「思考强度」变化
# 概念源自 GitHub 项目「滑动变祖器：31 级梁系强度校准器」——
# 老梁 → 小梁 → 梁子 → 梁圣 → 梁神 → 梁祖，思考强度越高，形象越「神化」。
# 沙箱无法下载原图，这里用 SVG 重现「变阻器 + 光晕 + 分档」的视觉语言。
# --------------------------------------------------------------------------- #
_STAGES = [
    ("老梁", (0, 5)),
    ("小梁", (6, 10)),
    ("梁子", (11, 15)),
    ("梁圣", (16, 20)),
    ("梁神", (21, 25)),
    ("梁祖", (26, 30)),
]
_COLORS = [
    (91, 101, 114),    # 老梁 · 灰
    (124, 138, 160),   # 小梁 · 石板蓝
    (45, 212, 191),    # 梁子 · 青
    (34, 211, 238),    # 梁圣 · 亮青
    (251, 191, 36),    # 梁神 · 金
    (255, 247, 237),   # 梁祖 · 白炽
]

_intensity = 0.0
_intensity_target = 0.0
_intensity_lock = threading.Lock()
_manual_level = 0.0
_locked = False
_dragging = False
_last_drag_time = 0.0
_last_bg_update = 0.0
_last_bg_level = -1


def _stage_of(i):
    i = max(0, min(30, int(round(i))))
    for idx, (name, (lo, hi)) in enumerate(_STAGES):
        if lo <= i <= hi:
            return idx, name, i
    return 5, "梁祖", 30


def _blend(c1, c2, t):
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def _hex(c):
    return "#%02x%02x%02x" % c


def _level_from_status(msg):
    m = msg or ""
    if "多分支" in m:
        return 29
    if "汇合" in m:
        return 24
    if "思考完成" in m or "外派" in m or "自检" in m:
        return 19
    if "复杂" in m:
        return 16
    if "执行工具" in m:
        return 15
    if "自动接续" in m:
        return 14
    if "简单" in m:
        return 5
    return 8


def _bump_intensity(msg):
    global _intensity_target
    lvl = _level_from_status(msg)
    with _intensity_lock:
        _intensity_target = max(_intensity_target, float(lvl))


def _step_intensity():
    global _intensity, _intensity_target
    with _intensity_lock:
        if _locked:
            # 锁定：强度固定为手动值，思考过程中不再自动调节
            _intensity = _manual_level
            _intensity_target = _manual_level
            return _intensity
        if state["busy"]:
            floor = max(14.0 if getattr(agent, "_difficulty", "hard") == "hard" else 4.0, _manual_level)
            _intensity_target = max(_intensity_target, floor)
            # 每 0.15s 调一次，因子按此缩放（等价于原来的每秒 0.18 / 0.30）
            _intensity += (_intensity_target - _intensity) * 0.027
            # 无新信号时目标缓慢回落（强度自然下降，但不低于下限）
            _intensity_target = max(floor, _intensity_target - 0.045)
        else:
            # 空闲：回落到手动设定的基线
            _intensity_target = _manual_level
            _intensity += (_manual_level - _intensity) * 0.014
        return _intensity


_frame_cache = {}


def _frame_src(i):
    """读取对应档位的原版梁文峰帧图（assets/liang/frames），转成 data URL（带缓存）。"""
    i = max(0, min(30, int(round(i))))
    if i not in _frame_cache:
        p = os.path.join(_HERE, "assets", "liang", "frames", f"frame-{i:02d}.webp")
        try:
            with open(p, "rb") as f:
                _frame_cache[i] = "data:image/webp;base64," + base64.b64encode(f.read()).decode()
        except OSError:
            _frame_cache[i] = ""
    return _frame_cache[i]


def _preload_html():
    """预加载全部 31 帧，避免切图时因重新解码产生的白闪。"""
    tags = []
    for i in range(31):
        src = _frame_src(i)
        if src:
            tags.append(f'<img src="{src}" alt="" />')
    return (
        '<div style="display:none;width:0;height:0;overflow:hidden" aria-hidden="true">'
        + "".join(tags) + "</div>"
    )


def _hex_to_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


_LIGHT_THEME = {
    "bg": "#f6f7f8", "surface": "#ffffff", "surface-2": "#eef0f2", "border": "#d9dbdf",
    "text": "#1b1c1f", "text-dim": "#565a60", "text-faint": "#9aa0a8", "accent": "#2563eb",
}
_DARK_THEME = {
    "bg": "#141414", "surface": "#1f1f1f", "surface-2": "#2b2b2b", "border": "#2b2b2b",
    "text": "#ededeb", "text-dim": "#999999", "text-faint": "#6b7280", "accent": "#3b82f6",
}


_SURFACE_KEYS = {"surface", "surface-2"}


def _theme_style(level):
    """低强度浅色主题 → 高强度深色主题，随思考强度连续过渡（覆盖 :root 变量）。"""
    if level <= 4.0:
        t = 0.0
    else:
        t = min(1.0, (level - 4.0) / 26.0)
    lines = []
    for key in _LIGHT_THEME:
        c = _blend(_hex_to_rgb(_LIGHT_THEME[key]), _hex_to_rgb(_DARK_THEME[key]), t)
        if key in _SURFACE_KEYS:
            # 面板半透明：不挡背景，配合 backdrop-blur 保证文字清晰
            lines.append(f"--{key}: rgba({c[0]}, {c[1]}, {c[2]}, 0.58);")
        else:
            lines.append(f"--{key}: {_hex(c)};")
    return "<style>:root{" + "".join(lines) + "}</style>"


def _liang_bg_html(level):
    """背景：随思考强度 0–30 连续变化，相邻帧按小数部分交叉淡入淡出（丝滑换图）。"""
    level = max(0.0, min(30.0, float(level)))
    lo = min(int(level), 29)
    hi = lo + 1
    frac = level - lo

    # 颜色：跨 6 档连续插值
    cpos = level / 30.0 * (len(_COLORS) - 1)
    ci = min(int(cpos), len(_COLORS) - 2)
    ct = cpos - ci
    c = _blend(_COLORS[ci], _COLORS[ci + 1], ct)
    color = _hex(c)

    aura_op = min(0.28, 0.07 + level * 0.009)
    halo_op = min(0.5, 0.14 + level * 0.012)
    base = 0.70 + level * 0.005

    # 背景底色：前几档白色 → 思考强度上来后过渡到黑色
    if level <= 4.0:
        bg_rgb = (246, 247, 248)
    else:
        bg_rgb = _blend((246, 247, 248), (11, 12, 14), (level - 4.0) / 26.0)
    bghex = _hex(bg_rgb)

    lo_src = _frame_src(lo)
    hi_src = _frame_src(hi)
    img = (
        f'<img class="liang-frame" src="{lo_src}" style="opacity:{(1 - frac) * base:.3f};" alt=""/>'
        f'<img class="liang-frame" src="{hi_src}" style="opacity:{frac * base:.3f};" alt=""/>'
    )
    return (
        _theme_style(level)
        + f'<div class="liang-bg" style="background:{bghex};">'
        f'<div class="aura" style="--c:{color}; --glow:{aura_op:.2f};"></div>'
        f'<div class="bg-portrait" style="--c:{color};">'
        f'<div class="halo" style="opacity:{halo_op:.2f};"></div>{img}'
        "</div></div>"
    )


def _liang_frames_static():
    """静态背景层：一次性渲染全部 31 帧（叠放），后续只改透明度，避免重渲染白闪。"""
    frames = []
    for i in range(31):
        src = _frame_src(i)
        frames.append(f'<img class="liang-frame" id="liang-frame-{i:02d}" src="{src}" alt=""/>')
    return (
        '<div class="liang-bg">'
        '<div class="aura"></div>'
        '<div class="bg-portrait">'
        '<div class="halo"></div>'
        + "".join(frames)
        + "</div></div>"
    )


def _liang_js():
    """背景 JS（注入 <head>）：定义 window.__liangSet，原地改透明度/主题，彻底避免白闪。"""
    light = {k: list(_hex_to_rgb(v)) for k, v in _LIGHT_THEME.items()}
    dark = {k: list(_hex_to_rgb(v)) for k, v in _DARK_THEME.items()}
    colors = [list(c) for c in _COLORS]
    return (
        "<script>"
        "window.__L=" + json.dumps(light) + ";"
        "window.__D=" + json.dumps(dark) + ";"
        "window.__COLORS=" + json.dumps(colors) + ";"
        "window.__lerp=function(a,b,t){return Math.round(a+(b-a)*t);};"
        # —— 对比度保障：线性插值在中段会让文字与背景同时收敛成中灰导致看不见，
        # 这里按 WCAG 亮度公式，把文字/强调色朝远离背景的方向强制推到达标对比度 ——
        "window.__li2=function(x){x=x/255;return x<=0.03928?x/12.92:Math.pow((x+0.055)/1.055,2.4);};"
        "window.__lum=function(c){return 0.2126*window.__li2(c[0])+0.7152*window.__li2(c[1])+0.0722*window.__li2(c[2]);};"
        "window.__cr=function(a,b){var l1=window.__lum(a),l2=window.__lum(b);return (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05);};"
        "window.__mix3=function(a,b,t){return [Math.round(a[0]+(b[0]-a[0])*t),Math.round(a[1]+(b[1]-a[1])*t),Math.round(a[2]+(b[2]-a[2])*t)];};"
        "window.__ensure=function(col,bg,target,dir){var b=col.slice(),n=0;while(window.__cr(b,bg)<target&&n<42){b=[Math.max(0,Math.min(255,b[0]+dir*11)),Math.max(0,Math.min(255,b[1]+dir*11)),Math.max(0,Math.min(255,b[2]+dir*11))];n++;}return b;};"
        "window.__fixText=function(col,bg,panel,target){var dir=window.__lum(bg)>0.28?-1:1;col=window.__ensure(col,bg,target,dir);return window.__ensure(col,panel,target,dir);};"
        "window.__liangSet=function(level){"
        "level=Math.max(0,Math.min(30,Number(level)||0));"
        "var lo=Math.min(Math.floor(level),29),hi=lo+1,frac=level-lo,base=0.70+level*0.005,i,el,op;"
        "for(i=0;i<31;i++){el=document.getElementById('liang-frame-'+(i<10?'0':'')+i);if(el){op=0;if(i===lo)op=(1-frac)*base;else if(i===hi)op=frac*base;el.style.opacity=op.toFixed(3);}}"
        "var t=level<=4?0:Math.min(1,(level-4)/26),rs=document.documentElement.style,k,a,b,c,v,C={};"
        "for(k in window.__L){a=window.__L[k];b=window.__D[k];c=[window.__lerp(a[0],b[0],t),window.__lerp(a[1],b[1],t),window.__lerp(a[2],b[2],t)];C[k]=c;v=(k==='surface'||k==='surface-2')?('rgba('+c[0]+','+c[1]+','+c[2]+',0.58)'):('rgb('+c[0]+','+c[1]+','+c[2]+')');rs.setProperty('--'+k,v);}"
        "var bg=C['bg'],panel=window.__mix3(bg,C['surface'],0.58),panel2=window.__mix3(bg,C['surface-2'],0.58);"
        "rs.setProperty('--bg-halo','rgba('+bg[0]+','+bg[1]+','+bg[2]+',0.82)');"
        # 不透明实底色（半透明 surface 与 bg 合成后的颜色），供卡片使用，保证文字对比度
        "var r2=function(x){return 'rgb('+x[0]+','+x[1]+','+x[2]+')';};"
        "rs.setProperty('--surface-solid',r2(panel));"
        "rs.setProperty('--surface-solid-2',r2(panel2));"
        "rs.setProperty('--text',r2(window.__fixText(C['text'],bg,panel,4.5)));"
        "rs.setProperty('--text-dim',r2(window.__fixText(C['text-dim'],bg,panel,3.2)));"
        "rs.setProperty('--text-faint',r2(window.__fixText(C['text-faint'],bg,panel,2.8)));"
        "rs.setProperty('--accent',r2(window.__fixText(C['accent'],bg,panel,3.0)));"
        "var bd=window.__lum(panel)>0.28?-1:1;rs.setProperty('--border',r2(window.__ensure(C['border'],panel,1.5,bd)));"
        "c=[window.__lerp(246,11,t),window.__lerp(247,12,t),window.__lerp(248,14,t)];rs.setProperty('--liang-bg-color','rgb('+c[0]+','+c[1]+','+c[2]+')');"
        "var cpos=level/30*(window.__COLORS.length-1),ci=Math.min(Math.floor(cpos),window.__COLORS.length-2),ct=cpos-ci;"
        "c=[window.__lerp(window.__COLORS[ci][0],window.__COLORS[ci+1][0],ct),window.__lerp(window.__COLORS[ci][1],window.__COLORS[ci+1][1],ct),window.__lerp(window.__COLORS[ci][2],window.__COLORS[ci+1][2],ct)];"
        "rs.setProperty('--liang-c','rgb('+c[0]+','+c[1]+','+c[2]+')');"
        "rs.setProperty('--liang-glow',String(Math.min(0.28,0.07+level*0.009)));"
        "rs.setProperty('--liang-halo',String(Math.min(0.5,0.14+level*0.012)));"
        "};"
        "</script>"
    )


def _chat_js():
    """对话区滚动 JS：用户上翻看历史时绝不被拉回底部；停在底部附近时新消息自动吸底。"""
    return (
        "<script>"
        "(function(){"
        "window.__chatPin=true;window.__chatScroller=null;"
        "function findScroller(){"
        "var host=document.getElementById('chat');if(!host)return null;"
        "var cands=host.querySelectorAll('.messages-wrap,[class*=\"messages-container\"],[class*=\"message-container\"],.chatbot .panel-wrap,.chatbot');"
        "for(var i=0;i<cands.length;i++){var el=cands[i],s=getComputedStyle(el);"
        "if((s.overflowY==='auto'||s.overflowY==='scroll')&&el.scrollHeight>el.clientHeight+4)return el;}"
        "var divs=host.querySelectorAll('div');"
        "for(var j=0;j<divs.length;j++){var d=divs[j],sd=getComputedStyle(d);"
        "if((sd.overflowY==='auto'||sd.overflowY==='scroll')&&d.scrollHeight>d.clientHeight+4)return d;}"
        "return null;}"
        "function bind(sc){"
        "if(!sc)return;if(window.__chatScroller!==sc){"
        "window.__chatScroller=sc;"
        "sc.addEventListener('scroll',function(){window.__chatPin=(sc.scrollHeight-sc.scrollTop-sc.clientHeight)<64;},{passive:true});"
        "try{var mo=new MutationObserver(function(){if(window.__chatPin){sc.scrollTop=sc.scrollHeight;}});"
        "mo.observe(sc,{childList:true,subtree:true,characterData:true});}catch(e){}}"
        "if(window.__chatPin){try{sc.scrollTop=sc.scrollHeight;}catch(e){}}}"
        "function tickFind(){bind(findScroller());}"
        "window.__chatKeepBottom=function(){window.__chatPin=true;"
        "var sc=findScroller();if(sc){bind(sc);try{sc.scrollTop=sc.scrollHeight;}catch(e){}}};"
        "document.addEventListener('DOMContentLoaded',tickFind);"
        "setTimeout(tickFind,500);setTimeout(tickFind,2000);setInterval(tickFind,800);"
        "})();"
        "</script>"
    )


def _bg_html_cached():
    global _last_bg_level
    lvl = int(round(_intensity))
    if lvl == _last_bg_level:
        return gr.skip()
    _last_bg_level = lvl
    return _liang_bg_html(lvl)


def _bump():
    global _chat_version, _chat_dirty
    _chat_version += 1
    _chat_dirty = True
    # 思考步骤刷新频繁：限流落盘（用户发消息/收到答复处会 force 立即写）
    _persist_chat_locked(force=False)


_WINDOW_RE = re.compile(r"「([^」]+)」")


def _feed_cat(msg):
    if "睡眠" in msg:
        return "sleep"
    if "难度评估" in msg:
        return "plan"
    if "多分支" in msg or "汇合" in msg or "思考" in msg:
        return "think"
    if "执行工具" in msg:
        return "tool"
    if "自检" in msg:
        return "check"
    if "外派" in msg or "子代理" in msg or "派发" in msg:
        return "dispatch"
    if "收到来自" in msg or "自动接续" in msg or "注入" in msg or "投递" in msg:
        return "msg"
    return "info"


def _on_status(msg):
    with log_lock:
        tool_log.append(msg)
        if len(tool_log) > 200:
            del tool_log[: len(tool_log) - 200]
    _bump_intensity(msg)
    # 把思考步骤注入聊天流（终端式，与对话合并，像 Claude Code）
    label = _CAT_LABEL.get(_feed_cat(msg), "信息")
    with chat_lock:
        chat.append({"role": "assistant", "content": f"`⏺ {label}` {msg}"})
        _bump()


agent.set_status(_on_status)
# 「睡眠」整理器的状态也汇入状态流（睡眠过程对用户可见）
sleeper.on_status = _on_status


# --------------------------------------------------------------------------- #
# 忙时接待台：主智能体工作时，审查员路由用户插话（注入 / 并行智能体 / 排队）
# --------------------------------------------------------------------------- #
def _concierge_append(content):
    with chat_lock:
        chat.append({"role": "assistant", "content": content})
        _bump()
    with log_lock:
        tool_log.append(content)


def _on_sub_status(name, msg):
    _concierge_append(f"`⏺ {name}` {msg}")


def _on_sub_result(name, result):
    status = (result or {}).get("status", "done")
    answer = (result or {}).get("answer", "") or "（无输出）"
    if status == "error":
        title = f"⚡ **{name} · 并行执行出错**"
    else:
        title = f"⚡ **{name} · 并行完成**（与主任务同时进行）"
    _concierge_append(f"{title}\n\n{answer}")


concierge = Concierge(
    human,
    agent,
    {
        "recent_logs": lambda: list(tool_log),
        "on_route": _concierge_append,
        "on_sub_status": _on_sub_status,
        "on_sub_result": _on_sub_result,
    },
)


# 启动提示：关闭前没轮到的「排队需求」已随应用重启恢复，下一个主任务结束后自动接续
_restored_followups = concierge.has_followups()
if _restored_followups:
    with chat_lock:
        chat.append({"role": "assistant",
                     "content": f"（已恢复上次关闭前审查员排队的 {_restored_followups} 个需求，"
                                "将在当前任务结束后自动接续）"})
        _persist_chat_locked(force=True)


def flush_persistence():
    """退出前统一落盘：界面聊天 + 智能体模型上下文 + 排队队列。

    供桌面窗口关闭事件 / atexit 调用。任务若仍在执行，busy 标记刻意保留，
    下次启动会显示「该轮被中断」而不是假装完成。
    """
    try:
        with chat_lock:
            _persist_chat_locked(force=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        agent._save_history()
    except Exception:  # noqa: BLE001
        pass
    try:
        with concierge._fu_lock:
            concierge._persist_followups()
    except Exception:  # noqa: BLE001
        pass


import atexit  # noqa: E402

atexit.register(flush_persistence)


# --------------------------------------------------------------------------- #
# 后台执行线程
# --------------------------------------------------------------------------- #
def _worker():
    while True:
        kind, payload = in_q.get()
        try:
            if kind == "clarify":
                result = agent.answer_clarification(payload)
            else:
                result = human.run(agent, payload)
        except Exception as e:  # noqa: BLE001
            result = {"status": "error", "answer": f"[出错] {e}"}
        out_q.put(result)


threading.Thread(target=_worker, daemon=True).start()


# --------------------------------------------------------------------------- #
# 内部工具函数
# --------------------------------------------------------------------------- #
def _format_clarify(result):
    plan = result.get("plan") or {}
    lines = ["**需确认** · " + str(plan.get("goal") or "").strip()]
    steps = plan.get("steps") or []
    if steps:
        lines.append("")
        lines.append("计划：")
        for s in steps:
            lines.append(f"- {s.get('id', '')}. {s.get('description', '')}")
    lines.append("")
    lines.append("在行动前，请确认：")
    for i, q in enumerate(result.get("questions") or [], 1):
        why = q.get("why") or ""
        lines.append(f"{i}. {q.get('q', '')}" + (f"（原因：{why}）" if why else ""))
    lines.append("")
    lines.append("用 `||` 分隔一次性回答所有问题，回车发送。")
    return "\n".join(lines)


def _verdict_banner(result):
    """验收三态在 UI 上的显示（S5）：只有 pass 才算"完成"。"""
    verdict = result.get("verdict")
    if not verdict or verdict == "pass":
        return ""
    score = result.get("score")
    feedback = (result.get("feedback") or "").strip()
    if verdict == "unverified":
        head = ('<span style="color:#fbbf24;font-weight:600">🟡 未验证</span>'
                "（验收未完成，不视为交付完成）")
    else:
        head = (f'<span style="color:#f87171;font-weight:600">❌ 未通过验收</span>'
                f"（评分 {score}/100）")
    return head + (f"\n\n原因：{feedback}" if feedback else "") + "\n\n---\n\n"


def _apply_result(result):
    global PENDING
    result = result or {}
    status = result.get("status")
    if status == "need_clarification":
        state["clarify"] = True
        text = _format_clarify(result)
    elif status == "stopped":
        text = "（已停止）"
    elif status == "error":
        text = result.get("answer") or "（出错）"
    else:
        text = result.get("answer") or ""
    if status == "done":
        text = _verdict_banner(result) + text
    if PENDING is not None and 0 <= PENDING < len(chat) and chat[PENDING]["role"] == "assistant":
        del chat[PENDING]
    chat.append({"role": "assistant", "content": text})
    PENDING = None
    _bump()
    _persist_chat_locked(force=True)  # 最终答复强制即写：这一刻的记录最不能丢
    _mark_runtime_idle()


def memory_html():
    entries = agent.memory.entries()  # S3 起记忆在 state.db，不再有内存快照
    if not entries:
        return '<div class="mem-empty">（无折叠记忆）</div>'
    parts = []
    for e in entries:
        k = str(e.get("key", ""))
        summary = str(e.get("summary", ""))
        full = str(e.get("full", ""))
        parts.append(
            '<details class="mem">'
            f'<summary><span class="mem-key">{html.escape(k)}</span>'
            f'<span class="mem-sum">{html.escape(summary)}</span></summary>'
            f'<pre>{html.escape(full)}</pre></details>'
        )
    return '<div class="mem-list">' + "".join(parts) + "</div>"


def _status_html():
    busy = state["busy"]
    clarify = state["clarify"]
    with log_lock:
        last = tool_log[-1] if tool_log else ""
    if busy:
        label, dot = "运行中", "working"
    elif clarify:
        label, dot = "待澄清", "waiting"
    else:
        label, dot = "待命", "idle"
    _, stage_name, stage_lvl = _stage_of(_intensity)
    avatar_src = _frame_src(_intensity)
    avatar = (
        f'<img class="liang-avatar" src="{avatar_src}" alt=""/>'
        if avatar_src else '<span class="liang-avatar liang-avatar-empty"></span>'
    )
    diff = "复杂" if agent._difficulty == "hard" else "简单"
    model_short = "pro" if agent._difficulty == "hard" else "flash"
    mode = "锁定" if _locked else "自动"
    mode_cls = "st-mode locked" if _locked else "st-mode"
    return (
        '<div class="statusline">'
        f'<span class="dot {dot}"></span>'
        f'<span class="st-label">{label}</span>'
        f'<span class="st-model">{diff}·{model_short}</span>'
        f'{avatar}'
        f'<span class="gauge-chip">{stage_name} · {stage_lvl}</span>'
        f'<span class="st-msg">{html.escape(last) if last else "—"}</span>'
        f'<span class="st-session">@{html.escape(agent.session_name)}</span>'
        f'<span class="{mode_cls}">{mode}</span>'
        "</div>"
    )


_CAT_LABEL = {
    "plan": "规划", "think": "思考", "tool": "工具", "check": "自检",
    "dispatch": "外派", "msg": "通信", "info": "信息", "sleep": "睡眠",
}

_preview_cache = {"mtime": 0.0, "html": ""}


# 专业子代理的图标与中文名（.agents/ 里新增的角色自动用默认图标）
_SUBAGENT_META = {
    "code-reviewer": ("🔍", "代码审查员"),
    "debugger": ("🐞", "调试专家"),
    "researcher": ("🔬", "情报研究员"),
    "tester": ("🧪", "测试工程师"),
    "ui-reviewer": ("🎨", "UI 审查员"),
}
_SUBAGENT_DEFAULT_ICON = "🤖"


def _ag_card(icon, name, desc, state, state_text, task="", sid="", count=0):
    """生成一张角色卡片。

    state: working（努力工作）/ idle（打盹中）/ sleeping（睡眠整理）/ guarding（值守中）。
    count: 该角色当前的运行实例数（>1 时在名字旁显示 ×N）。
    sid: 实例的会话名（并行实例用）。
    """
    state_cls = {
        "working": "st-busy", "idle": "st-idle",
        "sleeping": "st-sleep", "guarding": "st-guard",
    }.get(state, "st-idle")
    task_html = (
        f'<span class="ag-task" title="{html.escape(task)}">{html.escape(task)}</span>'
        if task else ""
    )
    badge = f'<em class="ag-badge">×{count}</em>' if count > 1 else ""
    sid_html = f'<em class="ag-sid">{html.escape(sid)}</em>' if sid else ""
    zzz = '<span class="ag-zzz" aria-hidden="true">💤</span>' if state == "idle" else ""
    ring = '<span class="ag-ring" aria-hidden="true"></span>' if state in ("working", "sleeping") else ""
    return (
        f'<div class="ag-card is-{state}">'
        f'<span class="ag-ico"><span class="ag-emoji">{icon}</span>{ring}</span>'
        '<span class="ag-info">'
        f'<span class="ag-name">{html.escape(name)}{badge}{sid_html}</span>'
        f'<span class="ag-desc">{html.escape(desc)}</span>{task_html}'
        '</span>'
        f'<span class="ag-state {state_cls}"><i></i>{html.escape(state_text)}</span>'
        f'{zzz}</div>'
    )


def _inst_card(icon, title, task, elapsed, sid=""):
    """运行中的单个实例卡片（同一角色有多个实体时，每个实体一张）。"""
    display = title[len("subagent_"):] if title.startswith("subagent_") else title
    return (
        '<div class="ag-inst is-working">'
        f'<span class="ag-ico ico-sm"><span class="ag-emoji">{icon}</span>'
        '<span class="ag-ring"></span></span>'
        '<span class="ag-info">'
        f'<span class="ag-name">{html.escape(display)}</span>'
        f'<span class="ag-task" title="{html.escape(task)}">{html.escape(task) or "（执行中）"}</span>'
        '</span>'
        f'<span class="ag-state st-busy"><i></i>{elapsed}s</span>'
        '</div>'
    )


def _sidebar_html():
    """左侧智能体团队栏：核心编排 / 系统服务 / 专业子代理（含多实例）/ 并行实例 / 任务清单。"""
    busy = state["busy"]
    parts = ['<div class="sidebar ag-team">']

    # 收集所有运行中的实例，按角色归类
    actives = agent.background.active()
    role_insts = {}   # 子代理角色名 -> [active 条目]
    quick_insts = []  # 审查员派出的 quick-N 并行智能体
    other_insts = []  # 其他跨会话外派任务
    for a in actives:
        nm = a["name"]
        if nm.startswith("subagent_"):
            # subagent_<角色> 或同名并发产生的 subagent_<角色>-2
            base = re.sub(r"-\d+$", "", nm[len("subagent_"):])
            role_insts.setdefault(base, []).append(a)
        elif nm.startswith("quick-"):
            quick_insts.append(a)
        else:
            other_insts.append(a)
    inst_total = len(actives) + (1 if busy else 0)

    sub_list = subagents.list_subagents()
    total = 4 + len(sub_list)  # 角色种类总数
    parts.append(
        '<div class="ag-head"><span class="ag-title">智能体团队</span>'
        f'<span class="ag-total">{total} 类 / {inst_total} 在岗</span></div>'
    )

    # —— 核心编排 —— #
    parts.append('<div class="ag-group"><div class="ag-group-title">核心编排</div>')
    if busy:
        parts.append(_ag_card("⚖️", "人 / 审查员", "监督执行 · 裁决插话 · 质量验收",
                              "working", "努力工作"))
        parts.append(_ag_card("🧠", "主智能体", "规划与执行", "working", "努力工作"))
    else:
        parts.append(_ag_card("⚖️", "人 / 审查员", "监督执行 · 裁决插话 · 质量验收",
                              "idle", "打盹中"))
        parts.append(_ag_card("🧠", "主智能体", "规划与执行", "idle", "打盹中"))
    parts.append("</div>")

    # —— 系统服务 —— #
    parts.append('<div class="ag-group"><div class="ag-group-title">系统服务</div>')
    try:
        st = agent.sentinel.stats
        guard_desc = f"危险操作守门员 · 拦截 {st.get('block', 0)} / 警告 {st.get('warn', 0)}"
    except Exception:  # noqa: BLE001
        guard_desc = "危险操作守门员"
    parts.append(_ag_card("🛡️", "哨兵", guard_desc, "guarding", "值守中"))
    if sleeper.sleeping:
        parts.append(_ag_card("🌙", "睡眠整理器", "遗忘噪声 · 概括 · 沉淀记忆",
                              "sleeping", "睡眠整理"))
    else:
        parts.append(_ag_card("🌙", "睡眠整理器", "空闲时整理上下文外记忆", "idle", "打盹中"))
    parts.append("</div>")

    # —— 专业子代理（.agents/ 定义；同一角色可能同时有多个实例）—— #
    parts.append('<div class="ag-group"><div class="ag-group-title">专业子代理'
                 f'<em>{len(sub_list)}</em></div>')
    if sub_list:
        descs = {s["name"]: s.get("description", "") for s in sub_list}
        for s in sub_list:
            nm = s["name"]
            icon, cn = _SUBAGENT_META.get(nm, (_SUBAGENT_DEFAULT_ICON, nm))
            insts = role_insts.get(nm, [])
            if insts:
                parts.append(_ag_card(icon, cn, descs.get(nm, ""), "working",
                                      f"{len(insts)} 个在岗", count=len(insts)))
                for a in insts:
                    parts.append(_inst_card(icon, a["name"], a["task"], a["elapsed"]))
            else:
                parts.append(_ag_card(icon, cn, descs.get(nm, ""), "idle", "打盹中"))
    else:
        parts.append('<div class="side-empty">（.agents/ 中暂无专业子代理）</div>')
    parts.append("</div>")

    # —— 并行实例（审查员忙时派出的 quick-N + 跨会话外派；每个实体独立一张卡）—— #
    parts.append('<div class="ag-group"><div class="ag-group-title">并行实例'
                 f'<em>{len(quick_insts) + len(other_insts)}</em></div>')
    if quick_insts or other_insts:
        for a in quick_insts:
            parts.append(_inst_card("⚡", a["name"], a["task"], a["elapsed"]))
        for a in other_insts:
            parts.append(_inst_card("📨", a["name"], a["task"], a["elapsed"]))
    else:
        parts.append(_ag_card("⚡", "并行智能体", "忙时由审查员临时派出 · 与主任务并行",
                              "idle", "打盹中"))
    parts.append("</div>")

    # —— 任务清单 —— #
    parts.append('<div class="ag-group ag-tasks-group"><div class="ag-group-title">任务清单</div>')
    tasks = (agent.tasks.read() or "").strip()
    if tasks and tasks != "（空）":
        parts.append(f'<pre class="side-tasks">{html.escape(tasks)}</pre>')
    else:
        parts.append('<div class="side-empty">（暂无任务）</div>')
    parts.append("</div>")

    parts.append("</div>")
    return "".join(parts)


def _preview_html():
    """右侧预览栏：显示 agent 最新截图（无则占位）。"""
    best_mt, best_p = 0.0, None
    try:
        names = os.listdir(config.PROJECT_DIR)
    except OSError:
        names = []
    for fn in names:
        low = fn.lower()
        if low.endswith((".png", ".jpg", ".jpeg", ".webp")) and not fn.startswith("_"):
            p = os.path.join(config.PROJECT_DIR, fn)
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            if mt > best_mt:
                best_mt, best_p = mt, p
    if best_p is None:
        return '<div class="preview-empty">暂无预览<span>agent 截图后自动显示</span></div>'
    if best_mt != _preview_cache["mtime"]:
        try:
            with open(best_p, "rb") as f:
                data = base64.b64encode(f.read()).decode()
            ext = os.path.splitext(best_p)[1].lower().lstrip(".") or "png"
            mime = "jpeg" if ext in ("jpg", "jpeg") else ext
            _preview_cache["html"] = f'<img class="preview-img" src="data:image/{mime};base64,{data}" alt=""/>'
            _preview_cache["mtime"] = best_mt
        except OSError:
            return '<div class="preview-empty">暂无预览<span>agent 截图后自动显示</span></div>'
    return '<div class="preview">' + _preview_cache["html"] + "</div>"


# --------------------------------------------------------------------------- #
# 事件处理
# --------------------------------------------------------------------------- #
def on_submit(message):
    global PENDING, _intensity, _intensity_target
    msg = (message or "").strip()
    if not msg:
        return ""
    # /stop：绕过审查员的紧急硬终止兜底
    if msg.lower() == "/stop":
        if state["busy"]:
            hard_stop()
            with chat_lock:
                chat.append({"role": "user", "content": "/stop"})
                chat.append({"role": "assistant", "content": "（已强制终止；正常情况下请用「请求结束」让审查员验收后收尾）"})
                _bump()
                _persist_chat_locked(force=True)
                _mark_runtime_idle()
        return ""
    with chat_lock:
        if state["busy"]:
            # 主智能体忙：不再一律中断注入，交给审查员接待台裁决（注入/另开并行智能体/排队）
            chat.append({"role": "user", "content": msg})
            with log_lock:
                tool_log.append("审查员正在安排插话 …")
            _bump()
            _persist_chat_locked(force=True)  # 忙时插话同样立即落盘
            concierge.submit(msg)
            return ""
        if state["clarify"]:
            answers = [a.strip() for a in msg.split("||")]
            state["clarify"] = False
            kind, payload = "clarify", answers
        else:
            kind, payload = "task", msg
            agent._manual_level = _manual_level
            with _intensity_lock:
                _intensity = _manual_level
                _intensity_target = _manual_level
        agent._stop.clear()
        agent._interrupt.clear()
        state["busy"] = True
        chat.append({"role": "user", "content": msg})
        chat.append({"role": "assistant", "content": THINKING})
        PENDING = len(chat) - 1
        _bump()
        _persist_chat_locked(force=True)  # 用户的话出口即落盘，之后任何崩溃都不丢
        _mark_runtime_busy(msg if kind == "task" else "（澄清问题回答中）")
        in_q.put((kind, payload))
    return ""


def on_audio(audio_path):
    if not audio_path:
        return gr.skip()
    try:
        return hear_tools.transcribe_audio(audio_path)
    except Exception as e:  # noqa: BLE001
        return f"（转写失败：{e}）"


def on_image(img):
    if img is None:
        return None
    path = os.path.join(config.PROJECT_DIR, "_uploaded.png")
    try:
        if hasattr(img, "save"):
            img.save(path)
        else:
            from PIL import Image
            Image.fromarray(img).save(path)
    except Exception:  # noqa: BLE001
        return None
    on_submit("请看 _uploaded.png 这张图片，用 look_at_image 工具详细描述它的内容和设计")
    return None


def stop_action():
    """「请求结束」：不直接硬杀——通知主智能体收尾，结束键由审查员在最终亲眼验收后按下。

    真正需要立即强杀时，在输入框发送 /stop（危险兜底，绕过审查员）。
    """
    if not state["busy"]:
        return
    human.stop_requested = True
    agent.inject(
        "【用户请求结束】请立即停止继续扩展新功能，把手头工作收尾，"
        "整理当前已完成的成果（含产出文件、验证方式、遗留问题）作为最终输出。"
        "审查员会做最后一次亲眼验收后结束任务。"
    )
    with log_lock:
        tool_log.append("用户请求结束 → 通知收尾，等待审查员最终验收")


def hard_stop():
    """/stop 专用：立即硬终止（绕过审查员的紧急兜底）。"""
    human.stop_requested = True
    agent.stop()
    with log_lock:
        tool_log.append("（/stop 强制终止）")


def on_intensity_change(value):
    """手动拖动强度条（0–100%）：更新强度与偏好；背景由前端 js 立即更新。"""
    global _manual_level, _intensity, _intensity_target, _dragging, _last_drag_time
    _dragging = True
    _last_drag_time = time.time()
    _manual_level = max(0.0, min(30.0, float(value or 0.0) / 100.0 * 30.0))
    with _intensity_lock:
        # 手动拖动：强度立即跟随（上下都响应，避免往回拉不动）
        _intensity = _manual_level
        _intensity_target = _manual_level
    # 调高 → agent 更偏好高级模型 + 更多思考轮次
    agent._manual_level = _manual_level
    return None


def on_slider_release(value=None):
    """鼠标松开：结束拖动态，恢复强度条自动回填。"""
    global _dragging
    _dragging = False
    return None


def on_lock_change(value):
    """锁定开关：锁定时冻结强度；解锁时恢复自动滑动。"""
    global _locked, _intensity, _intensity_target, _manual_level
    _locked = bool(value)
    if _locked:
        with _intensity_lock:
            _intensity = _manual_level
            _intensity_target = _manual_level
    return None


def on_approval_toggle():
    """状态栏按钮：在 auto / ask 审批模式间切换。"""
    global _approval_mode
    _approval_mode = "auto" if _approval_mode == "ask" else "ask"
    agent.set_approval_mode(_approval_mode, _approve_callback)
    is_ask = _approval_mode == "ask"
    return gr.update(
        value="审批：询问" if is_ask else "审批：自动",
        variant="primary" if is_ask else "secondary",
    )


def _approval_respond(decision):
    """用户在审批框点「批准/拒绝」：只回填队首那条审批（含 approval_id）。"""
    with _approval_lock:
        handle = _approval_queue.pop(0) if _approval_queue else None
    if handle is not None:
        approval.submit(handle["id"], decision)


def _approval_poll():
    """定时轮询：展示队首待审批动作（工具 + 规范化参数 + 目标路径 + 哈希前 8 位）。"""
    with _approval_lock:
        h = _approval_queue[0] if _approval_queue else None
        waiting = len(_approval_queue)
    if h is None:
        return gr.update(visible=False), gr.skip()
    target = ""
    try:
        data = json.loads(h.get("canonical") or "{}")
        target = data.get("__target") or data.get("path") or data.get("__command") or ""
    except json.JSONDecodeError:
        pass
    box = (
        '<div class="approval-alert">'
        '<strong>⚠️ 危险/敏感操作待确认</strong>'
        f'<span class="ap-tool">{html.escape(str(h.get("tool", "")))}</span>'
        f'<span class="ap-args">{html.escape((h.get("canonical") or "")[:300])}</span>'
        + (f'<span class="ap-target">目标：{html.escape(str(target))}</span>' if target else "")
        + f'<span class="ap-hash">审批号 {html.escape(str(h.get("id", ""))[-8:])} · 动作哈希 #{html.escape(str(h.get("action_hash", ""))[:8])}'
        + (f" · 另有 {waiting - 1} 条待审" if waiting > 1 else "")
        + "</span>"
        f'<span class="ap-reason">{html.escape(str(h.get("reason", "")))}</span>'
        "</div>"
    )
    return gr.update(visible=True), box


_tick_cache = {}  # session_hash -> {"side","preview","slider"}，按会话隔离
_TICK_CACHE_MAX = 8  # 最多保留多少个客户端会话的缓存（超出淘汰最早的）


def _session_cache(sid):
    """每个客户端会话独立缓存：新会话首帧必须收到侧栏/预览，不能被全局 skip 吞掉。"""
    c = _tick_cache.get(sid)
    if c is None:
        c = {"side": None, "preview": None, "slider": None}
        _tick_cache[sid] = c
        if len(_tick_cache) > _TICK_CACHE_MAX:
            for old in list(_tick_cache)[:-_TICK_CACHE_MAX]:
                _tick_cache.pop(old, None)
    return c


def _sync_session_chat():
    """主智能体通过 /session 切换会话后：旧会话聊天存盘，聊天流装载新会话记录。

    调用方须持有 chat_lock。
    """
    global _ui_session
    cur = agent.session_name
    if cur == _ui_session:
        return
    # 1) 旧会话的界面聊天先落盘
    try:
        sessions.save_ui_chat(_ui_session, chat)
        sessions.save_app_state({"last_session": cur, "time": time.strftime("%Y-%m-%d %H:%M:%S")})
    except Exception:  # noqa: BLE001
        pass
    # 2) 装载新会话（新会话若在忙碌中被关过，同样显示中断标记）
    _ui_session = cur
    items = sessions.load_ui_chat(cur)
    rt = sessions.load_runtime(cur)
    if items and items[-1].get("content") == THINKING:
        items[-1] = {"role": "assistant", "content": _interrupt_note(rt.get("task", ""))}
        try:
            sessions.save_runtime(cur, {"busy": False, "task": ""})
        except Exception:  # noqa: BLE001
            pass
    chat[:] = items
    try:
        sessions.save_ui_chat(cur, chat)
    except Exception:  # noqa: BLE001
        pass


def tick(_level=None, request: gr.Request = None):
    global _dragging, PENDING
    sid = getattr(request, "session_hash", None) or "_default"
    cache = _session_cache(sid)
    _step_intensity()
    with chat_lock:
        if state["busy"]:
            try:
                result = out_q.get_nowait()
            except queue.Empty:
                pass
            else:
                state["busy"] = False
                _apply_result(result)
                # 任务期间用户可能用 /session 切走了会话：聊天流迁移到新会话
                _sync_session_chat()
                # 只有 verdict=pass（或无 verdict 的正常 done）才算真正完成，才接续排队需求；
                # unverified / fail / stopped 一律把排队需求留在队列里，不假装完成
                res = result or {}
                finished = (res.get("status") == "done"
                            and res.get("verdict", None) in (None, "pass"))
                if finished:
                    fu = concierge.pop_followup()
                    if fu:
                        chat.append({"role": "user", "content": fu})
                        chat.append({"role": "assistant", "content": THINKING})
                        PENDING = len(chat) - 1
                        state["busy"] = True
                        _mark_runtime_busy(fu)
                        in_q.put(("task", fu))
                        with log_lock:
                            tool_log.append("（审查员排队任务自动接续）" + fu)
        # 兜底补刷：捕获所有未经过 force 的变更（高频思考流按 1s 限流写）
        _persist_chat_locked(force=False)
        chat_out = list(chat)

    # 背景：由前端 js 根据 level_signal 原地更新（这里只回传强度档位 0–30）
    level_out = _intensity

    # 侧栏：内容不变则跳过重渲染（按会话缓存，新客户端首帧必定收到）
    side_out = _sidebar_html()
    if side_out == cache["side"]:
        side_out = gr.skip()
    else:
        cache["side"] = side_out

    # 预览：无新截图则跳过重渲染
    prev_out = _preview_html()
    if prev_out == cache["preview"]:
        prev_out = gr.skip()
    else:
        cache["preview"] = prev_out

    # 拖动状态自动复位（防止 .release 未触发导致强度条卡住）
    if _dragging and time.time() - _last_drag_time > 2.0:
        _dragging = False

    # 强度条：0–100% 显示；拖动中不回填（避免打断用户拖动、跳走）
    if _dragging:
        slider_out = gr.skip()
    else:
        slider_val = int(round(_intensity / 30.0 * 100.0))
        if slider_val != cache["slider"]:
            cache["slider"] = slider_val
            slider_out = slider_val
        else:
            slider_out = gr.skip()

    return (level_out, chat_out, _status_html(), side_out, prev_out, slider_out)


# --------------------------------------------------------------------------- #
# 样式
# --------------------------------------------------------------------------- #
CSS = """
:root {
  --accent: #3b82f6;
  --accent-2: #60a5fa;
  --accent-soft: rgba(59, 130, 246, 0.14);
  --bg: #141414;
  --surface: #1f1f1f;
  --surface-2: #2b2b2b;
  --border: #2b2b2b;
  --text: #ededeb;
  --text-dim: #999999;
  --text-faint: #6b7280;
  --radius: 12px;
  /* 不透明卡片底色兜底（主题 JS 会按当前强度实时覆写为 surface×bg 合成色） */
  --surface-solid: #2a2a2b;
  --surface-solid-2: #3a3a3b;
  --font: "Encode Sans", "Inter", "Noto Sans SC", -apple-system, "Segoe UI", system-ui, sans-serif;
  --mono: "JetBrains Mono", "Fira Code", "Cascadia Code", "IBM Plex Mono", ui-monospace, Consolas, monospace;

  /* —— 覆盖 Gradio 主题变量为暗色（消除所有白底）—— */
  --body-background-fill: var(--bg) !important;
  --block-background-fill: transparent !important;
  --block-border-color: var(--border) !important;
  --block-label-background-fill: transparent !important;
  --block-label-text-color: var(--text) !important;
  --block-label-border-color: var(--border) !important;
  --block-title-text-color: var(--text) !important;
  --block-info-text-color: var(--text-dim) !important;
  --body-text-color: var(--text) !important;
  --body-text-color-subdued: var(--text-dim) !important;
  --background-fill-primary: var(--surface) !important;
  --background-fill-secondary: var(--surface-2) !important;
  --panel-background-fill: var(--surface) !important;
  --panel-border-color: var(--border) !important;
  --input-background-fill: var(--surface) !important;
  --input-background-fill-focus: var(--surface) !important;
  --input-background-fill-hover: var(--surface) !important;
  --input-border-color: var(--border) !important;
  --input-border-color-focus: var(--accent) !important;
  --input-border-color-hover: var(--accent) !important;
  --input-placeholder-color: var(--text-faint) !important;
  --input-text-color: var(--text) !important;
  --button-primary-background-fill: var(--accent) !important;
  --button-primary-background-fill-hover: #2563eb !important;
  --button-primary-text-color: #ffffff !important;
  --button-primary-text-color-hover: #ffffff !important;
  --button-primary-border-color: var(--accent) !important;
  --button-secondary-background-fill: var(--surface) !important;
  --button-secondary-background-fill-hover: var(--surface-2) !important;
  --button-secondary-text-color: var(--text) !important;
  --button-secondary-text-color-hover: var(--accent) !important;
  --button-secondary-border-color: var(--border) !important;
  --button-cancel-background-fill: var(--surface) !important;
  --button-cancel-text-color: var(--text-dim) !important;
  --border-color-primary: var(--border) !important;
  --code-background-fill: var(--surface) !important;
  --table-odd-background-fill: var(--surface) !important;
  --table-even-background-fill: var(--surface-2) !important;
  --table-text-color: var(--text) !important;
  --table-border-color: var(--border) !important;
  --link-text-color: var(--accent) !important;
  --accordion-text-color: var(--text) !important;
  --checkbox-label-background-fill: var(--surface) !important;
  --checkbox-label-text-color: var(--text) !important;
  --checkbox-background-color: var(--surface) !important;
  --error-background-fill: #2a1214 !important;
  --error-text-color: #fca5a5 !important;
  --error-border-color: #7f1d1d !important;
  --stat-background-fill: var(--accent) !important;
  --prose-text-color: var(--text) !important;
  --chatbot-text-color: var(--text) !important;
}

html, body { background: var(--bg) !important; overflow: hidden !important; }
body, .gradio-container { background: transparent !important; }
#liang-bg-host { height: 0 !important; overflow: hidden !important; }
.gradio-container { max-width: 100% !important; width: 100% !important; margin: 0 !important; color: var(--text); font-family: var(--font) !important; position: relative; z-index: 1; }
.gradio-container .main, .gradio-container .contain { padding: 0 !important; max-width: 100% !important; height: 100% !important; }
.gradio-container .contain > .column { display: flex !important; flex-direction: column !important; flex-wrap: nowrap !important; height: 100vh !important; gap: 0 !important; }
.gradio-container .column { gap: 0 !important; }
/* 去掉 Gradio HTML 组件的默认内边距（消除顶部空白与状态栏过高） */
.gradio-container .html-container, .gradio-container .prose { padding: 0 !important; margin: 0 !important; }
#css-host { flex: 0 0 0 !important; height: 0 !important; overflow: hidden !important; }
#liang-bg-host { flex: 0 0 0 !important; height: 0 !important; overflow: hidden !important; }
#frame-preload { flex: 0 0 0 !important; height: 0 !important; overflow: hidden !important; }
#level-signal { flex: 0 0 0 !important; height: 0 !important; overflow: hidden !important; }
#topbar { flex: 0 0 auto !important; }
#status-row { flex: 0 0 auto !important; }
footer { display: none !important; }

/* ---------- 梁氏强度背景（随「思考强度」变化的氛围光） ---------- */
.liang-bg {
  position: fixed; inset: 0; z-index: 0; pointer-events: none; overflow: hidden;
  background: var(--liang-bg-color, #141414);
  transition: background .6s ease;
}
.aura {
  position: absolute; inset: 0; opacity: var(--liang-glow, .1);
  background: radial-gradient(ellipse 62% 58% at 72% 48%, var(--liang-c, #3b82f6) 0%, transparent 62%);
  transition: opacity .6s ease;
}
.bg-portrait {
  position: absolute; right: 0; top: 0; bottom: 0; width: 52%;
  display: flex; align-items: center; justify-content: center;
  overflow: hidden;
}
.bg-portrait .halo {
  position: absolute; inset: 0; opacity: var(--liang-halo, .14);
  background: radial-gradient(circle at 60% 48%, var(--liang-c, #3b82f6) 0%, transparent 58%);
  transition: opacity .6s ease;
}
.bg-portrait .liang-frame {
  position: absolute; inset: 0;
  width: 100%; height: 100%;
  object-fit: contain;
  filter: grayscale(10%) brightness(.82) contrast(1.02) blur(5px);
  -webkit-mask-image: radial-gradient(ellipse 82% 92% at 58% 46%, #000 44%, transparent 77%);
  mask-image: radial-gradient(ellipse 82% 92% at 58% 46%, #000 44%, transparent 77%);
  opacity: 0;
  transition: opacity .35s linear;
}
@media (max-width: 900px) { .bg-portrait { width: 44%; } }

/* 状态条 · 梁系强度仪表 */
#status { margin: 0 !important; padding: 0 !important; }
.gauge-row { display: flex; align-items: center; gap: 10px; padding: 0 2px 2px; }
.liang-avatar {
  flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%;
  object-fit: cover; border: 1px solid var(--accent);
  box-shadow: 0 0 10px rgba(45, 212, 191, .35);
}
.liang-avatar-empty { background: var(--surface); }
.gauge-chip {
  flex: 0 0 auto; font-family: var(--mono); font-size: 11px; color: var(--accent);
  border: 1px solid var(--border); border-radius: 999px; padding: 2px 10px; background: var(--surface);
}
.gauge { flex: 1 1 auto; height: 4px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
.gauge-fill {
  display: block; height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, var(--accent), var(--accent-2));
  box-shadow: 0 0 8px var(--accent); transition: width .5s ease;
}
.gauge-num { flex: 0 0 auto; font-family: var(--mono); font-size: 11px; color: var(--text-faint); }

/* ---------- 三栏布局：资源栏 / 对话 / 预览 ---------- */
#main-row { gap: 0 !important; align-items: stretch !important; flex: 1 1 auto !important; min-height: 0 !important; overflow: hidden; }
#side-col, #chat-col, #preview-col { min-width: 0 !important; }
/* 右侧任务预览面板已移除：零宽度、不占位，底部聊天框是唯一输入入口 */
#preview-col { display: none !important; width: 0 !important; flex: 0 0 0 !important;
  border: none !important; overflow: hidden !important; padding: 0 !important; margin: 0 !important; }
/* 左栏固定宽度，保证角色卡片内容排得下（不随 scale 被压扁） */
#side-col { flex: 0 0 224px !important; width: 224px !important; max-width: 224px !important; }
#chat-col { background: transparent !important; display: flex !important; flex-direction: column !important; flex-wrap: nowrap !important; height: 100% !important; min-height: 0 !important; }
#chat-col > div { min-height: 0 !important; }
#chat { flex: 1 1 auto !important; min-height: 0 !important; height: auto !important; overflow: hidden !important; }
/* 聊天块内部面板才是滚动区，保证消息再多也只内部滚动、不挤压输入行 */
#chat .panel-wrap { min-height: 0 !important; overflow-y: auto !important; }
#input-row { flex: 0 0 auto !important; }
#activity-bar { flex: 0 0 auto !important; }
.activity-bar {
  display: flex; flex-direction: column; align-items: center; gap: 4px;
  width: 46px; height: 100%; padding: 8px 0;
  background: var(--surface); border-right: 1px solid var(--border);
  backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
}
.act-item {
  width: 32px; height: 32px; display: flex; align-items: center; justify-content: center;
  border-radius: 8px; font-size: 15px; color: var(--text-faint); cursor: pointer;
  font-family: var(--mono); user-select: none;
}
.act-item:hover { color: var(--text); background: var(--surface-2); }
.act-item.active { color: var(--accent); background: var(--accent-soft); }
#side-col { border-left: none !important; }
.file-item {
  padding: 3px 8px; border-radius: 6px; font-size: 12.5px; color: var(--text-dim);
  font-family: var(--mono); cursor: default; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.file-item:hover { background: var(--surface-2); color: var(--text); }
.file-item.dir { color: var(--text); }
.file-icon { margin-right: 6px; color: var(--text-faint); }
.file-item.dir .file-icon { color: var(--accent); }
.panel-head {
  font-size: 11px; letter-spacing: .12em; text-transform: uppercase;
  color: var(--text-faint); font-weight: 700; margin: 2px 0 6px;
}
.sidebar, .preview, #preview {
  background: var(--surface); border: none; border-radius: 0;
  padding: 12px; height: 100%; overflow-y: auto;
  backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px);
}
#side-col { border-right: 1px solid var(--border); }
#preview-col { border-left: 1px solid var(--border); }
.side-item {
  padding: 5px 9px; border-radius: 7px; font-size: 13px; color: var(--text-dim);
  cursor: pointer; font-family: var(--mono);
}
.side-item:hover { background: var(--surface-2); color: var(--text); }
.side-item.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.side-empty { font-size: 12px; color: var(--text-faint); padding: 4px 2px; }
.side-tasks {
  margin: 0; white-space: pre-wrap; font-family: var(--mono); font-size: 12px;
  line-height: 1.6; color: var(--text-dim);
  text-shadow: 0 1px 5px var(--bg-halo);
}

/* ---------- 左侧：智能体团队（卡片化 + 努力工作/打盹动画） ---------- */
.ag-team { display: flex; flex-direction: column; gap: 13px; }
.ag-head {
  display: flex; align-items: center; gap: 8px;
  padding: 2px 2px 5px; border-bottom: 1px solid var(--border); margin-bottom: 2px;
}
.ag-title { font-size: 14px; font-weight: 700; color: var(--text); letter-spacing: .01em; white-space: nowrap; }
.ag-total {
  margin-left: auto; font-family: var(--mono); font-size: 10px; font-weight: 600;
  color: var(--accent); background: var(--accent-soft); border-radius: 999px;
  height: 18px; line-height: 18px; text-align: center; padding: 0 8px; white-space: nowrap;
}
.ag-group { display: flex; flex-direction: column; gap: 6px; }
.ag-group-title {
  display: flex; align-items: center; gap: 6px;
  font-size: 10.5px; letter-spacing: .14em; text-transform: uppercase;
  color: var(--text-faint); font-weight: 700; margin: 2px 2px 0;
}
.ag-group-title em {
  font-style: normal; font-family: var(--mono); font-size: 10px; font-weight: 600;
  color: var(--accent); background: var(--accent-soft); border-radius: 999px;
  padding: 0 6px; min-width: 16px; text-align: center; line-height: 15px;
}

/* 角色卡片：不透明实底色（--surface-solid 由主题 JS 用 surface×bg 合成），任何背景下文字都清晰 */
.ag-card, .ag-inst {
  position: relative; display: flex; align-items: center;
  padding: 8px 10px; border-radius: 10px; overflow: hidden;
  background: var(--surface-solid);
  border: 1px solid var(--border);
}
.ag-card { gap: 9px; }
.ag-inst { gap: 8px; margin: -2px 0 0 19px; padding: 6px 9px 6px 11px;
  border-left: 2px solid color-mix(in srgb, var(--accent) 55%, transparent);
  border-top-color: transparent; border-right-color: transparent; border-bottom-color: transparent;
  border-radius: 0 10px 10px 0;
  background: color-mix(in srgb, var(--accent) 9%, var(--surface-solid));
}
.ag-inst::before {
  content: ""; position: absolute; left: -4px; top: 50%; width: 6px; height: 6px;
  border-radius: 50%; background: var(--accent); transform: translateY(-50%);
  box-shadow: 0 0 6px var(--accent);
}
.ag-card .ag-name, .ag-card .ag-desc, .ag-card .ag-task,
.ag-inst .ag-name, .ag-inst .ag-task {
  text-shadow: 0 1px 4px var(--bg-halo), 0 0 9px var(--bg-halo);
}
.ag-ico {
  position: relative; flex: 0 0 30px; width: 30px; height: 30px; border-radius: 9px;
  display: flex; align-items: center; justify-content: center;
  background: var(--surface-solid-2); border: 1px solid var(--border);
}
.ag-ico.ico-sm { flex-basis: 24px; width: 24px; height: 24px; border-radius: 7px; }
.ag-emoji { font-size: 15px; line-height: 1; display: inline-block; }
.ico-sm .ag-emoji { font-size: 12.5px; }
.ag-ring {
  position: absolute; inset: -3px; border-radius: 11px; border: 2px solid var(--accent);
  opacity: 0; pointer-events: none;
}
.ag-info {
  flex: 1 1 auto; min-width: 0;
  display: flex; flex-direction: column; gap: 1px;
}
.ag-name {
  font-size: 12.5px; font-weight: 700; color: var(--text); line-height: 1.3;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.ag-sid {
  font-style: normal; font-family: var(--mono); font-size: 9.5px; color: var(--accent);
  margin-left: 5px; font-weight: 500;
}
.ag-badge {
  font-style: normal; font-family: var(--mono); font-size: 9px; color: #fff;
  background: var(--accent); border-radius: 99px; padding: 0 5px; margin-left: 5px;
  line-height: 14px; font-weight: 700;
}
.ag-desc {
  font-size: 10.5px; color: var(--text-dim); line-height: 1.4;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.ag-task {
  font-size: 10.5px; color: var(--accent); line-height: 1.4; margin-top: 2px;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  font-weight: 500;
}
.ag-state {
  flex: 0 0 auto; display: inline-flex; align-items: center; gap: 4px;
  font-family: var(--mono); font-size: 10px; line-height: 1;
  padding: 3px 7px; border-radius: 999px; white-space: nowrap;
}
.ag-state i { width: 5px; height: 5px; border-radius: 50%; background: currentColor; flex: 0 0 auto; }
.ag-state.st-idle { color: var(--text-faint); background: var(--surface-solid-2); }
.ag-state.st-guard { color: var(--text-dim); background: var(--surface-solid-2); }
.ag-state.st-busy { color: var(--accent); background: var(--accent-soft); font-weight: 700; }
.ag-state.st-busy i { animation: blink 1s ease-in-out infinite; }
.ag-state.st-sleep { color: #a78bfa; background: rgba(167, 139, 250, 0.16); font-weight: 700; }
.ag-state.st-sleep i { animation: blink 1.6s ease-in-out infinite; }

/* —— 打盹（idle）：整体安静下来，图标缓慢「呼吸」，右上角飘 Zzz —— */
.ag-card.is-idle { opacity: .88; }
.ag-card.is-idle .ag-name { color: var(--text-dim); font-weight: 600; }
.is-idle .ag-emoji { filter: grayscale(.4) brightness(.92); animation: ag-breathe 3.4s ease-in-out infinite; }
.ag-zzz {
  position: absolute; right: 42px; top: 3px; font-size: 11px; line-height: 1;
  pointer-events: none; animation: ag-zzz 2.8s ease-in-out infinite;
}
@keyframes ag-breathe { 0%, 100% { transform: scale(.92); } 50% { transform: scale(1.07); } }
@keyframes ag-zzz {
  0% { opacity: 0; transform: translate(0, 7px) scale(.7); }
  30% { opacity: .95; }
  100% { opacity: 0; transform: translate(10px, -13px) scale(1.15); }
}

/* —— 努力工作（working）：强调色描边 + 图标猛敲 + 脉冲光环 + 流光扫过 —— */
.ag-card.is-working {
  border-color: color-mix(in srgb, var(--accent) 65%, transparent);
  background: color-mix(in srgb, var(--accent) 13%, var(--surface-solid));
}
.is-working .ag-ico, .ag-inst .ag-ico {
  border-color: var(--accent); box-shadow: 0 0 10px color-mix(in srgb, var(--accent) 45%, transparent);
}
.is-working .ag-emoji, .ag-inst .ag-emoji { animation: ag-hammer .55s ease-in-out infinite; }
.is-working .ag-ring, .ag-inst .ag-ring { animation: ag-ring 1.4s ease-out infinite; }
.ag-card.is-working::after {
  content: ""; position: absolute; top: 0; bottom: 0; width: 40%; left: -45%;
  background: linear-gradient(100deg, transparent, color-mix(in srgb, var(--accent) 20%, transparent), transparent);
  animation: ag-sheen 2.2s linear infinite; pointer-events: none;
}
@keyframes ag-hammer {
  0%, 100% { transform: rotate(-14deg) translateY(0); }
  50% { transform: rotate(13deg) translateY(-2px); }
}
@keyframes ag-ring {
  0% { transform: scale(.82); opacity: .75; }
  100% { transform: scale(1.28); opacity: 0; }
}
@keyframes ag-sheen { 0% { left: -45%; } 100% { left: 112%; } }

/* —— 睡眠整理（sleeping）：紫色月亮轻摇 —— */
.ag-card.is-sleeping {
  border-color: rgba(167, 139, 250, .65);
  background: rgba(167, 139, 250, .13);
}
.is-sleeping .ag-ico { border-color: #a78bfa; box-shadow: 0 0 10px rgba(167, 139, 250, .4); }
.is-sleeping .ag-emoji { animation: ag-sway 2.4s ease-in-out infinite; }
.is-sleeping .ag-ring { border-color: #a78bfa; }
@keyframes ag-sway { 0%, 100% { transform: rotate(-9deg); } 50% { transform: rotate(9deg); } }

/* —— 哨兵值守（guarding）：盾牌稳定，轻微呼吸光 —— */
.is-guarding .ag-emoji { animation: ag-breathe 2.8s ease-in-out infinite; }

.ag-tasks-group { margin-top: auto; }
.preview-img { width: 100%; height: auto; border-radius: 8px; display: block; }
.preview-empty {
  height: 100%; min-height: 120px; display: flex; flex-direction: column; gap: 6px;
  align-items: center; justify-content: center; color: var(--text-dim); font-size: 13px;
}
.preview-empty span { color: var(--text-faint); font-size: 11px; }

/* ---------- 顶栏 ---------- */
.topbar {
  padding: 16px 4px 12px; border-bottom: 1px solid var(--border);
  display: flex; justify-content: space-between; align-items: flex-end; gap: 16px;
}
.brand { font-size: 22px; font-weight: 700; letter-spacing: -.02em; color: var(--text); }
.brand .mark {
  display: inline-block; width: 9px; height: 9px; border-radius: 50%;
  background: var(--accent); box-shadow: 0 0 12px var(--accent); margin-right: 10px; vertical-align: 2px;
}
.brand .sub { font-size: 13px; font-weight: 400; color: var(--text-faint); letter-spacing: 0; }
.topbar .hint { font-size: 12.5px; color: var(--text-faint); text-align: right; line-height: 1.7; }
.topbar .hint em { color: var(--accent); font-style: normal; }

/* ---------- 状态条 ---------- */
#status { border-top: 1px solid var(--border); padding: 3px 10px; background: var(--surface); backdrop-filter: blur(10px); -webkit-backdrop-filter: blur(10px); }
.statusline {
  display: flex; align-items: center; gap: 9px; padding: 4px 2px;
  font-size: 12.5px; color: var(--text-dim);
}
.statusline .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--text-faint); flex: 0 0 auto; }
.statusline .dot.working { background: var(--accent); box-shadow: 0 0 8px var(--accent); animation: blink 1.3s ease-in-out infinite; }
.statusline .dot.waiting { background: var(--accent); }
.statusline .st-label { color: var(--text); font-weight: 600; }
.statusline .st-model {
  flex: 0 0 auto; font-family: var(--mono); font-size: 11px; color: var(--text-faint);
  border: 1px solid var(--border); border-radius: 5px; padding: 0 6px; background: var(--surface);
}
.statusline .st-msg { color: var(--text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1 1 auto; }
.statusline .st-session { color: var(--accent); flex: 0 0 auto; font-family: var(--mono); font-size: 12px; }
@keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }
.statusline .st-mode {
  flex: 0 0 auto; font-family: var(--mono); font-size: 11px;
  padding: 1px 8px; border-radius: 10px; border: 1px solid var(--border);
  color: var(--text-dim); background: var(--surface);
}
.statusline .st-mode.locked { color: var(--accent); border-color: var(--accent); }

/* ---------- 底部状态行 + 手动强度条（右下角） ---------- */
#status-row { gap: 0 !important; align-items: center !important; flex-wrap: nowrap !important; }
#status-row > div { min-width: 0 !important; }
#status { flex: 1 1 auto !important; min-width: 0 !important; }
#status .html-container, #status .prose { padding: 0 !important; margin: 0 !important; }
#intensity-col {
  flex: 0 0 auto !important; width: 340px !important; min-width: 340px !important;
  border: none !important; padding: 0 12px 0 0 !important; gap: 0 !important;
}
#intensity-col::before {
  content: "思考强度"; display: block; font-size: 10.5px; letter-spacing: .1em;
  color: var(--text-faint); text-transform: uppercase; margin: 0 2px 2px; line-height: 1;
}
#intensity-row { gap: 5px !important; align-items: center !important; flex-wrap: nowrap !important; }
#intensity-slider { flex: 1 1 auto !important; min-width: 0 !important; padding: 0 !important; }
#intensity-slider .wrap { border: none !important; box-shadow: none !important; background: transparent !important; padding: 0 !important; width: 100% !important; min-height: 0 !important; }
#intensity-slider > .wrap:first-child { display: none !important; }
#intensity-slider .head { display: none !important; }
#intensity-slider input[type="number"],
#intensity-slider input[data-testid="number-input"] { display: none !important; }
#intensity-slider .reset-button { display: none !important; }
#intensity-slider .slider_input_container { display: flex !important; align-items: center !important; gap: 6px !important; width: 100% !important; padding: 0 !important; min-height: 18px !important; }
#intensity-slider .min_value, #intensity-slider .max_value { font-size: 0 !important; flex: 0 0 auto !important; }
#intensity-slider .min_value::after { content: "0%"; font-size: 10px; font-family: var(--mono); color: var(--text-faint); }
#intensity-slider .max_value::after { content: "100%"; font-size: 10px; font-family: var(--mono); color: var(--text-faint); }
#intensity-slider input[type="range"] {
  width: 100% !important; min-width: 140px !important; flex: 1 1 auto !important; -webkit-appearance: none; appearance: none; height: 6px;
  border-radius: 4px; background: var(--surface-2); outline: none; cursor: pointer; margin: 0;
}
#intensity-slider input[type="range"]::-webkit-slider-thumb {
  -webkit-appearance: none; appearance: none; width: 18px; height: 18px; border-radius: 50%;
  background: var(--accent); border: 2px solid var(--surface); cursor: pointer;
  box-shadow: 0 0 0 3px var(--accent-soft);
}
#intensity-slider input[type="range"]::-moz-range-thumb {
  width: 18px; height: 18px; border-radius: 50%; background: var(--accent);
  border: 2px solid var(--surface); cursor: pointer; box-shadow: 0 0 0 3px var(--accent-soft);
}
/* 锁开关：固定紧凑宽度，不抢占滑块空间 */
#lock-toggle { flex: 0 0 64px !important; width: 64px !important; min-width: 0 !important; padding: 0 !important; order: 2; }
#lock-toggle .wrap { border: none !important; box-shadow: none !important; background: transparent !important; padding: 0 !important; width: auto !important; }
#lock-toggle label { display: flex !important; align-items: center; gap: 6px; cursor: pointer; font-size: 12px; color: var(--text-dim); user-select: none; width: auto !important; margin: 0 !important; padding: 0 !important; }
#lock-toggle input[type="checkbox"] {
  width: 32px; height: 18px; border-radius: 10px; appearance: none; -webkit-appearance: none;
  background: var(--surface-2); border: 1px solid var(--border); cursor: pointer; position: relative;
  transition: background .2s, border-color .2s; margin: 0; flex: 0 0 auto;
}
#lock-toggle input[type="checkbox"]::after {
  content: ""; position: absolute; top: 1px; left: 1px; width: 14px; height: 14px;
  border-radius: 50%; background: var(--text-faint); transition: all .2s;
}
#lock-toggle input[type="checkbox"]:checked { background: var(--accent); border-color: var(--accent); }
#lock-toggle input[type="checkbox"]:checked::after { left: 15px; background: #fff; }

/* ---------- 终端式对话流（Claude Code 风格） ---------- */
#chat { border: none !important; box-shadow: none !important; background: transparent !important; font-family: var(--mono) !important; }
#chat .wrap, #chat .wrapper, #chat .panel-wrap, #chat .message-wrap,
#chat .placeholder-content, #chat .placeholder, #chat .icon-button-wrapper {
  background: transparent !important;
}
#chat .message-wrap { border: none !important; }
#chat .avatar-container { display: none !important; }
/* 删除对话面板右上角的默认工具栏（分享/清除对话/复制对话，有消息后才出现）：
   用户输入只保留页面底部 #input 一个入口 */
#chat .icon-button-wrapper.top-panel { display: none !important; }
#chat .message-row { padding: 3px 2px !important; margin: 0 !important; }
#chat .placeholder { color: var(--text-faint) !important; text-align: left !important; font-family: var(--mono) !important; }
#chat .placeholder .prose { max-width: none !important; text-align: left !important; }
#chat .message { line-height: 1.6; }
#chat .message .message-content { max-width: 100%; padding: 2px 4px; border-radius: 6px; }
/* 对话区透明、文字可能压在背景人像上：用同色柔光描边保证任何强度下都清晰；代码/表格区域关闭描边 */
#chat .message.user .message-content,
#chat .message.bot .message-content {
  text-shadow: 0 0 4px var(--bg-halo), 0 0 12px var(--bg-halo), 0 1px 6px var(--bg-halo);
}
#chat .message .message-content pre,
#chat .message .message-content :not(pre) > code,
#chat .message .message-content th,
#chat .message .message-content td { text-shadow: none; }
#chat .message.user { border: none !important; }
#chat .message.user .message-content {
  background: transparent; border: none; color: var(--accent);
  font-family: var(--mono); font-size: 14px; font-weight: 500;
}
#chat .message.user .message-content::before { content: "> "; color: var(--accent); font-weight: 700; }
#chat .message.bot { border: none !important; }
#chat .message.bot .message-content {
  font-size: 13.5px; color: var(--text-dim); background: transparent; padding: 2px 4px; max-width: 100%;
  font-family: var(--mono);
}
#chat .message.bot .message-content p { margin: 0 0 .6em; }
#chat .message.bot .message-content p:last-child { margin-bottom: 0; }
/* Gradio 6 的 markdown 渲染层(.md>p)自带固定近白文字色，不随主题变化——浅底下直接隐形。
   显式把消息正文的文本标签染到主题色；pre/code/a/表格保持各自专门配色，不在此列。 */
#chat .message.user .message-content,
#chat .message.user .message-content .md,
#chat .message.user .message-content p,
#chat .message.user .message-content li,
#chat .message.user .message-content blockquote,
#chat .message.user .message-content strong,
#chat .message.user .message-content em,
#chat .message.user .message-content span:not(code span):not(pre span) {
  color: var(--accent) !important;
}
#chat .message.bot .message-content,
#chat .message.bot .message-content .md,
#chat .message.bot .message-content p,
#chat .message.bot .message-content li,
#chat .message.bot .message-content blockquote,
#chat .message.bot .message-content span:not(code span):not(pre span) {
  color: var(--text-dim) !important;
}
#chat .message.bot .message-content :is(h1, h2, h3, h4, strong) { color: var(--text) !important; }
#chat .message.bot .message-content :is(th, td) { color: var(--text) !important; }
#chat .message.bot .message-content h1,
#chat .message.bot .message-content h2,
#chat .message.bot .message-content h3,
#chat .message.bot .message-content h4 { font-size: 1em; font-weight: 700; margin: .8em 0 .3em; color: var(--text); }
#chat .message.bot .message-content pre {
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px 14px; overflow-x: auto; font-family: var(--mono); font-size: 12.5px;
}
#chat .message.bot .message-content code { font-family: var(--mono); font-size: .9em; }
#chat .message.bot .message-content :not(pre) > code {
  color: var(--accent); background: var(--accent-soft); padding: 1px 5px; border-radius: 5px;
}
#chat .message.bot .message-content a { color: var(--accent); text-decoration: none; }
#chat .message.bot .message-content a:hover { text-decoration: underline; }
#chat .message.bot .message-content ul, #chat .message.bot .message-content ol { padding-left: 1.4em; margin: .3em 0 .6em; }
#chat .message.bot .message-content blockquote {
  border-left: 3px solid var(--accent); margin: .6em 0; padding: .1em 0 .1em 12px; color: var(--text-dim);
  background: var(--accent-soft); border-radius: 0 6px 6px 0;
}
#chat .message.bot .message-content table { border-collapse: collapse; margin: .5em 0; font-size: 13px; }
#chat .message.bot .message-content th, #chat .message.bot .message-content td { border: 1px solid var(--border); padding: 5px 10px; }
#chat .message.bot .message-content th { background: var(--surface); font-weight: 600; }

/* ---------- 输入区 ---------- */
#input-row { gap: 8px !important; align-items: center !important; }

/* ---------- 危险操作审批框 ---------- */
#approval-row { flex: 0 0 auto !important; gap: 10px !important; align-items: center !important; padding: 8px 12px; margin: 4px 0; border: 1px solid #7f1d1d; border-radius: 10px; background: #2a1214; }
#approval-box { flex: 1 1 auto !important; min-width: 0 !important; }
.approval-alert { display: flex; flex-direction: column; gap: 4px; font-family: var(--mono); font-size: 12.5px; color: #fca5a5; }
.approval-alert strong { font-size: 13px; }
.approval-alert .ap-tool { color: #ffffff; }
.approval-alert .ap-reason { color: #fca5a5; }
.approval-alert .ap-args { color: #fde68a; word-break: break-all; max-height: 84px; overflow: auto; }
.approval-alert .ap-target { color: #93c5fd; word-break: break-all; }
.approval-alert .ap-hash { color: #9ca3af; font-size: 11.5px; }
#approve-btn { background: var(--accent) !important; color: #fff !important; border: none !important; }
#deny-btn { border-color: #7f1d1d !important; color: #fca5a5 !important; }
#input, #input textarea, #input input {
  font-family: var(--font) !important; font-size: 14px !important;
  background: var(--surface) !important; border: 1px solid var(--border) !important;
  color: var(--text) !important; border-radius: 12px !important; box-shadow: none !important; padding: 8px 14px !important;
}
#input textarea { min-height: 0 !important; line-height: 1.4 !important; }
#input:focus-within, #input textarea:focus, #input input:focus {
  border-color: var(--accent) !important; box-shadow: 0 0 0 3px var(--accent-soft) !important;
}
#send-btn {
  background: var(--accent) !important; border: none !important; color: #ffffff !important;
  font-weight: 600 !important; border-radius: 10px !important; padding: 9px 18px !important; font-size: 14px !important;
  box-shadow: 0 4px 16px rgba(59, 130, 246, 0.25) !important;
}
#send-btn:hover { filter: brightness(1.08); }
#stop-btn {
  background: transparent !important; border: 1px solid var(--border) !important; color: var(--text-dim) !important;
  border-radius: 12px !important; font-size: 13px !important; padding: 9px 16px !important;
}
#stop-btn:hover { border-color: var(--accent) !important; color: var(--accent) !important; }

/* ---------- 媒体辅助输入 ---------- */
#media-row { gap: 12px !important; margin-top: 10px; align-items: center !important; }
#media-row .wrap, #media-row .form, #media-row .block, #media-row label,
#media-row .icon-button-wrapper, #media-row .audio-container, #media-row .image-container {
  border: none !important; box-shadow: none !important; background: transparent !important;
}
#media-row label span { font-size: 12px !important; color: var(--text-faint) !important; font-weight: 500 !important; }
#media-row button, #media-row select {
  background: var(--surface) !important; color: var(--text) !important;
  border: 1px solid var(--border) !important; border-radius: 10px !important;
}
#media-row .record-button { background: transparent !important; border-color: var(--border) !important; }
#media-row .record-button:hover { border-color: var(--accent) !important; }

/* ---------- 内部状态（次要，折叠） ---------- */
#internal { opacity: .85; }
#internal:hover { opacity: 1; }
#internal textarea, #internal input {
  font-family: var(--mono) !important; font-size: 12.5px !important; line-height: 1.6 !important;
  background: var(--surface) !important; color: var(--text-dim) !important;
  border: 1px solid var(--border) !important; border-radius: 8px !important;
}
.panel-label { font-size: 11px; letter-spacing: .1em; color: var(--text-faint); text-transform: uppercase; margin: 14px 0 5px; font-weight: 600; }
.mem-list { display: flex; flex-direction: column; gap: 6px; }
.mem { border: 1px solid var(--border); background: var(--surface); padding: 6px 10px; border-radius: 8px; }
.mem summary { cursor: pointer; font-family: var(--mono); font-size: 12.5px; color: var(--text-dim); list-style: none; }
.mem summary::-webkit-details-marker { display: none; }
.mem-key { color: var(--accent); margin-right: 8px; }
.mem-sum { color: var(--text-dim); }
.mem pre { white-space: pre-wrap; font-family: var(--mono); font-size: 12px; color: var(--text-dim); margin: 8px 0 2px; }
.mem-empty { font-family: var(--mono); font-size: 12.5px; color: var(--text-faint); }
"""

HEADER_HTML = (
    '<div class="topbar">'
    '<div class="brand"><span class="mark"></span>认知智能体'
    '<span class="sub"> · 自主规划 · 多分支思考 · 自检反幻觉</span></div>'
    "</div>"
)

# 左侧活动栏（IDE 图标条，静态）
ACTIVITY_BAR = (
    '<div class="activity-bar">'
    '<div class="act-item active" title="资源">▤</div>'
    '<div class="act-item" title="会话">▦</div>'
    '<div class="act-item" title="搜索">⌕</div>'
    '<div class="act-item" title="设置">⚙</div>'
    "</div>"
)

theme = gr.themes.Monochrome(
    primary_hue="blue",
    neutral_hue="gray",
    font=[gr.themes.GoogleFont("Inter"), gr.themes.GoogleFont("Noto Sans SC"), "system-ui", "sans-serif"],
    font_mono=[gr.themes.GoogleFont("IBM Plex Mono"), "ui-monospace", "Consolas", "monospace"],
)

with gr.Blocks(title="认知智能体") as demo:
    gr.HTML("<style>" + CSS + "</style>", container=False, elem_id="css-host")
    bg_box = gr.HTML(
        _liang_frames_static(), container=False, elem_id="liang-bg-host",
        head=_liang_js() + _chat_js(), js_on_load="window.__liangSet(0);",
    )
    level_signal = gr.Number(0, visible=False, elem_id="level-signal", interactive=False)
    gr.HTML(_preload_html(), container=False, elem_id="frame-preload")
    gr.HTML(HEADER_HTML, container=False, elem_id="topbar")

    with gr.Row(elem_id="main-row"):
        gr.HTML(ACTIVITY_BAR, container=False, elem_id="activity-bar")
        with gr.Column(scale=1, elem_id="side-col"):
            sidebar_box = gr.HTML(elem_id="sidebar", container=False)

        with gr.Column(scale=7, elem_id="chat-col"):
            chatbot = gr.Chatbot(
                elem_id="chat", height=520, show_label=False, container=False,
                layout="panel", autoscroll=False,
                placeholder="❯ 输入任务开始 …",
                buttons=[],            # 去掉对话面板右上角的默认工具栏（分享/清除/复制对话）
                feedback_options=[],   # 去掉每条助手消息的点赞/点踩
                like_user_message=False,
            )
            with gr.Row(elem_id="approval-row", visible=False) as approval_row:
                approval_box = gr.HTML(elem_id="approval-box", container=False)
                approve_btn = gr.Button("批准", variant="primary", elem_id="approve-btn", min_width=88)
                deny_btn = gr.Button("拒绝", variant="secondary", elem_id="deny-btn", min_width=88)
            with gr.Row(elem_id="input-row"):
                msg = gr.Textbox(
                    placeholder="❯ 输入任务…", show_label=False, scale=12, autofocus=True,
                    container=False, elem_id="input", submit_btn=False, stop_btn=False,
                )
                send_btn = gr.Button("发送", scale=1, variant="primary", elem_id="send-btn", min_width=80)
                stop_btn = gr.Button("请求结束", scale=1, variant="secondary", elem_id="stop-btn", min_width=76)

        with gr.Column(scale=2, elem_id="preview-col", visible=False):
            preview_box = gr.HTML(elem_id="preview", container=False, visible=False)

    with gr.Row(elem_id="status-row"):
        status_line = gr.HTML(elem_id="status", container=False)
        approval_toggle = gr.Button(
            "审批：询问" if _approval_mode == "ask" else "审批：自动",
            scale=0, min_width=96, elem_id="approval-toggle",
            variant="primary" if _approval_mode == "ask" else "secondary",
        )
        with gr.Column(scale=0, min_width=330, elem_id="intensity-col"):
            with gr.Row(elem_id="intensity-row"):
                intensity_slider = gr.Slider(
                    0, 100, value=0, step=1, show_label=False, container=False,
                    elem_id="intensity-slider", interactive=True, scale=1,
                )
                lock_toggle = gr.Checkbox(
                    value=False, label="锁定", container=False, elem_id="lock-toggle", scale=0,
                )

    msg.submit(on_submit, msg, msg,
               js="(v)=>{if(window.__chatKeepBottom)window.__chatKeepBottom();return v;}")
    send_btn.click(on_submit, msg, msg,
                   js="(v)=>{if(window.__chatKeepBottom)window.__chatKeepBottom();return v;}")
    stop_btn.click(stop_action, None, None)
    intensity_slider.input(
        on_intensity_change, intensity_slider, None,
        js="(v)=>{window.__liangDragUntil=Date.now()+600;if(window.__liangSet)window.__liangSet(Number(v)/100*30);return v;}",
    )
    intensity_slider.release(on_slider_release, None, None)
    lock_toggle.change(on_lock_change, lock_toggle, None)
    approve_btn.click(lambda: _approval_respond(True), None, None)
    deny_btn.click(lambda: _approval_respond(False), None, None)
    approval_toggle.click(on_approval_toggle, None, approval_toggle)
    gr.Timer(0.4).tick(_approval_poll, None, [approval_row, approval_box])
    gr.Timer(0.15).tick(
        tick, [level_signal], [level_signal, chatbot, status_line, sidebar_box, preview_box, intensity_slider],
        js="(v)=>{if(!(window.__liangDragUntil&&Date.now()<window.__liangDragUntil))if(window.__liangSet)window.__liangSet(Number(v));}",
    )


if __name__ == "__main__":
    port = int(os.getenv("AGENT_PORT", "7860"))
    demo.launch(theme=theme, server_name="127.0.0.1", server_port=port)
