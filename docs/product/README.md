# Data Agent 产品需求索引

**状态：需求讨论基线 · 2026-12-11**

Data Kratos 是 Windows 先行的本地数据分析 Agent，采用可移植的原生 Python 设计，Linux 和 macOS 分别安排后续实机验证。用户在自己的电脑启动应用，可用本机浏览器完成对话、数据上传、分析、查看表图与证据及下载。会话、数据处理、证据和正式交付由本机 Agent 管理，模型通过宿主按用户配置的模型连接调用。VP 保分析价值与证据，IC 保原问及必要澄清，CP 保实际答复的完整、专业和可见。 [客户端 PRD](clients-and-artifacts.md#本地启动与浏览器交互)

按要改的功能查阅下表。规范行为由对应 PRD 维护，技术实现和测试从同项目的设计文档进入。

本项目独立交付。旧项目提供源码分析、样本及需求追溯材料。本项目的历史、证据和产物读回按自身的产品合同验收。[产品决定](decisions.md#变更记录)

Windows 首链已于 12 月 7 日按 `80289f4` 完成 T15 签收。版本目标、各 PRD 的功能归属、首链后真实模型专项和 V0.3 验收顺序均维护在路线图。 [T15 签收记录](../design/first-runnable-chain-verification.md#t15-签收2026-12-07) · [版本路线图](roadmap.md) · [V0.2 开发计划](../design/v0.2-development-plan.md)

V0.3 Windows 已完成整版签收，后续独立复评的 18 项修复均已关闭。V0.4 已接收上版性能记录及试验夹具，按任务计划从数据概况的正常上传与提问路径开工。[V03-17 签收](../design/evidence/v0.3-preflight/V03-17-signoff-2026-12-10.md) · [独立复评](../design/v0.3-review-analysis-and-fix-checklist.md#修复清单与下一版衔接) · [V0.4 开工入口](../design/v0.4-development-plan.md#什么时候开始)

| 要开发的功能 | 需求文档 | 配套设计 |
| --- | --- | --- |
| 咨询、混合目标、必要澄清及一次恢复 | [请求理解与必要确认](requests-and-confirmation.md) | [请求与会话流程](../design/functional-design.md#31-请求工具与会话) |
| 上传、个人数据区、跨会话引入、SQL、清洗、变换及数据导出 | [数据接入、读取与处理](data-sources-and-operations.md) | [数据操作路径](../design/functional-design.md#32-数据操作方法证据与建议) |
| 描述分布、漏斗、Cohort、比较、贡献分解及多来源 | [探索、趋势与多源分析](exploratory-analysis.md) | [通用计算](../design/module-design.md#21-通用计算) |
| 相关、A/B、DID、因素与因果边界 | [统计检验、关联与因果](statistical-inference.md) | [V0.5 模块与算例](../design/v0.5-development-design.md) · [任务与试验](../design/v0.5-development-plan.md) |
| 回归、分类、SHAP、分群、预测、拟合与模拟 | [建模、预测、拟合与情景模拟](modeling-and-forecasting.md) | [方法扩展](../design/module-design.md#6-模块扩展的承接位置) |
| 原件、证据、竞争假设及两类建议 | [证据、竞争假设与分析建议](evidence-and-insights.md) | [证据生成与流转](../design/module-design.md#3-证据的生成与流转) |
| 工具调用、通用计算、预算、排队、停止和恢复 | [工具执行与运行控制](execution-and-control.md) | [模型工具面](../design/module-design.md#2-模型工具面) |
| 转题、续问、压缩、换版、分支与冷读 | [上下文、连续会话与历史](context-and-sessions.md) | [会话与上下文](../design/module-design.md#5-会话运行上下文与客户端) |
| 精确引用、一次审核、正式保存与止损 | [可信发布、正式保存与止损](trusted-publication.md) | [分析与发布衔接](../design/module-design.md#4-分析与发布的接缝) |
| Web、CLI、SDK、设置、图表及实际文件 | [呈现、客户端与图和数据文件](clients-and-artifacts.md) | [可信交付及界面](../design/functional-design.md#33-可信交付及界面) |

[功能设计](../design/functional-design.md) · [架构设计](../design/architecture-design.md) · [模块及首条验证链](../design/module-design.md) · [待确认的跨功能决定](decisions.md)

[LLM 客户端设计讨论](../design/llm-client-design.md) · [参考项目对照与待讨论改进](../design/reference-design-review.md)

## 范围边界

开放语义、语言与审核边界适用于十份 PRD 的新开发和故障回退。新增功能应说明主模型的任务、宿主的确定性检查和审核的触发及输出。已有规则以各功能 PRD 为准。 [请求语义](requests-and-confirmation.md#开放语义的责任边界) · [对话与界面](clients-and-artifacts.md#对话语言界面语言与数据格式) · [审核职责](trusted-publication.md#一次审核的流程与判据)


保真实分析、受控读取与数据操作、证据及竞争假设、必要确认和准确历史。图和数据文件、受版本控制的静态方法材料、按名称建立项目、无项目会话和调整归属、模型设置与 CLI 继续覆盖。本地个人数据区覆盖已上传分析文件的列表、预览和显式跨会话引入。[个人数据区需求](data-sources-and-operations.md#本地个人数据区)

V0.4 交付本机个人报告。用户将一轮正式答复另存为独立报告，可在个人数据区找回、改标题、删除并导出 HTML、Markdown 或 PDF。V0.3 提供留存依赖与渲染样件。整段会话导出、独立工作台、通用远程 MCP、动态 Skills、自动长期记忆、知识／规则服务、通用待办和通用文件编辑仍在退出范围内。在线产品的账号、报告、权限与留存沿 SaaS 讨论推进。[本机报告范围](saved-reports-discussion-draft.md#首版范围) · [SaaS 讨论稿](saas-discussion-draft.md)

本机用户可在源文件删除、会话绑定移除或授权撤销后继续查阅已交付的分析结果，包括订单明细、图表和证据。重新打开原文件或补查未交付数据须有可用且获准的来源。 [历史结果的保留与删除](context-and-sessions.md#已交付分析结果的保留与删除)

## 文档同步与验收

从[V0.3 开发前试验执行单](../design/v0.3-preflight-experiments.md)接手首批方法、连续历史和多源试验。[版本计划](../design/v0.3-development-plan.md#开发前试验交接)追踪执行与复验，[设计变更表](../design/v0.3-development-design.md#试验反馈与功能设计变更)记录通过试验具体完善了哪些功能。后续各版承接项见[路线图](roadmap.md#v04-至-v10-验证时点)。

[打开 V0.3 独立网页版需求文档](data-kratos-v0.3-prd.html)，可按用户旅程查看本版需求、原型、换盘判据及阶段验收任务。
V0.3-A 本地日常使用、V0.3-B 连续会话与可信结果、V0.3-C 多源分析与复现分别签收，最终候选联验三段旅程。[A 向 B 交接的答卡与运行断点](../design/v0.3-development-design.md#答卡恢复的断点与见证) · [各阶段范围、依赖与验收](roadmap.md#v03-验收顺序)。已确认的前端技术与本机接入边界沿架构设计。 [客户端 PRD](clients-and-artifacts.md#v03-桌面-web-三条路径) · [开发计划](../design/v0.3-development-plan.md) · [详细设计](../design/v0.3-development-design.md) · [本机部署](../design/architecture-design.md#v03-本机-web-部署与边界)
每份功能 PRD 用修改记录、背景与价值、用户故事及需求范围、详细功能需求组织内容。用户故事对应具名验收场景，原需求编号和历史资料从各文末追溯。

功能更新时先改对应 PRD 的可观察行为、异常及判据。影响跨功能承诺时，同时更新受影响的 PRD、设计或[跨功能决定](decisions.md)，用链接指向负责文档。接口、流程或故障处理的实现改动落在[架构设计](../design/architecture-design.md)和[模块设计](../design/module-design.md)。

原 180 项 VP／IC／CP、77 项能力、12 项上下文原例及其历史出处见[追溯入口](../traceability/README.md)。正式验收按同一冻结候选关联原问、有效历史、实际工具、独立判据和用户最终所见。离线、实际浏览器和真实模型结果各按观察范围记录。已批准退出具名保留，局部证据按实际范围验收。
