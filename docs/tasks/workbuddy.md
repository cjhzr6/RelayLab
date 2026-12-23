# WorkBuddy · Hy4 flash 独立工作单

在 lwcagent 项目下每次只发一段。每段都可独立完成，不需要共享上一条对话。交付只报文件、实际测试与遗留项。H3 已发，不要重复派发。H2 已完成并集成，H1/H4 尚未派发。

## H3 报价函数（已发送）

> 仅执行 docs/tasks/hy4flash.md 里的 H3 离线报价计算。只允许新增 my-agent/optimizer/pricing.py 和 my-agent/tests/test_s12_pricing.py，不改其他文件，不提交。按工作单实现 Decimal 计价和离线测试，含未知、负值、缓存重复、阶梯异常。不要联网、读取密钥或操作真实服务。完成后只汇报文件与测试结果。

## H1 独立验收样例

> 仅做 docs/tasks/hy4flash.md 的 H1。只新增 tests/fixtures/s12 下的 good.txt、bad.txt、check_divide.py 和 tests/test_s12_fixture.py，路径相对 my-agent。按任务书验证正确、错误、缺文件三例。只用本地临时目录和项目虚拟环境，不联网、不读密钥、不改现有代码、不提交。只汇报新增文件与测试结果。

## H2 交付质量统计（已验收）

> 仅做 docs/tasks/hy4flash.md 的 H2，只新增 my-agent/evals/delivery_metrics.py 与 my-agent/tests/test_delivery_metrics.py。严格按表中键名、分母及 None 语义。必须区分执行者 done、系统 pass 和独立 truth。不联网、不读密钥、不改现有文件、不提交。只汇报两个文件和离线测试结果。

## H4 独立对照样例

> 仅做 docs/tasks/hy4flash.md 的 H4。只新增 my-agent/tests/fixtures/s12/routes.json 和 my-agent/tests/test_s12_routes_fixture.py。以 docs/optimizer.md 的手算例为真值，不抄 optimizer/example.json（两者概率刻意不同）。纯算术验证，禁止调用或修改路由器。不联网、不读密钥、不提交。只汇报夹具字段和离线测试结果。
