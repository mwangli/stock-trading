---
id: operations-deployment
title: 部署、发布与数据挂载
sidebar_position: 20
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/deployment/
source_paths:
  - master@deploy.sh
  - master@stock-core/install-scheduler.sh
  - master@stock-core/scheduler.sh
  - master@stock-core/Dockerfile
  - master@stock-server/Dockerfile
  - master@stock-web/Dockerfile
  - master@docker-compose.yml
---

# 部署、发布与数据挂载

## 三容器拓扑

| 服务 | 角色 | 边界 |
|---|---|---|
| `stock-web` | Nginx 静态 Web、`/api` 和 `/ws` 反向代理 | 不直接读写 SQLite、不持有券商协议 |
| `stock-server` | Java 认证、只读数据查询、受限任务和模型包转发 | 只能通过 Python 内网调用，不执行任意 Shell |
| `stock-core` | Python 固定命令执行器，内网默认 8765 | 唯一业务状态写入者，生产不开放训练回测 |

Compose 的 `console` 网络连接前后端，`core` 为内部网络连接 Java 与 Python，`market` 为 Python 外部数据访问。默认 Web 绑定 `127.0.0.1:8088`，生产对外入口取决于根环境中的 `STOCK_WEB_BIND`、`STOCK_WEB_PORT` 或宿主代理，不能仅凭默认文件猜测公网端口。

## 镜像仓库与定时更新

`master` 是唯一主维护与发布来源。本地从当前提交构建 JAR、dist、wheel 和 Linux Docker 镜像，推送 ACR 版本标签和 `latest` 标签；可指定单个模块。本地不通过 SSH 发布，服务器不需要 Git、Maven 或 Node。

服务器首次单独准备运行根的 Compose、环境文件、`stock-core/scheduler.sh` 和 `stock-core/install-scheduler.sh`。将三个 `STOCK_*_IMAGE` 指向对应仓库的 `latest`，并以 Cron 所属用户配置 Docker 私有仓库认证；确认配置后运行安装脚本。Cron 每 5 分钟逐个拉取镜像并执行对应服务的 Compose 更新；镜像或服务配置变化时可能重建该服务，拉取失败直接报错；更新过程使用锁避免重叠。

Core 更新可能中断交易或运行中的任务，脚本不自动避开交易窗口。不同服务的镜像独立推送，更新时可能短暂混用版本；推送成功不代表线上服务已更新。应核对容器镜像、创建时间和健康状态。

不执行全局 Docker 清理；历史备份、业务数据和其他项目镜像不自动删除。链路不运行模型训练、回测或手工交易。服务启动后既有 Cron 仍按原计划工作，发布不是停用自动交易的开关。

## 发布边界与恢复

只发布所改服务，Web 改动不必重启 Core。文档源改变时：Web 制品需要重新打包 Markdown，Server 镜像也需要带入新的文档索引源，不能只上传一个静态目录就声称两端已同步。

镜像推送不更新服务器上的 Compose 或 Cron 文件，此类配置需要单独同步。发布不自动备份 SQLite、回滚或清理旧镜像；SQLite 日常备份须单独安排，镜像和仓库版本需要人工检查与清理。历史备份、业务数据和其他项目镜像不自动删除。

## 挂载与凭据

| 来源 | 容器目标 | 权限 / 用途 |
|---|---|---|
| `${STOCK_DATA_DIR:-./data}` | Core `/runtime/data` | 可写，唯一业务权威 |
| 同一数据源 | Server `/runtime/data` | 只读，SQLite / Parquet / 日志查询 |
| 根 `.env` 或 `STOCK_ENV_FILE` | Core 运行环境 | 券商及内网参数；不挂给前端 |
| 镜像内 README 和 `documents/` | Server `/app/documents` | 文档 API 和检索源，不包含环境文件 |
| 前端构建制品 | Nginx `/usr/share/nginx/html` | Markdown 已编译到资源，不依赖运行时读取宿主文档 |

`STOCK_CORE_TOKEN` 为至少 32 字符的独立凭据，仅内网核心调用使用；Web 写接口仍须登录与 CSRF。Java 不获得券商凭据，生产 SQLite 不挂为可写。`STOCK_TRADING_HOME=/runtime` 是容器内部运行根，不是宿主机源码目录。

## Cron 和异步任务

`stock-core/scheduler.sh` 中的 Cron 配置声明 `CRON_TZ=Asia/Shanghai`，09:30 卖、14:00 买、16:10 `after-close`、20:20 `order-review`、周日 03:00 清理。调度器经 `docker compose exec -T stock-core` 提交命令，错误输出追加到 `data/logs/stock-trading.log`。

服务器 CLI 返回的是任务提交结果。真正的采集/交易/复盘在执行器中完成，必须核对任务终态和日志；不再把旧 Shell `flock`、旧 Wheel 安装路径或 09:35 / 13:05 调度描述为当前实现。

## 验收证据

- 源码层：路径、镜像 COPY、目录加载、只读权限和命令目录一致。
- 构建层：记录本机构建的提交、各模块结果及错误，不将构建等同于测试通过。
- 容器层：实际 `docker ps` / `inspect` 的镜像 SHA、创建时间、健康与挂载；旧容器不得仍占服务入口。
- 访问层：健康接口、有效登录、文档数量、内容、搜索、内部链接与控制台错误。
- 业务层：相应任务终态及数据制品，而非仅 HTTP 200。
- 真实交易层：另行授权后的券商事实；不能由以上任一层代替。
