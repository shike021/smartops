#!/usr/bin/env sh
set -eu

echo "Run center backend: uvicorn center.backend.app.main:app --reload --port 8000"
echo "Run cloud backend:  uvicorn cloud.backend.app.main:app --reload --port 8001"
echo "Run guard tests:    cd guard && cargo test"

