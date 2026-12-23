"""哨兵（Sentinel）：PreToolUse 守门员。

每个工具调用在执行前都要经过哨兵审查，判定 allow（放行）/ warn（警告）/ block（阻止）：
- 危险命令、路径越界 → block
- 敏感操作（强制推送、远程脚本执行、写密钥文件）→ warn
- 可选 LLM 跑题检查（scope creep，默认关）→ warn
每一次决策都写入审计日志（JSONL），可回溯。
"""
import json
import os
import re
import time

import config

# 危险命令模式（block）
DANGEROUS_PATTERNS = [
    (r"rm\s+(-[a-z]*r[a-z]*f|--recursive[^\n]*--force|--force[^\n]*--recursive)[^\n]*(\s/|\s/\*|\s~|\s\$HOME|\s\*)", "递归删除根目录/家目录"),
    (r"\bmkfs\b", "格式化文件系统"),
    (r"\bdd\b[^\n]*of=/dev/", "直接写入块设备"),
    (r":\s*\(\s*\)\s*\{\s*:\s*\|[^\n]*&\s*\}\s*;", "fork 炸弹"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "关机/重启"),
    (r">\s*/dev/sd[a-z]", "覆盖磁盘设备"),
    (r"\bchmod\s+-R\s+777\s+/", "递归开放根目录权限"),
    (r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f)\b", "不可逆破坏性 git 操作"),
]

# 敏感操作模式（warn）
WARN_PATTERNS = [
    (r"\bgit\s+push\b[^\n]*--force", "强制推送"),
    (r"\b(npm\s+publish|pip\s+install|pip\s+uninstall|cargo\s+publish)\b", "发布/安装外部包"),
    (r"curl[^\n]*\|\s*(bash|sh|python)", "远程脚本直接执行"),
    (r"\b(aws|gcloud|az|terraform)\s+", "云平台操作"),
]

SENSITIVE_PATHS = (".env", "config.py", "secrets", "credentials", ".pem", "id_rsa")

# 电脑控制（cu_*）：纯观察动作直接放行；真实操控键鼠/启停窗口的动作一律 warn
# （ask 审批模式下每个桌面动作都会先弹框请用户确认，auto 模式写审计日志后放行）
CU_PASSIVE = {"cu_list_apps", "cu_focus", "cu_wait_window", "cu_inspect", "cu_see"}
CU_MUTATING = {"cu_click", "cu_type", "cu_press", "cu_set_value", "cu_action",
               "cu_scroll", "cu_drag", "cu_launch", "cu_close_window"}
# 禁止通过电脑控制触发的系统级动作
CU_BLOCK_APP = re.compile(r"shutdown|logoff|restart-computer|stop-computer|taskkill\s*/f|"
                          r"reg\s+delete|regedit\s*/s|format\s+[a-z]:", re.IGNORECASE)
CU_BLOCK_KEYS = {"win", "windows", "meta"}


