FROM node:24-bookworm-slim AS pi
RUN npm install -g --omit=dev @earendil-works/pi-coding-agent@1.10.0 \
    && pi --version

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ORT_DISABLE_TELEMETRY=1 \
    HOME=/home/interactive-agent

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 interactive-agent \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/interactive-agent interactive-agent

COPY --from=pi /usr/local/bin/node /usr/local/bin/node
COPY --from=pi /usr/local/lib/node_modules/@earendil-works/ /usr/local/lib/node_modules/@earendil-works/
RUN ln -s /usr/local/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js /usr/local/bin/pi \
    && pi --version

WORKDIR /app
RUN install -d -o 10001 -g 10001 -m 0700 /app/data
ARG IA_SEARCH=0
COPY requirements.txt requirements-search.txt ./
RUN case "$IA_SEARCH" in \
      0) pip install --no-cache-dir -r requirements.txt ;; \
      1) pip install --no-cache-dir -r requirements-search.txt ;; \
      *) exit 2 ;; \
    esac && pip check
COPY backend/ ./backend/
COPY frontend/ ./frontend/
# Source files can have owner-only permissions on a developer machine.
RUN chmod -R a+rX,go-w backend frontend

USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--timeout-graceful-shutdown", "8"]
