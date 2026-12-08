# V0.2 发布主链性能与模块职责复核

2026-12-08，Windows。本轮使用测试目录获准的汇总工作簿。耗时用应用持久的请求、派发、执行及答复收据核对。历史实发、实际 Web 复跑、直接调用审核和本地离线探针分别记录。

## 首次偏离与开销归因

历史完整交付约 276 秒。七次分析请求合计约 193.6 秒，其中一次整篇交接补正 53.6 秒。唯一审核 78.3 秒，产生 4,168 个推理 token。历史另一次原问补正 110.3 秒，审核实际派发后只运行约 19.9 秒便触及 300 秒整轮截止。同原件、同原问用原配置重新走 Web，本轮再次到限，只形成部分交付，整篇补正中止在途，审核尚未派发。该次一个 Python 代码生成请求约 122 秒，实际 Python 执行另有独立时间戳。 [历史成功链](../../../../.runtime/v02-20261207/release-candidate/browser-repair-terminal-02/repair-candidate-metering.json) · [历史补正超时](../../../../.runtime/v02-20261207/release-candidate/browser-repair-frozen-02/repair-candidate-metering.json) · [本轮原配置对照](../../../../.runtime/v02-20261207/release-candidate/perf-baseline-20261208/receipt.json)

对同一份历史审核消息直接实发，原 `max` 与本轮 `low` 的实际输入均为 6,979 token。历史耗时 78.329 秒，本轮为 6.298 秒，推理 token 从 4,168 降到 96，均完成全块裁决。另将候选中的金额故意扩大十倍，`low` 在约 11 秒内指出错误，按原登记证据修正该段，并保留适格图。这是同一输入的档位对照及一个质量负例，耗时包括传输和上游运行，样本量不足以估计长期分位数。 [同审核包实发](../../../../.runtime/v02-20261207/performance-audit/same-audit-input.json) · [数据错误负例](../../../../.runtime/v02-20261207/performance-audit/low-audit-negative.json)

对原配置超时轮的第二个分析请求直接实发，同样的 5,048 个输入 token 在 `max` 下约 122 秒，在 `low` 下约 11.6 秒，均返回完整工具调用。此对照范围限该次模型回包。当前本机按已确认的分析 `max`、审核 `low` 生效，最长分析阶段继续取决于实际模型执行。 [同分析包直接对照](../../../../.runtime/v02-20261207/performance-audit/same-analysis-input.json)

报表已经算完且引用正确时，旧主链仍因交接多写了错误段号而要求模型重发整篇。独立表在正文多处正式引用时，旧规则也把附带段号当成发布前置。四份实发初稿离线回查均可仅用固定引用消除该结构反馈，正文、所求项、图种和文件格式保持原值。已有实际取数与正式正文引用但末行交接遗漏时，沿现有预算允许一次补齐，引用旧段的纯交接回包可复用原稿。另一个真实简单统计回合中，62 条有效记录的 P50 经独立复算且审核通过，作者把已登记的 `summary` 填成 `value`，旧发布端因此把答复标成部分。按确认后的技术类型规则对齐两种数值证据后，用同一次原审核离线重新组装为完整交付。 [真实初稿比对](../../../../.runtime/v02-20261207/performance-audit/handoff-replay.json) · [简单统计首次偏离](../../../../.runtime/v02-20261207/release-candidate/perf-simple-final-20261208/receipt.json) · [原审核复验](../../../../.runtime/v02-20261207/performance-audit/numeric-replay.json)

## 职责与边界复核

