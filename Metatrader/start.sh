#!/usr/bin/env bash
#
# MetaTrader 5 container bootstrap.
#
# Runs on every container start (see /defaults/autostart) and is idempotent:
# each step only does work when its result is missing. Any failure is logged
# and aborts the script so a broken bootstrap is visible instead of leaving a
# container that is up but unusable.

set -Eeuo pipefail

# --- Configuration -----------------------------------------------------------

readonly WINEPREFIX="${WINEPREFIX:-/config/.wine}"
export WINEPREFIX
export WINEDEBUG="${WINEDEBUG:--all}"

readonly WINE="${WINE:-wine}"
readonly MT5_EXE="$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
readonly MT5_CMD_OPTIONS="${MT5_CMD_OPTIONS:-}"
readonly MT5_SERVER_HOST="${MT5_SERVER_HOST:-0.0.0.0}"
readonly MT5_SERVER_PORT="${MT5_SERVER_PORT:-8001}"

# Pinned so a rebuild cannot silently pick up an incompatible release.
# The mt5linux client itself is pinned at image build time (see Dockerfile);
# 0.1.9 is the last release whose bridge works on a fresh start.
readonly RPYC_VERSION="${RPYC_VERSION:-5.3.1}"
readonly PLUMBUM_VERSION="${PLUMBUM_VERSION:-1.7.0}"
readonly NUMPY_VERSION="${NUMPY_VERSION:-1.26.4}"
readonly MT5_PACKAGE_VERSION='5.0.36'

readonly MONO_URL='https://dl.winehq.org/wine/wine-mono/10.3.0/wine-mono-10.3.0-x86.msi'
readonly PYTHON_URL='https://www.python.org/ftp/python/3.9.13/python-3.9.13-amd64.exe'
readonly MT5_SETUP_URL='https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe'

readonly WINE_VERSION_FILE="$WINEPREFIX/.wine-version"
readonly DOWNLOAD_TIMEOUT=600
readonly INSTALL_TIMEOUT=1800
readonly INSTALL_POLL_INTERVAL=5
readonly INSTALL_POLL_ATTEMPTS=120
readonly SERVER_START_TIMEOUT=90
readonly SERVER_RESTART_DELAY=10

# --- Logging -----------------------------------------------------------------

