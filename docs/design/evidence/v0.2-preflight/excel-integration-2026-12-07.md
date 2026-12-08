# V02-15 首批 Excel 联调冻结

2026-12-07，Windows。本地 HTTP 与 Microsoft Edge 各通过 8 项正常入口联验，定向回归 39 项通过。候选源代码和测试树与 V02-14 的见证一致。本轮真实 Provider 调用 **0 次**。 [本地定向回归](../../../../.runtime/v02-20261207/excel-integration/focused.xml) · [候选与收据摘要](../../../../.runtime/v02-20261207/excel-integration/candidate.json)

## 原件、说明和独立复算

沿用 T15 获准本地联调的真实原件，SHA-256 与历史登记一致。本轮直接上传原始 `.xlsx` 字节。独立预期在测试前由 ZIP／XML 读取器从工作簿复算，保留所选工作表、单元格范围、实际行列、公式缓存、时间窗口、逐期有效及排除计数、自然月合计、观测日和最高月差值。9 个月份、观测天数、逐月合计及最高月差值与 T15 冻结记录对齐。真实文件名、日期和业务金额留在本地收据。 [T15 样本口径](../../first-runnable-chain-verification.md#获准联调的真实样本) · [独立复算与原件身份](../../../../.runtime/v02-20261207/excel-integration/expected.json)

## 逐项复验

| 验证项 | 结果 | 收据 |
| --- | --- | --- |
| 合成 XLSX 选表和预览 | 从多表工作簿选择「订单」。上传及预览的工作表、SHA、精确源版、表头和首行与独立读取一致。提交行粒度及金额说明，登记修订 1。 | [浏览器选表与预览](../../../../.runtime/v02-20261207/excel-integration/edge-second/synthetic-source.png) |
| 合成两期及不完整末期 | `compare.periods@2` 算得前期 30 元、后期 70 元、差 40 元，相对变化以 30 元为基期分母。后期窗口 3 日，实际观测 2 日，明示采集截止和空白金额。 | [两期执行和正式答复](../../../../.runtime/v02-20261207/excel-integration/local-second/receipt.json) |
| 真零、坏值、缺失与无观测 | 既有合成边界夹具的基期保真零。后期包含一个空白、一个坏值及一个未观测日，后期合计、差和相对变化均为未知。 | [边界结果](../../../../.runtime/v02-20261207/excel-integration/edge-second/receipt.json) |
| 说明修订与换版 | 合成 v1 确认修订 2 后，坏文件换版返回 `400`，v1 仍可读。合法换版沿同一文件身份生成 v2，旧首笔 10 元、新首笔 99 元。旧答与执行仍沿 v1 和说明修订 1。Edge 个人文件区可显式选 v1 预览。 | [个人文件预览](../../../../.runtime/v02-20261207/excel-integration/edge-second/synthetic-version.png) · [源版与执行血缘](../../../../.runtime/v02-20261207/excel-integration/edge-second/registry-and-usage.json) |
| 获准原件直接导入 | 两端以同一原始 `.xlsx` 直接上传。唯一可读工作表自动登记，实际 248 行、13 列。预览逐格对比独立读取的前三行。确认行粒度为每日一条记录，日期为年月日原文，货币单位留空。 | [真实原件预览](../../../../.runtime/v02-20261207/excel-integration/edge-second/approved-preview.png) · [本地精确源版](../../../../.runtime/v02-20261207/excel-integration/local-second/receipt.json) |
| 完整分析、一次审核及图表 | `convert.types@1` 登记日期转换结果。`compare.periods@2` 和实际月度汇总均绑定该结果。两期独立核对金额及观测覆盖。九个月逐点一致，末月只观测 3 日。最高观测月差登记为派生值，一次审核取得完整正式答复。图、底表和 HTML 的原引用一致，说明保留末期范围与未确认单位。 | [执行与用量](../../../../.runtime/v02-20261207/excel-integration/edge-second/registry-and-usage.json) · [实际审核输入](../../../../.runtime/v02-20261207/excel-integration/edge-second/approved-review-input.json) · [趋势图](../../../../.runtime/v02-20261207/excel-integration/edge-second/approved-chart.png) |
| 已登记结果的三格式下载 | 原月表生成 CSV、XLSX、JSON，文件摘要与登记一致。CSV 和 JSON 逐行核对，XLSX 再用独立 OOXML 读取器复算 9 行 4 列。只实际导出一次，新增分析和审核均为零。 | [下载摘要](../../../../.runtime/v02-20261207/excel-integration/edge-second/receipt.json) · [本地 XLSX 对照](../../../../.runtime/v02-20261207/excel-integration/local-second/xlsx-independent.json) · [Edge XLSX 对照](../../../../.runtime/v02-20261207/excel-integration/edge-second/xlsx-independent.json) |
| 重启冷读与原样续问 | 两端同端口重启后旧资格被拒，以新入口读回原答、图与底表及合成旧版，冷读新增派发为零。原样续问两次离线派发，沿原产物，零重算、零审核。 | [重启后的答复](../../../../.runtime/v02-20261207/excel-integration/edge-second/approved-after-restart.png) · [冷读与续问收据](../../../../.runtime/v02-20261207/excel-integration/edge-second/receipt.json) |

## 首次偏离与计量

- 独立读取起初把旧证据中描述日期格式的文字当作了实际列名，修正为原件表头后重新冻结。首次本地回放在保存来源说明后读取了写回响应的错误字段，改从已登记来源详情核对实际说明。Edge 首轮的上传响应体被浏览器调试缓存回收，复验改为核实际上传／选表状态，并从正常授权读面核登记身份。最终本地和 Edge 八项均通过。 [首次本地回放](../../../../.runtime/v02-20261207/excel-integration/local-first/receipt.json) · [首次 Edge 回放](../../../../.runtime/v02-20261207/excel-integration/edge-first/receipt.json)
- 本地、Edge 各 20 次场景脚本派发，另各 1 次设置连接测试。场景派发包括分析 17 次、审核 3 次。真实工作簿主问为分析 7 次、审核 1 次，实际计算 3 次。累计本地输入估算分别为 96,920 和 96,889 token，Provider 用量未知。V02-16 可沿已冻结的授权、窗口和复算取真实模型基线。 [本地逐派发用量](../../../../.runtime/v02-20261207/excel-integration/local-second/registry-and-usage.json) · [Edge 逐派发用量](../../../../.runtime/v02-20261207/excel-integration/edge-second/registry-and-usage.json)
