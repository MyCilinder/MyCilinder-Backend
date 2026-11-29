# Transcoder worker image. Build from the repository root, because the worker depends on
# libs/python:
#
#   docker build -f services/transcoder/Dockerfile -t mycilinder-transcoder .
#
# The same image runs locally (Compose, profile "transcoder") and on ECS Fargate Spot;
# only the environment differs (see services/transcoder/.env.example and worker/config.py).
# It has no HTTP port: the health check reads a liveness file the poller keeps fresh.

FROM python:3.12-slim-bookworm AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY libs/python /src/libs/python
COPY services/transcoder /src/services/transcoder
RUN pip install /src/libs/python /src/services/transcoder

FROM python:3.12-slim-bookworm
# ffmpeg and ffprobe from Debian bookworm (5.1, with libx264), bundled in the worker image
# (Architecture §3). --no-install-recommends keeps the image smaller.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Non-root user (Architecture §4.2, Isolation). /scratch is the job workspace: on ECS it
# is the task's ephemeral storage (30 GB) mounted as a volume, so the root filesystem can
# be read-only.
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin worker \
    && mkdir -p /scratch \
    && chown worker:worker /scratch

COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SCRATCH_DIR=/scratch \
    TMPDIR=/scratch \
    HOME=/scratch

USER worker:worker
WORKDIR /scratch
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "worker", "healthcheck"]
ENTRYPOINT ["python", "-m", "worker"]
CMD ["run"]