class Sentinel:
    def __init__(self, client=None, audit_path=None):
        self.client = client
        self.audit_path = audit_path or config.SENTINEL_AUDIT_PATH
        self.stats = {"allow": 0, "warn": 0, "block": 0}

    def review(self, name, args, task=""):
        """审查一个工具调用，返回 {"verdict": "allow"/"warn"/"block", "reason": str}。"""
        r = self._path_check(name, args)
        if r:
            return self._record("block", name, args, task, r)
        if name.startswith("cu_"):
            r = self._computer_check(name, args)
            if r[0] == "block":
                return self._record("block", name, args, task, r[1])
            if r[0] == "warn":
                return self._record("warn", name, args, task, r[1])
            return self._record("allow", name, args, task, "")
        if name == "run_command":
            cmd = str(args.get("command", ""))
            r = self._match(cmd, DANGEROUS_PATTERNS)
            if r:
                return self._record("block", name, args, task, r)
            r = self._match(cmd, WARN_PATTERNS)
            if r:
                return self._record("warn", name, args, task, r)
        if name == "write_file":
            p = str(args.get("path", "")).lower()
            if any(s in p for s in SENSITIVE_PATHS):
                return self._record("warn", name, args, task, "写入敏感文件（可能含密钥）")
        if config.SENTINEL_SCOPE_CHECK and self.client and name in ("run_command", "write_file", "edit_file"):
            r = self._scope_check(name, args, task)
            if r:
                return self._record("warn", name, args, task, r)
        return self._record("allow", name, args, task, "")

    def _computer_check(self, name, args):
        """电脑控制审查：返回 (allow|warn|block, reason)。"""
        if name in CU_PASSIVE:
            return ("allow", "")
        if name not in CU_MUTATING:
            return ("allow", "")  # 未登记的 cu_* 工具默认放行（声明即受约束）
        # 硬拦截：关机/注销/注册表删除/强杀进程等系统级动作
        if name == "cu_launch" and CU_BLOCK_APP.search(str(args.get("app", ""))):
            return ("block", "禁止通过电脑控制执行关机/注销/格式化/强杀等系统级命令")
        # 硬拦截：Win 系统键（可能触发锁屏/系统菜单等不可逆副作用）
        if name == "cu_press":
            key = str(args.get("key", "")).lower()
            mods = [str(m).lower() for m in (args.get("modifiers") or [])]
            if key in CU_BLOCK_KEYS or any(m in CU_BLOCK_KEYS for m in mods):
                return ("block", "Win 系统键被安全策略禁止（避免锁屏/系统快捷键副作用）")
        labels = {
            "cu_click": "鼠标点击桌面", "cu_type": "向桌面软件输入文字",
            "cu_press": "向桌面发送按键", "cu_set_value": "修改桌面控件值",
            "cu_action": "执行桌面控件动作", "cu_scroll": "桌面滚动",
            "cu_drag": "桌面拖拽", "cu_launch": "启动桌面应用",
            "cu_close_window": "关闭桌面窗口",
        }
        return ("warn", labels.get(name, "真实操控电脑桌面") + "（会产生真实系统副作用）")

    def _path_check(self, name, args):
        if name not in ("read_file", "write_file", "edit_file", "list_dir"):
            return ""
        p = str(args.get("path", ""))
        if not p or not os.path.isabs(p):
            return ""
        norm = os.path.normpath(p)
        root = os.path.normpath(config.PROJECT_DIR)
        if not (norm == root or norm.startswith(root + os.sep)):
            return f"路径越界：{p} 不在项目目录内"
        return ""

    def _scope_check(self, name, args, task):
        if not task:
            return ""
        try:
            resp = self.client.chat.completions.create(
                model=config.DEEPSEEK_FLASH_MODEL,
                messages=[
                    {"role": "system", "content": "你是守门员，判断下面的工具调用是否明显偏离当前任务（scope creep/越权）。只输出一个词：on_task 或 off_task。off_task=该操作与任务无关，或涉及任务未授权的范围。"},
                    {"role": "user", "content": f"任务：{task}\n工具：{name}\n参数：{json.dumps(args, ensure_ascii=False)[:500]}"},
                ],
                max_tokens=10,
            )
            t = (resp.choices[0].message.content or "").strip().lower()
            return "该操作可能偏离当前任务范围" if t.startswith("off") else ""
        except Exception:
            return ""

    @staticmethod
    def _match(text, patterns):
        for pat, desc in patterns:
            if re.search(pat, text, re.IGNORECASE):
                return desc
        return ""

    def _record(self, verdict, name, args, task, reason):
        self.stats[verdict] = self.stats.get(verdict, 0) + 1
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "verdict": verdict,
            "tool": name,
            "args": json.dumps(args, ensure_ascii=False)[:500],
            "task": (task or "")[:200],
            "reason": reason,
        }
        try:
            with open(self.audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return {"verdict": verdict, "reason": reason}
