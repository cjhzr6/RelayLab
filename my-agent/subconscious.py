# -*- coding: utf-8 -*-
"""上下文外记忆系统：「潜意识」思考流水 + 「睡眠」记忆整理。

设计类比人类睡眠：
- 醒着时（agent 工作）：每一步思考——规划、多分支想法、汇合共识、灵感、踩坑、
  自检、最终结论、审查员裁决——都原样追加进潜意识流水文件（subconscious.jsonl）。
  这个文件不进入 agent 上下文，因此不影响它当下的决断。
- 入睡时（任务结束后空闲一段时间）：一个独立的 AI「睡眠整理器」读取流水：
    1. 遗忘：丢弃无意义的噪声（重复、临时调试、失败尝试、过期信息）；
    2. 做梦/概括：把一段工作压缩成「情节记忆」追加到 episodes.md；
    3. 沉淀：把跨任务有价值的东西（用户偏好、项目约定、教训、可复用方法）
       提炼为长期记忆 long_memory.json，并重新评估旧记忆是否已失效。
- 整理完的原始流水归档到 memory_archive/，做到「全量可追溯、上下文零负担」。
- agent 只能通过 search_memory 工具主动检索长期记忆与过往情节，系统不自动注入。
"""
import json
import os
import re
import threading
import time

import llm

import config
import contracts

# 单条思考写入流水时的长度上限（防巨量工具输出撑爆文件）
_MAX_RAW_CHARS = 3000
# 一次睡眠喂给整理器的流水总量上限（超出保留最新部分）
_MAX_BATCH_CHARS = 14000
# 长期记忆条数软上限（超出后按重要度/时效淘汰）
_LONG_MEMORY_CAP = 300


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return time.strftime("%Y-%m-%d")


def _short_id():
    return "lm" + str(int(time.time() * 1000))[-10:] + str(os.getpid() % 100)


class Subconscious:
    """思考流水：进程内所有 agent 实例共享，线程安全的 append-only JSONL。"""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._seq = 0
        try:
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass

    def record(self, kind, content, session="default", task=""):
        """记录一条思考事件。kind: plan/thought/merge/idea/pitfall/note/answer/..."""
        try:
            text = str(content or "").strip()
            if not text:
                return
            if len(text) > _MAX_RAW_CHARS:
                text = text[:_MAX_RAW_CHARS] + " …（已截断）"
            with self._lock:
                self._seq += 1
                event = {
                    "seq": self._seq,
                    "ts": _now(),
                    "session": session,
                    "task": str(task or "")[:200],
                    "kind": kind,
                    "content": text,
                }
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001  记忆系统任何故障都不得影响主任务
            pass

    def read_all(self):
        with self._lock:
            if not os.path.exists(self.path):
                return ""
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    return f.read()
            except OSError:
                return ""

    def consume_prefix(self, prefix_text):
        """整理成功后调用：从流水文件头部移除已处理的 prefix_text（新增内容保留）。"""
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    current = f.read()
                if current.startswith(prefix_text):
                    rest = current[len(prefix_text):]
                    with open(self.path, "w", encoding="utf-8") as f:
                        f.write(rest)
            except OSError:
                pass

    def count_lines(self):
        text = self.read_all()
        return len([ln for ln in text.splitlines() if ln.strip()])


