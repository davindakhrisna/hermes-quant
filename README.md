# MetaTrader 5 Docker Image

Runs MetaTrader 5 under Wine in an isolated container and exposes it in two ways:

- A desktop you control from the browser through [KasmVNC](https://github.com/kasmtech/KasmVNC).
- A Python API over RPyC through [mt5linux](https://github.com/lucas-campagna/mt5linux).

This is a fork of [gmag11/MetaTrader5-Docker-Image](https://github.com/gmag11/MetaTrader5-Docker-Image),
maintained at [davindakhrisna/cloud-quant](https://github.com/davindakhrisna/cloud-quant).
Compared to upstream, this fork pins the Python bridge, installs dependencies at build time,
publishes the RPyC port on loopback only, and reports container health.

![MetaTrader5 running inside container and controlled through web browser](https://imgur.com/v6Hm9pa.png)

## Features

- MetaTrader 5 runs in an isolated Wine prefix persisted under `/config`.
- Remote access to the MT5 desktop from a browser (KasmVNC).
- RPyC server for the Python MetaTrader library, usable from Windows, Linux or macOS.
- Idempotent, fail-fast bootstrap with timeouts and pinned dependencies.
- Healthcheck covering both exposed ports.

## NOTICE

Version 2 switched the base from Alpine to Debian and added a Python environment,
which increased the image from about 600 MB to roughly 4 GB. If you only run MQL5
programs and do not need Python, version `1.1` of the upstream image is much smaller.
MetaTrader updates itself inside the prefix, so the image is not tied to a specific MT5 build.

## Requirements

- Docker with Compose v2.24 or newer (the compose files use an optional `env_file`).
- An x86_64/amd64 host. Wine i386 packages are installed inside the image.
- Several GB of free disk for the image and the persistent Wine prefix.

## Quick start

```bash
git clone https://github.com/davindakhrisna/cloud-quant
cd cloud-quant
cp .env.example .env
# edit .env and set CUSTOM_USER and PASSWORD
docker compose up -d --build
```

The first start downloads and installs Mono, MetaTrader 5 and Python inside the Wine prefix.
It usually takes 5 to 10 minutes. Follow progress with:

```bash
docker compose logs -f mt5
```

Then open <http://localhost:3000> and log in with the credentials from `.env`.

`docker compose ps` reports the container as `healthy` once KasmVNC and the Python bridge
are listening. A failing download or install is logged as `ERROR:` and stops the bootstrap
instead of leaving a container that looks healthy but is not.

On Windows, use the named-volume compose file instead of a bind mount:

```bash
docker compose -f docker-compose-windows.yaml up -d --build
```

### Using a published image

Tag pushes publish `ghcr.io/davindakhrisna/cloud-quant` (see [Building and publishing](#building-and-publishing)).
To use it, remove `build: .` from the compose service and set:

```yaml
image: ghcr.io/davindakhrisna/cloud-quant:latest
```

Or run it directly:

```bash
docker run -d --name mt5 \
  --env-file .env \
  -p 3000:3000 \
  -p 127.0.0.1:8001:8001 \
  -v "$PWD/config:/config" \
  ghcr.io/davindakhrisna/cloud-quant:latest
```

## Ports and network exposure

| Port | Service | Notes |
| :--: | :-- | :-- |
| 3000 | KasmVNC web desktop | HTTP basic auth from `CUSTOM_USER` / `PASSWORD`. |
| 8001 | mt5linux RPyC bridge | **No authentication.** Exposes the MetaTrader API and arbitrary Python execution inside the container. |

The compose files publish port 8001 on `127.0.0.1` only, so it is not reachable from other
machines by default. To use the Python API from your workstation, forward it over SSH:

```bash
ssh -L 8001:127.0.0.1:8001 user@your-server
```

Then point the client at `localhost:8001`.

If you need direct LAN access, change the port mapping in the compose file to `8001:8001`
**only on a trusted network**. Never expose port 8001 to the internet; on a remote server,
put it behind a VPN, Tailscale, or an SSH bastion. KasmVNC basic auth is a convenience,
not an internet-grade authentication layer.

## Python API

Install the client on the machine that will trade. Pin the same versions as the container:

```bash
pip install --no-deps 'mt5linux==0.1.9' 'rpyc==5.3.1' numpy
```

The pin matters: 0.1.10 fails to create its server directory on a fresh start, and 1.x replaced
this bridge with a different architecture.

```python
from mt5linux import MetaTrader5

mt5 = MetaTrader5(host='localhost', port=8001)
if not mt5.initialize():
    raise RuntimeError(f'initialize() failed: {mt5.last_error()}')

print(mt5.version())
mt5.shutdown()
```

The mt5linux default port is `18812`; this image uses `8001`.

MetaTrader must be logged in to a broker account in the web desktop before most API calls
succeed. Open a demo account on first use.

## Where to place MQ5 and EX5 files

The MQL5 directory lives in the persistent prefix:

```bash
config/.wine/drive_c/Program Files/MetaTrader 5/MQL5
```

Files placed there are available inside the container without a restart. Open MetaEditor
with the `IDE` button in the MetaTrader desktop.

## Configuration

Compose reads `.env` from the project directory. Copy `.env.example` and set the required
values. If `CUSTOM_USER` or `PASSWORD` is missing, compose stops with an error that says so.
Other variables in `.env` are passed to the container unchanged (for example `TZ`, `LC_ALL`,
`CUSTOM_PORT` or `DRINODE`).

| Variable | Default | Description |
| :-- | :-- | :-- |
| `CUSTOM_USER` | required | Web desktop username. |
| `PASSWORD` | required | Web desktop password. |
| `UID`, `GID` | `1000` | Ownership hints for `/config` on Linux bind mounts. |
| `MT5_CMD_OPTIONS` | empty | Extra arguments for `terminal64.exe` (see below). |
| `MT5_SERVER_PORT` | `8001` | RPyC port inside the container and on the host loopback. |
| `MT5_SERVER_HOST` | `0.0.0.0` | RPyC bind address inside the container. Keep `0.0.0.0` when using published ports. |

### MetaTrader 5 command line options

Use `MT5_CMD_OPTIONS` to pass arguments such as `/config:<path>`, `/login:<account>`, or tester
modes. The value is split on whitespace, so avoid paths containing spaces.

```yaml
services:
  mt5:
    environment:
      MT5_CMD_OPTIONS: '/config:C:\customized_for_tester_etc.ini /login:12345678'
```

You can also put `MT5_CMD_OPTIONS` in `.env`.
For the complete list of options, see the
[MetaTrader 5 documentation](https://www.metatrader5.com/en/terminal/help/start_advanced/start).

## Boot sequence

`/defaults/autostart` runs `/Metatrader/start.sh` as the desktop user. Every step checks
whether its result already exists, so restarts skip completed work:

1. Mono in the Wine prefix.
2. MetaTrader 5 installer, followed by a wait for `terminal64.exe`.
3. MetaTrader 5 launch with `MT5_CMD_OPTIONS`.
4. 64-bit Python 3.9 inside Wine.
5. Pinned Python packages inside Wine: `MetaTrader5`, `rpyc`, `plumbum`, `numpy`, `python-dateutil`.
6. Supervised `mt5linux` RPyC server, restarted if it exits.

The prefix is configured as Windows 11, which current MetaTrader protection expects.
Persistent state lives in `/config/.wine`. The Linux-side client (`mt5linux`, `rpyc`, `numpy`)
is installed at image build time, because the desktop user cannot write to system site-packages.
A Wine version change against an existing prefix is detected and logged; the prefix is never
deleted automatically.

## Troubleshooting

**Compose reports `required variable CUSTOM_USER is missing a value`**
Copy `.env.example` to `.env` and set the credentials.

**The container stays `starting` or becomes `unhealthy`**
Watch `docker compose logs -f mt5`. An `ERROR:` line identifies the failing step. Common
causes are outbound network restrictions to python.org, winehq.org, download.mql5.com or PyPI.

**`initialize()` returns `False`**
Open the web desktop on port 3000 and log in to a broker account. The terminal must be
running and logged in before the Python bridge can use it. An `IPC timeout` error means
the terminal is up but no account is logged in yet.

**Warning that the Wine prefix was created with a different Wine version**
If MetaTrader stops launching, back up the MQL5 folder and reset the prefix:

```bash
docker compose down
cp -a 'config/.wine/drive_c/Program Files/MetaTrader 5/MQL5' ./MQL5-backup
mv config/.wine config/.wine.bak
docker compose up -d
```

This re-downloads MetaTrader and the Python environment and loses broker logins in the prefix.

**Port 8001 is refused from another machine**
The bridge is published on host loopback. Use SSH forwarding, or change the compose mapping
on a trusted network.

**The bridge is listening but calls hang**
MetaTrader may be busy or showing a dialog. Check the desktop on port 3000.

**Rebuild after changing the image**
`docker compose up -d --build`.

## Building and publishing

```bash
docker build -t cloud-quant-mt5 .
```

Build arguments make the build reproducible without editing files:

| Argument | Default |
| :-- | :-- |
| `BASE_IMAGE` | `ghcr.io/linuxserver/baseimage-kasmvnc:debianbookworm` |
| `WINE_VERSIONS` | `wine-staging=11.10~bookworm-1` + matching `-amd64` / `-i386` packages |
| `MT5LINUX_VERSION` | `0.1.9` |
| `RPYC_VERSION` | `5.3.1` |
| `PLUMBUM_VERSION` | `1.7.0` |
| `NUMPY_VERSION` | `1.26.4` |

Wine is pinned to WineHQ staging 11.10 on purpose. Wine 11.0 stable and Wine 10.0
make MetaTrader report "A debugger has been found running in your system" with
current terminal builds (WineHQ bug 58043); the fix landed in Wine 11.6.
Override `WINE_VERSIONS` with the three matching versioned packages to test a
different branch, and verify that the terminal starts and the Python API connects.

The GitHub Actions workflow (`.github/workflows/docker-publish.yml`) runs on tag pushes and
manual dispatch, and publishes `ghcr.io/<owner>/<repo>` (lowercase) with:

- the pushed tag and its semver version, plus `latest` for tags;
- the branch name for manual runs.

Docker Hub is optional: set the repository variable `DOCKERHUB_IMAGE` (for example
`youruser/metatrader5_vnc`) and the `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` secrets.

## Security notes

- Port 8001 (RPyC) has no authentication. It exposes trading operations and arbitrary Python
  execution inside the Wine prefix. Keep it on loopback or a private network.
- Port 3000 is protected by basic auth. Terminate TLS in front of it for anything beyond a
  trusted network.
- `.env` is gitignored. Do not commit credentials.
- Treat `/config` as sensitive: it contains the Wine prefix, broker credentials and MQL5 code.

## Contributions

Feel free to contribute. Open an issue or create a pull request.

## License

This project is licensed under the terms of the [MIT license](https://opensource.org/license/mit/).

The [**KasmVNC**](https://github.com/kasmtech/KasmVNC) project is licensed under the
[GNU General Public License v2.0 (GPLv2)](https://www.gnu.org/licenses/old-licenses/gpl-2.0.en.html).
You can check the license details [here](https://github.com/kasmtech/KasmVNC/blob/master/LICENSE.TXT).

[**KasmVNC Base Image from LinuxServer**](https://github.com/linuxserver/docker-baseimage-kasmvnc)
is licensed under the GNU General Public License v3.0 (GPLv3). The license is available
[here](https://github.com/linuxserver/docker-baseimage-kasmvnc/blob/master/LICENSE).

## Acknowledgments

Acknowledgments to the [KasmVNC](https://github.com/kasmtech/KasmVNC) project,
[KasmVNC Base Image from LinuxServer](https://github.com/linuxserver/docker-baseimage-kasmvnc/tree/master),
the [mt5linux library](https://github.com/lucas-campagna/mt5linux), and any other project or
individual that contributed to this project.
