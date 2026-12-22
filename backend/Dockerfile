FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY migrations ./migrations
COPY data ./data
RUN uv sync --frozen --no-dev
EXPOSE 8000
# Migrate + seed are idempotent, so running them on every boot is safe.
CMD ["sh", "-c", "uv run --no-sync twiggy-seed && exec uv run --no-sync twiggy-serve --host 0.0.0.0 --port ${PORT:-8000}"]
