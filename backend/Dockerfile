FROM python:3.11-slim-bookworm AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# System libs for OpenCV, PyAV, InsightFace
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    ffmpeg libavcodec-dev libavformat-dev libswscale-dev \
    build-essential cmake git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONPATH=/app

# Full source first — hatchling needs the `sentinel` package on disk to install it
COPY . .
RUN pip install --upgrade pip hatchling \
    && pip install .

# Pre-download YOLO nano weights
RUN mkdir -p /app/data/models /app/data/snapshots /app/logs \
    && python -c "from ultralytics import YOLO; YOLO('yolo11n.pt')" && mv yolo11n.pt /app/data/models/

# Same pinned, local counter model as the repository-root image. The data
# volume may hide /app/data/models after deployment.
RUN mkdir -p /opt/sentinel && curl -fsSL --retry 3 --max-time 120 \
    https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo11s.pt \
    -o /opt/sentinel/yolo11s.pt && \
    echo "85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5  /opt/sentinel/yolo11s.pt" | sha256sum -c -

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
    CMD curl -sf http://localhost:8000/health || exit 1

COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh
ENTRYPOINT ["/docker-entrypoint.sh"]
