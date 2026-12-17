# syntax=docker/dockerfile:1

# Image for the Celery worker/beat services (docker-compose.yml). The API
# itself still runs directly on the host for now -- this is scraping-job
# execution only, so every platform engine's real-Chrome launch
# (settings.browser_channel="chrome") needs Playwright's own managed Chrome
# install, not just the bundled Chromium.
FROM python:3.12-slim

# Playwright's own bundled Node driver needs libatomic1 to even run (its
# absence in the slim base image breaks `playwright install` itself, before
# it gets to installing Chrome or Chrome's own deps).
RUN apt-get update && apt-get install -y --no-install-recommends \
    libatomic1 wget gnupg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# --mount=type=cache persists pip's wheel cache and Playwright's browser
# download cache *across build attempts* (BuildKit keeps a cache mount even
# when the RUN step itself fails) -- so a retry after a flaky/slow network
# drop doesn't have to re-download what already succeeded. --timeout/--retries
# make pip tolerate a slow-but-steady connection instead of erroring out on
# any single delayed chunk.
RUN --mount=type=cache,target=/root/.cache/pip \
    --mount=type=cache,target=/root/.cache/ms-playwright \
    pip install --timeout 120 --retries 10 -r requirements.txt && \
    playwright install --with-deps chrome

COPY . .

CMD ["celery", "-A", "app.workers.celery_app", "worker", "--loglevel=info", "--concurrency=1"]
