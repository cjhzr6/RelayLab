# hy4flash 工作单 · 两项可单独复制派发的任务

以下任务均从仓库根目录开始，代码基线 94b3e66。先读 [路线](../roadmap.md) 和[验收矩阵](../s12-verify.md)。每次只领一个编号。禁止访问真实模型、读取私有配置或写入个人会话。不要改现有产品代码、24 个 YAML、其他任务文件和任务板。缺少依赖时回报，不扩大范围。

## H1 · 创建确定性测试样例

只写 my-agent/tests/fixtures/s12/ 下的 good.txt、bad.txt、check_divide.py 和 my-agent/tests/test_s12_fixture.py。两个 txt 均为可复制到临时目录 utils.py 的纯 Python 源码。函数 divide(a, b) 做普通除法，除零抛 ValueError，消息为 zero divisor。坏版普通除法正确但除零返回 0。样例不得有导入副作用。

检查脚本固定由测试方保管，从当前临时工作目录加载 utils.py。用标准库检查 7/2、负数和除零异常类型与消息。通过退出 0，行为不符退出 1 并打印失败项。缺文件或检查脚本自身故障退出 2，输出可诊断原因供集成方区分。禁止联网或改写目标。仅用于自有测试样例。

测试用 tmp_path、sys.executable 和 subprocess 参数列表，覆盖好、坏、缺文件。检查脚本在临时目录之外，工作目录设为临时目录。运行下方命令并回报退出码及三种输出。不要改 dod.py，退出 2 的集成处理交给 C1。

```powershell
Set-Location my-agent
& ../c/.venv/Scripts/python.exe -m pytest -q tests/test_s12_fixture.py
```

## H2 · 编写纯统计函数

只写 my-agent/evals/delivery_metrics.py 与 my-agent/tests/test_delivery_metrics.py。实现 summarize_delivery(rows)，不读写文件，不导入产品服务，不修改输入。每条记录为字典，status 是执行状态，verdict 取 pass、fail、unverified 或 None，truth 是外部独立判分，取 True、False 或 None。输入由 C3 转换，禁止用 verdict 推导 truth。

返回字典，键名及定义如下。

| 键 | 计算方法 |
|---|---|
| total | 所有输入条数，包含错误、超时 |
| released | status 为 done 且 verdict 为 pass |
| correct_release / false_release / unknown_release | 已放行记录按 truth 严格三分，分别返回三个计数 |
| blocked_wrong | done 且 verdict 为 fail 且 truth 为 False |
| unverified | verdict 为 unverified 的数量 |
| effective_delivery_rate | correct_release 除以 total |
| false_release_share | false_release 除以 released |
| unknown_release_share | unknown_release 除以 released |

比率返回未舍入浮点数，分母为零返回 None。用表驱动测试覆盖放行三态、正确拦截、无 verdict、错误或超时、空列表和无放行。断言三个放行子计数之和等于 released。无裁决的旧臂由 C3 在调用前排除，不在函数里猜测。

```powershell
Set-Location my-agent
& ../c/.venv/Scripts/python.exe -m pytest -q tests/test_delivery_metrics.py
```

## 统一回报

任务号、基线、修改路径、实际测试命令和原始结果摘要、未验证项或阻塞。不要自行提交其他人的文件。

## H3 · 离线报价计算

只写 my-agent/optimizer/pricing.py、my-agent/tests/test_s12_pricing.py。实现 quote(usage, rates)，输入均为字典，键 input_tokens（含缓存）、cache_read_tokens、output_tokens 对应费率 input、cached、output（每百万 token 的人民币字符串）。用 Decimal 计算，缓存只计一次。缺必要计量或费率返回 None，负值、非有限数和缓存大于输入抛 ValueError。仅支持平价三项示例，遇阶梯、缓存写等未知计费维度返回 None。禁止猜价或实际联网。验证 1000 输入含 400 缓存、200 输出、费率 2/0.5/4 得 0.0022 元。按前述 pytest 格式运行新增测试。

## H4 · 合成决策夹具

只写 my-agent/tests/fixtures/s12/routes.json 和 my-agent/tests/test_s12_routes_fixture.py。依据 [手算例](../optimizer.md) 保存直接中档、便宜后修复、长上下文反转、硬上限不可行、仅一个会员机会五个决策样例，标明 synthetic=true。独立算术核验预期值和两步最坏成本，禁止调用待测路由器或模型。输出样例结构供主协调适配。任务不依赖 H3。
