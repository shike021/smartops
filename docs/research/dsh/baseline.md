# DeepSeek Harness 研究基线

本文件固定 SmartOps 对 DeepSeek Harness（DSH）的首轮研究对象。后续分析、引用和差距矩阵必须使用本基线，不得静默跟随 `master`、npm `latest` 或其他移动引用。

## Machine-Readable Baseline

```yaml
repository: https://github.com/deepseek-ai/deepseek-harness.git
release_ref: refs/tags/dsh-v0.1.1-rc.2
full_commit_sha: b150a551b8d465e31e418e1b2eaf5e79bbb7d28e
commit_time: 2026-08-21T20:03:37+08:00
commit_subject: Merge pull request #2908 from deepseek-harness/release/dsh-0.1.1-rc.2
root_package: "@deepseek-ai/dsh-root"
root_version: 0.1.1-rc.2
license: MIT
license_sha256: ebb4f09972aee8608be255debaf78451a68e95c290f55c240dec2ecfa16ea6be
third_party_notices_sha256: 50c0b03d591244cdceb61c3bcb0db224e998388af6cbad8fa9d1e980440e25b3
root_package_sha256: 4adbdffa373754a048a214c5de3ec0671ac6e1f3c1521ec5b37e8fad1a4986d7
pnpm_lock_sha256: 6f20c268e76df1294c16f016ab10a7fa1271608b4db0f4fafe8f7c21ec90013e
node_engine: "^22.19.0 || >=24.0.0"
package_manager: pnpm@11.7.0
research_date: 2026-08-24
researcher: OpenAI Codex for SmartOps
```

## 获取方式

基线通过官方 Git 仓库标签解析并使用稀疏浅克隆获取：

```bash
git ls-remote --tags https://github.com/deepseek-ai/deepseek-harness.git '*0.1.1-rc.2*'
git clone --depth 1 --filter=blob:none --sparse \
  --branch dsh-v0.1.1-rc.2 \
  https://github.com/deepseek-ai/deepseek-harness.git \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2
git -C /tmp/deepseek-harness-dsh-v0.1.1-rc.2 rev-parse HEAD
git -C /tmp/deepseek-harness-dsh-v0.1.1-rc.2 \
  show -s --format='%H%n%cI%n%s' HEAD
shasum -a 256 \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/LICENSE \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/THIRD_PARTY_NOTICES.md \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/package.json \
  /tmp/deepseek-harness-dsh-v0.1.1-rc.2/pnpm-lock.yaml
```

标签解析结果：

```text
b150a551b8d465e31e418e1b2eaf5e79bbb7d28e refs/tags/dsh-v0.1.1-rc.2
```

## 许可证边界

DSH 根项目采用 MIT License，版权声明为 `Copyright (c) 2026 DeepSeek`。如果 SmartOps 后续复制或修改 DSH 的实质代码，必须保留适用的版权声明和 MIT 许可文本。

根许可证不代表所有依赖都采用 MIT。固定基线的 `THIRD_PARTY_NOTICES.md` 明确列出 Apache-2.0、BSD-3-Clause、MIT 及要求查看独立许可证的组件，并说明完整 npm 传递依赖由 `pnpm-lock.yaml` 固定。因此：

- 当前研究只引用设计和源码位置，不复制实现代码。
- 每项 `adapt` 决策默认使用 SmartOps Python 原生实现。
- 任何直接代码复用必须先记录来源文件、commit、许可证和修改说明。
- 任何 package 依赖必须单独完成许可证、传递依赖和发布包审查。
- 未完成依赖审查的 DSH package 不得进入 SmartOps 镜像或安装包。

## 基线使用规则

1. 研究文档引用 DSH 源码时必须同时记录相对路径和完整 commit SHA。
2. 不允许用 `master`、`main`、`latest` 或 `next` 作为研究证据的唯一版本标识。
3. DSH 后续版本只能通过新的基线文件和差异分析引入，不能修改本文件中的 SHA。
4. 新基线必须重新计算许可证、第三方声明、根包和锁文件哈希。
5. DSH 仍处于 Developer Preview；研究结论不构成生产依赖准入。
6. 本地 `/tmp` checkout 不是 SmartOps 构建输入，可随时删除并按上述命令重建。

## 首轮研究范围

后续 Task 2-5 只研究以下子系统及其直接依赖、Provider、Consumer、测试和 Agent Note：

```text
core/agent
core/agent-loop
core/scope
core/system-prompt
core/tools
session/session-persistence
compaction
spill
runtime-diagnostics/invariants
subagent
jobs
interaction/approval
sandbox
```

其他 package 只有在解释上述子系统的生产闭包时才纳入研究，不因为 DSH 存在某项功能就自动扩大 SmartOps 范围。

