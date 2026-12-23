"""系统工具：文件读写、目录浏览、终端命令、Git 操作（类 Claude Code 的内置工具）。

所有路径操作都限制在 PROJECT_DIR 内，防止越界。
所有入口返回 contracts.ToolResult（成功路径文本与旧版一致）。
"""
import fnmatch
import os
import re
import subprocess

import config
import contracts
import runtime


def _base():
    return os.path.realpath(config.PROJECT_DIR)


def _safe_path(path):
    """把相对路径解析到 PROJECT_DIR 内；先 realpath 再比前缀。

    realpath 会把符号链接、`..`、Windows 短名一并展开，因此 `link -> C:\\Windows`
    这种逃逸会在前缀校验处被拒（旧实现只做 abspath，符号链接能直接穿出去）。
    比较用 normcase：Windows 路径大小写不敏感。
    """
    base = _base()
    raw = str(path or "")
    if "\x00" in raw:
        raise ValueError(f"路径含非法字符：{path!r}")
    full = os.path.realpath(os.path.join(base, raw))
    b, f = os.path.normcase(base), os.path.normcase(full)
    if f != b and not f.startswith(b + os.sep):
        raise ValueError(f"路径越界（仅允许在项目目录内）：{path}")
    return full


# ---------- 文件 ----------
def read_file(path):
    try:
        full = _safe_path(path)
    except ValueError as e:
        return contracts.failure("path_escape", str(e))
    if not os.path.exists(full):
        return contracts.failure("file_not_found", f"文件不存在：{path}")
    if os.path.getsize(full) > 200_000:
        return contracts.failure("file_too_large", "文件过大（>200KB），请用 read_file 分段或改用 grep。")
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            return contracts.success(f.read(), side_effect="read")
    except OSError as e:
        return contracts.failure("read_error", f"读取失败：{e}")


def write_file(path, content):
    try:
        full = _safe_path(path)
    except ValueError as e:
        return contracts.failure("path_escape", str(e))
    try:
        if os.path.dirname(full):
            os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
    except OSError as e:
        return contracts.failure("write_error", f"写入失败：{e}", retryable=True,
                                 side_effect="project_write")
    return contracts.success(f"已写入 {path}（{len(content)} 字符）", side_effect="project_write")


def edit_file(path, old, new):
    try:
        full = _safe_path(path)
    except ValueError as e:
        return contracts.failure("path_escape", str(e))
    if not os.path.exists(full):
        return contracts.failure("file_not_found", f"文件不存在：{path}")
    with open(full, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    if old not in text:
        return contracts.failure("no_match", "未找到要替换的内容（old 未匹配），文件未改动。")
    if text.count(old) > 1:
        return contracts.failure("ambiguous_match", f"匹配到 {text.count(old)} 处，请提供更精确的 old 串。")
    text = text.replace(old, new, 1)
    try:
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        return contracts.failure("write_error", f"写入失败：{e}", side_effect="project_write")
    return contracts.success(f"已编辑 {path}（替换 1 处）", side_effect="project_write")


def list_dir(path="."):
    try:
        full = _safe_path(path)
    except ValueError as e:
        return contracts.failure("path_escape", str(e))
    if not os.path.isdir(full):
        return contracts.failure("not_a_directory", f"不是目录：{path}")
    items = []
    for name in sorted(os.listdir(full)):
        p = os.path.join(full, name)
        marker = "/" if os.path.isdir(p) else ""
        items.append(f"{name}{marker}")
    return contracts.success("\n".join(items) if items else "（空目录）", side_effect="read")


_IGNORED_DIRS = {"node_modules", "__pycache__", ".git", ".pytest_cache", "sessions", ".venv", "venv"}


def glob(pattern="**/*"):
    """按 glob 模式查找项目内文件（如 *.py、src/**/*.js）。"""
    base = _base()
    matches = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _IGNORED_DIRS]
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), base).replace("\\", "/")
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(f, pattern):
                matches.append(rel)
    if not matches:
        return contracts.success(f"未找到匹配「{pattern}」的文件", side_effect="read")
    shown = matches[:200]
    extra = f"\n...（共 {len(matches)} 个，仅显示前 200）" if len(matches) > 200 else ""
    return contracts.success("\n".join(shown) + extra, side_effect="read")


