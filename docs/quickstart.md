# S12 首个可运行版本 · 离线使用

从仓库根目录运行，现有虚拟环境即可。以下命令不发送网络请求。示例概率、现金和会员代理全是合成数据。用户侧最终只需选档，当前为开发接口，实际模型估计仍需后续接入。

```powershell
Set-Location my-agent
$py = '..\c\.venv\Scripts\python.exe'
& $py -B -m optimizer plan
& $py -B -m optimizer plan --mode economy
& $py -B -m optimizer plan --mode quality
& $py -B -m optimizer demo --scenario repair
& $py -B -m optimizer demo --scenario timeout
& $py -B -m optimizer verify evals/fixtures/project_min/config.py
```

- plan 读取[开发样例](../my-agent/optimizer/example.json)，用 --spec 指向自己的同结构 JSON。economy 选 plus，balanced 选 flash 后按需 medium，quality 直接 medium。与研究文档的手算例不同，这里把 medium 成功概率设为 0.96 以区分三档。
- demo 用临时目录和模拟执行者，只核对 config.py 内容，既不执行模型写出的代码，也不改原件。repair 先失败后通过，模拟实际支出 0.30 元，选模前期望值 0.15 元。timeout 返回未验证，账本未结算。临时目录结束后删除，仅演示用。还支持 pass、fail、missing。
- verify 仅支持 edit-001 的文件形状，用可信原件对照只改变 MAX_STEPS 从 24 到 32 的版本。直接检查上述原件应返回 fail。与原评测的解释文本和其他文件约束不同，不代表整个 edit-001 已通过。
- quote 接受含 usage 和 rates 两个键的 UTF-8 JSON，单位元/百万 token。将下面内容另存为 price.json 后执行 `& $py -B -m optimizer quote price.json`，结果 0.0022 元。未知维度返回 null。退出码 0 为成功，1 为明确未通过，2 为未知、无方案或输入错误。

```json
{"usage":{"input_tokens":1000,"cache_read_tokens":400,"output_tokens":200},"rates":{"input":"2","cached":"0.5","output":"4"}}
```

## 运行时边界

[路由器](../my-agent/optimizer/router.py) 枚举显式给出的边。p 是首次正确交付概率，f 是可修复失败概率，r 是条件修复成功率。plus 是会员代理单位，权重只参与均衡排序。生产上不可把不可测的会员消耗省略成 0。现金与会员 cap 必须覆盖两次执行。Decimal 限 12 位小数。

[账本](../my-agent/optimizer/ledger.py) 每个数据库代表一个预算窗口。首次预占固定两个上限，后续进程使用同一路径和上限。BEGIN IMMEDIATE 串行化预占，同一 request_id 不能重复派单。缺费用、超时保留预占，收到同一结算凭据可重复确认，超出上界冻结窗口。不得新建数据库规避累计预算。账本不能强制供应商遵守报价，真实接入还需服务端限制、未知费用对账和人工冻结恢复流程。

[执行适配器](../my-agent/optimizer/execution.py) 只对确定失败调用一次指定修复，未验证停止。调用者提供可信 worker 与 check。当前未接生产 Human.run、多模型真实派发或在线学习。报价 CLI 独立运行，未用于任何真实扣费。

## 本轮验证

新增 40 项测试。全仓 213 passed。旧测试 test_expand_dynamic_runs_whitelisted_without_shell 在本机默认 PATH 下找不到 echo.exe，以下做法仅临时补充 Git 自带工具，未修改系统设置。

```powershell
# 在 my-agent 下
$gitBin = Join-Path (Split-Path (Split-Path (Get-Command git).Source)) 'usr/bin'
if (Test-Path (Join-Path $gitBin 'echo.exe')) { $env:Path += ";$gitBin" }
& ../c/.venv/Scripts/python.exe -B -m pytest -q
```

另外实跑 plan 三档、demo、verify 和 quote。H3 由 WorkBuddy 的 Hy4 flash 交付，独立复跑 20 项报价测试通过。其余工作单见 [WorkBuddy 提示词](tasks/workbuddy.md)。
