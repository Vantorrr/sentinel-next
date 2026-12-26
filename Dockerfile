# Sentinel-Next · Backend (Railway / Docker)
# Build context = repo root. No Root Directory / Start Command needed in Railway UI.

FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    ffmpeg libavcodec-dev libavformat-dev libswscale-dev \
    build-essential cmake git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Only backend package into /app → import sentinel works everywhere
COPY backend/pyproject.toml backend/alembic.ini ./
COPY backend/sentinel ./sentinel
RUN pip install --upgrade pip hatchling \
    && pip install .

# The optional counter check must not fetch weights while processing guests.
# Keep it outside /app/data (mounted volume), and load only on calibrated cameras.
RUN mkdir -p /opt/sentinel && curl -fsSL --retry 3 --max-time 120 \
    https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo11s.pt \
    -o /opt/sentinel/yolo11s.pt && \
    echo "85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5  /opt/sentinel/yolo11s.pt" | sha256sum -c -
RUN mkdir -p /app/data/models /app/data/snapshots /app/logs

COPY backend/docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

# Railway sets PORT at runtime (often 8080). Entrypoint binds uvicorn to $PORT.
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
    CMD curl -sf http://localhost:${PORT:-8080}/health || exit 1

ENTRYPOINT ["/docker-entrypoint.sh"]
