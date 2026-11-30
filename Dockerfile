ARG BASE_IMAGE=ghcr.io/linuxserver/baseimage-kasmvnc:debianbookworm
FROM ${BASE_IMAGE}

# set version label
ARG BUILD_DATE
ARG VERSION
LABEL build_version="Metatrader Docker:- ${VERSION} Build-date:- ${BUILD_DATE}"
LABEL maintainer="gmartin"
LABEL org.opencontainers.image.source="https://github.com/davindakhrisna/cloud-quant"

ENV TITLE=Metatrader5
ENV WINEPREFIX="/config/.wine"
ENV WINEDEBUG=-all
ENV PATH="/opt/wine-staging/bin:${PATH}"

# Wine 11.0 stable trips MetaTrader's anti-debugger check with current terminals
# (WineHQ bug 58043); the fix landed in 11.6. Pin staging 11.10, the newest
# staging build in the bookworm repository. Install the versioned packages
# explicitly: apt resolves the winehq metapackages to the wrong version.
ARG WINE_VERSIONS="wine-staging=11.10~bookworm-1 wine-staging-amd64=11.10~bookworm-1 wine-staging-i386=11.10~bookworm-1"

# Linux-side client for the mt5linux RPyC bridge. Pinned: 0.1.10 fails to create
# its server directory, and 1.x removed the "python -m mt5linux <python.exe>" bridge.
ARG MT5LINUX_VERSION=0.1.9
ARG RPYC_VERSION=5.3.1
ARG PLUMBUM_VERSION=1.7.0
ARG NUMPY_VERSION=1.26.4

# start.sh installs the matching versions inside the Wine prefix.
ENV MT5LINUX_VERSION="${MT5LINUX_VERSION}" \
    RPYC_VERSION="${RPYC_VERSION}" \
    PLUMBUM_VERSION="${PLUMBUM_VERSION}" \
    NUMPY_VERSION="${NUMPY_VERSION}"

# Install all packages in a single layer to reduce image size
RUN DEBIAN_FRONTEND=noninteractive apt-get update \
    && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    python3-xdg \
    wget \
    curl \
    gnupg2 \
    software-properties-common \
    ca-certificates \
    && mkdir -pm755 /etc/apt/keyrings \
    && wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key \
    && wget -NP /etc/apt/sources.list.d/ https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources \
    && dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install --install-recommends -y ${WINE_VERSIONS} \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# The desktop session runs as an unprivileged user, so client dependencies are
# installed at build time instead of from start.sh.
RUN python3 -m pip install --no-cache-dir --break-system-packages --disable-pip-version-check \
    --no-deps "mt5linux==${MT5LINUX_VERSION}" \
    && python3 -m pip install --no-cache-dir --break-system-packages --disable-pip-version-check \
    --no-deps "rpyc==${RPYC_VERSION}" "plumbum==${PLUMBUM_VERSION}" "numpy==${NUMPY_VERSION}"

# WineHQ packages keep their binaries in /opt; expose the common ones on the
# default PATH as well, so interactive shells and the desktop menu find them.
RUN ln -sf /opt/wine-staging/bin/wine /usr/local/bin/wine \
    && ln -sf /opt/wine-staging/bin/wine64 /usr/local/bin/wine64 \
    && ln -sf /opt/wine-staging/bin/wineserver /usr/local/bin/wineserver \
    && ln -sf /opt/wine-staging/bin/wineboot /usr/local/bin/wineboot

COPY /Metatrader /Metatrader
RUN chmod +x /Metatrader/start.sh /Metatrader/healthcheck.sh
COPY /root /

EXPOSE 3000 8001
VOLUME /config

HEALTHCHECK --interval=30s --timeout=10s --start-period=15m --retries=3 \
    CMD ["/Metatrader/healthcheck.sh"]
