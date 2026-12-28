FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_INDEX=1 \
    npm_config_offline=true \
    GOPROXY=off \
    GOSUMDB=off \
    CARGO_NET_OFFLINE=true \
    JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 \
    PATH="/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin"

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    pkg-config \
    git \
    nodejs \
    npm \
    openjdk-17-jdk-headless \
    golang-go \
    rustc \
    cargo \
    maven \
    gradle \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

CMD ["sh", "-c", "while true; do sleep 3600; done"]