# S14 · 从 Codex 派出一个可验收的子任务

当前有两条入口，复用分工提示和专业角色定义。Codex 会话可以直接派单，桌面端仍由 Human 主持。两者没有互相递归调用。桌面端没有接管 GPT 会员。

| 职责 | Codex 入口 | 原桌面入口 |
|---|---|---|
| 总控 | 当前 Codex 会话决定目标、验收标准、对外材料和合入 | Human.run 组织运行，Human.verify 保留终审 |
| 分工者 | 小任务由总控直接划定范围，复杂时可单独请求 planner 提方案 | Human.oversee 调用 orchestrator，使用配置中的 Flash 模型，给主执行者建议 |
| 执行者 | worker 交回候选文本，总控审查后再改文件 | 原主智能体及后台子任务 |
| 检查者 | 本地测试优先，按需单派 tester、code-reviewer 或 debugger | 原有专业角色、dod 门禁和审计 |

角色代表职责。简单工作无需额外建立会话。分工建议不能改变授权，执行者和检查者均不能自行放行。桌面端同一批组队重复提名时优先保留初稿后检查，专业成员与通用会话共用两个并行名额。桌面端仍会并行请求规划，子任务工具权限沿用原审批流程，角色说明本身不具有沙箱隔离效果。

## 运行

在 my-agent 目录使用项目虚拟环境，派单时由宿主进程提供 SUFE_API_KEY。每次只传可外发的简短需求。以下第一条会调用校内接口一次，其余离线。

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
'为按日期合并订单设计三个缺失值边界用例，只返回输入和预期。' | & ../c/.venv/Scripts/python.exe -B -m optimizer.delegate dates-01 --role tester
Get-Content .delegations/dates-01/candidate.txt -Encoding utf8
& ../c/.venv/Scripts/python.exe -B -m optimizer.delegate --summary
& ../c/.venv/Scripts/python.exe -B -m pytest -q tests/test_delegate.py
```

默认 worker 使用校内 deepseek-v4-flash。每个 ID 至多发送一次，不自动重试或切换付费端点。输出最多 2048 token。除任务材料外，指定专业角色会附带对应本地角色提示，planner 附带筛选后的角色描述。不会自动附上仓库源码、聊天或配置。若定制过角色文件，外发前检查其中是否包含私有内容。

本地 .delegations 下的 receipt.json 保存摘要与用量，candidate.txt 只存完整候选，不自动执行。退出码 0 仅表示收到候选。总控仍需核查候选、合入并运行独立测试，最终证据由宿主保管。CLI 回执保留 unverified，不代表最终交付。统计覆盖该目录的派单记录，不含桌面端或 GPT，缺少任一用量时总数为 null。没有自动计量 Plus 或基于预算的跨端选模。

## 第一次实际使用

Codex 定义用量统计契约，worker 生成 summarize_usage，独立 tester 仅依据契约提出用例。两次分别 285、993 token，均走校内 DeepSeek V4 Flash。总控将整数判断收紧为仅接受内置 int，补上布尔值、整数子类、空输入等检查。两次请求合计 1278 token。用例生成开销较大，暂不设为每次必经步骤。这次验证了委派流程，未比较会员节省比例。
