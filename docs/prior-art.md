# 自动成本优化的相关工作与竞争判断

项目基线 94b3e66。面向个人编程任务，关注按量 API、有限会员额度、可执行验收与低样本决策。产品方向见[路线](roadmap.md)。

## 查重结论

已有直接竞争，不能宣称首创。三档偏好、跨模型、多资源预算、根据经验选模型、计算失败代价都有先例。商业产品已有按成本偏好路由的入口，研究工作已深入到缓存重建、失败恢复和预算耗尽风险。把组件放到同一界面无法单独证明竞争力。

最值得检验的是个人在一个真实仓库里输入一句话，系统能否利用**本来就会发生的执行与检查**，在不专门跑大批探针的条件下，减少现金或高级模型占用，同时维持可验证的交付质量。若简单规则已达到相同效果，就保留简单规则。

## 直接替代方案

| 对照 | 公开材料能确认的能力 | 我们需要回答什么 |
|---|---|---|
| [阿里云百炼智能路由](https://help.aliyun.com/zh/model-studio/model-routing) | 成本优先、效果优先、节约金额估算 | 同一按量供应商内能否直接用托管路由？先核对用户的千问端点是否开放此功能，不假设通用 |
| [OpenRouter Auto Router](https://openrouter.ai/docs/guides/routing/routers/auto-router) | 按成本档、实时价格、缓存、基准表现选模型与推理力度 | 仅做三档选择不构成差异。平台账单不能直接代表 Plus 消耗 |
| [auto-model-router](https://github.com/fstandhartinger/auto-model-router) | 公开设计涵盖订阅、按量、额度、缓存、成功概率与失败成本，本地测量覆盖基准。文档声明网关模式目前面向 Claude Code，部分额度对照为模拟 | 最强设计对照。应复现其按轮预期代价策略，对比我们的按任务验收和条件修复。模拟额度不能宣传为真实节省 |
| [MMA](https://github.com/zhixuan312/multi-model-agent) 与 [Hermit](https://github.com/cafitac/hermit-agent) | MCP 委派。前者有路由、成本限制和跨模型审查，后者由宿主决策、执行端连接兼容接口 | 对比“固定交给便宜模型，失败交还 Codex”的简单方案 |
| [Agent Hive](https://github.com/mckova/agent-hive) 与 [Orca](https://orca.dev/docs/settings) | 前者分层派单并管理预算和恢复，后者支持额度显示与部分账号切换 | 保持可接入，暂不开发终端工作台 |
| [Codex Router 实验](https://github.com/duolahypercho/codex-router/blob/main/docs/experiments/adaptive-worker-routing.md) | 明确标注离线验证订阅工作者的路由约定，不能据此认定已有真实跨客户端分发 | 区分离线决策、真实执行、真实结算三个阶段 |

## 论文与设计采用表

下表按原文题名链接到原始记录，arXiv 条目按预印本对待。只采用已核对的机制，不套用论文的节省比例或理论保证。

| 文献 | 工程取舍 |
|---|---|
| [FrugalGPT](https://arxiv.org/abs/2305.05176)、[RouteLLM](https://arxiv.org/abs/2406.18665)、[A Unified Approach to Routing and Cascading](https://arxiv.org/abs/2410.10347) | 比较直接选模型和失败后升级，保留一次调用的基线，不预设每次都要过三层 |
| [Agent-as-a-Router](https://arxiv.org/abs/2606.22902)、[CodeRescue](https://arxiv.org/abs/2607.19338) | 用可执行结果积累经验，首轮成功率与收到特定失败信息后的修复率分开估计 |
| [Relay-Router](https://arxiv.org/abs/2612.10269)、[AgentBaton](https://arxiv.org/abs/2610.35959)、[Whose turn is it?](https://arxiv.org/abs/2610.19292) | 同时比较直接完成、弱转强、强规划后交接。计入前缀重建、多轮用量膨胀和接手成本。首版不训练额外判别模型 |
| [ParetoBandit](https://arxiv.org/abs/2604.00136)、[Pathwise-Budgeted LLM Routing](https://arxiv.org/abs/2611.05835) | 随用量节奏更新资源机会成本。预估成本只能排序，无法替代真实支出上限 |
| [Learning to Route LLMs from Bandit Feedback](https://arxiv.org/abs/2510.07429)、[Online Learning with LLM Experts from Limited Feedback](https://arxiv.org/abs/2609.05820) | 正常任务只观察已选动作，不为未调用模型编造分数。冷启动不训练全量监督路由器 |
| [When Stale Constraints Go Unchecked](https://arxiv.org/abs/2608.25553) | 优先复核会影响放行或派单的旧证据。把该思路延伸到代码、测试与依赖哈希是本项目的设计假设 |
| [带背包约束的上下文多臂老虎机，Agrawal 等](https://proceedings.mlr.press/v49/agrawal16.html) | 每次选择消耗多种资源。参考问题形式，首版用枚举和规则，避免小样本算法复杂度 |
| [在线分配的对偶镜像下降，Balseiro 等](https://proceedings.mlr.press/v119/balseiro20a.html) | 对频繁任务按资源各自的消耗速度调权。任务稀疏、额度不明时禁用自动调价 |
| [离线策略评估，Su 等](https://proceedings.mlr.press/v119/su20a.html)、[TwinRouterBench](https://arxiv.org/abs/2605.18859)、[LLMRouterBench](https://arxiv.org/abs/2601.07206) | 静态回放与真实多步轨迹分报。日志缺少动作覆盖时不能声称新策略会更省 |
| [Cost-Efficient Estimation of General Abilities](https://arxiv.org/abs/2604.01418) | 少数代表任务可作筛选。个人历史稀少时不能直接把公开基准当作个人成功率 |

## 检索范围和不足

从公开仓库、厂商文档、PMLR、arXiv 和双引擎检索结果追踪直接对照。检索词覆盖 subscription quota routing、API cache cost、budgeted recovery coding agents、execution feedback、contextual bandits with knapsacks、dual mirror descent、limited feedback、off-policy evaluation、stale memory、智能路由和模型成本优化。对比按任务、证据、预算、切换与冷启动五个维度筛选。

双引擎检索词 LLM routing cost optimization budget，sources = [openalex]，OpenAlex 返回 15 条，AnySearch 返回 0 条，cross_validated = false。另从原站核对上表，未把双引擎未命中解读成不存在。服务器队列调度、GPU 显存分配和个人 API 选择属于不同决策，未混入直接竞品。这是定向调研，覆盖官方文档、README、论文摘要与原始发表记录，未做完整全文系统综述、源码审计、竞品安装或独立复现。

## 接入边界

[千问北京接入指南](https://platform.qianwenai.com/docs/developer-guides/getting-started/beijing-access-information)与[密钥说明](https://platform.qianwenai.com/docs/api-reference/preparation/api-key)区分按量计费与套餐。按量费用单独记账，不能假设会抵扣套餐。[Token Plan](https://help.aliyun.com/zh/model-studio/token-plan-faq) 和 [Coding Plan](https://help.aliyun.com/zh/model-studio/coding-plan) 的交互权限不能当自建后台按量接口使用。[Codex 非交互模式](https://developers.openai.com/codex/noninteractive)支持本地命令和已有登录；[会员用量说明](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan)区分会员和 API。首版不提取登录令牌、不把订阅转换为 API、不假设能读到精确余量。