class Sleeper:
    """「睡眠」整理器：空闲时用独立 AI 整理潜意识流水。

    - notify()：任务结束时调用，重置空闲计时器；
    - 守护线程在空闲 SLEEP_IDLE_SECS 秒且流水 >= SLEEP_MIN_EVENTS 条时自动入睡；
    - sleep_now()：立即整理（/sleep 命令用），返回整理报告。
    """

    def __init__(self, submind, client=None, model=None):
        self.submind = submind
        self.client = client or llm.make_client()
        self.model = model or config.DEEPSEEK_THINK_MODEL
        self.on_status = None  # 状态回调 fn(str)，由 UI 层注入
        self.sleeping = False  # 是否正在「睡眠整理」（供 UI 实时显示）
        self._cond = threading.Condition()
        self._dirty = False
        self._run_lock = threading.Lock()
        self.last_report = ""
        t = threading.Thread(target=self._watch, daemon=True, name="memory-sleeper")
        t.start()

    def _emit(self, msg):
        if self.on_status:
            try:
                self.on_status(msg)
            except Exception:  # noqa: BLE001
                pass

    # ---------- 触发 ----------
    def notify(self):
        with self._cond:
            self._dirty = True
            self._cond.notify_all()

    def sleep_now(self):
        """立即异步整理一次；返回是否真的开始。"""
        threading.Thread(target=self._consolidate_guarded, daemon=True).start()
        return self.submind.count_lines()

    def _watch(self):
        while True:
            with self._cond:
                self._cond.wait(timeout=max(5, config.SLEEP_IDLE_SECS))
                should = self._dirty
                self._dirty = False
            if not should:
                continue
            # 再给一个宽限期：若期间又有新事件进来，等下一轮（避免打断连续工作）
            time.sleep(3)
            if self.submind.count_lines() >= config.SLEEP_MIN_EVENTS:
                self._consolidate_guarded()

    # ---------- 长期记忆读写 ----------
    def _load_long(self):
        if os.path.exists(config.LONG_MEMORY_PATH):
            try:
                with open(config.LONG_MEMORY_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, OSError):
                pass
        return {}

    def _save_long(self, data):
        with open(config.LONG_MEMORY_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    # ---------- 主流程 ----------
    def _consolidate_guarded(self):
        if not self._run_lock.acquire(blocking=False):
            return  # 已经在睡眠中
        self.sleeping = True
        try:
            self._consolidate()
        except Exception as e:  # noqa: BLE001
            self._emit(f"睡眠整理出错（不影响工作）：{e}")
        finally:
            self.sleeping = False
            self._run_lock.release()

    def _consolidate(self):
        raw = self.submind.read_all()
        events = []
        for ln in raw.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                events.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
        if not events:
            return
        self._emit(f"睡眠中：正在整理 {len(events)} 条思考记录 …")

        # 控制输入总量（保留最新）
        total, picked = 0, []
        for ev in reversed(events):
            line = f"[{ev.get('ts','')}] {ev.get('kind','')}｜{ev.get('content','')}"
            total += len(line)
            picked.append(line)
            if total >= _MAX_BATCH_CHARS:
                break
        picked.reverse()
        stream_text = "\n".join(picked)

        long_mem = self._load_long()
        mem_index = [
            {"id": k, "category": v.get("category", ""),
             "importance": v.get("importance", 5),
             "content": str(v.get("content", ""))[:300],
             "ts": v.get("ts", "")}
            for k, v in list(long_mem.items())
        ]

        verdict = self._ask_ai(stream_text, mem_index)

        # 1) 遗忘 / 更新 / 沉淀 长期记忆
        forgotten = [str(x) for x in (verdict.get("long_term_forget") or []) if x in long_mem]
        for fid in forgotten:
            long_mem.pop(fid, None)
        updated = 0
        for item in verdict.get("long_term_update") or []:
            mid = str(item.get("id", "")).strip()
            if mid in long_mem:
                content = str(item.get("content", "")).strip()
                if content:
                    long_mem[mid]["content"] = content
                    long_mem[mid]["importance"] = self._imp(item.get("importance"))
                    long_mem[mid]["ts"] = _now()
                    updated += 1
        added = 0
        for item in verdict.get("long_term_add") or []:
            content = str(item.get("content", "")).strip()
            if not content:
                continue
            mid = str(item.get("id", "")).strip() or _short_id()
            base = mid
            n = 2
            while mid in long_mem:  # id 冲突时避让
                mid = f"{base}-{n}"
                n += 1
            long_mem[mid] = {
                "category": str(item.get("category", "fact"))[:20],
                "content": content,
                "importance": self._imp(item.get("importance")),
                "ts": _now(),
                "hits": 0,
            }
            added += 1

        # 软上限：AI 没删够时，按重要度低 + 时间旧淘汰
        capped = 0
        if len(long_mem) > _LONG_MEMORY_CAP:
            ordered = sorted(long_mem.items(),
                             key=lambda kv: (kv[1].get("importance", 5), kv[1].get("ts", "")))
            keep = ordered[len(long_mem) - _LONG_MEMORY_CAP:]
            long_mem = dict(keep)
            capped = 1
        self._save_long(long_mem)

        # 2) 情节记忆：压缩后的工作片段，按日期分节追加
        episodes = [str(x).strip() for x in (verdict.get("episodes") or []) if str(x).strip()]
        if episodes:
            self._append_episodes(episodes)

        # 3) 原始流水归档（全量保留、永不丢失），然后从活跃流水移除已处理前缀
        try:
            os.makedirs(config.MEMORY_ARCHIVE_DIR, exist_ok=True)
            arc = os.path.join(config.MEMORY_ARCHIVE_DIR, f"{_today()}.jsonl")
            with open(arc, "a", encoding="utf-8") as f:
                f.write(raw if raw.endswith("\n") else raw + "\n")
        except OSError:
            pass
        self.submind.consume_prefix(raw)

        forgotten_noise = int(verdict.get("forgotten_raw", 0))
        report = (f"睡眠完成：{len(events)} 条思考 → 遗忘噪声 {forgotten_noise} 条，"
                  f"概括情节 {len(episodes)} 段，沉淀长期记忆 +{added} / 更新 {updated} / "
                  f"清除失效 {len(forgotten)} 条" + ("（超容量自动淘汰）" if capped else ""))
        self.last_report = report
        self._emit(report)

    @staticmethod
    def _imp(v):
        try:
            return max(1, min(10, int(v)))
        except (TypeError, ValueError):
            return 5

    def _append_episodes(self, episodes):
        header = f"\n## {_today()}\n"
        body = "".join(f"- {e}\n" for e in episodes)
        try:
            existing = ""
            if os.path.exists(config.EPISODES_PATH):
                with open(config.EPISODES_PATH, "r", encoding="utf-8") as f:
                    existing = f.read()
            # 同一天追加到当日小节，避免重复写日期标题
            day_header = f"## {_today()}"
            if day_header in existing:
                idx = existing.rfind(day_header)
                head, tail = existing[:idx], existing[idx:]
                new_text = head + tail.rstrip() + "\n" + body
            else:
                new_text = existing.rstrip() + header + body
            # 控制文件体积，只保留最近约 18 万字符
            if len(new_text) > 180000:
                new_text = "# 情节记忆（早期内容已截断，全文见 memory_archive/）\n" + new_text[-170000:]
            with open(config.EPISODES_PATH, "w", encoding="utf-8") as f:
                f.write(new_text)
        except OSError:
            pass

    def _ask_ai(self, stream_text, mem_index):
        sys_prompt = (
            "你是智能体大脑的「睡眠记忆整理」机制，类似人类入睡后海马体整理白天的记忆。\n"
            "给你一批刚产生的原始思考流水，以及现有的长期记忆索引。请做三件事：\n"
            "1. 【遗忘】识别没有长期价值的噪声并忽略：重复内容、一次性的临时调试细节、"
            "失败且已被纠正的尝试、过期信息、无结论的碎念——不要为它们生成任何长期记忆；"
            "在 forgotten_raw 里给出你判定为噪声的条数。\n"
            "2. 【概括情节】把这段工作压缩成 1-5 条客观的情节摘要（每条一句话：做了什么、结果如何），"
            "像日记，不要包含实现噪音。\n"
            "3. 【沉淀长期记忆】只保留跨任务仍有价值的内容：用户的偏好与要求、项目约定、"
            "踩坑教训及解法、可复用的方法/命令/选型、关于项目本身的稳定事实。"
            "务必克制，一次性细节一律不入库。对已有长期记忆，可以 update（内容需要修正/补充时）"
            "或 long_term_forget（已失效、被推翻、再无意义时）。\n"
            "只输出 JSON：\n"
            '{"forgotten_raw": 数字, "episodes": ["..."], '
            '"long_term_add": [{"id": "英文短id", "category": "user_pref|project|lesson|fact|skill", '
            '"content": "一句话，自包含、可直接复用", "importance": 1到10}], '
            '"long_term_update": [{"id": "已有id", "content": "修正后的内容", "importance": 数字}], '
            '"long_term_forget": ["已有id"]}'
        )
        user_prompt = (
            f"【现有长期记忆索引】\n{json.dumps(mem_index, ensure_ascii=False) if mem_index else '（空）'}\n\n"
            f"【原始思考流水】\n{stream_text}"
        )
        data = {}
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=1800,
            )
            txt = (resp.choices[0].message.content or "").strip()
            s, e = txt.find("{"), txt.rfind("}")
            if s >= 0 and e > s:
                data = json.loads(txt[s:e + 1])
        except Exception:  # noqa: BLE001
            return {}
        return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------------- #
