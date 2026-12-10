---
title: FastAPI backend essentials
source: https://fastapi.tiangolo.com/
tags: fastapi, python, api, backend, rest, pydantic
---
# FastAPI overview
FastAPI is an asynchronous Python web framework built on Starlette and Pydantic. It generates OpenAPI documentation automatically at /docs, validates request bodies with Pydantic models and supports dependency injection through `Depends`. It suits JSON REST APIs that a vanilla JavaScript frontend calls with `fetch`.

# Project structure
Split a FastAPI application into routers with `APIRouter(prefix="/api/items")`, include them in `main.py` with `app.include_router(...)`, keep Pydantic schemas in a `schemas.py` module and database access in a separate module. Avoid putting all endpoints in one file.

# Serving a static frontend
`app.mount("/", StaticFiles(directory="frontend", html=True))` serves HTML, CSS and JavaScript files. Mount static files after API routers so that `/api` paths are matched first.

# Validation and errors
Raise `HTTPException(status_code=404, detail="...")` for expected errors. Use Pydantic `Field` constraints (min_length, ge, le) to validate input. Return 201 for created resources and 204 for deletions.

# Testing
FastAPI's `TestClient` (based on HTTPX) calls the app in-process, so endpoint tests do not need a running server. Override dependencies such as the database session with `app.dependency_overrides`.
