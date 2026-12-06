/* PnL dashboard plugin.
 *
 * Design contract: this tab uses the dashboard's own tokens and layout
 * language. No cards, borders, radii or palette of its own; text colours come
 * from the semantic classes text-text-primary / text-text-secondary.
 */
(function () {
	"use strict";

	var SDK = window.__HERMES_PLUGIN_SDK__;
	if (!SDK || !SDK.React || !window.__HERMES_PLUGINS__) {
		return;
	}

	var React = SDK.React;
	var h = React.createElement;

	var POLL_MS = 5000;

	function useJson(path, rev) {
		var state = React.useState({ data: null, error: null });
		var value = state[0];
		var setValue = state[1];

		React.useEffect(
			function () {
				var alive = true;
				function tick() {
					SDK.fetchJSON(path)
						.then(function (data) {
							if (alive) setValue({ data: data, error: null });
						})
						.catch(function (err) {
							if (alive) setValue({ data: null, error: String(err) });
						});
				}
				tick();
				var handle = setInterval(tick, POLL_MS);
				return function () {
					alive = false;
					clearInterval(handle);
				};
			},
			[path, rev],
		);

		return value;
	}

	function shell(children) {
		return h(
			"div",
			{
				className: "text-text-primary",
				style: {
					padding: "20px 24px",
					display: "flex",
					flexDirection: "column",
					gap: "20px",
				},
			},
			children,
		);
	}

	function actionButton(label, onClick, key) {
		return h(
			"button",
			{
				key: key,
				type: "button",
				onClick: onClick,
				className: "text-text-secondary",
				style: {
					background: "transparent",
					border: "none",
					padding: "2px 0",
					cursor: "pointer",
					fontSize: "12px",
					letterSpacing: "0.08em",
					textTransform: "uppercase",
				},
			},
			label,
		);
	}

	function Metric(props) {
		return h(
			"div",
			{
				style: {
					flex: "1 1 160px",
					minWidth: "150px",
					display: "flex",
					flexDirection: "column",
					gap: "6px",
				},
			},
			h(
				"div",
				{
					className: "text-text-secondary",
					style: {
						fontSize: "11px",
						letterSpacing: "0.08em",
						textTransform: "uppercase",
					},
				},
				String(props.label),
			),
			h(
				"div",
				{
					className: "text-text-primary",
					style: {
						fontSize: "30px",
						fontWeight: 500,
						lineHeight: 1,
						fontVariantNumeric: "tabular-nums",
					},
				},
				String(props.value),
			),
			props.hint
				? h(
						"div",
						{ className: "text-text-secondary", style: { fontSize: "12px" } },
						String(props.hint),
					)
				: null,
		);
	}

	function SectionTitle(props) {
		return h(
			"div",
			{
				className: "text-text-secondary",
				style: {
					fontSize: "11px",
					letterSpacing: "0.08em",
					textTransform: "uppercase",
					marginBottom: "10px",
				},
			},
			String(props.children),
		);
	}

	function Field(props) {
		return h(
			"label",
			{
				className: "text-text-secondary",
				style: {
					display: "flex",
					flexDirection: "column",
					gap: "4px",
					fontSize: "11px",
					letterSpacing: "0.08em",
					textTransform: "uppercase",
				},
			},
			String(props.label),
			h("input", {
				value: props.value,
				onChange: function (event) {
					props.onChange(event.target.value);
				},
				className: "text-text-primary",
				style: {
					background: "transparent",
					border: "none",
					borderBottom: "1px solid var(--border, currentColor)",
					padding: "4px 0",
					fontSize: "14px",
				},
			}),
		);
	}

	function barAge(iso) {
		if (!iso) return "none";
		var minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
		if (!isFinite(minutes)) return "unknown";
		return minutes + "m ago" + (minutes > 180 ? " (stale)" : "");
	}

	var emptyDraft = {
		name: "",
		instrument: "BTCUSD",
		broker_symbol: "BTCUSDm",
		timeframe: "M15",
		family: "dv-zscore-regime",
		start: "00:00",
		end: "00:00",
		wr: "50",
		rr: "1.8",
		dd: "10",
	};

	function PnlPage() {
		var bump = React.useState(0);
		var rev = bump[0];
		var setBump = bump[1];

		var state = useJson("/api/plugins/pnl/state", rev);
		var settings = useJson("/api/plugins/pnl/settings", rev);
		var gate = useJson("/api/plugins/pnl/gate", rev);
		var trades = useJson("/api/plugins/pnl/trades", rev);
		var cycles = useJson("/api/plugins/pnl/cycles", rev);
		var workspaces = useJson("/api/plugins/pnl/workspace-list", rev);
		var metrics = useJson("/api/plugins/pnl/metrics", rev);
		var positions = useJson("/api/plugins/pnl/positions", rev);
		var macro = useJson("/api/plugins/pnl/macro-bias?instrument=BTCUSD", rev);

		var draft = React.useState(emptyDraft);
		var setDraft = draft[1];
		var showDraft = React.useState(false);
		var setShowDraft = showDraft[1];
		var notice = React.useState("");
		var setNotice = notice[1];

		function reload() {
			setBump(function (n) {
				return n + 1;
			});
		}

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
				instrument: f.instrument,
				broker_symbol: f.broker_symbol,
				timeframe: f.timeframe,
				session_start_utc: f.start,
				session_end_utc: f.end,
				target_wr: Number(f.wr),
				target_rr: Number(f.rr),
				daily_dd_pct: Number(f.dd),
				strategy_family: f.family || "donchian-breakout",
			};
			SDK.fetchJSON("/api/plugins/pnl/workspaces", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({
					name: f.name || f.broker_symbol + " draft",
					created_by: "dashboard",
					config: config,
				}),
			})
				.then(function (created) {
					setNotice("draft #" + created.id + " created");
					reload();
				})
				.catch(function (err) {
					setNotice("failed: " + err);
				});
		}

		function toggleLive() {
			var allow = !(settings.data && settings.data.allow_live);
			SDK.fetchJSON("/api/plugins/pnl/settings/live", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({ allow: allow }),
			})
				.then(reload)
				.catch(function (err) {
					setNotice("live toggle failed: " + err);
				});
		}

		function toggleHalt(currentlyHalted) {
			var endpoint = currentlyHalted
				? "/api/plugins/pnl/resume"
				: "/api/plugins/pnl/halt";
			var body = currentlyHalted ? {} : { reason: "manual dashboard halt" };
			SDK.fetchJSON(endpoint, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify(body),
			})
				.then(function () {
					setNotice(currentlyHalted ? "trading resumed" : "account halted");
					reload();
				})
				.catch(function (err) {
					setNotice("halt/resume failed: " + err);
				});
		}

		function explain(err) {
			var text = String(err);
			if (text.indexOf("open positions") >= 0) {
				return "open positions are still running — use Flatten account first";
			}
			return text;
		}

		function activate(id) {
			SDK.fetchJSON("/api/plugins/pnl/workspaces/" + id + "/activate", {
				method: "POST",
			})
				.then(function () {
					setNotice("");
					reload();
				})
				.catch(function (err) {
					setNotice("activate failed: " + explain(err));
				});
		}

		function removeWorkspace(id) {
			SDK.fetchJSON("/api/plugins/pnl/workspaces/" + id, { method: "DELETE" })
				.then(function () {
					setNotice("");
					reload();
				})
				.catch(function (err) {
					setNotice("delete failed: " + explain(err));
				});
		}

		function flatten() {
			SDK.fetchJSON("/api/plugins/pnl/positions/close-all", { method: "POST" })
				.then(function (result) {
					setNotice("closed " + result.closed + " position(s)");
					reload();
				})
				.catch(function (err) {
					setNotice("flatten failed: " + String(err));
				});
		}

		var data = state.data;
		if (state.error) {
			return shell(
				h(
					"div",
					{ className: "text-text-secondary" },
					"control plane unreachable: " + state.error,
				),
			);
		}
		if (!data) {
			return shell(h("div", { className: "text-text-secondary" }, "loading"));
		}

		var running = data.live_workspace_id > 0;
		var progress = data.gate_target
			? Math.round((data.trades / data.gate_target) * 100)
			: 0;

		var blocks = [
			h(
				"div",
				{
					key: "status",
					style: { display: "flex", alignItems: "baseline", gap: "12px" },
				},
				h("span", {
					"aria-hidden": "true",
					style: {
						width: "8px",
						height: "8px",
						borderRadius: "50%",
						background: running
							? "var(--primary, currentColor)"
							: "var(--destructive, currentColor)",
					},
				}),
				h(
					"span",
					{ className: "text-text-primary", style: { fontWeight: 500 } },
					running
						? "Live workspace #" + data.live_workspace_id
						: "No live workspace",
				),
				h(
					"span",
					{ className: "text-text-secondary", style: { fontSize: "12px" } },
					data.halted ? "halted" : "trading enabled",
				),
			),

			h(
				"div",
				{
					key: "actions",
					style: { display: "flex", gap: "20px", flexWrap: "wrap" },
				},
				actionButton(
					showDraft[0] ? "Close new workspace" : "New workspace",
					function () {
						setShowDraft(!showDraft[0]);
					},
					"new",
				),
				actionButton(
					"Live trading: " +
						(settings.data && settings.data.allow_live ? "on" : "off"),
					toggleLive,
					"live",
				),
				actionButton(
					data.halted ? "Resume trading" : "Halt trading",
					function () {
						toggleHalt(data.halted);
					},
					"halt",
				),
				actionButton("Flatten account", flatten, "flatten"),
			),

			notice[0]
				? h(
						"div",
						{
							key: "notice",
							className: "text-text-secondary",
							style: { fontSize: "12px" },
						},
						notice[0],
					)
				: null,

			showDraft[0]
				? h(
						"div",
						{
							key: "draft",
							style: {
								display: "flex",
								flexWrap: "wrap",
								gap: "16px",
								alignItems: "flex-end",
							},
						},
						[
							h(Field, {
								key: "name",
								label: "Name",
								value: draft[0].name,
								onChange: edit("name"),
							}),
							h(Field, {
								key: "inst",
								label: "Instrument",
								value: draft[0].instrument,
								onChange: edit("instrument"),
							}),
							h(Field, {
								key: "sym",
								label: "Broker symbol",
								value: draft[0].broker_symbol,
								onChange: edit("broker_symbol"),
							}),
							h(Field, {
								key: "tf",
								label: "Timeframe",
								value: draft[0].timeframe,
								onChange: edit("timeframe"),
							}),
							h(Field, {
								key: "fam",
								label: "Strategy family",
								value: draft[0].family,
								onChange: edit("family"),
							}),
							h(Field, {
								key: "start",
								label: "Session start UTC",
								value: draft[0].start,
								onChange: edit("start"),
							}),
							h(Field, {
								key: "end",
								label: "Session end UTC",
								value: draft[0].end,
								onChange: edit("end"),
							}),
							h(Field, {
								key: "wr",
								label: "Target win rate %",
								value: draft[0].wr,
								onChange: edit("wr"),
							}),
							h(Field, {
								key: "rr",
								label: "Target R:R",
								value: draft[0].rr,
								onChange: edit("rr"),
							}),
							h(Field, {
								key: "dd",
								label: "Daily DD % (max 20)",
								value: draft[0].dd,
								onChange: edit("dd"),
							}),
							actionButton("Create draft", submitDraft, "create"),
						],
					)
				: null,

			h(
				"div",
				{
					key: "metrics-row",
					style: { display: "flex", flexWrap: "wrap", gap: "32px" },
				},
				[
					h(Metric, {
						key: "equity",
						label: "Equity",
						value: data.equity.toFixed(2),
					}),
					h(Metric, {
						key: "day",
						label: "Day PnL",
						value: data.day_pnl.toFixed(2),
						hint: data.day_pnl < 0 ? "loss" : "gain",
					}),
					h(Metric, {
						key: "open",
						label: "Open positions",
						value: String(data.open_positions),
					}),
					h(Metric, {
						key: "gate",
						label: "Gate progress",
						value: data.trades + "/" + data.gate_target,
						hint: progress + "% of the sample window",
					}),
				],
			),

			metrics.data
				? h(
						"div",
						{
							key: "meta",
							className: "text-text-secondary",
							style: { fontSize: "12px" },
						},
						"trades 24h " +
							metrics.data.trades_24h +
							" · last bar " +
							barAge(metrics.data.last_bar_at) +
							" · migrations " +
							metrics.data.migrations_applied +
							" · db " +
							(metrics.data.db_connections ?? "?") +
							" · postmortems " +
							metrics.data.postmortems,
					)
				: null,

			gate.data
				? h("div", { key: "gate-block" }, [
						h(SectionTitle, { key: "title" }, "Gate"),
						h(
							"div",
							{
								key: "verdict",
								className: "text-text-primary",
								style: { fontSize: "14px", marginBottom: "4px" },
							},
							(gate.data.pass ? "PASS" : "collecting") +
								" · " +
								gate.data.progress +
								"/" +
								gate.data.target,
						),
						h(
							"div",
							{
								key: "metrics",
								className: "text-text-secondary",
								style: { fontSize: "12px" },
							},
							"expectancy " +
								gate.data.metrics.expectancy_r.toFixed(3) +
								"R · PF " +
								(isFinite(gate.data.metrics.profit_factor)
									? gate.data.metrics.profit_factor.toFixed(2)
									: "inf") +
								" · max DD " +
								gate.data.metrics.max_drawdown_r.toFixed(1) +
								"R · last50 " +
								gate.data.metrics.last50_expectancy_r.toFixed(3) +
								"R",
						),
					])
				: null,

			cycles.data && cycles.data.cycles.length
				? h(
						"div",
						{ key: "cycles" },
						[h(SectionTitle, { key: "title" }, "Improvement cycles")].concat(
							cycles.data.cycles.slice(0, 5).map(function (c) {
								return h(
									"div",
									{
										key: "c" + c.id,
										className: "text-text-secondary",
										style: { padding: "3px 0", fontSize: "12px" },
									},
									"#" +
										c.id +
										" · win " +
										Number(c.win_rate).toFixed(1) +
										"% < target " +
										Number(c.target_wr).toFixed(1) +
										"% · sample " +
										c.sample_size +
										" · promoted workspace " +
										(c.created_workspace_id || "-"),
								);
							}),
						),
					)
				: null,

			macro.data
				? h("div", { key: "macro-block" }, [
						h(SectionTitle, { key: "title" }, "Macro Bias & Regime"),
						h(
							"div",
							{
								key: "macro-line",
								className: "text-text-primary",
								style: { fontSize: "13px", marginBottom: "2px" },
							},
							macro.data.instrument +
								" · bias " +
								Number(macro.data.directional_bias || 0).toFixed(2) +
								" · regime " +
								(macro.data.regime || "unknown") +
								" · VSI " +
								(macro.data.vsi_regime || "normal") +
								" · conf " +
								Math.round(Number(macro.data.confidence || 0) * 100) +
								"%" +
								(macro.data.stale ? " (stale)" : ""),
						),
						macro.data.rationale
							? h(
									"div",
									{
										key: "macro-why",
										className: "text-text-secondary",
										style: { fontSize: "12px" },
									},
									String(macro.data.rationale),
								)
							: null,
					])
				: null,

			positions.data &&
			positions.data.positions &&
			positions.data.positions.length
				? h(
						"div",
						{ key: "positions" },
						[h(SectionTitle, { key: "title" }, "Open Positions")].concat(
							positions.data.positions.map(function (p) {
								return h(
									"div",
									{
										key: "p" + p.ticket,
										className: "text-text-secondary",
										style: { padding: "3px 0", fontSize: "12px" },
									},
									"#" +
										p.ticket +
										" · " +
										p.symbol +
										" · vol " +
										p.volume +
										" · SL " +
										(p.sl || "-") +
										" · TP " +
										(p.tp || "-") +
										" · PnL " +
										Number(p.profit || 0).toFixed(2),
								);
							}),
						),
					)
				: null,

			workspaces.data && workspaces.data.workspaces.length > 0
				? h(
						"div",
						{ key: "workspaces" },
						[h(SectionTitle, { key: "title" }, "Workspaces")].concat(
							workspaces.data.workspaces.map(function (w) {
								return h(
									"div",
									{
										key: "w" + w.id,
										style: {
											display: "flex",
											alignItems: "baseline",
											gap: "16px",
											padding: "4px 0",
										},
									},
									[
										h(
											"span",
											{
												key: "text",
												className: "text-text-secondary",
												style: { flex: 1, fontSize: "12px" },
											},
											"#" +
												w.id +
												" " +
												w.name +
												" · " +
												w.symbol +
												" " +
												w.timeframe +
												" · " +
												(w.strategy_family || "") +
												" · dd " +
												w.daily_dd_pct +
												"% · " +
												w.status +
												" (" +
												(w.created_by || "") +
												")",
										),
										w.status === "live"
											? h(
													"span",
													{
														key: "live",
														className: "text-text-primary",
														style: { fontSize: "12px" },
													},
													"live",
												)
											: h(
													"span",
													{
														key: "actions",
														style: {
															display: "inline-flex",
															gap: "24px",
															marginLeft: "10px",
														},
													},
													[
														actionButton(
															"Activate",
															function () {
																activate(w.id);
															},
															"act" + w.id,
														),
														actionButton(
															"Delete",
															function () {
																removeWorkspace(w.id);
															},
															"del" + w.id,
														),
													],
												),
									],
								);
							}),
						),
					)
				: null,

			trades.data && trades.data.trades.length
				? h(
						"div",
						{ key: "trades" },
						[h(SectionTitle, { key: "title" }, "Recent trades")].concat(
							trades.data.trades.slice(0, 10).map(function (t) {
								return h(
									"div",
									{
										key: "t" + t.ticket,
										className: "text-text-secondary",
										style: { padding: "3px 0", fontSize: "12px" },
									},
									t.side +
										" " +
										t.symbol +
										" · " +
										Number(t.r_multiple).toFixed(2) +
										"R · " +
										t.exit_reason,
								);
							}),
						),
					)
				: null,
		];

		return shell(blocks);
	}

	function HeaderPeek() {
		var state = useJson("/api/plugins/pnl/state");
		if (!state.data) return null;
		var data = state.data;
		return h(
			"span",
			{
				className: "text-text-secondary",
				style: { fontSize: "12px", fontVariantNumeric: "tabular-nums" },
				title: "Equity / day PnL",
			},
			data.equity.toFixed(2) +
				" / " +
				(data.day_pnl >= 0 ? "+" : "") +
				data.day_pnl.toFixed(2),
		);
	}

	window.__HERMES_PLUGINS__.register("pnl", PnlPage);
	if (window.__HERMES_PLUGINS__.registerSlot) {
		window.__HERMES_PLUGINS__.registerSlot("pnl", "header-right", HeaderPeek);
	}
})();
