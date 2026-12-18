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
  - master@deploy.sh
  - master@stock-core/install-scheduler.sh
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
- 本地与服务器的数据和状态互相隔离；模型通过 ZIP 导出和导入交付。

服务器 Compose 在宿主运行根读取 `.env`。至少配置 `CONSOLE_PASSWORD_HASH`、独立且至少 32 字符的 `STOCK_CORE_TOKEN` 和三个 `STOCK_*_IMAGE` 镜像地址；本地推送不会修改服务器环境文件。控制台凭据与券商凭据分开，禁止直接复制密码值到验收输出。

## 3. 标准服务器发布

本机需要 Docker Linux 容器环境、Maven、JDK 17、Node 22.22.3、npm、Python 3.12.0 和 uv。根 `.env` 配置 `ALIYUN_ACR_REGISTRY`（仓库域名）、`ALIYUN_ACR_NAMESPACE`、`ALIYUN_ACR_USERNAME` 和 `ALIYUN_ACR_PASSWORD`，密码不得进入版本库或日志。

服务器首次需单独放置 `docker-compose.yml`、`stock-core/scheduler.sh` 和 `stock-core/install-scheduler.sh`。在服务器根 `.env` 中将 `STOCK_CORE_IMAGE`、`STOCK_SERVER_IMAGE`、`STOCK_WEB_IMAGE` 分别设置为相应 ACR 仓库的 `latest` 标签，并为安装 Cron 的用户配置私有仓库 Docker 登录。确认认证和镜像地址可用后，从服务器运行 `bash stock-core/install-scheduler.sh` 安装调度；安装后立即启用每 5 分钟镜像检查。不要将本地 `.env` 复制到服务器覆盖运行凭据。

Windows 可双击项目根目录的 `deploy.cmd` 构建并推送全部镜像；也可用 `bash deploy.sh stock-web` 指定单个模块。脚本从本地 `master` 当前提交快照构建，未提交的工作区改动不进入镜像；部署脚本自身须先提交。镜像包含版本标签和 `latest` 标签，推送成功不等于服务器更新成功。

服务器 Cron 每 5 分钟逐个拉取并更新对应服务；镜像或服务配置变化时可能重建，Web 更新不会连带重启 Core。Core 更新不自动避开交易窗口或正在执行的任务；三个模块分别推送时可能短暂混用不同版本。拉取或更新失败记录到 `data/logs/stock-trading.log`，不自动回滚或清理旧镜像，SQLite 备份须单独安排。Compose 和 Cron 文件的后续变更需单独同步。

## 4. 数据与模型首次就绪

容器健康不等于已具备行情、模型和排名。研究在本地完成后，使用受限 `model-export` 导出 ZIP；服务器上传与 `model-import` 核验哈希、依赖、源码和合同后切换模型。模型包最多 512 MiB，不包含行情、Qlib 准备数据或本地 SQLite；订单与持仓关联不得覆盖，导入后需要重新生成相应排名。

服务器须自行采集足够的历史行情并完成派生；首次在命令中心执行 `model-prepare` 时显式填写历史日期范围，之后才能使用已有上下文增量准备并生成排名。运行数据全量回填必须指定范围并与每日增量分开。

升级已有服务器时，旧模型包的 `data/releases/<packageId>/models/prepared/` 不再作为推理数据目录。升级前应确认服务器自身行情覆盖所需历史范围，并在升级后使用明确日期范围重新准备；未准备完成时收盘排名会失败。旧制品不会自动删除或迁移。

## 5. 日常调度

| 上海时间 | 固定入口 | 意义 |
|---|---|---|
| 每 5 分钟 | 镜像更新检查 | 拉取并更新发生变化的服务 |
| 工作日 09:30 | `stock trade-sell` | 当前日卖出入口 |
| 工作日 14:00 | `stock trade-buy` | 当前日逐排名筛选买入 |
| 工作日 16:10 | `stock after-close` | 串行采集、派生、准备、排名 |
| 工作日 20:20 | `stock order-review` | 同步券商事实、结算并复盘 |
| 周日 03:00 | `stock system-clean` | 过期数据清理 |

Cron 配置位于 `stock-core/scheduler.sh`，安装后的调度脚本调用 Python 容器。服务器 CLI 负责提交固定目录任务；还须查看最终任务状态。节假日和业务日期由核心处理，不由 Cron 是否被触发来证明成交。

以上是当前 L1/L2 默认时序。L3 研究具有不同卖出窗口，不应仅更换激活模型就宣称现有默认 Cron 已完整匹配它。

## 6. 部署后验收

分别记录：构建/测试结论 → 新容器镜像 SHA、Created、健康 → `/healthz` 和 `/api/system/health` → 登录后实际页面、文档搜索及内部跳转 → 目标数据路径和只读查询。

HTTP 200 可能只是 SPA 壳，不能代替文档内容验收；任务已接收不能代替任务完成。不要为验收运行 `broker-check`（真实权限委托探测）、`trade-buy` 或 `trade-sell`。真实交易验证必须有另行授权与券商事实，本手册不提供任何“已实盘通过”的承诺。
