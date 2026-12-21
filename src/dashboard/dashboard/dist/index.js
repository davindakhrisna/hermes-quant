/* Quant control center dashboard plugin.
 *
 * Theme contract: zero hardcoded colors or palettes; relies exclusively on
 * Hermes dashboard CSS variables (var(--...)) and semantic classes
 * text-text-primary / text-text-secondary.
 */
(function () {
	"use strict";

	function createQuantDashboard(SDK) {
		var React = SDK.React;
		var h = React.createElement;
		var API = "/api/plugins/quant";
		var POLL_MS = 5000;

		var INSTRUMENTS = [
			{ tag: "BTCUSD", defaultSymbol: "BTCUSDm", start: "00:00", end: "00:00" },
			{ tag: "USTEC", defaultSymbol: "USTECm", start: "13:30", end: "20:00" },
			{ tag: "XAUUSD", defaultSymbol: "XAUUSDm", start: "07:00", end: "20:00" },
		];
		var TIMEFRAMES = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"];
		var FAMILIES = [
			{ id: "dv-zscore-regime", label: "DV-ZScore Regime (VSI adaptive)" },
			{ id: "htf-trend-pullback", label: "HTF Trend Pullback (KDAS AVWAP)" },
			{ id: "donchian-breakout", label: "Donchian Breakout" },
			{ id: "mean-reversion", label: "Mean Reversion (Z-Score)" },
			{ id: "scalp-momentum", label: "Scalp Momentum (EMA cross)" },
		];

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

		function fmtNum(v, decimals) {
			if (v === null || v === undefined || v === "") return "-";
			var n = Number(v);
			if (!isFinite(n)) return "-";
			return n.toFixed(decimals === undefined ? 2 : decimals);
		}

		function fmtSigned(v, decimals, suffix) {
			if (v === null || v === undefined || v === "") return "-";
			var n = Number(v);
			if (!isFinite(n)) return "-";
			return (
				(n > 0 ? "+" : "") +
				n.toFixed(decimals === undefined ? 2 : decimals) +
				(suffix || "")
			);
		}

		function barAge(iso) {
			if (!iso) return "No bars yet";
			var sec = Math.max(
				0,
				Math.round((Date.now() - new Date(iso).getTime()) / 1000),
			);
			if (!isFinite(sec)) return "Unknown";
			if (sec < 120) return sec + "s ago";
			var min = Math.round(sec / 60);
			return min + "m ago" + (min > 60 ? " (stale)" : "");
		}

		function shortUtc(iso) {
			if (!iso) return "-";
			return String(iso).replace("T", " ").replace("Z", " UTC").slice(0, 20);
		}

		function explainError(err) {
			var text = String(err);
			if (text.indexOf("open positions") >= 0) {
				return "Close open positions first before switching or deleting workspaces.";
			}
			return text;
		}

		function KpiCard(props) {
			return h(
				"div",
				{ className: "q-kpi" },
				h("div", { className: "q-kpi-label text-text-secondary" }, props.label),
				h("div", { className: "q-kpi-val text-text-primary" }, props.value),
				props.sub
					? h("div", { className: "q-kpi-sub text-text-secondary" }, props.sub)
					: null,
			);
		}

		function KvRow(props) {
			return h("div", { key: props.k, className: "q-kv-row" }, [
				h(
					"span",
					{ key: props.k + "-l", className: "text-text-secondary" },
					props.label,
				),
				h(
					"span",
					{ key: props.k + "-v", className: "q-num text-text-primary" },
					String(props.value),
				),
			]);
		}

		var initialDraft = {
			name: "",
			instrument: "BTCUSD",
			broker_symbol: "BTCUSDm",
			timeframe: "M15",
			family: "dv-zscore-regime",
			start: "00:00",
			end: "00:00",
			wr: "48",
			rr: "1.8",
			dd: "5",
		};

		function QuantPage() {
			var bumpState = React.useState(0);
			var rev = bumpState[0];
			var setRev = bumpState[1];

			var tabState = React.useState("overview");
			var activeTab = tabState[0];
			var setActiveTab = tabState[1];

			var macroInstState = React.useState("BTCUSD");
			var macroInst = macroInstState[0];
			var setMacroInst = macroInstState[1];

			var draftState = React.useState(initialDraft);
			var draft = draftState[0];
			var setDraft = draftState[1];

			var showCreateState = React.useState(false);
			var showCreate = showCreateState[0];
			var setShowCreate = showCreateState[1];

			var confirmActionState = React.useState("");
			var confirmAction = confirmActionState[0];
			var setConfirmAction = confirmActionState[1];

			var windowEditState = React.useState(null);
			var windowEdit = windowEditState[0];
			var setWindowEdit = windowEditState[1];
			var windowBusyState = React.useState(false);
			var windowBusy = windowBusyState[0];
			var setWindowBusy = windowBusyState[1];

			var noticeState = React.useState({ text: "", danger: false });
			var notice = noticeState[0];
			var setNotice = noticeState[1];

			var state = useJson(API + "/state", rev);
			var liveWs = useJson(API + "/workspace", rev);
			var settings = useJson(API + "/settings", rev);
			var gate = useJson(API + "/gate", rev);
			var paperTracks = useJson(API + "/paper-tracks", rev);
			var trades = useJson(API + "/trades", rev);
			var cycles = useJson(API + "/cycles", rev);
			var workspaces = useJson(API + "/workspace-list", rev);
			var metrics = useJson(API + "/metrics", rev);
			var positions = useJson(API + "/positions", rev);
			var postmortems = useJson(API + "/postmortems", rev);
			var macro = useJson(API + "/macro-bias?instrument=" + macroInst, rev);
			var rsiPending = useJson(API + "/rsi-pending", rev);
			var viability = useJson(API + "/viability", rev);
			var copilot = useJson(API + "/copilot-signals", rev);
			var whatsapp = useJson(API + "/copilot/whatsapp", rev);
			var equityCurve = useJson(API + "/equity-curve", rev);

			var waDraftState = React.useState({
				chat_id: "",
				lead_seconds: "180",
			});
			var waDraft = waDraftState[0];
			var setWaDraft = waDraftState[1];

			var waBusyState = React.useState("");
			var waBusy = waBusyState[0];
			var setWaBusy = waBusyState[1];

			var waSyncedRef = React.useRef(false);
			React.useEffect(
				function () {
					if (whatsapp.data && !waSyncedRef.current) {
						waSyncedRef.current = true;
						setWaDraft({
							chat_id: String(whatsapp.data.chat_id || ""),
							lead_seconds: String(
								whatsapp.data.lead_seconds != null
									? whatsapp.data.lead_seconds
									: 180,
							),
						});
					}
				},
				[whatsapp.data],
			);

			function saveWhatsAppConfig(ev) {
				ev.preventDefault();
				setWaBusy("save");
				var payload = {
					chat_id: String(waDraft.chat_id || "").trim(),
					lead_seconds: Number(waDraft.lead_seconds || 0),
				};
				SDK.fetchJSON(API + "/copilot/whatsapp", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify(payload),
				})
					.then(function (res) {
						setWaDraft({
							chat_id: String((res && res.chat_id) || payload.chat_id),
							lead_seconds: String(
								res && res.lead_seconds != null
									? res.lead_seconds
									: payload.lead_seconds,
							),
						});
						flash(
							res && res.verified
								? "WhatsApp settings updated."
								: "WhatsApp target saved. Send a test message to verify the Hermes connection.",
							false,
						);
						reload();
					})
					.catch(function (err) {
						flash("WhatsApp save failed: " + explainError(err), true);
					})
					.finally(function () {
						setWaBusy("");
					});
			}

			function testWhatsAppConfig() {
				setWaBusy("test");
				SDK.fetchJSON(API + "/copilot/whatsapp/test", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: "{}",
				})
					.then(function () {
						flash(
							"Test message delivered through Hermes WhatsApp. Assist and Full modes are unlocked.",
							false,
						);
						reload();
					})
					.catch(function (err) {
						flash("WhatsApp test failed: " + explainError(err), true);
						reload();
					})
					.finally(function () {
						setWaBusy("");
					});
			}

			function setExecutionMode(nextMode) {
				if (!settings.data) {
					flash(
						"Cannot change execution mode while settings are unavailable.",
						true,
					);
					return;
				}
				var waVerified = Boolean(
					(whatsapp.data && whatsapp.data.verified) ||
						(settings.data && settings.data.whatsapp_verified),
				);
				if ((nextMode === "assist" || nextMode === "full") && !waVerified) {
					flash(
						"Verify the Hermes WhatsApp connection in Modes & WhatsApp first.",
						true,
					);
					setActiveTab("copilot");
					return;
				}
				var curProf = settings.data.profile || "standard";
				SDK.fetchJSON(API + "/settings/guardrails", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						profile: curProf === "custom" ? "custom" : curProf,
						max_risk_pct: settings.data.max_risk_pct,
						daily_dd_pct: settings.data.daily_dd_pct,
						weekly_dd_pct: settings.data.weekly_dd_pct,
						kill_dd_pct: settings.data.kill_dd_pct,
						max_positions: settings.data.max_positions,
						max_consec_losses: settings.data.max_consec_losses,
						dd_mode: settings.data.dd_mode,
						profit_target_pct: settings.data.profit_target_pct,
						execution_mode: nextMode,
						no_weekend_holding: Boolean(settings.data.no_weekend_holding),
						no_overnight_holding: Boolean(settings.data.no_overnight_holding),
						gate_target_trades: settings.data.gate_target_trades,
						gate_min_expectancy_r: settings.data.gate_min_expectancy_r,
						gate_min_profit_factor: settings.data.gate_min_profit_factor,
						gate_max_drawdown_r: settings.data.gate_max_drawdown_r,
						gate_min_last50_r: settings.data.gate_min_last50_r,
					}),
				})
					.then(function () {
						flash(
							nextMode === "assist"
								? "Switched to ASSIST (WhatsApp signals only, zero auto orders)."
								: nextMode === "full"
									? "Switched to FULL (auto execution + WhatsApp signal/execution/close alerts)."
									: "Switched to AUTO execution mode.",
							false,
						);
						reload();
					})
					.catch(function (err) {
						flash("Execution mode switch failed: " + explainError(err), true);
					});
			}

			function decideCopilotSignal(id, action) {
				SDK.fetchJSON(API + "/copilot-signals/" + id + "/" + action, {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: "{}",
				})
					.then(function () {
						flash("Signal #" + id + " " + action + ".", false);
						reload();
					})
					.catch(function (err) {
						flash("Signal update failed: " + explainError(err), true);
					});
			}

			var editGuardState = React.useState(false);
			var showGuardForm = editGuardState[0];
			var setShowGuardForm = editGuardState[1];

			var guardDraftState = React.useState({
				profile: "standard",
				max_risk_pct: "0.5",
				daily_dd_pct: "3.0",
				weekly_dd_pct: "8.0",
				kill_dd_pct: "20.0",
				max_positions: "1",
				max_consec_losses: "3",
				dd_mode: "trailing",
				profit_target_pct: "0",
				no_weekend_holding: false,
				no_overnight_holding: false,
				gate_target_trades: "200",
				gate_min_expectancy_r: "0.15",
				gate_min_profit_factor: "1.3",
				gate_max_drawdown_r: "12",
				gate_min_last50_r: "0",
				reset_initial_equity: false,
			});
			var guardDraft = guardDraftState[0];
			var setGuardDraft = guardDraftState[1];

			function applyProfilePreset(presetName, resetAnchor) {
				SDK.fetchJSON(API + "/settings/guardrails", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						profile: presetName,
						reset_initial_equity: Boolean(resetAnchor),
					}),
				})
					.then(function () {
						flash("Account profile switched to " + presetName + ".", false);
						setShowGuardForm(false);
						reload();
					})
					.catch(function (err) {
						flash("Profile update failed: " + explainError(err), true);
					});
			}

			function saveCustomGuardrails(ev) {
				ev.preventDefault();
				SDK.fetchJSON(API + "/settings/guardrails", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						profile: "custom",
						max_risk_pct: Number(guardDraft.max_risk_pct),
						daily_dd_pct: Number(guardDraft.daily_dd_pct),
						weekly_dd_pct: Number(guardDraft.weekly_dd_pct),
						kill_dd_pct: Number(guardDraft.kill_dd_pct),
						max_positions: Number(guardDraft.max_positions),
						max_consec_losses: Number(guardDraft.max_consec_losses),
						dd_mode: guardDraft.dd_mode,
						profit_target_pct: Number(guardDraft.profit_target_pct),
						no_weekend_holding: Boolean(guardDraft.no_weekend_holding),
						no_overnight_holding: Boolean(guardDraft.no_overnight_holding),
						gate_target_trades: Number(guardDraft.gate_target_trades),
						gate_min_expectancy_r: Number(guardDraft.gate_min_expectancy_r),
						gate_min_profit_factor: Number(guardDraft.gate_min_profit_factor),
						gate_max_drawdown_r: Number(guardDraft.gate_max_drawdown_r),
						gate_min_last50_r: Number(guardDraft.gate_min_last50_r),
						reset_initial_equity: Boolean(guardDraft.reset_initial_equity),
					}),
				})
					.then(function () {
						flash("Custom account guardrails saved.", false);
						setShowGuardForm(false);
						reload();
					})
					.catch(function (err) {
						flash("Guardrails update failed: " + explainError(err), true);
					});
			}

			function reload() {
				setRev(function (n) {
					return n + 1;
				});
			}

			function flash(text, danger) {
				setNotice({ text: text, danger: Boolean(danger) });
			}

			function editDraft(field, value) {
				var next = Object.assign({}, draft);
				var i;
				next[field] = value;
				if (field === "instrument") {
					for (i = 0; i < INSTRUMENTS.length; i++) {
						if (INSTRUMENTS[i].tag === value) {
							next.broker_symbol = INSTRUMENTS[i].defaultSymbol;
							next.start = INSTRUMENTS[i].start;
							next.end = INSTRUMENTS[i].end;
						}
					}
				}
				setDraft(next);
			}

			function toggleLive() {
				if (!settings.data) {
					flash(
						"Cannot toggle live switch while settings are unavailable.",
						true,
					);
					return;
				}
				var allow = !settings.data.allow_live;
				SDK.fetchJSON(API + "/settings/live", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ allow: allow }),
				})
					.then(function () {
						flash(
							allow
								? "Live order execution enabled."
								: "Live order execution paused.",
							false,
						);
						reload();
					})
					.catch(function (err) {
						flash("Could not update live switch: " + explainError(err), true);
					});
			}

			function toggleHalt(isHalted) {
				var endpoint = isHalted ? API + "/resume" : API + "/halt";
				var body = isHalted ? {} : { reason: "manual dashboard halt" };
				SDK.fetchJSON(endpoint, {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify(body),
				})
					.then(function () {
						setConfirmAction("");
						flash(
							isHalted
								? "System resumed."
								: "Emergency halt activated and positions flattened.",
							!isHalted,
						);
						reload();
					})
					.catch(function (err) {
						flash("Halt/resume failed: " + explainError(err), true);
					});
			}

			function flattenAll() {
				SDK.fetchJSON(API + "/positions/close-all", { method: "POST" })
					.then(function (res) {
						setConfirmAction("");
						flash("Closed " + (res.closed || 0) + " open position(s).", false);
						reload();
					})
					.catch(function (err) {
						flash("Close all failed: " + explainError(err), true);
					});
			}

			function cloneWorkspace(id) {
				SDK.fetchJSON(API + "/workspaces/" + id + "/clone", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({}),
				})
					.then(function (res) {
						flash(
							"Draft workspace #" +
								res.id +
								" cloned from #" +
								id +
								" (forward test running).",
							false,
						);
						reload();
					})
					.catch(function (err) {
						flash("Clone failed: " + explainError(err), true);
					});
			}

			function openTradeWindowEditor(w) {
				setWindowEdit({
					id: w.id,
					name: w.name || "",
					start: w.session_start_utc || "00:00",
					end: w.session_end_utc || "00:00",
				});
			}

			function saveTradeWindow(ev) {
				ev.preventDefault();
				if (!windowEdit) return;
				setWindowBusy(true);
				SDK.fetchJSON(API + "/workspaces/" + windowEdit.id + "/trade-window", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						session_start_utc: String(windowEdit.start || "").trim(),
						session_end_utc: String(windowEdit.end || "").trim(),
					}),
				})
					.then(function (res) {
						flash(
							"Trading window workspace #" +
								windowEdit.id +
								" updated to " +
								(res && res.session_start_utc) +
								"-" +
								(res && res.session_end_utc) +
								" UTC.",
							false,
						);
						setWindowEdit(null);
						reload();
					})
					.catch(function (err) {
						flash("Window update failed: " + explainError(err), true);
					})
					.finally(function () {
						setWindowBusy(false);
					});
			}

			function activateWorkspace(id) {
				SDK.fetchJSON(API + "/workspaces/" + id + "/activate", {
					method: "POST",
				})
					.then(function () {
						flash("Workspace #" + id + " is now live.", false);
						reload();
					})
					.catch(function (err) {
						flash("Activate failed: " + explainError(err), true);
					});
			}

			function deleteWorkspace(id) {
				SDK.fetchJSON(API + "/workspaces/" + id, { method: "DELETE" })
					.then(function () {
						setConfirmAction("");
						flash("Workspace #" + id + " deleted.", false);
						reload();
					})
					.catch(function (err) {
						flash("Delete failed: " + explainError(err), true);
					});
			}

			function submitDraft() {
				var config = {
					instrument: draft.instrument,
					broker_symbol: draft.broker_symbol.trim(),
					timeframe: draft.timeframe,
					session_start_utc: draft.start.trim(),
					session_end_utc: draft.end.trim(),
					target_wr: Number(draft.wr),
					target_rr: Number(draft.rr),
					daily_dd_pct: Number(draft.dd),
					strategy_family: draft.family,
				};
				var wsName =
					draft.name.trim() ||
					draft.family + " " + config.broker_symbol + " " + config.timeframe;
				SDK.fetchJSON(API + "/workspaces", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						name: wsName,
						created_by: "dashboard",
						config: config,
					}),
				})
					.then(function (created) {
						flash(
							"Draft workspace #" +
								created.id +
								" created. Activate it when flat.",
							false,
						);
						setShowCreate(false);
						setDraft(initialDraft);
						reload();
					})
					.catch(function (err) {
						flash("Could not create draft: " + explainError(err), true);
					});
			}

			if (state.error) {
				return h(
					"div",
					{ className: "q-root" },
					h(
						"div",
						{ className: "q-banner q-banner-danger" },
						"Control plane unreachable: " + state.error,
					),
				);
			}
			if (!state.data) {
				return h(
					"div",
					{ className: "q-root" },
					h(
						"div",
						{ className: "text-text-secondary" },
						"Connecting to Quant control plane...",
					),
				);
			}

			var data = state.data;
			var ws = liveWs.data || {};
			var allowLive = Boolean(settings.data && settings.data.allow_live);
			var wsList = (workspaces.data && workspaces.data.workspaces) || [];
			var posList = (positions.data && positions.data.positions) || [];
			var tradeList = (trades.data && trades.data.trades) || [];
			var cycleList = (cycles.data && cycles.data.cycles) || [];
			var pmList = (postmortems.data && postmortems.data.postmortems) || [];
			var gateData = gate.data || {};
			var gateTarget = Number(gateData.target || data.gate_target || 200);
			var gateTotal = Number(gateData.progress || 0);
			var gateProgress = gateTarget
				? Math.min(100, Math.round((gateTotal / gateTarget) * 100))
				: 0;
			var gateSources = gateData.sources || {};
			var gateBreakdown =
				"Hist " +
				Number(gateSources.historical_paper || 0) +
				" + Paper " +
				Number(gateSources.paper || 0) +
				" + Live " +
				Number(gateSources.live || 0);

			// Live break-even check for the Create Workspace form
			var rrNum = Number(draft.rr);
			var wrNum = Number(draft.wr);
			var breakevenWR = rrNum > 0 ? 100 / (1 + rrNum) : 100;
			var impliedE = rrNum > 0 ? (wrNum / 100) * rrNum - (1 - wrNum / 100) : -1;
			var draftValid =
				rrNum >= 0.7 &&
				wrNum >= breakevenWR &&
				wrNum <= 100 &&
				Number(draft.dd) > 0 &&
				Number(draft.dd) <= 20;

			// Command bar
			var commandBar = h("div", { key: "cmdbar", className: "q-cmdbar" }, [
				h("div", { key: "id", className: "q-identity" }, [
					h("div", { key: "tr", className: "q-title-row" }, [
						h("span", {
							key: "dot",
							"aria-hidden": "true",
							className:
								"q-dot" +
								(data.halted || !data.live_workspace_id ? " q-dot-danger" : ""),
						}),
						h(
							"h2",
							{ key: "t", className: "q-title text-text-primary" },
							data.live_workspace_id > 0
								? (ws.symbol || "Workspace #" + data.live_workspace_id) +
										(ws.timeframe ? " " + ws.timeframe : "")
								: "No active workspace",
						),
						h(
							"span",
							{
								key: "p-live",
								className:
									"q-pill " +
									(allowLive ? "q-pill-primary" : "text-text-secondary"),
							},
							allowLive ? "Orders armed" : "Orders paused",
						),
						data.halted
							? h(
									"span",
									{ key: "p-halt", className: "q-pill q-pill-danger" },
									"Halted",
								)
							: null,
					]),
					h(
						"div",
						{
							key: "sub",
							className: "text-text-secondary",
							style: { fontSize: "12px" },
						},
						data.live_workspace_id > 0
							? "Workspace #" +
									data.live_workspace_id +
									(ws.strategy_family ? " | " + ws.strategy_family : "") +
									(ws.session_start_utc
										? " | UTC " +
											ws.session_start_utc +
											"-" +
											ws.session_end_utc
										: "") +
									(ws.daily_dd_pct
										? " | Daily DD cap " + ws.daily_dd_pct + "%"
										: "")
							: "Create or activate a draft workspace to begin collecting bars and signals.",
					),
				]),
				h("div", { key: "act", className: "q-actions" }, [
					(function () {
						var currentMode =
							(settings.data && settings.data.execution_mode) || "auto";
						var waOk = Boolean(
							(whatsapp.data && whatsapp.data.verified) ||
								(settings.data && settings.data.whatsapp_verified),
						);
						return h(
							"div",
							{
								key: "mode-seg",
								className: "q-segmented",
								role: "group",
								"aria-label": "Execution mode",
							},
							["auto", "assist", "full"].map(function (mode) {
								var locked = mode !== "auto" && (!settings.data || !waOk);
								return h(
									"button",
									{
										key: mode,
										type: "button",
										className:
											"q-seg-btn" +
											(currentMode === mode ? " q-seg-active" : ""),
										disabled: locked,
										title: locked
											? "Verify the Hermes WhatsApp connection first"
											: mode === "auto"
												? "Auto: autonomous execution, no WhatsApp alerts"
												: mode === "assist"
													? "Assist: WhatsApp signals only, zero auto orders"
													: "Full: auto execution plus WhatsApp signal/executed/closed alerts",
										onClick: function () {
											setExecutionMode(mode);
										},
									},
									mode.toUpperCase(),
								);
							}),
						);
					})(),
					h(
						"button",
						{
							key: "live-btn",
							type: "button",
							className: allowLive ? "q-btn" : "q-btn q-btn-primary",
							disabled: !settings.data,
							onClick: toggleLive,
						},
						!settings.data
							? "Settings unavailable"
							: allowLive
								? "Pause live orders"
								: "Enable live orders",
					),
					data.halted
						? h(
								"button",
								{
									key: "resume-btn",
									type: "button",
									className: "q-btn q-btn-primary",
									onClick: function () {
										toggleHalt(true);
									},
								},
								"Resume system",
							)
						: confirmAction === "halt"
							? h("span", { key: "halt-c", className: "q-actions" }, [
									h(
										"button",
										{
											key: "hc-yes",
											type: "button",
											className: "q-btn q-btn-danger",
											onClick: function () {
												toggleHalt(false);
											},
										},
										"Confirm emergency halt",
									),
									h(
										"button",
										{
											key: "hc-no",
											type: "button",
											className: "q-btn q-btn-ghost",
											onClick: function () {
												setConfirmAction("");
											},
										},
										"Cancel",
									),
								])
							: h(
									"button",
									{
										key: "halt-btn",
										type: "button",
										className: "q-btn q-btn-danger",
										onClick: function () {
											setConfirmAction("halt");
										},
									},
									"Emergency halt",
								),
					confirmAction === "flatten"
						? h("span", { key: "flat-c", className: "q-actions" }, [
								h(
									"button",
									{
										key: "fc-yes",
										type: "button",
										className: "q-btn q-btn-danger",
										onClick: flattenAll,
									},
									"Confirm close all",
								),
								h(
									"button",
									{
										key: "fc-no",
										type: "button",
										className: "q-btn q-btn-ghost",
										onClick: function () {
											setConfirmAction("");
										},
									},
									"Cancel",
								),
							])
						: h(
								"button",
								{
									key: "flat-btn",
									type: "button",
									className: "q-btn",
									disabled: data.open_positions === 0 && posList.length === 0,
									onClick: function () {
										setConfirmAction("flatten");
									},
								},
								"Close all positions",
							),
				]),
			]);

			// KPI strip
			var kpiStrip = h("div", { key: "kpis", className: "q-kpis" }, [
				h(KpiCard, {
					key: "eq",
					label: "Account equity",
					value: fmtNum(data.equity, 2),
					sub: settings.data
						? "Max risk " + settings.data.max_risk_pct + "% / trade"
						: "",
				}),
				h(KpiCard, {
					key: "dp",
					label: "Today's realised PnL",
					value: fmtSigned(data.day_pnl, 2),
					sub:
						data.equity > 0
							? fmtSigned((data.day_pnl / data.equity) * 100, 2, "% of equity")
							: "",
				}),
				h(KpiCard, {
					key: "op",
					label: "Open positions",
					value: positions.error
						? "?"
						: String(Math.max(data.open_positions, posList.length)),
					sub: positions.error
						? "Broker positions unavailable"
						: posList.length
							? "Floating " +
								fmtSigned(
									posList.reduce(function (acc, p) {
										return acc + Number(p.profit || 0);
									}, 0),
									2,
								)
							: "Account flat",
				}),
				h(KpiCard, {
					key: "gp",
					label: "R-gate sample",
					value: gateTotal + " / " + gateTarget,
					sub: gate.data
						? (gate.data.pass ? "Gate passed" : "Collecting") +
							" (" +
							fmtSigned(gate.data.metrics.expectancy_r, 3, "R") +
							") · " +
							gateBreakdown
						: gateProgress + "% collected",
				}),
			]);

			// Navigation tabs
			var sigListAll =
				copilot.data && Array.isArray(copilot.data.signals)
					? copilot.data.signals
					: [];
			var pendingSigCount = sigListAll.filter(function (item) {
				return item.status === "pending";
			}).length;
			var tabs = [
				{ id: "overview", label: "Overview" },
				{
					id: "copilot",
					label:
						"Modes & WhatsApp" +
						(pendingSigCount > 0 ? " (" + pendingSigCount + ")" : ""),
				},
				{ id: "workspaces", label: "Workspaces (" + wsList.length + ")" },
				{ id: "rsi", label: "RSI & Macro" },
				{ id: "trades", label: "Trades (" + tradeList.length + ")" },
			];
			var tabBar = h(
				"div",
				{ key: "tabs", className: "q-tabs", role: "tablist" },
				tabs.map(function (t) {
					return h(
						"button",
						{
							key: t.id,
							type: "button",
							role: "tab",
							"aria-selected": activeTab === t.id,
							className: "q-tab" + (activeTab === t.id ? " q-tab-active" : ""),
							onClick: function () {
								setActiveTab(t.id);
							},
						},
						t.label,
					);
				}),
			);

			// Macro Panel helper (reused in Overview & RSI tabs)
			function renderMacroPanel() {
				var m = macro.data;
				var fomc = (m && m.fomc_implied) || {};
				var deriv = (m && m.derivatives) || {};
				return h("div", { key: "macro-panel", className: "q-panel" }, [
					h("div", { key: "mh", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "mt", className: "q-panel-title text-text-primary" },
							"Macro bias & regime",
						),
						h(
							"div",
							{ key: "ms", className: "q-segmented" },
							INSTRUMENTS.map(function (inst) {
								return h(
									"button",
									{
										key: inst.tag,
										type: "button",
										className:
											"q-seg-btn" +
											(macroInst === inst.tag ? " q-seg-active" : ""),
										onClick: function () {
											setMacroInst(inst.tag);
										},
									},
									inst.tag,
								);
							}),
						),
					]),
					m
						? h("div", { key: "mkv", className: "q-kv-list" }, [
								KvRow({
									k: "bias",
									label: "Directional bias",
									value:
										fmtSigned(m.directional_bias, 3) +
										(m.stale ? " (stale)" : ""),
								}),
								KvRow({
									k: "reg",
									label: "Macro regime",
									value: m.regime || "unknown",
								}),
								KvRow({
									k: "vsi",
									label: "Volatility regime (VSI)",
									value: m.vsi_regime || "normal",
								}),
								KvRow({
									k: "conf",
									label: "Feed confidence",
									value: Math.round(Number(m.confidence || 0) * 100) + "%",
								}),
								fomc.available
									? KvRow({
											k: "fomc",
											label: fomc.event_title || "Polymarket FOMC",
											value:
												"Hold " +
												Math.round(Number(fomc.hold_prob || 0) * 100) +
												"% / Cut " +
												Math.round(Number(fomc.dovish_prob || 0) * 100) +
												"% / Hike " +
												Math.round(Number(fomc.hawkish_prob || 0) * 100) +
												"%",
										})
									: null,
								deriv.available
									? KvRow({
											k: "deriv",
											label: "BTC derivatives",
											value:
												deriv.crowding_regime +
												" (L/S " +
												fmtNum(deriv.ls_ratio, 2) +
												", funding " +
												fmtSigned(
													Number(deriv.funding_rate || 0) * 100,
													4,
													"%",
												) +
												")",
										})
									: null,
							])
						: h(
								"div",
								{ key: "ml", className: "q-empty text-text-secondary" },
								"Loading macro feed...",
							),
					m && m.rationale
						? h(
								"div",
								{
									key: "mr",
									className: "text-text-secondary",
									style: { fontSize: "12px" },
								},
								m.rationale,
							)
						: null,
				]);
			}

			function renderEquityChart() {
				var curve = equityCurve.data || {};
				var points =
					Array.isArray(curve.points) && curve.points.length
						? curve.points
						: [];
				var hasLine = points.length >= 2;
				var minEq = Infinity;
				var maxEq = -Infinity;
				points.forEach(function (p) {
					var eq = Number(p.equity || 0);
					if (eq < minEq) minEq = eq;
					if (eq > maxEq) maxEq = eq;
				});
				if (!isFinite(minEq)) {
					minEq = 0;
					maxEq = 0;
				}
				if (maxEq === minEq) {
					maxEq = minEq + 1;
				}
				var pad = (maxEq - minEq) * 0.08;
				minEq -= pad;
				maxEq += pad;
				var x0 = 44;
				var x1 = 592;
				var y0 = 20;
				var y1 = 152;
				var coords = points.map(function (p, i) {
					var ratioX = points.length > 1 ? i / (points.length - 1) : 0;
					var x = x0 + ratioX * (x1 - x0);
					var ratioY = (Number(p.equity || 0) - minEq) / (maxEq - minEq);
					var y = y1 - Math.max(0, Math.min(1, ratioY)) * (y1 - y0);
					return [x, y];
				});
				var linePoints = coords
					.map(function (c) {
						return c[0].toFixed(1) + "," + c[1].toFixed(1);
					})
					.join(" ");
				var areaPoints = hasLine
					? x0.toFixed(1) +
						"," +
						y1.toFixed(1) +
						" " +
						linePoints +
						" " +
						x1.toFixed(1) +
						"," +
						y1.toFixed(1)
					: "";
				var lastPoint = hasLine ? coords[coords.length - 1] : null;
				var chart = hasLine
					? h(
							"svg",
							{
								key: "eq-svg",
								className: "q-chart-svg",
								viewBox: "0 0 600 175",
								role: "img",
								"aria-label": "Live workspace equity curve",
								preserveAspectRatio: "none",
							},
							[
								h("line", {
									key: "g1",
									x1: x0,
									y1: y0,
									x2: x1,
									y2: y0,
									className: "q-chart-grid",
								}),
								h("line", {
									key: "g2",
									x1: x0,
									y1: (y0 + y1) / 2,
									x2: x1,
									y2: (y0 + y1) / 2,
									className: "q-chart-grid",
								}),
								h("line", {
									key: "g3",
									x1: x0,
									y1: y1,
									x2: x1,
									y2: y1,
									className: "q-chart-grid",
								}),
								h("polygon", {
									key: "area",
									points: areaPoints,
									className: "q-chart-area",
								}),
								h("polyline", {
									key: "line",
									points: linePoints,
									className: "q-chart-line",
								}),
								lastPoint
									? h("circle", {
											key: "dot",
											cx: lastPoint[0],
											cy: lastPoint[1],
											r: 4,
											className: "q-chart-dot",
										})
									: null,
								h(
									"text",
									{
										key: "hi",
										x: 4,
										y: y0 + 4,
										className: "q-chart-label",
									},
									fmtNum(maxEq - pad, 2),
								),
								h(
									"text",
									{
										key: "lo",
										x: 4,
										y: y1,
										className: "q-chart-label",
									},
									fmtNum(minEq + pad, 2),
								),
							],
						)
					: h(
							"div",
							{ key: "eq-empty", className: "q-empty text-text-secondary" },
							"No closed live trades yet. The equity curve appears after the first close.",
						);
				return h("div", { key: "equity-chart", className: "q-panel" }, [
					h("div", { key: "ech", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "ect", className: "q-panel-title" },
							"Live equity curve",
						),
						h(
							"span",
							{ key: "ecs", className: "text-text-secondary" },
							(curve.symbol || "-") +
								(curve.timeframe ? " " + curve.timeframe : "") +
								" | " +
								(curve.trades || 0) +
								" trades",
						),
					]),
					chart,
					h("div", { key: "eckv", className: "q-kv-list" }, [
						KvRow({
							k: "ecpnl",
							label: "Cumulative live PnL",
							value: fmtSigned(curve.total_pnl, 2),
						}),
						KvRow({
							k: "ecr",
							label: "Cumulative live R",
							value: fmtSigned(curve.total_r, 2, "R"),
						}),
						KvRow({
							k: "eceq",
							label: "Current equity",
							value: fmtNum(curve.current_equity, 2),
						}),
					]),
				]);
			}

			function renderSamplingLadder() {
				var rp = rsiPending.data;
				var ladder = rp && rp.sampling_ladder ? rp.sampling_ladder : null;
				var milestones =
					ladder && Array.isArray(ladder.milestones)
						? ladder.milestones
						: [15, 35, 75, 120, 160, 200];
				var curN = ladder
					? Number(ladder.current_n || 0)
					: Number(data.trades || 0);
				var nextM = ladder ? Number(ladder.next_milestone || 15) : 15;
				var phaseRaw = ladder
					? String(ladder.phase || "collecting_bootstrap")
					: "collecting_bootstrap";
				var phaseLabels = {
					collecting_bootstrap: "Bootstrap (<15)",
					fast_falsification: "Fast falsification (15-34)",
					active_sampling: "Active RSI sampling (35-199)",
					gate_ready: "R-gate ready (200+)",
				};
				var isPending = Boolean(rp && rp.pending);
				var reasons =
					rp && Array.isArray(rp.trigger_reasons) ? rp.trigger_reasons : [];
				var warningReasons =
					rp && Array.isArray(rp.warning_reasons) ? rp.warning_reasons : [];
				var statusBadge = isPending
					? "RSI trigger active"
					: rp && rp.warning
						? "RSI early warning"
						: rp && rp.reason === "cooldown_active"
							? "RSI cooldown"
							: ladder && ladder.meets_expectations
								? "Meeting WR/RR"
								: "Collecting";

				return h("div", { key: "ladder-panel", className: "q-panel" }, [
					h("div", { key: "lh", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "lt", className: "q-panel-title" },
							"Phased RSI sampling ladder",
						),
						h(
							"span",
							{
								key: "ls",
								className:
									"q-pill " +
									(isPending
										? "q-pill-danger"
										: ladder && ladder.meets_expectations
											? "q-pill-primary"
											: "q-pill-muted"),
							},
							statusBadge,
						),
					]),
					h(
						"div",
						{ key: "lm", className: "q-ladder" },
						milestones.map(function (m) {
							var reached = curN >= m;
							var isNext = !reached && m === nextM;
							var cls =
								"q-ladder-step" +
								(reached ? " is-reached" : isNext ? " is-next" : "");
							return h("div", { key: String(m), className: cls }, [
								h("span", { key: "n", className: "q-ladder-num" }, "N=" + m),
								h(
									"span",
									{ key: "t", className: "q-ladder-tag" },
									reached
										? "Done"
										: isNext
											? "Next"
											: m === 200
												? "Gate"
												: "Step",
								),
							]);
						}),
					),
					h("div", { key: "lkv", className: "q-kv-list" }, [
						KvRow({
							k: "lp",
							label: "Current phase",
							value:
								(phaseLabels[phaseRaw] || phaseRaw) + " (" + curN + " / 200)",
						}),
						KvRow({
							k: "lwr",
							label: "Win rate (realized vs target / BE)",
							value: ladder
								? fmtNum(ladder.realized_wr, 1) +
									"% vs " +
									fmtNum(ladder.target_wr, 1) +
									"% (BE " +
									fmtNum(ladder.breakeven_wr, 1) +
									"%)"
								: "-",
						}),
						KvRow({
							k: "lrr",
							label: "Reward:Risk (realized vs target)",
							value: ladder
								? fmtNum(ladder.realized_rr, 2) +
									"R vs " +
									fmtNum(ladder.target_rr, 2) +
									"R"
								: "-",
						}),
					]),
					reasons.length
						? h(
								"div",
								{ key: "lr", className: "q-banner q-banner-danger" },
								"Active RSI trigger: " + reasons.join(" | "),
							)
						: warningReasons.length
							? h(
									"div",
									{ key: "lr", className: "q-banner q-banner-warning" },
									"RSI early warning (no pause/draft until N>=35 + confidence): " +
										warningReasons.join(" | "),
								)
							: null,
				]);
			}

			function renderCoPilotTab() {
				var currentMode =
					(settings.data && settings.data.execution_mode) || "auto";
				var wa = whatsapp.data || {};
				var waVerified = Boolean(wa.verified);
				var modeLabel =
					currentMode === "assist"
						? "ASSIST (WhatsApp signals, zero auto orders)"
						: currentMode === "full"
							? "FULL (auto execution + WhatsApp alerts)"
							: "AUTO (autonomous execution, no WhatsApp alerts)";
				var sigList =
					copilot.data && Array.isArray(copilot.data.signals)
						? copilot.data.signals
						: [];

				var setupPanel = h("div", { key: "cp-wa", className: "q-panel" }, [
					h("div", { key: "cph", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "cpt", className: "q-panel-title" },
							"Hermes WhatsApp connection",
						),
						h(
							"span",
							{
								key: "cpst",
								className:
									"q-pill " + (waVerified ? "q-pill-primary" : "q-pill-danger"),
							},
							waVerified ? "Verified" : "Test required",
						),
					]),
					h("div", { key: "wakv", className: "q-kv-list" }, [
						KvRow({
							k: "wa-mode",
							label: "Execution mode",
							value: modeLabel,
						}),
						KvRow({
							k: "wa-driver",
							label: "Delivery driver",
							value: "Hermes built-in WhatsApp connection (hermes send)",
						}),
						KvRow({
							k: "wa-target",
							label: "Chat target",
							value: wa.chat_id || "Hermes WhatsApp home channel",
						}),
						KvRow({
							k: "wa-ver",
							label: "Last verified",
							value:
								waVerified && wa.verified_at
									? shortUtc(wa.verified_at)
									: "Never",
						}),
					]),
					h("ol", { key: "steps", className: "q-steps" }, [
						h("li", { key: "s1", className: "q-step" }, [
							h("span", { key: "n", className: "q-step-num" }, "1"),
							h("div", { key: "b", className: "q-step-body" }, [
								h(
									"span",
									{ key: "t", className: "q-step-title" },
									"Connect WhatsApp in Hermes",
								),
								h(
									"span",
									{ key: "d", className: "q-step-desc" },
									"Use Hermes Channels → WhatsApp (QR pairing). Quant reuses that connection; no separate bot token is stored here.",
								),
							]),
						]),
						h("li", { key: "s2", className: "q-step" }, [
							h("span", { key: "n", className: "q-step-num" }, "2"),
							h("div", { key: "b", className: "q-step-body" }, [
								h(
									"span",
									{ key: "t", className: "q-step-title" },
									"Optionally set a chat target",
								),
								h(
									"span",
									{ key: "d", className: "q-step-desc" },
									"Leave blank to use the Hermes WhatsApp home channel, or enter a chat/group JID for a specific destination.",
								),
							]),
						]),
						h("li", { key: "s3", className: "q-step" }, [
							h("span", { key: "n", className: "q-step-num" }, "3"),
							h("div", { key: "b", className: "q-step-body" }, [
								h(
									"span",
									{ key: "t", className: "q-step-title" },
									"Send a live Hermes WhatsApp test",
								),
								h(
									"span",
									{ key: "d", className: "q-step-desc" },
									"The test runs `hermes send --to whatsapp` and unlocks ASSIST/FULL only after a real delivery succeeds.",
								),
							]),
						]),
					]),
					h(
						"form",
						{
							key: "waform",
							onSubmit: saveWhatsAppConfig,
							style: { display: "flex", flexDirection: "column", gap: "10px" },
						},
						[
							h("div", { key: "waf", className: "q-form-grid" }, [
								h("label", { key: "cid", className: "q-field" }, [
									"Chat target override (optional)",
									h("input", {
										className: "q-input",
										type: "text",
										placeholder: "Blank = Hermes WhatsApp home channel",
										value: waDraft.chat_id,
										onChange: function (e) {
											setWaDraft(
												Object.assign({}, waDraft, { chat_id: e.target.value }),
											);
										},
									}),
								]),
								h("label", { key: "lead", className: "q-field" }, [
									"Pre-close lead warning (M5+)",
									h(
										"select",
										{
											className: "q-select",
											value: waDraft.lead_seconds,
											onChange: function (e) {
												setWaDraft(
													Object.assign({}, waDraft, {
														lead_seconds: e.target.value,
													}),
												);
											},
										},
										[
											h(
												"option",
												{ key: "l0", value: "0" },
												"Off (confirmed close only)",
											),
											h(
												"option",
												{ key: "l60", value: "60" },
												"60s before candle close",
											),
											h(
												"option",
												{ key: "l180", value: "180" },
												"3 min before close (recommended)",
											),
											h(
												"option",
												{ key: "l300", value: "300" },
												"5 min before close",
											),
										],
									),
								]),
							]),
							h("div", { key: "waact", className: "q-actions" }, [
								h(
									"button",
									{
										key: "save",
										type: "submit",
										className: "q-btn q-btn-primary",
										disabled: waBusy !== "",
									},
									waBusy === "save" ? "Saving..." : "Save settings",
								),
								h(
									"button",
									{
										key: "test",
										type: "button",
										className: "q-btn",
										disabled: waBusy !== "",
										onClick: testWhatsAppConfig,
										title:
											"Send a live test via the Hermes WhatsApp connection",
									},
									waBusy === "test" ? "Sending test..." : "Send test message",
								),
							]),
						],
					),
				]);

				var signalsPanel = h("div", { key: "cp-card", className: "q-panel" }, [
					h("div", { key: "cph", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "cpt", className: "q-panel-title" },
							"Assist / Full trade signals",
						),
						h(
							"span",
							{
								key: "cps",
								className:
									"q-pill " +
									(currentMode !== "auto" ? "q-pill-primary" : "q-pill-muted"),
							},
							(currentMode || "auto").toUpperCase() + " mode",
						),
					]),
					h(
						"div",
						{ key: "cpnote", className: "q-callout" },
						"ASSIST sends [ASSIST SIGNAL] setups through Hermes WhatsApp with zero auto orders. FULL auto-executes and also sends [SIGNAL], [TRADE EXECUTED], and [TRADE CLOSED] through the same Hermes WhatsApp connection. Manual fills are still recorded for RSI.",
					),
					sigList.length
						? h(
								"div",
								{ key: "cpw", className: "q-table-wrap" },
								h("table", { className: "q-table" }, [
									h(
										"thead",
										{ key: "th" },
										h("tr", null, [
											h("th", { key: "s" }, "Signal"),
											h("th", { key: "l", className: "q-num" }, "Lot / Risk"),
											h(
												"th",
												{ key: "p", className: "q-num" },
												"Entry / SL / TP",
											),
											h("th", { key: "st", className: "q-num" }, "Action"),
										]),
									),
									h(
										"tbody",
										{ key: "tb" },
										sigList.slice(0, 20).map(function (sig) {
											var pending = sig.status === "pending";
											return h("tr", { key: sig.id }, [
												h("td", { key: "s" }, [
													h(
														"span",
														{
															key: "b",
															className:
																"q-pill " +
																(sig.side === "buy"
																	? "q-pill-primary"
																	: "q-pill-danger"),
														},
														String(sig.side || "").toUpperCase(),
													),
													" " + sig.symbol + " " + sig.timeframe,
												]),
												h(
													"td",
													{ key: "l", className: "q-num" },
													fmtNum(sig.volume, 2) +
														" (" +
														fmtNum(sig.risk_pct, 2) +
														"%)",
												),
												h(
													"td",
													{ key: "p", className: "q-num" },
													fmtNum(sig.entry_price, 2) +
														" / " +
														fmtNum(sig.sl, 2) +
														" / " +
														fmtNum(sig.tp, 2),
												),
												h(
													"td",
													{ key: "st", className: "q-num" },
													pending
														? h(
																"span",
																{
																	className: "q-actions",
																	style: { justifyContent: "flex-end" },
																},
																[
																	h(
																		"button",
																		{
																			key: "ack",
																			type: "button",
																			className: "q-btn q-btn-primary",
																			onClick: function () {
																				decideCopilotSignal(sig.id, "ack");
																			},
																		},
																		"Ack",
																	),
																	h(
																		"button",
																		{
																			key: "dis",
																			type: "button",
																			className: "q-btn q-btn-ghost",
																			onClick: function () {
																				decideCopilotSignal(sig.id, "dismiss");
																			},
																		},
																		"Dismiss",
																	),
																],
															)
														: h(
																"span",
																{ className: "text-text-secondary" },
																sig.status,
															),
												),
											]);
										}),
									),
								]),
							)
						: h(
								"div",
								{ key: "cpe", className: "q-empty text-text-secondary" },
								currentMode !== "auto"
									? "Assist/Full is listening on closed bars. Setups and execution updates will arrive on WhatsApp and appear here."
									: "Verify Hermes WhatsApp and enable ASSIST or FULL to receive setups and execution updates.",
							),
				]);

				return h("div", { key: "cp-grid", className: "q-grid-2" }, [
					setupPanel,
					signalsPanel,
				]);
			}

			function renderAccountProfilePanel() {
				var s = settings.data;
				var v = viability.data;
				var presets = s && Array.isArray(s.presets) ? s.presets : [];
				var curProfile = (s && s.profile) || "standard";
				var curCurrency = (v && v.currency) || (s && s.currency) || "USD";
				var initEq = s && Number(s.initial_equity || 0);
				var targetPct = s && Number(s.profit_target_pct || 0);
				var curProfitPct =
					initEq > 0 ? ((Number(data.equity || 0) - initEq) / initEq) * 100 : 0;

				return h("div", { key: "prof-card", className: "q-panel" }, [
					h("div", { key: "ph", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "pt", className: "q-panel-title" },
							"Capital viability & account profile",
						),
						h(
							"span",
							{
								key: "ps",
								className:
									"q-pill " +
									(v && v.viable
										? "q-pill-primary"
										: v && !v.viable
											? "q-pill-danger"
											: "q-pill-muted"),
							},
							v
								? v.viable
									? "Viable"
									: String(v.status || "Check").replace(/_/g, " ")
								: curProfile,
						),
					]),
					v && !v.viable && v.recommendation
						? h(
								"div",
								{ key: "vw", className: "q-banner q-banner-danger" },
								v.recommendation,
							)
						: null,
					h("div", { key: "pkv", className: "q-kv-list" }, [
						KvRow({
							k: "prof",
							label: "Active profile / DD mode",
							value:
								curProfile +
								" / " +
								((s && s.dd_mode) || "trailing").toUpperCase(),
						}),
						KvRow({
							k: "lims",
							label: "Risk / Daily / Weekly / Kill",
							value: s
								? fmtNum(s.max_risk_pct, 2) +
									"% / " +
									fmtNum(s.daily_dd_pct, 1) +
									"% / " +
									fmtNum(s.weekly_dd_pct, 1) +
									"% / " +
									fmtNum(s.kill_dd_pct, 1) +
									"%"
								: "-",
						}),
						KvRow({
							k: "closs",
							label: "Max positions / Max consec losses",
							value: s
								? String(s.max_positions || 1) +
									" / " +
									(Number(s.max_consec_losses) > 0
										? String(s.max_consec_losses) + " (auto-halt)"
										: "Off")
								: "-",
						}),
						KvRow({
							k: "wknd",
							label: "Weekend holding",
							value: s
								? s.no_weekend_holding
									? s.weekend_should_flatten
										? "Blocked (flatten window active)"
										: s.weekend_block_entry
											? "Blocked (weekend cutoff active)"
											: "Blocked (Fri 16:00 ET cutoff / 16:45 flatten)"
									: "Allowed"
								: "-",
						}),
						KvRow({
							k: "ovnt",
							label: "Daily pre-close flatten",
							value: s
								? s.no_overnight_holding
									? s.daily_should_flatten
										? "Flatten window active (16:45-18:00 ET)"
										: s.daily_block_entry
											? "Pre-close cutoff active (16:00-18:00 ET)"
											: "On (16:45 ET / 15m before 17:00 ET close)"
									: "Off (overnight allowed)"
								: "-",
						}),
						targetPct > 0
							? KvRow({
									k: "tgt",
									label: "Prop profit target (auto-lock)",
									value:
										fmtSigned(curProfitPct, 2, "%") +
										" / +" +
										fmtNum(targetPct, 1) +
										"% (anchor " +
										fmtNum(initEq, 2) +
										" " +
										curCurrency +
										")",
								})
							: null,
						v
							? KvRow({
									k: "mincap",
									label: "Min viable equity (" + (v.symbol || "-") + ")",
									value:
										fmtNum(v.min_viable_equity, 2) +
										" " +
										curCurrency +
										" (min lot " +
										fmtNum(v.min_lot_risk_pct, 2) +
										"% risk)",
								})
							: null,
						v && v.leverage
							? KvRow({
									k: "lev",
									label: "Leverage / Min-lot margin",
									value:
										"1:" +
										v.leverage +
										" / " +
										fmtNum(v.min_lot_margin, 2) +
										" " +
										curCurrency,
								})
							: null,
					]),
					presets.length
						? h("div", { key: "pbtns", className: "q-actions" }, [
								presets.map(function (p) {
									var active = curProfile === p.profile;
									return h(
										"button",
										{
											key: p.profile,
											type: "button",
											className: active ? "q-btn q-btn-primary" : "q-btn",
											title: p.description,
											onClick: function () {
												applyProfilePreset(p.profile, p.profit_target_pct > 0);
											},
										},
										p.label,
									);
								}),
								h(
									"button",
									{
										key: "custom-toggle",
										type: "button",
										className: "q-btn q-btn-ghost",
										onClick: function () {
											if (!showGuardForm && s) {
												setGuardDraft({
													profile: "custom",
													max_risk_pct: String(s.max_risk_pct || 0.5),
													daily_dd_pct: String(s.daily_dd_pct || 3.0),
													weekly_dd_pct: String(s.weekly_dd_pct || 8.0),
													kill_dd_pct: String(s.kill_dd_pct || 20.0),
													max_positions: String(
														s.max_positions != null ? s.max_positions : 1,
													),
													max_consec_losses: String(
														s.max_consec_losses != null
															? s.max_consec_losses
															: 3,
													),
													dd_mode: String(s.dd_mode || "trailing"),
													profit_target_pct: String(s.profit_target_pct || 0),
													no_weekend_holding: Boolean(s.no_weekend_holding),
													no_overnight_holding: Boolean(s.no_overnight_holding),
													gate_target_trades: String(
														s.gate_target_trades || 200,
													),
													gate_min_expectancy_r: String(
														s.gate_min_expectancy_r != null
															? s.gate_min_expectancy_r
															: 0.15,
													),
													gate_min_profit_factor: String(
														s.gate_min_profit_factor != null
															? s.gate_min_profit_factor
															: 1.3,
													),
													gate_max_drawdown_r: String(
														s.gate_max_drawdown_r != null
															? s.gate_max_drawdown_r
															: 12,
													),
													gate_min_last50_r: String(
														s.gate_min_last50_r != null
															? s.gate_min_last50_r
															: 0,
													),
													reset_initial_equity: false,
												});
											}
											setShowGuardForm(!showGuardForm);
										},
									},
									showGuardForm ? "Close custom" : "Custom limits",
								),
							])
						: null,
					showGuardForm
						? h(
								"form",
								{
									key: "gform",
									onSubmit: saveCustomGuardrails,
									style: {
										paddingTop: "10px",
										borderTop: "1px solid var(--color-border)",
										display: "flex",
										flexDirection: "column",
										gap: "10px",
									},
								},
								[
									h("div", { key: "gg", className: "q-form-grid" }, [
										h("label", { key: "mr", className: "q-field" }, [
											"Max risk %",
											h("input", {
												className: "q-input",
												type: "number",
												step: "0.05",
												value: guardDraft.max_risk_pct,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															max_risk_pct: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "dd", className: "q-field" }, [
											"Daily DD %",
											h("input", {
												className: "q-input",
												type: "number",
												step: "0.1",
												value: guardDraft.daily_dd_pct,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															daily_dd_pct: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "wd", className: "q-field" }, [
											"Weekly DD %",
											h("input", {
												className: "q-input",
												type: "number",
												step: "0.1",
												value: guardDraft.weekly_dd_pct,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															weekly_dd_pct: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "kd", className: "q-field" }, [
											"Kill DD %",
											h("input", {
												className: "q-input",
												type: "number",
												step: "0.1",
												value: guardDraft.kill_dd_pct,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															kill_dd_pct: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "dm", className: "q-field" }, [
											"DD mode",
											h(
												"select",
												{
													className: "q-select",
													value: guardDraft.dd_mode,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																dd_mode: e.target.value,
															}),
														);
													},
												},
												[
													h(
														"option",
														{ key: "t", value: "trailing" },
														"Trailing (peak)",
													),
													h(
														"option",
														{ key: "s", value: "static" },
														"Static (initial)",
													),
												],
											),
										]),
										h("label", { key: "ptg", className: "q-field" }, [
											"Profit target %",
											h("input", {
												className: "q-input",
												type: "number",
												step: "0.5",
												value: guardDraft.profit_target_pct,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															profit_target_pct: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "mcl", className: "q-field" }, [
											"Max consec losses (0=off)",
											h("input", {
												className: "q-input",
												type: "number",
												min: "0",
												max: "20",
												step: "1",
												value: guardDraft.max_consec_losses,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															max_consec_losses: e.target.value,
														}),
													);
												},
											}),
										]),
										h("label", { key: "mpos", className: "q-field" }, [
											"Max open positions",
											h("input", {
												className: "q-input",
												type: "number",
												min: "1",
												max: "10",
												step: "1",
												value: guardDraft.max_positions,
												onChange: function (e) {
													setGuardDraft(
														Object.assign({}, guardDraft, {
															max_positions: e.target.value,
														}),
													);
												},
											}),
										]),
										h("div", { key: "gate", className: "q-form-grid" }, [
											h("label", { key: "gt", className: "q-field" }, [
												"Replay gate target trades",
												h("input", {
													className: "q-input",
													type: "number",
													min: "1",
													max: "5000",
													step: "1",
													value: guardDraft.gate_target_trades,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																gate_target_trades: e.target.value,
															}),
														);
													},
												}),
											]),
											h("label", { key: "ge", className: "q-field" }, [
												"Gate min expectancy (R)",
												h("input", {
													className: "q-input",
													type: "number",
													step: "0.01",
													value: guardDraft.gate_min_expectancy_r,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																gate_min_expectancy_r: e.target.value,
															}),
														);
													},
												}),
											]),
											h("label", { key: "gpf", className: "q-field" }, [
												"Gate min profit factor",
												h("input", {
													className: "q-input",
													type: "number",
													step: "0.01",
													value: guardDraft.gate_min_profit_factor,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																gate_min_profit_factor: e.target.value,
															}),
														);
													},
												}),
											]),
											h("label", { key: "gdd", className: "q-field" }, [
												"Gate max drawdown (R)",
												h("input", {
													className: "q-input",
													type: "number",
													step: "0.5",
													value: guardDraft.gate_max_drawdown_r,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																gate_max_drawdown_r: e.target.value,
															}),
														);
													},
												}),
											]),
											h("label", { key: "gl50", className: "q-field" }, [
												"Gate min last-50 expectancy (R)",
												h("input", {
													className: "q-input",
													type: "number",
													step: "0.01",
													value: guardDraft.gate_min_last50_r,
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																gate_min_last50_r: e.target.value,
															}),
														);
													},
												}),
											]),
										]),
										h("label", { key: "nwh", className: "q-field" }, [
											"Weekend holding",
											h(
												"select",
												{
													className: "q-select",
													value: guardDraft.no_weekend_holding
														? "block"
														: "allow",
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																no_weekend_holding: e.target.value === "block",
															}),
														);
													},
												},
												[
													h(
														"option",
														{ key: "allow", value: "allow" },
														"Allow weekend holding",
													),
													h(
														"option",
														{ key: "block", value: "block" },
														"Block & auto-flatten Fri (prop rule)",
													),
												],
											),
										]),
										h("label", { key: "noh", className: "q-field" }, [
											"Daily pre-close flatten",
											h(
												"select",
												{
													className: "q-select",
													value: guardDraft.no_overnight_holding
														? "flatten"
														: "allow",
													onChange: function (e) {
														setGuardDraft(
															Object.assign({}, guardDraft, {
																no_overnight_holding:
																	e.target.value === "flatten",
															}),
														);
													},
												},
												[
													h(
														"option",
														{ key: "allow", value: "allow" },
														"Off (allow overnight)",
													),
													h(
														"option",
														{ key: "flatten", value: "flatten" },
														"Flatten 16:45 ET daily (15m pre-close)",
													),
												],
											),
										]),
									]),
									h("div", { key: "ga", className: "q-actions" }, [
										h(
											"button",
											{
												key: "sv",
												type: "submit",
												className: "q-btn q-btn-primary",
											},
											"Save guardrails",
										),
										h(
											"button",
											{
												key: "rs",
												type: "button",
												className: "q-btn",
												onClick: function () {
													applyProfilePreset(curProfile, true);
												},
											},
											"Reset equity anchor",
										),
									]),
								],
							)
						: null,
				]);
			}

			// Tab views
			var tabContent = null;

			if (activeTab === "overview") {
				tabContent = h("div", { key: "ov", className: "q-grid-2" }, [
					h(
						"div",
						{
							key: "ov-left",
							style: { display: "flex", flexDirection: "column", gap: "16px" },
						},
						[
							renderEquityChart(),
							renderSamplingLadder(),
							h("div", { key: "gate-card", className: "q-panel" }, [
								h("div", { key: "gh", className: "q-panel-head" }, [
									h(
										"h3",
										{ key: "gt", className: "q-panel-title" },
										"Evaluation gate (R-multiples)",
									),
									h(
										"span",
										{
											key: "gp",
											className:
												"q-pill " +
												(gate.data && gate.data.pass
													? "q-pill-primary"
													: "text-text-secondary"),
										},
										gate.data && gate.data.pass
											? "Passing (" + gateTotal + "/" + gateTarget + ")"
											: gateTotal +
													"/" +
													gateTarget +
													" (" +
													gateProgress +
													"%)",
									),
								]),
								h(
									"div",
									{ key: "bar", className: "q-progress-track" },
									h("div", {
										className: "q-progress-fill",
										style: { width: gateProgress + "%" },
									}),
								),
								gate.data
									? h("div", { key: "gkv", className: "q-kv-list" }, [
											KvRow({
												k: "gsrc",
												label: "Unified sample sources",
												value: gateBreakdown,
											}),
											KvRow({
												k: "ge",
												label: "Expectancy (target >= 0.15R)",
												value: fmtSigned(
													gate.data.metrics.expectancy_r,
													3,
													"R",
												),
											}),
											KvRow({
												k: "gpf",
												label: "Profit factor (target >= 1.30)",
												value: isFinite(gate.data.metrics.profit_factor)
													? fmtNum(gate.data.metrics.profit_factor, 2)
													: "inf",
											}),
											KvRow({
												k: "gdd",
												label: "Max drawdown (limit <= 12R)",
												value:
													fmtNum(gate.data.metrics.max_drawdown_r, 2) + "R",
											}),
											KvRow({
												k: "gl50",
												label: "Recent 50 trades expectancy",
												value: fmtSigned(
													gate.data.metrics.last50_expectancy_r,
													3,
													"R",
												),
											}),
										])
									: null,
							]),
							h("div", { key: "pos-card", className: "q-panel" }, [
								h("div", { key: "ph", className: "q-panel-head" }, [
									h(
										"h3",
										{ key: "pt", className: "q-panel-title" },
										"Open broker positions",
									),
									h(
										"span",
										{
											key: "pc",
											className: "text-text-secondary",
											style: { fontSize: "12px" },
										},
										posList.length + " active",
									),
								]),
								posList.length
									? h(
											"div",
											{ key: "ptw", className: "q-table-wrap" },
											h("table", { className: "q-table" }, [
												h(
													"thead",
													{ key: "th" },
													h("tr", null, [
														h(
															"th",
															{ key: "t", className: "text-text-secondary" },
															"Ticket",
														),
														h(
															"th",
															{ key: "s", className: "text-text-secondary" },
															"Symbol",
														),
														h(
															"th",
															{
																key: "v",
																className: "q-num text-text-secondary",
															},
															"Lots",
														),
														h(
															"th",
															{
																key: "sl",
																className: "q-num text-text-secondary",
															},
															"SL / TP",
														),
														h(
															"th",
															{
																key: "p",
																className: "q-num text-text-secondary",
															},
															"Floating",
														),
													]),
												),
												h(
													"tbody",
													{ key: "tb" },
													posList.map(function (p) {
														return h("tr", { key: p.ticket }, [
															h("td", { key: "t" }, "#" + p.ticket),
															h("td", { key: "s" }, p.symbol),
															h(
																"td",
																{ key: "v", className: "q-num" },
																fmtNum(p.volume, 2),
															),
															h(
																"td",
																{
																	key: "sl",
																	className: "q-num text-text-secondary",
																},
																(p.sl || "-") + " / " + (p.tp || "-"),
															),
															h(
																"td",
																{ key: "p", className: "q-num" },
																fmtSigned(p.profit, 2),
															),
														]);
													}),
												),
											]),
										)
									: positions.error
										? h(
												"div",
												{ key: "perr", className: "q-empty text-destructive" },
												"Unable to load broker positions: " +
													explainError(positions.error),
											)
										: h(
												"div",
												{ key: "pe", className: "q-empty text-text-secondary" },
												"No open positions. Safe to switch workspaces.",
											),
							]),
						],
					),
					h(
						"div",
						{
							key: "ov-right",
							style: { display: "flex", flexDirection: "column", gap: "16px" },
						},
						[
							renderAccountProfilePanel(),
							renderMacroPanel(),
							metrics.data
								? h("div", { key: "sys-card", className: "q-panel" }, [
										h(
											"h3",
											{ key: "st", className: "q-panel-title" },
											"Control plane telemetry",
										),
										h("div", { key: "skv", className: "q-kv-list" }, [
											KvRow({
												k: "lb",
												label: "Latest closed bar",
												value: barAge(metrics.data.last_bar_at),
											}),
											KvRow({
												k: "t24",
												label: "Trades (last 24h)",
												value: metrics.data.trades_24h,
											}),
											KvRow({
												k: "pm",
												label: "Classified postmortems",
												value: metrics.data.postmortems,
											}),
											KvRow({
												k: "mg",
												label: "Database schema migrations",
												value: metrics.data.migrations_applied,
											}),
											KvRow({
												k: "db",
												label: "Active Postgres connections",
												value: metrics.data.db_connections,
											}),
										]),
									])
								: null,
						],
					),
				]);
			} else if (activeTab === "copilot") {
				tabContent = renderCoPilotTab();
			} else if (activeTab === "workspaces") {
				tabContent = h(
					"div",
					{
						key: "ws-view",
						style: { display: "flex", flexDirection: "column", gap: "16px" },
					},
					[
						h("div", { key: "ws-panel", className: "q-panel" }, [
							h("div", { key: "wsh", className: "q-panel-head" }, [
								h("div", { key: "wst" }, [
									h(
										"h3",
										{ key: "h", className: "q-panel-title" },
										"Workspaces",
									),
									h(
										"div",
										{
											key: "sub",
											className: "text-text-secondary",
											style: { fontSize: "12px" },
										},
										"Configs are immutable except the UTC trading session window. Only one workspace may be live at a time, and activation requires a flat account.",
									),
								]),
								h(
									"button",
									{
										key: "new-ws",
										type: "button",
										className: showCreate ? "q-btn" : "q-btn q-btn-primary",
										onClick: function () {
											setShowCreate(!showCreate);
										},
									},
									showCreate ? "Hide form" : "New draft workspace",
								),
							]),
							showCreate
								? h(
										"div",
										{
											key: "create-box",
											style: {
												paddingTop: "10px",
												borderTop: "1px solid var(--color-border)",
												display: "flex",
												flexDirection: "column",
												gap: "12px",
											},
										},
										[
											h("div", { key: "fg", className: "q-form-grid" }, [
												h(
													"label",
													{
														key: "f-name",
														className: "q-field text-text-secondary",
													},
													"Workspace name",
													[
														h("input", {
															key: "in",
															className: "q-input",
															placeholder: "e.g. BTCUSD M15 DV-ZScore v1",
															value: draft.name,
															onChange: function (e) {
																editDraft("name", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-inst",
														className: "q-field text-text-secondary",
													},
													"USD instrument",
													[
														h(
															"select",
															{
																key: "sel",
																className: "q-input",
																value: draft.instrument,
																onChange: function (e) {
																	editDraft("instrument", e.target.value);
																},
															},
															INSTRUMENTS.map(function (inst) {
																return h(
																	"option",
																	{ key: inst.tag, value: inst.tag },
																	inst.tag,
																);
															}),
														),
													],
												),
												h(
													"label",
													{
														key: "f-sym",
														className: "q-field text-text-secondary",
													},
													"MT5 broker symbol",
													[
														h("input", {
															key: "in",
															className: "q-input",
															value: draft.broker_symbol,
															onChange: function (e) {
																editDraft("broker_symbol", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-tf",
														className: "q-field text-text-secondary",
													},
													"Timeframe",
													[
														h(
															"select",
															{
																key: "sel",
																className: "q-input",
																value: draft.timeframe,
																onChange: function (e) {
																	editDraft("timeframe", e.target.value);
																},
															},
															TIMEFRAMES.map(function (tf) {
																return h("option", { key: tf, value: tf }, tf);
															}),
														),
													],
												),
												h(
													"label",
													{
														key: "f-fam",
														className: "q-field text-text-secondary",
													},
													"Strategy family",
													[
														h(
															"select",
															{
																key: "sel",
																className: "q-input",
																value: draft.family,
																onChange: function (e) {
																	editDraft("family", e.target.value);
																},
															},
															FAMILIES.map(function (f) {
																return h(
																	"option",
																	{ key: f.id, value: f.id },
																	f.label,
																);
															}),
														),
													],
												),
												h(
													"label",
													{
														key: "f-start",
														className: "q-field text-text-secondary",
													},
													"Session start (UTC)",
													[
														h("input", {
															key: "in",
															className: "q-input",
															value: draft.start,
															onChange: function (e) {
																editDraft("start", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-end",
														className: "q-field text-text-secondary",
													},
													"Session end (UTC)",
													[
														h("input", {
															key: "in",
															className: "q-input",
															value: draft.end,
															onChange: function (e) {
																editDraft("end", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-rr",
														className: "q-field text-text-secondary",
													},
													"Target R:R (>= 0.7)",
													[
														h("input", {
															key: "in",
															className: "q-input",
															type: "number",
															step: "0.1",
															value: draft.rr,
															onChange: function (e) {
																editDraft("rr", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-wr",
														className: "q-field text-text-secondary",
													},
													"Target win rate %",
													[
														h("input", {
															key: "in",
															className: "q-input",
															type: "number",
															step: "1",
															value: draft.wr,
															onChange: function (e) {
																editDraft("wr", e.target.value);
															},
														}),
													],
												),
												h(
													"label",
													{
														key: "f-dd",
														className: "q-field text-text-secondary",
													},
													"Daily DD limit % (<= 20)",
													[
														h("input", {
															key: "in",
															className: "q-input",
															type: "number",
															step: "0.5",
															value: draft.dd,
															onChange: function (e) {
																editDraft("dd", e.target.value);
															},
														}),
													],
												),
											]),
											h("div", { key: "calc", className: "q-panel-head" }, [
												h(
													"span",
													{
														key: "cm",
														className: "text-text-secondary",
														style: { fontSize: "12px" },
													},
													"Break-even WR at " +
														fmtNum(rrNum, 2) +
														"R is " +
														fmtNum(breakevenWR, 1) +
														"% | Implied expectancy: " +
														fmtSigned(impliedE, 3, "R / trade") +
														(draftValid
															? ""
															: " — check WR, R:R >= 0.7, and DD <= 20%"),
												),
												h(
													"button",
													{
														key: "save",
														type: "button",
														className: "q-btn q-btn-primary",
														disabled: !draftValid,
														onClick: submitDraft,
													},
													"Create draft",
												),
											]),
										],
									)
								: null,
							windowEdit
								? h(
										"form",
										{
											key: "window-edit",
											onSubmit: saveTradeWindow,
											className: "q-callout",
											style: {
												display: "flex",
												flexDirection: "column",
												gap: "10px",
											},
										},
										[
											h(
												"div",
												{ key: "wt", className: "q-step-title" },
												"Edit trading window — workspace #" +
													windowEdit.id +
													(windowEdit.name ? " " + windowEdit.name : ""),
											),
											h("div", { key: "wg", className: "q-form-grid" }, [
												h(
													"label",
													{ key: "ws", className: "q-field" },
													"Session start (UTC)",
													h("input", {
														className: "q-input",
														placeholder: "14:00",
														value: windowEdit.start,
														onChange: function (e) {
															setWindowEdit(
																Object.assign({}, windowEdit, {
																	start: e.target.value,
																}),
															);
														},
													}),
												),
												h(
													"label",
													{ key: "we", className: "q-field" },
													"Session end (UTC)",
													h("input", {
														className: "q-input",
														placeholder: "20:00",
														value: windowEdit.end,
														onChange: function (e) {
															setWindowEdit(
																Object.assign({}, windowEdit, {
																	end: e.target.value,
																}),
															);
														},
													}),
												),
											]),
											h("div", { key: "wa", className: "q-actions" }, [
												h(
													"button",
													{
														key: "save",
														type: "submit",
														className: "q-btn q-btn-primary",
														disabled: windowBusy,
													},
													windowBusy ? "Saving..." : "Save window",
												),
												h(
													"button",
													{
														key: "cancel",
														type: "button",
														className: "q-btn q-btn-ghost",
														onClick: function () {
															setWindowEdit(null);
														},
													},
													"Cancel",
												),
											]),
										],
									)
								: null,
							wsList.length
								? h(
										"div",
										{ key: "wtw", className: "q-table-wrap" },
										h("table", { className: "q-table" }, [
											h(
												"thead",
												{ key: "th" },
												h("tr", null, [
													h(
														"th",
														{ key: "id", className: "text-text-secondary" },
														"Workspace",
													),
													h(
														"th",
														{ key: "sym", className: "text-text-secondary" },
														"Symbol / TF",
													),
													h(
														"th",
														{ key: "win", className: "text-text-secondary" },
														"Window UTC",
													),
													h(
														"th",
														{ key: "fam", className: "text-text-secondary" },
														"Strategy family",
													),
													h(
														"th",
														{
															key: "dd",
															className: "q-num text-text-secondary",
														},
														"Daily DD",
													),
													h(
														"th",
														{ key: "by", className: "text-text-secondary" },
														"Source",
													),
													h(
														"th",
														{ key: "st", className: "text-text-secondary" },
														"Status",
													),
													h(
														"th",
														{
															key: "ac",
															className: "q-num text-text-secondary",
														},
														"Actions",
													),
												]),
											),
											h(
												"tbody",
												{ key: "tb" },
												wsList.map(function (w) {
													var delKey = "del-" + w.id;
													return h("tr", { key: w.id }, [
														h("td", { key: "id" }, "#" + w.id + " " + w.name),
														h(
															"td",
															{ key: "sym" },
															w.symbol + " " + w.timeframe,
														),
														h(
															"td",
															{ key: "win" },
															(w.session_start_utc || "-") +
																"–" +
																(w.session_end_utc || "-") +
																" UTC",
														),
														h(
															"td",
															{ key: "fam", className: "text-text-secondary" },
															w.strategy_family || "-",
														),
														h(
															"td",
															{ key: "dd", className: "q-num" },
															fmtNum(w.daily_dd_pct, 1) + "%",
														),
														h(
															"td",
															{ key: "by", className: "text-text-secondary" },
															w.created_by || "-",
														),
														h(
															"td",
															{ key: "st" },
															h(
																"span",
																{
																	className:
																		"q-pill " +
																		(w.status === "live"
																			? "q-pill-primary"
																			: "text-text-secondary"),
																},
																w.status +
																	(w.status === "live" && data.paused
																		? " (paused)"
																		: ""),
															),
														),
														h(
															"td",
															{ key: "ac", className: "q-num" },
															w.status === "live"
																? h(
																		"span",
																		{ className: "text-text-secondary" },
																		"Active",
																	)
																: h(
																		"span",
																		{
																			className: "q-actions",
																			style: { justifyContent: "flex-end" },
																		},
																		[
																			h(
																				"button",
																				{
																					key: "act",
																					type: "button",
																					className: "q-btn",
																					disabled:
																						w.status !== "draft" &&
																						w.status !== "paper",
																					title:
																						w.status !== "draft" &&
																						w.status !== "paper"
																							? "Archived workspaces cannot be re-activated; clone as a new draft"
																							: "Flatten current live positions (if any) and switch live",
																					onClick: function () {
																						activateWorkspace(w.id);
																					},
																				},
																				"Activate",
																			),
																			h(
																				"button",
																				{
																					key: "window",
																					type: "button",
																					className: "q-btn q-btn-ghost",
																					disabled: w.status === "archived",
																					title:
																						w.status === "archived"
																							? "Archived workspaces keep their historical trading window"
																							: "Edit UTC trading session window in place",
																					onClick: function () {
																						openTradeWindowEditor(w);
																					},
																				},
																				"Edit window",
																			),
																			h(
																				"button",
																				{
																					key: "clone",
																					type: "button",
																					className: "q-btn q-btn-ghost",
																					title:
																						"Clone this config into a new draft with lineage (gets its own forward test)",
																					onClick: function () {
																						cloneWorkspace(w.id);
																					},
																				},
																				"Clone",
																			),
																			confirmAction === delKey
																				? h(
																						"button",
																						{
																							key: "del-yes",
																							type: "button",
																							className: "q-btn q-btn-danger",
																							onClick: function () {
																								deleteWorkspace(w.id);
																							},
																						},
																						"Confirm delete",
																					)
																				: h(
																						"button",
																						{
																							key: "del",
																							type: "button",
																							className: "q-btn q-btn-ghost",
																							onClick: function () {
																								setConfirmAction(delKey);
																							},
																						},
																						"Delete",
																					),
																		],
																	),
														),
													]);
												}),
											),
										]),
									)
								: h(
										"div",
										{ key: "wse", className: "q-empty text-text-secondary" },
										"No workspaces yet. Create your first draft above.",
									),
						]),
						h("div", { key: "paper-panel", className: "q-panel" }, [
							h("div", { key: "pph", className: "q-panel-head" }, [
								h(
									"h3",
									{ key: "ppt", className: "q-panel-title" },
									"Paper tracks (continuous shadow)",
								),
							]),
							(paperTracks.data && paperTracks.data.paper_tracks
								? paperTracks.data.paper_tracks
								: []
							).length
								? h(
										"div",
										{ key: "ppw", className: "q-table-wrap" },
										h("table", { className: "q-table" }, [
											h(
												"thead",
												{ key: "ppth" },
												h("tr", null, [
													h(
														"th",
														{ key: "s", className: "text-text-secondary" },
														"Symbol",
													),
													h(
														"th",
														{ key: "st", className: "text-text-secondary" },
														"Mode",
													),
													h(
														"th",
														{
															key: "n",
															className: "q-num text-text-secondary",
														},
														"Closed",
													),
													h(
														"th",
														{ key: "op", className: "text-text-secondary" },
														"Open paper position",
													),
													h(
														"th",
														{
															key: "eq",
															className: "q-num text-text-secondary",
														},
														"Equity",
													),
													h(
														"th",
														{ key: "lb", className: "text-text-secondary" },
														"Last bar UTC",
													),
												]),
											),
											h(
												"tbody",
												{ key: "pptb" },
												(paperTracks.data.paper_tracks || []).map(
													function (pt) {
														var ws = pt.workspace || {};
														var metrics = pt.metrics || {};
														var op = pt.open_position || {};
														var hasOpen = op && op.side;
														return h("tr", { key: "pt-" + pt.id }, [
															h(
																"td",
																{ key: "s" },
																(ws.instrument || "-") +
																	" " +
																	(ws.timeframe || ""),
															),
															h("td", { key: "st" }, ws.status || "-"),
															h(
																"td",
																{ key: "n", className: "q-num" },
																String(metrics.n || 0),
															),
															h(
																"td",
																{ key: "op", className: "text-text-secondary" },
																hasOpen
																	? op.side +
																			" @ " +
																			fmtNum(op.entry, 5) +
																			" (" +
																			fmtSigned(op.unrealized_r, 2, "R") +
																			")"
																	: "flat",
															),
															h(
																"td",
																{ key: "eq", className: "q-num" },
																fmtNum(pt.equity, 2),
															),
															h("td", { key: "lb" }, shortUtc(pt.last_bar_ts)),
														]);
													},
												),
											),
										]),
									)
								: h(
										"div",
										{ key: "ppe", className: "q-empty text-text-secondary" },
										"No running paper tracks.",
									),
						]),
					],
				);
			} else if (activeTab === "rsi") {
				tabContent = h("div", { key: "rsi-view", className: "q-grid-2" }, [
					renderMacroPanel(),
					h(
						"div",
						{
							key: "rsi-right",
							style: { display: "flex", flexDirection: "column", gap: "16px" },
						},
						[
							renderSamplingLadder(),
							h("div", { key: "cyc-panel", className: "q-panel" }, [
								h(
									"h3",
									{ key: "ct", className: "q-panel-title" },
									"RSI improvement cycles",
								),
								cycleList.length
									? h(
											"div",
											{ key: "ctw", className: "q-table-wrap" },
											h("table", { className: "q-table" }, [
												h(
													"thead",
													{ key: "th" },
													h("tr", null, [
														h(
															"th",
															{ key: "id", className: "text-text-secondary" },
															"Cycle",
														),
														h(
															"th",
															{
																key: "n",
																className: "q-num text-text-secondary",
															},
															"Sample",
														),
														h(
															"th",
															{
																key: "wr",
																className: "q-num text-text-secondary",
															},
															"WR",
														),
														h(
															"th",
															{
																key: "ws",
																className: "q-num text-text-secondary",
															},
															"Draft created",
														),
													]),
												),
												h(
													"tbody",
													{ key: "tb" },
													cycleList.slice(0, 8).map(function (c) {
														return h("tr", { key: c.id }, [
															h("td", { key: "id" }, "#" + c.id),
															h(
																"td",
																{ key: "n", className: "q-num" },
																c.sample_size,
															),
															h(
																"td",
																{ key: "wr", className: "q-num" },
																fmtNum(c.win_rate, 1) + "%",
															),
															h(
																"td",
																{ key: "ws", className: "q-num" },
																c.created_workspace_id
																	? "Draft #" + c.created_workspace_id
																	: "None (rejected)",
															),
														]);
													}),
												),
											]),
										)
									: h(
											"div",
											{ key: "ce", className: "q-empty text-text-secondary" },
											"No RSI cycles recorded yet. Hermes checks every 30m once sample size or regime alarms fire.",
										),
							]),
							h("div", { key: "pm-panel", className: "q-panel" }, [
								h(
									"h3",
									{ key: "pt", className: "q-panel-title" },
									"Recent SIL postmortems",
								),
								pmList.length
									? h(
											"div",
											{ key: "pmw", className: "q-table-wrap" },
											h("table", { className: "q-table" }, [
												h(
													"thead",
													{ key: "th" },
													h("tr", null, [
														h(
															"th",
															{ key: "tk", className: "text-text-secondary" },
															"Ticket",
														),
														h(
															"th",
															{ key: "cat", className: "text-text-secondary" },
															"Category",
														),
														h(
															"th",
															{
																key: "r",
																className: "q-num text-text-secondary",
															},
															"Net R",
														),
														h(
															"th",
															{ key: "rw", className: "text-text-secondary" },
															"Rewrite?",
														),
													]),
												),
												h(
													"tbody",
													{ key: "tb" },
													pmList.slice(0, 10).map(function (p) {
														return h("tr", { key: p.ticket }, [
															h("td", { key: "tk" }, "#" + p.ticket),
															h("td", { key: "cat" }, p.category),
															h(
																"td",
																{ key: "r", className: "q-num" },
																fmtSigned(p.pnl_r, 2, "R"),
															),
															h(
																"td",
																{ key: "rw", className: "text-text-secondary" },
																p.rewrite_allowed ? "Yes" : "No",
															),
														]);
													}),
												),
											]),
										)
									: h(
											"div",
											{ key: "pme", className: "q-empty text-text-secondary" },
											"No classified postmortems yet.",
										),
							]),
						],
					),
				]);
			} else {
				tabContent = h("div", { key: "tr-panel", className: "q-panel" }, [
					h("div", { key: "trh", className: "q-panel-head" }, [
						h(
							"h3",
							{ key: "trt", className: "q-panel-title" },
							"Live workspace trade ledger",
						),
						h(
							"span",
							{
								key: "trc",
								className: "text-text-secondary",
								style: { fontSize: "12px" },
							},
							"Scoped to live workspace only",
						),
					]),
					tradeList.length
						? h(
								"div",
								{ key: "ttw", className: "q-table-wrap" },
								h("table", { className: "q-table" }, [
									h(
										"thead",
										{ key: "th" },
										h("tr", null, [
											h(
												"th",
												{ key: "tm", className: "text-text-secondary" },
												"Closed (UTC)",
											),
											h(
												"th",
												{ key: "sd", className: "text-text-secondary" },
												"Side",
											),
											h(
												"th",
												{ key: "sy", className: "text-text-secondary" },
												"Symbol",
											),
											h(
												"th",
												{ key: "pr", className: "q-num text-text-secondary" },
												"Open -> Close",
											),
											h(
												"th",
												{ key: "r", className: "q-num text-text-secondary" },
												"Net R",
											),
											h(
												"th",
												{ key: "p", className: "q-num text-text-secondary" },
												"Net PnL",
											),
											h(
												"th",
												{ key: "rs", className: "text-text-secondary" },
												"Exit",
											),
										]),
									),
									h(
										"tbody",
										{ key: "tb" },
										tradeList.map(function (t) {
											return h("tr", { key: t.ticket }, [
												h(
													"td",
													{ key: "tm", className: "text-text-secondary" },
													shortUtc(t.closed_at),
												),
												h("td", { key: "sd" }, t.side),
												h("td", { key: "sy" }, t.symbol),
												h(
													"td",
													{ key: "pr", className: "q-num text-text-secondary" },
													fmtNum(t.open_price, 2) +
														" -> " +
														fmtNum(t.close_price, 2),
												),
												h(
													"td",
													{ key: "r", className: "q-num" },
													fmtSigned(t.r_multiple, 2, "R"),
												),
												h(
													"td",
													{ key: "p", className: "q-num" },
													fmtSigned(t.pnl, 2),
												),
												h(
													"td",
													{ key: "rs", className: "text-text-secondary" },
													t.exit_reason || "-",
												),
											]);
										}),
									),
								]),
							)
						: h(
								"div",
								{ key: "te", className: "q-empty text-text-secondary" },
								"No closed trades recorded for the live workspace yet.",
							),
				]);
			}

			return h("div", { className: "q-root text-text-primary" }, [
				commandBar,
				notice.text
					? h(
							"div",
							{
								key: "notice",
								className:
									"q-banner" + (notice.danger ? " q-banner-danger" : ""),
							},
							[
								h("span", { key: "nt" }, notice.text),
								h(
									"button",
									{
										key: "nd",
										type: "button",
										className: "q-btn q-btn-ghost",
										onClick: function () {
											setNotice({ text: "", danger: false });
										},
									},
									"Dismiss",
								),
							],
						)
					: null,
				kpiStrip,
				tabBar,
				tabContent,
			]);
		}

		function HeaderPeek() {
			var state = useJson(API + "/state", 0);
			if (!state.data) return null;
			var d = state.data;
			return h(
				"span",
				{
					className: "text-text-secondary",
					style: { fontSize: "12px", fontVariantNumeric: "tabular-nums" },
					title: "Quant account equity and today's PnL",
				},
				"Quant " + fmtNum(d.equity, 2) + " (" + fmtSigned(d.day_pnl, 2) + ")",
			);
		}

		return {
			QuantPage: QuantPage,
			HeaderPeek: HeaderPeek,
		};
	}

	window.__QUANT_DASHBOARD_FACTORY__ = createQuantDashboard;

	var legacySDK = window.__HERMES_PLUGIN_SDK__;
	var components;
	if (legacySDK && legacySDK.React && window.__HERMES_PLUGINS__) {
		components = createQuantDashboard(legacySDK);
		window.__HERMES_PLUGINS__.register("quant", components.QuantPage);
		if (window.__HERMES_PLUGINS__.registerSlot) {
			window.__HERMES_PLUGINS__.registerSlot(
				"quant",
				"header-right",
				components.HeaderPeek,
			);
		}
	}
})();
