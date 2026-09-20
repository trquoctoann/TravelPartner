# TravelPartner Backend

Python/FastAPI modular monolith backend for TravelPartner.

## Current Foundation Scope

This repository currently implements foundation Batch A (`FND-01`):
- CPython 3.14 (standard GIL) toolchain locked with `uv`
- Ruff linting/formatting, strict `mypy` typechecking, and `pytest` harness
- Pure shared UTC clock primitive and architecture import-boundary checks
- Fast GitHub Actions CI checks for the backend package

Database persistence, authentication verification, outbox/worker execution, storage adapters, observability runtime, and mobile shell belong to later foundation work packages.

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/)
- CPython 3.14 standard GIL (`backend/.python-version` pins `3.14.3`)

## Local Verification Commands

Run all commands from `backend/`:

```powershell
cd backend
uv sync --frozen
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src tests
uv run pytest
```
