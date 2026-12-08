# V02-07 受权文件分页与枚举验证

2026-12-07，Windows 与 Edge 158.0.4370.61。`inspect` 的 `file` 和 `files` 与 Web 会话文件接口复用同一授权投影。精确引用定位已登记的源版、完成的上传票据、带父依赖的结果或已登记的程序输出，以及现有登记方法的版本资料。逻辑路径用于匹配及排序。Excel 沿工作表预览入口；已有结果页沿行分页。 [V02-07 设计](../../v0.2-development-design.md#v02-07-受权文件分页与枚举) · [数据 PRD](../../../product/data-sources-and-operations.md#读文件字段范围与身份)

## UTF-8 原件复原

Edge 从普通上传入口登记原件，通过同会话 HTTP 读取，以首个 SHA 续读。**2,333 个 Unicode 码点、6,963 字节**分成 **33 页**。其中有单字符页、2,000 字符页和短终页。BOM、CRLF、独立 CR、中文及补充平面字符完整保留。偏移等于文件末尾返回空终页，超末尾 400，预期 SHA 变化 409。拼接产物 SHA-256 为 `171a047c1c60a16f46d0ea9b38e3b1229660eb5e3fb3d0e20bff2f3dcc1c4d03`，与原件逐字节相同。本地另验空登记文件、上传票据解析及换版后按旧精确引用继续读原件。 [本地小页和旧版](../../../../.runtime/v02-20261207/file-reads/local/test_web_pages_reconstruct_ori0/receipt.json) · [Edge 原件](../../../../.runtime/v02-20261207/file-reads/edge-verified/original.csv) · [Edge 拼接结果](../../../../.runtime/v02-20261207/file-reads/edge-verified/reconstructed.csv)

## 跨会话与撤权

两个会话分别上传同名异值文件，两份原件取得独立引用。其他会话使用左侧文件引用返回 **403**，枚举仅显示本会话的同名文件。撤销左侧源版后，左侧续页返回 **403**，右侧仍可读取。模型在正常会话里经 `inspect` 枚举及读取，后续拟发消息扣留撤权文件的旧回包，重读返回 `revoked`。本地验证依赖该源版的父结果及派生结果也拒绝读取。

首次 Edge 截图发现读取接口虽已拒绝，原先打开的来源面板仍留有旧预览。已修正受拒后的渲染，完整重跑确认旧预览清空，刷新时旧答案按当前读权裁剪。 [本地会话隔离](../../../../.runtime/v02-20261207/file-reads/local/test_session_and_revoked_sourc0/receipt.json) · [本地模型收据](../../../../.runtime/v02-20261207/file-reads/local/test_model_inspect_pages_then_0/receipt.json) · [Edge 撤权页面](../../../../.runtime/v02-20261207/file-reads/edge-verified/revocation.png)

## 枚举时点与范围

本地和 Edge 均在 SQLite 候选快照完成后暂停该次枚举。Edge 用正常上传入口加入新文件，再通过会话分析登记一个新结果。原枚举保留 **4 项**，两份新登记均未出现。再次枚举有 **6 项**，与原范围加两份新登记一致。本地补验匹配、稳定排序、正整数限额、无匹配和空集合。文件失权或原件不可读时只报告受限遗漏，不带名称和内容。 [本地并发收据](../../../../.runtime/v02-20261207/file-reads/local/test_snapshot_excludes_source_0/receipt.json) · [Edge 完整收据](../../../../.runtime/v02-20261207/file-reads/edge-verified/browser-receipt.json)

## 失败原因与回归

本地正常 HTTP 入口分别拒绝非法页位、页大小、摘要、路径、无效 UTF-8、损坏及缺失原件。用临时 Windows 目录联接验证即使目标字节相同，链接偏离原件登记位置也被拒绝并从枚举省略，恢复登记位置后成功读回。 [参数及原件收据](../../../../.runtime/v02-20261207/file-reads/local/test_invalid_page_locations_an0/receipt.json) · [Windows 目录联接收据](../../../../.runtime/v02-20261207/file-reads/junction-verified/receipt.json)

首次组合回归发现上传响应从首次登记取格式成功，Excel 重送的旧登记投影缺少该字段。已统一由登记文件名识别格式，重送、选表和旧版读回复验通过。V02-07、Excel、文本格式、证据和导入守卫组合 **40 项通过**，全量 **235 项通过**。Edge 共 10 次脚本派发，真实模型调用 **0 次**。 [组合回归 JUnit](../../../../.runtime/v02-20261207/file-reads/local.xml) · [全量 JUnit](../../../../.runtime/v02-20261207/file-reads/full.xml) · [Edge 脚本派发](../../../../.runtime/v02-20261207/file-reads/edge-verified/dispatches.jsonl)
