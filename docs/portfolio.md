# FrugalAgent · 基于执行反馈的多模型调度与验收系统

## 简历项目经历

**更新版 · S16 实证结果**

- 构建面向个人开发者的多模型委派与验收系统，支持按成本、延迟与历史反馈选择执行模型，通过独立检查器触发一次纠错，并对任务去重和文件变更进行追踪。
- 基于 SWE-bench Verified 的 8 模型公开执行记录做配对回放。使用 200 题校准，在 300 题留出集上所选默认模型较固定 DeepSeek V3.2 多解决 20 题，历史轨迹总成本低 83.8%。该结果来自选型，未证明动态委派优于固定 MiniMax M2.5。

[实验详情](verified.md)。下面为早期仿真版写法，二选一即可。

**FrugalAgent｜个人项目｜Python、SQLite、两阶段随机规划、LLM API**

- 设计 Codex 主控、低成本模型执行、本地独立验收的协作流程，将交接、失败修复与复核建模为 72 种策略，在交付质量、错误放行率和双资源预算约束下求解。
- 实现正向事件树仿真与逆向策略评估，交叉核对 504 组策略与场景组合。合成基准中，在相同 93.15% 正确交付率下限下，自适应策略较最佳固定策略降低约 25% 的模拟综合代价。
- 接入校内 DeepSeek API，在 SQLite 滚动净额任务中交接已验证的日历子查询，单次请求消耗 374 Token，生成结果通过 16 组独立数据检查。

## 现场演示

双击根目录 FrugalAgent.html。无需安装或密钥。先展示均衡档下的两条路径，再切换“简单任务”“检查存在盲区”，展示直接委派和停止派单。切换“常规与压力同时达标”解释分布变化。页面底部是一次已完成的独立运行记录，切换情景不会更改它。

程序将同一策略下的最坏期望代价作为目标。模拟代价为 API 代理用量、会员代理用量乘档位权重、时间乘 0.1 的和。固定基线允许直接执行，也允许里程碑后两支做出同一选择。页面使用 Python 预计算结果。仿真没有测量真实会员额度，25% 不代表账单节省。强模型由宿主提供，强弱模型的能力参数、档位与可交接信号仍需校准。

## 本地复现

使用 Python 3.11 或 3.12，在 my-agent 目录运行。下面的 python 代表当前解释器，项目已有虚拟环境可替换为 Windows 下的 ..\c\.venv\Scripts\python.exe。

```powershell
python -m optimizer.studio --mode balanced
python -m optimizer.studio --task H2 --signal ready
python -m optimizer.studio --scene blind_spot --task H2 --signal ready
python -m optimizer.studio --html ../offline.html
python -m pytest -q tests/test_studio.py tests/test_recourse.py
```

前四条命令只需标准库，最后一条需要 pytest。公开演示包仅含核心模块和对应测试。docs/studio-run.json 保存实测 SQL 与用量，可用测试离线复验。重建的 offline.html 只含仿真。控制台由宿主给出 ready 或 blocked 信号，H2 就绪路径还会校验日历子查询。若返回 return to host，可使用 --host-sql 指定宿主提供的 SQL 文件。公开检查及隐藏检查均强制执行，模拟复核标志不会降低真实验收标准。

可选联网复现需要 requests 和环境变量 SUFE_API_KEY。只在有授权的校内环境运行以下命令，输出另存，避免覆盖演示。该路径只发送内置 SQL 题，未自动调用 GPT 订阅，也不切换到按量端点。

```powershell
python -m optimizer.studio --task H2 --signal ready --live --html ../new-run.html
```
