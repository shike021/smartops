# SmartOps 发布包构建

正式发布只生成两个 Linux amd64 单文件安装包：

```text
smartops-cloud-linux-amd64-<version>.run
smartops-center-linux-amd64-<version>.run
```

## 正式构建

发布签名私钥必须保存在仓库外，并通过环境变量传入：

```bash
export SMARTOPS_BUNDLE_VERSION=0.2.0
export SMARTOPS_BUNDLE_GIT_COMMIT=$(git rev-parse HEAD)
export SMARTOPS_RELEASE_SIGNING_KEY=/secure/path/smartops-release-key.pem
deploy/release/build_cloud_bundle.sh dist
deploy/release/build_center_bundle.sh dist
```

构建器会：

1. 构建或拉取 `linux/amd64` 镜像并检查架构。
2. 按平台打入独立 Compose、中文配置模板和管理运行器。
3. 生成 `manifest.yaml`、`SHA256SUMS` 和基础 SPDX SBOM。
4. 使用 `SMARTOPS_RELEASE_SIGNING_KEY` 签名哈希清单，并把公钥放入包内。
5. 生成自解压 `.run` 文件，并立即执行一次 `verify`。

正式发布不允许无签名构建。自动化测试可以显式设置
`SMARTOPS_ALLOW_UNSIGNED_BUNDLE=1`，并通过
`SMARTOPS_BUNDLE_IMAGES_ARCHIVE` 注入测试镜像归档。只有无签名自动化测试还可设置
`SMARTOPS_SKIP_IMAGE_ARCH_CHECK=1` 跳过假归档检查；这些选项不得用于客户交付。正式构建如果注入预构建镜像归档，构建器仍会加载归档并逐个核对镜像架构。

## 发布前检查

```bash
./dist/smartops-cloud-linux-amd64-<version>.run verify
./dist/smartops-center-linux-amd64-<version>.run verify
pytest -q tests/test_release_bundles.py tests/test_repository_artifacts.py
python .agents/skills/smartops-development/scripts/check_agent_invariants.py
```

客户安装和运维命令见
[`docs/single_package_deployment_guide.md`](../../docs/single_package_deployment_guide.md)。

`build_online_release.sh` 和旧 tar 包仅保留给开发环境兼容，不再作为最终交付格式。
