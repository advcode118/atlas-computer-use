FROM python:3.11-slim-bookworm

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
        libnss3 libnspr4 libdbus-1-3 libatk1.0-0 libatk-bridge2.0-0 libcups2 \
        libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
        libgbm1 libasound2 libpango-1.0-0 libcairo2 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY atlas ./atlas
COPY proxy ./proxy
RUN pip install --no-cache-dir -e '.[mcp]' && playwright install chromium

ENV COMPASS_MCP_HOST=0.0.0.0
ENV COMPASS_MCP_PORT=8000
EXPOSE 8000

# COMPASS_MCP_TOKEN is required at runtime. Pass it in the host secret store.
# Do not bake it into the image.
CMD ["python", "-m", "atlas.compass.connector_server"]
