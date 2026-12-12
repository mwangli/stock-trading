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
  - master@.github/workflows/ci-cd.yml
  - master@.github/script/deploy-images.sh
  - master@docker-compose.yml
---

# 快速部署手册

本手册区分本地研究与服务器运行。不要再切换旧业务分支、执行已删除的 `stock-help` / `stock-trading` 多入口或照搬旧 Wheel 标签安装流程。

## 1. 本地准备

在 `master` 源码根目录使用 Python 3.11–3.12，推荐 3.12：

```powershell
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ./stock-core
.venv/Scripts/stock.exe --help
```

Linux 使用 `.venv/bin/python` 和 `.venv/bin/stock`。依赖事实源为 `stock-core/pyproject.toml`，生产 Python 镜像按 `stock-core/uv.lock` 安装。

桌面通过 `stock-desktop` Tauri 调用同一核心；Python 自动发现和按能力安装依赖不等于已经执行研究任务。先核对运行根和 Parquet 文件实际预览，再选择模型、明确日期范围和切分。训练、回测会消耗资源，不能作为安装或发布健康检查。

## 2. 运行目录与凭据

- 显式设置 `STOCK_TRADING_HOME` 可选择运行根；默认 Windows 为源码根、Linux 为 `$HOME/stock-trading`。
- 运行数据为 `data/`，SQLite 为 `data/state/trading.db`，日志为 `data/logs/stock-trading.log`。
- 根 `*.env` 只放本机环境；账号、密码、Token、股东账号、Cookie 与签名不得写入文档、数据库、日志或版本库。
- 本地研究与线上交易状态隔离，不上传本地 SQLite。

服务器 Compose 在宿主运行根读取 `.env`。至少配置 `CONSOLE_PASSWORD_HASH` 与独立、至少 32 字符的 `STOCK_CORE_TOKEN`；镜像地址为 `STOCK_WEB_IMAGE`、`STOCK_SERVER_IMAGE`、`STOCK_CORE_IMAGE`。控制台凭据与券商凭据分开，禁止直接复制密码值到验收输出。

## 3. 标准服务器发布

沿现有 `.github/workflows/ci-cd.yml`：

1. 审查并提交本次改动，推送统一维护分支 `master`。
2. Push CI 执行 Python 语法/Wheel、Java 包、Web 构建及桌面检查；这一步本身不部署。
3. 手工触发工作流，设置 `deploy=true`，`modules` 选择 `stock-web`、`stock-server`、`stock-core` 或 `all`。
4. GitHub Runner 构建镜像并推到已配置仓库；镜像标签为完整提交 SHA。
5. 部署脚本在服务器拉取指定镜像，更新 Compose、等待健康，并输出实际容器镜像、创建时间和健康状态。

初次部署要求 `all` 并预先准备根 `.env`；后续按模块发布。文档页加载变更发布 Web，后端索引变更发布 Server，无需为了页面更新重启 Core。每次发布会保留该发布目录的 `previous` 备份；当前脚本不支持在同一发布 SHA 下反复创建该备份，不能将工作流重跑当作无条件幂等操作。

不使用“本机构建后上传服务器手工构建”的旁路。环境、镜像仓库、主机身份校验和访问权限由既有 GitHub production 配置提供，不把凭据写入源码。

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

模板是 `.github/config/stock-trading.cron`，通过 `scheduler.sh` 调用 Python 容器。服务器 CLI 负责提交固定目录任务；还须查看最终任务状态。节假日和业务日期由核心处理，不由 Cron 是否被触发来证明成交。

以上是当前 L1/L2 默认时序。L3 研究具有不同卖出窗口，不应仅更换激活模型就宣称现有默认 Cron 已完整匹配它。

## 6. 部署后验收

分别记录：构建/测试结论 → 新容器镜像 SHA、Created、健康 → `/healthz` 和 `/api/system/health` → 登录后实际页面、文档搜索及内部跳转 → 目标数据路径和只读查询。

HTTP 200 可能只是 SPA 壳，不能代替文档内容验收；任务已接收不能代替任务完成。不要为验收运行 `broker-check`（真实权限委托探测）、`trade-buy` 或 `trade-sell`。真实交易验证必须有另行授权与券商事实，本手册不提供任何“已实盘通过”的承诺。
