/* PnL dashboard plugin.
 *
 * Theme contract: text uses the dashboard's semantic token classes
 * (text-text-primary / text-text-secondary), structure uses SDK components and
 * layout-only inline styles. There is no palette here, so switching the Hermes
 * theme repaints this tab untouched.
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

  var frame = {
    border: "1px solid var(--border, currentColor)",
    borderRadius: "8px",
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
    return h("div", { className: "text-text-primary", style: { padding: "16px" } }, children);
  }

  function StatusBand(props) {
    return h(
      "div",
      {
        style: {
          display: "flex", alignItems: "center", gap: "12px",
          padding: "14px 16px", marginBottom: "16px",
          border: frame.border, borderRadius: frame.borderRadius,
        },
      },
      h("span", {
        "aria-hidden": "true",
        style: {
          width: "10px", height: "10px", borderRadius: "50%",
          background: props.running ? "var(--primary, currentColor)" : "var(--destructive, currentColor)",
        },
      }),
      h("span", { style: { fontWeight: 600 } }, props.running ? "Live workspace" : "No live workspace"),
      h("span", { className: "text-text-secondary" },
        props.running ? props.workspace : "create and activate a workspace to start"),
    );
  }

  // React calls a component with one props object; positional parameters here
  // used to render the props object as a child (React error #31).
  function Metric(props) {
    var value = props.value;
    var hint = props.hint;
    return h(C.Card || "div", null,
      h(C.CardHeader || "div", null,
        h(C.CardTitle || "div", { className: "text-text-secondary", style: { fontSize: "13px" } },
          String(props.label))),
      h(C.CardContent || "div", null,
        h("div", { className: "text-text-primary", style: { fontSize: "24px", fontWeight: 600, fontVariantNumeric: "tabular-nums" } },
          String(value)),
        hint ? h("div", { className: "text-text-secondary", style: { fontSize: "12px" } }, String(hint)) : null));
  }

  function Field(props) {
    return h("label", {
      className: "text-text-secondary",
      style: { display: "flex", flexDirection: "column", gap: "4px", fontSize: "12px" },
    }, String(props.label), h("input", {
      className: "text-text-primary",
      value: props.value,
      onChange: function (event) { props.onChange(event.target.value); },
      style: {
        padding: "6px 8px", border: frame.border, borderRadius: "6px",
        background: "transparent", fontSize: "13px",
      },
    }));
  }

  function barAge(iso) {
    if (!iso) return "none";
    var minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
    if (!isFinite(minutes)) return "unknown";
    return minutes + "m ago" + (minutes > 180 ? " (stale)" : "");
  }

  var emptyDraft = {
    name: "", instrument: "BTCUSD", broker_symbol: "BTCUSDm", timeframe: "M15",
    start: "00:00", end: "23:59", wr: "55", rr: "2",
  };

  function PnlPage() {
    var state = useJson("/api/plugins/pnl/state");
    var pnl = useJson("/api/plugins/pnl/summary");
    var settings = useJson("/api/plugins/pnl/settings");
    var gate = useJson("/api/plugins/pnl/gate");
    var trades = useJson("/api/plugins/pnl/trades");
    var proposals = useJson("/api/plugins/pnl/proposals");
    var workspaces = useJson("/api/plugins/pnl/workspace-list");
    var metrics = useJson("/api/plugins/pnl/metrics");

    function activate(id) {
      SDK.fetchJSON("/api/plugins/pnl/workspaces/" + id + "/activate", { method: "POST" })
        .then(function () { setBump(bump[0] + 1); }).catch(function () {});
    }

    function decide(id, action) {
      SDK.fetchJSON("/api/plugins/pnl/proposals/" + id + "/" + action, { method: "POST" })
        .then(function () { setBump(bump[0] + 1); }).catch(function () {});
    }
    var bump = React.useState(0);
    var setBump = bump[1];
    var draft = React.useState(emptyDraft);
    var setDraft = draft[1];
    var showDraft = React.useState(false);
    var setShowDraft = showDraft[1];
    var notice = React.useState("");
    var setNotice = notice[1];

    function edit(field) {
      return function (value) {
        var next = Object.assign({}, draft[0]);
        next[field] = value;
        setDraft(next);
      };
    }

    function submitDraft() {
      var f = draft[0];
      var config = {
        instrument: f.instrument, broker_symbol: f.broker_symbol, timeframe: f.timeframe,
        session_start_utc: f.start, session_end_utc: f.end,
        target_wr: Number(f.wr), target_rr: Number(f.rr),
        strategy_family: "donchian-breakout",
      };
      SDK.fetchJSON("/api/plugins/pnl/workspaces", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: f.name || f.broker_symbol + " draft", created_by: "dashboard", config: config }),
      }).then(function (created) {
        setNotice("draft #" + created.id + " created; activate it when ready");
        setBump(bump[0] + 1);
      }).catch(function (err) { setNotice("failed: " + err); });
    }

    function toggleLive() {
      var allow = !(settings.data && settings.data.allow_live);
      SDK.fetchJSON("/api/plugins/pnl/settings/live", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ allow: allow }),
      }).then(function () { setBump(bump[0] + 1); }).catch(function () {});
    }

    var data = state.data;
    var summary = pnl.data;

    if (state.error) {
      return shell(h("div", { style: { color: "var(--destructive, currentColor)" } },
        "control plane unreachable: " + state.error));
    }
    if (!data) {
      return shell(h("div", { className: "text-text-secondary" }, "loading"));
    }

    var running = data.live_workspace_id > 0;
    var progress = data.gate_target ? Math.round((data.trades / data.gate_target) * 100) : 0;

    return shell([
      h(StatusBand, { key: "band", running: running, workspace: "workspace #" + data.live_workspace_id }),
      h("button", {
        key: "new-draft",
        type: "button",
        onClick: function () { setShowDraft(!showDraft[0]); },
        className: "text-text-secondary",
        style: { marginBottom: "16px", marginRight: "8px", padding: "8px 14px", cursor: "pointer",
                 border: frame.border, borderRadius: "6px", background: "transparent", fontSize: "13px" },
      }, showDraft[0] ? "Close new workspace" : "New workspace"),
      showDraft[0] ? h("div", {
        key: "draft-form",
        style: { marginBottom: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, display: "grid",
                 gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: "10px" },
      }, [
        h(Field, { key: "name", label: "Name", value: draft[0].name, onChange: edit("name") }),
        h(Field, { key: "inst", label: "Instrument", value: draft[0].instrument, onChange: edit("instrument") }),
        h(Field, { key: "sym", label: "Broker symbol", value: draft[0].broker_symbol, onChange: edit("broker_symbol") }),
        h(Field, { key: "tf", label: "Timeframe", value: draft[0].timeframe, onChange: edit("timeframe") }),
        h(Field, { key: "start", label: "Session start UTC", value: draft[0].start, onChange: edit("start") }),
        h(Field, { key: "end", label: "Session end UTC", value: draft[0].end, onChange: edit("end") }),
        h(Field, { key: "wr", label: "Target win rate %", value: draft[0].wr, onChange: edit("wr") }),
        h(Field, { key: "rr", label: "Target R:R", value: draft[0].rr, onChange: edit("rr") }),
        h("button", {
          key: "create", type: "button", onClick: submitDraft,
          className: "text-text-primary",
          style: { alignSelf: "end", padding: "8px 14px", cursor: "pointer", border: frame.border,
                   borderRadius: "6px", background: "transparent", fontSize: "13px" },
        }, "Create draft"),
      ]) : null,
      notice[0] ? h("div", { key: "notice", className: "text-text-secondary", style: { marginBottom: "12px" } }, notice[0]) : null,
      h("button", {
        key: "live",
        type: "button",
        onClick: toggleLive,
        className: "text-text-primary",
        style: {
          marginBottom: "16px", padding: "8px 14px", cursor: "pointer",
          border: frame.border, borderRadius: "6px", background: "transparent",
          fontSize: "13px",
        },
      }, "Live trading: " + (settings.data && settings.data.allow_live ? "ON" : "OFF")),
      h("div", {
        key: "metrics",
        style: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: "12px" },
      }, [
        h(Metric, { key: "eq", label: "Equity", value: data.equity.toFixed(2) }),
        h(Metric, { key: "pnl", label: "Day PnL", value: data.day_pnl.toFixed(2),
          hint: data.day_pnl < 0 ? "loss" : "gain" }),
        h(Metric, { key: "pos", label: "Open positions", value: String(data.open_positions) }),
        h(Metric, { key: "trades", label: "Gate progress",
          value: data.trades + "/" + data.gate_target, hint: progress + "% of the sample window" }),
      ]),
      metrics.data ? h("div", {
        key: "metrics",
        className: "text-text-secondary",
        style: { marginTop: "12px", fontSize: "12px" },
      }, "trades 24h " + metrics.data.trades_24h +
         " · last bar " + barAge(metrics.data.last_bar_at) +
         " · migrations " + metrics.data.migrations_applied +
         " · postmortems " + metrics.data.postmortems) : null,
      gate.data ? h("div", {
        key: "gate",
        style: { marginTop: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, fontSize: "13px" },
      }, [
        h("div", { key: "verdict", className: "text-text-primary", style: { fontWeight: 600 } },
          "Gate: " + (gate.data.pass ? "PASS" : "collecting") +
          " (" + gate.data.progress + "/" + gate.data.target + ")"),
        h("div", { key: "metrics", className: "text-text-secondary" },
          "expectancy " + gate.data.metrics.expectancy_r.toFixed(3) + "R · PF " +
          (isFinite(gate.data.metrics.profit_factor) ? gate.data.metrics.profit_factor.toFixed(2) : "inf") +
          " · max DD " + gate.data.metrics.max_drawdown_r.toFixed(1) + "R · last50 " +
          gate.data.metrics.last50_expectancy_r.toFixed(3) + "R"),
      ]) : null,
      workspaces.data && workspaces.data.workspaces.length > 1 ? h("div", {
        key: "workspaces",
        style: { marginTop: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, fontSize: "13px" },
      }, [
        h("div", { key: "title", className: "text-text-primary", style: { fontWeight: 600, marginBottom: "8px" } },
          "Workspaces"),
      ].concat(workspaces.data.workspaces.map(function (w) {
        return h("div", { key: w.id, style: { display: "flex", alignItems: "center", gap: "10px", padding: "3px 0" } }, [
          h("span", { key: "text", className: "text-text-secondary", style: { flex: 1 } },
            "#" + w.id + " " + w.name + " · " + w.symbol + " " + w.timeframe + " · " + w.status),
          w.status === "live" ? h("span", { key: "live", className: "text-text-primary" }, "live")
            : h("button", { key: "activate", type: "button", className: "text-text-primary",
              onClick: function () { activate(w.id); },
              style: { padding: "4px 10px", cursor: "pointer", border: frame.border, borderRadius: "6px", background: "transparent" } }, "Activate"),
        ]);
      }))) : null,
      proposals.data && proposals.data.proposals.length ? h("div", {
        key: "proposals",
        style: { marginTop: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, fontSize: "13px" },
      }, [
        h("div", { key: "title", className: "text-text-primary", style: { fontWeight: 600, marginBottom: "8px" } },
          "Quarantined proposals"),
      ].concat(proposals.data.proposals.map(function (p) {
        var params = (p.config && p.config.params) || {};
        var oos = (p.metrics && p.metrics.out_of_sample) || {};
        return h("div", { key: p.id, style: { display: "flex", alignItems: "center", gap: "10px", padding: "4px 0" } }, [
          h("span", { key: "text", className: "text-text-secondary", style: { flex: 1 } },
            "lookback " + params.lookback + " · ATR " + params.stop_atr + " · RR " + params.reward_ratio +
            " · OOS " + Number(oos.expectancy_r || 0).toFixed(3) + "R"),
          h("button", { key: "promote", type: "button", className: "text-text-primary",
            onClick: function () { decide(p.id, "promote"); },
            style: { padding: "4px 10px", cursor: "pointer", border: frame.border, borderRadius: "6px", background: "transparent" } }, "Promote"),
          h("button", { key: "reject", type: "button", className: "text-text-secondary",
            onClick: function () { decide(p.id, "reject"); },
            style: { padding: "4px 10px", cursor: "pointer", border: frame.border, borderRadius: "6px", background: "transparent" } }, "Reject"),
        ]);
      }))) : null,
      trades.data && trades.data.trades.length ? h("div", {
        key: "trades",
        style: { marginTop: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, fontSize: "13px" },
      }, [
        h("div", { key: "title", className: "text-text-primary", style: { fontWeight: 600, marginBottom: "8px" } },
          "Recent trades"),
      ].concat(trades.data.trades.slice(0, 5).map(function (t) {
        return h("div", { key: t.ticket, className: "text-text-secondary", style: { padding: "2px 0" } },
          t.side + " " + t.symbol + " · " + Number(t.r_multiple).toFixed(2) + "R · " + t.exit_reason);
      }))) : null,
      summary ? h("div", {
        key: "costs",
        className: "text-text-secondary",
        style: { marginTop: "16px", padding: "12px 16px", border: frame.border,
                 borderRadius: frame.borderRadius, fontSize: "13px" },
      }, "Fills " + summary.trades + " · volume " + summary.volume +
         " · commission " + summary.commission + " · swap " + summary.swap) : null,
    ]);
  }

  function HeaderPeek() {
    var state = useJson("/api/plugins/pnl/state");
    if (!state.data) return null;
    var data = state.data;
    return h("span", {
      className: "text-text-secondary",
      style: { fontSize: "12px", fontVariantNumeric: "tabular-nums" },
      title: "Equity / day PnL",
    }, data.equity.toFixed(2) + " / " + (data.day_pnl >= 0 ? "+" : "") + data.day_pnl.toFixed(2));
  }

  window.__HERMES_PLUGINS__.register("pnl", PnlPage);
  if (window.__HERMES_PLUGINS__.registerSlot) {
    window.__HERMES_PLUGINS__.registerSlot("pnl", "header-right", HeaderPeek);
  }
})();