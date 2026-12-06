# Quant dashboard plugin

A Hermes dashboard plugin, not a fork. Hermes loads it at runtime from
HERMES_HOME/plugins/quant/dashboard/.

## Contract

- manifest.json declares the tab at /quant plus a header-right slot;
- dist/index.js is a plain IIFE using window.__HERMES_PLUGIN_SDK__;
- plugin_api.py is mounted at /api/plugins/quant/ and proxies to core.

## Theme

The plugin owns no palette. Every colour resolves from the dashboard's CSS
variables (var(--foreground), var(--card), var(--border), var(--primary),
var(--destructive), var(--muted-foreground)) and structure comes from SDK
components. Switching the Hermes theme repaints this tab with no code change.

Banned in dist/: hex colours, rgb()/rgba() literals, and named colours.
scripts/verify/check-theme.sh enforces that in CI.

## Data

Numbers come from core, never from Hermes state:

- GET /api/plugins/quant/state      -> core /api/state
- GET /api/plugins/quant/workspace  -> core /api/workspace
- GET /api/plugins/quant/summary    -> core /api/pnl
- GET /api/plugins/quant/macro-bias -> core /api/macro-bias
