FROM python:3.12-slim

LABEL org.opencontainers.image.title="tokflame" \
      org.opencontainers.image.description="Context-window & prompt-cache flamegraph profiler and CI budget gate for AI coding agents & MCP servers" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir .

WORKDIR /workspace
ENTRYPOINT ["tokflame"]
CMD ["--demo"]
