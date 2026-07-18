# 扩充内置资产目录 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (\`- [ ]\`) syntax for tracking.

**Goal:** 为 SmartOps 添加常见运维资产的内置纳管目录，并在新增资产时自动使用平台默认端口。

**Architecture:** 后端扩充 \`BUILTIN_PLATFORMS\`，由既有幂等目录初始化逻辑插入缺失平台。前端复用资产平台接口，在切换平台后读取 \`default_port\` 更新表单。

**Tech Stack:** Python、FastAPI、SQLAlchemy、pytest、React、TypeScript、Ant Design、Vite。

## Global Constraints

- 新平台只纳管，不增加未实现的巡检、规则、执行器或连接器。
- 现有 Linux 主机、Nginx、Caddy 的 ID、能力和行为不得改变。
- 内置平台不可被客户删除。
- 所有客户可见文本使用简体中文。

---

### Task 1: 扩充后端内置平台目录

**Files:**

- Modify: \`center/backend/app/services/asset_catalog.py\`
- Test: \`tests/test_center_asset_catalog.py\`

**Interfaces:**

- Consumes: \`ensure_asset_catalog(session: Session) -> None\`
- Produces: \`BUILTIN_PLATFORMS\`，供 \`GET /api/asset-platforms\` 返回内置目录。

- [ ] 写入 \`mysql\`、\`network_device\`、\`windows_server\` 和原有 \`nginx\` 的目录断言。
- [ ] 运行 \`pytest tests/test_center_asset_catalog.py::test_asset_platform_catalog_contains_common_operations_assets -v\`，确认扩充前因缺少 \`mysql\` 而失败。
- [ ] 将设计文档的 19 个平台以 \`platform_id/name/category/protocols/default_port/field_schema/capability_level\` 结构加入 \`BUILTIN_PLATFORMS\`；新平台的能力均为 \`managed\`。
- [ ] 运行 \`pytest tests/test_center_asset_catalog.py -v\`，确认目录测试通过。

### Task 2: 根据平台预填资产端口

**Files:**

- Modify: \`center/frontend/src/assets/AssetManagement.tsx\`
- Test: \`tests/test_repository_artifacts.py\`

**Interfaces:**

- Consumes: \`AssetPlatform.default_port: number | null\`
- Produces: 平台切换事件将 \`ssh_port\` 设为该平台默认端口。

- [ ] 写入断言，要求资产页面存在 \`onPlatformChange\` 且读取 \`platform.default_port\`。
- [ ] 运行 \`pytest tests/test_repository_artifacts.py::test_asset_management_uses_selected_platform_default_port -v\`，确认扩充前失败。
- [ ] 增加 \`onPlatformChange(platformId)\`，通过 \`platforms.find()\` 查询平台并使用 \`assetForm.setFieldValue('ssh_port', platform.default_port)\` 预填端口。
- [ ] 为资产平台选择框设置 \`onChange={onPlatformChange}\`。
- [ ] 运行 \`pytest tests/test_repository_artifacts.py::test_asset_management_uses_selected_platform_default_port -v\` 和 \`npm run build --prefix center/frontend\`。

### Task 3: 回归验证

**Files:**

- Modify: \`docs/superpowers/specs/2026-07-18-expanded-asset-catalog-design.md\`
- Modify: \`docs/superpowers/plans/2026-07-18-expanded-asset-catalog.md\`

- [ ] 运行 \`pytest tests/test_center_asset_catalog.py tests/test_center_auth.py tests/test_repository_artifacts.py -v\`。
- [ ] 用现有管理员会话检查 \`GET /api/asset-platforms\` 返回新平台，且 MySQL 为 3306、网络设备为 161、Nginx 仍为 \`execution\`。
- [ ] 运行 \`npm run build --prefix center/frontend\`。
