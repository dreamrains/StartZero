# V02-06 TSV、JSON 和 JSONL 导入验证

2026-12-07，Windows 与 Edge 158.0.4370.61。沿用 V02-05 的上传、预览、来源说明、版本登记和条件换版。JSON 支持对象数组和共同位置索引的等长列数组。JSONL 每个非空物理行读一个对象，预览显示原文件行号。嵌套对象和数组按结构显示，需要对其执行标量方法时先显式提取字段或转换。保留原件字节，登记 `delimited@1`、`json@1` 或 `jsonl@1`。 [开发计划](../../v0.2-development-plan.md#开发任务) · [数据接入设计](../../v0.2-development-design.md#v02-05-与-v02-06-导入选择工作表和说明)

## 正常入口与失败换版

登记方法 `describe.numeric@1` 通过实际分析入口执行。独立复算直接用标准库读取实际上传字节，再按原件 SHA、文件版本和结果引用核对持久回执。

| 样本 | 上传、预览和实际分析 | 失败换版和冷读 | 逐项收据 |
| --- | --- | --- | --- |
| `operations.tsv` | 6 行。BOM、中文、引用内制表符和换行、尾随空字段均保留。金额有效 3，缺失 2，坏值 1，零值 2，中位数 0。浏览器还核了单元格实际换行。 | 坏编码返回 400。原指针和说明仍有效，随后换到 v2。重启可读原表与原答。 | [本地](../../../../.runtime/v02-20261207/text-formats/local-check/test_normal_text_import_analys0/receipt.json) · [Edge 失败现场](../../../../.runtime/v02-20261207/text-formats/edge-readback/operations-failed-replace.png) |
| `records.json` | 3 行。字段按首次出现排为 `name`、`amount`、`flag`，数值 `0`、布尔 `false`、显式 `null` 和缺键逐项核对。有效 1，缺失 2，中位数 0。另验嵌套对象与数组正常显示。 | 本地混合记录数组报告第 2 条记录须为对象。Edge 重复键定位到 `amount`。两路均返回 400 并读回 v1，随后换到 v2。 | [本地](../../../../.runtime/v02-20261207/text-formats/local-check/test_normal_text_import_analys1/receipt.json) · [Edge 失败现场](../../../../.runtime/v02-20261207/text-formats/edge-readback/records-failed-replace.png) |
| `columns.json` | 等长列数组正常登记，预览为「线上，0」「门店，空」。有效 1，缺失 1，中位数 0。带列名的零行表返回明确空表。 | 长度不一致返回 400，指出问题列和实际／预期长度。原版保留，合法文件可换版。 | [本地](../../../../.runtime/v02-20261207/text-formats/local-check/test_normal_text_import_analys2/receipt.json) · [Edge 失败现场](../../../../.runtime/v02-20261207/text-formats/edge-readback/columns-failed-replace.png) |
| `conversion.jsonl` | 2 条记录。实际保留文本 `"0"`、中文后缀、布尔、数值和缺失。带 BOM、CRLF 和空行的 Edge 原件显示物理行 **2、4**。`date` 按原始数字分析，有效 2、缺失 0，中位数 **20,235,229**。 | `bad-record.jsonl` 第 2 行重复 `amount`，整次替换返回 400，旧版保留。合法换版后服务重启仍可读到原答。 | [本地](../../../../.runtime/v02-20261207/text-formats/local-check/test_normal_text_import_analys3/receipt.json) · [Edge 失败现场](../../../../.runtime/v02-20261207/text-formats/edge-readback/conversion-failed-replace.png) |

四条 Edge 主流程均通过。每次失败换版后再次读取当前别名都得到相同的 v1 预览，合法换版后得到同一个文件 ID 下的 v2，四份正式答复重启后沿原身份读回。13 次脚本派发包含 1 次设置连接和 4 次请求各自的分析、成文、审核。真实模型调用 0 次。 [Edge 完整收据](../../../../.runtime/v02-20261207/text-formats/edge-readback/browser-receipt.json) · [独立复算、登记和执行收据](../../../../.runtime/v02-20261207/text-formats/edge-readback/registry-and-execution.json) · [脚本派发](../../../../.runtime/v02-20261207/text-formats/edge-readback/dispatches.jsonl)

首轮 Edge 脚本在答复带证据链接时使用了过严的文本匹配，随后误把 TSV 混有坏值的金额列预期成数值类型。已按实际答复结构和现有 TSV 类型推断修正断言，完整重跑。最终回放无业务偏离。TSV 的实际计算继续区分可转数值、缺失和坏值。

## 本地补充复验

定向测试和导入守卫共 24 项通过。补验 TSV 的 GB18030、JSON 的嵌套重复键与空记录、JSONL 的物理行号和分页、坏编码、坏语法、非对象行、不可识别列，以及结构列被标量方法拒绝时无执行登记。没有可识别列的空文件返回具体原因。 [本地 JUnit](../../../../.runtime/v02-20261207/text-formats/local-check.xml)

首次全量的两处偏离分别是旧 CLI 冷读测试按 UTF-8 读取系统代码页输出，以及 Excel 重送测试对同一内容重新生成工作簿，碰到 ZIP 时间戳变化导致原件不同。全量在 UTF-8 测试环境复跑 **230 项通过**。另让 Excel 重送测试复用首发字节，修订后的文本格式、Excel、T01 和导入守卫组合回归 **33 项通过**。 [首次全量收据](../../../../.runtime/v02-20261207/text-formats/full.xml) · [UTF-8 全量收据](../../../../.runtime/v02-20261207/text-formats/full-utf8.xml) · [组合回归收据](../../../../.runtime/v02-20261207/text-formats/regression.xml)
