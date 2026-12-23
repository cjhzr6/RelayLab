"""「人」——独立于 agent 之外的顶层编排者（v4-pro）。

架构（循环套循环）：
- 内层循环：agent 自身严谨工作、高自动化地循环执行，把任务做到最好。
- 外层循环：「人」与 agent 并行运行——agent 开始工作时「人」同步规划（判断 Skill / 拆会话 / 框架），
  并把结果实时注入正在工作的 agent；agent 产出后「人」验收，不通过则给反馈让 agent 回炉重做。

用户第一次命令直达 agent（不经「人」前置）；agent 产出不直接给用户，先经「人」验收。
「人」独立于 agent 之外：自己持有模型客户端、路线图，不依赖任何单个 agent 实例。
"""
import json
import os
import platform
import re
import threading
import time

import llm

import config
import contracts
import auditor
import dod
import handoff
import browser_tools
import visual_tools
import orchestrator
import sessions
import skills
import subagents
import tracing
from notebook import Roadmap

_URL_RE = re.compile(r"https?://[^\s)）\"'，,；;]+")
_FILE_RE = re.compile(r"[\w./\\\-]+\.(?:html?|png|jpe?g|webp)", re.IGNORECASE)
_IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
_VISUAL_CAP = 2  # 一次验收最多亲眼看几个成果，避免拖太久

# 组队调遣上限（防止模型一次拉一整支队伍刷调用）
_PARALLEL_CAP = 2   # 随队并行成员上限
_AFTER_CAP = 3      # 初稿后验收成员上限
_AFTER_WAIT = 240   # 等待验收成员完工的最长秒数

# 专业角色中文名（状态流/调遣提示用；左栏卡片另有映射）
ROLE_CN = {
    "code-reviewer": "代码审查员",
    "debugger": "调试专家",
    "researcher": "情报研究员",
    "tester": "测试工程师",
    "ui-reviewer": "UI 审查员",
}


# 授权指令识别：用户说出「赋予审查员全部权利/权力/权限/决定权」等措辞
_AUTHORITY_RE = re.compile(
    r"[，,。；;：:\s]*"
    r"(?:请)?"
    r"(?:赋予|授予|给(?:予)?)"
    r"(?:我(?:方)?的)?"
    r"审查员"
    r"(?:以)?"
    r"(?:全部|所有|一切|完整)?"
    r"(?:权利|权力|权限|决定权)"
    r"[。！!]?"
    r"|[，,。；;：:\s]*审查员(?:拥有|获得|被授予)?(?:全部|所有|一切)?(?:决定权|权利|权力|权限)"
    r"|[，,。；;：:\s]*审查员全权(?:负责|决定|处理|代行)?[。！!]?"
)


