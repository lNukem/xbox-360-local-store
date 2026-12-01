FROM python:3.11-slim

# Конвертер ISO -> GOD (iso2god-rs, статический бинарник; Wine не требуется)
ARG ISO2GOD_VERSION=v1.8.1
ARG TARGETARCH
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64) ISO2GOD_ARCH="x86_64" ;; \
      arm64) ISO2GOD_ARCH="aarch64" ;; \
      *) echo "Неизвестная архитектура: ${TARGETARCH}"; exit 1 ;; \
    esac; \
    ADD_URL="https://github.com/iliazeus/iso2god-rs/releases/download/${ISO2GOD_VERSION}/iso2god-${ISO2GOD_ARCH}-linux"; \
    apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && \
    curl -fsSL "$ADD_URL" -o /usr/local/bin/iso2god && \
    chmod +x /usr/local/bin/iso2god && \
    apt-get purge -y curl && apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ backend/
COPY frontend/ frontend/

ENV CONFIG_DIR=/data/config \
    GAMES_PATH=/data/games \
    TEMP_PATH=/data/tmp

EXPOSE 8888

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8888"]
