---
id: operations-local
title: 本地开发与源码验证
sidebar_position: 10
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/local-development/
source_paths:
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/config.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-server/src/main/resources/application.yml
  - master@stock-web/vite.config.ts
  - master@stock-desktop/package.json
  - master@AGENTS.md
---

# 本地开发与源码验证

## 一个分支，四个模块

`master` 是统一维护分支，模块为 `stock-core`、`stock-server`、`stock-web`、`stock-desktop`。旧文档中“切换不同分支才能看到另一模块”的操作不再适用。各模块独立构建，页面变更不自动重启交易服务。

## Python 环境与运行根

在源码根目录准备 Python 3.12；依赖以 `stock-core/pyproject.toml` 为准：

```powershell
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ./stock-core
.venv/Scripts/stock.exe --help
```

Linux 将解释器、命令路径换为 `.venv/bin/python`、`.venv/bin/stock`。不要沿用仓库根 `-e .`：Python 包已经位于 `stock-core/`。

`STOCK_TRADING_HOME` 显式指定运行根；未指定时 Windows 使用源码根目录，Linux 使用 `$HOME/stock-trading`。运行根保存 `data/` 和根 `*.env`；日志是 `data/logs/stock-trading.log`，不再是 `logs/run.log`。

应用按文件名顺序读取根 `*.env`，支持 UTF-8 / UTF-8 BOM，后读取项覆盖先读取项及同名进程环境。研究根与生产根必须分开；不要把真实券商凭据或服务器 SQLite 当成本地示例数据。

## 桌面研究与浏览器开发

| 方式 | 入口 | 特点 |
|---|---|---|
| Web 开发 | `npm --prefix stock-web run dev` | Vite 默认 5173，`/api` 与 `/ws` 代理到 Java 8080 |
| 研究界面预览 | `npm --prefix stock-web run dev:desktop` | 1420，仅预览界面，不等于真实 Tauri 进程能力可用 |
| Tauri 本地运行 | `npm --prefix stock-desktop run dev` | 使用 Rust 受限命令，发现 Python、按能力准备依赖并调用本地核心 |
| Java 查询服务 | `mvn -f stock-server/pom.xml spring-boot:run` | Web 服务，不是桌面研究运行前提 |

依赖安装、构建和启动须有当前任务授权。项目 Node 版本以 `.nvmrc` 为准。Java 默认数据目录为相对 `data`，日志为 `data/logs/stock-trading.log`；其他位置通过 `STOCK_TRADING_DATA_DIR` 和 `STOCK_TASK_LOG` 指定。服务运行目录影响相对路径，必须核对实际路径，不能把空目录当作真实空数据。

文档由 Vite 从根 `documents/` 编译；Java 本地文档根默认为 `README.md,documents`。Front Matter 必须从首行 `---` 开始，不能在其前插入注释。

## 研究入口不能混写

桌面结构化 `model-research` 接收 `name/model/date/split/capital/collect/force`，默认 `70:15:15`、本金 `10000`。本地 `stock model-research` 是配置执行、查询和比较入口，使用 `--config`、`--list`、`--show`、`--compare` 等，不接受一套凭空推导的桌面同名 flags。

浏览器模式没有 Tauri bridge 时，不能把页面渲染成功算作 Python 训练或数据预览能力验证。真实研究应在桌面进程中检查任务结果、Parquet、模型和研究记录。

## 默认检查边界

默认只修改源码并做引用扫描、语法人工检查、差异、编码与敏感信息扫描。未经当前请求授权，不运行测试、构建、启动、安装依赖、训练、回测或券商写接口。临时检查脚本放根 `.tmp/`，结束后删除，不新增 Python 正式测试目录。

验证分层记录：源码 → 构建 → 测试 → 页面/进程运行 → 服务器部署 → 真实交易。前一层不证明后一层；尤其不要为了验收文档执行 `broker-check` 或买卖命令。