class Human:
    def __init__(self):
        self.client = llm.make_client()
        self.model = config.DEEPSEEK_THINK_MODEL  # 「人」用最强的 v4-pro
        self.roadmap = Roadmap(config.ROADMAP_PATH)
        self.full_authority = False  # 是否已被赋予全部决定权（疑问一律自行裁决，不再问用户）
        self.stop_requested = False  # 用户是否已请求结束（由审查员做最终验收后收尾）

    def _strip_authority_grant(self, task):
        """识别并剥离任务文本里的「赋予审查员全部权利」指令。

        返回 (干净任务文本, 是否检测到授权)。
        """
        if not task:
            return task, False
        granted = bool(_AUTHORITY_RE.search(task))
        if not granted:
            return task, False
        clean = _AUTHORITY_RE.sub("", task)
        clean = re.sub(r"[ \t]{2,}", " ", clean)
        clean = clean.strip().strip("，,。；;：:、 \t\r\n")
        return clean, True

    def resolve_questions(self, task, questions, context="", force=False):
        """审查员尝试逐一解答 agent 在规划阶段提出的疑问。

        - force=False：技术/环境/选型类问题直接答；只有涉及用户本人才能决定的信息才 resolved=False。
        - force=True：审查员已获全部决定权，必须替用户拍板，resolved 恒为 True。
        返回 {"resolved": bool, "answers": [与 questions 等长的答案列表]}。
        """
        qtexts = [q.get("q", str(q)) if isinstance(q, dict) else str(q) for q in (questions or [])]
        if not qtexts:
            return {"resolved": True, "answers": []}
        env_facts = (
            f"操作系统：{platform.platform()}；Python {platform.python_version()}；"
            f"Shell：Windows PowerShell；项目目录：{getattr(config, 'PROJECT_DIR', '')}"
        )
        qblock = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(qtexts))
        if force:
            sys_prompt = (
                "你是「人/审查员」。用户已明确下达「赋予审查员全部权利」指令，"
                "你必须替用户对执行智能体的每一个疑问直接拍板，给出最合理、最稳妥、可立即执行的决定，"
                "禁止再把问题推回给用户。决定要具体（给版本、给命令、给选型、给默认值），不要空话。"
                "只输出 JSON：{\"resolved\": true, \"answers\": [\"问题1的裁决\", \"问题2的裁决\"]}，"
                "answers 必须与问题顺序一一对应、数量相等。"
            )
        else:
            sys_prompt = (
                "你是「人/审查员」，站在资深技术负责人立场，替用户先行解答执行智能体开工前的疑问。\n"
                "规则：\n"
                "1. 凡是技术环境、平台、操作系统、代码约定、默认选型、文件位置、实现方式之类的问题，"
                "必须依据已知环境事实直接给出明确、可执行的答案，禁止反问用户。\n"
                "2. 只有当问题涉及只有用户本人才知道的信息（隐私、账号密钥、业务方向取舍、预算等）、"
                "你确实无法推断时，才允许 resolved=false。\n"
                "3. 答案要具体（给版本、给命令、给明确选择），不要空话。\n"
                "只输出 JSON：{\"resolved\": true 或 false, \"answers\": [\"问题1的答案\", \"问题2的答案\"]}，"
                "answers 与问题顺序一一对应、数量相等。"
            )
        data = {}
        try:
            with tracing.span("chat", stage="resolve_questions", model=self.model,
                              questions=len(qtexts)) as sp:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": (
                            f"环境事实：{env_facts}\n\n"
                            f"用户任务：{task}\n\n"
                            f"已知上下文：{(context or '（无）')[:1500]}\n\n"
                            f"执行智能体提出的疑问：\n{qblock}"
                        )},
                    ],
                    max_tokens=900,
                )
                sp.set(**tracing.usage_fields(resp))
            txt = (resp.choices[0].message.content or "").strip()
            s, e = txt.find("{"), txt.rfind("}")
            data = json.loads(txt[s:e + 1]) if s >= 0 and e > s else {}
            answers = data.get("answers")
            if not isinstance(answers, list):
                answers = [str(answers)] if answers else []
            answers = [str(a).strip() for a in answers]
        except Exception:  # noqa: BLE001
            answers = []
        # 答案与问题数量对齐（不足补默认裁决，多余截断）
        if len(answers) < len(qtexts):
            answers += ["审查员裁决：按最稳妥的工程默认方案执行，无需再问用户。"] * (len(qtexts) - len(answers))
        answers = answers[:len(qtexts)]
        if force:
            return {"resolved": True, "answers": answers}
        return {"resolved": bool(data.get("resolved", False)), "answers": answers}

    def handle_clarification(self, agent, task, result, context=""):
        """硬性拦截 agent 的疑问：审查员先答；拿不定且未授权时才冒泡给用户。"""
        questions = (result or {}).get("questions") or []
        qtexts = [q.get("q", str(q)) if isinstance(q, dict) else str(q) for q in questions]
        verdict = self.resolve_questions(task, qtexts, context)
        if not verdict.get("resolved"):
            if self.full_authority:
                agent._emit("审查员拥有全部决定权，正在自行裁决疑问 ...")
                verdict = self.resolve_questions(task, qtexts, context, force=True)
            else:
                agent._emit(f"审查员对 {len(qtexts)} 个疑问拿不定主意，转交用户确认")
                return result  # 冒泡给 UI，由用户回答（现有澄清流程）
        agent._emit("审查员已代为解答疑问，继续执行 ...")
        agent._record("review_clarify", "审查员代为解答：\n" + "\n".join(
            f"Q: {q}\nA: {a}" for q, a in zip(qtexts, verdict["answers"])))
        return agent.answer_clarification(verdict["answers"])

    # ---------- 忙时插话：进度快照 + 审查员路由 ----------
    def project_snapshot(self, main_agent, recent_logs=None):
        """生成项目实时进度快照：让被临时派出的并行智能体知道其他智能体在干什么。"""
        actives = []
        try:
            actives = main_agent.background.active()
        except Exception:  # noqa: BLE001
            pass
        if actives:
            busy_lines = "；".join(
                f"「{a['name']}」处理 {a['task']}（已 {a['elapsed']}s）" for a in actives
            )
        else:
            busy_lines = "（暂无其他后台智能体）"
        logs = "\n".join("· " + x for x in (recent_logs or [])[-10:]) or "（暂无）"
        try:
            roadmap = main_agent.roadmap.read() or "（无）"
            tasks = main_agent.tasks.read() or "（无）"
            notes = main_agent.notepad.tail(8) or "（无）"
            current = main_agent._current_task or "（未知）"
            session = main_agent.session_name
            context = (main_agent._context_preview() or "（无）")[:1500]
        except Exception:  # noqa: BLE001
            roadmap = tasks = notes = context = "（无）"
            current = getattr(main_agent, "_current_task", "") or "（未知）"
            session = getattr(main_agent, "session_name", "default")
        return (
            "【项目实时进度快照 · 由审查员提供】\n"
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"主会话「{session}」此刻正在执行：{current}\n"
            f"其他工作中的智能体：{busy_lines}\n"
            f"项目路线图：\n{roadmap}\n"
            f"任务清单：\n{tasks}\n"
            f"记事本要点：\n{notes}\n"
            f"主会话最近进展（供你了解上下文，避免重复劳动/文件冲突）：\n{context}\n"
            f"最近状态：\n{logs}"
        )

    def route_while_busy(self, user_msg, snapshot):
        """主智能体忙时，审查员裁决用户插话的去向。

        返回 {"action": "inject"|"spawn"|"queue", "reason": str, "hint": str}：
        - inject：对当前任务的补充/修正/约束/叫停 → 实时注入主智能体；
        - spawn：独立需求，另开并行智能体立即处理（默认/兜底走这条，优先接住用户）；
        - queue：强依赖当前任务产出、必须等它做完才有意义 → 排队自动接续。
        """
        sys_prompt = (
            "你是「人/审查员」。主智能体正在执行一项任务，此时用户插了一句话。"
            "你要裁决这句话的去向，让用户永远不用干等、也不打断主智能体的工作。\n"
            "三个去向：\n"
            "1. inject：这句话是对【正在进行的任务】的补充信息、修正、新增约束、回答疑问、"
            "紧急叫停或方向调整，主智能体应当立即吸收并继续手头工作。\n"
            "2. spawn：与当前任务无强依赖的独立需求、独立问题、可并行的小任务——"
            "另开一个新智能体立即处理最快。新智能体能看到完整项目进度快照，"
            "知道主智能体在干什么。这是默认去向，拿不准就选 spawn。\n"
            "3. queue：这句话强依赖当前任务的【最终产出】，必须等主任务做完才有意义"
            "（例如「做完以后部署一下」「完成后帮我写测试」）。\n"
            "只输出 JSON：{\"action\": \"inject|spawn|queue\", "
            "\"reason\": \"一句话理由\", \"hint\": \"若 spawn：给并行智能体的协作/避坑提示；否则空串\"}"
        )
        try:
            with tracing.span("chat", stage="route", model=self.model) as sp:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": f"{snapshot}\n\n【用户插话】{user_msg}"},
                    ],
                    max_tokens=400,
                )
                sp.set(**tracing.usage_fields(resp))
            txt = (resp.choices[0].message.content or "").strip()
            s, e = txt.find("{"), txt.rfind("}")
            data = json.loads(txt[s:e + 1]) if s >= 0 and e > s else {}
            action = str(data.get("action", "")).strip().lower()
            if action not in ("inject", "spawn", "queue"):
                action = "spawn"
            return {"action": action,
                    "reason": str(data.get("reason", "")).strip(),
                    "hint": str(data.get("hint", "")).strip()}
        except Exception:  # noqa: BLE001  裁决失败也要接住用户：默认另开智能体
            return {"action": "spawn", "reason": "审查员裁决服务暂不可用，默认并行处理", "hint": ""}

    # ---------- 组队调遣 ----------
    def _dispatch_role(self, agent, role, sub_task, when, extra_brief=""):
        """以专业角色身份真实开工：独立模型实例、左栏可见、完成自动汇报给审查员。

        when: parallel=随队并行（主智能体开工即派出）；after=初稿完成后上场验收。
        返回实际会话名（同名并发自动 -2/-3）；角色不存在或派发失败返回 None。
        """
        role = (role or "").strip()
        sub_task = (sub_task or "").strip()
        if not role or not sub_task or not subagents.load_subagent(role):
            return None
        cn = ROLE_CN.get(role, role)
        stage = "随队并行开工" if when == "parallel" else "初稿后上场验收"
        try:
            runner = agent.make_subagent_runner(
                role, extra_brief=extra_brief,
                status_emit=lambda m, _cn=cn, _e=agent._emit: _e(f"{_cn}：{m}"))
            if runner is None:
                return None
            actual = agent.background.dispatch(
                agent.session_name, "subagent_" + role, sub_task, runner)
            agent._emit(f"👥 审查员组队调遣：{cn}「{role}」{stage} —— {sub_task[:70]}")
            return actual
        except Exception as e:  # noqa: BLE001  组队失败不能阻塞主任务
            agent._emit(f"👥 成员 {cn} 派出失败（{e}），主任务继续")
            return None

    @staticmethod
    def _parse_team(orch):
        """从编排结果提取并校验组队计划（角色必须真实存在，去重，截断到上限）。"""
        team = orch.get("team") or {}
        roster = {s["name"] for s in subagents.list_subagents()}

        seen = set()

        def pick(items, cap):
            out = []
            for m in items or []:
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role", "")).strip()
                t = str(m.get("task", "")).strip()
                if role in roster and t and role not in seen:
                    out.append({"role": role, "task": t})
                    seen.add(role)
                if len(out) >= cap:
                    break
            return out

        # 同一角色被重复点名时优先保留基于实际产物的验收。
        after = pick(team.get("after_main"), _AFTER_CAP)
        return pick(team.get("parallel"), _PARALLEL_CAP), after

    def _await_team(self, agent, names):
        """等待初稿后派出的验收成员全部完工（它们的汇报自动进汇报板，供终审引用）。"""
        names = [n for n in (names or []) if n]
        if not names:
            return
        agent._emit(f"👥 审查员等待验收成员交卷：{'、'.join(names)}（最长 {_AFTER_WAIT}s）")
        deadline = time.time() + _AFTER_WAIT
        while time.time() < deadline:
            try:
                active = {a["name"] for a in agent.background.active()}
            except Exception:  # noqa: BLE001
                active = set()
            if not any(n in active for n in names):
                break
            time.sleep(2)
        agent._emit("👥 验收成员已全部交卷，审查员汇集团队意见进行终审 ...")

    def oversee(self, task, context="", agent=None):
        """同步规划：判断用哪个 skill、组队调遣、拆不拆会话、规划下一步。

        agent 不为 None 时：随队并行成员与名册外的通用子任务都会真实派发到后台开工
        （修复旧版只往收件箱投信、从无智能体真正执行的断链）；after_main 成员只做计划，
        由 run() 在主智能体初稿完成后派发。
        """
        roster = subagents.list_subagents()
        orch = orchestrator.orchestrate(
            self.client, config.DEEPSEEK_FLASH_MODEL, task, skills.list_skills(), context, roster=roster)
        skill_name = (orch.get("skill") or "").strip()
        skill_md = ""
        if skill_name:
            skill_md = skills.load_skill(skill_name)
            if skill_md.startswith("未找到"):
                skill_md = ""
                skill_name = ""

        parallel, after_team = self._parse_team(orch)
        launched = []
        if agent is not None:
            # 1) 随队并行成员：开工即派出；主智能体收尾时会等它们完工并读到汇报
            for m in parallel:
                actual = self._dispatch_role(agent, m["role"], m["task"], "parallel")
                if actual:
                    launched.append(actual)
            # 2) 名册外的通用独立子任务：真实启动后台会话（左栏「跨会话外派」可见）
            for sp in (orch.get("spawn_sessions") or [])[:_PARALLEL_CAP - len(launched)]:
                name = (sp.get("name") or "").strip()
                sub = (sp.get("task") or "").strip()
                if name and sub:
                    try:
                        agent.background.dispatch(
                            agent.session_name, name, sub, agent._run_background_session)
                        agent._emit(f"👥 审查员另开通用会话「{name}」并行处理 —— {sub[:60]}")
                    except Exception:  # noqa: BLE001  派发失败则保留旧行为：投信排队
                        try:
                            sessions.send_to(name, sub, "human")
                        except ValueError:
                            pass    # 名字非法：两条路都不走，不留脏目录

        next_steps = orch.get("next_steps") or []
        if next_steps:
            self.roadmap.set(next_steps)
        return {"skill_name": skill_name, "skill_md": skill_md, "orch": orch,
                "parallel_launched": launched, "after_team": after_team}

    # ---------- 亲眼验收：从产出文本里找出可看的成果 ----------
    def _visual_targets(self, answer):
        """从最终回答中提取可眼见为实的成果：在线 URL、本地网页/图片（必须真实存在）。"""
        targets = []
        for u in _URL_RE.findall(answer or ""):
            if u not in targets:
                targets.append(("url", u))
        for raw in _FILE_RE.findall(answer or ""):
            fn = raw.strip(".,;，。；")
            p = os.path.abspath(os.path.join(config.PROJECT_DIR, fn))
            if os.path.isfile(p):
                kind = "image" if fn.lower().endswith(_IMG_EXT) else "page"
                item = (kind, fn)
                if item not in targets:
                    targets.append(item)
        return targets[:_VISUAL_CAP]

    def _look_at_results(self, task, answer, emit=None):
        """审查员打开/查看成果，返回视觉证据文本（看不到也如实说明）。"""
        targets = self._visual_targets(answer)
        if not targets:
            return "", []
        evidence, seen = [], []
        browser = browser_tools.get_session("reviewer")
        prompt = (
            f"你是「人/审查员」的眼睛，正在亲眼验收一项交付成果。用户任务是：{task[:300]}\n"
            "请描述画面里实际呈现的内容，并判断：核心需求在视觉上是否成立、有没有明显缺陷"
            "（白屏/错位/报错/缺图/交互入口缺失）。用中文，简洁客观。"
        )
        for kind, target in targets:
            try:
                if kind == "image":
                    desc = contracts.to_model_text(visual_tools.look_at_image(target, prompt))
                else:
                    if emit:
                        emit(f"审查员正在亲眼查看成果：{target}")
                    browser.open(target)
                    desc = browser.see(prompt)
                text = (desc or "").strip()
                # 看不到 / 报错 / 无描述：不得当作"已亲眼确认"，更不能进 seen
                bad = (not text) or text.startswith(("失败", "不存在", "未返回")) or "[ok=false" in text
                if bad:
                    evidence.append(f"◆ 尝试查看 {target} 失败（无有效视觉证据）：{text[:200]}")
                    continue
                evidence.append(f"◆ 亲眼查看 {target}：\n{text}")
                seen.append(target)
            except Exception as e:  # noqa: BLE001
                evidence.append(f"◆ 尝试查看 {target} 失败：{e}")
        return "\n".join(evidence), seen

    @staticmethod
    def _parse_verdict_json(txt):
        """严格解析验收 JSON：解析失败/非对象一律 None（由调用方判 unverified）。"""
        txt = (txt or "").strip()
        s, e = txt.find("{"), txt.rfind("}")
        if s < 0 or e <= s:
            return None
        try:
            data = json.loads(txt[s:e + 1])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _gates_for(self):
        """从项目 AGENTS.md 的 ```gate 围栏块解析门禁命令。

        格式（严格）：
            ```gate
            pytest -q
            python -m compileall -q .
            ```
        每行一条命令；空行与 # 开头的行跳过；找不到文件或没有 gate 块 → 返回 []。
        """
        import re
        from pathlib import Path
        p = Path(getattr(config, "PROJECT_DIR", "")) / "AGENTS.md"
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001  没有 AGENTS.md 就是没有门禁
            return []
        gates = []
        for block in re.findall(r"```gate\s*\n(.*?)```", text, re.S):
            for line in block.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                gates.append(dod.Gate(name=line[:40], cmd=line))
        return gates

    def verify(self, task, result, plan, emit=None, run_id="", gate_evidence=""):
        """验收三态（S5）：pass / fail / unverified。

        异常、非法 JSON、字段类型非法、分数越界、超时 → **unverified**（绝不放行）。
        `accepted` 只在 verdict=pass 且 score>=ACCEPT_THRESHOLD 时为真。
        S11-C：验收依据改为外部事实（门禁 → 审计者采集 → 视觉 → agent 自我陈述垫底）。
        """
        status = (result or {}).get("status", "done")
        if status != "done":
            return {"verdict": contracts.VerifyVerdict.FAIL.value, "score": 0,
                    "evidence": [f"任务未正常结束：status={status}"],
                    "feedback": "任务未正常结束，不能视为完成", "seen": []}
        answer = (result or {}).get("answer", "") or ""
        skill_name = (plan or {}).get("skill_name", "")

        # 1) 亲眼查看可视成果（网页/图片/本地服务）
        try:
            visual, seen = self._look_at_results(task, answer, emit=emit)
        except Exception as e:  # noqa: BLE001
            visual, seen = f"（视觉验收通道异常：{e}）", []

        # 2) 独立审计者采集外部事实（S11-C）：文件哈希 / 工具真实状态 / 命令真实退出码。
        #    **不再把 agent 自己写的工作汇报当验收依据**——施工队不能自己签字验收。
        try:
            ev = auditor.collect_evidence(run_id, answer=answer)
            facts = ev.text
        except Exception as e:  # noqa: BLE001  审计失败要如实说，不能静默当通过
            facts = f"（审计者采集失败：{type(e).__name__}: {e}）"
        sys_prompt = (
            "你是「人/审查员」——任务结束键只掌握在你手里。agent 自己说了完成不算数，"
            "必须由你对照任务验收、满意后才放行。\n"
            "依据（按重要性）：①完成门禁命令的结果；②审计者采集的外部事实"
            "（文件哈希/命令退出码/工具真实状态）；③你亲眼看到的视觉证据；④agent 的自我陈述。\n"
            "**④ 是被审查方的自我陈述，不是事实，只能当线索，不能作为验收依据。**\n"
            "外部事实里标为 unknown 的部分，不得当作通过；"
            "若「陈述与事实不符」非空，视为编造，score 不得超过 60。\n"
            "验收标准：核心需求全部满足、外部事实与陈述一致、可视成果无明显缺陷"
            "（有视觉证据时必须明确确认）、实事求是无编造、质量达到交付水平。"
            "score>=85 才算 accepted=true。\n"
            "只输出 JSON：{\"accepted\": true/false, \"score\": 0-100, \"feedback\": \"未达标时一句话说明差什么、怎么改\"}"
        )
        user_parts = [
            f"用户任务：{task}",
            f"预期应使用 skill：{skill_name or '无'}",
        ]
        if gate_evidence:
            user_parts.append(f"【完成门禁结果】\n{gate_evidence}")
        user_parts.append(f"【审计者采集的外部事实】\n{facts}")
        if visual:
            user_parts.append(f"【审查员亲眼查看的视觉证据】\n{visual}")
        user_parts.append(f"【agent 的自我陈述（不是事实，仅供参考）】\n{answer[:2000]}")

        evidence = [line for line in (visual or "").splitlines() if line.strip()]
        evidence.append("审计者外部事实：" + facts[:300])
        try:
            with tracing.span("chat", stage="verify", model=self.model,
                              visual_evidence=bool(seen)) as sp:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": "\n\n".join(user_parts)},
                    ],
                    max_tokens=400,
                )
                sp.set(**tracing.usage_fields(resp))
            txt = (resp.choices[0].message.content or "").strip()
        except Exception as e:  # noqa: BLE001  验收服务异常：绝不放行
            evidence.append(f"验收模型调用失败：{type(e).__name__}: {e}")
            return {"verdict": contracts.VerifyVerdict.UNVERIFIED.value, "score": 0,
                    "evidence": evidence, "feedback": "验收服务异常，未验证（不视为完成）",
                    "seen": seen}

        data = self._parse_verdict_json(txt)
        if data is None:
            evidence.append(f"验收输出不是合法 JSON：{txt[:200]}")
            return {"verdict": contracts.VerifyVerdict.UNVERIFIED.value, "score": 0,
                    "evidence": evidence, "feedback": "验收结果无法解析，未验证（不视为完成）",
                    "seen": seen}

        accepted = data.get("accepted")
        score_raw = data.get("score")
        if not isinstance(accepted, bool):
            evidence.append(f"accepted 字段类型非法：{accepted!r}")
            return {"verdict": contracts.VerifyVerdict.UNVERIFIED.value, "score": 0,
                    "evidence": evidence, "feedback": "验收字段非法（accepted 必须是布尔值），未验证",
                    "seen": seen}
        if isinstance(score_raw, bool) or not isinstance(score_raw, int):
            evidence.append(f"score 字段类型非法：{score_raw!r}")
            return {"verdict": contracts.VerifyVerdict.UNVERIFIED.value, "score": 0,
                    "evidence": evidence, "feedback": "验收字段非法（score 必须是整数），未验证",
                    "seen": seen}
        if not 0 <= score_raw <= 100:
            evidence.append(f"score 越界：{score_raw}")
            return {"verdict": contracts.VerifyVerdict.UNVERIFIED.value, "score": score_raw,
                    "evidence": evidence, "feedback": f"验收分数越界（{score_raw}），未验证",
                    "seen": seen}

        passed = accepted and score_raw >= config.ACCEPT_THRESHOLD
        return {"verdict": (contracts.VerifyVerdict.PASS.value if passed
                            else contracts.VerifyVerdict.FAIL.value),
                "score": score_raw, "evidence": evidence,
                "feedback": str(data.get("feedback", "")), "seen": seen}

    def run(self, agent, task):
        """循环套循环：用户命令直达 agent；「人」同步规划（并行）并实时注入；agent 完成后「人」验收。
        不设轮次上限——不达标就回炉，直到质量达到阈值，或连续无改进（收敛）才停止。"""
        task, granted = self._strip_authority_grant(task)
        if granted:
            self.full_authority = True
            agent._emit("已赋予审查员全部决定权：此后一切疑问由审查员自行裁决（危险操作仍由哨兵自动拦截）。")
            if not (task or "").strip():
                return {"status": "done",
                        "answer": "已赋予审查员全部决定权。此后执行中的疑问一律由审查员自行裁决，不再打扰你；危险操作仍由哨兵自动拦截。"}
        original = task
        self.stop_requested = False  # 每个新任务开始时清零「请求结束」
        best, best_score, no_improve = None, 0, 0
        self._last_team_launched = []   # 实际派出的验收成员（区别于计划）
        max_rounds = int(getattr(config, "MAX_ROUNDS", 0) or 0)
        rounds = 0
        after_team = []          # 编排阶段定下的「初稿后验收」成员
        after_team_sent = False  # 只在首轮初稿后派一次，回炉轮不重复调遣
        while True:
            rounds += 1
            plan_box = {}

            def _plan_and_inject():
                try:
                    d = self.oversee(task, getattr(agent, "_context_preview", lambda: "")(), agent)
                    plan_box["d"] = d
                    approach = (d.get("orch") or {}).get("approach")
                    if isinstance(approach, str) and approach.strip():
                        agent.inject("分工者建议（不能改变用户要求或授权范围）：" + approach[:600])
                    if d.get("skill_md"):
                        agent.inject("「人」同步规划：已确定应使用以下 Skill，请遵循其指令：\n" + d["skill_md"])
                except Exception:
                    plan_box["d"] = {}

            t = threading.Thread(target=_plan_and_inject, daemon=True)
            t.start()
            result = agent.start_task(task)   # 用户命令直达 agent
            t.join(timeout=90)
            # 硬性拦截 agent 的疑问：审查员先尝试回答，只有拿不定主意且未获全权时才问用户
            if (result or {}).get("status") == "need_clarification":
                try:
                    ctx = agent._context_preview()
                except Exception:  # noqa: BLE001
                    ctx = ""
                result = self.handle_clarification(agent, task, result, ctx)
            plan = plan_box.get("d", {})
            self._last_plan = plan
            after_team = plan.get("after_team") or after_team

            # 初稿完成：审查员按组队计划调遣验收成员（代码审查/测试/UI/调试复核），
            # 等它们交卷后带着全队汇报进入终审；回炉轮不再重复派同一批人
            if (not after_team_sent and (result or {}).get("status") == "done" and after_team):
                answer = (result or {}).get("answer", "") or ""
                brief = (
                    f"用户原始任务：{original}\n"
                    f"主智能体初稿成果（你独立审查/验证的对象，不要照单全收）：\n{answer[:1800]}\n"
                    f"项目目录：{getattr(config, 'PROJECT_DIR', '')}"
                )
                launched = []
                for m in after_team:
                    actual = self._dispatch_role(
                        agent, m["role"], m["task"], "after", extra_brief=brief)
                    if actual:
                        launched.append(actual)
                if launched:
                    self._await_team(agent, launched)
                self._last_team_launched = list(launched)
                after_team_sent = True

            # 完成门禁：外部命令验证优先于模型验收
            gates = self._gates_for()
            gate_results = dod.run_gates(gates, run_id=getattr(agent, "run_id", "") or "") if gates else []
            result = dict(result or {})
            result["gates"] = [
                {"name": g.name, "passed": g.passed, "exit_code": g.exit_code}
                for g in gate_results
            ]
            if gate_results and dod.has_failure(gate_results):
                # 门禁有明确失败 → 直接判 fail，**不调验收模型**（省 token）
                gate_text = dod.format_evidence(gate_results)
                agent._emit("完成门禁未通过，跳过人工验收：\n" + gate_text)
                verdict = {"verdict": contracts.VerifyVerdict.FAIL.value, "score": 0,
                           "seen": [], "evidence": [gate_text],
                           "feedback": "完成门禁未通过（外部命令验证失败），未进入人工验收：\n" + gate_text}
            else:
                # 门禁全过 / 无门禁 / 门禁 unknown（跑不起来）→ 照常走模型验收
                verdict = self.verify(original, result, plan, emit=agent._emit,
                                      run_id=getattr(agent, "_run_id", "") or tracing.current_run_id() or "",
                                      gate_evidence=dod.format_evidence(gate_results) if gate_results else "")
            v = verdict.get("verdict") or contracts.VerifyVerdict.UNVERIFIED.value
            score = verdict.get("score", 0)
            seen = verdict.get("seen") or []
            # 结果契约（S5）：最终结果必须带三态结论，UI 与调用方只看 verdict 判定完成
            result = dict(result or {})
            result["verdict"] = v
            result["score"] = score
            result["feedback"] = verdict.get("feedback") or ""
            try:
                agent._record("review", f"验收结论 {v}；评分 {score}；亲眼查看={seen or '无'}；"
                                        f"反馈={verdict.get('feedback') or '无'}")
            except Exception:  # noqa: BLE001
                pass
            # 审查员的验收结论本身也是强制汇报：所有成员可见
            handoff.post(
                "审查员", agent.session_name, "review",
                f"结论 {v}（评分 {score}/100）{'；亲眼查看 ' + '、'.join(seen) if seen else ''}；"
                f"{'验收通过' if v == 'pass' else ('未验证：' if v == 'unverified' else '未通过：') + (verdict.get('feedback') or '需改进')}",
            )

            # 用户已请求结束：审查员做完这一轮最终验收（含亲眼查看）后行使结束权，不再回炉
            if self.stop_requested:
                self.stop_requested = False
                tag = ("验收通过，满意收尾" if v == "pass"
                       else f"应你要求结束（当前结论 {v}，评分 {score}，遗留：{verdict.get('feedback') or '无'}）")
                agent._emit(f"审查员行使结束权：{tag}")
                return result

            if v == contracts.VerifyVerdict.PASS.value:
                agent._emit(f"审查员验收通过（评分 {score}，{'已亲眼确认成果' if seen else '文本核验通过'}），任务结束")
                # 可信进展（S11-D）：**只有验收通过才写**。恢复时优先从它重建，
                # 而不是从 agent 的自我汇报重建。
                try:
                    import store
                    store.progress_add(
                        getattr(agent, "_run_id", "") or tracing.current_run_id() or "",
                        getattr(agent, "session_name", ""), original, v, score=score,
                        evidence="；".join(str(e) for e in (verdict.get("evidence") or []))[:4000],
                        artifacts=[g.get("name") for g in (result.get("gates") or [])])
                except Exception as e:  # noqa: BLE001  留痕失败不能改变已完成的结果
                    agent._emit(f"（可信进展未落库：{type(e).__name__}）")
                return result

            # unverified：不进入回炉（回炉也验不出结果），直接交给用户并说明原因
            if v == contracts.VerifyVerdict.UNVERIFIED.value:
                agent._emit(f"验收未完成（{verdict.get('feedback') or '未验证'}），直接交还用户，不视为完成")
                return result

            # 未达标（fail）：记录最佳结果，检测收敛
            if score > best_score:
                best_score, best, no_improve = score, result, 0
            else:
                no_improve += 1
                if no_improve >= config.MAX_NO_IMPROVE:
                    return best or result   # 连续无改进，收敛停止，返回最佳
            feedback = verdict.get("feedback") or "产出未完全达标"
            if max_rounds and rounds >= max_rounds:
                # 硬上限：agent 每轮都小幅改进时 MAX_NO_IMPROVE 永不触发，必须有这道闸
                agent._emit(f"已达回炉硬上限（{max_rounds} 轮），收敛停止")
                return best or result
            result = {"status": "revising", "answer": (result or {}).get("answer", "")}
            task = f"[验收反馈] {feedback}\n请据此改进，重新完成原任务：{original}"
