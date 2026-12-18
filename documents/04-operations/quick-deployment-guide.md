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
uv pip install --python .venv/Scripts/python.exe -e './stock-core[local]'
.venv/Scripts/stock.exe --help
```

Linux 使用 `.venv/bin/python` 和 `.venv/bin/stock`。依赖事实源为 `stock-core/pyproject.toml`，生产 Python 镜像按 `stock-core/uv.lock` 安装基础依赖，不包含 `local` extra 的 XGBoost；XGBoost 和包含它的集成模型需要另行构建含该依赖的镜像，不能在默认服务器镜像运行。发布前应确认线上激活模型类型。

本地通过 Python CLI 运行研究；先核对运行根和数据范围，再明确研究合同与切分。训练、回测会消耗资源，不能作为安装或发布健康检查。

## 2. 运行目录与凭据

- 显式设置 `STOCK_TRADING_HOME` 可选择运行根；默认 Windows 为源码根、Linux 为 `$HOME/stock-trading`。
- 运行数据为 `data/`，SQLite 为 `data/state/trading.db`，日志为 `data/logs/stock-trading.log`。
- 根 `*.env` 只放本机环境；账号、密码、Token、股东账号、Cookie 与签名不得写入文档、数据库、日志或版本库。
- 本地与服务器的数据和状态互相隔离；模型通过 ZIP 导出和导入交付。

服务器 Compose 在宿主运行根读取 `.env`。至少配置 `CONSOLE_PASSWORD_HASH` 与独立、至少 32 字符的 `STOCK_CORE_TOKEN`；部署脚本更新所选服务的镜像变量。控制台凭据与券商凭据分开，禁止直接复制密码值到验收输出。

## 3. 标准服务器发布

本机需要 Linux Docker 引擎、Maven、JDK 17、Node 22.22.3、npm、Python、uv 和 Python 的 Paramiko；Windows 可使用 WSL 默认发行版中的 Docker。根 `.env` 配置 `SERVER_IP`、`SERVER_USER`、`SERVER_PASS`，SSH 主机密钥须事先核验并写入本机 `known_hosts`；密码不得进入命令行、版本库或日志。

服务器需要 Docker Compose、flock 和 crontab；不需要 Git、Maven、Node 或应用镜像仓库。本地首次构建 Core 镜像或依赖变化时，安装锁定依赖和系统库可能需要网络。Windows 可双击根目录的 `deploy.cmd` 部署全部模块；也可用 `bash deploy/deploy.sh stock-web` 指定单个模块。首次发布使用 `all`。脚本从 `master` 当前提交快照构建，未提交的改动不会进入制品，部署脚本自身须先提交。

本地生成 JAR、dist、wheel 和完整 Docker 镜像后通过 SSH 上传镜像文件；服务器加载镜像并重启所选服务，发布 Core 时更新 Cron。切换前保留一份 `.env` 和 Compose 到 `.deploy-previous/`；失败时直接报错，需要时先人工恢复并检查，避免重试覆盖备份。发布不备份 SQLite，日常备份须另行安排。成功后只清理本流程产生且不再使用的旧镜像，保留切换前及容器使用中的镜像。

发布不会暂停既有 Cron，不应在交易窗口内未经评估重启 Core。

## 4. 数据与模型首次就绪

容器健康不等于已具备行情、模型和排名。研究在本地完成后，使用受限 `model-export` 导出 ZIP；服务器上传与 `model-import` 核验哈希、依赖、源码和合同后切换模型。模型包最多 512 MiB，不包含行情、Qlib 准备数据或本地 SQLite；订单与持仓关联不得覆盖，导入后需要重新生成相应排名。

服务器须自行采集足够的历史行情并完成派生；首次在命令中心执行 `model-prepare` 时显式填写历史日期范围，之后才能使用已有上下文增量准备并生成排名。运行数据全量回填必须指定范围并与每日增量分开。

升级已有服务器时，旧模型包的 `data/releases/<packageId>/models/prepared/` 不再作为推理数据目录。升级前应确认服务器自身行情覆盖所需历史范围，并在升级后使用明确日期范围重新准备；未准备完成时收盘排名会失败。旧制品不会自动删除或迁移。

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
