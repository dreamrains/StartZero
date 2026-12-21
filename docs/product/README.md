# Data Kratos 产品需求索引

[05B 评审后第三优先级](decisions.md#v08-05b-评审后第三优先级)及三组共十七项已授权实施验证。[业务验收](business-acceptance.md#05b-评审后第三优先级) · [开发顺序](../design/v0.8-development-plan.md#05b-评审后第三优先级) · [验证安排](../design/v0.8-validation-plan.md#05b-评审后第三优先级) · [离线阅读](data-kratos-prd.html#v08-05b-priority3)

2026-12-21 · [05B 独立评审后第一优先级五项](decisions.md#v08-05b-评审后第一优先级)已纳入本轮整改，网页等待采用方案 A。V0.8 仍未通过，本轮已授权实施和验证。[业务验收](business-acceptance.md#05b-评审后第一优先级) · [离线阅读](data-kratos-prd.html#v08-05b-priority) · [验证计划](../design/v0.8-validation-plan.md#05b-评审后第一优先级)

2026-12-21 · [05B 独立评审后第二优先级六项](decisions.md#v08-05b-评审后第二优先级)已纳入本轮整改，建议顺序为 4 → 3 → 2 → 1 → 5 → 6。[业务验收](business-acceptance.md#05b-评审后第二优先级) · [离线阅读](data-kratos-prd.html#v08-05b-priority2) · [开发计划](../design/v0.8-development-plan.md#05b-评审后第二优先级) · [验证计划](../design/v0.8-validation-plan.md#05b-评审后第二优先级)

**2026-12-19 · 十一份专项 PRD 评审版**　[离线 HTML 阅读版](data-kratos-prd.html) · [总纲](product-requirements.md) · [正式路线图](roadmap.md) · [产品决定与待议事项](decisions.md)

2026-12-20 · [整审不可用时的表格暂扣决定](decisions.md#v08-整审不可用时的独立交付)已确认。

2026-12-21 · V08-05A 验收执行完成，V0.8 未通过。05B 已确认[审核依据与实际交付五项](decisions.md#v08-05b-审核依据与实际交付)、[计算事实与审核对照七项](decisions.md#v08-05b-计算事实与审核对照)、[计算与等待六项](decisions.md#v08-05b-计算与等待)，均列入[开发计划](../design/v0.8-development-plan.md#05b-已确认的五项整改)及[定向验证](../design/v0.8-validation-plan.md#05b-定向复验)。[实施证据与遗留](../design/evidence/v0.8-progress.md#05b-分项整改与定向验证)。

**V0.8 执行入口**　[独立封存回执](../design/evidence/v0.8-progress.md#独立封存回执) ·　[量化验收](business-acceptance.md#v08-量化验收) · [基线复核](../design/evidence/v0.8-progress.md#01e-独立复核) ·　[基线与验收](business-acceptance.md#v08-基线与正式验收) · [详细开发计划](../design/v0.8-development-plan.md#执行顺序与完成标准) · [题库和试验](../design/v0.8-validation-plan.md) · [回到讨论的节点](../design/v0.8-development-plan.md#何时回到讨论)

总纲负责产品定位、长期方向和通用责任。下列十一份专项是开发和验收的详细依据，继续保留原编号、反例和方法边界。路线图负责首次交付和回归，开发计划负责试验、次序和实际证据。后续裁定按明确的适用范围同步到对应专项。若发现仍有冲突，先交产品负责人决定。

| 阶段 | 当前入口与范围 |
| --- | --- |
| V0.3 | 原 Windows 签收保留。统一复评暂停，冻结 U已选为工程起点，未新增签收。 |
| V0.4 执行 | [完成标准](business-acceptance.md#v04-完成标准) · 逐题核对单 · 收尾开发计划 · 后续任务与验收 · [职责决定](decisions.md#2026-12-16-v04-计算与分析职责) · [模块分工](../design/module-design.md#32-从业务决定到正式交付) · [技术债清单](../design/v0.4-debt.md) · 试验设计 |
| V0.4 交付范围 | [引用与正式交付](trusted-publication.md#v04-引用与正式交付) · [交付范围复核](business-acceptance.md#交付范围复核) · S5 定向修复计划 |
| V0.4 设计与历史 | 六项职责决定及验收 · 三专题历史记录 · 整体设计 · 首批任务 · 单因素试验方案 · 五项取舍 · 实施交接 |
| V0.4、V0.5 | [日常分析开发计划](../design/v0.4-development-plan.md) · [统计与研究设计计划](../design/v0.5-development-plan.md) |
| V0.5 至 V1.0 | [连续开发与交接](roadmap.md#方法开发与整体优化) · [V0.8 架构与分析质量](../design/v0.6-v1.0-development-plan.md#v08-架构审核与分析质量) · [V0.9 专业交付](../design/v0.6-v1.0-development-plan.md#v09-专业交付复核与用户控制) |
| V0.6 至 V1.0 | [建模、预测、专业交付和整体验收计划](../design/v0.6-v1.0-development-plan.md) · [业务场景](business-acceptance.md) |
| 全版本 | [测试清理与性能计划](../design/test-maintenance-and-performance.md) · 历史性能 · 新旧需求对照 · 分期与原需求 |

查看当前实现时，从完整产品差距评估进入逐项实现对照和八个参考项目的模型用数与权限调研。其中的改动和试验属于建议。

## 专项资料

| 功能领域 | 专项需求 | 既有设计 |
| --- | --- | --- |
| 咨询、混合目标、必要澄清及一次恢复 | [请求理解与必要确认](requests-and-confirmation.md) | [请求与会话流程](../design/functional-design.md#31-请求工具与会话) |
| 上传、个人数据区、跨会话引入、SQL、清洗、变换及数据导出 | [数据接入、读取与处理](data-sources-and-operations.md) | [数据操作路径](../design/functional-design.md#32-数据操作方法证据与建议) |
| 描述分布、漏斗、Cohort、比较、贡献分解及多来源 | [探索、趋势与多源分析](exploratory-analysis.md) | [通用计算](../design/module-design.md#21-通用计算) |
| 研究设计、功效、统计比较、非劣效与等效、相关、DID 和统计回归 | [统计检验、关联与因果](statistical-inference.md) | [V0.5 模块与算例](../design/v0.5-development-design.md) · [任务与试验](../design/v0.5-development-plan.md) |
| 回归、分类、SHAP、PDP、ICE、RFM、聚类、PCA、预测、通用拟合与模拟 | [建模、预测、拟合与情景模拟](modeling-and-forecasting.md) | [预测与分群设计](../design/v0.6-development-design.md) · [通用拟合设计](../design/v0.7-development-design.md) · [时间序列设计](../design/v0.7-development-design.md#时间序列预测) · [情景求解设计](../design/v0.7-development-design.md#情景模拟与方案求解) · [决策设计](../design/v0.7-development-design.md#多目标优化与不确定性决策) · [方法扩展](../design/module-design.md#6-模块扩展的承接位置) |
| 原件、证据、竞争假设及两类建议 | [证据、竞争假设与分析建议](evidence-and-insights.md) | [证据生成与流转](../design/module-design.md#3-证据的生成与流转) |
| 工具调用、通用计算、预算、排队、停止和恢复 | [工具执行与运行控制](execution-and-control.md) | [模型工具面](../design/module-design.md#2-模型工具面) |
| 转题、续问、压缩、换版、分支与冷读 | [上下文、连续会话与历史](context-and-sessions.md) | [会话与上下文](../design/module-design.md#5-会话运行上下文与客户端) |
| 精确引用、一次审核、正式保存与止损 | [可信发布、正式保存与止损](trusted-publication.md) | [分析与发布衔接](../design/module-design.md#4-分析与发布的接缝) |
| Web、CLI、SDK、设置、图表及实际文件 | [呈现、客户端与图和数据文件](clients-and-artifacts.md) | [可信交付及界面](../design/functional-design.md#33-可信交付及界面) |
| 复算、两表对账、质疑、纠错与影响说明 | [分析复核、对账与纠错](analysis-reconciliation.md) | 复评用例 · V0.4 实施范围 |

[功能设计](../design/functional-design.md) · [架构设计](../design/architecture-design.md) · [模块及首条验证链](../design/module-design.md) · [待确认的跨功能决定](decisions.md)

[LLM 客户端设计讨论](../design/llm-client-design.md) · [参考项目对照与待讨论改进](../design/reference-design-review.md)

## 范围边界

产品以本地个人使用为当前背景。Windows 先行，其他平台以实际环境验证为准。保留[个人数据区](data-sources-and-operations.md#本地个人数据区)、[处理与复核](product-requirements.md#交付与复核)及[专业分析](product-requirements.md#调查与决策)的用户目标。本地运行与允许向外部模型发送哪些材料分别决定。

[业务知识积累](product-requirements.md#哪些认识可以沿用)、[重复分析与明确启用的监测](product-requirements.md#重复分析与监测)、独立分析工作和跨会话研究在 V1.0 后规划。V0.4 单轮归档，V0.9 同会话多轮整理、报告版本和交接。通用知识或任务服务、动态技能、任意文件编辑、整段会话导出和通用远程扩展不随之恢复。

在线产品的账号、报告、权限与留存见 [SaaS 讨论稿](saas-discussion-draft.md)。本地版与 SaaS 版共用架构设计草案区分本地可同步实施的内容和设计预留。SaaS 暂不纳入路线图和开发计划。

正常保留范围内，已明确交付的独立成果、正式答复和报告在原件失权后按实际交付范围留存。临时工作按事前约定处理。详见[交付边界](product-requirements.md#成果何时归用户使用)及[使用权限](product-requirements.md#用户决定使用范围)。

## 文档同步与验收

产品责任变化同步更新对应专项、[总纲](product-requirements.md)、[验收场景](business-acceptance.md)和对照表。技术试验和版本安排独立记录。新需求不沿用旧版已通过的结论，也不撤销旧版特定范围内的历史记录。

[版本路线图](roadmap.md) · [Windows 首链](../design/first-runnable-chain-verification.md#t15-签收2026-12-07) · [V0.2 开发计划](../design/v0.2-development-plan.md) · [V0.3 网页功能分期](roadmap.md#网页版功能分期) · [V0.3 计划](../design/v0.3-development-plan.md) · [V0.3 设计](../design/v0.3-development-design.md) · [准备试验](../design/v0.3-preflight-experiments.md) · [独立复评](../design/v0.3-review-analysis-and-fix-checklist.md) · [V0.4 计划](../design/v0.4-development-plan.md)

V0.3 Windows 原范围签收与后续开放分析尚未通过分别记录。V0.3.x 原计划和试验记录供复查。

原 180 项 VP／IC／CP、77 项能力、12 项上下文原例及其历史出处见[追溯入口](../traceability/README.md)。正式验收按同一冻结候选关联原问、有效历史、实际工具、独立判据和用户最终所见。离线、实际浏览器和真实模型结果各按观察范围记录。已批准退出具名保留，局部证据按实际范围验收。
