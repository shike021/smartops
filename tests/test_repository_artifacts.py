from __future__ import annotations

import subprocess
import tarfile
import shutil
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_dsh_research_baseline_is_pinned() -> None:
    text = (ROOT / "docs/research/dsh/baseline.md").read_text(encoding="utf-8")

    assert "release_ref: refs/tags/dsh-v0.1.1-rc.2" in text
    assert "full_commit_sha: b150a551b8d465e31e418e1b2eaf5e79bbb7d28e" in text
    assert "root_version: 0.1.1-rc.2" in text
    assert "license: MIT" in text
    assert (
        "license_sha256: "
        "ebb4f09972aee8608be255debaf78451a68e95c290f55c240dec2ecfa16ea6be"
    ) in text
    assert (
        "third_party_notices_sha256: "
        "50c0b03d591244cdceb61c3bcb0db224e998388af6cbad8fa9d1e980440e25b3"
    ) in text


def test_dsh_research_capability_has_two_sided_evidence() -> None:
    allowed_decisions = {"adopt", "adapt", "reject", "defer"}
    for relative_path in (
        "docs/research/dsh/capability-seams.md",
        "docs/research/dsh/smartops-gap-matrix.md",
        "docs/research/dsh/tool-runtime.md",
        "docs/research/dsh/prompt-context.md",
        "docs/research/dsh/persistence-recovery.md",
    ):
        text = (ROOT / relative_path).read_text(encoding="utf-8")
        evidence = text.split("<!-- evidence-matrix:start -->", 1)[1].split(
            "<!-- evidence-matrix:end -->", 1
        )[0]
        rows = [
            line
            for line in evidence.splitlines()
            if line.startswith("|")
            and not set(line.replace("|", "").strip()) <= {"-", " ", ":"}
        ]
        assert rows[0].replace(" ", "") == (
            "|dsh_source|smartops_source|decision|reason|risk|verification|"
        )
        assert len(rows) > 1
        for row in rows[1:]:
            cells = [cell.strip() for cell in row.strip("|").split("|")]
            assert len(cells) == 6
            assert all(cells)
            assert cells[2] in allowed_decisions
            assert "b150a551b8d465e31e418e1b2eaf5e79bbb7d28e" in cells[0]


def test_dsh_research_tool_runtime_defines_safe_pipeline_contract() -> None:
    text = (ROOT / "docs/research/dsh/tool-runtime.md").read_text(encoding="utf-8")
    stages = (
        "resolve",
        "freeze_validate",
        "policy",
        "monotonic_guard",
        "wrapper",
        "execute",
        "output_validate",
        "safe_projection",
        "durable_result",
    )
    positions = [text.index(f"`{stage}`") for stage in stages]
    assert positions == sorted(positions)

    for required_contract in (
        "canonical_value",
        "model_projection",
        "audit_projection",
        'risk_level == "R0"',
        "side_effect is False",
        "concurrency_safe=True",
        "有效许可证",
        "运行模式",
        "Actor 身份",
        "角色",
        "审批快照",
        "当前租约",
        "Playbook 哈希",
        "资产写租约",
        "uncertain 隔离",
    ):
        assert required_contract in text


def test_dsh_research_prompt_and_context_contract_is_complete() -> None:
    prompt_text = (ROOT / "docs/research/dsh/prompt-context.md").read_text(
        encoding="utf-8"
    )
    persistence_text = (ROOT / "docs/research/dsh/persistence-recovery.md").read_text(
        encoding="utf-8"
    )

    for order in ("-100", "-80", "-60", "-40", "-20", "0", "20", "40"):
        assert f"`{order}`" in prompt_text
    for prompt_contract in (
        "严格变量解析",
        "工具 Schema 顺序",
        "Skill discovery",
        "运行时上下文注入",
    ):
        assert prompt_contract in prompt_text

    for persistence_contract in (
        "75%",
        "原始事实不压缩",
        "Spill 本地保存",
        "PostgreSQL 仍是 SmartOps 权威存储",
        "连续序号",
        "异常尾部恢复",
        "凭据禁止",
    ):
        assert persistence_contract in persistence_text
    for data_class in (
        "事件摘要",
        "日志片段",
        "原始日志",
        "资产元数据",
        "凭据",
        "工具规范结果",
        "执行 stdout/stderr",
        "安全错误",
    ):
        assert data_class in persistence_text


def _frontend_tsx_source(frontend: str) -> str:
    return "\n".join(path.read_text() for path in sorted((ROOT / frontend / "src").rglob("*.tsx")))


def _write_release_manifest(path: Path, manifest: dict) -> None:
    source = yaml.safe_dump(manifest, sort_keys=False).replace("\n- ", "\n  - ")
    path.write_text(source)


def _agent_runtime_release_fixture(tmp_path: Path) -> Path:
    fixture_root = tmp_path / "release-fixture"
    release_dir = fixture_root / "deploy/release"
    compose_dir = fixture_root / "deploy/docker-compose"
    release_dir.mkdir(parents=True)
    compose_dir.mkdir(parents=True)
    shutil.copy(ROOT / "deploy/release/build_online_release.sh", release_dir / "build_online_release.sh")
    for filename in ("docker-compose.yaml", "docker-compose.center.yaml"):
        shutil.copy(ROOT / "deploy/docker-compose" / filename, compose_dir / filename)
    manifest = {
        "name": "smartops-commercial-v1",
        "target_version": "commercial-v1",
        "package_type": "online_docker_compose",
        "requires_online_access": True,
        "agent_runtime_service": "center-agent-runtime",
        "agent_runtime_queue": "agent-runtime",
        "agent_actions_service": "center-agent-actions",
        "agent_actions_queue": "agent-actions",
        "include": [
            "deploy/docker-compose/docker-compose.yaml",
            "deploy/docker-compose/docker-compose.center.yaml",
            "deploy/release/manifest.yaml",
        ],
    }
    _write_release_manifest(release_dir / "manifest.yaml", manifest)
    return fixture_root


def test_default_playbooks_and_rules_are_present() -> None:
    nginx_reload = yaml.safe_load((ROOT / "playbooks/nginx/nginx_reload.yaml").read_text())
    nginx_config_test = yaml.safe_load((ROOT / "playbooks/nginx/nginx_config_test.yaml").read_text())
    nginx_rules = yaml.safe_load((ROOT / "rules/nginx/basic.yaml").read_text())
    caddy_reload = yaml.safe_load((ROOT / "playbooks/caddy/caddy_reload.yaml").read_text())
    caddy_config_test = yaml.safe_load((ROOT / "playbooks/caddy/caddy_config_test.yaml").read_text())
    caddy_rules = yaml.safe_load((ROOT / "rules/caddy/basic.yaml").read_text())

    assert nginx_reload["risk_level"] == "R1"
    assert nginx_reload["requires_approval"] is True
    assert nginx_config_test["risk_level"] == "R1"
    assert {rule["id"] for rule in nginx_rules["rules"]} >= {"nginx_5xx_detected", "nginx_upstream_timeout"}
    assert caddy_reload["risk_level"] == "R1"
    assert caddy_reload["requires_approval"] is True
    assert caddy_config_test["risk_level"] == "R1"
    assert {rule["id"] for rule in caddy_rules["rules"]} >= {
        "caddy_5xx_detected",
        "caddy_upstream_error",
        "caddy_tls_certificate_error",
    }


def test_online_compose_and_install_scripts_are_present() -> None:
    compose = (ROOT / "deploy/docker-compose/docker-compose.yaml").read_text()
    env_template = (ROOT / "deploy/docker-compose/.env.example").read_text()
    install_script = (ROOT / "scripts/install.sh").read_text()
    uninstall_script = (ROOT / "scripts/uninstall.sh").read_text()
    migrate_script = (ROOT / "scripts/migrate.sh").read_text()

    assert "center-backend" in compose
    assert "cloud-backend" in compose
    assert "postgres" in compose
    assert "redis" in compose
    assert "SMARTOPS_CLOUD_URL" in env_template
    assert "SMARTOPS_MACHINE_FINGERPRINT_HASH" in env_template
    assert "SMARTOPS_CENTER_VERSION" in env_template
    assert "license key" in install_script.lower()
    assert "/api/license/activate-key" in install_script
    assert "SMARTOPS_LICENSE_KEY" in install_script
    assert "SMARTOPS_CLOUD_URL" in install_script
    assert "scripts.migrate_database" in migrate_script
    assert "docker compose down" in uninstall_script


def test_install_migrates_before_starting_cloud_backend() -> None:
    install_script = (ROOT / "scripts/install.sh").read_text()
    datastore_start = 'up -d postgres redis\n'
    migrate = '"$ROOT_DIR/scripts/migrate.sh" --no-restart'
    service_start = 'up -d --no-build'

    assert datastore_start in install_script
    assert install_script.index(datastore_start) < install_script.index(migrate)
    assert install_script.index(migrate) < install_script.index(service_start)
    assert "up -d postgres redis cloud-backend" not in install_script


def test_migration_jobs_do_not_start_unmigrated_backend_dependencies() -> None:
    migrate_script = (ROOT / "scripts/migrate.sh").read_text()

    assert "compose run --rm --no-deps center-backend" in migrate_script
    assert "compose run --rm --no-deps cloud-backend" in migrate_script


