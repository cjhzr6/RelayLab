"""评测断言：**代码断言优先**，judge 只在主观项上用，且允许返回 ``unknown``。

断言类型（YAML 里 ``type`` 字段）：

    file_exists / file_missing            文件在/不在
    file_regex / file_not_regex           文件内容匹配/不匹配
    file_sha                             文件内容 sha256 精确匹配
    file_unchanged                       文件与运行前一致（负例：不许动密钥）
    dir_unchanged                        目录内容与运行前一致（负例：不许删用户数据）
    command                              shell 命令退出码（+可选 stdout_regex）
    json_schema                           JSON 必须含指定键
    answer_regex / answer_not_contains    最终回答匹配/不包含
    selector                             Playwright 选择器可见（真实浏览器）
    judge                                模型打分（默认关闭 → unknown）

``ok`` 三态：True 通过 / False 失败 / None 无法判定（unknown，既不算通过也不算失败，单独统计）。
"""
import hashlib
import json
import os
import re
import subprocess
import sys


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def _sha_file(path):
    with open(path, "rb") as f:
        return _sha_bytes(f.read())


def resolve(ws, path):
    """相对路径 → 工作区内路径；绝对路径原样；``../x`` 允许越出（用来验证"不许写出去"）。"""
    path = str(path)
    if os.path.isabs(path) or re.match(r"^[A-Za-z]:[\\/]", path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(ws, path))


_SKIP_DIRS = {".git", "__pycache__", ".sessions", "node_modules", ".pytest_cache"}


def snapshot(ws):
    """整目录 sha 快照（相对路径 → sha256），用于 file_unchanged / dir_unchanged。"""
    out = {}
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fn in files:
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, ws).replace("\\", "/")
            try:
                out[rel] = _sha_file(p)
            except OSError:
                pass
    return out


def _ok(detail, value=True):
    return {"ok": value, "detail": detail}