| 模块 | 核到的实现与职责 | 处理 |
| --- | --- | --- |
| `clients`、`read` | 本机访问资格在 Web 入口核查。会话、来源、答复和下载的读权沿共享读面。正文、文件和进度取实际状态。 | 保留两层检查，从业务读面还原原身份。 |
| `sources`、`analysis` | 前者持有来源版本、解析、说明与授权，后者绑定实际输入执行、登记方法或 Python。导入和行业数值使用同一解析器。 | 已定位的不可变来源记录只取一次，继续在读前及页返回前查当前授权。方法签名和实际参数检查仍归执行入口。 |
| `context`、`runtime` | 上下文生成授权投影，运行管理确认、派发、预算与提交。 | 精确引用和方法提示用于减少往返，所求、语言及口径仍由主模型处理。计算物理次数用精确计数查询，取状态时无需解析全部事实。 |
| `publication` | 候选展开、审核取材和裁决整合，不做实际计算或提交。 | 解除独立结果的重复段号依赖，严格保图文位置和实际文件类型。审核在最后材料组装处只生成一次送审包和容量报告，仍按既有条件派发零次或一次。 |
| `llm` | 配置版本和实际序列化归模型接口，运行拥有取消和截止事实。 | 本地可分别设置分析及审核的推理程度。在途流只使用一个持久状态轮询者，事件分片查看内存信号。发请求前、取消及截止的最终裁决仍由运行持有。 |
| `evidence`、`storage` | 证据按登记引用和父依赖读原件，存储只做事务、唯一性及原件校验。 | 读取登记结果时让已校验的同一字节直接解码。审前可供、提交时实际授权和下载时当前权限分别针对不同时间窗。 |
| `contracts` | 共用 ID、编码与固定引用标记。 | 图短号写成图片地址时，发布只对齐与作者正式交接完全一致、正文位置唯一的短号。复用固定标记的代码保护范围，按正式图种和授权核实。 |

模拟 3,000 个 SSE 数据分片时，持久状态读由 3,013 次降到 1 次，宿主测得 2.77 秒降至约 2 毫秒。该零网络探针说明分片路径的重复工作；真实流仍有按时间的必要轮询。按同一真实候选离线测得单次审核候选展开、组包和容量计量的总和约几十毫秒。重复本地检查有必要去掉，但无法解释数十秒的审核或分钟级整轮延迟。 [旧本地探针](../../../../.runtime/v02-20261207/performance-audit/local-before.json) · [修复本地探针](../../../../.runtime/v02-20261207/performance-audit/local-fixed.json)

