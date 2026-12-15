---
id: code-frontend-platforms
title: PC、移动端与桌面研究界面
sidebar_position: 20
owner: code
type: implementation
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /code/frontend-dual-platform/
source_paths:
  - master@stock-web/src/App.tsx
  - master@stock-web/src/app/usePlatform.ts
  - master@stock-web/src/desktop/DesktopApp.tsx
  - master@stock-web/src/mobile/MobileApp.tsx
  - master@stock-web/src/mobile/layouts/MobileLayout.tsx
  - master@stock-web/src/commands/transport.ts
  - master@stock-web/scripts/check-platform-boundaries.mjs
---

# PC、移动端与桌面研究界面

> 历史说明：桌面研究应用及其 Tauri 桥接已移除；以下涉及桌面研究的入口、目录、transport 和命令仅保留为历史设计。当前 Web 仅保留 PC 与移动端，本地研究通过 Python CLI 进行。

## 三个界面入口

当前前端在同一 `stock-web` 工程维护，但不能把所有模式当成同一个浏览器页面：

| 模式 | 入口与组件树 | 运行对象 |
|---|---|---|
| PC Web | `App.tsx` → `DesktopApp` | Java 查询接口与服务器固定命令 |
| 移动 Web | `App.tsx` → `MobileApp` | 共享认证/请求能力，但独立移动页面 |
| Windows 桌面研究 | `VITE_APP_MODE=desktop` → `DesktopResearchApp` | Tauri bridge 与本地 Python |

Web 模式用视口选择 PC 或移动组件树；desktop 构建模式直接选择研究工作台，不启动 Web 的登录和 PC/移动路由。共享研究界面是同一前端源码工程被 Tauri 复用，不代表线上 Web 已开放本地训练或任意本机访问。

## 目录边界

```text
stock-web/src/
├── desktop/     # PC Web 路由、布局、页面与样式
├── mobile/      # 移动 Web 路由、布局、页面与样式
├── research/    # 本地研究工作台、Parquet 预览、比较与交付
├── commands/    # 固定命令界面、类型与两种 transport
├── app/         # 平台识别
├── auth/        # Web 共享认证
├── theme/       # 共享主题
├── utils/       # 请求、时间与健康辅助
└── store/       # 无布局状态
```

PC 与移动端仍是两套组件树，不是同一 DOM 的简单媒体查询重排。`usePlatform.ts` 以 `max-width: 991px` 为移动边界，跨边界时重载地址，避免另一平台的页面状态和样式残留。

## 当前 Web 路由

PC 端包含收益总览、行情、股票资料、历史委托、闭环交易、模型、命令中心、Agent、日志和文档。`/docs/*` 是 PC 文档工作台；进入业务页面前需要有效 Web Session。

移动端当前有 **五个** 主入口，不能沿用旧文档“四个固定入口”的描述：

1. `/dashboard`：收益总览。
2. `/tradeRecords`：交易记录。
3. `/commands`：命令中心。
4. `/agentConversation`：智能对话。
5. `/logs`：运行日志。

`MobileLayout` 的菜单与横向切页顺序采用这五项。移动端对 `/docs/*`、行情、股票资料、模型等 PC 专属地址重定向到总览；旧订单/任务别名分别转向交易记录或命令中心，不导入 PC 文档组件树。

命令中心在 PC 与移动端共用命令目录和 transport，而不是让移动端自行实现交易规则。可选 Agent 的路由存在不等于线上 Provider 或开发能力已经启用，生产 Compose 默认关闭两类 Agent。

## 本地研究工作台

`DesktopResearchApp` 的入口包括研究结果、历史对比、数据浏览、模型资产、数据处理、模型交付和任务中心。它读取实际模型制品、历史登记和 Parquet，不用演示数据冒充真实记录。

- 新研究显式指定名称、模型、日期范围、切分和本金；默认按 70:15:15 的交易日顺序切分。
- 任务顺序为可选采集、派生、样本准备、训练、毛收益回测。页面阶段来自任务日志，不伪造进度或预计耗时。
- 对比需要检查本金、区间和策略合同；同名模型的旧指纹不能当作当前模型结果。
- Parquet 扫描、元信息和内容预览是独立本地能力；发现文件或日历不等于数据质量与模型复用已通过。
- 模型导出只生成交付包，不激活线上模型；服务器上传并导入后仍需重新排名。

Tauri 原生端通过受限命令调用 Python 子进程，以 JSON stdin/stdout 通信，不提供任意终端、Java 或本地 HTTP 服务。环境发现、按能力准备依赖及运行进度由原生端与核心协作完成；普通浏览器没有 Tauri bridge，无法执行本机 Python。

## 共享 transport，而不是共享权限

`commands/transport.ts` 定义公共命令类型和两套实现：

| 实现 | 传输与认证 | 不具备的能力 |
|---|---|---|
| `webCommandTransport` | `/api`、Session、写请求 CSRF，由 Java 转发到 Python server 目录 | 不训练、不回测、不扫描客户端文件 |
| `localCommandTransport` | Tauri `invoke` 到受限 Rust command，再调用 Python local 目录 | 不直接执行线上真实交易，不共享服务器 SQLite |

稳定的 `requestId`、任务状态和日志查询跨入口复用；local 与 server 命令目录不同，不能仅因 UI 组件共用就把全部动作暴露到服务器。

## 样式与源码约束

PC 加载 `desktop/styles/app.css`，移动端加载自己的 `app.css` 与 `layout.css`，研究工作台使用 `research/workspace.css`。认证、主题、请求和真正无布局能力可以共享，不应从 PC 页面直接导入移动组件或反向导入。

`check-platform-boundaries.mjs` 静态扫描 desktop/mobile 互相导入；当前脚本不验证菜单数量，也不能证明编译、浏览器适配或 Tauri 进程能力已经通过。研究界面变化还需单独核对 desktop 模式，而非只看 PC Web。

本页于 2026-12-12 按源码核对；未执行构建、浏览器交互、原生进程或真实交易验证。文档交互见 [文档工作台实现](document-workbench.md)。
