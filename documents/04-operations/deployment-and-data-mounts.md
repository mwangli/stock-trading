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
  - master@deploy/deploy.sh
  - master@deploy/install-release.sh
  - master@deploy/scheduler.sh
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

## SSH 本地构建部署

`master` 是唯一主维护与发布来源。经授权后，从本地运行 `deploy/deploy.sh <SSH主机> <模块>`，模块为 `all` 或 `stock-web`、`stock-server`、`stock-core`。首次发布使用 `all`。脚本使用当前提交的快照，未提交的工作区改动不会进入镜像；部署脚本自身的改动须先提交。SSH 使用预先核验的主机密钥，服务器无需访问 Git 仓库。

部署步骤：

1. 将本地当前 `master` 提交导出到 `.tmp/`，使用 Maven、Node 和 uv 生成所选模块的 JAR、前端 dist 和 Python wheel；本地不需要 Docker。
2. 通过 SSH 发送所选制品、Dockerfile、Compose 和包含 Cron 配置的调度脚本。服务器使用已准备的 JDK 17、Nginx 和 Python 基础镜像构建所选应用镜像，不访问应用镜像仓库；Core 构建需要安装锁定的依赖和系统库，可能需要访问软件源。
3. 保留一份运行根 `.env` 和 Compose 配置，只更新所选服务的镜像变量；SQLite 日常备份须单独安排。
4. 在原运行根执行 `up --no-build --pull never --no-deps --wait`，发布 Core 时安装调度，并打印容器镜像、创建时间及健康状态。
5. 健康后仅清理本项目不再使用的旧镜像，保留切换前镜像和所有容器使用中的镜像；不主动清理共享构建缓存。

不执行全局 Docker 清理；历史备份、业务数据和其他项目镜像不自动删除。链路不运行模型训练、回测或手工交易。服务启动后既有 Cron 仍按原计划工作，发布不是停用自动交易的开关。

## 发布边界与恢复

只发布所改服务，Web 改动不必重启 Core。文档源改变时：Web 制品需要重新打包 Markdown，Server 镜像也需要带入新的文档索引源，不能只上传一个静态目录就声称两端已同步。

发布前的 `.env` 和 Compose 配置保存在 `.deploy-previous/`，下一次发布会覆盖这份备份。失败时脚本直接报错，需要时先人工恢复配置并检查容器，再重试发布，以免覆盖失败前的备份；发布不备份或恢复 Cron 和 SQLite。新版本若修改数据库，恢复旧镜像不会撤销数据库变更。既有 `releases/` 历史备份保留原处。

不论数据目录使用默认路径还是自定义路径，均须单独安排实际 SQLite 的日常备份；发布脚本不备份数据库。服务器现有非项目容器和运行数据不应作为清理目标。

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

`deploy/scheduler.sh` 中的 Cron 配置声明 `CRON_TZ=Asia/Shanghai`，09:30 卖、14:00 买、16:10 `after-close`、20:20 `order-review`、周日 03:00 清理。调度器经 `docker compose exec -T stock-core` 提交命令，错误输出追加到 `data/logs/stock-trading.log`。

服务器 CLI 返回的是任务提交结果。真正的采集/交易/复盘在执行器中完成，必须核对任务终态和日志；不再把旧 Shell `flock`、旧 Wheel 安装路径或 09:35 / 13:05 调度描述为当前实现。

## 验收证据

- 源码层：路径、镜像 COPY、目录加载、只读权限和命令目录一致。
- 构建层：记录本机构建的提交、各模块结果及错误，不将构建等同于测试通过。
- 容器层：实际 `docker ps` / `inspect` 的镜像 SHA、创建时间、健康与挂载；旧容器不得仍占服务入口。
- 访问层：健康接口、有效登录、文档数量、内容、搜索、内部链接与控制台错误。
- 业务层：相应任务终态及数据制品，而非仅 HTTP 200。
- 真实交易层：另行授权后的券商事实；不能由以上任一层代替。
