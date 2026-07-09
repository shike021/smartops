# SmartOps Commercial v1 Online Release

Build the online customer-site package from the repository root:

```bash
deploy/release/build_online_release.sh dist
```

The output is named `smartops-commercial-v1-online-*.tar.gz`.

The package contains:

- `deploy/docker-compose/docker-compose.yaml`
- `deploy/docker-compose/.env.example`
- `scripts/install.sh`
- `scripts/uninstall.sh`
- `scripts/migrate.sh`
- Default Linux/Nginx/Caddy rules
- Default R1 Nginx and Caddy Playbooks
- `deploy/release/license_public_key.pem`
- `docs/deployment_guide.md`
- `docs/demo_delivery_guide.md`
- `docs/upgrade_guide.md`

Customer-site flow:

1. Extract the tarball.
2. Copy `.env.example` to `.env`.
3. Fill license, AI, cloud, IM, and public URL settings.
4. Run `scripts/install.sh`.
5. Run `scripts/migrate.sh`.
6. Follow `docs/demo_delivery_guide.md` for first-demo delivery, or `docs/deployment_guide.md` for the full end-to-end smoke test.
