FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml /app/pyproject.toml
COPY aiops_common /app/aiops_common
COPY cloud /app/cloud
RUN pip install --no-cache-dir fastapi uvicorn pydantic sqlalchemy alembic
EXPOSE 8001
CMD ["uvicorn", "cloud.backend.app.main:app", "--host", "0.0.0.0", "--port", "8001"]

