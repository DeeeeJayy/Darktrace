FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src ./src
COPY scripts ./scripts
COPY config ./config

# Run as an unprivileged user; /app/data holds the crash/resume checkpoint DB.
RUN useradd --create-home --uid 10001 appuser && mkdir -p /app/data && chown -R appuser /app
USER appuser
VOLUME ["/app/data"]

# Default: Celery worker. Override the command for beat (see docker-compose.yml).
CMD ["celery", "-A", "src.crawler.queue.celery_app", "worker", "-Q", "crawl,health,scheduler", "-l", "INFO"]
