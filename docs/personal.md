# FrugalAgent S15 · 个人任务入口

当前日常派单采用 [S20 时延策略与启动说明](s20.md)，本页保留原有账户、验收和恢复操作。

Codex 持有目标、决定哪些材料可外发、验收候选。学校和第二个包量端点执行，千问北京按量池需要显式启用。宿主额度未知，资源视图不会虚构会员余额。使用前先看[研究与验证](adaptive.md)。

## 在 my-agent 目录运行

项目已有虚拟环境可用下列 PowerShell 命令。独立安装使用 Python 3.11+ 和 requests，可选 python-dotenv。校内端点从 SUFE_API_KEY 读取，或复用本地 .env 中精确匹配校内地址的配置。第二个包量端点使用 RELAY_PREPAID_BASE 和 RELAY_PREPAID_KEY，仅配置已确认没有额外费用、可接收任务材料的 HTTPS 端点。两者需要兼容 /models 和 /chat/completions。切换账号后重新发现模型。

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$py = '../c/.venv/Scripts/python.exe'
& $py -B -m optimizer.personal discover
& $py -B -m optimizer.personal resources
$brief = '为并发预占设计两条测试。预算为 10，两个不同请求各申请 7，列出必须成立的约束。'
$brief | & $py -B -m optimizer.personal plan --paid
```

discover 仅查目录。plan、resources、resume 都离线。以下 run 真实消耗学校或已配置包量资源。相同 task-id 会复用现有任务，改需求、变更依赖或重新试验应给新编号。--note 仅存本地，不发给模型。--watch 可重复，跟踪小于等于 8 MB 的需求、源码或测试。只监测明确列出的文件。

```powershell
$r = $brief | & $py -B -m optimizer.personal run --task-id budget-demo-v1 --watch optimizer/ledger.py --note '核对超卖和幂等，检查通过后再合入' | ConvertFrom-Json
$r.steps
if ($r.worker) { Get-Content -LiteralPath $r.worker -Encoding utf8 }
if ($r.review) { Get-Content -LiteralPath $r.review -Encoding utf8 }
& $py -B -m optimizer.personal resume $r.job
```

宿主依据独立证据检查原稿。执行 `python -m optimizer.personal accept JOB --evidence "检查摘要"` 或 `reject JOB --evidence "失败证据"`。仅能标注一次，修订才通过的原稿记 reject。缺少证据不标。系统检查候选摘要、依赖和编号，无法判断人工证据是否真实。回执、审核内容、路径、备注与标签只存在本地 .delegations/personal，勿分享私密目录。原稿是待审文本，不自动执行。

## 付费通道

- 从环境变量 RELAY_BEIJING_KEY 读取北京按量密钥。不要将按量密钥配置为包量密钥。`python -m optimizer.beijing --account` 只查询目录并缓存模型 ID。目录可见不保证推理权限。小池取该目录与两款已核价型号的交集。
- `plan --paid` 能离线比较付费候选。只有 `run --paid` 且提供密钥才允许向付费端点发请求。缺密钥不会自动转发。使用前核对[北京地址](https://platform.qianwenai.com/docs/developer-guides/getting-started/beijing-access-information)和现行单价。
- [Qwen3.8 Flash](https://platform.qianwenai.com/docs/models/qwen3-8-flash) 未缓存每百万输入/输出 0.8 / 2.7 元，[DeepSeek V4 Flash 0731](https://platform.qianwenai.com/docs/models/deepseek-v4-flash-0731) 采用忙时 3 / 9 元。每次按输入、输出各一百万保守预占 3.5 或 12 元，两者组合预占 15.5 元。请求实际指定上限 2048 输出 token。不附带工具、音视频或搜索。
- budget.sqlite 是本轮开发的 20 元累计窗口，不按进程或日期重置。仅覆盖此入口、此工作目录。不要删除、复制或并行使用其他账本。回执完整按保守估算结算，超时、缺失或不一致保留预占。不能覆盖外部消费、供应商调价或账单差异。没有自动核账。历史密钥曾出现在聊天中，建议启用前轮换。
- 不启用 --paid 时仍会展示部分候选报价。示例报价（4000 输入、1000 输出）与计划估价、预占上界、账单是四种不同口径。

## 如何读结果

每个动作带角色、模型、历史样本、秒数与费用估计。返回最多两条备选。敏感关键字、候选不足或预计损失过高会交还 Codex。词表不能替代脱敏。独立审查失败时保留原稿。模型超时按来源与型号冷却五分钟。角色不跨供应商传递文本。参考 [Relay 的开发与审查循环](https://github.com/miflow13/Relay/blob/19fb50631ae4464ef1670e7045b299420abfd016/relaylab/orchestrator.py)，最多一次额外审查，模型不能自行放行。
