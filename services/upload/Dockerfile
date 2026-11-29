# Upload / Ingest API image. Build from the repository root, because the service depends
# on libs/python:
#
#   docker build -f services/upload/Dockerfile -t mycilinder-upload .
#
# The same image runs locally (Compose) and on ECS Fargate; only the environment differs
# (see services/upload/.env.example and app/config.py). It serves HTTP on port 8000 and
# works with a read-only root filesystem.

FROM python:3.12-slim-bookworm AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY libs/python /src/libs/python
COPY services/upload/pyproject.toml /src/services/upload/pyproject.toml
COPY services/upload/app /src/services/upload/app
RUN pip install /src/libs/python /src/services/upload

FROM python:3.12-slim-bookworm
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin upload

COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

USER upload:upload
WORKDIR /tmp
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request as u; u.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', '8000')}/healthz\", timeout=3)"]
ENTRYPOINT ["python", "-m", "app"]
