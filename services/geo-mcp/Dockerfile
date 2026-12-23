# services/geo-mcp/Dockerfile
FROM python:3.12-slim

WORKDIR /app

# Run as a normal user, not root (same as geo-data)
RUN useradd -m -u 1000 appuser

# Install dependencies first: Docker caches this layer, so code changes
# don't reinstall everything.
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install --retries 10 --timeout 300 -r requirements.txt

COPY app/ ./app/
RUN chown -R appuser:appuser /app

USER appuser

ENV PYTHONUNBUFFERED=1
# Inside a container the server must listen on all interfaces, or other
# containers (and the published port) cannot reach it.
ENV MCP_HOST=0.0.0.0
ENV MCP_PORT=8004

EXPOSE 8004

# Health check without installing curl: a tiny Python request to /health.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8004/health', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "app.server"]
