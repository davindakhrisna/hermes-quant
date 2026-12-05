# PnL dashboard plugin

A Hermes dashboard plugin, not a fork. Hermes loads it at runtime from
HERMES_HOME/plugins/pnl/dashboard/.

## Contract

- manifest.json declares the tab at /pnl plus a header-right slot;
- dist/index.js is a plain IIFE using window.__HERMES_PLUGIN_SDK__;
- plugin_api.py is mounted at /api/plugins/pnl/ and proxies to core.

## Theme

The plugin owns no palette. Every colour resolves from the dashboard's CSS
variables (var(--foreground), var(--card), var(--border), var(--primary),
var(--destructive), var(--muted-foreground)) and structure comes from SDK
components. Switching the Hermes theme repaints this tab with no code change.

Banned in dist/: hex colours, rgb()/rgba() literals, and named colours.
scripts/check-theme.sh enforces that in CI.

## Data

Numbers come from core, never from Hermes state:

- GET /api/plugins/pnl/state   -> core /api/state
- GET /api/plugins/pnl/summary -> core /api/pnl
