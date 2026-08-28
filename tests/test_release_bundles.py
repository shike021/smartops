from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


def _build_bundle(tmp_path: Path, platform: str) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    image_archive = tmp_path / f"{platform}-images.tar"
    image_archive.write_bytes(f"fixture images for {platform}\n".encode())
    env = {
        **os.environ,
        "SMARTOPS_BUNDLE_IMAGES_ARCHIVE": str(image_archive),
        "SMARTOPS_BUNDLE_VERSION": "1.2.3-test",
        "SMARTOPS_BUNDLE_GIT_COMMIT": "0123456789abcdef",
        "SMARTOPS_ALLOW_UNSIGNED_BUNDLE": "1",
        "SMARTOPS_SKIP_IMAGE_ARCH_CHECK": "1",
    }
    result = subprocess.run(
        ["sh", str(ROOT / f"deploy/release/build_{platform}_bundle.sh"), str(tmp_path / "dist")],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    bundle = Path(result.stdout.strip().splitlines()[-1])
    assert bundle.is_file()
    return bundle


@pytest.mark.parametrize("platform", ["cloud", "center"])
def test_single_file_bundle_verifies_and_extracts_platform_payload(tmp_path: Path, platform: str) -> None:
    bundle = _build_bundle(tmp_path, platform)
    assert bundle.name == f"smartops-{platform}-linux-amd64-1.2.3-test.run"
    assert os.access(bundle, os.X_OK)

    verified = subprocess.run(
        [str(bundle), "verify"], check=True, capture_output=True, text=True
    )
    assert "校验通过" in verified.stdout

    target = tmp_path / "extracted"
    subprocess.run(
        [str(bundle), "extract", "--target", str(target)],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = target / f"smartops-{platform}-1.2.3-test"
    assert (payload / "bundle.env").is_file()
    assert (payload / "images/images.tar").read_bytes().startswith(b"fixture images")
    assert (payload / "runtime/platformctl.sh").is_file()
    assert (payload / "compose.yaml").is_file()
    assert (payload / "SHA256SUMS").is_file()

    metadata = yaml.safe_load((payload / "manifest.yaml").read_text())
    assert metadata["platform"] == platform
    assert metadata["architecture"] == "amd64"
    assert metadata["version"] == "1.2.3-test"
    assert metadata["git_commit"] == "0123456789abcdef"
    assert metadata["signed"] is False


def test_cloud_and_center_bundles_contain_only_their_own_services(tmp_path: Path) -> None:
    for platform, expected, forbidden in (
        ("cloud", {"postgres", "cloud-backend", "cloud-frontend"}, {"redis", "center-backend"}),
        (
            "center",
            {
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
            },
            {"cloud-backend", "cloud-frontend"},
        ),
    ):
        bundle = _build_bundle(tmp_path / platform, platform)
        target = tmp_path / f"extract-{platform}"
        subprocess.run([str(bundle), "extract", "--target", str(target)], check=True)
        compose = yaml.safe_load(
            (target / f"smartops-{platform}-1.2.3-test/compose.yaml").read_text()
        )
        assert set(compose["services"]) == expected
        assert not (set(compose["services"]) & forbidden)


def test_bundle_runtime_has_fail_closed_lifecycle_and_never_echoes_secrets() -> None:
    runtime = (ROOT / "deploy/release/runtime/platformctl.sh").read_text()

    for command in ("install", "upgrade", "health", "rollback", "uninstall"):
        assert f"{command})" in runtime
    assert "docker load" in runtime
    assert "pg_dump" in runtime
    assert 'compose up -d --wait postgres redis' in runtime
    assert 'compose up -d --wait postgres' in runtime
    assert "chmod 600" in runtime
    assert 'chmod 600 "$temp"' in runtime
    assert "center-agent-runtime" in runtime
    assert "center-agent-actions" in runtime
    assert "center-worker" in runtime
    assert "center-scheduler" in runtime
    assert "SMARTOPS_CLOUD_AI_API_KEY" not in runtime
    assert "cat \"$ENV_FILE\"" not in runtime
    assert '. "$env_file"' not in runtime
    assert 'replace_setting SMARTOPS_IMAGE_TAG "$version"' in runtime
    assert 'rollback_version="$(manifest_value_from "$previous/manifest.yaml" version)"' in runtime
    assert 'replace_setting SMARTOPS_IMAGE_TAG "$rollback_version"' in runtime
    assert 'docker load -i "$previous/images/images.tar"' in runtime


def test_bundle_build_requires_explicit_unsigned_mode_without_signing_key(tmp_path: Path) -> None:
    image_archive = tmp_path / "images.tar"
    image_archive.write_bytes(b"fixture")
    env = {
        **os.environ,
        "SMARTOPS_BUNDLE_IMAGES_ARCHIVE": str(image_archive),
        "SMARTOPS_BUNDLE_VERSION": "unsigned-rejected",
        "SMARTOPS_BUNDLE_GIT_COMMIT": "0123456789abcdef",
        "SMARTOPS_SKIP_IMAGE_ARCH_CHECK": "1",
    }
    env.pop("SMARTOPS_RELEASE_SIGNING_KEY", None)
    env.pop("SMARTOPS_ALLOW_UNSIGNED_BUNDLE", None)
    result = subprocess.run(
        ["sh", str(ROOT / "deploy/release/build_cloud_bundle.sh"), str(tmp_path / "dist")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "SMARTOPS_RELEASE_SIGNING_KEY" in result.stderr


def test_signed_bundle_verifies_with_embedded_public_key(tmp_path: Path) -> None:
    private_key = tmp_path / "release-key.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(private_key)],
        check=True,
        capture_output=True,
    )
    image_archive = tmp_path / "images.tar"
    image_archive.write_bytes(b"signed fixture")
    env = {
        **os.environ,
        "SMARTOPS_BUNDLE_IMAGES_ARCHIVE": str(image_archive),
        "SMARTOPS_BUNDLE_VERSION": "signed-test",
        "SMARTOPS_BUNDLE_GIT_COMMIT": "0123456789abcdef",
        "SMARTOPS_RELEASE_SIGNING_KEY": str(private_key),
        "SMARTOPS_ALLOW_UNSIGNED_BUNDLE": "1",
        "SMARTOPS_SKIP_IMAGE_ARCH_CHECK": "1",
    }
    result = subprocess.run(
        ["sh", str(ROOT / "deploy/release/build_cloud_bundle.sh"), str(tmp_path / "dist")],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    bundle = Path(result.stdout.strip().splitlines()[-1])
    verified = subprocess.run([str(bundle), "verify"], capture_output=True, text=True)
    assert verified.returncode == 0, verified.stderr
    assert "校验通过" in verified.stdout


def test_bundle_rejects_corrupted_payload(tmp_path: Path) -> None:
    bundle = _build_bundle(tmp_path, "cloud")
    damaged = tmp_path / "damaged.run"
    content = bytearray(bundle.read_bytes())
    content[-16] ^= 0xFF
    damaged.write_bytes(content)
    damaged.chmod(0o755)

    result = subprocess.run([str(damaged), "verify"], capture_output=True, text=True)
    assert result.returncode != 0


def test_release_compose_images_are_pinned_by_bundle_environment() -> None:
    for platform in ("cloud", "center"):
        compose = (ROOT / f"deploy/docker-compose/docker-compose.{platform}.yaml").read_text()
        assert ":latest" not in compose
        assert "SMARTOPS_IMAGE_TAG" in compose


def test_documentation_uses_two_single_file_delivery_artifacts() -> None:
    readme = (ROOT / "README.md").read_text()
    release_readme = (ROOT / "deploy/release/README.md").read_text()
    guide = (ROOT / "docs/single_package_deployment_guide.md").read_text()

    for source in (readme, release_readme, guide):
        assert "smartops-cloud-linux-amd64-<version>.run" in source
        assert "smartops-center-linux-amd64-<version>.run" in source
    for command in ("verify", "install", "upgrade", "health", "rollback", "uninstall"):
        assert command in guide
    assert "SMARTOPS_RELEASE_SIGNING_KEY" in release_readme
    assert "SMARTOPS_SKIP_IMAGE_ARCH_CHECK" in release_readme


def test_cloud_shared_agent_contracts_do_not_import_center_package() -> None:
    script = """
import sys
from aiops_common.agent_contracts import AgentModelResponse
assert AgentModelResponse is not None
assert not any(name == 'center' or name.startswith('center.') for name in sys.modules), sorted(
    name for name in sys.modules if name == 'center' or name.startswith('center.')
)
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
