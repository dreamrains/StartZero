# V0.3 撤权提示与 SQLite 诊断复验

2026-12-10，Windows。以 `50157a8` 为起点，复验独立评审指出的 F11 两种场景。 [独立复评记录](../../v0.3-review-analysis-and-fix-checklist.md)

| 场景 | 修复与验证 |
| --- | --- |
| 历史答复逐次撤权 | 宿主为本次读回生成的部分不可核对说明及全部不可读的替代正文分别提供状态码，由 Web 按界面语言展示。两次撤权后可见表为 **2 → 1 → 0**，分别进行英中往返切换。撤权前同一答复的原文在两种语言中逐块相同。撤权后的界面检查全程新增模型、审核、业务执行、SQLite 查询均为 0。 |
| SQLite 不存在的列 | 英文、简中使用同一条查询，均收到 400 与 `sqlite_query_failed`，页面和宿主响应保留 SQLite 自身的 `no such column: quantity`。改为现有列后，两种语言均读回 `9007199254740993 / odd`。 |

沿用原有状态码和翻译入口也覆盖本次读回临时生成的文件页缺项及旧文件交付记录缺项，以及 SQLite 宿主生成的超时、不可读、只读设置和应用库限制提示。答复中已保存的说明仍按原文展示。文件页回归对照了提交时已保存的说明与冷读时才生成的同句话。

验证使用隔离数据、Python 同源静态包和受控模型回包。Next.js 生产构建与 TypeScript 检查通过，清单中 14 个文件的 SHA-256 逐一核对一致。静态资源清单 SHA-256 为 `51fe4256739b065eb585449ca0f7f14121c0eef884bac16446fb85cde5a390ad`。

- Edge 158.0.4370.61 完整旅程与 SQLite 长整数专项通过。主旅程记录位于 `.runtime/v03-review-verified-AB8UJx/observed.json`。
- SQLite、审核与读回、文件交付和导入边界的定向回归共 125 项通过。JUnit 位于 `.runtime/v03-review-r7-targeted.xml`。
- Python 全量回归 511 项通过，失败、错误和跳过均为 0。四组 JUnit 位于 `.runtime/v03-review-r7-full/`。
- V04-00 的 E02／E10 既有夹具在修复候选重跑，分组排名、父结果身份和清洗换版金额均符合独立预期。记录位于 `.runtime/v04-00-r7-handoff/observed.json`。 [V04-00 基线](../v0.4-preflight/V04-00-baseline-2026-12-10.md)
