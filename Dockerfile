FROM ghcr.io/astral-sh/uv:0.11.7@sha256:240fb85ab0f263ef12f492d8476aa3a2e4e1e333f7d67fbdd923d00a506a516a AS uv

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock README.md .python-version ./
RUN uv sync --locked --no-dev --extra ml --no-install-project
COPY src/ src/
RUN uv sync --locked --no-dev --extra ml --no-editable

FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
# LightGBM needs the OpenMP runtime, which the slim image lacks.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
  && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app/.venv .venv
RUN mkdir /data && chown 10001:10001 /data
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
  SMARTNOTICE_STORE=/data/workspaces.sqlite3 SMARTNOTICE_DATABASE=/data/smartnotice.sqlite3
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=4s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os; from urllib.request import urlopen; urlopen(f\"http://127.0.0.1:{os.environ.get('PORT') or 8000}/health\", timeout=3)"]
# exec makes Uvicorn PID 1, so it receives the stop signal. Hosts set PORT.
CMD ["sh", "-c", "exec uvicorn smartnotice.app.api:app --host 0.0.0.0 --port \"${PORT:-8000}\" --no-access-log --no-server-header --limit-concurrency 200 --timeout-graceful-shutdown 5"]
