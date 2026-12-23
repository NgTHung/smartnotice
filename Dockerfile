FROM ghcr.io/astral-sh/uv:0.11.7 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml uv.lock README.md .python-version ./
RUN uv sync --locked --no-dev --no-install-project
COPY src/ src/
RUN uv sync --locked --no-dev --no-editable
RUN mkdir /data && chown 10001:10001 /data
ENV SMARTNOTICE_STORE=/data/workspaces.sqlite3 SMARTNOTICE_ACCOUNTS=/data/accounts.sqlite3
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=4s --start-period=10s --retries=3 \
  CMD ["/app/.venv/bin/python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3)"]
CMD ["/app/.venv/bin/uvicorn", "smartnotice.app.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
