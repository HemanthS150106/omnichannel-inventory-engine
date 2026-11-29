# Runs the harness inside the compose network, so measurements are not limited by the host's
# port forwarding (Docker Desktop on Windows caps that at well under 100 req/s).
FROM python:3.12-slim
WORKDIR /srv
RUN pip install --no-cache-dir httpx==0.28.1 asyncpg==0.30.0
COPY app ./app
COPY harness ./harness
ENV HARNESS_BASE=http://lb:8080/api \
    HARNESS_DSN=postgresql://app:app@postgres:5432/inventory \
    HARNESS_PAYMENT=http://payment:9000
