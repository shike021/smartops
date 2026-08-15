# SmartOps Web Arcade 配色实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变 SmartOps 业务流程和信息架构的前提下，将已确认的 Web Arcade 午夜蓝、绿色、青色和黄色视觉语言落地到两个管理后台。

**Architecture:** 以 CSS 自定义属性作为主题唯一来源，由 Ant Design `ConfigProvider` 映射组件令牌。中心端完整采用参考色，云端使用更深的石墨黑蓝表面保持产品边界；页面组件只消费语义令牌，不新增游戏化布局或装饰。

**Tech Stack:** React 18、TypeScript、Ant Design、CSS Custom Properties、Vite、Pytest。

## Global Constraints

- 不改变 API、权限、数据流和现有操作路径。
- 客户可见文案保持简体中文。
- 本地中心主背景固定为 `#070C17`，主操作色固定为 `#37D67A`，审批提醒固定为 `#FFD166`。
- 云端背景必须比本地中心更深，并继续显示“云授权后台”身份。
- 状态不能只用颜色表达；继续保留中文标签、图标和说明。
- 圆角不超过 8px，不使用渐变、光球、营销式大标题或卡片套卡片。

---

### Task 1: 建立视觉契约

**Files:**
- Modify: `tests/test_repository_artifacts.py`
- Modify: `docs/superpowers/specs/2026-07-11-smartops-visual-system-design.md`

**Interfaces:**
- Consumes: 两个前端主题源文件。
- Produces: 参考色值、深色算法和双后台差异的仓库级回归约束。

- [ ] 写入参考色断言并运行测试，确认旧浅色中心端失败。
- [ ] 更新视觉规范，删除“本地中心必须浅色”的旧约束。

### Task 2: 本地中心主题重构

**Files:**
- Modify: `center/frontend/src/main.tsx`
- Modify: `center/frontend/src/styles.css`

**Interfaces:**
- Consumes: 现有 `ConfigProvider`、导航和业务页面类名。
- Produces: 深色 Ant Design 主题与统一 CSS 语义令牌。

- [ ] 启用 `antdTheme.darkAlgorithm`，映射背景、表面、文字、边框和语义色。
- [ ] 替换浅色硬编码，覆盖登录、导航、头部、指标、表格、表单、弹窗和移动端状态。
- [ ] 运行仓库契约测试与中心端生产构建。

### Task 3: 云端主题校准

**Files:**
- Modify: `cloud/frontend/src/main.tsx`
- Modify: `cloud/frontend/src/styles.css`

**Interfaces:**
- Consumes: 已有云端深色主题。
- Produces: 与中心端共享语义色、但背景更深的云端主题。

- [ ] 将主要操作和提醒色对齐参考色。
- [ ] 加深页面、导航和内容表面，保留云端独立辨识。
- [ ] 运行云端生产构建。

### Task 4: 浏览器与部署验收

**Files:**
- Create: `docs/audits/2026-08-15-web-arcade-theme/NOTES.md`

**Interfaces:**
- Consumes: LandUI 上两个已重建前端。
- Produces: 桌面和移动截图结论。

- [ ] 部署到 LandUI 并检查登录、总览、表格、弹窗和导航。
- [ ] 检查 1440x1024 与 390x844，无横向漂移、文字重叠或浅色组件断层。
- [ ] 记录构建、健康检查和视觉验收结果。