def test_encryption_keys_are_generated_and_passed_to_their_own_backend_services() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    env_example = (ROOT / "deploy/docker-compose/.env.example").read_text()
    install_script = (ROOT / "scripts/install.sh").read_text()
    migrate_script = (ROOT / "scripts/migrate.sh").read_text()

    assert "SMARTOPS_CENTER_ENCRYPTION_KEY=" in env_example
    assert "openssl rand" in install_script
    assert "SMARTOPS_CENTER_ENCRYPTION_KEY" in compose["services"]["center-backend"]["environment"]
    assert "SMARTOPS_CENTER_ENCRYPTION_KEY" in compose["services"]["center-worker"]["environment"]
    assert "SMARTOPS_CENTER_ENCRYPTION_KEY" not in compose["services"]["cloud-backend"]["environment"]
    assert "SMARTOPS_CLOUD_ENCRYPTION_KEY=generate-on-install" in env_example
    assert "SMARTOPS_CLOUD_ENCRYPTION_KEY" in install_script
    assert compose["services"]["cloud-backend"]["environment"]["SMARTOPS_CLOUD_ENCRYPTION_KEY"] == "${SMARTOPS_CLOUD_ENCRYPTION_KEY}"
    assert "scripts.migrate_secrets" in migrate_script
    assert "from scripts.migrate_secrets import migrate_legacy_secrets" in migrate_script


def test_cloud_ai_credentials_are_injected_only_into_cloud_backend() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    env_example = (ROOT / "deploy/docker-compose/.env.example").read_text()
    cloud_environment = compose["services"]["cloud-backend"]["environment"]

    assert cloud_environment["SMARTOPS_CLOUD_AI_ENDPOINT"] == "${SMARTOPS_CLOUD_AI_ENDPOINT:-}"
    assert cloud_environment["SMARTOPS_CLOUD_AI_API_KEY"] == "${SMARTOPS_CLOUD_AI_API_KEY:-}"
    assert cloud_environment["SMARTOPS_CLOUD_AI_MODEL"] == "${SMARTOPS_CLOUD_AI_MODEL:-}"
    assert "SMARTOPS_ALLOW_BUILTIN_AI_FALLBACK" not in cloud_environment
    assert "SMARTOPS_CLOUD_AI_API_KEY" not in compose["services"]["center-backend"]["environment"]
    assert "SMARTOPS_CLOUD_AI_ENDPOINT=" in env_example
    assert "SMARTOPS_CLOUD_AI_API_KEY=" in env_example


def test_cloud_backend_image_installs_model_catalog_crypto_dependency() -> None:
    dockerfile = (ROOT / "cloud/backend/Dockerfile").read_text()

    assert "cryptography" in dockerfile


def test_center_backend_image_installs_asset_import_spreadsheet_dependency() -> None:
    dockerfile = (ROOT / "center/backend/Dockerfile").read_text()

    assert "openpyxl" in dockerfile
    assert "python-multipart" in dockerfile


def test_demo_install_uses_preloaded_images_and_keeps_datastores_internal() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    env_example = (ROOT / "deploy/docker-compose/.env.example").read_text()
    install_script = (ROOT / "scripts/install.sh").read_text()

    assert "ports" not in compose["services"]["postgres"]
    assert "ports" not in compose["services"]["redis"]
    assert "SMARTOPS_INSTALL_MODE=images" in env_example
    assert "SMARTOPS_INSTALL_MODE" in install_script
    assert "up -d --no-build" in install_script
    assert "up -d --build" in install_script


def test_split_cloud_compose_only_runs_company_side_services() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.cloud.yaml").read_text())

    assert set(compose["services"]) == {"postgres", "cloud-backend", "cloud-frontend"}
    assert compose["services"]["cloud-backend"]["ports"] == [
        "${CLOUD_BACKEND_BIND_IP:-127.0.0.1}:${CLOUD_BACKEND_PORT:-8001}:8001"
    ]
    assert "SMARTOPS_CLOUD_AI_API_KEY" in compose["services"]["cloud-backend"]["environment"]
    assert compose["services"]["cloud-backend"]["environment"]["SMARTOPS_CLOUD_ENCRYPTION_KEY"] == "${SMARTOPS_CLOUD_ENCRYPTION_KEY}"
    assert "cloud-postgres-data" in compose["volumes"]


def test_split_center_compose_uses_remote_cloud_without_cloud_services() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.center.yaml").read_text())

    assert set(compose["services"]) == {
        "postgres",
        "redis",
        "guard",
        "center-backend",
        "center-codex-runtime",
        "center-worker",
        "center-agent-runtime",
        "center-agent-actions",
        "center-scheduler",
        "center-im-gateway",
        "center-frontend",
    }
    assert compose["services"]["center-backend"]["environment"]["SMARTOPS_CLOUD_URL"] == "${SMARTOPS_CLOUD_URL}"
    assert compose["services"]["center-scheduler"]["environment"]["SMARTOPS_CLOUD_URL"] == "${SMARTOPS_CLOUD_URL}"
    assert compose["services"]["center-im-gateway"]["environment"]["SMARTOPS_IM_BRIDGE_TOKEN"] == "${SMARTOPS_IM_BRIDGE_TOKEN}"
    assert "cloud-backend" not in compose["services"]["center-backend"].get("depends_on", {})
    assert "cloud-backend" not in compose["services"]["center-scheduler"].get("depends_on", {})
    assert "SMARTOPS_CLOUD_AI_API_KEY" not in str(compose)
    assert "center-postgres-data" in compose["volumes"]
    assert "center-raw-logs" in compose["volumes"]


def test_agent_runtime_is_an_independent_packaged_service() -> None:
    all_in_one = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    split_center = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.center.yaml").read_text())
    env_example = (ROOT / "deploy/docker-compose/.env.example").read_text()
    manifest = yaml.safe_load((ROOT / "deploy/release/manifest.yaml").read_text())
    build_script = (ROOT / "deploy/release/build_online_release.sh").read_text()

    for compose in (all_in_one, split_center):
        services = compose["services"]
        runtime = services["center-agent-runtime"]
        assert runtime["image"] == services["center-backend"]["image"]
        assert runtime["command"] == [
            "dramatiq",
            "center.backend.app.agents.worker",
            "--queues",
            "agent-runtime",
        ]
        assert runtime["restart"] == "unless-stopped"
        assert runtime.get("volumes", []) == []
        assert runtime["environment"]["DATABASE_URL"] == services["center-worker"]["environment"]["DATABASE_URL"]
        assert runtime["environment"]["REDIS_URL"] == "${REDIS_URL:-redis://redis:6379/0}"
        assert runtime["environment"]["SMARTOPS_CLOUD_URL"] == "${SMARTOPS_CLOUD_URL}"
        assert runtime["environment"]["SMARTOPS_CENTER_ENCRYPTION_KEY"] == "${SMARTOPS_CENTER_ENCRYPTION_KEY}"
        assert runtime["environment"]["SMARTOPS_AGENT_RUNTIME_MODE"] == "${SMARTOPS_AGENT_RUNTIME_MODE:-off}"
        assert runtime["environment"]["SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE"] == (
            "${SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE:-off}"
        )
        assert runtime["environment"]["SMARTOPS_AGENT_MODEL_TRANSPORT"] == (
            "${SMARTOPS_AGENT_MODEL_TRANSPORT:-center_codex}"
        )
        assert runtime["environment"]["SMARTOPS_CODEX_EXECUTION_ENABLED"] == (
            "${SMARTOPS_CODEX_EXECUTION_ENABLED:-true}"
        )
        assert set(runtime["environment"]) == {
            "DATABASE_URL",
            "REDIS_URL",
            "SMARTOPS_CLOUD_URL",
            "SMARTOPS_CODEX_RUNTIME_URL",
            "SMARTOPS_CENTER_ENCRYPTION_KEY",
            "SMARTOPS_AGENT_RUNTIME_MODE",
            "SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE",
            "SMARTOPS_AGENT_MODEL_TRANSPORT",
            "SMARTOPS_CODEX_EXECUTION_ENABLED",
        }
        assert services["center-backend"]["environment"]["SMARTOPS_AGENT_RUNTIME_MODE"] == (
            "${SMARTOPS_AGENT_RUNTIME_MODE:-off}"
        )
        assert services["center-backend"]["environment"]["SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE"] == (
            "${SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE:-off}"
        )
        assert services["center-scheduler"]["environment"]["SMARTOPS_AGENT_RUNTIME_MODE"] == (
            "${SMARTOPS_AGENT_RUNTIME_MODE:-off}"
        )
        assert services["center-scheduler"]["environment"]["SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE"] == (
            "${SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE:-off}"
        )
        for dependency in ("postgres", "redis"):
            assert runtime["depends_on"][dependency]["condition"] == "service_healthy"
        healthcheck = " ".join(runtime["healthcheck"]["test"])
        for required in (
            "SELECT 1",
            "REDIS_URL",
            ".ping()",
            "SMARTOPS_AGENT_RUNTIME_MODE",
            "SMARTOPS_AGENT_MODEL_TRANSPORT",
            "cloud_managed_test",
            "SMARTOPS_CENTER_ENCRYPTION_KEY",
            "SMARTOPS_CLOUD_URL",
        ):
            assert required in healthcheck

    assert "SMARTOPS_AGENT_RUNTIME_MODE=off" in env_example
    assert "SMARTOPS_AGENT_RUNTIME_APPROVED_STAGE=off" in env_example
    assert "SMARTOPS_AGENT_MODEL_TRANSPORT=center_codex" in env_example
    assert manifest["agent_runtime_service"] == "center-agent-runtime"
    assert manifest["agent_runtime_queue"] == "agent-runtime"
    assert "agent_runtime_service" in build_script
    assert "agent_runtime_queue" in build_script
    assert "docker-compose.center.yaml" in build_script


