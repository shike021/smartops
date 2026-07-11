# SmartOps Visual System Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将选定的高密度指挥台视觉方向落地到 SmartOps 中心端和云端，并形成可复用的产品设计规范。

**Architecture:** 保持现有 React、Ant Design 和 API 交互不变，在两个前端建立同构设计令牌和组件覆盖；通过导航短命名、固定栅格、统一状态色及响应式布局提升一致性。仓库级测试校验关键文案和令牌，浏览器截图校验桌面与移动布局。

**Tech Stack:** React 18、TypeScript、Ant Design、Lucide React、Vite、Pytest artifact tests。

## Global Constraints

- 不改变现有 API 契约和业务流程。
- 所有客户可见文案保持简体中文。
- 卡片圆角不超过 6px，不使用渐变、装饰性图形、卡片套卡片或营销页构图。
- 导航文字使用固定起点和行高，900px 以下改为横向滚动。
- 以 `docs/superpowers/specs/2026-07-11-smartops-visual-system-design.md` 为唯一视觉规范。

---

### Task 1: 视觉契约测试

**Files:**
- Modify: `tests/test_repository_artifacts.py`

**Interfaces:**
- Consumes: 中心端与云端 TSX/CSS 源文件。
- Produces: 导航短名称、核心设计令牌和移动导航行为的回归约束。

- [ ] 添加断言，要求中心导航包含 `资产凭据`、`事件分析`、`审批执行`，且不再包含旧名称。
- [ ] 添加断言，要求两个 CSS 均包含主色 `#0f766e`、数据色 `#2563eb`、216px 导航和横向滚动规则。
- [ ] 运行目标测试，确认因旧实现而失败。

### Task 2: 中心端视觉重构

**Files:**
- Modify: `center/frontend/src/main.tsx`
- Modify: `center/frontend/src/styles.css`

**Interfaces:**
- Consumes: 现有中心端组件、数据和交互回调。
- Produces: 新导航命名、Ant Design 主题令牌、指挥台样式和响应式导航。

- [ ] 更新模块名称和菜单文字，并修正所有相关引导文案。
- [ ] 更新主题令牌、品牌区、导航、头部、指标、闭环、表格和交互状态。
- [ ] 保留所有按钮、表单、抽屉及 API 调用行为。
- [ ] 运行目标测试，确认中心端契约通过。

### Task 3: 云端视觉统一

**Files:**
- Modify: `cloud/frontend/src/main.tsx`
- Modify: `cloud/frontend/src/styles.css`

**Interfaces:**
- Consumes: 现有云端组件、数据和交互回调。
- Produces: 与中心端一致的基础令牌、导航栅格和组件状态。

- [ ] 缩短云端导航名称并更新主题令牌。
- [ ] 同步导航、头部、指标、表格、状态标签和响应式规则。
- [ ] 运行目标测试，确认双后台视觉契约通过。

### Task 4: 构建与视觉验收

**Files:**
- Create: `design-qa.md`

**Interfaces:**
- Consumes: 选定视觉参考和完成后的两个前端。
- Produces: 构建结果、桌面/移动截图及设计 QA 结论。

- [ ] 运行完整仓库测试和两个前端生产构建。
- [ ] 在 1440x1024 与 390x844 检查中心端，在 1440x1024 检查云端。
- [ ] 验证导航、表格、按钮、抽屉和一个主要操作路径。
- [ ] 将差异与结论记录到 `design-qa.md`，修复 P0-P2 后标记 `final result: passed`。

### Task 5: LandUI 部署验收

**Files:**
- Modify: `docs/deployment_guide.md` only if deployment behavior changes.

**Interfaces:**
- Consumes: 已通过测试的前端源文件。
- Produces: LandUI 上可访问的中心端和云端新视觉版本。

- [ ] 同步变更并重建两个前端容器。
- [ ] 检查 3000/3001 首页和健康接口。
- [ ] 对线上页面执行桌面截图检查并确认导航名称生效。

