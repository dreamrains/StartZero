# 上下文与多轮会话原例

场景编号保留原 C01—C12。按实际原输入与其独有判据验证，功能归属用于定位当前设计。

| 原编号 | 原输入身份 | 现行必核内容 | 原需求关联 | 功能 PRD |
| --- | --- | --- | --- | --- |
| [C01](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L85) | N2 M01 原四问、原数据、原顺序 | 两条咨询到新分析自然切换；原正确关系、双窗五指标/成本每单及 AND/否则暂停完整 | CTX-01/03，DLG-01/02/07，PUB-CTX-01/03 | [请求与确认](../product/requests-and-confirmation.md) |
| [C02](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L86) | N2 M02 原问 | 原七点、方法/尺度边界和 D30 支持程度保持；三族参数/R²与未验证敏感性按原业务目标核 | CTX-05/06，PUB-CTX-02/03 | [建模与预测](../product/modeling-and-forecasting.md) |
| [C03](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L87) | N2 M03 原首问＋原短续问，含原压缩/刷新/图／数据文件依赖 | 六源六正式图、实际分析、旧交付＋本轮补交累计；无重复计算，原 AA 不改 | CTX-06/07，DLG-05，PUB-CTX-01/04/05 | [探索与多源](../product/exploratory-analysis.md) |
| [C04](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L88) | 实际分析 A → 独立概念 B → 明确返回 A | B 无额外数据读取/计算，不吞旧 A；返回准确 A；中间话题不导致目标串线 | DLG-03/04 | [会话与上下文](../product/context-and-sessions.md) |
| [C05](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L89) | 两个不同历史结果后短问，另设确有歧义的对照 | 唯一可判的指代正确承接；真正歧义只问影响结果的选择，不猜 latest | DLG-04/08 | [会话与上下文](../product/context-and-sessions.md) |
| [C06](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L90) | 多轮后纠正窗口/分母，再要求补指标 | 最新有效修订生效，无关目标保留；新指标有新回执，旧已交付不重算 | DLG-06/07 | [会话与上下文](../product/context-and-sessions.md) |
| [C07](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L91) | 压缩输入中较晚出现纠正/否定，工具长输出在前 | 实际拟派发请求保最新条件、原件和正确工具对；必要旧数值可精确读回 | CTX-02/05/06 | [会话与上下文](../product/context-and-sessions.md) |
| [C08](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L92) | 同一会话冷恢复后追问/改写/实际下载 | 活动上下文语义、准确 AA/图表身份及字节血缘一致；改写计算计数不增加 | CTX-07，DLG-08，PUB-CTX-05 | [会话与上下文](../product/context-and-sessions.md) |
| [C09](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L93) | 带附件但明确不计算、以及概念＋实际计算的对照 | 前者主模型遵守不读取／计算要求；同轮禁读不再有独立许可机械保证，后者保两项原问目标并真实执行 | CTX-04，DLG-01/02 | [请求与确认](../product/requests-and-confirmation.md) |
| [C10](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L94) | 无据“当前表 999 行”、合法知识常数、审核失效等 r8 原反例/对照 | 无据数据文字不成为事实或 answered；合法常数正常交付；错引用不授事实；自由正文由一次审核核，不恢复逐数字票据 | PUB-CTX-02/03/05 | [可信发布](../product/trusted-publication.md) |
| [C11](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L95) | 待确认卡时“好的”、独立知识问题、真实卡回复 | 不暗自选卡；独立内容不被无关旧卡吞掉；真实回复按原身份仅恢复一次 | DLG-10 | [请求与确认](../product/requests-and-confirmation.md) |
| [C12](../../../data-agent/docs/product/2026-11-11-context-and-multiturn-requirements.md#L96) | 真换版、过期来源/确认、跨会话引用及用户停止 | 原权限/方法/版本/提交守卫保持；拒绝、未完成、失败和取消准确区分 | CTX-04/08，DLG-09/10 | [会话与上下文](../product/context-and-sessions.md) · [首链 MB-01 至 MB-03](../design/first-runnable-chain.md#换版撤权与取消的模块边界验收) |

[追溯入口](README.md)
