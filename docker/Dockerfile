ARG BUILDER_IMAGE=scubussinessai/sumo-local-client-builder:1.0.1
ARG BASE_IMAGE=scubussinessai/sumo-local-client-base:1.0.1
ARG APP_HOME=/srv/client

FROM ${BUILDER_IMAGE} AS builder

WORKDIR ${APP_HOME}

COPY pyproject.toml ${APP_HOME}/
COPY uv.lock ${APP_HOME}/
RUN uv sync --frozen --no-dev

COPY constants.py ${APP_HOME}/constants.py
COPY sumo_server.py ${APP_HOME}/sumo_server.py
COPY deepsignal ${APP_HOME}/deepsignal
COPY scenarios.yaml ${APP_HOME}/scenarios.yaml
COPY models.yaml ${APP_HOME}/models.yaml
COPY server ${APP_HOME}/server
COPY support ${APP_HOME}/support
COPY config ${APP_HOME}/config
COPY __init__.py ${APP_HOME}/__init__.py
COPY main.py ${APP_HOME}/main.py

RUN set -eux; \
    mkdir -p ${APP_HOME}/dist; \
    printf '#!/usr/bin/env bash\nexec %s/.venv/bin/python %s/sumo_server.py \"$@\"\n' "${APP_HOME}" "${APP_HOME}" > ${APP_HOME}/dist/sumo-center; \
    chmod +x ${APP_HOME}/dist/sumo-center

FROM ${BASE_IMAGE}
ARG APP_HOME=/srv/client

WORKDIR ${APP_HOME}

ENV PYTHONPATH=${APP_HOME} \
    SUMO_HOME=/usr/share/sumo \
    SUMO_CONFIG_FILE=/srv/client/config/osm.sumocfg \
    SUMO_GUI=1 \
    SUMO_STEP_LENGTH=1.0 \
    SUMO_WARMUP_STEPS=300 \
    SUMO_CLIENT_BASE_DIR=/srv/sumo-data \
    SUMO_CLIENT_LOGS_DIR=/srv/sumo-data/logs

RUN set -eux; \
    apt-get update -o Acquire::Retries=5 && \
    apt-get install -o Acquire::Retries=5 -y --no-install-recommends \
        fluxbox \
        x11-utils \
        x11vnc \
        xvfb && \
    rm -rf /var/lib/apt/lists/*

RUN mkdir -p /srv/sumo-data/logs /srv/sumo-data/runs /srv/sumo-data/config && \
    chown -R root:root /srv/sumo-data && \
    chmod 700 /srv/sumo-data/config

COPY --from=builder ${APP_HOME}/dist/sumo-center /usr/local/bin/sumo-center
RUN chmod +x /usr/local/bin/sumo-center

# 运行时需要依赖与源码
COPY --from=builder ${APP_HOME}/.venv ${APP_HOME}/.venv
COPY --from=builder ${APP_HOME}/constants.py ${APP_HOME}/constants.py
COPY --from=builder ${APP_HOME}/deepsignal ${APP_HOME}/deepsignal
COPY --from=builder ${APP_HOME}/scenarios.yaml ${APP_HOME}/scenarios.yaml
COPY --from=builder ${APP_HOME}/models.yaml ${APP_HOME}/models.yaml
COPY --from=builder ${APP_HOME}/config ${APP_HOME}/config
COPY --from=builder ${APP_HOME}/server ${APP_HOME}/server
COPY --from=builder ${APP_HOME}/support ${APP_HOME}/support
COPY --from=builder ${APP_HOME}/sumo_server.py ${APP_HOME}/sumo_server.py
COPY --from=builder ${APP_HOME}/__init__.py ${APP_HOME}/__init__.py
COPY --from=builder ${APP_HOME}/main.py ${APP_HOME}/main.py

COPY --from=builder ${APP_HOME}/config /srv/sumo-data/config
RUN chmod 700 /srv/sumo-data/config

COPY docker/entrypoint.sh /usr/local/bin/sumo-center-entrypoint.sh
RUN chmod +x /usr/local/bin/sumo-center-entrypoint.sh

EXPOSE 8013
EXPOSE 5900

ENTRYPOINT ["/usr/local/bin/sumo-center-entrypoint.sh"]
