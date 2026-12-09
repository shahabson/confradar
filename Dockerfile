FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Dependencies live in /opt/venv, so mounting the repo over /app does not hide them
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .

EXPOSE 8000
# --proxy-headers + --forwarded-allow-ips "*": take the client IP from
# X-Forwarded-For. Safe here because port 8000 is not published (only Caddy
# can reach it) and Caddy overwrites X-Forwarded-For with the real client IP.
# --no-server-header: don't announce "server: uvicorn".
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
