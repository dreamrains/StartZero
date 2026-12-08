# V02-09 单源变换、分组和一层派生验证

2026-12-07，Windows。`transform.table@1`、`aggregate.groups@1` 和 `derive.columns@1` 使用现有登记方法、表产物、执行记录和浏览器对话入口。方法可用 `inspect` 查找及读取签名，短提示按 V02-11 的计划处理。验证用固定 `operations.tsv`、实际 V02-08 清洗表及用于隔离边界的补充样本。 [V02-09 设计](../../v0.2-development-design.md#v02-08-与-v02-09-清洗变换派生) · [冻结样本](samples/expected.json)

## 筛选、排序、选列与重命名

用实际 V02-08 清洗结果组合 `all`、`any` 和类型化条件。6 行保留 4 行，按同一输入的第 1、2、3、6 行定位。按时间和组排序后，同一时间与组的 `001`、`002` 沿原顺序。按要求选择三列并重命名，得到 `stamp`、`订单号`、`金额`，执行记录保新列到原列的映射。再次排序按请求把空值放首，两个真零并列仍按原顺序，实际订单为 `002`、`006`、`001`、`003`。空筛选登记零行且保列。本地另验证 `is_null` 只命中第 2、4 行，错列、重复目标列和错比较在实际执行前拒绝。 [本地行列与并列收据](../../../../.runtime/v02-20261207/transform/local-final/test_ordered_filter_sort_selec0/receipt.json)

## 基础分组

对 V02-08 明确将坏值转缺失的结果，从实际 TSV 原件独立复算并比较登记值和浏览器 CSV。

| 组 | SIZE | COUNT | NUNIQUE | SUM |
| --- | ---: | ---: | ---: | ---: |
| 零 | 3 | 2 | 1 | 0 |
| 全缺 | 1 | 0 | 0 | 未知 |
| 坏值 | 1 | 0 | 0 | 未知 |
| 有效 | 1 | 1 | 1 | 4 |

对同一原件明确保留 `bad` 时，坏值组的 COUNT／NUNIQUE 为 1／1，SUM 仍未知，数值排除 1 条。另核了 MEAN、MIN、MAX，缺键、文本「缺失」、数字 `0` 与布尔 `false` 分成不同组。固定 12 组样本全部返回到 `g12`，降序限额 2 实际返回 `g12`、`g11`。 [本地分组收据](../../../../.runtime/v02-20261207/transform/local-final/test_group_counts_all_missing_0/receipt.json) · [Edge 分组截图](../../../../.runtime/v02-20261207/transform/edge-final/groups.png) · [Edge 下载 CSV](../../../../.runtime/v02-20261207/transform/edge-final/groups.csv)

## 派生、复用与失败后的读回

从 TSV 清洗表派生平方、自身比值，保留原列与 6 行。第 1、3 行平方为真零，自身比值因分母为零记未知。第 6 行的平方为 16、比值为 1。把该派生表再次作为分组输入，得到零组 0、全缺和坏值组未知、有效组 16。新分组、派生表和清洗表的精确父结果顺次可回指原件；正常浏览器入口在服务重启后读回原答和同一结果。本地还验证源表换版之后仍可按原源版追溯旧清洗与派生结果。

转化率 80%→90% 独立得到 10 个百分点和 12.5% 相对增幅。0% 基期的相对增幅未知。补验 −50%→−25% 后，记录实际分母 `0.5`，相对增幅为 50%。本地另核加总、差、比例、乘积、确认单位及从父表继承的实际日期筛选条件。 [本地派生与复用](../../../../.runtime/v02-20261207/transform/local-final/test_derived_zero_denominator_0/receipt.json) · [Edge 转化率截图](../../../../.runtime/v02-20261207/transform/edge-final/rates.png)

本地通过正常入口验证跨会话和撤权后的父结果拒绝，未登记执行或子表。注入第二个登记成员写失败后，执行和两个成员均未提交，原件、父结果和上一次有效子表仍可读。Edge 也经聊天入口验证跨会话引用拒绝。 [拒绝与事务失败收据](../../../../.runtime/v02-20261207/transform/local-final/test_bad_parent_and_failed_reg0/receipt.json)

## 复验记录

Windows 全量回归 248 项通过。检查相对增幅记录时发现负基期原列值与公式实际分母的符号可能不同，已让收据记录公式采用的绝对值。修订后本地组合回归 20 项通过，并用负基期实算重跑 Edge。最终 Edge 为 11 个登记流程及 1 个跨会话拒绝，36 次脚本派发，真实模型调用 0 次。 [全量 JUnit](../../../../.runtime/v02-20261207/transform/full.xml) · [最终本地组合回归](../../../../.runtime/v02-20261207/transform/local-final.xml) · [最终 Edge 收据](../../../../.runtime/v02-20261207/transform/edge-final/browser-receipt.json) · [独立复算与执行收据](../../../../.runtime/v02-20261207/transform/edge-final/registry-and-execution.json)
