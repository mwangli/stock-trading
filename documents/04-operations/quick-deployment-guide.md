---
id: operations-quick-deployment
title: 快速部署手册
sidebar_position: 5
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/quick-deployment/
source_paths:
  - master@stock-core/pyproject.toml
  - master@stock-core/uv.lock
  - master@stock-core/src/stock_trading/config.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@deploy/deploy.sh
  - master@deploy/install-release.sh
  - master@docker-compose.yml
---

# 快速部署手册

本手册区分本地研究与服务器运行。不要再切换旧业务分支、执行已删除的 `stock-help` / `stock-trading` 多入口或照搬旧 Wheel 标签安装流程。

## 1. 本地准备

在 `master` 源码根目录使用 Python 3.12.0：

```powershell
uv python install 3.12.0
uv venv --python 3.12.0 .venv
uv pip install --python .venv/Scripts/python.exe -e ./stock-core
.venv/Scripts/stock.exe --help
```

Linux 使用 `.venv/bin/python` 和 `.venv/bin/stock`。依赖事实源为 `stock-core/pyproject.toml`，生产 Python 镜像按 `stock-core/uv.lock` 安装。

本地通过 Python CLI 运行研究；先核对运行根和数据范围，再明确研究合同与切分。训练、回测会消耗资源，不能作为安装或发布健康检查。

## 2. 运行目录与凭据

- 显式设置 `STOCK_TRADING_HOME` 可选择运行根；默认 Windows 为源码根、Linux 为 `$HOME/stock-trading`。
- 运行数据为 `data/`，SQLite 为 `data/state/trading.db`，日志为 `data/logs/stock-trading.log`。
- 根 `*.env` 只放本机环境；账号、密码、Token、股东账号、Cookie 与签名不得写入文档、数据库、日志或版本库。
- 本地与服务器的数据和状态支持双向同步；同步状态库前需确认命令范围与覆盖语义。

服务器 Compose 在宿主运行根读取 `.env`。至少配置 `CONSOLE_PASSWORD_HASH` 与独立、至少 32 字符的 `STOCK_CORE_TOKEN`；部署脚本更新所选服务的 `STOCK_WEB_IMAGE`、`STOCK_SERVER_IMAGE` 或 `STOCK_CORE_IMAGE`。控制台凭据与券商凭据分开，禁止直接复制密码值到验收输出。

## 3. 标准服务器发布

发布前在本机配置 SSH 主机身份验证，并准备构建所选模块的 Maven、JDK 17、Node 22.22.3、npm、Python 3.12.0 和 uv；本机不需要 Docker。服务器需要 Docker Compose、flock 和 crontab，不需要 Git、Maven 或 Node，也不依赖应用镜像仓库。Core 镜像安装 Python 锁定依赖及系统库时可能需要网络。

服务器预先准备的基础镜像：Core 使用 `python:3.12.0-slim`，Server 使用 `eclipse-temurin:17-jre-jammy`，Web 使用 `nginx:1.27-alpine`。本机需预留构建制品空间，服务器需预留新旧镜像共存空间。

Windows 可双击项目根目录的 `deploy.cmd`，默认读取根 `.env` 中的 `SERVER_IP` 和 `SERVER_USER` 并部署全部模块；需要安装 Git for Windows，配置 SSH 密钥或在提示时输入 SSH 密码，脚本不会使用 `SERVER_PASS` 自动登录。双击会启动真实服务器发布，请避开交易和关键任务窗口。

也可从本地 Git Bash 执行：

```bash
bash deploy/deploy.sh <SSH主机> all
```

首次发布使用 `all`；后续可以将 `all` 改为 `stock-web`、`stock-server` 或 `stock-core`。SSH 主机可使用已配置的别名，主机指纹必须事先核验并写入 known_hosts。

脚本从本地 `master` 当前提交快照构建并上传所选制品，工作区未提交改动不会进入制品，部署脚本自身必须与提交一致。服务器使用本地基础镜像构建应用镜像，并等待所选服务健康。切换前保留一份运行环境和 Compose 配置到 `.deploy-previous/`；失败时直接报错，需要时先人工恢复并检查容器，再重试以免覆盖失败前的备份。SQLite 日常备份须另行安排。成功后仅清理该流程产生的服务器本地旧镜像，保留上一版本和容器使用中的镜像；不清理共享构建缓存或历史备份。

文档页加载变更发布 Web，后端索引变更发布 Server，无需为了页面更新重启 Core。发布不会暂停现有 Cron，不应在交易窗口内未经评估重启交易容器。

## 4. 数据与模型首次就绪

容器健康不等于已具备行情、模型和排名。研究在本地完成后，使用受限 `model-export` 导出包；服务器上传与 `model-import` 核验哈希、依赖、源码和合同后切换模型。模型包最多 512 MiB，不包含本地 SQLite，已有线上行情只补缺，订单与持仓关联不得覆盖；导入后需要重新生成相应排名。

运行数据全量回填必须指定范围并与每日增量分开。不要用同步整个 `data/` 或 `system-push --force` 的方式替代模型交付，更不能覆盖生产状态库。

## 5. 日常调度

| 上海时间 | 固定入口 | 意义 |
|---|---|---|
| 工作日 09:30 | `stock trade-sell` | 当前日卖出入口 |
| 工作日 14:00 | `stock trade-buy` | 当前日逐排名筛选买入 |
| 工作日 16:10 | `stock after-close` | 串行采集、派生、准备、排名 |
| 工作日 20:20 | `stock order-review` | 同步券商事实、结算并复盘 |
| 周日 03:00 | `stock system-clean` | 过期数据清理 |

Cron 配置位于 `deploy/scheduler.sh`，安装后的调度脚本调用 Python 容器。服务器 CLI 负责提交固定目录任务；还须查看最终任务状态。节假日和业务日期由核心处理，不由 Cron 是否被触发来证明成交。

以上是当前 L1/L2 默认时序。L3 研究具有不同卖出窗口，不应仅更换激活模型就宣称现有默认 Cron 已完整匹配它。

## 6. 部署后验收

分别记录：构建/测试结论 → 新容器镜像 SHA、Created、健康 → `/healthz` 和 `/api/system/health` → 登录后实际页面、文档搜索及内部跳转 → 目标数据路径和只读查询。

HTTP 200 可能只是 SPA 壳，不能代替文档内容验收；任务已接收不能代替任务完成。不要为验收运行 `broker-check`（真实权限委托探测）、`trade-buy` 或 `trade-sell`。真实交易验证必须有另行授权与券商事实，本手册不提供任何“已实盘通过”的承诺。