# 检索（供 agent 的 search_memory 工具使用）
# --------------------------------------------------------------------------- #
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


def _tokens(text):
    """英文按词、中文按相邻 bigram（单字太歧义不参与匹配），做轻量召回。"""
    text = str(text or "").lower()
    words = _TOKEN_RE.findall(text)
    han = [w for w in words if "一" <= w <= "鿿"]
    toks = [w for w in words if not ("一" <= w <= "鿿")]
    toks.extend(han[i] + han[i + 1] for i in range(len(han) - 1))
    return toks


def _recency_factor(ts):
    import math
    try:
        days = (time.time() - time.mktime(time.strptime(ts[:19], "%Y-%m-%d %H:%M:%S"))) / 86400
    except Exception:  # noqa: BLE001
        days = 30
    return max(0.35, math.exp(-days / 90))


def search_memory(query, k=6):
    """在上下文外的长期记忆 + 情节记忆里检索（不注入、只在 agent 主动调用时返回）。

    IDF 加权：常见 bigram 权重低，避免无关查询被常用字误命中；分数过低视为无结果。
    返回 contracts.ToolResult（S2 契约化）。
    """
    try:
        return contracts.success(_search_memory(query, k), side_effect="read")
    except Exception as e:  # noqa: BLE001  检索失败不能炸掉主循环
        return contracts.failure("search_error", f"记忆检索失败：{e}", retryable=True)


