#
# OpenMCS Licence Information : AGPL-3.0-or-later
#

# The tutorial's setup image: it writes a new system's configuration (CA and certificates, users, servers, MCX Admin)
# with the lab's own generator, then sets it up for phones on the same network as this computer (configure.py).
#
#   docker build -f tutorials/end-to-end/01-mcx-over-wlan-android/setup/Dockerfile -t openmcx-setup:TAG .          (from the repository root)

FROM python:3.12-slim
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ca-certificates curl openssl \
    && rm -rf /var/lib/apt/lists/*

# The generator renders docker/compose/compose.yaml with Docker Compose (no Docker daemon is needed for that).
# The labs run the version of dependencies/lock.json; this one goes out with the image, so it follows the security
# updates.
ARG COMPOSE_URL=https://github.com/docker/compose/releases/download/v5.8.1/docker-compose-linux-x86_64
ARG COMPOSE_SHA256=cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359
RUN mkdir -p /opt/mcxserver/.cache/deps \
    && curl -fsSL -o /opt/mcxserver/.cache/deps/docker-compose-linux-x86_64 "$COMPOSE_URL" \
    && echo "$COMPOSE_SHA256  /opt/mcxserver/.cache/deps/docker-compose-linux-x86_64" | sha256sum -c - \
    && chmod +x /opt/mcxserver/.cache/deps/docker-compose-linux-x86_64

COPY config/lab.json /opt/mcxserver/config/lab.json
COPY docker /opt/mcxserver/docker
COPY tools /opt/mcxserver/tools
COPY tutorials/end-to-end/01-mcx-over-wlan-android/setup /opt/tutorials
# Tutorial 9 (Keycloak as IdMS) runs the same image with its own configure.py.
COPY tutorials/end-to-end/09-keycloak-idms/setup /opt/tutorials-08
COPY LICENSE NOTICE /usr/share/doc/openmcx/
LABEL org.opencontainers.image.licenses="AGPL-3.0-or-later" \
      org.opencontainers.image.source="https://github.com/openMCS/openmcs-server"
ENTRYPOINT ["python3", "/opt/tutorials/configure.py"]
