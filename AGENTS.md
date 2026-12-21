# data_kratos

从零重建的本地数据分析助手（StartZero）。后端在 `src/data_kratos/`，需求在 `docs/product/`，设计与开发计划在 `docs/design/`，网页界面在 `web/`（Next.js 静态导出，打包进后端由本机服务提供）。

## 常用命令

- 后端测试：`uv run pytest`。其中 `tests/import_rules.py` 是跨包依赖的单一来源，新增跨包依赖和存储操作名要登记在那里。
- 静态检查：`uvx ruff check --select F401,F811,F821,F841 src tests scripts`，保持无告警。
- 网页构建：`npm --prefix web run build`，再执行 `python scripts/package_web.py` 打包进后端。本机服务在启动时读取打包清单，改完要重启实例才生效。
- 网页旅程：`node tests/web/<名称>.cjs <Playwright 模块的绝对路径>`，或 `.venv/Scripts/python.exe -X utf8 tests/web/<名称>.py`。Node 旅程的模块路径必须是绝对路径：`.venv/Lib/site-packages/playwright/driver/package`。

## 硬约束

- 远端仓库是公开的。真实业务数字、真实表名、`测试数据/` 下的文件和任何凭据都不得提交。`测试数据/` 没有被忽略，禁止 `git add -A`。
- 工作区和暂存区由多人共用：只暂存自己的改动，不提交别人的半成品。未经用户要求不提交、不推送。
- V0.3 已定稿并推送。新需求写进 V0.4 或更晚版本的需求、计划与设计文档，不改 V0.3 的文档。
- 需求、设计和计划文档是判断的依据。按文档条款实现，不另加文档没有要求的校验、闸门或契约。
- 改动用户看得见的界面之前，先读 [web/AGENTS.md](web/AGENTS.md)。
