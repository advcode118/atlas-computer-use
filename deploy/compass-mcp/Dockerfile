FROM python:3.11-slim-bookworm

WORKDIR /app
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
COPY pyproject.toml README.md ./
COPY atlas/atlas ./atlas/atlas
COPY proxy ./proxy
RUN pip install --no-cache-dir '.[compass_hosted]' \
    && playwright install --with-deps chromium \
    && useradd --create-home compass
USER compass

ENV COMPASS_MCP_HOST=0.0.0.0
ENV COMPASS_MCP_PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "atlas.compass.verified_server"]
