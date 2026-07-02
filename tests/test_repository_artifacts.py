from __future__ import annotations

import subprocess
import tarfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_default_playbooks_and_rules_are_present() -> None:
    nginx_reload = yaml.safe_load((ROOT / "playbooks/nginx/nginx_reload.yaml").read_text())
    nginx_config_test = yaml.safe_load((ROOT / "playbooks/nginx/nginx_config_test.yaml").read_text())
    nginx_rules = yaml.safe_load((ROOT / "rules/nginx/basic.yaml").read_text())

    assert nginx_reload["risk_level"] == "R1"
    assert nginx_reload["requires_approval"] is True
    assert nginx_config_test["risk_level"] == "R1"
    assert {rule["id"] for rule in nginx_rules["rules"]} >= {"nginx_5xx_detected", "nginx_upstream_timeout"}


def test_online_compose_and_install_scripts_are_present() -> None:
    compose = (ROOT / "deploy/docker-compose/docker-compose.yaml").read_text()
    env_template = (ROOT / "deploy/docker-compose/.env.example").read_text()
    install_script = (ROOT / "scripts/install.sh").read_text()
    uninstall_script = (ROOT / "scripts/uninstall.sh").read_text()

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
    assert "docker compose down" in uninstall_script


def test_online_release_manifest_declares_all_commercial_v1_artifacts() -> None:
    manifest_path = ROOT / "deploy/release/manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())

    assert manifest["package_type"] == "online_docker_compose"
    assert manifest["target_version"] == "commercial-v1"
    assert manifest["requires_online_access"] is True

    required_paths = {
        "deploy/docker-compose/docker-compose.yaml",
        "deploy/docker-compose/.env.example",
        "scripts/install.sh",
        "scripts/uninstall.sh",
        "scripts/migrate.sh",
        "rules/linux/basic.yaml",
        "rules/nginx/basic.yaml",
        "playbooks/nginx/nginx_config_test.yaml",
        "playbooks/nginx/nginx_reload.yaml",
        "deploy/release/README.md",
        "deploy/release/manifest.yaml",
        "deploy/release/license_public_key.pem",
        "docs/deployment_guide.md",
        "docs/upgrade_guide.md",
        "docs/commercial_v1_spec.md",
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
        "smartops-commercial-v1/deploy/docker-compose/.env.example",
        "smartops-commercial-v1/scripts/install.sh",
        "smartops-commercial-v1/scripts/uninstall.sh",
        "smartops-commercial-v1/scripts/migrate.sh",
        "smartops-commercial-v1/rules/linux/basic.yaml",
        "smartops-commercial-v1/rules/nginx/basic.yaml",
        "smartops-commercial-v1/playbooks/nginx/nginx_config_test.yaml",
        "smartops-commercial-v1/playbooks/nginx/nginx_reload.yaml",
        "smartops-commercial-v1/deploy/release/README.md",
        "smartops-commercial-v1/deploy/release/manifest.yaml",
        "smartops-commercial-v1/deploy/release/license_public_key.pem",
        "smartops-commercial-v1/docs/deployment_guide.md",
        "smartops-commercial-v1/docs/upgrade_guide.md",
    }
    assert expected_members.issubset(names)


def test_release_documentation_points_to_package_and_deployment_flow() -> None:
    readme = (ROOT / "README.md").read_text()
    release_readme = (ROOT / "deploy/release/README.md").read_text()

    assert "deploy/release/build_online_release.sh" in readme
    assert "docs/deployment_guide.md" in readme
    assert "smartops-commercial-v1-online" in release_readme
    assert "scripts/install.sh" in release_readme
    assert "scripts/migrate.sh" in release_readme


def test_compose_runs_center_collection_worker() -> None:
    compose = yaml.safe_load((ROOT / "deploy/docker-compose/docker-compose.yaml").read_text())

    worker = compose["services"]["center-worker"]
    assert worker["build"]["dockerfile"] == "center/backend/Dockerfile"
    assert "redis" in worker["depends_on"]
    assert worker["command"] == ["dramatiq", "center.backend.app.worker.collection"]


def test_center_backend_image_installs_worker_dependencies() -> None:
    dockerfile = (ROOT / "center/backend/Dockerfile").read_text()

    assert "dramatiq[redis]" in dockerfile
    assert "asyncssh" in dockerfile
    assert "psycopg" in dockerfile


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
    assert "Observe -> Detect -> Analyze -> Decide -> Approve -> Act -> Verify -> Observe" in agent_architecture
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
        assert "pnpm install" in (ROOT / frontend / "Dockerfile").read_text()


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