def _search_memory(query, k=6):
    import math
    q_toks = set(_tokens(query))
    if not q_toks:
        return "（检索词为空）"

    docs = []  # (权重修饰, 展示文本)
    if os.path.exists(config.LONG_MEMORY_PATH):
        try:
            with open(config.LONG_MEMORY_PATH, "r", encoding="utf-8") as f:
                long_mem = json.load(f)
        except (json.JSONDecodeError, OSError):
            long_mem = {}
        for v in long_mem.values():
            content = str(v.get("content", ""))
            boost = (0.5 + float(v.get("importance", 5)) / 10.0) * _recency_factor(v.get("ts", ""))
            docs.append((boost, f"[{v.get('category', 'fact')}|重要度{v.get('importance', 5)}] {content}",
                         content + " " + str(v.get("category", ""))))
    if os.path.exists(config.EPISODES_PATH):
        try:
            with open(config.EPISODES_PATH, "r", encoding="utf-8") as f:
                ep_text = f.read()
        except OSError:
            ep_text = ""
        cur_date = ""
        for line in ep_text.splitlines():
            if line.startswith("## "):
                cur_date = line[3:].strip()
                continue
            if line.startswith("- "):
                body = line[2:]
                docs.append((0.7, f"[情节 {cur_date}] {body}", body))

    if not docs:
        return "长期记忆中没有找到相关内容。"

    # 文档频率
    df = {}
    tok_sets = []
    for _, _, raw in docs:
        s = set(_tokens(raw))
        tok_sets.append(s)
        for t in s:
            df[t] = df.get(t, 0) + 1
    n = len(docs)

    scored = []
    for i, (boost, display, _) in enumerate(docs):
        hits = q_toks & tok_sets[i]
        if not hits:
            continue
        # IDF：语料里越普遍的词权重越低
        score = sum(math.log((n + 1) / (df[t] + 1)) + 0.25 for t in hits)
        score *= boost
        scored.append((score, display))

    if not scored or max(s for s, _ in scored) < 0.9:
        return "长期记忆中没有找到相关内容。"
    scored.sort(key=lambda x: x[0], reverse=True)
    lines = [f"{i}. {text}" for i, (_, text) in enumerate(scored[:k], 1)]
    return "【上下文外记忆 · 主动检索结果】\n" + "\n".join(lines)


# 进程级单例：主 agent 与后台子会话的全部思考都汇流到同一份潜意识
submind = Subconscious(config.SUBCONSCIOUS_PATH)
sleeper = Sleeper(submind)
