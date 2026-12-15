FROM python:3.15.2-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1
ENV PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-dev
RUN useradd --create-home --uid 10001 smell && mkdir -p /data/telegram /data/settings && chown -R smell:smell /app /data
USER smell
EXPOSE 8000
CMD [".venv/bin/uvicorn", "smell.main:app", "--host", "0.0.0.0", "--port", "8000"]
