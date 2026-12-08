# V02-10 基础探索验证

2026-12-07，Windows。现有上传、`inspect(kind="method")`、`run_analysis(mode="method")` 和结果登记用于本地与 Edge 复验。画像用 `profile.table@1`，多列分布用 `describe.numeric@2`，原记录排行用 `rank.top@1`，扩展两期比较用 `compare.periods@2`。`describe.numeric@1` 和 `compare.periods@1` 仍按原签名及结果口径运行。方法默认供料按 V02-11 计划推进。 [设计](../../v0.2-development-design.md#v02-03-与-v02-10-探索和两期比较) · [探索 PRD](../../../product/exploratory-analysis.md) · [原件摘要](samples/files.json)

## 画像与质量诊断

固定 `operations.tsv` 的 `id`、`group`、`amount`、`stamp`、`note`，按原列顺序分别得到有效／缺失／排除 `6/0/0`、`6/0/0`、`3/2/1`、`6/0/0`、`2/4/0`。金额的真零保在 3 个有效值内，坏值排除 1 个。原类型从来源登记读取，Edge 在页面确认的「操作金额／元」和说明第 1 版随实际源版留证，JSONL 的原类型与上传预览一致。

补充质量夹具的测量列有 6 个有限值、1 个缺失、1 个坏值和 1 个非有限值。按有限样本独立复算得 Q1 1.25、Q3 3.75、IQR 2.5，边界 −2.5 与 7.5，区间外 1 项。常量列只有一个非缺失取值，IQR 为零，异常数未判定。全缺列无非缺失取值，判为非常量，异常数未判定。本地另验恰等于上界的值保在界内。 [本地画像](../../../../.runtime/v02-20261207/exploration/local-final2/test_profile_frozen_tsv_types_0/receipt.json) · [浏览器画像和执行收据](../../../../.runtime/v02-20261207/exploration/edge-verified/registry-and-execution.json)

## 多列分布

固定 `retention.csv` 的 `cohort`、`active`、`day` 一次交齐，三列均为 7 个有效、0 缺失、0 坏值、0 非有限。常量 `cohort` 标准差为 0，偏度、超额峰度及 Shapiro 均未知。补充夹具按明确顺序交 `constant`、`measure`、`empty`，有限值五数为 0、1.25、2.5、3.75、100，有效样本 6 个时执行 Shapiro。使用原件独立复算总体标准差及偏置矩，浮点矩与理论零的对照使用 `1e-12` 绝对容差。缺列、重复列、非数值列三项均整项拒绝，未启动执行。旧单列分布在固定订单样本仍返回有效 5、缺失 1、中位数 20。 [本地多列收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_multicolumn_distribution_0/receipt.json) · [浏览器多列与拒绝收据](../../../../.runtime/v02-20261207/exploration/edge-verified/browser-receipt.json)

## Top N 与基础分组

| 验证项 | 实际结果 | 本地收据 |
| --- | --- | --- |
| 默认 Top N | 用实际 V02-08 清洗表，默认请求 10、降序按首个数值列 `amount`，实际 6 行。输入位置 6、1、3、2、4、5，两个零按原序并列，三个空值置尾。数值 `0.12345678912345` 的并列保持原序，并与 `0.12345678912343` 区分。普通排行登记摘要。 | [排行收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_top_n_ties_blanks_precisi0/receipt.json) |
| 显式另存和复用 | 升序另存前四条，按要求交 `id, amount`，得 `001/0`、`003/0`、`006/4`、`002/空`。子表回指清洗结果，续做分布仍见两个真零。 | [另存与复用收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_top_n_ties_blanks_precisi0/receipt.json) |
| 基础分组 | 固定 `groups.csv` 从 `g01` 到 `g12` 返回全部 12 组。清洗后保留坏值的 TSV 分组中，零组的 SIZE／COUNT／NUNIQUE／SUM 为 3／2／1／0，全缺组为 1／0／0／未知，坏值组为 1／1／1／未知，有效组为 1／1／1／4。坏值组的数值合计排除 1 项。 | [分组收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_groups_complete_and_zero_0/receipt.json) |

Edge 的相同排行、另存、续算与分组分别记录在 `top`、`top_saved`、`top_reused`、`precision`、`groups_all` 和 `groups_operations`。 [浏览器执行收据](../../../../.runtime/v02-20261207/exploration/edge-verified/registry-and-execution.json)

## 两期比较

| 验证项 | 实际结果 |
| --- | --- |
| 两个闭自然日窗口 | 设计的 2 月夹具中，基期 3 行、2 有效、1 缺失，合计 20。对比期 3 行、1 有效、1 缺失、1 坏值，合计 30。绝对差 10，相对变化 50%。每期都有 3 个实际时间戳、2 个观测日。窗口并集 4 日，跨度 5 日，窗口外 1 行，坏日期 1 行。 |
| 末期采样及重叠 | 明确声明后期采样未结束时，答复正文、预览表和实际 CSV 都带说明。未提供依据的窗口完整性为未知。重叠夹具的 1 日、1 行分别纳入两期，窗口并集只计一次。 |
| 真零、无有效值与零分母 | 基期只含真零时仍有绝对差 30，相对变化未知。基期无有效金额时差与相对变化均未知。使用 `SUM(amount)/SUM(orders)` 时，基期保留分子 20、分母 0、比率未知及原因，对比期保留 30／5＝6。各端样本计数独立。固定 `period_edges.csv` 复算为基期 0、后期未知，后期有 1 缺失、1 坏值。 |
| 时区及时间戳 | 选择 `Asia/Shanghai` 后，三条基期记录覆盖 2 个不同时间戳、1 条重复时间戳行。同一瞬间的 UTC 与东八区写法按同一时间戳计数，相差 1 纳秒的另一瞬间独立计数，原时间戳及折算值随输入行号留在执行记录。 |
| 旧版读回 | `compare.periods@1` 仍得到基期 30、后期 70、差 40，旧的签名和结果形状由 V02-03 回归验证。 |

[本地窗口和比率收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_periods_discontinuous_inc0/receipt.json) · [本地时区收据](../../../../.runtime/v02-20261207/exploration/local-final2/test_periods_real_instants_tim0/receipt.json) · [Edge 对比期页面](../../../../.runtime/v02-20261207/exploration/edge-verified/periods.png) · [Edge 下载 CSV](../../../../.runtime/v02-20261207/exploration/edge-verified/periods.csv)

## 首次偏离与运行记录

- 首轮本地以「多列分布」查找方法时，旧单列方法的部分别名匹配排在新方法的完整别名前。已使精确 ID 和完整别名排在部分匹配前。另修正回放对另存表标题读回位置和固定分组键 `name` 的取法。 [首轮 JUnit](../../../../.runtime/v02-20261207/exploration/local-first.xml)
- 首轮全量仍用 T12 的旧断言，假定 `describe.numeric@2` 尚不存在。已改用未登记的 `@9` 复验未知版本，保留对 `@1` 签名和数值的原断言。 [首轮全量 JUnit](../../../../.runtime/v02-20261207/exploration/full.xml)
- 最终 Windows 全量回归 254 项通过，组合回归 20 项通过，涵盖 V02-10、V02-09、V02-03 及 T12。Ruff 和 `git diff --check` 通过。 [全量 JUnit](../../../../.runtime/v02-20261207/exploration/full-final.xml) · [组合回归 JUnit](../../../../.runtime/v02-20261207/exploration/local-final2.xml)
- 最终 Edge 在 21 个成功登记流程、3 个非法请求中共执行 70 次脚本派发，真实模型调用 0 次。校验了 9 个浏览器实际上传原件的字节身份。服务重启后以原答复和结果引用读回，新增派发 0 次。 [浏览器收据](../../../../.runtime/v02-20261207/exploration/edge-verified/browser-receipt.json) · [独立复算及逐项执行](../../../../.runtime/v02-20261207/exploration/edge-verified/registry-and-execution.json) · [脚本派发记录](../../../../.runtime/v02-20261207/exploration/edge-verified/dispatches.jsonl)
