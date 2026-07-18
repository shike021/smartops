# Model-Owned Connection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the AI supplier entity and make each OpenAI-compatible model own its encrypted connection configuration.

**Architecture:** Move supplier name, endpoint, encrypted key, connection health and circuit state from `AIProvider` into `AIModel`. Routes continue targeting models, so routing and license assignments retain their identifiers. A new Alembic migration copies all provider fields into their models before removing the provider table and obsolete endpoints.

**Tech Stack:** FastAPI, SQLAlchemy, Alembic, React, Ant Design, PostgreSQL and SQLite migration tests.

## Tasks

- [ ] Add a migration that backfills model-owned connection fields, removes provider foreign keys and table, and preserves routes, licenses and usage history.
- [ ] Replace provider-based catalog methods and schemas with model-owned create, update, test, retry and circuit methods.
- [ ] Remove supplier management UI and expose a single model form containing supplier name, endpoint, API key and model ID.
- [ ] Run backend migration and API contract tests, cloud frontend build, full regression, then deploy LandUI.
