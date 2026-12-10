---
title: Deploying FastAPI applications
source: https://fastapi.tiangolo.com/deployment/docker/
tags: deployment, docker, uvicorn, production, environment
---
# Containers
A typical image starts from an official `python:3.12-slim` base, installs `requirements.txt`, copies the application and runs `uvicorn app.main:app --host 0.0.0.0 --port 8000`. Use docker-compose to run the app alongside PostgreSQL.

# Configuration
Read settings such as `DATABASE_URL` and secret keys from environment variables and provide a `.env.example` file documenting them. Do not bake secrets into images.
