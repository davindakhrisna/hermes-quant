/* PnL dashboard plugin.
 *
 * Theme contract: every colour comes from the dashboard's own CSS variables
 * (var(--foreground), var(--card), ...) through inline styles, and structure
 * comes from the SDK components. There is no palette in this file, so a theme
 * switch in Hermes repaints this tab with no change here.
 */
(function () {
  "use strict";

  var SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !SDK.React || !window.__HERMES_PLUGINS__) {
    return;
  }

  var React = SDK.React;
  var h = React.createElement;
  var C = SDK.components || {};

  var poll = { ms: 5000 };

  function assign(target) {
    for (var i = 1; i < arguments.length; i += 1) {
      var source = arguments[i];
      if (!source) continue;
      for (var key in source) {
        if (Object.prototype.hasOwnProperty.call(source, key)) target[key] = source[key];
      }
    }
    return target;
  }

  var tokens = {
    color: "var(--foreground, currentColor)",
    muted: "var(--muted-foreground, currentColor)",
    card: "var(--card, transparent)",
    border: "var(--border, currentColor)",
    danger: "var(--destructive, currentColor)",
    accent: "var(--primary, currentColor)",
  };

  function useJson(path) {
    var state = React.useState({ data: null, error: null });
    var value = state[0];
    var setValue = state[1];

    React.useEffect(function () {
      var alive = true;
      function tick() {
        SDK.fetchJSON(path)
          .then(function (data) { if (alive) setValue({ data: data, error: null }); })
          .catch(function (err) { if (alive) setValue({ data: null, error: String(err) }); });
      }
      tick();
      var handle = setInterval(tick, poll.ms);
      return function () { alive = false; clearInterval(handle); };
    }, [path]);

    return value;
  }

  function shell(children) {
    return h("div", { style: { padding: "16px", color: tokens.color } }, children);
  }

  function StatusBand(props) {
    var running = props.running;
    return h(
      "div",
      {
        style: assign({
          display: "flex", alignItems: "center", gap: "12px",
          padding: "14px 16px", marginBottom: "16px",
          border: "1px solid " + tokens.border, borderRadius: "8px",
          background: tokens.card,
        }),
      },
      h("span", {
        "aria-hidden": "true",
        style: {
          width: "10px", height: "10px", borderRadius: "50%",
          background: running ? tokens.accent : tokens.danger,
        },
      }),
      h("span", { style: { fontWeight: 600 } }, running ? "Live workspace" : "No live workspace"),
      h("span", { style: { color: tokens.muted } },
        running ? props.workspace : "create and activate a workspace to start"),
    );
  }

  // React calls a component with a single props object; this must not be read
  // as positional arguments or the props object lands in the tree as a child.
  function Metric(props) {
    var label = props.label;
    var value = props.value;
    var hint = props.hint;
    return h(C.Card || "div", { style: { border: "1px solid " + tokens.border, background: tokens.card } },
      h(C.CardHeader || "div", null, h(C.CardTitle || "div", { style: { fontSize: "13px", color: tokens.muted } }, String(label))),
      h(C.CardContent || "div", null,
        h("div", { style: { fontSize: "24px", fontWeight: 600, fontVariantNumeric: "tabular-nums" } }, String(value)),
        hint ? h("div", { style: { fontSize: "12px", color: tokens.muted } }, String(hint)) : null));
  }

  function PnlPage() {
    var state = useJson("/api/plugins/pnl/state");
    var pnl = useJson("/api/plugins/pnl/summary");
    var settings = useJson("/api/plugins/pnl/settings");
    var refresh = React.useState(0);
    var setRefresh = refresh[1];

    function toggleLive() {
      var allow = !(settings.data && settings.data.allow_live);
      SDK.fetchJSON("/api/plugins/pnl/settings/live", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ allow: allow }),
      }).then(function () { setRefresh(refresh[0] + 1); }).catch(function () {});
    }
    var data = state.data;
    var summary = pnl.data;

    if (state.error) {
      return shell(h("div", { style: { color: tokens.danger } }, "control plane unreachable: " + state.error));
    }
    if (!data) {
      return shell(h("div", { style: { color: tokens.muted } }, "loading"));
    }

    var running = data.live_workspace_id > 0;
    var progress = data.gate_target ? Math.round((data.trades / data.gate_target) * 100) : 0;

    return shell([
      h(StatusBand, { key: "band", running: running, workspace: "workspace #" + data.live_workspace_id }),
      h("button", {
        key: "live",
        type: "button",
        onClick: toggleLive,
        style: {
          marginBottom: "16px", padding: "8px 14px", cursor: "pointer",
          border: "1px solid " + tokens.border, borderRadius: "6px",
          background: tokens.card, color: tokens.color, fontSize: "13px",
        },
      }, "Live trading: " + (settings.data && settings.data.allow_live ? "ON" : "OFF")),
      h("div", {
        key: "metrics",
        style: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "12px" },
      }, [
        h(Metric, { key: "eq", label: "Equity", value: data.equity.toFixed(2) }, null),
        h(Metric, { key: "pnl", label: "Day PnL", value: data.day_pnl.toFixed(2) },
          data.day_pnl < 0 ? "loss" : "gain"),
        h(Metric, { key: "pos", label: "Open positions", value: String(data.open_positions) }, null),
        h(Metric, { key: "trades", label: "Gate progress",
          value: data.trades + "/" + data.gate_target }, progress + "% of the sample window"),
      ]),
      summary ? h("div", {
        key: "costs",
        style: { marginTop: "16px", padding: "12px 16px", border: "1px solid " + tokens.border,
                 borderRadius: "8px", color: tokens.muted, fontSize: "13px" },
      }, "Fills " + summary.trades + " · volume " + summary.volume +
         " · commission " + summary.commission + " · swap " + summary.swap) : null,
    ]);
  }

  function HeaderPeek() {
    var state = useJson("/api/plugins/pnl/state");
    if (!state.data) return null;
    var data = state.data;
    return h("span", {
      style: { fontSize: "12px", color: tokens.muted, fontVariantNumeric: "tabular-nums" },
      title: "Equity / day PnL",
    }, data.equity.toFixed(2) + " / " + (data.day_pnl >= 0 ? "+" : "") + data.day_pnl.toFixed(2));
  }

  window.__HERMES_PLUGINS__.register("pnl", PnlPage);
  if (window.__HERMES_PLUGINS__.registerSlot) {
    window.__HERMES_PLUGINS__.registerSlot("pnl", "header-right", HeaderPeek);
  }
})();