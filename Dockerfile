FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY roofing_demo ./roofing_demo
CMD ["/app/.venv/bin/python", "-m", "roofing_demo.agent", "start"]