log() { printf '[%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"; }
warn() { printf '[%s] WARNING: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >&2; }
die() {
    printf '[%s] ERROR: %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >&2
    exit 1
}
trap 'die "command failed (line $LINENO): $BASH_COMMAND"' ERR

# --- Helpers -----------------------------------------------------------------

require_command() {
    command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

download() {
    local url="$1"
    local dest="$2"
    log "Downloading $url"
    if ! curl --fail --silent --show-error --location \
        --retry 3 --retry-delay 5 --connect-timeout 30 --max-time "$DOWNLOAD_TIMEOUT" \
        --output "$dest" "$url"; then
        rm -f "$dest"
        die "Failed to download $url"
    fi
}

wine_pip_version() {
    "$WINE" python -m pip show "$1" 2>/dev/null | sed -n 's/^Version: //p'
}

port_is_open() {
    local host="$1"
    local port="$2"
    (exec 3<>"/dev/tcp/$host/$port") >/dev/null 2>&1
}

# --- Steps -------------------------------------------------------------------

check_wine_version() {
    local current
    current="$("$WINE" --version 2>/dev/null)" ||
        die 'wine is installed but could not be executed'
    log "Wine version: $current"

    if [[ -f "$WINE_VERSION_FILE" ]]; then
        local previous
        previous="$(<"$WINE_VERSION_FILE")"
        if [[ -n "$previous" && "$previous" != "$current" ]]; then
            warn "This prefix was created with $previous, but $current is now installed."
            warn 'If MetaTrader 5 stops launching, back up and remove the prefix, then restart.'
        fi
    fi
    printf '%s\n' "$current" >"$WINE_VERSION_FILE"
}

ensure_prefix() {
    mkdir -p "$WINEPREFIX"
    if [[ -d "$WINEPREFIX/drive_c" ]]; then
        return
    fi

    log 'Initializing the Wine prefix (first run only)'
    local status=0
    WINEDLLOVERRIDES='mscoree,mshtml=' timeout 300 "$WINE" wineboot --init >/dev/null 2>&1 ||
        status=$?
    ((status == 0)) || warn "wineboot exited with status $status; continuing"

    local attempt=0
    while [[ ! -d "$WINEPREFIX/drive_c" ]]; do
        attempt=$((attempt + 1))
        ((attempt <= 30)) || die 'Wine failed to create its prefix'
        sleep 2
    done
}

check_linux_client() {
    if ! python3 -c 'import mt5linux, numpy, rpyc' >/dev/null 2>&1; then
        die 'The mt5linux client is missing from this image; rebuild the image'
    fi
}

configure_wine() {
    log 'Configuring Wine as Windows 11'
    "$WINE" reg add 'HKEY_CURRENT_USER\Software\Wine' /v Version /t REG_SZ /d win11 /f >/dev/null
}

install_mono() {
    local mono_dir="$WINEPREFIX/drive_c/windows/mono"
    if [[ -d "$mono_dir" ]]; then
        log '[1/7] Mono is already installed'
        return
    fi

    log '[1/7] Installing Mono'
    local msi="$WINEPREFIX/drive_c/mono.msi"
    download "$MONO_URL" "$msi"

    local status=0
    WINEDLLOVERRIDES='mscoree=d' timeout "$INSTALL_TIMEOUT" \
        "$WINE" msiexec /i "$msi" /qn || status=$?
    rm -f "$msi"
    ((status == 0)) || warn "msiexec exited with status $status; verifying the install"

    local attempt=0
    while [[ ! -d "$mono_dir" ]]; do
        attempt=$((attempt + 1))
        ((attempt <= 12)) || die 'Mono installation did not complete'
        sleep "$INSTALL_POLL_INTERVAL"
    done
    log '[1/7] Mono installed'
}

install_mt5() {
    if [[ -f "$MT5_EXE" ]]; then
        log '[2/7] MetaTrader 5 is already installed'
        return
    fi

    local installer="$WINEPREFIX/drive_c/mt5setup.exe"
    download "$MT5_SETUP_URL" "$installer"

    log '[3/7] Installing MetaTrader 5 (this can take a few minutes)'
    local status=0
    timeout "$INSTALL_TIMEOUT" "$WINE" "$installer" /auto || status=$?
    rm -f "$installer"
    ((status == 0)) || warn "The MetaTrader 5 installer exited with status $status"

    log '[3/7] Waiting for the MetaTrader 5 terminal to appear'
    local attempt=0
    while [[ ! -f "$MT5_EXE" ]]; do
        attempt=$((attempt + 1))
        ((attempt <= INSTALL_POLL_ATTEMPTS)) ||
            die "The installer did not produce $MT5_EXE"
        sleep "$INSTALL_POLL_INTERVAL"
    done
    log '[3/7] MetaTrader 5 installed'
}

launch_mt5() {
    [[ -f "$MT5_EXE" ]] || die "MetaTrader 5 is not installed at $MT5_EXE"
    log '[4/7] Starting MetaTrader 5'

    local -a args=()
    if [[ -n "$MT5_CMD_OPTIONS" ]]; then
        read -r -a args <<<"$MT5_CMD_OPTIONS"
    fi
    "$WINE" "$MT5_EXE" "${args[@]}" &
}

wine_python_is_64bit() {
    "$WINE" python -c 'import sys; sys.exit(0 if sys.maxsize > 2**32 else 1)' >/dev/null 2>&1
}

install_wine_python() {
    if "$WINE" python --version >/dev/null 2>&1 && wine_python_is_64bit; then
        log '[5/7] 64-bit Python is already installed in Wine'
        return
    fi

    log '[5/7] Installing 64-bit Python 3.9 in Wine'
    local installer='/tmp/python-installer.exe'
    download "$PYTHON_URL" "$installer"

    local status=0
    timeout "$INSTALL_TIMEOUT" "$WINE" "$installer" /quiet InstallAllUsers=1 PrependPath=1 ||
        status=$?
    rm -f "$installer"
    ((status == 0)) || warn "The Python installer exited with status $status"

    local attempt=0
    until "$WINE" python --version >/dev/null 2>&1 && wine_python_is_64bit; do
        attempt=$((attempt + 1))
        ((attempt <= INSTALL_POLL_ATTEMPTS)) ||
            die '64-bit Python is not available in Wine after the installation'
        sleep "$INSTALL_POLL_INTERVAL"
    done
    log '[5/7] 64-bit Python installed in Wine'
}

install_wine_packages() {
    log '[6/7] Installing Python packages in Wine'
    "$WINE" python -m pip install --upgrade --no-cache-dir --disable-pip-version-check pip ||
        die 'Failed to upgrade pip in Wine'

    if [[ "$(wine_pip_version MetaTrader5)" != "$MT5_PACKAGE_VERSION" ]]; then
        log "[6/7] Installing MetaTrader5==$MT5_PACKAGE_VERSION in Wine"
        "$WINE" python -m pip install --no-cache-dir --disable-pip-version-check --no-deps \
            "MetaTrader5==$MT5_PACKAGE_VERSION" ||
            die 'Failed to install MetaTrader5 in Wine'
    fi

    local needs_runtime=0
    [[ "$(wine_pip_version rpyc)" == "$RPYC_VERSION" ]] || needs_runtime=1
    [[ "$(wine_pip_version plumbum)" == "$PLUMBUM_VERSION" ]] || needs_runtime=1
    [[ "$(wine_pip_version numpy)" == "$NUMPY_VERSION" ]] || needs_runtime=1
    if ((needs_runtime == 1)); then
        log '[6/7] Installing the RPyC runtime in Wine'
        "$WINE" python -m pip install --no-cache-dir --disable-pip-version-check \
            "rpyc==$RPYC_VERSION" "plumbum==$PLUMBUM_VERSION" "numpy==$NUMPY_VERSION" ||
            die 'Failed to install the RPyC runtime in Wine'
    fi

    if [[ -z "$(wine_pip_version python-dateutil)" ]]; then
        log '[6/7] Installing python-dateutil in Wine'
        "$WINE" python -m pip install --no-cache-dir --disable-pip-version-check python-dateutil ||
            die 'Failed to install python-dateutil in Wine'
    fi
    log '[6/7] Wine Python packages are ready'
}

run_server() {
    python3 -m mt5linux python.exe \
        --host "$MT5_SERVER_HOST" -p "$MT5_SERVER_PORT" -w "$WINE"
}

supervise_server() {
    local status
    while true; do
        log "[7/7] Starting the mt5linux server on ${MT5_SERVER_HOST}:${MT5_SERVER_PORT}"
        status=0
        run_server || status=$?
        warn "The mt5linux server exited with status $status; restarting in ${SERVER_RESTART_DELAY}s"
        sleep "$SERVER_RESTART_DELAY"
    done
}

start_server() {
    supervise_server &
    local supervisor_pid=$!
    local attempt=0

    until port_is_open 127.0.0.1 "$MT5_SERVER_PORT"; do
        if ! kill -0 "$supervisor_pid" 2>/dev/null; then
            die 'The mt5linux server supervisor exited during startup'
        fi
        attempt=$((attempt + 1))
        ((attempt <= SERVER_START_TIMEOUT / 2)) ||
            die "The mt5linux server did not listen on port $MT5_SERVER_PORT within ${SERVER_START_TIMEOUT}s"
        sleep 2
    done
    log "[7/7] The mt5linux server is listening on port $MT5_SERVER_PORT"
}

# --- Entry point -------------------------------------------------------------

main() {
    require_command curl
    require_command python3
    require_command timeout
    require_command "$WINE"

    mkdir -p "$WINEPREFIX"
    check_wine_version
    ensure_prefix
    configure_wine
    check_linux_client

    install_mono
    install_mt5
    launch_mt5
    install_wine_python
    install_wine_packages
    start_server

    log 'Bootstrap finished'
}

main "$@"