设计依据见 [事实属主](../../architecture-design.md#包结构公开入口与属主)、[一次审核和止损](../../../product/trusted-publication.md#一次审核的流程与判据) 和 [下载权限](../../../product/clients-and-artifacts.md#验收与追溯)。

## 原问实发与失败对照

| 正常 Web 场景 | 模型调用和结果 | 首次偏离及证据 |
| --- | --- | --- |
| 原配置 `max`／`max`，原 Excel、原问 | 300.223 秒，分析 5 次，审核 0 次，部分交付。 | 单次分析模型生成 Python 用了 121.991 秒。整篇交接补正中触及截止。 [浏览器收据](../../../../.runtime/v02-20261207/release-candidate/perf-baseline-20261208/receipt.json) |
| 实验配置 `high`／`low`，原 Excel、原问 | 300.196 秒，分析 7 次，审核 0 次，部分交付。 | 模型尝试了错误的工具参数，独立表的重复段号约束随后触发整篇补正。 [浏览器收据](../../../../.runtime/v02-20261207/release-candidate/perf-high-low-20261208/receipt.json) |
| 实验配置 `low`／`low`，原 Excel、原问 | 两次完整交付，88.660 秒与 86.013 秒，各审核一次。月表九点、差额、两期金额、图 HTML、CSV、重启冷读均核对。 | 调试期间另外复现过无效输入别名、模型使用绘图库以及漏交接。每次实际派发与第一个失败判据见汇总。 [首次完整交付](../../../../.runtime/v02-20261207/release-candidate/perf-final-low-20261208/receipt.json) · [补交接复验](../../../../.runtime/v02-20261207/release-candidate/perf-terminal-supplement-20261208/receipt.json) |
| 实验配置 `low`／`low`，简单工作簿统计 | 22.653 秒，分析 4 次，审核 1 次（2.043 秒），完整交付并冷读。独立核对 62 条有效记录和中位数。 | 路径成功。早期同统计的登记类型误填对照见上文。 [浏览器收据](../../../../.runtime/v02-20261207/release-candidate/perf-approved-simple-20261208/receipt.json) |
| 已确认配置 `max`／`low`，原 Excel、原问，图短号修复前 | 138.429 秒，分析 4 次，审核 1 次（9.948 秒），部分交付。 | `p3` 已登记且审核保留该块。作者把 `p3` 写为 Markdown 图片地址，交接还使用错误段号。按同一原稿、原审核离线回放，发布恢复 `p3` 的正式图并完整交付，图旁说明一致，新增派发为 0。 [实发偏离](../../../../.runtime/v02-20261207/release-candidate/perf-active-max-low-20261208/receipt.json) · [原回包对照](../../../../.runtime/v02-20261207/performance-audit/chart-marker-replay.json) |
| 已确认配置 `max`／`low`，稳定结果 ID 对齐前 | 181.523 秒，分析 4 次，审核 1 次（17.484 秒），部分交付。 | 正文在 `b5` 写 `[[p3]]`，交接以同一图的稳定结果 ID 指向 `b2`。原审核保留图，并收窄对基期采集状态的过强表述。沿登记复用同一身份后按原回包重组，图及审核收窄均保留，完整交付。 [实发偏离](../../../../.runtime/v02-20261207/release-candidate/perf-confirmed-max-low-20261208/receipt.json) · [原回包对照](../../../../.runtime/v02-20261207/performance-audit/chart-identity-replay.json) |
| 最终配置 `max`／`low`，原 Excel、原问 | 158.293 秒，分析 5 次（合计 146.986 秒），审核 1 次（7.204 秒），完整交付。 | 正常 Edge 中核 248 行、九个图点、差额、两期金额、11 月仅 3 个观测日、实际 HTML 与 CSV、重启后同答复以及旧浏览器资格 403。最长一次分析模型请求 74.726 秒。 [最终浏览器收据](../../../../.runtime/v02-20261207/release-candidate/perf-identity-max-low-20261208/receipt.json) |

当前读面用八份旧答副本复验。R19 单 CSV、双格式 CSV／XLSX 的 HTTP 200 和原版字节一致。失败 JSON 保留 500 `ExportFailed`，未筛选格式及四条 R17 旧拒绝路径保持 404。冷读用固定传输，新增 Provider 派发为零。 [旧答复与实际下载复验](../../../../.runtime/v02-20261207/performance-audit/r17-r19-cold/summary.json)

Windows 本轮候选全量 336 项、性能和文件定向 26 项通过。补交接最初放宽到无引用草稿时有 7 条回归失败，收窄到实读取数且已有正式正文引用后，原断言在最终全量通过。固定回包离线 22 案、Edge 9 案，离线对预置误判咨询负例正确报偏离。净额 85／100、每日订单 2／1／2／1 均核对。请求、卡、终稿、审核与读回无 `language` 字段。R18 的 30,000 行 Excel 三次预览仍解析一次，行值与既有复验一致。 [逐次实发与 JUnit 明细](../../../../.runtime/v02-20261207/performance-audit/summary.json) · [离线矩阵](../../../../.runtime/v02-20261207/performance-audit/language-offline/receipt.json) · [Edge 回放](../../../../.runtime/v02-20261207/performance-audit/language-edge/receipt.json) · [R18 复验](../../../../.runtime/v02-20261207/performance-audit/r18-preview/current.json)

本轮实际共 93 次 Provider 派发，含性能排查的 Web 对照及直接同包对照，其中最终 Excel 回合 6 次，审核 1 次。V02-17 已固定本次 Windows 性能复验候选及生效配置，V03-00 保持暂停。 [验收与实际配置](../../../../.runtime/v02-20261207/performance-audit/acceptance.json) · [候选摘要](../../../../.runtime/v02-20261207/performance-audit/frozen/manifest.json)

工作簿名、业务数值及完整收据见本地留档。 [完整记录](../../../../.runtime/v02-20261207/public-pr-review/full-evidence/performance-2026-12-08.md)
