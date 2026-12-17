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
  - master@stock-web/scripts/check-platform-boundaries.mjs
---

# ADR：PC 与移动端完全隔离

> 历史说明：PC 与移动 Web 的隔离仍适用；本文涉及 Tauri 桌面研究应用的部分已被移除，不再是当前实现。

## 问题与原决策

PC 表格、菜单与移动交互若共用整套页面 DOM 和大范围媒体查询，改动容易互相影响。因此 Web 保留独立 `desktop` / `mobile` 入口、路由、布局、页面与页面级样式，只共享认证、主题、请求、国际化和无布局业务逻辑。

旧路径 `stock-client` 已迁入 `stock-web`。本决策中的“隔离”是 Web PC 与手机页面组件树隔离，不是把所有跨平台代码重新复制一份。

## 当前网页入口与历史边界

`App.tsx` 按平台选择网页 `DesktopApp` 或 `MobileApp`；其中 `desktop` 指 PC 网页，不是独立桌面应用。Web 通过 Java / Python 的受限接口操作服务器，本地研究通过 Python CLI 进行。

历史上的 Tauri 桌面研究应用及其本地桥接已移除，不再作为当前运行入口。

## 保留约束

- `desktop` 与 `mobile` 页面不互相导入，不把 PC 完整表格压成手机布局。
- 平台共享逻辑不得隐含布局或本地文件系统权限。
- 文档工作台是 PC 路由，手机不因一个 `/docs` URL 就具备该页面能力。
- 新界面能力分别核对平台入口和路由，不依据历史“四菜单”描述推断当前全部路由。

## 后果与证据

独立页面增加部分代码，但交互影响范围可控。`check-platform-boundaries.mjs` 是现有边界检查入口，检查源码通过不等于 PC 或手机浏览器真实交互都已验收。

本次文档恢复只延续已有组件树和文档布局，不重设计 PC 或移动网页界面。参见 [前端分层](../03-code/frontend-dual-platform.md)。
