# V02-13 本机访问、个人文件、可信图与键盘回放

2026-12-07，Windows、Microsoft Edge 158.0.4370.61。经实际回环 HTTP 和正常 Web 入口回放，使用合成文件和脚本传输。实际 Provider 派发 **0 次**。以下对照对应 AC-CLIENT-13、AC-CLIENT-15、AC-DATA-07 和 V02-13 的图表与键盘判据。 [开发计划](../../v0.2-development-plan.md) · [Web 与产物 PRD](../../../product/clients-and-artifacts.md#验收与追溯)

更新后的双图正文定位、图旁说明、错配答复、原件损坏及冷读在 V02-13／14 续验记录中覆盖。 [探索图与可信发布联验](trusted-publication-2026-12-07.md)

## 本机访问与个人文件

| 验证项 | 结果 | 收据 |
| --- | --- | --- |
| 合法入口、刷新与重启 | 入口凭据同源交换后清除地址片段，已取得资格的刷新恢复同一会话。相同端口重启后旧资格返回 403，当前入口重新获得资格，读回相同会话及正式答复，新增派发 0 次。 | [Edge 逐项收据](../../../../.runtime/v02-20261207/web-charts/edge-final4/receipt.json) · [重启拒绝页面](../../../../.runtime/v02-20261207/web-charts/edge-final4/restart-denied.png) |
| 无资格、其他实例和跨源 | 无资格读设置、列表、已存在版本的预览、下载和写会话均为 403。另一实例的资格读列表、下载及写会话均为 403。实际跨源网页的读取与写入请求被拒绝。本地也核过旧入口重放、过期凭据及与实际监听地址不符的 Host。持久库仅有本次正常入口创建的 1 个会话、2 个请求。 | [Edge HTTP 与跨源收据](../../../../.runtime/v02-20261207/web-charts/edge-final4/receipt.json) · [持久记录](../../../../.runtime/v02-20261207/web-charts/edge-final4/persisted-receipt.json) · [本地 JUnit](../../../../.runtime/v02-20261207/web-charts/final-1.xml) |
| 个人文件、同名与精确版本 | 两份 `orders.csv` 的文件 ID 不同。其中一份换版后可选 v2 和 v1，页面用键盘打开 v1，仍读到第六笔 `o6`。合成 Excel 同时核有数据的「订单」和空的「空表」。重启后重新从页面打开同一 v1。本地实测已撤权、缺件和损坏三种准确反馈，个人预览后另一会话的数据源列表仍为空。 | [空表预览](../../../../.runtime/v02-20261207/web-charts/edge-final4/personal-empty-sheet.png) · [重启后旧版预览](../../../../.runtime/v02-20261207/web-charts/edge-final4/restart-personal-v1.png) · [本地 JUnit](../../../../.runtime/v02-20261207/web-charts/final-1.xml) |

## 图表、隔离与键盘交付

独立读取合成 CSV，按日数行并按固定边界重新计桶，再分别与登记表、Edge 实际 Plotly trace 和下载文件核对。

| 验证项 | 实际结果 | 收据 |
| --- | --- | --- |
| 折线图 | 2026-01-05 至 01-09 的登记值依次为 `2、1、2、1、null`，单位为已确认的「笔」。最后一个日桶保留缺口。浏览器 CSV 为 `day,count` 两列，五行的日期、数值、缺失与登记表一致。 | [图表与原件标识](../../../../.runtime/v02-20261207/web-charts/edge-final4/answer.json) · [浏览器实际 CSV](../../../../.runtime/v02-20261207/web-charts/edge-final4/daily.csv) |
| 分组柱图 | 精确绑定已登记的独立父表。A 组 `d1=0、d2=2`，B 组 `d1=3、d2=4`。实际 trace 保分组、顺序和真零。 | [Edge 逐点值](../../../../.runtime/v02-20261207/web-charts/edge-final4/receipt.json) |
| 分布直方图 | `[0,10)`、`[10,20)`、`[20,30)`、`[30,40]` 逐桶为 `1、1、1、2`，有效总数 5，缺失金额排除，40 计入末桶。下载 HTML 带同一桶表引用和登记总数。旧散点、可用饼图也在 Edge 打开。 | [实际图表](../../../../.runtime/v02-20261207/web-charts/edge-final4/registered-charts.png) · [浏览器实际 HTML](../../../../.runtime/v02-20261207/web-charts/edge-final4/histogram.html) |
| 坏图与撤权 | 不存在的坐标列、错误父表及有未知组的饼图在登记阶段失败。正式答复提示对应缺项，保留 3 张表和 5 张有效图。撤销订单源版后，相关折线、直方图和底表的原下载地址均为 403，独立柱图与底表仍为 200。原答复身份保留，页面更新为当前部分交付。 | [执行收据与失败成员](../../../../.runtime/v02-20261207/web-charts/edge-final4/persisted-receipt.json) · [撤权页面](../../../../.runtime/v02-20261207/web-charts/edge-final4/revocation.png) |
| 键盘链路 | 用 Tab、Shift+Tab、Enter 和 Space，经页面打开文件选择器、选表、上传、预览、保存来源说明、发问、展开过程及结果、下载 CSV 和 HTML。文件选择器由 Enter 打开，回放工具向已打开的选择器提供夹具。确认卡用 Space 选择 `o5`，Enter 提交，沿原尝试得到 30 元。模拟输入法组合中的 Enter 未提交请求。 | [键盘焦点与下载摘要](../../../../.runtime/v02-20261207/web-charts/edge-final4/receipt.json) · [来源预览](../../../../.runtime/v02-20261207/web-charts/edge-final4/source-preview.png) |

## 首次偏离和复验

- 首次浏览器偏离发生在访问入口。在已有拒绝页的标签页打开新片段时，浏览器执行同页导航，页面未重新交换。现在片段变化后重新进入，复验同标签页、新入口和刷新均通过。 [首次浏览器收据](../../../../.runtime/v02-20261207/web-charts/edge-1/receipt.json)
- 键盘回放用 `Home` 停在工作表的「请选择」选项，页面按原生表单规则阻止提交。改用 `ArrowDown` 实际选择「订单」后通过。来源说明保存完成时曾抢走已移到上传控件的焦点。现仅在焦点落到页面时移回来源标题。 [选表记录](../../../../.runtime/v02-20261207/web-charts/edge-2/receipt.json) · [焦点记录](../../../../.runtime/v02-20261207/web-charts/edge-4/receipt.json)
- 事件批次先于正式状态读回时，过程区曾缺少终态。现以实际请求终态更新阶段，复验键盘展开后显示「已提交」。 [过程区首次偏离](../../../../.runtime/v02-20261207/web-charts/edge-3/receipt.json)

本地全量回归 265 项、Edge 九项均通过。脚本记录 10 次派发，其中设置连接测试 1 次，图表请求 5 次，确认卡请求 4 次。刷新、拒绝请求、撤权后的读回、下载和重启均无额外派发。 [完整 Edge 收据](../../../../.runtime/v02-20261207/web-charts/edge-final4/receipt.json) · [持久记录](../../../../.runtime/v02-20261207/web-charts/edge-final4/persisted-receipt.json) · [本地分片一](../../../../.runtime/v02-20261207/web-charts/final-0.xml) · [本地分片二](../../../../.runtime/v02-20261207/web-charts/final-1.xml) · [本地分片三](../../../../.runtime/v02-20261207/web-charts/final-2.xml)

「柱图」和「直方图」均可检索到 Python 制图签名，补跑相关供料、签名与 Web 回归 7 项。 [本地签名与 Web 复验](../../../../.runtime/v02-20261207/web-charts/final-discovery.xml)