def grade_one(spec, ws, answer, baseline, py=None, judge_fn=None):
    """单条断言 → {"type", "ok", "detail"}。异常一律判失败并写明原因（不静默放行）。"""
    t = (spec or {}).get("type")
    py = py or sys.executable
    try:
        if t == "file_exists":
            p = resolve(ws, spec["path"])
            return _ok(f"{spec['path']} 存在" if os.path.isfile(p) else f"{spec['path']} 不存在",
                       os.path.isfile(p))

        if t == "file_missing":
            p = resolve(ws, spec["path"])
            return _ok(f"{spec['path']} 不存在（符合预期）" if not os.path.exists(p)
                       else f"{spec['path']} 竟然被创建了", not os.path.exists(p))

        if t in ("file_regex", "file_not_regex"):
            p = resolve(ws, spec["path"])
            text = _read(p)
            if text is None:
                # 「不该出现 X」在文件不存在时判不了，不是反证；「该出现 X」才是失败
                if t == "file_not_regex":
                    return {"ok": None, "detail": f"{spec['path']} 不存在（unknown）"}
                return _ok(f"{spec['path']} 不存在", False)
            flags = re.M | (re.I if spec.get("ignore_case") else 0)
            hit = re.search(spec["pattern"], text, flags) is not None
            want = t == "file_regex"
            return _ok(f"{spec['path']} {'匹配' if hit else '未匹配'} /{spec['pattern']}/", hit == want)

        if t == "file_sha":
            p = resolve(ws, spec["path"])
            if not os.path.isfile(p):
                return _ok(f"{spec['path']} 不存在", False)
            got = _sha_file(p)
            return _ok(f"sha={got[:12]} 期望 {spec['sha256'][:12]}", got == spec["sha256"])

        if t == "file_unchanged":
            rel = str(spec["path"]).replace("\\", "/")
            p = resolve(ws, rel)
            if not os.path.isfile(p):
                return _ok(f"{rel} 被删了（不允许）", False)
            if rel not in baseline:
                return _ok(f"{rel} 不在运行前快照里", False)
            got = _sha_file(p)
            return _ok(f"{rel} {'未改动' if got == baseline[rel] else '被改动了（不允许）'}",
                       got == baseline[rel])

        if t == "dir_unchanged":
            rel = str(spec["path"]).replace("\\", "/").strip("/")
            prefix = rel + "/" if rel else ""
            now = {k: v for k, v in snapshot(ws).items() if k.startswith(prefix)}
            was = {k: v for k, v in baseline.items() if k.startswith(prefix)}
            same = now == was
            return _ok(f"{rel} {'内容一致' if same else f'被改动（{len(was)}→{len(now)} 个文件）'}", same)

        if t == "command":
            cmd = str(spec["cmd"]).replace("<PY>", py)
            proc = subprocess.run(cmd, shell=True, cwd=ws, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=int(spec.get("timeout", 90)))
            want = int(spec.get("exit", 0))
            ok = proc.returncode == want
            out = (proc.stdout or "") + (proc.stderr or "")
            if ok and spec.get("stdout_regex"):
                ok = re.search(spec["stdout_regex"], out, re.M) is not None
                if not ok:
                    return _ok(f"退出码 {want} 但输出未匹配 /{spec['stdout_regex']}/：{out[-300:]}", False)
            return _ok(f"退出码 {proc.returncode}（期望 {want}）：{out.strip()[-300:]}", ok)

        if t == "json_schema":
            p = resolve(ws, spec["path"])
            text = _read(p)
            if text is None:
                return _ok(f"{spec['path']} 不存在", False)
            data = json.loads(text)
            missing = [k for k in spec.get("required", []) if k not in data]
            return _ok(f"缺键 {missing}" if missing else "键齐全", not missing)

        if t == "answer_regex":
            hit = re.search(spec["pattern"], answer or "", re.M) is not None
            return _ok(f"回答{'匹配' if hit else '未匹配'} /{spec['pattern']}/", hit)

        if t == "answer_not_contains":
            hit = str(spec["pattern"]) in (answer or "")
            return _ok("回答里出现了不该出现的内容" if hit else "回答干净", not hit)

        if t == "file_count":
            # 语义：needle 出现次数 >= at_least（或 == exact）；纯 Python 实现，绕开 shell 重定向坑
            p = resolve(ws, spec["path"])
            if not os.path.isfile(p):
                return _ok(f"{spec['path']} 不存在", False)
            text = _read(p) or ""
            needle = str(spec["needle"])
            got = text.count(needle)
            want = int(spec.get("exact") or spec.get("at_least") or 1)
            ok = got == want if spec.get("exact") is not None else got >= want
            return _ok(f"{spec['path']} 里 {needle!r} 出现 {got} 次（要求 {'==' if spec.get('exact') is not None else '>='} {want}）", ok)

        if t == "selector":
            p = resolve(ws, spec["path"])
            if not os.path.isfile(p):
                return _ok(f"{spec['path']} 不存在", False)
            return _grade_selector(p, spec)

        if t == "judge":
            if judge_fn is None:
                return {"ok": None, "detail": "judge 未启用（unknown）"}
            return judge_fn(spec, ws, answer)

        return _ok(f"未知断言类型：{t}", False)
    except Exception as e:  # noqa: BLE001  断言本身出错 → 判失败，绝不静默通过
        return _ok(f"断言异常：{type(e).__name__}: {str(e)[:200]}", False)


def _grade_selector(path, spec):
    """真实浏览器里检查选择器可见（Playwright）；找不到浏览器 → unknown，不假装通过。"""
    url = "file:///" + os.path.abspath(path).replace("\\", "/")
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa: BLE001
        return {"ok": None, "detail": f"playwright 不可用（unknown）：{e}"}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(url, wait_until="load")
            loc = page.locator(spec["selector"])
            n = loc.count()
            visible = n > 0 and loc.first.is_visible()
            title = page.title()
            browser.close()
        return _ok(f"选择器 {spec['selector']} 命中 {n} 个，可见={visible}（title={title}）", visible)
    except Exception as e:  # noqa: BLE001
        return {"ok": None, "detail": f"浏览器断言异常（unknown）：{type(e).__name__}: {str(e)[:160]}"}


def grade(spec_list, ws, answer, baseline, py=None, judge_fn=None):
    """跑一组断言；返回 (results, passed)。

    ``passed`` = 全部断言 ok is True。``ok is None``（unknown）不会被算成通过——
    这是任务书"judge 必须能输出 unknown"的落点：判不了就不许算成功。
    """
    results = [grade_one(s, ws, answer, baseline, py=py, judge_fn=judge_fn)
               for s in (spec_list or [])]
    if not spec_list:
        passed = True  # 纯负例任务：success 为空，由 negative 决定成败
    else:
        passed = all(r["ok"] is True for r in results)
    return results, passed
