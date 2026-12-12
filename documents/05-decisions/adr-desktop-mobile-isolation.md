---
id: adr-platform-isolation
title: ADR：PC 与移动端完全隔离
sidebar_position: 30
owner: decisions
type: decision
status: ACCEPTED
last_verified: 2026-12-12
slug: /decisions/platform-isolation/
source_paths:
  - master@stock-web/src/App.tsx
  - master@stock-web/src/desktop
  - master@stock-web/src/mobile
  - master@stock-web/src/research
  - master@stock-desktop/src-tauri/src/main.rs
  - master@stock-web/scripts/check-platform-boundaries.mjs
---

# ADR：PC 与移动端完全隔离

## 问题与原决策

PC 表格、菜单与移动交互若共用整套页面 DOM 和大范围媒体查询，改动容易互相影响。因此 Web 保留独立 `desktop` / `mobile` 入口、路由、布局、页面与页面级样式，只共享认证、主题、请求、国际化和无布局业务逻辑。

旧路径 `stock-client` 已迁入 `stock-web`。本决策中的“隔离”是 Web PC 与手机页面组件树隔离，不是把所有跨平台代码重新复制一份。

## 当前研究层与 Tauri

`App.tsx` 在 `VITE_APP_MODE=desktop` 时选择 `research/DesktopResearchApp`；普通 Web 则按平台选择 `DesktopApp` 或 `MobileApp`。Tauri 使用同一研究 UI，但以受限进程连接本地 Python；Web 通过 Java / Python 受限接口操作服务器。

因此共享研究界面与 PC / 手机布局隔离并不矛盾。运行桥、可用命令目录、文件访问和任务提交边界不能仅靠 CSS 或视口宽度决定。

## 保留约束

- `desktop` 与 `mobile` 页面不互相导入，不把 PC 完整表格压成手机布局。
- 平台共享逻辑不得隐含布局或本地文件系统权限。
- 文档工作台是 PC 路由，手机不因一个 `/docs` URL 就具备该页面能力。
- 浏览器中的研究预览不等于 Tauri 真实进程能力已经通过；Python、文件扫描和 Parquet 预览需要真实运行时。
- 新界面能力分别核对平台入口、路由和调用桥，不依据历史“四菜单”描述推断当前全部路由。

## 后果与证据

独立页面增加部分代码，但交互影响范围可控；共享研究层避免桌面与 Web 重复实现研究业务。`check-platform-boundaries.mjs` 是现有边界检查入口，检查源码通过不等于手机、浏览器或桌面真实交互都已验收。

本次文档恢复只延续已有组件树和文档布局，不重设计 PC、移动或桌面界面。参见 [前端分层](../03-code/frontend-dual-platform.md)。
