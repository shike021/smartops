# SmartOps AI 运维助手

SmartOps is an online commercial v1 foundation for a customer-local AIOps center with a cloud authorization service.

The current implementation provides:

- Center and cloud FastAPI applications with the planned commercial v1 API contracts.
- Shared license, approval-token, Playbook, rule, and AI-context domain logic.
- Rust Guard sidecar skeleton for capability gating and package signature verification.
- Default Linux/Nginx/Caddy rules and R1 Nginx/Caddy Playbooks.
- React/Vite/Ant Design Chinese admin consoles for the local center and cloud authorization backend.
- Data-backed dashboards for the local operations loop and cloud license/installation overview.
- Action-run verification summaries for approved R1 Playbooks.
- Online Docker Compose release scaffold and install/uninstall scripts.

The first supported asset scope is Linux + Nginx + Caddy, targeting up to 500 assets in a single Docker Compose deployment.

## Verify

```bash
pytest
cd guard && cargo test
cd center/frontend && pnpm install && pnpm run build
cd cloud/frontend && pnpm install && pnpm run build
```

## Run Locally

```bash
uvicorn center.backend.app.main:app --reload --port 8000
uvicorn cloud.backend.app.main:app --reload --port 8001
```

## Install Scaffold

```bash
cp deploy/docker-compose/.env.example deploy/docker-compose/.env
scripts/install.sh
```

## Build Online Release Package

```bash
deploy/release/build_online_release.sh dist
```

The generated `smartops-commercial-v1-online-*.tar.gz` contains the Docker Compose bundle, env template, install/uninstall/migration scripts, default rules, default Playbooks, release public key, and deployment docs. See `docs/deployment_guide.md` and `docs/upgrade_guide.md` for customer-site installation and upgrade flow.
