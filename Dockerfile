# Eisen as a public MCP server (see "A public server" in the README).
# Runs as user 1000; serves on $PORT (Render sets it), else 7860.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/app/.venv/bin:$PATH \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    EISEN_DATA_DIR=/home/user/data \
    EISEN_KEEP_DAYS=7
WORKDIR /home/user/app

COPY --chown=user pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY --chown=user src ./src
RUN uv sync --frozen --no-dev

EXPOSE 7860
CMD ["sh", "-c", "exec eisen-mcp --http --host 0.0.0.0 --port ${PORT:-7860}"]
