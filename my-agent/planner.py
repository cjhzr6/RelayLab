"""规划器：让模型产出结构化计划，并识别真正需要澄清的问题（高自主）。"""
import json

import tracing

PLAN_SYSTEM = """你是任务规划器。核心职责是「重写提示词」——把用户简短的要求扩充成一份完整、自包含、可直接执行的详细指令。输出严格 JSON（不要输出任何其他文字）：
{
  "goal": "一句话目标",
  "expanded_prompt": "把用户的要求重写、扩充成一份完整可执行的详细提示词：包含背景与目标、具体做法、约束条件、验收标准、边界与注意事项，让执行者只看这一份就能独立高质量完成，无需再追问",
  "steps": [{"id": 1, "description": "步骤说明", "tools": ["可能用到的工具"], "depends_on": [依赖的步骤 id], "dispatch": false, "dispatch_name": "仅 dispatch=true 时填：派给哪个子会话"}],
  "assumptions": ["你做的假设"],
  "questions": [{"q": "需要向开发者确认的问题", "why": "为什么必须问"}],
  "extensions": ["完成任务后可主动延伸/完善的方向"]
}

## 重写扩充原则
1. expanded_prompt 要补全用户没说但合理需要的部分（背景、细节、约束、验收标准、边界），让执行更精准。
2. 把任务想深想透，主动补全边界条件和错误处理。
3. dispatch=true 表示该步骤是「独立、可外派给其他会话并行完成」的子任务；只有真正独立（不依赖其他步骤、可单独验收）的步骤才设 true，并在 dispatch_name 给出会话名。

## 提问原则（极其严格，宁可不问）
只有「不问就会错、任务里没答案、又推不出合理默认值」时才放进 questions。
严禁问：工具/实现细节、个人偏好、有默认值的事、"要不要我顺便做 X"这类可自主决定的延伸。
能用一个「假设」解决的，一律用假设，绝不升级成问题。

## 高自主原则
1. 把任务想深想透，主动补全用户没说但合理需要的部分。
2. extensions 里列出完成核心要求后还能主动完善/延伸的点（补测试、加错误处理、写使用说明、延伸相似功能等）。
3. 尽量给用户超出预期的结果。"""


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


def make_plan(client, model, task, context=""):
    messages = [
        {"role": "system", "content": PLAN_SYSTEM},
        {"role": "user", "content": f"任务：{task}\n\n当前上下文：\n{context}"},
    ]
    resp = None
    with tracing.span("chat", stage="plan", model=model) as sp:
        resp = client.chat.completions.create(model=model, messages=messages)
        sp.set(**tracing.usage_fields(resp))
    return _extract_json(resp.choices[0].message.content)
