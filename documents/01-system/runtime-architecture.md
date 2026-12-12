---
id: runtime-architecture
title: 运行架构与组件边界
sidebar_position: 20
owner: system
type: architecture
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /system/runtime-architecture/
source_paths:
  - master@docker-compose.yml
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/runtime/server.py
  - master@stock-core/src/stock_trading/runtime/jobs.py
  - master@.github/config/stock-trading.cron
  - master@.github/script/scheduler.sh
  - master@.github/workflows/ci-cd.yml
  - master@stock-desktop/src-tauri/src/main.rs
---

# 运行架构与组件边界

## 线上三个容器

服务器沿 `master` 的 GitHub CI/CD 构建镜像，使用根 `docker-compose.yml` 部署三个服务。旧的“两容器 Web 旁挂宿主机独立 Python Wheel”不能继续作为默认安装架构。

| 服务 | 容器内入口 | 数据与网络边界 |
|---|---|---|
| `stock-web` | Nginx `80`，提供 React 与 `/api` 代理 | 连接 `console` 网络；宿主机默认绑定 `127.0.0.1:8088`，可用运行配置覆盖 |
| `stock-server` | Spring Boot `8080` | 连接 `console` 与内网 `core`；将宿主机数据只读挂载到 `/runtime/data` |
| `stock-core` | Python `8765` 内网接口与任务执行器 | 连接内网 `core` 和可出网的 `market`；对 `/runtime/data` 有写权限 |

Java 通过 `http://stock-core:8765` 调用固定接口。Python 使用独立 `STOCK_CORE_TOKEN`，启动时要求至少 32 个字符；只有 `/health` 不需要该凭据。核心端口没有 Compose 宿主机端口映射，不应直接暴露给浏览器。

Web 登录使用 Session，写请求校验 CSRF；登录还检查同源来源。Java 的凭据与 Python 内网凭据不是同一个用途，更不是券商密码。配置应保留在服务器根目录的环境文件，不嵌入前端制品。

## 统一入口与任务执行

`stock-core/pyproject.toml` 公开三个程序入口：

| 入口 | 定位 |
|---|---|
| `stock` | 面向人的命令入口，具体动作与参数见 `commands.py` |
| `stock-core-task` | 目录查询、任务提交/查询/日志，以及本地研究文件读取的结构化进程入口 |
| `stock-core-serve` | 服务器固定业务命令内网 HTTP 适配器 |

服务器设置 `STOCK_CORE_MODE=server` 时，`stock` 将任务提交到执行器；本地研究则通过同一个核心的 local 能力运行。HTTP、Web 与 Tauri 不提供任意 Shell 接口，命令和参数以 `runtime/catalog.py` 为准。

一次提交包含稳定的 `requestId`、固定 `action` 和结构化 `parameters`。提交后得到 `runId`，随后读取任务详情与脱敏日志。超时或通信不确定时先按原 `requestId` 查询，不能立即生成新请求重放交易。

| 任务状态 | 含义 |
|---|---|
| `PENDING` / `RUNNING` | 已登记待执行 / 正在执行，尚无成功结论 |
| `SUCCEEDED` | 核心动作正常完成，仍需检查业务结果和券商订单状态 |
| `PARTIAL` | 流程部分完成，例如数据采集未齐，不能当作完整成功 |
| `FAILED` | 执行失败，按错误与日志核对原因 |
| `INTERRUPTED` | 进程中断或恢复识别的未完成任务；交易需先核对券商事实，不自动重放 |

`command_run` 与 `runtime_model` 使用同一 `data/state/trading.db`，不另建任务数据库。任务登记锁与执行锁位于 `data/state/`；实际 worker 持有跨进程执行锁。不要把 Cron 脚本描述为独立业务调度框架，也不要把它逐次 `docker compose exec` 的退出码当作异步任务终态。

## 调度边界

根 `.github/config/stock-trading.cron` 使用 `CRON_TZ=Asia/Shanghai`，由操作系统调用 `.github/script/scheduler.sh`：

| 北京时间 | 工作日任务 | 作用 |
|---|---|---|
| 09:30 | `stock trade-sell` | 当前交易日上午卖出入口 |
| 14:00 | `stock trade-buy` | 当前交易日下午买入入口 |
| 16:10 | `stock after-close` | 依次采集、派生、准备和排名 |
| 20:20 | `stock order-review` | 同步券商事实，再评价已实现收益 |
| 周日 03:00 | `stock system-clean` | 清理过期数据 |

脚本在 `stock-core` 容器内调用命令；交易日、窗口及业务合法性仍由 Python 与券商判断，周一至周五的 Cron 表不等于交易日日历。服务器目录不提供 `model-train`、`model-backtests`、`model-stability` 或完整 `model-research` 训练任务。

## Windows 本地研究

Tauri 加载 `stock-web/src/research/` 研究界面，通过受限 Rust command 调用 Python 子进程，使用 JSON stdin/stdout 查询目录、提交任务和读取结果；不启动 Java 或本地 HTTP 服务。

桌面端发现可用 Python，按能力检查或准备依赖，并展示环境与任务进度。普通浏览器没有 Tauri bridge，不能执行本机 Python。浏览器能显示研究界面不等于已验证本地进程、依赖安装或文件预览。

研究数据目录独立于线上 `STOCK_TRADING_HOME`。本地导出选定模型包，服务器 Web 上传后由固定 `model-import` 命令校验并激活；这不是远程训练，也不上传本地 `trading.db`。

## 目录、发布与失败边界

Linux 宿主机运行根为 `$HOME/stock-trading`，包含 `data/`、`releases/`、`config/` 和 `*.env`；容器内核心运行根为 `/runtime`。模型包自己的版本目录是运行数据中的 `data/releases/`，不要与宿主机代码/部署配置的 `releases/` 混淆。

- 业务失败写入任务状态，不伪造后续步骤完成；`after-close` 在采集部分完成时不继续生成排名。
- 模型导入校验文件哈希、源码、依赖和交易/研究合同；已有线上行情只补缺，不用本地包覆盖已有事实，导入后必须生成新排名。
- 前端与后端文档随镜像更新；只上传 Markdown 或构建制品不等于正在运行的容器已替换。
- 发布验收应核对实际镜像标识、容器创建时间、运行与健康状态，并访问页面和接口。该证据不能替代真实成交验证。

本页为 2026-12-12 的源码级架构说明，未在此执行启动、构建、测试或真实交易。操作步骤见 [部署、发布与数据挂载](../04-operations/deployment-and-data-mounts.md)。
