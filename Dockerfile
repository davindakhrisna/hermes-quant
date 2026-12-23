FROM debian:bookworm-slim

ARG BUILD_DATE
ARG VERSION
LABEL build_version="hermes-quant-mt5:- ${VERSION} Build-date:- ${BUILD_DATE}"
LABEL org.opencontainers.image.source="https://github.com/davindakhrisna/hermes-quant"
LABEL org.opencontainers.image.title="hermes-quant-mt5"

ENV TITLE=Metatrader5 \
    DISPLAY=:0 \
    HOME=/config \
    WINEPREFIX="/config/.wine" \
    WINEDEBUG=-all \
    TZ=UTC \
    PATH="/opt/wine-staging/bin:${PATH}"

ARG WINE_VERSIONS="wine-staging=11.10~bookworm-1 wine-staging-amd64=11.10~bookworm-1 wine-staging-i386=11.10~bookworm-1"
ARG MT5LINUX_VERSION=0.1.9
ARG RPYC_VERSION=5.3.1
ARG PLUMBUM_VERSION=1.7.0
ARG NUMPY_VERSION=1.26.4

ENV MT5LINUX_VERSION="${MT5LINUX_VERSION}" \
    RPYC_VERSION="${RPYC_VERSION}" \
    PLUMBUM_VERSION="${PLUMBUM_VERSION}" \
    NUMPY_VERSION="${NUMPY_VERSION}"

RUN set -eux; \
    DEBIAN_FRONTEND=noninteractive apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      curl \
      fonts-dejavu-core \
      gnupg2 \
      novnc \
      openbox \
      procps \
      python3 \
      python3-pil \
      python3-pip \
      scrot \
      tesseract-ocr \
      websockify \
      x11-utils \
      x11vnc \
      xclip \
      xdotool \
      xvfb; \
    mkdir -pm755 /etc/apt/keyrings; \
    curl -fsSL -o /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key; \
    curl -fsSL -o /etc/apt/sources.list.d/winehq-bookworm.sources https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources; \
    dpkg --add-architecture i386; \
    DEBIAN_FRONTEND=noninteractive apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ${WINE_VERSIONS} \
      libfontconfig1 libfontconfig1:i386 \
      libfreetype6 libfreetype6:i386 \
      libgnutls30 libgnutls30:i386 \
      libx11-6 libx11-6:i386 \
      libxcomposite1 libxcomposite1:i386 \
      libxcursor1 libxcursor1:i386 \
      libxext6 libxext6:i386 \
      libxfixes3 libxfixes3:i386 \
      libxi6 libxi6:i386 \
      libxinerama1 libxinerama1:i386 \
      libxrandr2 libxrandr2:i386 \
      libxrender1 libxrender1:i386; \
    python3 -m pip install --no-cache-dir --break-system-packages --disable-pip-version-check \
      --no-deps "mt5linux==${MT5LINUX_VERSION}" "rpyc==${RPYC_VERSION}" "plumbum==${PLUMBUM_VERSION}" "numpy==${NUMPY_VERSION}"; \
    ln -sf /opt/wine-staging/bin/wine /usr/local/bin/wine; \
    ln -sf /opt/wine-staging/bin/wine64 /usr/local/bin/wine64; \
    ln -sf /opt/wine-staging/bin/wineserver /usr/local/bin/wineserver; \
    ln -sf /opt/wine-staging/bin/wineboot /usr/local/bin/wineboot; \
    printf '<!doctype html><meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=true&resize=scale">\n' > /usr/share/novnc/index.html; \
    apt-get purge -y --auto-remove gnupg2 python3-pip; \
    apt-get clean; \
    rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/* /usr/share/doc/* /usr/share/man/* /usr/share/locale/*

COPY /src/engine /engine
RUN chmod +x /engine/entrypoint.sh /engine/start.sh /engine/healthcheck.sh

EXPOSE 3000 8001 8091 8092
VOLUME /config

HEALTHCHECK --interval=30s --timeout=10s --start-period=15m --retries=3 \
    CMD ["/engine/healthcheck.sh"]

ENTRYPOINT ["/engine/entrypoint.sh"]
