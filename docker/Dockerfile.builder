FROM ubuntu:24.04

ARG UBUNTU_MIRROR="http://mirrors.aliyun.com/ubuntu-ports"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/srv/client/.venv \
    APP_HOME=/srv/client \
    SUMO_HOME=/usr/share/sumo \
    TZ=Asia/Shanghai

WORKDIR ${APP_HOME}

RUN set -eux; \
    release="$(. /etc/os-release && echo ${VERSION_CODENAME})"; \
    printf '%s\n' \
        "deb ${UBUNTU_MIRROR} ${release} main restricted universe multiverse" \
        "deb ${UBUNTU_MIRROR} ${release}-updates main restricted universe multiverse" \
        "deb ${UBUNTU_MIRROR} ${release}-backports main restricted universe multiverse" \
        "deb ${UBUNTU_MIRROR} ${release}-security main restricted universe multiverse" \
        > /etc/apt/sources.list; \
    rm -f /etc/apt/sources.list.d/ubuntu.sources

RUN set -eux; \
    apt-get update -o Acquire::Retries=5 && \
    apt-get install -o Acquire::Retries=5 -y --no-install-recommends \
        software-properties-common curl ca-certificates gnupg tzdata && \
    add-apt-repository ppa:deadsnakes/ppa -y && \
    apt-get update -o Acquire::Retries=5 && \
    apt-get install -o Acquire::Retries=5 -y --no-install-recommends \
        python3.13 python3.13-venv python3.13-dev \
        build-essential pkg-config && \
    rm -rf /var/lib/apt/lists/*

RUN ln -fs /usr/share/zoneinfo/Asia/Shanghai /etc/localtime && \
    echo "Asia/Shanghai" > /etc/timezone

RUN set -eux; \
    add-apt-repository ppa:sumo/stable -y && \
    apt-get update -o Acquire::Retries=5 && \
    apt-get install -o Acquire::Retries=5 -y --no-install-recommends \
        sumo sumo-tools sumo-doc && \
    rm -rf /var/lib/apt/lists/*

RUN curl -LsSf https://astral.sh/uv/install.sh | sh && \
    install -m 755 /root/.local/bin/uv /usr/local/bin/uv && \
    if [ -f /root/.local/bin/uvx ]; then install -m 755 /root/.local/bin/uvx /usr/local/bin/uvx; fi

RUN mkdir -p ${APP_HOME}

ENV PATH="${APP_HOME}/.venv/bin:${PATH}" \
    UV_PYTHON=python3.13
