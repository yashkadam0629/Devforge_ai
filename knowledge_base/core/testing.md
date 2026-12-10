---
title: Testing Python web applications
source: https://docs.pytest.org/
tags: testing, pytest, httpx, playwright, integration, unit
---
# Pytest
Pytest discovers `test_*.py` files and functions, uses plain `assert` statements and provides fixtures for setup such as a temporary database.

# API tests
Use FastAPI's `TestClient` or an `httpx.AsyncClient` with an ASGI transport to call endpoints without a network server. Use a separate test database so tests never touch real data.

# Browser tests
Playwright drives a real browser to test complete user workflows such as signing up and creating an item through the HTML interface.