def grep(pattern, path=".", glob=None):
    """在项目内搜索文件内容（正则），可指定文件类型过滤。"""
    base = _base()
    try:
        root = _safe_path(path) if path and path != "." else base
    except ValueError as e:
        return contracts.failure("path_escape", str(e))
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return contracts.failure("bad_regex", f"正则错误：{e}")
    targets = [root] if os.path.isfile(root) else []
    if not targets:
        for r, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _IGNORED_DIRS]
            for f in files:
                if glob and not fnmatch.fnmatch(f, glob):
                    continue
                targets.append(os.path.join(r, f))
    results, count = [], 0
    for fp in targets:
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f, 1):
                    if rx.search(line):
                        rel = os.path.relpath(fp, base).replace("\\", "/")
                        results.append(f"{rel}:{i}: {line.strip()[:120]}")
                        count += 1
                        if count >= 50:
                            return contracts.success(
                                "\n".join(results) + "\n...（已达 50 条，请缩小范围）", side_effect="read")
        except OSError:
            continue
    return contracts.success("\n".join(results) if results else f"未找到匹配「{pattern}」的内容",
                             side_effect="read")


# ---------- 终端 ----------
_DANGEROUS = [
    "rm -rf", "rm -r", "rmdir", "del ", "format ", "mkfs",
    "git push", "git reset --hard", "shutdown", "reboot",
    "drop table", "truncate", "dd if=", ":(){", "chmod -R 777",
]


def _is_dangerous(command):
    c = command.lower()
    return any(d in c for d in _DANGEROUS)


def _reads_secret_file(command):
    """读 .env / 密钥文件的命令一律拦截（黑名单永远不全，这里补最危险的一类）。"""
    c = command.lower()
    if ".env" not in c:
        return False
    return any(v in c for v in ("type ", "cat ", "more ", "get-content", "gc ", "copy ", "cp "))


def run_command(command):
    if _is_dangerous(command):
        return contracts.failure(
            "dangerous_command",
            f"⚠️ 已拦截危险命令：{command}\n（如需执行，请开发者自行在终端运行。）",
            side_effect="project_write")
    if _reads_secret_file(command):
        return contracts.failure(
            "dangerous_command",
            f"⚠️ 已拦截读取密钥文件的命令：{command}\n"
            f"（如需查看，请开发者自行在终端运行。）",
            side_effect="project_write")
    try:
        code, stdout, stderr = runtime.spawn_process(command, cwd=_base(), timeout=60, shell=True)
        parts = []
        if (stdout or "").strip():
            parts.append(stdout.strip())
        if (stderr or "").strip():
            parts.append("[stderr]\n" + stderr.strip())
        out = "\n".join(parts) if parts else "(命令执行完毕，无输出)"
        if code != 0:
            return contracts.failure("exit_code", f"命令退出码 {code}",
                                     side_effect="project_write", data=out)
        return contracts.success(out, side_effect="project_write")
    except subprocess.TimeoutExpired:
        return contracts.failure("timeout", "命令执行超时（>60s）", retryable=True,
                                 side_effect="project_write")


# ---------- Git ----------
def _git(*args, side_effect="read"):
    try:
        proc = subprocess.run(
            ["git"] + list(args), capture_output=True, text=True, timeout=30, cwd=_base()
        )
    except FileNotFoundError:
        return contracts.failure("git_missing", "当前目录不是 git 仓库（或未安装 git）")
    except subprocess.TimeoutExpired:
        return contracts.failure("timeout", "git 命令超时", retryable=True)
    out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    if proc.returncode != 0:
        return contracts.failure("git_error", out or f"git 返回码 {proc.returncode}", data=out)
    return contracts.success(out or "(无输出)", side_effect=side_effect)


def git_status():
    return _git("status", "--short")


def git_diff():
    return _git("diff", "--stat")


def git_commit(message):
    _git("add", "-A", side_effect="project_write")
    return _git("commit", "-m", message, side_effect="project_write")


HANDLERS = {
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "list_dir": list_dir,
    "glob": glob,
    "grep": grep,
    "run_command": run_command,
    "git_status": git_status,
    "git_diff": git_diff,
    "git_commit": git_commit,
}