def test_agent_actions_has_a_dedicated_packaged_consumer() -> None:
    all_in_one = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    split_center = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.center.yaml").read_text())
    manifest = yaml.safe_load((ROOT / "deploy/release/manifest.yaml").read_text())
    build_script = (ROOT / "deploy/release/build_online_release.sh").read_text()

    for compose in (all_in_one, split_center):
        services = compose["services"]
        worker = services["center-agent-actions"]
        assert worker["image"] == services["center-backend"]["image"]
        assert worker["command"] == [
            "dramatiq",
            "center.backend.app.worker.actions",
            "--queues",
            "agent-actions",
        ]
        assert worker["restart"] == "unless-stopped"
        assert worker["environment"]["DATABASE_URL"] == services["center-worker"]["environment"]["DATABASE_URL"]
        assert worker["environment"]["REDIS_URL"] == "${REDIS_URL:-redis://redis:6379/0}"
        assert worker["environment"]["SMARTOPS_CENTER_ENCRYPTION_KEY"] == "${SMARTOPS_CENTER_ENCRYPTION_KEY}"
        assert set(worker["environment"]) == {
            "DATABASE_URL",
            "REDIS_URL",
            "SMARTOPS_CENTER_ENCRYPTION_KEY",
        }
        for dependency in ("postgres", "redis"):
            assert worker["depends_on"][dependency]["condition"] == "service_healthy"
        healthcheck = " ".join(worker["healthcheck"]["test"])
        assert "SELECT 1" in healthcheck
        assert "REDIS_URL" in healthcheck
        assert ".ping()" in healthcheck

    assert manifest["agent_actions_service"] == "center-agent-actions"
    assert manifest["agent_actions_queue"] == "agent-actions"
    assert "agent_actions_service" in build_script
    assert "agent_actions_queue" in build_script
    assert "center.backend.app.worker.actions" in build_script


def test_agent_runtime_stays_stopped_until_migration_succeeds() -> None:
    install_script = (ROOT / "scripts/install.sh").read_text()
    migrate_script = (ROOT / "scripts/migrate.sh").read_text()

    stop_services = "stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions"
    start_services = "up -d center-codex-runtime center-worker center-scheduler center-agent-runtime center-agent-actions"
    assert stop_services in install_script
    assert stop_services in migrate_script
    assert start_services in migrate_script
    assert "Runtime、Worker、Action Worker 和 Scheduler 保持停止" in install_script

    stop_runtime = install_script.index(stop_services)
    run_migrations = install_script.index('"$ROOT_DIR/scripts/migrate.sh" --no-restart')
    start_all_services = install_script.index("up -d --no-build")
    assert stop_runtime < run_migrations < start_all_services

    migrate_stop = migrate_script.index(stop_services)
    backup = migrate_script.index("\nbackup_postgres\n")
    migrate_runtime_start = migrate_script.index(start_services)
    assert migrate_stop < backup < migrate_runtime_start


def test_model_route_assignment_ui_requires_a_usable_default_route() -> None:
    source = (ROOT / "cloud/frontend/src/ModelManagement.tsx").read_text()

    assert "const selectedRoutesAreUsable = selectedIds.length > 0" in source
    assert "selectedRoutes.every((route) => route.enabled && route.targets.some((target) => target.available))" in source
    assert "const canSave = selectedRoutesAreUsable && Boolean(defaultId) && usableRoutes.some" in source
    assert "/api/cloud/licenses/${licenseId}/ai-routes" in source
    assert "disabled: !usable" in source
    assert "disabled={saving || !canSave}" in source
    assert "请选择已启用且包含健康模型的默认路由后保存。" in source


def test_online_release_manifest_declares_all_commercial_v1_artifacts() -> None:
    manifest_path = ROOT / "deploy/release/manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())

    assert manifest["package_type"] == "online_docker_compose"
    assert manifest["target_version"] == "commercial-v1"
    assert manifest["requires_online_access"] is True
    assert manifest["agent_runtime_service"] == "center-agent-runtime"
    assert manifest["agent_runtime_queue"] == "agent-runtime"

    required_paths = {
        "deploy/docker-compose/docker-compose.yaml",
        "deploy/docker-compose/docker-compose.cloud.yaml",
        "deploy/docker-compose/docker-compose.center.yaml",
        "deploy/docker-compose/.env.example",
        "scripts/install.sh",
        "scripts/uninstall.sh",
        "scripts/migrate.sh",
        "center/frontend/nginx.conf",
        "cloud/frontend/nginx.conf",
        "rules/linux/basic.yaml",
        "rules/nginx/basic.yaml",
        "rules/caddy/basic.yaml",
        "playbooks/nginx/nginx_config_test.yaml",
        "playbooks/nginx/nginx_reload.yaml",
        "playbooks/caddy/caddy_config_test.yaml",
        "playbooks/caddy/caddy_reload.yaml",
        "playbooks/network/host_ping_check.yaml",
        "deploy/release/README.md",
        "deploy/release/manifest.yaml",
        "deploy/release/license_public_key.pem",
        "docs/deployment_guide.md",
        "docs/demo_delivery_guide.md",
        "docs/split_deployment_guide.md",
        "docs/upgrade_guide.md",
        "docs/commercial_v1_spec.md",
        "docs/ai_credential_security.md",
    }
    assert set(manifest["include"]) >= required_paths
    for relative_path in required_paths:
        assert (ROOT / relative_path).exists(), relative_path


