# V0.3 文件选择器筛选复验

基于 `7e1ff84` 修复 F18。网页文件选择器默认列出 `.csv`、`.tsv`、`.txt`、`.xlsx`、`.json`、`.jsonl`、`.sqlite`、`.sqlite3` 和 `.db`。[独立复评清单](../../v0.3-review-analysis-and-fix-checklist.md)

在 Windows Edge 158.0.4370.61 加载 Python 同源静态包，分别用简中、英文核对实际筛选值。通过浏览器自动化直接提供 `.ndjson`、`.md`、`.xlsm`，三种文件均返回 400 和 `import_format`，页面以当前语言提示支持的扩展名，来源数保持原值。随后将同一份 NDJSON 内容以 `.jsonl` 提交，并将用于 `.xlsm` 对照的工作簿原件以 `.xlsx` 提交。两份来源均登记为 v1，网页读回 `A / 27`、`B / 31`。[浏览器实测](../../../../.runtime/v03-review-verified-8xNNrj/observed.json)

- Edge 完整旅程和 SQLite 长整数专项通过。测试宿主在客户端断开连接时记录了 Windows 套接字日志。
- 来源、Excel、文本格式、SQLite 和同源 Web 的 Python 定向回归 47 项通过。[定向报告](../../../../.runtime/f18-imports.xml)
- Next.js 生产构建和 TypeScript 检查通过。静态清单中 14 个文件逐项核对 SHA-256。清单摘要为 `25b6c8a81144fe46fe4bd240598172d206017c4770e6bafafd31fce6fdc5030c`。
- V04-00 的 E02／E10 既有算例回放通过。[V04-00 回放](../../../../.runtime/f18-v04/observed.json)
