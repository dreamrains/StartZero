# 原需求与能力追溯

新项目的现行行为由[功能 PRD](../product/README.md)维护。以下对照保存原输入、方法模式、独有见证、批准退出与原始出处，供设计、实施与验收核对。历史状态只对应原候选。

| 原范围 | 新项目内的追溯入口 |
| --- | --- |
| VP 84 项 | [分析价值保留](vp.md) |
| IC 56 项 | [原问对齐与必要确认](ic.md) |
| CP 40 项 | [回复内容与发布](cp.md) |
| 原 77 项能力与公开模式 | [能力与接口对照](capabilities.md) |
| 原 C01—C12 | [上下文与多轮会话原例](conversation-cases.md) |

## 原机制替代

| 变更 | 用户依据 | 当前替代与保证变化 | 原行为关联 |
| --- | --- | --- | --- |
| G01 直授与真实守卫 | A01／A04 | 独立C14及语义来源／方法／字段／参数／成员政策退出；真实身份／隔离／工具参数和必要卡保。自然语言同轮用途转主模型保证 | IC-S／R、VP-I／B及原权限相关例；旧自然语言禁B等不能签硬拒通过 |
| G02 数量与表达式 | A02／C02 | 自由数字进原审核；可选引用和六种一层派生保精确，通用嵌套／假设尺度／确定性下界证明退出 | VP-N、CP-AC22—29；错量级／单位／百分点仍独立失败 |
| G03 完整性 | A07 | 语义义务账本、必要范围和默认必答选品退出；审核对照原问，独立完整性oracle不减 | VP-E、CP-AC08—21；工具成功／账本answered不代原问 |
| G04 局部保留 | C02／C03 | 未改块原样、同次有限纠正，句级最小删除／机械跨块依赖退出 | VP-S／N、CP-AC29；仍核条件／否定组合 |
| G05 自动挽救 | C02 | B、数字repair、容量作者、默认审核后主模型重写退出，草稿／原件及真实未完成保 | IC-Q08、VP-S／B、CP-AC29／38；工具既有合法技术修正仍沿原循环预算 |
| G06 分支与披露 | A03—05 | 历史分支替业务事务回滚，逐成员披露证明退出。允许用户可读过程和真实阶段结果，正文候选及控制信息留内部，正式答复保存后可见，过程默认折叠。保真事务和当前访问 | IC-L、IC-B05、CP-AC01—07／36；旧许可／卡不复活，按 2026-12-03 修订核公开过程 |
| G07 外围介质 | 既有批准范围／C01 | 原工作台、知识／规则服务／索引及直接导出会话或原始答复的入口退出。正文、证据、真实图和数据下载及文件说明保留。V0.4 从正式答复另存独立个人报告后导出，按 [AC-REPORT](../product/saved-reports-discussion-draft.md#验收标准) 单独验收 | VP-U01—08／B03、CP-AC33—37及原77受影响入口，退出不标PASS |
| G08 推理配置 | C04 | 完善用户可填写、保存和实际传参，不扩性能对照／自动档位 | PROD-X01、正常模型配置用户链；不改当前在测默认 |

硬停止后的具体行为按较新的[可信发布与止损](../product/trusted-publication.md#硬停止与故障)。

## 历史来源

旧仓库审阅基线是 data-agent cdb09c3f8c96b064d07da83270ec00403603031c。表中 SHA-256 标识本次实际读取的文档，包括拆分前的工作区草案。相对链接指向同级目录里的旧项目原件。

| 原始资料 | SHA-256 |
| --- | --- |
| [新项目拆分前 PRD](../../../data-agent/docs/audit/2026-12-04-new-project/product-requirements.md) | b10d4d7a28256ccaba4e926a0b1357b8b6b8fef8cb44a1354acfe13a4c45f7c3 |
| [产品行为及精确方法与容量](../../../data-agent/docs/product/data-agent-product-requirements.md) | 7e08b055ddcafecf6582fa103f510d9b92e4a03e6cfaa0af956818b26460fde5 |
| [上下文与多轮 PRD](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md) | 73891db484e4acf5f3052e27b093b9cb6a1b3d249dafaae3ad4283bfd2f04082 |
| [可信回答与发布 PRD](../../../data-agent/docs/product/trusted-answer-publication-requirements.md) | 44cc81a83c3d81451c7d63734991a9294575f8a3554a5f056b1262fe7467f258 |
| [原 180 项逐项追溯](../../../data-agent/docs/superpowers/validation/2026-12-03-vp-ic-cp-delivery-trace.md) | 88e3175527504c105d17648350a8602b6d248897b4fb335e71d042b1eb5370e1 |
| [统一验收与 G01—G08](../../../data-agent/docs/superpowers/validation/2026-09-30-trusted-answer-pipeline-acceptance.md) | 9739ad99527cd70b05a2000d8bfb091b5e1e2757b5d9c49fcae1183d8b661969 |
| [原 77 项能力](../../../data-agent/docs/audit/2026-10-10-capability-coverage.md) | 065b2df85ddeabaa72b3e62e577ccfb28fc21cda19d4be5cc658c79b70041701 |
| [2026-12-04 缺图裁决](../../../data-agent/docs/superpowers/specs/2026-12-04-q17-prewrite-chart-decision.md) | 14e9af62887c608f6753672a84f439a303cddf456f4912dcfac6fa9ffee85d15 |
| [2026-12-04 会话持久化规格](../../../data-agent/docs/superpowers/specs/2026-12-04-q17-session-persistence-execution-design.md) | 6c8bb4d9d869d9195cf8b9e99b62e5ac665140c5b88ce63ec7e602db5367b500 |
| [验收测量及真实环境规程](../../../data-agent/docs/testing/acceptance-control-routes.md) | 3d9d80b15dfb79be840de1eb0b85b36a58c40e11ae31f3df0118de2300ebfe56 |
