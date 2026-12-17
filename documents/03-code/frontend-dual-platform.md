---
id: code-frontend-platforms
title: PC 与移动网页界面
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
  - master@stock-web/src/commands/webTransport.ts
  - master@stock-web/scripts/check-platform-boundaries.mjs
---

# PC 与移动网页界面

> 历史说明：独立桌面研究应用及其 Tauri 桥接已移除。当前 Web 仅保留 PC 与移动端，本地研究通过 Python CLI 进行。

## 两个网页入口

当前前端在同一 `stock-web` 工程维护两套网页组件树：

| 模式 | 入口与组件树 | 运行对象 |
|---|---|---|
| PC Web | `App.tsx` → `DesktopApp` | Java 查询接口与服务器固定命令 |
| 移动 Web | `App.tsx` → `MobileApp` | 共享认证/请求能力，但独立移动页面 |

Web 根据视口选择 PC 或移动组件树。`desktop` 目录是 PC 网页，不是独立桌面应用。

## 目录边界

```text
stock-web/src/
├── desktop/     # PC Web 路由、布局、页面与样式
├── mobile/      # 移动 Web 路由、布局、页面与样式
├── commands/    # 共享固定命令界面、类型与 Web transport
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

命令中心在 PC 与移动端共用命令目录和 transport，而不是让移动端自行实现交易规则。Agent 路由存在不等于线上问答 Provider 已启用。

## 本地研究与网页命令

本地研究通过 Python CLI 进行，不再提供独立桌面研究工作台。模型比较需要核对本金、区间和策略合同；同名模型的旧指纹不能当作当前模型结果。模型包交付与激活、重新排名分别处理。

`commands/webTransport.ts` 通过 `/api` 访问命令目录、任务、日志和模型包上传；认证使用 Web Session，写请求校验 CSRF。服务器命令目录不向浏览器开放本地训练、回测或任意客户端文件扫描。

## 样式与源码约束

PC 加载 `desktop/styles/app.css`，移动端加载自己的 `app.css` 与 `layout.css`。认证、主题、请求和真正无布局能力可以共享，不应从 PC 页面直接导入移动组件或反向导入。

`check-platform-boundaries.mjs` 静态扫描 desktop/mobile 互相导入；脚本不验证菜单数量，也不能证明编译或浏览器适配已经通过。

本次仅核对网页入口、平台边界和命令传输源码；未执行构建、浏览器交互或真实交易验证。文档交互见 [文档工作台实现](document-workbench.md)。
