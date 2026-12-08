# V02-12 结果表导出与下载验证

2026-12-07，Windows。正常请求用 `run_analysis(mode="export")` 绑定已经登记的表或精确源版，按用户所选格式生成文件，省略时沿用 CSV。文件沿现有 `results/{ref}/files/{fmt}` 下载。每种格式独立保文件名、媒体类型、摘要、父表和状态。JSON 导出带版本及范围，正常 JSON 上传只读取其 `columns` 和 `rows`。旧已登记表沿用原授权 CSV 下载入口。 [开发设计](../../v0.2-development-design.md#v02-12-与-v02-13-真实导出和可信图) · [VP-I02](../../../traceability/vp.md)

## 只导出与文件一致性

以固定 `operations.tsv` 的 V02-08 清洗结果为父表。先以标准库读取 TSV 并独立复算实际行列，再分别读回浏览器下载的 CSV、Excel 工作表原件和 JSON。五列按原顺序为 `id`、`group`、`amount`、`stamp`、`note`，六行的 ID 为 `001` 至 `006`。金额序列为 0、空、0、空、空、4，制表符和换行文本仍在各自原单元格。Excel 为 `A1:E7`，ID 是文本、金额是数值或空单元格，六个时间戳是真实日期时间单元格。JSON 保留数字、文本、ISO 时间戳和 `null`，重新上传后同样交回原五列六行。对照精确源版、父表、每个下载的声明及字节 SHA，全部一致。 [本地三格式收据](../../../../.runtime/v02-20261207/table-export/local-final/test_export_only_reuses_saved_0/receipt.json) · [浏览器独立复算及原件核对](../../../../.runtime/v02-20261207/table-export/edge-final/registry-and-downloads.json)

| 验证项 | 结果 | 收据 |
| --- | --- | --- |
| VP-I02 原问 | 「不要报告，只导出这张表。」经真实页面提交。默认生成 CSV，答复无分析正文，只有有效文件入口。 | [本地默认格式](../../../../.runtime/v02-20261207/table-export/local-final/test_only_export_without_named0/receipt.json) · [Edge](../../../../.runtime/v02-20261207/table-export/edge-final/browser-receipt.json) |
| 显式三格式 | 同一原表生成 CSV、XLSX、JSON，浏览器各取得实际附件。每次请求记录 1 个导出效果、0 次新增分析执行和 0 次审核。浏览器刷新及重启后从同一答复取回文件，文件摘要保持一致，新增派发 0 次。 | [实际 CSV](../../../../.runtime/v02-20261207/table-export/edge-final/exported.csv) · [实际 XLSX](../../../../.runtime/v02-20261207/table-export/edge-final/exported.xlsx) · [实际 JSON](../../../../.runtime/v02-20261207/table-export/edge-final/exported.json) |
| 精确源版与类型 | 直接导出固定合成 JSON 源版，保其 SHA。Excel 将前导零文本和以等号开头的普通文本存为文本，真零和布尔值仍为原生单元格类型。 | [本地源版收据](../../../../.runtime/v02-20261207/table-export/local-final/test_export_direct_source_keep0/receipt.json) |
| 旧 CSV | 复用 V02-09 已登记的旧分组结果和旧下载地址，HTTP 200，响应字节与当时 Edge 下载的 CSV 完全相同。 | [旧链接收据](../../../../.runtime/v02-20261207/table-export/legacy/receipt.json) |

## 导出和下载故障

| 验证项 | 实际反馈与独立产物 | 收据 |
| --- | --- | --- |
| XLSX 渲染、JSON 写入错误 | 同一导出请求只交付成功的 CSV，正式读面展示两个对应的失败原因。失败格式的直接下载均返回 HTTP 500 `ExportFailed`，无附件响应。先前已经成功的 XLSX、JSON 和原表 CSV 仍可读。 | [本地逐格式反馈](../../../../.runtime/v02-20261207/table-export/local-final/test_export_failures_are_per_f0/receipt.json) · [Edge 页面](../../../../.runtime/v02-20261207/table-export/edge-final/format-failure.png) |
| 下载连接中断 | 浏览器显示实际下载错误。恢复连接后从同一链接下载，SHA 与原登记一致。 | [失败页面](../../../../.runtime/v02-20261207/table-export/edge-final/download-failure.png) · [重试收据](../../../../.runtime/v02-20261207/table-export/edge-final/browser-receipt.json) |
| 正式提交后通知失效 | 注入通知错误后，正常请求读面仍从同一已提交答复取得原文件。浏览器和本地均可读回。 | [本地通知故障](../../../../.runtime/v02-20261207/table-export/local-final/test_current_permissions_corru0/receipt.json) · [Edge 执行记录](../../../../.runtime/v02-20261207/table-export/edge-final/registry-and-downloads.json) |
| 摘要损坏、跨会话、撤权 | 本地损坏 XLSX 原件后，该格式返回 HTTP 409 `Corrupt`，JSON 仍可读。跨会话请求返回 403。源版撤权后，旧表及三个新下载地址均按当前权限拒绝，页面收回受影响的文件。 | [本地授权与摘要](../../../../.runtime/v02-20261207/table-export/local-final/test_current_permissions_corru0/receipt.json) · [Edge 撤权收据](../../../../.runtime/v02-20261207/table-export/edge-final/browser-receipt.json) |

首轮 XLSX 独立读取发现末列为空时，流式工作表读取器将该行读短。改为在 XLSX 保存中保留整表的行列范围，复验得到 `A1:E7`。原 Python 回归的工具枚举断言也已更新，以核现有入口新增的导出分支。 [首轮 JUnit](../../../../.runtime/v02-20261207/table-export/local-first.xml)

兼容性回归发现，将摘要损坏统一映射为 HTTP 409 会改变 V02-07 原件字符分页的 HTTP 400。已把 409 限定在结果下载入口，两个读面继续返回各自原有的错误详情。 [首次全量收据](../../../../.runtime/v02-20261207/table-export/full.xml)

最终 Windows 全量回归按三个不重叠的分组运行，262 项全部通过，另有定向回归 29 项通过。Ruff 和 `git diff --check` 通过。Edge 回放共有 12 次脚本派发，含连接测试 1 次、前置登记父表 3 次、4 个导出场景各 2 次。真实模型调用为 0。 [最终全量 JUnit](../../../../.runtime/v02-20261207/table-export/verified-all.xml) · [定向 JUnit](../../../../.runtime/v02-20261207/table-export/local-final.xml) · [Edge 完整收据](../../../../.runtime/v02-20261207/table-export/edge-final/browser-receipt.json) · [按次回放日志](../../../../.runtime/v02-20261207/table-export/edge-final/dispatches.jsonl)
