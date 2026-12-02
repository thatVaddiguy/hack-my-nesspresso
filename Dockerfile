# Nespresso Hub: runs on amd64, arm64 (Raspberry Pi 3/4/5, 64-bit OS) and armv7 (32-bit Pi OS).
#
#   docker compose up -d          # see docker-compose.yml for Bluetooth wiring
#
# Build stage compiles any wheels that have no prebuilt binary for the Pi's architecture.
FROM python:3.12-slim-bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r /tmp/requirements.txt

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NESPRESSO_DATA=/data \
    HOST=0.0.0.0 \
    PORT=8077 \
    TZ=Etc/UTC
RUN apt-get update && apt-get install -y --no-install-recommends tzdata iputils-ping \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /wheels /wheels
RUN pip install --no-index --find-links /wheels /wheels/* && rm -rf /wheels

WORKDIR /app
COPY nespresso_hub/ nespresso_hub/
COPY dashboard/ dashboard/

VOLUME /data
EXPOSE 8077
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8077\")}/healthz', timeout=4)"

# BlueZ is reached over the host's D-Bus socket (mounted by docker-compose), so the
# process runs as root inside the container, which the default BlueZ D-Bus policy allows.
CMD ["python", "-m", "nespresso_hub.server"]
