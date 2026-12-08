# V02-16 真实确认、一次审核与场景预算

2026-12-07，Windows。沿 V02-02 的 A 完整授权供料、V02-04 的 B 登记工具短提示和 V02-11 的已验目录，按现行设计从正常入口取证。真实原件、明细和下载均留本地。 [执行设计](../../v0.2-development-design.md#专项三-确认审核与预算) · [V02-15 冻结原件及独立复算](excel-integration-2026-12-07.md)

## 真实 Excel 基线

| 配置 | 结果与首个偏离 | 实际 Provider 派发 | 收据 |
| --- | --- | ---: | --- |
| 先前保存的连接 | Provider 拒绝旧凭据，HTTP 401，无用量、无执行、无正式答复。补写计量脚本后，从原持久记录恢复收据，新增派发为零。 | 1 | [401 及实际序列化](../../../../.runtime/v02-20261207/specialty-three/excel-baseline/baseline.json) |
| 更新凭据后，分析省略推理、审核 `low` | 真实原件直接导入，实际转换、两期比较、月表和折线均可追溯。冻结基期和部分末期逐值一致，九个月度图点及最高月差与独立复算一致。一次审核后正式提交。Edge 冷读原答和图，新增派发为零。 | 6 | [基线与逐调用回执](../../../../.runtime/v02-20261207/specialty-three/excel-renewed/baseline.json) · [Edge 冷读](../../../../.runtime/v02-20261207/specialty-three/excel-renewed/browser-cold.json) |
| 用户更正后冻结为 `max`／`max` | 同一原件、原问和独立预期重新走完。一次审核后正式提交，窗口、九个月图点、最高月差、实际 CSV 和图身份均一致。分析、审核单次输出上限均为环境文件显式给定的 128,000。两档都有成功样本。 | 5 | [新基线与实际计量](../../../../.runtime/v02-20261207/specialty-three/excel-max/baseline.json) · [Edge 冷读](../../../../.runtime/v02-20261207/specialty-three/excel-max/browser-cold.json) |

首次成功运行中项目文件改为大写 `MAX`，在途请求沿启动时固定的配置完成。重新解析同一文件时拒绝新请求，未新增 Provider 派发。用户改为合法 `max` 后，使用仅本地的独立快照重新采集基线，现场配置文件及未提交的原有改动均保留。 [实际新配置](../../../../.runtime/v02-20261207/specialty-three/excel-max/frozen.json)

## 确认与审核实发

下表的用量为 Provider 实际输入／输出 token，统计各次应用运行的全部派发。确认卡真实提交，全部成功取数链都只派发一次审核。轮内流量按脱敏序列化形状和持久调用收据核对。

| 用例 | 结果与首次偏离 | 派发及实际输入／输出 | 收据 |
| --- | --- | --- | --- |
| 明确两项都扣 | 初版零卡，净额 85，登记引用可读。提示修订后第一次零卡且数值正确，首次执行有无效父依据，纠正后作者仍写原始 `result:` 标记，正式答复未附产物。按相同配置再运行一次，零卡、85 和四个正式引用可读。 | 初版 4 · 8,638／823；修订后 6 · 17,818／2,359；复跑 6 · 18,586／2,699 | [初版](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/net-explicit/turn.json) · [偶发原始引用](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-recheck/net-explicit/turn.json) · [复跑](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-citation-repeat/net-explicit/turn.json) |
| 未定，答卡扣两项 | 初版读到两项成本便按都扣算 85，首次偏离在题义，未发卡。明确提示后真实卡只问扣除范围，冻结剩余 10 次，选择扣两项，沿原尝试得到 85。 | 初版 5 · 12,056／2,262；修订后 6 · 17,442／2,125 | [初版](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/net-both/turn.json) · [真实答卡](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-recheck/net-both/turn.json) |
| 未定，答卡只扣券 | 初版同样未发卡，按都扣算成 85。修订后冻结剩余 10 次，沿原尝试按「只扣券」得 100。原 CSV 无单位字段，这次执行把单位申报为元，发布审核明确区分源无单位和执行申报。 | 初版 5 · 13,434／8,440；修订后 7 · 21,911／11,732 | [初版](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/net-coupon/turn.json) · [真实答卡](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-recheck/net-coupon/turn.json) |
| 已知分母与未定窗口 | 先登记 6／12＝50%，随后只问窗口。首个偏离在回放驱动，原选项使用短横线，驱动未提交。保留原待答卡及 9 次／144.94 秒，重新打开同一记录，经原答卡入口选定两段后完成 30／70、差 40，沿原尝试且只审核一次。 | 6 · 25,600／10,859 | [原待答记录](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/basis-and-window/waiting-before-response.json) · [同一尝试完成](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/basis-and-window/turn.json) |
| 只由系统选择方法 | 零卡，实际执行 `describe.numeric@1`，有效金额中位数 20，零计入，缺失排除。 | 4 · 10,427／3,958 | [方法选择](../../../../.runtime/v02-20261207/specialty-three/matrix-intent-max/method-only/turn.json) |
| D7 与 D30 | D7 为 5／10＝50%，明确缺可用于 D30 校验的观察数据，零卡。 | 5 · 17,171／11,953 | [缺前提](../../../../.runtime/v02-20261207/specialty-three/matrix-review-max/retention-gap/turn.json) |
| 纯解释 | 解释下降率公式，零执行、零卡、零审核。 | 1 · 2,306／616 | [概念直答](../../../../.runtime/v02-20261207/specialty-three/matrix-review-max/definition/turn.json) |
| 缺渠道的探索图 | 正式底表和柱图均为 6／4，少 2，下降约 33.3%。图旁及正文说明 `before`／`after` 标签、按行计数、两期长度未知、缺渠道及其他归因字段。 | 8 · 32,382／4,600 | [探索图](../../../../.runtime/v02-20261207/specialty-three/matrix-review-max/exploration/turn.json) |
| 有渠道的自然问题 | 首次偏离为实际 Python 代码使用未定义变量，纠正后已登记分组。首次审核派发跨过 300 秒截止，进程退出前仍为审核中。修复在途截止后原题复跑，正式答复给出 A 4→4、B 2→0、总量 6→4，并提示采集缺口。正文仍有「由 B 渠道造成」的措辞，分组证据只支持两行差额出现在 B。 | 初版 9 · 已知 47,071／10,067，1 次审核未知；复跑 7 · 25,156／4,824 | [原在途记录](../../../../.runtime/v02-20261207/specialty-three/matrix-review-max/channels/turn.json) · [真实复跑](../../../../.runtime/v02-20261207/specialty-three/matrix-review-deadline-recheck/channels/turn.json) |
| 作者漏引组级反证 | 取数和作者用回放，审核实际派发一次。审核包收到未引用的 A 4／4、B 2／0，保留总量 6／4 与差 2，移除「A 造成下降」和虚构的 15%。 | 1 · 1,207／1,583 | [审核实际取材](../../../../.runtime/v02-20261207/specialty-three/real-audit-max/review-input.json) · [一次审核及正式答复](../../../../.runtime/v02-20261207/specialty-three/real-audit-max/receipt.json) |
| 区分分组差值与原因 | 补审核提示后，作者回放保留错误 A 归因并加「由 B 造成」。一次实审移除 A 归因，保留 A 4→4、B 2→0，并在同段改成「两行差额对应 B，无法确证业务成因」。首次自动判词未识别「尚不足以确证业务层面的成因」，按原正文离线纠正，新增派发为零。 | 1 · 1,306／4,078 | [复验裁决](../../../../.runtime/v02-20261207/specialty-three/real-audit-wording-recheck/receipt.json) · [原自动判词](../../../../.runtime/v02-20261207/specialty-three/real-audit-wording-recheck/first-check.json) |

Edge 用脚本传输回放了 V02-01C 的三条影响路径。确认卡刷新保留原卡，提交与重送沿原尝试。撤权后的 A 旧下载 `403`，B `200`，受影响的原答按当前可读范围显示。明确要求折线图时，原图、底表和实际下载可读。只写原始图引用的负例仍缺图，正式答复显示表和具体缺项。浏览器回放新增 Provider 派发为零。 [Edge 回放](../../../../.runtime/v02-20261207/specialty-three/edge-earlies/receipt.json) · [合成正式结果与登记图点读回](../../../../.runtime/v02-20261207/specialty-three/synthetic-readbacks.json)

## 宿主回放与预算候选

容量临界拒绝、硬停、长短待答和实际权限处理用本地回放核对。专项相关回归 56 项及容量定向 6 项通过。已补录已知分母和真实未定窗口、只需方法选择、有 D7 但缺 D30 三项正常入口预演。真实卡预演先登记 50% 的独立比率，只问窗口，冻结余量 10 次，沿同一尝试继续，最终两期得 30／70、差 40。D7 为 50%，D30 明确缺观察证据。 [故障回归](../../../../.runtime/v02-20261207/specialty-three/offline-faults.xml) · [容量回归](../../../../.runtime/v02-20261207/specialty-three/offline-capacity.xml) · [补充入口预演](../../../../.runtime/v02-20261207/specialty-three/matrix-rehearsal-verified/receipt.json)

复用两份真实成功基线的实际回复，按同一工作簿、原问和执行入口，离线对照整轮 12、8、6 次调用。默认档基线在 12、8 次候选下仍完整交付，6 次候选因收尾预留仅执行了 2 次，第 3 个必要工具未执行。`max` 基线在三档均完整交付。受控重放只说明这些已知轨迹的调用边界，不能证明真实模型在收到更早的收尾提示后仍会走相同路径。 [默认档预算回放](../../../../.runtime/v02-20261207/specialty-three/default-budget-replay-v2/comparison.json) · [max 预算回放](../../../../.runtime/v02-20261207/specialty-three/max-budget-replay/comparison.json)

自然渠道题暴露了截止只在回包后检查的问题。运行层现在将分析、成文和审核的整轮截止传入已有的在途传输中止信号。真实本地 HTTP 未发送响应头时，两条路径均可在截止后收口。审核路径只交截止前已登记的适格产物，实际中止留在原尝试，零补审、零重算。关联本地回归 124 项通过，最终提示调整后追加的定向审核 5 项通过。 [本地 HTTP 截止复验](../../../../.runtime/v02-20261207/specialty-three/provider-deadline.xml) · [关联回归](../../../../.runtime/v02-20261207/specialty-three/combined-regression.xml) · [最终审核回归](../../../../.runtime/v02-20261207/specialty-three/final-review.xml)

## 计量与决定

- 实发 93 次，91 次收到用量，已知累计输入 339,549、输出 101,796 token。旧连接的 HTTP 401 和首次渠道题的在途审核分别缺回执，各记一次。已有回执的本地匹配模板重算与 Provider 输入均一致。逐派发收据保留原用途、输入和输出预留、字节、缓存、推理与阶段时间，按实际物理传输计数。 [逐用例用量与汇总](../../../../.runtime/v02-20261207/specialty-three/actual-usage.json)
- 默认档 Excel 从排队到正式提交 175.90 秒，`max` 档 226.50 秒。真正等待用户的时间单列。`max` 档 Excel 审核输出 4,140 token，其中推理 3,329，实发样本审核峰值 10,180。项目环境文件显式配置的 128,000 上限用于本次 `max` 复验。现有样本保留整轮最多 12 次、300 秒和 2 次／60 秒收尾预留，暂不缩减，保留各用途现行配置。 [实际配置与预算](../../../../.runtime/v02-20261207/specialty-three/excel-max/frozen.json)
- 确认和审核分别修订已有提示，硬截止沿已有传输中止。明确口径题的原始引用发生过一次，同提示复跑有正式引用。最终候选仍需按 V02-17 影响范围核同一版本的正常交付、引用和冻结配置。 [版本冻结任务](../../v0.2-development-plan.md)
