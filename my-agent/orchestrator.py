"""分工者只建议任务拆分与验收分工，总控负责授权和交付。"""
import json

import tracing


def _extract_json(text):
    text = text or ""
    s = text.find("{")
    e = text.rfind("}")
    if s == -1 or e == -1 or e <= s:
        return {}
    try:
        return json.loads(text[s:e + 1])
    except json.JSONDecodeError:
        return {}


ORCH_SYSTEM = """你是分工者。总控负责目标、预算和最终放行。你只提分工方案，不执行、不审批、不转授权。
主执行者默认负责实现。先列清主执行者的范围和可检查的交付标准，其他角色只接互不重复的子任务。
负责五件事：
1. 判断当前任务该用哪个 Skill（只有确实相关才选，不相关留空）；
2. 给出这件事该怎么做的一句话方向；
3. 只有明确需要独立证据或额外专业能力时才提议增加成员；
4. 判断是否要把任务拆给其他通用会话并行做（多智能体协作，创建会话是你的职责）；
5. 给出「完成后接下来该做什么」，防止任务结束后迷失方向（无头苍蝇）。

输出严格 JSON：
{
  "skill": "适用的 skill 名，或空字符串",
  "skill_reason": "为什么用/不用这个 skill",
  "approach": "主执行者范围和可验证的完成条件",
  "team": {
    "parallel": [{"role": "角色名", "task": "派给它的具体任务"}],
    "after_main": [{"role": "角色名", "task": "初稿完成后它要审查/验证的具体内容"}]
  },
  "spawn_sessions": [{"name": "子会话名", "task": "派给它的具体任务"}],
  "next_steps": ["完成后接下来该做什么，1-3 条，具体可执行"]
}

【组队规则】简单工作默认三个列表都为空，已有本地测试充分时不重复派检查者。
- parallel = 与主智能体同时开工的成员（它们的产出会在主任务收尾前送进主会话）：
  需要外部资料/事实核查/技术选型对比时，派 researcher 先把情报带回来。
- after_main = 主智能体拿出初稿后自动上场的验收成员（它们独立工作并向审查员汇报，审查员带着全队意见终审）：
  · 代码改动有风险时派 code-reviewer 独立审查，缺少验收用例时派 tester 补测试，不得放宽标准；
  · 网页/界面/可视化/前端成果 → 派 ui-reviewer 用真实浏览器亲眼验收；
  · 修 bug/排错类任务 → 派 debugger 独立复核根因与修复彻底性，必要时加 tester 回归；
  · 纯调研/问答/小改动可少派或不派，不要为凑人数派无关的人。
- 每个成员的 task 必须是一句具体、自包含、可直接执行的指令（含要看的文件/范围/验收重点），不要写「协助主智能体」这种空话。
- parallel 最多 2 名、after_main 最多 3 名；同一角色不要重复派出。

【可用专业角色名册】（role 只能从这里挑）：
{roster}

spawn_sessions 仅用于名册之外、需要自定义会话名的独立子任务；能用名册角色完成的一律走 team。

可用 Skills（名称+说明）：
{skills}"""


def planner_prompt(skills_list="", roster=None):
    """Share the same role contract with the CLI and desktop host."""
    roster_text = "（无可用专业角色）"
    if roster:
        roster_text = "\n".join(f"- {r.get('name', '')}：{r.get('description', '')}" for r in roster)
    return (ORCH_SYSTEM
                  .replace("{roster}", roster_text)
                  .replace("{skills}", skills_list or "（无）"))


def orchestrate(client, model, task, skills_list, context="", roster=None):
    """Ask the planner for proposals only."""
    sys_prompt = planner_prompt(skills_list, roster)
    resp = None
    with tracing.span("chat", stage="orchestrate", model=model) as sp:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"任务：{task}\n\n项目上下文：\n{context}"},
            ],
        )
        sp.set(**tracing.usage_fields(resp))
    return _extract_json(resp.choices[0].message.content)
