# Sandbox runner image used when SANDBOX_MODE=docker.
# Build: docker build -f deployment/runner.Dockerfile -t devforge-runner:latest .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
RUN pip install fastapi "uvicorn[standard]" sqlalchemy pydantic pydantic-settings email-validator python-multipart \
    "passlib[bcrypt]" bcrypt PyJWT "python-jose[cryptography]" httpx pytest pytest-cov "psycopg[binary]"
RUN useradd --create-home --uid 10001 runner
USER runner
WORKDIR /work
CMD ["python", "--version"]
