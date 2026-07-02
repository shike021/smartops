FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY aiops_common /app/aiops_common
COPY center /app/center
RUN pip install --no-cache-dir fastapi uvicorn pydantic sqlalchemy alembic apscheduler pyyaml "dramatiq[redis]" asyncssh "psycopg[binary]"
EXPOSE 8000
CMD ["uvicorn", "center.backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
