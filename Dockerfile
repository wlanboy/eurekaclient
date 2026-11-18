ARG PYTHON_TAG=3.15-slim

FROM python:${PYTHON_TAG} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --only-binary=:all: -r requirements.txt

FROM python:${PYTHON_TAG}
ARG REVISION=unknown
LABEL org.opencontainers.image.title="eurekaclient" \
      org.opencontainers.image.description="Registriert Services aus services.json per Heartbeat bei einem Eureka-Server" \
      org.opencontainers.image.version="0.1.0" \
      org.opencontainers.image.vendor="wlanboy" \
      org.opencontainers.image.source="https://github.com/wlanboy/eurekaclient" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.base.name="python:3.15-slim"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"
# Benutzer ohne Home und Login-Shell; schreibbar ist nur /app/logs
RUN groupadd -r -g 1000 appuser && \
    useradd -r -u 1000 -g appuser -M -s /usr/sbin/nologin appuser && \
    install -d -o appuser -g appuser /app/logs
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --chown=appuser:appuser client.py eureka_client_lib.py /app/
USER appuser
# services.json und eureka_server.json werden zur Laufzeit gemountet, nicht ins Image gebaut
CMD ["python", "client.py"]
