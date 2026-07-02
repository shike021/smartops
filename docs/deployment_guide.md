# SmartOps Commercial v1 Deployment Guide

## Scope

This guide covers the online Docker Compose package for SmartOps commercial v1. The customer site must be able to reach the cloud authorization service, image registry, OpenAI-compatible AI endpoint, and IM webhook endpoints.

Commercial v1 deploys the local center, worker, PostgreSQL, Redis, Guard sidecar, and frontends. The cloud backend in this repository is included for commercial operations and demo environments; production customer sites should point `SMARTOPS_CLOUD_URL` to the managed cloud authorization endpoint.

## Prerequisites

- Docker Engine with Docker Compose v2.
- Outbound network access for image pulls, cloud license activation, AI analysis, and IM webhooks.
- A valid SmartOps license key.
- An OpenAI-compatible endpoint, API key, and model name.
- SSH credentials for Linux/Nginx assets.

## Install

1. Extract `smartops-commercial-v1-online-*.tar.gz`.
2. Copy `deploy/docker-compose/.env.example` to `deploy/docker-compose/.env`.
3. Edit `.env` and set:
   - `SMARTOPS_CLOUD_URL`
   - `SMARTOPS_LICENSE_KEY`
   - `SMARTOPS_AI_ENDPOINT`
   - `SMARTOPS_AI_API_KEY`
   - `SMARTOPS_AI_MODEL`
   - `SMARTOPS_PUBLIC_BASE_URL`
4. Run `scripts/install.sh`.
5. Run `scripts/migrate.sh` after first startup or after an upgrade.
6. Open the center frontend at `http://localhost:3000` unless ports were changed.

## First Smoke Test

1. Activate or verify license status in the center API.
2. Create an SSH credential.
3. Create a Linux or Nginx asset and bind the credential.
4. Run `POST /api/assets/{id}/test-ssh`.
5. Create and run an Nginx collection job.
6. Analyze an incident with the configured AI endpoint.
7. Create an R1 Playbook approval and approve through console or public token.
8. Confirm the action run audit includes command, stdout, stderr, and exit code.

## Data Boundaries

Raw customer logs stay in the local center. Cloud services receive license, installation, heartbeat, package signature, and operational metadata only. AI calls follow the configured data policy; the default is `controlled_raw`.
