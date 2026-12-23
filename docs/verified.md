# FrugalAgent S16 · 如何判断分工有没有价值

**本次最好的决策是选定一个默认模型。** 在 SWE-bench Verified 的 300 道留出题上，校准策略选择 MiniMax M2.5，解决 230 题。固定 DeepSeek V3.2 解决 210 题。相同题目的公开轨迹成本从 130.87 美元降至 21.20 美元。没有仓库触发改派。不能将这一差值归因于动态路由，也不能用于推断个人 Plus 节省比例。

## 证据一 · 两个公开编程基准

数据来自 [SWE-bench 官方榜单](https://www.swebench.com/)及其代码库中固定版本的 [Verified](https://github.com/SWE-bench/experiments/tree/40f164d5b8f1d249bf95a6df8b74b577fd8e519d/evaluation/verified) 和 [Multilingual](https://github.com/SWE-bench/experiments/tree/40f164d5b8f1d249bf95a6df8b74b577fd8e519d/evaluation/multilingual)。只读取每个提交的 per_instance_details.json 中的题号、resolved、cost、api_calls。没有重新运行官方被测智能体，未读取题解或补丁。选择同一版本执行框架下的 8 个模型。比较范围仅限这 8 个候选。

| 策略 | Verified 解决数 / 300 | 轨迹美元 | 多语言解决数 / 296 | 轨迹美元 |
|---|---:|---:|---:|---:|
| 固定 DeepSeek V3.2 | 210 | 130.87 | 173 | 113.84 |
| 固定 GPT-5.2 | 216 | 144.87 | 197 | 160.25 |
| 固定 GPT-5 mini | 171 | 14.32 | 116 | 15.39 |
| 固定 Gemini 3 Flash | 230 | 104.93 | 215 | 104.46 |
| 校准选择（等价于固定 MiniMax M2.5） | **230** | **21.20** | **203** | **30.01** |

### 选择与复测过程

1. Verified 采用 2026-02-17 mini-SWE-agent v2.0.0 的提交。对每个题号加固定前缀 relay16/ 后取 SHA-256，排序后前 200 题做校准，后 300 题做测试。同一题的 8 个结果始终同组。留出结果用于评估，执行时不读取当前题的 resolved 决定是否升级。
2. 校准集内，先过滤掉平均解决率比最佳低超过 3 个百分点的模型，再最小化平均美元成本。MiniMax 与 Gemini 各解出 149 题，费用分别为 15.44 与 73.05 美元。每个仓库至少 20 条配对观察、局部候选对默认模型的成功率配对差的单侧近似 95% 下界大于零，才覆盖默认项。门槛是工程启发式，不是理论最优保证。全量校准记录的成本合计约 551.74 美元，来自现成公开数据。若自行采集，必须另计，不能把校准当作零成本。
3. Verified 上，相对 DeepSeek 独赢 28 题、独输 8 题，差值 +6.67 个百分点，配对正态近似 95% 区间 [+2.81,+10.52]。相对 GPT-5.2 独赢 29、独输 15。任务相关、筛选模型、同仓库聚集和单次采样都限制外推。事后逐仓留一复核也始终选择 MiniMax，500 题解出 379 题，这不算第二份独立数据。
4. 冻结上一步模型家族，直接迁移至 Multilingual。框架为 v2.0.0a0、部分模型未标注 high，不能假定完全一致。按 8 个文件的 ID 交集核对，301 个不同 ID 中有 5 个无法配齐，保留 296。相对 DeepSeek 独赢 53、独输 23。相对 GPT-5.2 的差值区间跨零。Gemini 在这里多解 12 题，多付约 74.44 美元。若要优先通过率，应重新校准。
5. 随机、UCB、Thompson Sampling、按仓库划分的 Thompson Sampling 在 300 题上的平均解题数分别为 212.47、210、219.60、215.33。它们没有提前访问 200 题全量标签，只在每轮看到所选模型结果。成本惩罚系数取 0.15/美元，30 个种子仅改变抽样，不改变任务顺序。**信息量不对等，不能据此证明校准法普遍优于在线算法。**

## 证据二 · 本机真实跨模型委派

[学校实测输入与候选](../my-agent/evals/regression-evidence.json) · [验收器](../my-agent/evals/regression_cases.py) · [实际 SQL](../my-agent/evals/usage_report.sql) · [独立检查](../my-agent/evals/check_usage_sql.py)

| 任务 | 实测路径 | 最终结果 |
|---|---|---|
| 累计用量回执测试 | DeepSeek V4 Flash 228 token，遗漏旧空值被覆盖。程序拒绝后 Qwen3.8 27B 1015 token | 从 4/5 类提高到 5/5 类 |
| 最新修订有效性 | Qwen3.8 27B 超时，未获得用量数据 | Codex 接手完成，未记为模型成功 |
| 配对统计回归测试 | DeepSeek V4.1 Flash 1210 token | 8/8 类 |
| 实际账本分析 SQL | DeepSeek V4.1 Flash 756 token | 7 组 SQLite 数据全部通过 |

四个任务共 5 次外部尝试，已知 3209 token，另一次未知。3 个通过自动验收，1 个宿主补齐。没有付费调用。覆盖项不等于故障发现率。本轮没有固定相同模型重试的反事实，无法区分换模型和补充提示的贡献。项目保留 15 组正式回归样例，候选只作为数据，未经审阅的模型代码不会直接执行。

## 如何在自己项目里用

使用 Python 3.11+，在 my-agent 内操作。标准库可离线回放公开基准，个人派单需要 requests，测试用 pytest。安装开发依赖后可以完全离线运行以下命令。

```powershell
python -m evals.swe_replay --html ../FrugalAgent-Verified.html
python -m pytest -q tests/test_swe_replay.py tests/test_verified.py
python -m optimizer.personal resources
```

如需核对来源，运行 `python -m evals.swe_replay --download` 重新下载固定版本的 16 个公开数字文件，校验两组摘要后再复算。离线附带的 swe_scores.json.gz 只含题号与结果数值，数据来自上述 SWE-bench 项目。

[个人资源设置](personal.md)完成后可通过以下命令派单。该入口仅用已配置的学校或包量端点，使用真实额度。相同编号的已完成任务复用原始候选并重新检查，依赖变化返回 stale。更改需求时使用新编号。

```powershell
python -m optimizer.verified usage --id usage-demo-01
python -m optimizer.verified pairs --id pairs-demo-01
```

**自定义任务**。Codex 把最小可外发需求送到标准输入，指定一个由你或宿主事先审核过的本地检查器。例如以下命令只将表结构与需求发给模型，测试数据始终留在本机。

```powershell
'Write one SQLite query for snapshots(seq INTEGER PRIMARY KEY, job TEXT, tokens INTEGER). Sum only the last tokens per job by greatest seq. Empty means 0, any final negative or NULL means NULL. Return SQL only.' | python -m optimizer.verified --checker evals/check_usage_sql.py --id my-report-01
```

检查器从标准输入接收候选文本，向标准输出写一个 JSON 对象，字段 passed 为布尔值，evidence 为非空证据摘要。仅明确失败时允许一次重新选择与修正，超时或缺少证据交还宿主。可用 --one-shot 禁用纠错，--watch 重复绑定额外依赖。检查器是受信任的本机脚本，独立进程不等于沙箱。不得把模型产物作为脚本或系统命令执行。使用内置检查时只发送预写的短纠错建议，外部检查器输出不发给服务商。

**迁移边界**。本地执行只从可用模型中选。若每个模型在至少 20 个相同需求与相同依赖版本上都有原稿验收结果，均衡档首选可按相同规则校准，以 token 为代价代理；否则仍由 S15 的时延、可靠性和用量估计决策。不自动花费额度补齐矩阵。不会把公开榜单上的型号伪装成你的账号权限。
