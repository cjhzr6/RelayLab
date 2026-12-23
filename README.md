# RelayLab · 面向个人开发者的多模型调度与成本优化

**让 GPT 负责规划和兜底，让本地工具和低成本模型完成可以独立验收的工作。** RelayLab 把一次委派拆成三个决策：任务能否本地解决、该选哪个模型、失败后是否值得再花一次调用。当前主线使用 Codex 会员与阿里云北京 API，学校端点暂停。

[实测与用法](docs/s21.md) · [调度器](my-agent/optimizer/beijing_batch.py) · [公开基准回放](docs/verified.md) · [仿真建模](docs/optimizer.md) · [可移植技能](.agents/skills/relaylab-router/SKILL.md)

## 从任务到交付

```mermaid
flowchart LR
    A[Codex 拆分任务] --> B{可本地精确求解？}
    B -->|是| C[核账或 CI 排程]
    B -->|否| D{允许外发且可验收？}
    D -->|是| E[模型评分与预算预占]
    E --> F[千问或 DeepSeek]
    F --> G{本地独立验收}
    G -->|通过| H[交付]
    G -->|失败且有名额| I[换模一次并复验]
    I -->|通过| H
    I -->|失败| J[交回 Codex]
    D -->|否| J
    G -->|超时或无名额| J
    C --> H
```

## 数学建模与算法

把首答分配和失败补救看作两阶段决策。在现金预算、补做次数和验收要求约束下，目标是减少 API 开销、等待和追加会员工作量。会员实际扣量不可见，实验分别记录批次与 Token。

当前批处理对任务类型 $f$ 的候选模型 $m$ 采用轻量评分，选择得分最高的可用模型。

$$
S(m,f)=\widehat p_{m,f}-0.01\widehat t_m-10\overline c_m
$$

- **成功率**　用 Beta(1,1) 平滑模型整体通过率，再以两个虚拟样本将任务类型的估计向整体均值收缩，减轻小样本波动。
- **时延与成本**　时间以秒计，加入一个 10 秒先验样本。费用取平均人民币估价。系数是实验权重，每次请求还要通过预算预占。
- **反馈与补做**　批内只更新已选首答的公开验收结果。启用补做时，从配对记录估计另一模型在首选失败时的修复能力，按得分分配有限名额。每题最多换模一次。
- **本地优化**　核账按任务 ID 汇总最后一条记录。CI 排程建模为带依赖约束的背包问题，在给定秒数内最大化测试收益。[本地算法](my-agent/optimizer/batch_tools.py)

## 代表性结果

| 实验 | 结果 | 适用范围 |
|---|---|---|
| SWE-bench Verified，8 个模型、200 题校准、300 题留出 | 比固定 DeepSeek V3.2 多解决 20 题，公开轨迹成本低 83.8% | 校准选中 MiniMax M2.5，收益来自选型 |
| S21b，北京 API 与 Codex 实调 | 12 题中本地完成 6 题，API 另过 2 题，会员补齐后 12/12 | 与固定千问优先持平，固定 DeepSeek 优先独立过 9 题 |
| 同批对照 GPT 直做 | 会员总 Token 低 5.97%，串行时间从 22.92 秒增至 32.78 秒 | 两组各用一次会员批次，实际额度节省未知 |

## 零费用预览

在仓库根目录使用 Python 3.11 或更新版本，无需配置密钥。示例展示本地结果、可派发任务编号以及需要宿主处理的项目。命令不会启动 GPT 会话。

```sh
cd my-agent
python -B -m optimizer.beijing_jobs optimizer/beijing-example.json
```

付费调用默认关闭。只向获准的服务提交脱敏任务，密钥放在本地环境变量中。详见[实测与使用说明](docs/s21.md)。离线演示可下载后打开 [RelayLab.html](RelayLab.html) 或 [评测报告](RelayLab-Verified.html)。

## 代码地图

| 范围 | 入口 |
|---|---|
| CLI、网页与监督 | [main.py](my-agent/main.py)、[gradio_app.py](my-agent/gradio_app.py)、[human.py](my-agent/human.py) |
| 执行、工具和角色 | [agent.py](my-agent/agent.py)、[tools.py](my-agent/tools.py)、[subagents.py](my-agent/subagents.py) |
| 验收与事实 | [dod.py](my-agent/dod.py)、[auditor.py](my-agent/auditor.py)、[contracts.py](my-agent/contracts.py) |
| 状态与审批 | [runtime.py](my-agent/runtime.py)、[store.py](my-agent/store.py)、[approval.py](my-agent/approval.py) |
| 测试与评测 | [tests](my-agent/tests/)、[evals](my-agent/evals/) |

## 多人和多 AI 协作

协调者维护任务板和共享接口，执行者按工作单的文件边界交付。先看 `git status --short` 和 [项目约定](my-agent/AGENTS.md)，不覆盖他人改动。共享目录中每个文件只由一个任务写入。若需越界，先回报依赖。独立工作树可用 `codex/s12-任务号`，各自准备环境，避免共享可写数据库。

每次回报写明任务号、基线、文件、实际命令与结果、未验证项。协调者核对 diff 和证据后更新状态。不要提交 .env、会话、数据库、截图、模型调用记录或临时评测目录。
