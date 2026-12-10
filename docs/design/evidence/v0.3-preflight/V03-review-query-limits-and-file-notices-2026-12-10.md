# V0.3 查询结果上限与 CSV 缺件提示复验

2026-12-10，Windows。以 `15edc9e` 为起点，复验独立评审指出的两处 F11 固定提示。 [独立复评记录](../../v0.3-review-analysis-and-fix-checklist.md)

| 场景 | 修复与实测 |
| --- | --- |
| SQLite 查询返回 10,001 行 | 英文和简中表单提交同一条查询均返回 404，带 `sqlite_row_limit`，界面显示对应语言的超限提示。两种语言下加 `LIMIT 1` 均返回 200，读回同一行 `[[1]]`。字节上限也返回独立原因。查询在退出时显式关闭游标，避免 Windows 删除临时副本时的文件占用盖过本次错误。 |
| 仅交付 CSV 的正式答复缺件 | 健康状态实际下载 72 行 CSV。单独移走该格式的登记文件后，同一答复的格式及交付项均为 `missing`，交付为 `none`。中英文来回切换后显示相应提示，交付标签“原始明细 · CSV”按原文展示，下载按钮保持禁用。状态检查、语言切换和文件读取新增模型、审核、业务执行和 SQLite 查询均为 0。 |

使用隔离数据、Python 同源静态包和受控模型回包。Next.js 生产构建与 TypeScript 检查通过，清单中的 14 个文件摘要逐个核对一致。静态清单 SHA-256 为 `e1cc3df351b4e1a37b28d59291d1e3e5014b5474d774718c84f7f4c370739cb3`。Edge 158.0.4370.61 旅程记录为 `.runtime/v03-review-verified-9JuWSx/observed.json`。

- SQLite、文件交付、多源签收和模块职责定向回归共 42 项通过。JUnit 位于 `.runtime/v03-review-r6-targeted.xml`。
- Python 全量回归 511 项通过，失败、错误和跳过均为 0。四组 JUnit 位于 `.runtime/v03-review-r6-full/`。
- Edge 完整旅程与 SQLite 长整数专项通过，覆盖参数提交、显示、复制、重启预览和正式分页。
- 修复候选重跑 V04-00 已登记的 E02、E10 夹具。实际分组、父结果身份和清洗换版金额均符合独立预期，记录位于 `.runtime/v04-00-r6-handoff/observed.json`。 [V04-00 基线](../v0.4-preflight/V04-00-baseline-2026-12-10.md)
