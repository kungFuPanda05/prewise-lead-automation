FROM ghcr.io/astral-sh/uv:0.13.8 AS uv
FROM python:3.13-slim

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
COPY app.py ./
RUN uv sync --locked --no-dev --no-editable

CMD ["sh", "-c", "exec .venv/bin/uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