def test_online_release_packaging_script_builds_expected_tarball(tmp_path) -> None:
    output_dir = tmp_path / "release"
    result = subprocess.run(
        ["sh", str(ROOT / "deploy/release/build_online_release.sh"), str(output_dir)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    tarballs = list(output_dir.glob("smartops-commercial-v1-online-*.tar.gz"))
    assert len(tarballs) == 1, result.stdout
    with tarfile.open(tarballs[0], "r:gz") as package:
        names = set(package.getnames())

    expected_members = {
        "smartops-commercial-v1/deploy/docker-compose/docker-compose.yaml",
        "smartops-commercial-v1/deploy/docker-compose/docker-compose.cloud.yaml",
        "smartops-commercial-v1/deploy/docker-compose/docker-compose.center.yaml",
        "smartops-commercial-v1/deploy/docker-compose/.env.example",
        "smartops-commercial-v1/scripts/install.sh",
        "smartops-commercial-v1/scripts/uninstall.sh",
        "smartops-commercial-v1/scripts/migrate.sh",
        "smartops-commercial-v1/center/frontend/nginx.conf",
        "smartops-commercial-v1/cloud/frontend/nginx.conf",
        "smartops-commercial-v1/rules/linux/basic.yaml",
        "smartops-commercial-v1/rules/nginx/basic.yaml",
        "smartops-commercial-v1/rules/caddy/basic.yaml",
        "smartops-commercial-v1/playbooks/nginx/nginx_config_test.yaml",
        "smartops-commercial-v1/playbooks/nginx/nginx_reload.yaml",
        "smartops-commercial-v1/playbooks/caddy/caddy_config_test.yaml",
        "smartops-commercial-v1/playbooks/caddy/caddy_reload.yaml",
        "smartops-commercial-v1/playbooks/network/host_ping_check.yaml",
        "smartops-commercial-v1/deploy/release/README.md",
        "smartops-commercial-v1/deploy/release/manifest.yaml",
        "smartops-commercial-v1/deploy/release/license_public_key.pem",
        "smartops-commercial-v1/docs/deployment_guide.md",
        "smartops-commercial-v1/docs/demo_delivery_guide.md",
        "smartops-commercial-v1/docs/split_deployment_guide.md",
        "smartops-commercial-v1/docs/upgrade_guide.md",
        "smartops-commercial-v1/docs/ai_credential_security.md",
    }
    assert expected_members.issubset(names)


def test_online_release_rejects_runtime_compose_missing_from_manifest(tmp_path) -> None:
    fixture_root = _agent_runtime_release_fixture(tmp_path)
    manifest_path = fixture_root / "deploy/release/manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["include"].remove("deploy/docker-compose/docker-compose.center.yaml")
    _write_release_manifest(manifest_path, manifest)

    result = subprocess.run(
        ["sh", str(fixture_root / "deploy/release/build_online_release.sh"), str(tmp_path / "output")],
        cwd=fixture_root,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "Release manifest is missing deploy/docker-compose/docker-compose.center.yaml" in result.stderr


def test_online_release_rejects_runtime_queue_outside_runtime_service(tmp_path) -> None:
    fixture_root = _agent_runtime_release_fixture(tmp_path)
    compose_path = fixture_root / "deploy/docker-compose/docker-compose.center.yaml"
    expected_command = 'command: ["dramatiq", "center.backend.app.agents.worker", "--queues", "agent-runtime"]'
    compose_source = compose_path.read_text().replace(
        expected_command,
        f'command: ["dramatiq", "center.backend.app.agents.worker", "--queues", "wrong-queue"]'
        f"\n    # {expected_command}",
    )
    compose_path.write_text(compose_source)

    result = subprocess.run(
        ["sh", str(fixture_root / "deploy/release/build_online_release.sh"), str(tmp_path / "output")],
        cwd=fixture_root,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "Runtime command is invalid in docker-compose.center.yaml" in result.stderr


def test_demo_delivery_guide_documents_image_tar_deployment_flow() -> None:
    guide = (ROOT / "docs/demo_delivery_guide.md").read_text()

    for required in (
        "SmartOps 第一版 Demo 交付部署说明",
        "smartops-commercial-v1-online-*.tar.gz",
        "smartops-docker-images-*.tar.gz",
        "docker load -i",
        "docker compose",
        "SMARTOPS_CLOUD_URL",
        "SMARTOPS_LICENSE_KEY",
        "SMARTOPS_PUBLIC_BASE_URL",
        "http://服务器IP:3000",
        "http://服务器IP:3001",
        "IM 交互接入",
        "查看异常",
        "分析 inc_xxx",
        "执行 nginx_config_test inc_xxx",
        "批准 apr_xxx",
    ):
        assert required in guide


def test_online_release_packaging_script_accepts_relative_output_dir() -> None:
    output_dir = ROOT / "dist-test-relative"
    shutil.rmtree(output_dir, ignore_errors=True)
    try:
        subprocess.run(
            ["sh", str(ROOT / "deploy/release/build_online_release.sh"), "dist-test-relative"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert list(output_dir.glob("smartops-commercial-v1-online-*.tar.gz"))
    finally:
        shutil.rmtree(output_dir, ignore_errors=True)


def test_release_documentation_points_to_package_and_deployment_flow() -> None:
    readme = (ROOT / "README.md").read_text()
    release_readme = (ROOT / "deploy/release/README.md").read_text()

    assert "deploy/release/build_cloud_bundle.sh" in readme
    assert "deploy/release/build_center_bundle.sh" in readme
    assert "docs/single_package_deployment_guide.md" in readme
    assert "smartops-cloud-linux-amd64-<version>.run" in release_readme
    assert "smartops-center-linux-amd64-<version>.run" in release_readme
    assert "SMARTOPS_RELEASE_SIGNING_KEY" in release_readme


def test_compose_runs_center_collection_worker() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())

    worker = compose["services"]["center-worker"]
    assert worker["build"]["dockerfile"] == "center/backend/Dockerfile"
    assert "redis" in worker["depends_on"]
    assert worker["command"] == ["dramatiq", "center.backend.app.worker.collection"]


def test_compose_runs_center_scheduler_for_automatic_cloud_heartbeat() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    scheduler = compose["services"]["center-scheduler"]

    assert scheduler["command"] == ["python", "-m", "center.backend.app.scheduler.service"]
    assert scheduler["environment"]["SMARTOPS_CLOUD_URL"] == "${SMARTOPS_CLOUD_URL}"
    assert "SMARTOPS_CENTER_ENCRYPTION_KEY" in scheduler["environment"]
    assert "SMARTOPS_COLLECTION_RUNNING_LEASE_SECONDS" in scheduler["environment"]
    assert "postgres" in scheduler["depends_on"]


def test_automatic_inspection_ui_exposes_controlled_schedules_and_run_history() -> None:
    source = _frontend_tsx_source("center/frontend")

    for api_path in (
        "/api/collection/runs",
        "/api/collection/runs/${run.run_id}",
        "/api/collection/jobs/${row.job_id}/enable",
        "/api/collection/jobs/${row.job_id}/disable",
    ):
        assert api_path in source

    for symbol in (
        "type CollectionRunRow",
        "scheduleMode",
        "collectionSchedulePresets",
        "validateCronExpression",
        "timezone",
        "Asia/Shanghai",
    ):
        assert symbol in source

    for customer_copy in (
        "手动运行",
        "常用计划",
        "自定义 Cron",
        "五段 Cron 表达式格式无效",
        "下一次运行",
        "启用计划",
        "停用计划",
        "运行历史",
        "失败详情",
        "部分失败",
        "巡检未完成，请检查资产连通性、凭据和任务配置后重试。",
        "部分资产巡检未完成，请检查资产连通性与凭据配置。",
    ):
        assert customer_copy in source

    assert "const COLLECTION_RUN_POLL_INTERVAL_MS = 5_000" in source
    assert "activeSection !== 'collection'" in source
    assert "window.setTimeout" in source
    assert "window.clearTimeout" in source
    assert "运行状态刷新失败，请稍后重试" in source
    assert "window.setInterval" not in source
    assert "run.status === 'queued' || run.status === 'running'" in source
    assert "runMessage(run)" in source
    assert '<Descriptions.Item label="失败详情">{run.error_summary' not in source
    assert 'name="ssh_port"' in source
    assert 'label="SSH 端口"' in source


def test_automatic_inspection_compose_has_durable_queue_and_worker_only_raw_logs() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    env_example = (ROOT / "deploy/docker-compose/.env.example").read_text()
    services = compose["services"]

    queue_services = (
        "center-backend",
        "center-worker",
        "center-agent-runtime",
        "center-agent-actions",
        "center-scheduler",
    )
    redis_urls = {services[name]["environment"]["REDIS_URL"] for name in queue_services}
    assert redis_urls == {"${REDIS_URL:-redis://redis:6379/0}"}

    raw_log_consumers = {
        name
        for name, service in services.items()
        if any(str(volume).startswith("center-raw-logs:") for volume in service.get("volumes", []))
    }
    assert raw_log_consumers == {"center-worker"}
    assert services["center-worker"]["environment"]["SMARTOPS_RAW_LOG_RETENTION_DAYS"] == "${SMARTOPS_RAW_LOG_RETENTION_DAYS:-30}"

    for service_name in (
        "postgres",
        "redis",
        "center-backend",
        "center-worker",
        "center-agent-runtime",
        "center-agent-actions",
        "center-scheduler",
    ):
        assert services[service_name]["restart"] == "unless-stopped"
        assert "healthcheck" in services[service_name]

    healthy_dependencies = {
        "center-backend": ("postgres", "redis", "cloud-backend"),
        "center-worker": ("postgres", "redis"),
        "center-agent-runtime": ("postgres", "redis", "cloud-backend"),
        "center-agent-actions": ("postgres", "redis"),
        "center-scheduler": ("postgres", "redis", "cloud-backend"),
        "cloud-backend": ("postgres",),
        "center-frontend": ("center-backend",),
        "cloud-frontend": ("cloud-backend",),
    }
    for service_name, dependencies in healthy_dependencies.items():
        for dependency in dependencies:
            assert services[service_name]["depends_on"][dependency]["condition"] == "service_healthy"

    cloud_healthcheck = " ".join(services["cloud-backend"]["healthcheck"]["test"])
    assert "localhost:8001/health" in cloud_healthcheck
    for service_name in (
        "center-worker",
        "center-agent-runtime",
        "center-agent-actions",
        "center-scheduler",
    ):
        healthcheck = " ".join(services[service_name]["healthcheck"]["test"])
        assert "SELECT 1" in healthcheck
        assert "REDIS_URL" in healthcheck
        assert ".ping()" in healthcheck
        assert "/proc/1" not in healthcheck
        assert "ports" not in services[service_name]

    for variable in ("REDIS_URL=redis://redis:6379/0", "SMARTOPS_RAW_LOG_RETENTION_DAYS=30"):
        assert variable in env_example


def test_center_release_targets_managed_cloud_authorization_endpoint() -> None:
    expected_cloud_url = "https://ops-cs.jswangsu.com"
    center_env = (ROOT / "deploy/release/center.env.example").read_text()
    split_guide = (ROOT / "docs/split_deployment_guide.md").read_text()

    assert f"SMARTOPS_CLOUD_URL={expected_cloud_url}" in center_env
    assert f"SMARTOPS_CLOUD_URL={expected_cloud_url}" in split_guide
    assert "SMARTOPS_CLOUD_URL=http://192.168.88.97:8001" not in split_guide


def test_automatic_inspection_migration_and_delivery_guides_cover_operations() -> None:
    install_script = (ROOT / "scripts/install.sh").read_text()
    migrate_script = (ROOT / "scripts/migrate.sh").read_text()
    deployment_guide = (ROOT / "docs/deployment_guide.md").read_text()
    demo_guide = (ROOT / "docs/demo_delivery_guide.md").read_text()
    combined_guides = "\n".join((deployment_guide, demo_guide))

    for guide in (deployment_guide, demo_guide, (ROOT / "docs/split_deployment_guide.md").read_text()):
        assert "center-agent-runtime" in guide
        assert "center-agent-actions" in guide
    assert "stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions" in migrate_script
    assert "up -d center-codex-runtime center-worker center-scheduler center-agent-runtime center-agent-actions" in migrate_script
    assert '"$ROOT_DIR/scripts/migrate.sh" --no-restart' in install_script
    assert "scripts/install.sh" not in migrate_script
    assert "trap fail_closed EXIT" in install_script
    assert 'exit 1' in install_script

    stop_workers = install_script.index(
        "stop center-worker center-scheduler center-agent-runtime center-codex-runtime center-agent-actions"
    )
    start_dependencies = install_script.index("up -d postgres redis\n")
    run_migrations = install_script.index('"$ROOT_DIR/scripts/migrate.sh" --no-restart')
    start_all_services = install_script.index("up -d --no-build")
    assert stop_workers < start_dependencies < run_migrations < start_all_services

    for required in (
        "自动巡检",
        "SMARTOPS_RAW_LOG_RETENTION_DAYS",
        "REDIS_URL",
        "Asia/Shanghai",
        "五段 Cron",
        "运行历史",
        "partial_failure",
        "center-raw-logs",
        "scripts/migrate.sh",
        "service_healthy",
        "迁移失败",
    ):
        assert required in combined_guides


def test_compose_uses_smartops_prefixed_image_names_for_built_services() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())

    expected_images = {
        "center-backend": "smartops-center-backend",
        "center-worker": "smartops-center-worker",
        "cloud-backend": "smartops-cloud-backend",
        "guard": "smartops-guard",
        "center-frontend": "smartops-center-frontend",
        "cloud-frontend": "smartops-cloud-frontend",
    }
    for service_name, expected_image in expected_images.items():
        service = compose["services"][service_name]
        assert "build" in service
        assert service["image"] == expected_image
        assert service["image"].startswith("smartops-")


def test_center_backend_image_installs_worker_dependencies() -> None:
    dockerfile = (ROOT / "center/backend/Dockerfile").read_text()

    assert "COPY playbooks /app/playbooks" in dockerfile
    assert "COPY rules /app/rules" in dockerfile
    assert "pip install --timeout 120 --retries 10 --no-cache-dir" in dockerfile
    assert "dramatiq[redis]" in dockerfile
    assert "asyncssh" in dockerfile
    assert "psycopg" in dockerfile


def test_backend_images_use_retry_tolerant_pip_install() -> None:
    for dockerfile_path in ("center/backend/Dockerfile", "cloud/backend/Dockerfile"):
        dockerfile = (ROOT / dockerfile_path).read_text()
        assert "pip install --timeout 120 --retries 10 --no-cache-dir" in dockerfile
        assert "psycopg" in dockerfile


def test_backend_images_copy_all_database_migration_modules() -> None:
    for dockerfile_path in ("center/backend/Dockerfile", "cloud/backend/Dockerfile"):
        dockerfile = (ROOT / dockerfile_path).read_text()
        assert "COPY scripts/migrate_database.py /app/scripts/migrate_database.py" in dockerfile
        assert "COPY scripts/migration_contracts.py /app/scripts/migration_contracts.py" in dockerfile


def test_agentic_roadmap_documents_define_v1_and_post_v1_boundaries() -> None:
    commercial_spec = (ROOT / "docs/commercial_v1_spec.md").read_text()
    execution_plan = (ROOT / "aiops_execution_plan_v1.0.md").read_text()
    agent_architecture = (ROOT / "docs/agent_architecture.md").read_text()

    assert "agent-shaped deterministic control loop" in commercial_spec
    assert "Post-v1 Immediate Agentic Refactor" in commercial_spec
    assert "does not deliver open-ended Agentic Command Execution" in commercial_spec

    assert "M7：Post-v1 Agentic Refactor" in execution_plan
    assert "Agentic R0" in execution_plan
    assert "Agentic R1" in execution_plan
    assert "Agentic R2+" in execution_plan

    for boundary in ("Agent", "Tool", "Service", "Worker", "Guard"):
        assert f"## {boundary}" in agent_architecture
    assert "Observe -> Detect -> Diagnose -> Approve -> Execute -> Verify -> Observe" in agent_architecture
    assert "Observe -> Detect -> Analyze -> Decide -> Approve -> Act -> Verify -> Observe" not in agent_architecture
    assert "v1 does not expose open-ended shell autonomy" in agent_architecture


def test_frontend_manifests_use_react_vite_and_antd() -> None:
    center_package = yaml.safe_load((ROOT / "center/frontend/package.json").read_text())
    cloud_package = yaml.safe_load((ROOT / "cloud/frontend/package.json").read_text())

    for frontend, package in (("center/frontend", center_package), ("cloud/frontend", cloud_package)):
        assert package["scripts"]["dev"] == "vite --host 0.0.0.0"
        assert "react" in package["dependencies"]
        assert "antd" in package["dependencies"]
        assert "vite" in package["devDependencies"]
        assert (ROOT / frontend / "pnpm-lock.yaml").exists()
        assert not (ROOT / frontend / "package-lock.json").exists()
        dockerfile = (ROOT / frontend / "Dockerfile").read_text()
        assert "corepack prepare pnpm@10.13.1 --activate" in dockerfile
        assert "pnpm install" in dockerfile


def test_frontend_images_proxy_api_requests_to_backend_services() -> None:
    expectations = {
        "center/frontend": "http://center-backend:8000",
        "cloud/frontend": "http://cloud-backend:8001",
    }

    for frontend, backend_url in expectations.items():
        dockerfile = (ROOT / frontend / "Dockerfile").read_text()
        nginx_conf = (ROOT / frontend / "nginx.conf").read_text()
        expected_copy = f"COPY {frontend}/nginx.conf /etc/nginx/conf.d/default.conf"

        assert expected_copy in dockerfile
        assert "resolver 127.0.0.11 valid=10s ipv6=off;" in nginx_conf
        assert "location /api/" in nginx_conf
        assert f"set $api_backend {backend_url};" in nginx_conf
        assert "proxy_pass $api_backend;" in nginx_conf
        assert "try_files $uri $uri/ /index.html" in nginx_conf


def test_management_frontends_default_to_chinese_customer_visible_copy() -> None:
    center_source = _frontend_tsx_source("center/frontend")
    cloud_source = _frontend_tsx_source("cloud/frontend")
    combined = "\n".join([center_source, cloud_source])

    for required_copy in (
        "SmartOps 本地中心",
        "SmartOps 云授权后台",
        "总览",
        "资产管理",
        "账号凭据",
        "事件分析",
        "审批执行",
        "许可证",
        "安装实例",
        "云端审计",
    ):
        assert required_copy in combined

    for english_copy in (
        "Dashboard",
        "Assets",
        "Incidents",
        "Approvals",
        "License Operations",
        "Cloud Audit",
        "Authorization service online",
    ):
        for literal in (f"'{english_copy}'", f'"{english_copy}"', f">{english_copy}<"):
            assert literal not in combined


def test_management_frontends_follow_smartops_visual_system() -> None:
    center_source = _frontend_tsx_source("center/frontend")
    cloud_source = _frontend_tsx_source("cloud/frontend")
    center_css = (ROOT / "center/frontend/src/styles.css").read_text().lower()
    cloud_css = (ROOT / "cloud/frontend/src/styles.css").read_text().lower()

    for label_text in ("资产管理", "账号凭据", "事件分析", "审批执行", "报告中心", "消息接入", "AI 服务", "操作历史"):
        assert label_text in center_source

    for legacy_label in ("资产与凭据", "事件与分析", "审批与执行"):
        assert legacy_label not in center_source

    assert "width={216}" in center_source
    assert "width={216}" in cloud_source

    assert "--ops-bg: #070c17" in center_css
    assert "--ops-bg-accent: #12203a" in center_css
    assert "--ops-primary: #37d67a" in center_css
    assert "--ops-primary-strong: #12a8c8" in center_css
    assert "--ops-accent: #ffd166" in center_css
    assert "--ops-ink: #e8f0ff" in center_css
    assert "--ops-muted: #93a6c4" in center_css
    assert "--ops-border: rgba(148, 197, 255, 0.16)" in center_css
    assert "#37d67a" in cloud_css
    assert "#60a5fa" in cloud_css

    for stylesheet in (center_css, cloud_css):
        assert "--nav-width: 216px" in stylesheet
        assert "overflow-x: auto" in stylesheet
        assert "white-space: nowrap" in stylesheet


def test_center_mobile_tables_do_not_expand_the_page_width() -> None:
    styles = (ROOT / "center/frontend/src/styles.css").read_text()

    assert ".shell > .ant-layout,\n.header,\n.content,\n.ops-hero,\n.summary-grid,\n.workbench,\n.single-panel" in styles
    assert ".workbench > .ant-card,\n.single-panel > .ant-card {\n  width: 100%;\n}" in styles
    assert ".workbench .ant-card-body,\n.single-panel .ant-card-body {\n  min-width: 0;\n  overflow: hidden;\n}" in styles
    assert ".ant-table-wrapper {\n  max-width: 100%;\n  overflow-x: auto;" in styles


def test_cloud_frontend_uses_distinct_dark_operations_theme() -> None:
    source = (ROOT / "cloud/frontend/src/main.tsx").read_text()
    styles = (ROOT / "cloud/frontend/src/styles.css").read_text().lower()

    assert "theme as antdTheme" in source
    assert "algorithm: antdTheme.darkAlgorithm" in source
    assert "colorBgContainer: '#141e27'" in source
    assert "colorBgLayout: '#050a12'" in source
    assert "--cloud-bg: #050a12" in styles
    assert "--cloud-nav-bg: #0e1720" in styles
    assert "--cloud-surface: #141e27" in styles
    assert "--cloud-ink: #f1f5f9" in styles
    assert "--cloud-primary: #37d67a" in styles


def test_center_frontend_uses_web_arcade_inspired_dark_theme() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()
    styles = (ROOT / "center/frontend/src/styles.css").read_text().lower()

    assert "theme as antdTheme" in source
    assert "algorithm: antdTheme.darkAlgorithm" in source
    assert "colorBgLayout: '#070c17'" in source
    assert "colorBgContainer: '#142036'" in source
    assert "colorPrimary: '#37d67a'" in source
    assert "colorWarning: '#ffd166'" in source
    assert "--ops-surface: rgba(20, 32, 54, 0.78)" in styles
    assert "--ops-surface-strong: rgba(12, 21, 38, 0.94)" in styles
    assert "--ops-shadow-panel: 0 18px 50px rgba(2, 8, 20, 0.38)" in styles


def test_management_frontends_use_chinese_component_locale_and_titles() -> None:
    expectations = {
        "center/frontend": "SmartOps 本地中心",
        "cloud/frontend": "SmartOps 云授权后台",
    }

    for frontend, title in expectations.items():
        source = (ROOT / frontend / "src/main.tsx").read_text()
        html = (ROOT / frontend / "index.html").read_text()

        assert "import zhCN from 'antd/locale/zh_CN';" in source
        assert "<ConfigProvider" in source
        assert "locale={zhCN}" in source
        assert '<html lang="zh-CN">' in html
        assert f"<title>{title}</title>" in html


def test_management_sidebar_navigation_is_stateful_and_clickable() -> None:
    for frontend, render_function in (
        ("center/frontend", "renderCenterSection"),
        ("cloud/frontend", "renderCloudSection"),
    ):
        source = (ROOT / frontend / "src/main.tsx").read_text()

        assert "const [activeSection, setActiveSection] = useState" in source
        assert "selectedKeys={[activeSection]}" in source
        assert "onClick={({ key }) => setActiveSection(key as" in source
        assert render_function in source


def test_center_navigation_matches_product_information_architecture() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()
    expected_labels = (
        "总览",
        "资产管理",
        "账号凭据",
        "巡检任务",
        "事件中心",
        "工单审批",
        "操作历史",
        "报告中心",
        "消息接入",
        "通知设置",
        "许可证",
        "用户管理",
        "系统设置",
    )

    positions = [source.index(f"label: '{label}'") for label in expected_labels]
    assert positions == sorted(positions)
    assert "label: 'AI 服务'" not in source
    assert (ROOT / "center/frontend/src/settings/SystemSettings.tsx").exists()


def test_center_risk_policy_settings_frontend_exists() -> None:
    source = (ROOT / "center/frontend/src/settings/RiskPolicySettings.tsx").read_text()
    assert "风险等级" in source
    assert "判定规则" in source
    assert "审批矩阵" in source
    assert "工具权限" in source
    assert "策略模拟" in source
    assert "/api/settings/risk-policy/draft" in source
    assert "/api/settings/risk-policy/publish" in source


def test_center_execution_center_exposes_ai_planned_task_creation() -> None:
    main = (ROOT / "center/frontend/src/main.tsx").read_text()
    page_path = ROOT / "center/frontend/src/execution/ExecutionCenter.tsx"

    assert "label: '执行中心'" in main
    assert page_path.exists()
    source = page_path.read_text()
    for required in (
        "/api/execution-tasks",
        "/api/approvals",
        "/api/action-runs",
        "AutoComplete",
        "asset_ref",
        "目标资产（可选）",
        "任务描述",
        "提交任务",
        "批准并执行",
        "拒绝任务",
        "execution-chat-shell",
        "execution-chat-history",
        "execution-chat-thread",
        "execution-chat-composer",
        "execution-message-user",
        "execution-message-assistant",
        "标准输出",
        "结构化执行结果",
        "验证结果",
        "未获得可确认的工具输出",
        "error_category",
        "EventSource",
    ):
        assert required in source

    assert "提交后由 AI 生成任务目标和任务详情" not in source
    assert "title={generatedTask ? '任务已生成' : '新建任务'}" not in source


def test_center_execution_center_keeps_history_thread_and_composer_in_a_fixed_viewport() -> None:
    main = (ROOT / "center/frontend/src/main.tsx").read_text()
    source = (ROOT / "center/frontend/src/execution/ExecutionCenter.tsx").read_text()
    styles = (ROOT / "center/frontend/src/styles.css").read_text()

    for required in (
        "content-execution",
        "threadScrollRef",
        "shouldStickToBottom",
        "handleThreadScroll",
        "ref={threadScrollRef}",
        "onScroll={handleThreadScroll}",
    ):
        assert required in main + source

    for required in (
        ".content-execution {",
        "height: calc(100dvh - 64px);",
        ".content-execution .execution-chat-shell {",
        ".execution-chat-history {",
        ".execution-chat-main {",
        ".execution-chat-composer {",
        "overflow: hidden;",
        "flex: 0 0 auto;",
    ):
        assert required in styles


def test_center_user_management_is_a_real_role_aware_feature_page() -> None:
    main = (ROOT / "center/frontend/src/main.tsx").read_text()
    page_path = ROOT / "center/frontend/src/users/UserManagement.tsx"

    assert page_path.exists()
    source = page_path.read_text()
    assert "label: '用户管理'" in main
    assert "<UserManagement" in main
    for endpoint in (
        "/api/users",
        "/reset-password",
    ):
        assert endpoint in source
    for copy in (
        "新增用户",
        "系统管理员",
        "运维人员",
        "重置密码",
        "删除用户",
    ):
        assert copy in source
    assert "role === 'system_admin'" in source


def test_frontend_entrypoints_delegate_feature_pages_to_modules() -> None:
    center_main = (ROOT / "center/frontend/src/main.tsx").read_text()
    cloud_main = (ROOT / "cloud/frontend/src/main.tsx").read_text()

    assert len(center_main.splitlines()) < 1500
    assert len(cloud_main.splitlines()) < 1000
    for module in (
        "center/frontend/src/inspections/InspectionManagement.tsx",
        "center/frontend/src/events/EventApprovalManagement.tsx",
        "center/frontend/src/settings/SystemSettings.tsx",
        "cloud/frontend/src/ModelManagement.tsx",
    ):
        assert (ROOT / module).exists()


def test_asset_detail_tabs_use_real_related_operational_data() -> None:
    source = _frontend_tsx_source("center/frontend")

    for tab_label in ("基本信息", "账号凭据", "巡检记录", "关联事件", "审批执行", "活动记录"):
        assert tab_label in source
    for signal in (
        "relatedCollectionRuns",
        "relatedIncidents",
        "relatedApprovals",
        "/api/operations?object=",
        "AssetRelatedRecords",
    ):
        assert signal in source


def test_center_role_ui_separates_daily_operations_from_admin_actions() -> None:
    source = _frontend_tsx_source("center/frontend")

    assert "const canManage = role === 'system_admin' || role === 'operations_user'" in source
    assert "const canManage = role === 'system_admin'" in source
    assert "currentUser.role === 'system_admin' ? [{ key: 'users'" in source
    for action in ("新建巡检任务", "AI 分析", "发起审批", "批准", "拒绝", "生成周报", "激活许可证", "手动心跳"):
        assert action in source


def test_center_management_pages_expose_customer_operational_actions() -> None:
    source = _frontend_tsx_source("center/frontend")

    for api_path in (
        "/api/assets",
        "/api/credentials",
        "/api/collection/jobs",
        "/api/collection/templates",
        "/api/incidents",
        "/api/approvals",
        "/api/action-runs",
        "/api/reports/weekly",
        "/api/im/channels",
    ):
        assert api_path in source

    for action_copy in (
        "刷新",
        "新增资产",
        "新增凭据",
        "测试 SSH",
        "新建巡检任务",
        "立即运行",
        "AI 分析",
        "发起审批",
        "批准",
        "拒绝",
        "生成周报",
        "激活许可证",
        "手动心跳",
        "复制",
        "新增通知通道",
        "发送测试",
    ):
        assert action_copy in source


def test_center_frontend_supports_feishu_dingtalk_wecom_notification_setup() -> None:
    source = _frontend_tsx_source("center/frontend")

    for copy in (
        "消息接入",
        "接入能力",
        "群机器人通知",
        "飞书",
        "钉钉",
        "企业微信",
        "Webhook 地址",
        "签名密钥",
        "发送测试",
        "查看异常",
        "分析 inc_xxx",
        "批准 apr_xxx",
        "审批通道",
        "控制台审批",
    ):
        assert copy in source

    for symbol in (
        "type IMChannelRow",
        "renderIMChannels",
        "buildChannelOptions",
        "/api/im/channels",
        "/api/im/commands",
        "/test",
    ):
        assert symbol in source


def test_im_interaction_design_is_documented_for_hermes_like_flow() -> None:
    guide = (ROOT / "docs/deployment_guide.md").read_text()

    for required in (
        "IM 交互入口",
        "飞书/钉钉/企业微信 -> SmartOps 云端中继 -> 本地中心",
        "查看异常",
        "分析 inc_xxx",
        "给出修改建议 inc_xxx",
        "执行 nginx_config_test inc_xxx",
        "批准 apr_xxx",
        "拒绝 apr_xxx",
        "执行类指令必须走 R1 Playbook + 人工审批",
        "POST /api/im/commands",
    ):
        assert required in guide


def test_center_dashboard_recent_loop_table_surfaces_chain_fields() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    for field_name in (
        "ai_summary",
        "approval_status",
        "playbook_id",
        "action_status",
        "verification_status",
    ):
        assert field_name in source

    for column_title in (
        "AI 摘要",
        "审批",
        "Playbook",
        "执行",
        "验证",
    ):
        assert column_title in source


def test_center_frontend_translates_operational_api_errors_to_chinese() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    for backend_detail in (
        "AI provider is not configured",
        "asset has no SSH credential",
        "license does not allow",
        "asset limit exceeded",
    ):
        assert backend_detail in source

    for customer_copy in (
        "托管 AI 服务未启用",
        "资产未绑定 SSH 凭据",
        "当前许可证不允许执行该操作",
        "资产数量已达到许可证额度",
    ):
        assert customer_copy in source


def test_center_incident_approval_defaults_to_r1_reload_playbooks() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    assert "return 'caddy_reload';" in source
    assert "return 'nginx_reload';" in source
    assert "/api/playbooks" in source
    assert "renderPlaybookSafetyNote" in source
    for copy in ("风险等级", "需要审批", "审计分类", "只读验证", "服务变更"):
        assert copy in source


def test_center_forms_keep_modal_open_when_submit_action_fails() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    assert "return null;" in source
    assert source.count("if (!result) return;") >= 5


def test_center_overview_exposes_first_use_wizard() -> None:
    source = _frontend_tsx_source("center/frontend")

    assert "buildFirstUseSteps" in source
    assert "renderFirstUseWizard" in source
    for copy in (
        "首次使用向导",
        "完成度",
        "激活许可证",
        "新增资产",
        "新增凭据",
        "测试 SSH",
        "新建巡检任务",
        "运行巡检",
        "配置 AI",
    ):
        assert copy in source

    for action in (
        "ctx.setModal('license')",
        "ctx.setModal('asset')",
        "ctx.setActiveSection('credentials')",
        "ctx.setActiveSection('collection')",
        "ctx.setActiveSection('incidents')",
    ):
        assert action in source


def test_center_ai_config_page_exposes_status_and_test_action() -> None:
    source = _frontend_tsx_source("center/frontend")
    guide = (ROOT / "docs/deployment_guide.md").read_text()
    env_template = (ROOT / "deploy/docker-compose/.env.example").read_text()
    compose = (ROOT / "deploy/docker-compose/docker-compose.yaml").read_text()

    assert "type AIConfigStatus" in source
    assert "'settings'" in source
    assert "/api/ai/config" in source
    assert "/api/ai/test" in source
    assert "SystemSettings" in source
    for copy in (
        "系统设置",
        "服务状态",
        "检查服务",
        "托管 AI",
        "模型和供应商凭据由 SmartOps 云授权后台统一托管",
        "本地中心不可见",
        "安全边界",
    ):
        assert copy in source

    forbidden_customer_copy = (
        "SMARTOPS_AI_ENDPOINT",
        "SMARTOPS_AI_API_KEY",
        "你的 API Key",
        "你的模型网关",
        "OpenAI-compatible endpoint, API key",
    )
    for forbidden in forbidden_customer_copy:
        assert forbidden not in source
        assert forbidden not in guide
        assert forbidden not in env_template
        assert forbidden not in compose


def test_center_initial_load_failures_identify_the_affected_module_and_endpoint() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    assert "loadInitialData" in source
    assert "${label}（${endpoint}）" in source
    assert "以下模块暂未加载" in source
    assert "'AI 服务状态'" in source
    assert "'/api/ai/config'" in source


def test_center_error_tips_include_a_safe_diagnostic_summary() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()
    execution_source = (ROOT / "center/frontend/src/execution/ExecutionCenter.tsx").read_text()

    for required in (
        "故障类别：上游服务异常",
        "可能原因：本地中心连接的 Cloud 或其他上游服务返回异常",
        "建议处理：检查具体操作提示及中心后端日志",
        "故障类别：服务内部异常",
        "建议处理：检查本地中心后端日志",
        "网络连接失败：浏览器无法连接本地中心服务",
        "资产仍被巡检任务引用",
        "资产仍关联事件记录",
        "资产仍关联审批或执行记录",
        "资产仍关联巡检日志",
    ):
        assert required in source

    assert "Cloud 托管 AI 任务规划" in source
    assert "setIdempotencyKey(newIdempotencyKey())" in execution_source


def test_center_frontend_optimizes_hashed_assets_for_remote_delivery() -> None:
    nginx = (ROOT / "center/frontend/nginx.conf").read_text()
    vite = (ROOT / "center/frontend/vite.config.ts").read_text()

    for required in (
        "gzip on;",
        "gzip_vary on;",
        "location ^~ /assets/",
        "Cache-Control \"public, max-age=31536000, immutable\"",
    ):
        assert required in nginx
    assert "expires 1y;" not in nginx
    for required in ("manualChunks", "vendor:", "'react'", "'antd'", "'lucide-react'"):
        assert required in vite


def test_center_initial_get_requests_retry_transient_gateway_failures() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()

    for required in (
        "INITIAL_LOAD_RETRY_DELAYS_MS",
        "isTransientLoadFailure",
        "请求失败：(502|503|504)",
        "已自动重试 ${attempts} 次",
    ):
        assert required in source


def test_center_actions_complete_before_background_data_refresh() -> None:
    source = (ROOT / "center/frontend/src/main.tsx").read_text()
    start = source.index("  async function runAction(")
    end = source.index("\n  async function copyText", start)
    run_action = source[start:end]

    assert "void refreshData().catch" in run_action
    assert "await refreshData();" not in run_action


def test_center_local_views_refresh_in_background_after_successful_writes() -> None:
    user_management = (ROOT / "center/frontend/src/users/UserManagement.tsx").read_text()
    asset_management = (ROOT / "center/frontend/src/assets/AssetManagement.tsx").read_text()
    batch_entry = (ROOT / "center/frontend/src/assets/AssetBatchEntry.tsx").read_text()
    credential_bindings = (ROOT / "center/frontend/src/assets/AssetCredentialBindings.tsx").read_text()
    notification_settings = (ROOT / "center/frontend/src/notifications/NotificationSettings.tsx").read_text()

    assert "setDialog(null);\n    createForm.resetFields();\n    void load();" in user_management
    assert "if (result !== null && reloadStructure) void loadStructure();" in asset_management
    assert "onClose();\n        void onCreated();" in batch_entry
    assert "setAdding(false);\n      void loadBindings();" in credential_bindings
    assert "if (result) void load();" in notification_settings


def test_customer_visible_timestamps_are_explicitly_rendered_in_china_standard_time() -> None:
    center_time = (ROOT / "center/frontend/src/time.ts").read_text()
    cloud_time = (ROOT / "cloud/frontend/src/time.ts").read_text()

    for source in (center_time, cloud_time):
        assert "Asia/Shanghai" in source
        assert "UTC_TIMESTAMP_SUFFIX" in source
        assert "`${normalized}Z`" in source

    for module in (
        "center/frontend/src/main.tsx",
        "center/frontend/src/users/UserManagement.tsx",
        "center/frontend/src/credentials/CredentialManagement.tsx",
        "center/frontend/src/inspections/InspectionManagement.tsx",
        "center/frontend/src/events/EventApprovalManagement.tsx",
        "center/frontend/src/operations/OperationHistory.tsx",
        "center/frontend/src/notifications/NotificationSettings.tsx",
        "center/frontend/src/assets/AssetRelatedRecords.tsx",
        "center/frontend/src/assets/AssetCredentialBindings.tsx",
        "cloud/frontend/src/main.tsx",
        "cloud/frontend/src/ModelGateway.tsx",
    ):
        assert "formatChinaTime" in (ROOT / module).read_text()


def test_ai_credential_security_design_is_documented() -> None:
    doc = (ROOT / "docs/ai_credential_security.md").read_text()

    for required in (
        "云端 AI 网关",
        "POST /api/cloud/ai/analyze",
        "managed_ai_analysis_requested",
        "OpenAI-compatible 转发",
        "供应商 API Key 只保存在 SmartOps 云授权后台",
        "中心端不保存供应商 API Key",
        "安装级令牌",
        "短期访问令牌",
        "额度、频率、审计",
        "客户自带模型",
    ):
        assert required in doc

    assert "SMARTOPS_AI_API_KEY" not in doc
    customer_env = (ROOT / "deploy/docker-compose/.env.example").read_text()
    customer_compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())
    assert "SMARTOPS_CLOUD_AI_API_KEY=\n" in customer_env
    assert "sk-" not in customer_env
    assert "SMARTOPS_CLOUD_AI_API_KEY" in customer_compose["services"]["cloud-backend"]["environment"]
    assert "SMARTOPS_CLOUD_AI_API_KEY" not in customer_compose["services"]["center-backend"]["environment"]
    assert "SMARTOPS_CLOUD_AI_API_KEY" not in customer_compose["services"]["center-worker"]["environment"]


def test_center_action_run_detail_is_customer_readable() -> None:
    source = _frontend_tsx_source("center/frontend")

    assert "renderActionRunDetail" in source
    for copy in (
        "执行详情",
        "基础信息",
        "失败原因",
        "标准输出",
        "错误输出",
        "验证检查",
        "检查项",
        "检查结果",
        "查看原始数据",
    ):
        assert copy in source

    assert "verification-check-list" in source
    assert "action-output" in source
    assert "setDetail({ title: `执行详情：${row.action_run_id}`, content: renderActionRunDetail(row) })" in source


def test_center_ui_visual_baseline_is_product_grade() -> None:
    source = _frontend_tsx_source("center/frontend")
    styles = (ROOT / "center/frontend/src/styles.css").read_text()

    for copy in (
        "运维指挥台",
        "闭环效率",
        "安全边界",
        "今日重点",
        "本地运维闭环",
    ):
        assert copy in source

    for symbol in (
        "CommandHero",
        "MetricCard",
        "tone-warning",
        "tone-danger",
        "ops-hero",
        "metric-card",
        "brand-mark",
    ):
        assert symbol in source or symbol in styles

    for token in (
        "--ops-primary",
        "--ops-accent",
        "--ops-success",
        "--ops-warning",
        "--ops-danger",
        "--ops-surface",
        "--ops-muted",
    ):
        assert token in styles

    assert "@media (max-width: 720px)" in styles
    assert ".shell.ant-layout-has-sider" in styles
    assert "flex: 0 0 auto !important;" in styles
    assert ".sider .ant-menu" in styles
    assert "overflow-x: auto;" in styles
    assert "white-space: nowrap;" in styles
    assert "grid-template-columns: repeat(auto-fit, minmax(88px, 1fr));" not in styles
    assert "box-shadow: none" in styles


def test_asset_management_uses_selected_platform_default_port() -> None:
    source = (ROOT / "center/frontend/src/assets/AssetManagement.tsx").read_text()

    assert "onPlatformChange" in source
    assert "platform.default_port" in source


def test_asset_create_form_uses_bindings_instead_of_the_legacy_credential_field() -> None:
    source = (ROOT / "center/frontend/src/assets/AssetManagement.tsx").read_text()

    assert "兼容凭据（旧字段）" not in source
    assert "credential_id: values.credential_id" not in source
    assert "key: 'credential', label: '账号凭据'" in source


def test_asset_create_form_uses_compact_discovery_onboarding_layout() -> None:
    source = (ROOT / "center/frontend/src/assets/AssetManagement.tsx").read_text()
    styles = (ROOT / "center/frontend/src/styles.css").read_text()

    for required in (
        'className="asset-form-row asset-form-address-row"',
        'className="asset-form-row asset-form-credential-row"',
        'className="asset-form-row asset-form-catalog-row"',
        'name="login_account"',
        'name="password"',
        "<AutoComplete",
        "credential.credential_id",
        "'/api/assets/batch'",
        "系统类型由登录探测自动识别并回填",
    ):
        assert required in source
    assert '<Form.Item name="os_type" label="系统类型">' not in source
    assert (
        ".asset-form-address-row,\n"
        ".asset-form-credential-row {\n"
        "  grid-template-columns: repeat(2, minmax(0, 1fr));\n"
        "}"
    ) in styles


def test_cloud_ui_visual_baseline_is_product_grade() -> None:
    source = (ROOT / "cloud/frontend/src/main.tsx").read_text()
    styles = (ROOT / "cloud/frontend/src/styles.css").read_text()

    for copy in (
        "授权运营台",
        "客户运营",
        "安装健康",
        "额度风险",
        "发布安全",
        "云授权后台",
    ):
        assert copy in source

    for symbol in (
        "renderCloudHero",
        "CloudMetricCard",
        "tone-warning",
        "tone-danger",
        "cloud-hero",
        "metric-card",
        "brand-mark",
        "overview-table-stack",
    ):
        assert symbol in source or symbol in styles

    for token in (
        "--cloud-primary",
        "--cloud-accent",
        "--cloud-success",
        "--cloud-warning",
        "--cloud-danger",
        "--cloud-surface",
        "--cloud-muted",
    ):
        assert token in styles

    assert "@media (max-width: 720px)" in styles
    assert ".shell.ant-layout-has-sider" in styles
    assert "flex: 0 0 auto !important;" in styles
    assert ".sider .ant-menu" in styles
    assert "overflow-x: auto;" in styles
    assert "white-space: nowrap;" in styles
    assert "grid-template-columns: repeat(auto-fit, minmax(88px, 1fr));" not in styles
    assert "box-shadow: none" in styles
    assert ".workbench > .ant-card" in styles
    assert ".ant-table-wrapper" in styles
    assert "overflow-x: auto" in styles


def test_cloud_management_pages_expose_customer_operational_actions() -> None:
    source = (ROOT / "cloud/frontend/src/main.tsx").read_text()

    assert 'method: "POST"' in source
    assert "/api/cloud/licenses" in source
    for action_copy in (
        "刷新",
        "创建许可证",
        "复制",
        "查看详情",
        "复制安装命令",
        "筛选",
    ):
        assert action_copy in source


def test_cloud_model_gateway_ui_exposes_routes_and_usage_records() -> None:
    source = (ROOT / "cloud/frontend/src/ModelGateway.tsx").read_text()

    for required in (
        "模型路由",
        "调用记录",
        "/api/cloud/ai/routes",
        "/api/cloud/ai/usage",
        "备用模型",
    ):
        assert required in source


def test_cloud_license_form_keeps_modal_open_when_create_fails() -> None:
    source = (ROOT / "cloud/frontend/src/main.tsx").read_text()

    assert "return null;" in source
    assert "return created;" in source
    assert "if (!result) return;" in source


def test_cloud_install_command_uses_real_release_flow_not_placeholder_domain() -> None:
    source = (ROOT / "cloud/frontend/src/main.tsx").read_text()

    assert "https://example.smartops.local/install.sh" not in source
    assert "window.location.origin" in source
    for required in (
        "smartops-commercial-v1-online-*.tar.gz",
        "SMARTOPS_CLOUD_URL",
        "SMARTOPS_LICENSE_KEY",
        "scripts/install.sh",
        "scripts/migrate.sh",
    ):
        assert required in source


def test_deployment_guide_contains_chinese_first_use_smoke_flow() -> None:
    guide = (ROOT / "docs/deployment_guide.md").read_text()

    for required in (
        "## 首次使用烟测流程",
        "首次使用向导",
        "AI 服务",
        "新增凭据",
        "新增资产",
        "消息接入",
        "飞书",
        "钉钉",
        "企业微信",
        "Webhook 地址",
        "签名密钥",
        "发送测试",
        "测试 SSH",
        "新建采集任务",
        "运行采集",
        "AI 分析",
        "发起审批",
        "批准执行",
        "验证结果",
        "最近闭环记录",
        "AI 摘要",
        "Playbook",
        "中心服务重启时会从本地数据库恢复许可证状态和安装令牌",
        "SMARTOPS_CLOUD_AI_API_KEY",
    ):
        assert required in guide


def test_backend_alembic_configs_reference_service_metadata() -> None:
    center_ini = (ROOT / "center/backend/alembic.ini").read_text()
    center_env = (ROOT / "center/backend/alembic/env.py").read_text()
    cloud_ini = (ROOT / "cloud/backend/alembic.ini").read_text()
    cloud_env = (ROOT / "cloud/backend/alembic/env.py").read_text()

    assert "script_location = alembic" in center_ini
    assert "center.backend.app.models import Base" in center_env
    assert "target_metadata = Base.metadata" in center_env
    assert "script_location = alembic" in cloud_ini
    assert "cloud.backend.app.models import Base" in cloud_env
    assert "target_metadata = Base.metadata" in cloud_env


def test_repository_packages_cross_tool_agent_development_guidance() -> None:
    skill_root = ROOT / ".agents/skills/smartops-development"
    skill = (skill_root / "SKILL.md").read_text(encoding="utf-8")
    checklist = (skill_root / "references/architecture-checklist.md").read_text(
        encoding="utf-8"
    )
    checker = skill_root / "scripts/check_agent_invariants.py"
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")

    assert "name: smartops-development" in skill
    assert "Use when" in skill
    assert "architecture-checklist.md" in skill
    assert "check_agent_invariants.py" in skill
    assert checker.is_file()
    for agent_type in (
        "supervisor",
        "observation",
        "detection",
        "diagnosis",
        "approval",
        "execution_verification",
        "interaction",
    ):
        assert agent_type in checklist
    assert "smartops-development" in agents
    assert "smartops-development" in claude
