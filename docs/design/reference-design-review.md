# 参考项目对照与设计讨论

**状态：讨论稿 · 2026-12-09 补七个参考项目的未排期架构议题**

本次对照 DeepSeek Harness、FreeHand、PandasAI、Pi、Kimi Code、MiniMax Code 与 Data Formulator，保留前期 Codex 相关设计记录。下文将公开实现与 Data Kratos 现行设计、旧项目的具体路径对照，区分已采纳设计、已排期试验与待讨论的架构选择。

| 优先级 | 当前设计的问题 | 参考项目做法及本项目建议 | 如何判定改动是否有效 |
| --- | --- | --- | --- |
| **先处理** | **LLM 客户端边界太粗。** 新模块只定义一组简略输入输出。旧客户端按模型名和审核用途拼参数，同步与流式对未提供结束字段的处理不一致。能连接 Provider 仍可能在真实工具调用、推理强度和断流上失败。 | Pi 提供通用接口和具体 API 的类型化能力。Kimi Code 与 Codex 分开描述模型、Provider、容量及链路设置。建议用已核模型资料、协议适配器和实际派发快照做第一版。 [旧客户端](../../../data-agent/src/data_agent/llm/client.py#L490) · [Pi AI](https://github.com/earendil-works/pi/blob/main/packages/ai/README.md#provider-specific-options-streamcomplete) · [Kimi Code](https://github.com/MoonshotAI/kimi-code/blob/main/docs/en/configuration/config-files.md) · [Codex](https://learn.chatgpt.com/docs/config-file/config-reference) | 换模型后真实配置正确生效；部分工具 JSON 无派发；缺终止及断流不会被上报为完整终稿。见 [客户端技术讨论稿](llm-client-design.md)。 |
| **先处理** | **三入口足够小，但有些关键能力藏得过深。** `inspect` 同时查来源、方法、结果和旧答，只有名字和页位。实发时若缺少简短明确的入口区分，模型可能多查目录、找不到固定方法，或改用自由计算交一个貌似正确的值。 | FreeHand 给模型少量操作及短反馈，长输出留原件；PandasAI 的执行和响应解析也有分工。建议来源、方法和结果的各分支给清楚的用途及错误反馈，方法首屏只给当前场景必需提示，详情按身份读。固定算法按现行合同从标准路径产出。 [FreeHand 运行源码](https://github.com/microsoft/FreeHand/blob/main/src/freehand/runtime/agent.py) · [PandasAI 执行与响应](https://github.com/sinaptik-ai/pandas-ai/blob/main/pandasai/agent/base.py) · [当前工具面](module-design.md#2-模型工具面) | 对同模型、同输入比较方法发现是否成功、选错次数、额外轮次和请求大小。多轮仍搜不到时，对照少数直接入口，按实测决定。 |
| **先处理** | **普通分析预算、Provider 传输预算与审核输入可能一起膨胀。** 工具少仍可能把已展开大结果或方法手册发给每轮，审核能力也可能被限长。 | FreeHand 在模型 transcript 截短并保完整工具输出；Codex 分开设置模型上下文和压缩阈值。建议逐轮量实际工具定义、历史、预览和响应格式，审核记其独立材料与输出预留。候选、真正影响结论的依据和必要限制需完整送入审核。超容量给真实缺口及现有失败出口。 [FreeHand 工具输出源码](https://github.com/microsoft/FreeHand/blob/main/src/freehand/runtime/agent.py) · [Codex 配置参考](https://learn.chatgpt.com/docs/config-file/config-reference) · [本项目预算规则](../product/execution-and-control.md#排队停止和恢复) | 以原先尾部需恢复的结果、长工具回包后的最新修订为负例。找到并读取真实值，同时记录预览与完整审核的实际体积。 |
| **先处理** | **工作视图的「按需历史」可能被实现成预筛主题。** 这会让切题、旧答回指、确认恢复和 Provider 协议所需的工具对相互干扰。 | Pi 在不同 Provider 间重建兼容消息；Codex App Server 用持久记录支持断线重读。建议规范历史保连续活动窗口、有效修订和完整调用对，模型视图可裁剪和按身份取更早材料。切换 Provider 时重建工作视图。 [Pi 跨 Provider 历史](https://github.com/earendil-works/pi/blob/main/packages/ai/README.md#cross-provider-handoffs) · [Codex App Server](https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md) · [CTX-01—08](../product/context-and-sessions.md#上下文) | 原请求经过独立转题、窗口修订、压缩、换模型及冷读后，正确找回原结果。精确改写零重算。 |
| **首条链内** | **业务提问需要区分题义、工具回复和待答身份。** 同卡重送、空题、已失效数据和普通消息必须可靠结算。 | 保同一工具入口。模型判断业务歧义，宿主校验结构和待答资格，工具响应及用户回答分别持有实际身份。[确认分工](module-design.md#24-必要确认的责任与恢复) | 首链回放单题、非法结构、失效卡和重送。真实模型的混合、无关审批与漏问另验。 |
| **首条链内** | **把代码执行成功等同于答对会保留错误业务口径。** 错分母、同值跨源、把空白金额行排除在订单笔数外，均可能产生结构合法的结果。只验输出文件能打开无法发现。 | PandasAI 源码把代码生成、执行、输出类型解析及可选沙盒分开。本项目还应让证据记录实际代码、入参、版本和执行边界，以独立业务判据检查原问，固定方法逐项给复算反例。保留薄循环，错误回给分析轮处理。 [PandasAI 执行源码](https://github.com/sinaptik-ai/pandas-ai/blob/main/pandasai/agent/base.py) · [通用计算与固定方法](module-design.md#2-模型工具面) | 合成表与图上的四天计数、并列峰值、零和缺失均由独立期望核查，另测试统计方法只允许其真实适用范围。 |
| **首条链内，时点已确认** | **首次真实模型反馈原先晚于完整发布。** 等 Web 和提交准备完毕才首次试自然选工具，会推迟发现分析调用和回包问题。 | FreeHand 对工具输出和运行参数提供直接观测。现已确认两个时点：分析工具和回包接通后立即用合成数据验真实分析；正式发布接通后再实测一次审核、提交和刷新。 [FreeHand 运行源码](https://github.com/microsoft/FreeHand/blob/main/src/freehand/runtime/agent.py) · [模块 §7](module-design.md#72-怎样真正使用模型) · [首链方案](first-runnable-chain.md#真实模型何时接入) | 早期核模型能否自然调用、遵守口径和正确用结果。冻结验收仍需独立业务期望与持久读回。 |

## 已采纳的三项建议

| 参考做法 | 应用到本项目的决定 | 首链之外 |
| --- | --- | --- |
| PandasAI 的列说明 | 采用用户可确认的列含义、单位和行粒度，并绑定精确源版及说明修订，通过已有读取按需供料。[PandasAI 模型](https://github.com/sinaptik-ai/pandas-ai/blob/main/pandasai/data_loader/semantic_layer_schema.py) · [来源 PRD](../product/data-sources-and-operations.md#随源版确认的来源说明) | 模型草稿、跨版带入和批量管理；表间关系与可执行表达式待具体需求。 |
| FreeHand 的运行步骤展示 | 通过实际工具与运行事件显示简短步骤，先用固定映射，正式答复另按持久身份读取。[FreeHand 界面说明](https://github.com/microsoft/FreeHand/blob/main/docs/web-ui.md) · [步骤 PRD](../product/execution-and-control.md#步骤进度与恢复显示) | 可选模型工作说明依据体验复核，预计时间和完成提醒单列。 |
| Codex 的简短提问、选项差异和自由回复 | 默认一题。模型负责业务题义，宿主负责绑定、形状和恢复。保现有 1—4 题合同，工具和客户端不新增入口。[Codex 提问工具](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/request_user_input_spec.rs) · [请求 PRD](../product/requests-and-confirmation.md#确认的触发与恢复) | 真实模型多题准确率、更多界面组合，按专项观察误问、漏问和实际计算口径。 |

## 其余参考建议的采纳与取舍

| 附件项 | 采纳或专项落点 |
| --- | --- |
| 1、2 工作说明与运行中输入 | 固定步骤已进首链。可选工作说明沿真实工具事件，运行中补充使用明确动作，在工具完成后、模型下次派发前进入。普通发送继续排队，只有实际改口径才记修订。完成提醒独立评估。[进度与输入契约](../product/execution-and-control.md#运行中输入与收尾) · [Pi 循环源码](https://github.com/earendil-works/pi/blob/main/packages/agent/src/agent-loop.ts) |
| 4 余量和重复调用 | 利用现有预算给短提示，执行仍守原硬上限。同输入无进展先观察再试提示；翻页、新参数或新结果分别处理。旧对照里 18 轮包含读取、4 轮过滤条件和 7 轮分页，分别从结果回包与调用行为改进。[预算反馈](module-design.md#56-运行中的输入与预算反馈) · [旧对照记录](../../../data-agent/docs/audit/2026-12-03-standards-and-ideal-flow-draft.md) |
| 5 限长和错误回包 | 半截参数零执行，错误回原调用并保相关状态与原件。作者短稿重发作为预算内专项试验，审核限长按整体失败出口结算。配置独立审核模型留给实际证据。[截断恢复设计](llm-client-design.md#截断恢复与模型对照) |
| 7 项目约定 | 有重复口径场景再验证显式选用一份有授权的本地材料，确保实际修订和引用可追。工作区自动注入与全局规则服务仍按原范围决定。[上下文 PRD](../product/context-and-sessions.md#冷读分支及失效) |
| 8 方法和方案 | 用户可以点名登记方法，由同一入口定位版本。Python 组合登记方法先做两路径实测；只在共用方法注册、参数检查和留证时进入实现。用户主动索取方案可走普通对话，执行时沿原确认入口。[登记方法](module-design.md#22-标准方法) |
| 9 压缩与计量 | 保按原身份读回，估算用于提前收敛。匹配 tokenizer 和模板已取得首发模型输入计数见证。摘要在基础回指对照完成后再试验，检验确切数值、有效修订和可访问引用。[计量与校准](llm-client-design.md#派发前计量与输出预留) |
| 10 权限和图表 | 本地 Python 使用应用用户权限。后续可设“禁用自由 Python”，应用渲染登记图，任意 HTML 预览另定渲染边界。[执行权限](../product/execution-and-control.md#本地执行权限与输出) · [FreeHand 安全说明](https://github.com/microsoft/FreeHand/blob/main/docs/security.md) |
| 11 复现与界面增强 | 采纳按需导出授权可核的复现材料及实际用量展示，另行验收。分支、标题、视觉复核及多 Provider 仅留需求触发条件。[复现材料](../product/clients-and-artifacts.md#按需导出复现材料) |
| 模型能力前提 | 首发先测 GLM 实际表现。可重复失败才同条件对照获准的更强模型，按实际失败阶段决定改模型、提示、工具返回还是方法供料。[模型对照](llm-client-design.md#截断恢复与模型对照) · [FreeHand 模型适用说明](https://github.com/microsoft/FreeHand#freehand) |

附件第 3、6 项及第 1 项的首链部分已进入[三项建议](#已采纳的三项建议)。[版本路线图](../product/roadmap.md#已采纳的参考建议)维护各建议的版本归属和进入条件。[专项验收](first-runnable-chain.md#其他参考建议的承接)提供具体判据。

首链后继续用 FreeHand 的模型档位对照提醒固定首发模型，用 PandasAI 的列语义要求检查真实表的字段、单位与粒度。Kimi Code 区分总窗口、独立输入上限及单次输出上限，V0.2 核字段实际生效。DeepSeek Harness 的可重建模型输入和 Pi 的历史投影用于交叉核对 V0.3 的设计，按本项目实际记录保调用与回包成对及授权读回。各项采用范围由本项目用例验证。 [FreeHand](https://github.com/microsoft/FreeHand#results) · [PandasAI](https://docs.pandas-ai.com/v3/semantic-layer/semantic-layer) · [Kimi Code](https://moonshotai.github.io/kimi-code/en/configuration/config-files#models) · [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) · [Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md)

## V0.2 复审后确认的作图与语言设计

2026-12-07 确认首版业务协议取消 `language` 字段。固定网页文案由界面资源选择，LLM 结合用户原问与上下文生成分析答复、确认问题、图题和图注。此决定替代先前逐业务对象传递可选语言标签的提案。 [产品决定](../product/decisions.md#界面语言与模型答复语言)

| 参考项目及公开实现 | 取舍与验收判据 |
| --- | --- |
| **Freehand** 在 Web／桌面外观设置提供语言选项，Web 把提交文字交给 Agent，运行时以用户消息入模。 | 采用固定界面设置与业务原问入模分开的做法。验证中文界面提交日语原问，实际主模型派发保原文及用户语言要求。 [使用说明](https://github.com/microsoft/FreeHand/blob/main/docs/usage.md#in-a-browser-and-the-desktop-app) · [Web 消息入口](https://github.com/microsoft/FreeHand/blob/main/src/freehand/server.py#L1091-L1106) · [Agent 循环](https://github.com/microsoft/FreeHand/blob/main/src/freehand/runtime/agent.py#L1542-L1565) |
| **Pi Agent** 将普通提示组装为用户消息。仓库的 Chord 界面工具包另有按使用者渲染固定文案的资源。 | 采用通过原问和会话上下文表达语言偏好。界面切换只影响固定文案。验显式指定另一答复语言、原样读回和零分析增量。 [Pi 消息组装](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/agent-session.ts#L1935-L1944) · [Chord 固定语言资源](https://github.com/earendil-works/pi/blob/main/packages/chord/docs/tutorial/book.md) |
| **DeepSeek Harness** Web 有独立语言资源及浏览器匹配策略，Agent 通过日志重建实际模型输入。 | V0.3 使用手动选择、浏览器匹配和英文回退。验模型派发仍只由原问及有效上下文构建，固定文案设置不进入业务协议。 [Web 语言资源](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/client/locale/README.md#choosing-a-language) · [Agent 架构](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) |
| **Data Formulator** 把表图放进 Data Thread，并维护独立的固定文案资源。它也将界面语言经 `Accept-Language` 注入 Agent 提示，用于约束图题、澄清问题和报告等文字。 | 采用图随分析解释交付和固定文案本地化。Data Kratos 的正文及图语言由原问与上下文决定，网页语言不注入提示。切换界面后核旧图、原字段、说明和实际下载沿原身份读取。 [Data Thread](https://github.com/microsoft/data-formulator#using-data-formulator) · [固定语言资源](https://github.com/microsoft/data-formulator/blob/main/src/i18n/TRANSLATION_GUIDE.md#language-detection) · [Agent 语言注入](https://github.com/microsoft/data-formulator/blob/main/docs/dev-guides/6-i18n-language-injection.md) |
| **Kimi Code** 将固定本地化资源放在渲染端，确认类面板把实际选择转成 SDK 结果。 | 固定按钮和题面原文分别渲染。通过原卡与稳定选项身份恢复，验异语自由回复的原文、待答重送一次消费和确认时零新增审核。 [渲染端边界](https://github.com/MoonshotAI/kimi-code/blob/main/AGENTS.md) · [确认面板接线](https://github.com/MoonshotAI/kimi-code/blob/main/apps/kimi-code/AGENTS.md) |
| **PandasAI** 把查询交给模型生成代码，再执行并解析真实结果。自然语言图表沿同一聊天入口。 | 采用模型选方法、图种与解释，宿主核实际执行、文件和正式引用。用等义问法及明确要图、主动图、撤回图对照实际值和交付覆盖。 [查询和执行](https://github.com/sinaptik-ai/pandas-ai/blob/main/pandasai/agent/base.py#L247-L268) · [图表用例](https://github.com/sinaptik-ai/pandas-ai#visualize-charts) |

比较范围为公开实现及文档。验收以本项目实际入口为准。V0.2 重点核原问、卡、审材、图文和文件，V0.3 验固定 Web UI 切换。一致的业务证据和产物可用性以独立复算、实际送审关系和可打开的文件为准。 [V0.2 实现与验收](v0.2-development-design.md#开放语言实现与验收方案) · [客户端验收](../product/clients-and-artifacts.md#验收与追溯)

## 待讨论的架构试验

以下只记录超出现有计划的增量，实施版本均待讨论。V0.3 的三入口、单变量提示配对、确定性压缩与多源签名预演已另有[执行单](v0.3-preflight-experiments.md)。V0.4 已排的禁用自由 Python、登记方法组合，以及确定性基线建立后再评估模型摘要，仍按[现行路线图](../product/roadmap.md#已采纳的参考建议)处理。

| 议题与参考做法 | 在什么情况下值得讨论 | 可比较的最小试验、决定依据 |
| --- | --- | --- |
| 上下文工程：从事件重建模型可见输入。DeepSeek Harness 约定模型所见可由会话日志重建。[架构](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) | 现有收据能定位一次错选，但跨版本很难还原当时的目录、权限投影或提示变化时，讨论通用重建和差异查看。 | 选一次正确选择和一次漏召回，从已有事实重建当时的工具、历史、模型配置和请求摘要，与已记录派发逐项对照。撤权后另核诊断读面。按可定位的首次差异与新增存储量定范围。 |
| 压缩诊断：连续多次压缩与分支摘要。Pi 持久记录保留边界，工具调用与返回成对保留。[压缩设计](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) | V0.3 已能正确回退，但超长分支反复压缩时仍出现高额补读，再讨论按分支维护摘要及其失效条件。 | 在同一分支树连续压缩两次，再晚改窗口、切回兄弟分支、撤去一项读权。对照既有确定性方案，核错分支、漏修订、禁读内容、补读量及累计输入。 |
| 工具目录与提示词：按业务场景索引的静态方法资料。Kimi Code 使用简短描述及适用条件供模型选择。[Skill 元数据](https://github.com/MoonshotAI/kimi-code/blob/main/docs/en/customization/skills.md) | 当 V0.3 及后续版本的平铺提示过长，或新增同族方法后仍经常混淆，讨论方法族索引与正反例的维护成本。 | 平铺短提示与同预算的分类导航配对；再单独试“适用／排除”样例。留出未参与写提示的业务改写，测标准方法误选、合理 Python、签名补读和整轮用量。素材限于受版本控制的登记方法资料。 |
| 工具编排：多次只读工具调用的局部筛选。MiniMax Code 用受限编排执行多次读取并向模型返回紧凑结果。[PTC 设计](https://github.com/MiniMax-AI/minimax-code#agentic-harness--programmatic-tool-calling-ptc) | 现有同轮独立调用仍因多次往返占用预算时，讨论是否值得支持跨工具只读编排。 | 对同批来源详情、签名与结果页，对照既有同轮读取和只读批处理。核实际往返、当前权限、每页身份、一项失败保其它合法页，以及正式主张能否回到原件。 |
| 提示与成本：模型能否从分项用量看出该收尾。FreeHand 逐轮显示上下文、token、时间等计量。[运行设计](https://github.com/microsoft/FreeHand#readme) | 已有 AC-RUN-09 余量提示仍不能解释多次无进展时，讨论给模型显示哪些分项计量。 | 在同一剩余预算下对照现有短提示与加入实测分项的提示，验证能否少做重复调用，同时完成需翻页的正例。记录提示本身的成本、提前收尾和漏交付。 |
| 系统沙盒：执行后端与分析结果协议解耦。PandasAI 有可选 Docker 后端，Data Formulator 区分本机和 Docker 执行。[PandasAI](https://github.com/sinaptik-ai/pandas-ai#docker-sandbox) · [Data Formulator 执行配置](https://github.com/microsoft/data-formulator/blob/main/DEVELOPMENT.md) | 本地部署或后续服务化提出明确的操作系统级隔离要求时，先讨论需保证的文件、网络、资源和取消边界，以及用户是否接受额外运行时。 | 用合成输入在候选后端执行同一分析，比较只读输入与产物、环境变量、网络策略、资源上限、超时后进程回收、冷启动及依赖。逐项登记实际强制边界与平台。 |
| 分析工作区：用表图和父结果导航会话。Data Formulator 的 Data Thread 可以从早期结果分支。[Data Thread](https://github.com/microsoft/data-formulator#using-data-formulator) | V0.3 已能按身份回指和分支，但用户仍频繁选错同名结果时，讨论是否加入可视化来源路径。 | 用各有同名表的两个分支，对照现有历史选择和带源版、父结果的路径选择。记录选对次数、用时、撤权后的显示和零重算。 |

讨论时先记录触发证据、候选版本、目标样本、相对现有设计的唯一变量、通过与回退条件。选定后将该项移交对应版本的计划和设计并链接到收据。

## 下一轮适合先决定的问题

1. **按已确认的首发范围接入客户端。** 一个获准 Provider、一个默认真实模型。接入时填入其实际协议与可核的配置值，验证工具流、推理强度实发、容量和取消。适配库的取舍以协议用例为据。[首发客户端合同](llm-client-design.md#首发模型配置)
2. **再定模型工具和上下文改善的实验。** 先保小工具面，给 `inspect` 分支及标准方法可辨的短提示，把长结果与方法资料按需读。对照工具可发现性、错误率、实发输入及是否丢数据范围。下一步再决定是否增加独立入口。
3. **将发布的特殊责任落进产品验收。** 以真实结果验证数值，以一次审核保留有价值且受限的洞察和建议，以提交规则判定正式可见。完整覆盖看实际交付和独立期望。[可信发布 PRD](../product/trusted-publication.md#用户最终看到的内容) · [首条链验收](first-runnable-chain.md#证据与一次审核通过标准)
