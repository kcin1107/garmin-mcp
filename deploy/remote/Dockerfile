FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable
COPY deploy/remote/app.py ./
ENV HOME=/tmp/garmin PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
CMD ["/app/.venv/bin/uvicorn", "app:factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
