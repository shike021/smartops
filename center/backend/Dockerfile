FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY aiops_common /app/aiops_common
COPY center /app/center
COPY scripts/migrate_database.py /app/scripts/migrate_database.py
COPY scripts/migration_contracts.py /app/scripts/migration_contracts.py
COPY scripts/migrate_secrets.py /app/scripts/migrate_secrets.py
COPY playbooks /app/playbooks
COPY rules /app/rules
RUN pip install --timeout 120 --retries 10 --no-cache-dir fastapi uvicorn pydantic sqlalchemy alembic apscheduler pyyaml openpyxl python-multipart "dramatiq[redis]" asyncssh cryptography argon2-cffi "psycopg[binary]" websockets
EXPOSE 8000
CMD ["uvicorn", "center.backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
