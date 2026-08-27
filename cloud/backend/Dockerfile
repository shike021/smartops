FROM node:22-bookworm-slim AS codex-runtime

RUN npm install --global @openai/codex@0.150.1
RUN find /usr/local/lib/node_modules/@openai/codex -path '*/vendor/*/bin/codex' -type f -exec cp '{}' /usr/local/bin/codex-native ';'
RUN /usr/local/bin/codex-native --version

FROM python:3.11-slim-bookworm

COPY --from=codex-runtime /usr/local/bin/codex-native /usr/local/bin/codex

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY aiops_common /app/aiops_common
COPY cloud /app/cloud
COPY scripts/migrate_database.py /app/scripts/migrate_database.py
COPY scripts/migration_contracts.py /app/scripts/migration_contracts.py
RUN pip install --timeout 120 --retries 10 --no-cache-dir fastapi uvicorn pydantic sqlalchemy alembic argon2-cffi cryptography "psycopg[binary]"
RUN codex --version
EXPOSE 8001
CMD ["uvicorn", "cloud.backend.app.main:app", "--host", "0.0.0.0", "--port", "8001"]
