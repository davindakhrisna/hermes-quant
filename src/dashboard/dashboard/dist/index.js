(function () {
	"use strict";

	function createQuantDashboard(SDK) {
		var React = SDK.React;
		var h = React.createElement;
		var API = "/api/plugins/quant";
		var POLL_MS = 5000;
		var CANONICAL = ["BTCUSD", "USTEC", "XAUUSD"];
		var TIMEFRAMES = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"];
		var FAMILIES = [
			"mean-reversion",
			"technical-basic",
			"donchian-breakout",
			"scalp-momentum",
			"dv-zscore-regime",
			"htf-trend-pullback",
			"weekly-sniper",
		];
		var TABS = [
			{ id: "overview", label: "Overview" },
			{ id: "analytics", label: "Analytics" },
			{ id: "workspaces", label: "Strategies" },
			{ id: "symbols", label: "Symbols" },
			{ id: "broker", label: "Broker" },
			{ id: "execution", label: "Execution" },
			{ id: "replay", label: "Replay & Shadow" },
			{ id: "ai", label: "AI Lab" },
			{ id: "controls", label: "Risk & Controls" },
			{ id: "system", label: "System" },
		];

		function num(value, digits) {
			if (value === null || value === undefined || value === "") return "-";
			var n = Number(value);
			if (!isFinite(n)) return "-";
			return n.toLocaleString(undefined, {
				minimumFractionDigits: digits === undefined ? 2 : digits,
				maximumFractionDigits: digits === undefined ? 2 : digits,
			});
		}

		function signed(value, digits) {
			var n = Number(value);
			if (!isFinite(n)) return "-";
			return (n > 0 ? "+" : "") + num(n, digits === undefined ? 2 : digits);
		}

		function pct(value, digits) {
			var n = Number(value);
			if (!isFinite(n)) return "-";
			return num(n, digits === undefined ? 1 : digits) + "%";
		}

		function shortTime(value) {
			if (!value) return "-";
			return String(value).replace("T", " ").replace("Z", "").slice(0, 19);
		}

		function age(value) {
			if (!value) return "no bars";
			var sec = Math.max(
				0,
				Math.round((Date.now() - new Date(value).getTime()) / 1000),
			);
			if (!isFinite(sec)) return "unknown";
			if (sec < 120) return sec + "s ago";
			if (sec < 7200) return Math.round(sec / 60) + "m ago";
			if (sec < 172800) return Math.round(sec / 3600) + "h ago";
			return Math.round(sec / 86400) + "d ago";
		}

		function cls() {
			return Array.prototype.slice.call(arguments).filter(Boolean).join(" ");
		}

		function textOf(value) {
			if (value === null || value === undefined) return "";
			if (typeof value === "string") return value;
			try {
				return JSON.stringify(value);
			} catch (err) {
				return String(value);
			}
		}

		function statusBadge(status) {
			var tone = "q-badge";
			if (status === "live") tone += " q-badge-live";
			else if (status === "passed" || status === "paper")
				tone += " q-badge-pos";
			else if (status === "failed" || status === "timeout")
				tone += " q-badge-neg";
			else if (status === "running" || status === "draft")
				tone += " q-badge-warn";
			return h("span", { className: tone }, String(status || "unknown"));
		}

		function useJson(path, rev, interval) {
			var state = React.useState({ data: null, error: null, loading: true });
			var value = state[0];
			var setValue = state[1];
			React.useEffect(
				function () {
					var alive = true;
					if (!path) {
						setValue({ data: null, error: null, loading: false });
						return function () {};
					}
					function tick() {
						SDK.fetchJSON(API + path)
							.then(function (data) {
								if (alive)
									setValue({ data: data, error: null, loading: false });
							})
							.catch(function (err) {
								if (alive)
									setValue({ data: null, error: String(err), loading: false });
							});
					}
					tick();
					var handle = setInterval(tick, interval || POLL_MS);
					return function () {
						alive = false;
						clearInterval(handle);
					};
				},
				[path, rev, interval],
			);
			return value;
		}

		function request(path, options) {
			var opts = options || {};
			opts.headers = Object.assign(
				{ "Content-Type": "application/json" },
				opts.headers || {},
			);
			return SDK.fetchJSON(API + path, opts);
		}

		function post(path, body) {
			return request(path, {
				method: "POST",
				body: JSON.stringify(body || {}),
			});
		}

		function del(path) {
			return request(path, { method: "DELETE" });
		}

		function Kpi(props) {
			return h(
				"div",
				{ className: "q-kpi" },
				h("div", { className: "q-kpi-label" }, props.label),
				h("div", { className: cls("q-kpi-value", props.tone) }, props.value),
				props.sub ? h("div", { className: "q-kpi-sub" }, props.sub) : null,
			);
		}

		function Card(props) {
			return h(
				"section",
				{ className: cls("q-card", props.className) },
				props.title || props.sub
					? h(
							"div",
							{ className: "q-card-head" },
							h(
								"div",
								{ className: "q-stack", style: { gap: "2px" } },
								props.title
									? h("h3", { className: "q-card-title" }, props.title)
									: null,
								props.sub
									? h("div", { className: "q-card-sub" }, props.sub)
									: null,
							),
							props.actions
								? h("div", { className: "q-row-tight" }, props.actions)
								: null,
						)
					: null,
				props.children,
			);
		}

		function Notice(props) {
			if (!props.notice || !props.notice.text) return null;
			return h(
				"div",
				{
					className: cls(
						"q-banner",
						props.notice.kind === "error"
							? "q-banner-danger"
							: props.notice.kind === "ok"
								? "q-banner-ok"
								: "",
					),
				},
				h("span", { className: "q-wrap" }, props.notice.text),
				h(
					"button",
					{
						className: "q-button q-button-ghost q-button-sm",
						onClick: props.onClear,
					},
					"Dismiss",
				),
			);
		}

		function ErrorLine(props) {
			if (!props.error) return null;
			return h(
				"div",
				{ className: "q-banner q-banner-danger q-wrap" },
				props.error,
			);
		}

		function Empty(props) {
			return h(
				"div",
				{ className: "q-empty" },
				props.children || "No records yet.",
			);
		}

		function Kv(props) {
			return h(
				"dl",
				{ className: "q-kv" },
				(props.items || []).map(function (item) {
					return h(
						React.Fragment,
						{ key: item[0] },
						h("dt", null, item[0]),
						h(
							"dd",
							null,
							item[1] === null || item[1] === undefined ? "-" : String(item[1]),
						),
					);
				}),
			);
		}

		function Progress(props) {
			var target = Number(props.target) || 1;
			var value = Math.max(
				0,
				Math.min(100, (Number(props.value) / target) * 100),
			);
			return h(
				"div",
				{ className: "q-progress", title: props.title || "" },
				h("div", {
					className: cls("q-progress-fill", props.pass ? "is-pass" : ""),
					style: { width: value + "%" },
				}),
			);
		}

		function GateSummary(props) {
			var gate = props.gate || {};
			var metrics = gate.metrics || {};
			var reasons = gate.reasons || [];
			var sources = gate.sources || {};
			return h(
				"div",
				{ className: "q-stack" },
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-row-tight" },
						h(
							"span",
							{
								className: cls(
									"q-badge",
									gate.pass ? "q-badge-pos" : "q-badge-neg",
								),
							},
							gate.pass ? "GATE PASS" : "GATE FAIL",
						),
						h(
							"span",
							{ className: "q-muted q-small" },
							num(gate.progress || metrics.n || 0, 0) +
								" / " +
								num(gate.target || 200, 0) +
								" samples",
						),
					),
					h(
						"span",
						{ className: "q-muted q-small" },
						"sources: hist " +
							(sources.historical_paper || 0) +
							" | paper " +
							(sources.paper || 0) +
							" | live " +
							(sources.live || 0),
					),
				),
				h(Progress, {
					value: gate.progress || metrics.n || 0,
					target: gate.target || 200,
					pass: gate.pass,
				}),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Expectancy",
						value: signed(metrics.expectancy_r, 4) + "R",
						tone: metrics.expectancy_r > 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Profit factor",
						value: num(metrics.profit_factor, 2),
						tone: metrics.profit_factor >= 1.15 ? "q-pos" : "q-warn",
					}),
					h(Kpi, {
						label: "Max DD",
						value: num(metrics.max_drawdown_r, 2) + "R",
						tone: metrics.max_drawdown_r <= 18 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Last 50",
						value: signed(metrics.last50_expectancy_r, 4) + "R",
						tone: metrics.last50_expectancy_r >= 0 ? "q-pos" : "q-neg",
					}),
				),
				reasons.length
					? h(
							"div",
							{ className: "q-row-tight" },
							reasons.map(function (reason, idx) {
								return h(
									"span",
									{ key: idx, className: "q-badge q-badge-warn" },
									reason,
								);
							}),
						)
					: h(
							"div",
							{ className: "q-muted q-small" },
							"All deterministic gate checks passed.",
						),
			);
		}

		function linePoints(values, width, height) {
			if (!values.length) return { line: "", area: "", min: 0, max: 0 };
			var min = Math.min.apply(null, values);
			var max = Math.max.apply(null, values);
			if (min === max) max = min + 1;
			var pad = 4;
			var points = values.map(function (v, idx) {
				var x =
					values.length === 1
						? width / 2
						: pad + (idx / (values.length - 1)) * (width - pad * 2);
				var y = height - pad - ((v - min) / (max - min)) * (height - pad * 2);
				return [Number(x.toFixed(2)), Number(y.toFixed(2))];
			});
			var line = points
				.map(function (p, idx) {
					return (idx ? "L" : "M") + p[0] + " " + p[1];
				})
				.join(" ");
			var area =
				line +
				" L " +
				points[points.length - 1][0] +
				" " +
				(height - pad) +
				" L " +
				points[0][0] +
				" " +
				(height - pad) +
				" Z";
			return { line: line, area: area, min: min, max: max };
		}

		function LineChart(props) {
			var values = (props.values || []).map(Number).filter(function (v) {
				return isFinite(v);
			});
			if (!values.length)
				return h(Empty, null, props.empty || "No chart series yet.");
			var width = 720;
			var height = props.height || 190;
			var chart = linePoints(values, width, height);
			return h(
				"div",
				{ className: "q-stack", style: { gap: "6px" } },
				h(
					"svg",
					{
						className: "q-chart",
						viewBox: "0 0 " + width + " " + height,
						role: "img",
						"aria-label": props.label || "line chart",
					},
					h("line", {
						className: "q-chart-axis",
						x1: 0,
						y1: height - 4,
						x2: width,
						y2: height - 4,
					}),
					h("line", {
						className: "q-chart-axis",
						x1: 0,
						y1: 4,
						x2: width,
						y2: 4,
					}),
					h("path", { className: "q-chart-area", d: chart.area }),
					h("path", { className: "q-chart-line", d: chart.line }),
				),
				h(
					"div",
					{ className: "q-row q-small q-muted" },
					h("span", null, "min " + num(chart.min, 2)),
					h("span", null, "last " + signed(values[values.length - 1], 2)),
					h("span", null, "max " + num(chart.max, 2)),
				),
			);
		}

		function Histogram(props) {
			var values = props.values || [];
			if (!values.length) return h(Empty, null, "No R samples yet.");
			var buckets = [
				{ label: "<-1R", lo: -Infinity, hi: -1 },
				{ label: "-1..0", lo: -1, hi: 0 },
				{ label: "0..1", lo: 0, hi: 1 },
				{ label: "1..2", lo: 1, hi: 2 },
				{ label: ">2R", lo: 2, hi: Infinity },
			];
			var counts = buckets.map(function (bucket) {
				return values.filter(function (v) {
					return v > bucket.lo && v <= bucket.hi;
				}).length;
			});
			var maxCount = Math.max.apply(null, counts.concat([1]));
			var width = 720;
			var height = 150;
			var barWidth = (width - 20) / buckets.length;
			return h(
				"svg",
				{
					className: "q-chart",
					viewBox: "0 0 " + width + " " + height,
					role: "img",
					"aria-label": "R distribution",
				},
				buckets.map(function (bucket, idx) {
					var barHeight = (counts[idx] / maxCount) * (height - 36);
					var x = 10 + idx * barWidth + 8;
					var y = height - 24 - barHeight;
					var tone = bucket.hi <= 0 ? "q-chart-bar-neg" : "q-chart-bar-pos";
					return h(
						"g",
						{ key: bucket.label },
						h("rect", {
							className: tone,
							x: x,
							y: y,
							width: Math.max(8, barWidth - 16),
							height: Math.max(2, barHeight),
							rx: 2,
						}),
						h(
							"text",
							{
								className: "q-chart-text",
								x: x + (barWidth - 16) / 2,
								y: height - 8,
								textAnchor: "middle",
							},
							bucket.label,
						),
						h(
							"text",
							{
								className: "q-chart-text",
								x: x + (barWidth - 16) / 2,
								y: Math.max(10, y - 4),
								textAnchor: "middle",
							},
							String(counts[idx]),
						),
					);
				}),
			);
		}

		function OverviewView(props) {
			var state = useJson("/state", props.rev);
			var settings = useJson("/settings", props.rev);
			var summary = useJson("/summary", props.rev);
			var gate = useJson("/gate", props.rev);
			var slots = useJson("/slots", props.rev);
			var cycles = useJson("/cycles", props.rev);
			var pending = useJson("/rsi-pending?min_sample=15", props.rev);
			var equity = useJson("/equity-curve", props.rev);
			var st = state.data || {};
			var sm = summary.data || {};
			var s = settings.data || {};
			var slotList = (slots.data && slots.data.slots) || [];
			var cyc = (cycles.data && cycles.data.cycles) || [];
			var eqPoints = (equity.data && equity.data.points) || [];
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: state.error || settings.error }),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Account equity",
						value: num(st.equity, 2),
						sub: "Day PnL " + signed(st.day_pnl, 2),
						tone: Number(st.day_pnl) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Open positions",
						value: num(st.open_positions || 0, 0),
						sub: "Live workspace " + (st.live_workspace_id || "none"),
					}),
					h(Kpi, {
						label: "Closed trades",
						value: num(sm.trades || 0, 0),
						sub: "Win rate " + pct(sm.win_rate, 1),
					}),
					h(Kpi, {
						label: "Expectancy",
						value: signed(sm.expectancy_r, 4) + "R",
						sub: "Net PnL " + signed(sm.net_pnl, 2),
						tone: Number(sm.expectancy_r) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Execution mode",
						value: String(s.execution_mode || "auto"),
						sub: s.allow_live ? "Live orders enabled" : "Live orders locked",
					}),
					h(Kpi, {
						label: "Bar freshness",
						value: age(st.last_bar_at),
						sub: "UTC " + shortTime(st.last_bar_at),
					}),
				),
				h(
					"div",
					{ className: "q-grid-sidebar" },
					h(
						"div",
						{ className: "q-stack" },
						h(
							Card,
							{
								className: "q-gate-panel",
								title: "R-Gate live verdict",
								sub: "Unified ledger: historical paper + pre-live paper + live execution.",
								actions: h(
									"button",
									{
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("workspaces");
										},
									},
									"Strategy lab",
								),
							},
							h(GateSummary, { gate: gate.data || {} }),
						),
						h(
							Card,
							{
								title: "Active instrument slots",
								sub: "One live workspace and persistent paper shadows per canonical instrument.",
								actions: h(
									"button",
									{
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("replay");
										},
									},
									"Replay queue",
								),
							},
							slotList.length
								? h(
										"div",
										{ className: "q-scroll" },
										h(
											"table",
											{ className: "q-table" },
											h(
												"thead",
												null,
												h(
													"tr",
													null,
													h("th", null, "Slot"),
													h("th", null, "Instrument"),
													h("th", null, "Status"),
													h("th", null, "Family"),
													h("th", null, "Trades"),
													h("th", { className: "q-num" }, "Win rate"),
												),
											),
											h(
												"tbody",
												null,
												slotList.map(function (slot) {
													var ws = slot.workspace || slot;
													var trades = slot.trades || [];
													var wins = trades.filter(function (t) {
														return Number(t.r_multiple) > 0;
													}).length;
													return h(
														"tr",
														{ key: slot.id },
														h(
															"td",
															null,
															"#" + slot.id + " " + (ws.name || ""),
														),
														h(
															"td",
															null,
															String(ws.instrument || ws.symbol || "-"),
														),
														h(
															"td",
															null,
															statusBadge(ws.status || slot.status),
														),
														h(
															"td",
															{ className: "q-wrap" },
															String(ws.strategy_family || "-"),
														),
														h(
															"td",
															{ className: "q-num" },
															String(trades.length),
														),
														h(
															"td",
															{ className: "q-num" },
															trades.length
																? pct((wins / trades.length) * 100, 1)
																: "-",
														),
													);
												}),
											),
										),
									)
								: h(
										Empty,
										null,
										"No paper or live slots yet. The optimizer seeds canonical drafts automatically.",
									),
						),
						h(
							Card,
							{
								title: "Equity curve",
								sub: "Live workspace cumulative equity from closed trades.",
							},
							h(LineChart, {
								values: eqPoints.map(function (p) {
									return p.equity;
								}),
								label: "equity curve",
								empty: "No live equity points yet.",
							}),
						),
					),
					h(
						"div",
						{ className: "q-stack" },
						h(
							Card,
							{
								title: "Self-improvement (RSI)",
								sub: "Dedicated Hermes cron model: deepseek-v4.1-flash, effort max. Not the global chat model.",
							},
							h(Kv, {
								items: [
									[
										"Status",
										pending.data && pending.data.pending
											? "PENDING"
											: (pending.data && pending.data.reason) || "collecting",
									],
									["RSI cycles", String(cyc.length)],
									[
										"Latest outcome",
										cyc.length ? String(cyc[0].outcome || "-") : "-",
									],
									[
										"Latest instrument",
										cyc.length ? String(cyc[0].instrument || "-") : "-",
									],
								],
							}),
							h(
								"button",
								{
									className: "q-button q-button-sm",
									onClick: function () {
										props.onNavigate("ai");
									},
								},
								"Open AI lab",
							),
						),
						h(
							Card,
							{ title: "Risk profile", sub: String(s.profile || "custom") },
							h(Kv, {
								items: [
									["Max risk / trade", pct(s.max_risk_pct, 2)],
									["Daily DD ceiling", pct(s.daily_dd_pct, 2)],
									["Weekly DD ceiling", pct(s.weekly_dd_pct, 2)],
									["Kill switch DD", pct(s.kill_dd_pct, 2)],
									["Max positions", String(s.max_positions || 1)],
									[
										"Gate target",
										String(s.gate_target_trades || 200) + " trades",
									],
									[
										"Gate thresholds",
										"E >= " +
											(s.gate_min_expectancy_r || 0) +
											"R, PF >= " +
											(s.gate_min_profit_factor || 0) +
											", DD <= " +
											(s.gate_max_drawdown_r || 0) +
											"R",
									],
								],
							}),
							h(
								"button",
								{
									className: "q-button q-button-sm",
									onClick: function () {
										props.onNavigate("controls");
									},
								},
								"Edit guardrails",
							),
						),
						h(
							Card,
							{ title: "System state" },
							h(Kv, {
								items: [
									["Halted", st.halted ? "YES" : "NO"],
									["Live workspace", st.live_workspace_id || "none"],
									["Paused", st.paused ? "YES" : "NO"],
									["Gate target", String(st.gate_target || 200)],
								],
							}),
						),
					),
				),
			);
		}

		function AnalyticsView(props) {
			var slots = useJson("/slots", props.rev);
			var trades = useJson("/trades", props.rev);
			var equity = useJson("/equity-curve", props.rev);
			var summary = useJson("/summary", props.rev);
			var paper = useJson("/paper-tracks", props.rev);
			var replay = useJson("/replay-tests", props.rev);
			var slotList = (slots.data && slots.data.slots) || [];
			var allRs = [];
			var perSlot = slotList.map(function (slot) {
				var ws = slot.workspace || slot;
				var rs = (slot.trades || [])
					.map(function (t) {
						return Number(t.r_multiple);
					})
					.filter(isFinite);
				allRs = allRs.concat(rs);
				var wins = rs.filter(function (r) {
					return r > 0;
				});
				var losses = rs.filter(function (r) {
					return r < 0;
				});
				var grossWin = wins.reduce(function (a, b) {
					return a + b;
				}, 0);
				var grossLoss = Math.abs(
					losses.reduce(function (a, b) {
						return a + b;
					}, 0),
				);
				var mean = rs.length
					? rs.reduce(function (a, b) {
							return a + b;
						}, 0) / rs.length
					: 0;
				var peak = 0;
				var eq = 0;
				var dd = 0;
				rs.forEach(function (r) {
					eq += r;
					peak = Math.max(peak, eq);
					dd = Math.max(dd, peak - eq);
				});
				return {
					id: slot.id,
					instrument: ws.instrument || ws.symbol || "-",
					status: ws.status || slot.status,
					n: rs.length,
					wr: rs.length ? (wins.length / rs.length) * 100 : 0,
					mean: mean,
					pf: grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? 99 : 0,
					dd: dd,
					rs: rs,
				};
			});
			var liveTrades = (trades.data && trades.data.trades) || [];
			var liveRs = liveTrades
				.map(function (t) {
					return Number(t.r_multiple);
				})
				.filter(isFinite);
			var chartRs = allRs.length ? allRs : liveRs;
			var cumulative = [];
			chartRs.reduce(function (acc, r) {
				var next = acc + r;
				cumulative.push(next);
				return next;
			}, 0);
			var eqPoints = (equity.data && equity.data.points) || [];
			var summaryData = summary.data || {};
			var tracks = (paper.data && paper.data.paper_tracks) || [];
			var tests =
				replay.data && replay.data.replay_tests ? replay.data.replay_tests : [];
			var liveTests = tests.filter(function (t) {
				return t.status === "passed" || t.status === "failed";
			});
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: slots.error || trades.error }),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Closed trades (live ledger)",
						value: num(summaryData.trades || 0, 0),
					}),
					h(Kpi, { label: "Win rate", value: pct(summaryData.win_rate, 1) }),
					h(Kpi, {
						label: "Expectancy",
						value: signed(summaryData.expectancy_r, 4) + "R",
						tone: Number(summaryData.expectancy_r) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Net PnL",
						value: signed(summaryData.net_pnl, 2),
						tone: Number(summaryData.net_pnl) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Paper tracks",
						value: num(tracks.length, 0),
						sub: "Shadow execution",
					}),
					h(Kpi, {
						label: "Replay tests settled",
						value: num(liveTests.length, 0),
						sub: "Historical gate runs",
					}),
				),
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{
							title: "Equity curve",
							sub: "Live workspace mark-to-market from closed trades.",
						},
						h(LineChart, {
							values: eqPoints.map(function (p) {
								return p.equity;
							}),
							label: "live equity",
						}),
					),
					h(
						Card,
						{
							title: "Cumulative R curve",
							sub: "R samples from active slots (or live trades when slots are empty).",
						},
						h(LineChart, { values: cumulative, label: "cumulative R" }),
					),
				),
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{
							title: "R distribution",
							sub: "Histogram of closed-trade R multiples.",
						},
						h(Histogram, { values: chartRs }),
					),
					h(
						Card,
						{
							title: "Per-slot performance",
							sub: "Historical paper is excluded here; review replay tests below.",
						},
						perSlot.length
							? h(
									"div",
									{ className: "q-scroll" },
									h(
										"table",
										{ className: "q-table" },
										h(
											"thead",
											null,
											h(
												"tr",
												null,
												h("th", null, "Slot"),
												h("th", null, "Instrument"),
												h("th", null, "Status"),
												h("th", { className: "q-num" }, "N"),
												h("th", { className: "q-num" }, "WR"),
												h("th", { className: "q-num" }, "E(R)"),
												h("th", { className: "q-num" }, "PF"),
												h("th", { className: "q-num" }, "DD(R)"),
											),
										),
										h(
											"tbody",
											null,
											perSlot.map(function (row) {
												return h(
													"tr",
													{ key: row.id },
													h("td", null, "#" + row.id),
													h("td", null, row.instrument),
													h("td", null, statusBadge(row.status)),
													h("td", { className: "q-num" }, String(row.n)),
													h("td", { className: "q-num" }, pct(row.wr, 1)),
													h(
														"td",
														{
															className: cls(
																"q-num",
																row.mean >= 0 ? "q-pos" : "q-neg",
															),
														},
														signed(row.mean, 4),
													),
													h("td", { className: "q-num" }, num(row.pf, 2)),
													h("td", { className: "q-num" }, num(row.dd, 2)),
												);
											}),
										),
									),
								)
							: h(Empty),
					),
				),
				h(
					Card,
					{
						title: "Replay gate history",
						sub: "Most recent historical falsification runs and their durable metrics.",
					},
					liveTests.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Test"),
											h("th", null, "Workspace"),
											h("th", null, "Instrument"),
											h("th", null, "Status"),
											h("th", { className: "q-num" }, "N"),
											h("th", { className: "q-num" }, "E(R)"),
											h("th", { className: "q-num" }, "PF"),
											h("th", { className: "q-num" }, "DD(R)"),
											h("th", null, "Reasons"),
										),
									),
									h(
										"tbody",
										null,
										liveTests.slice(0, 12).map(function (t) {
											var ws = t.workspace || {};
											var m = t.metrics || {};
											var reasons = Array.isArray(t.reasons)
												? t.reasons.join("; ")
												: textOf(t.reasons);
											return h(
												"tr",
												{ key: t.id },
												h("td", null, "#" + t.id),
												h(
													"td",
													{ className: "q-wrap" },
													"#" + t.workspace_id + " " + (ws.name || ""),
												),
												h(
													"td",
													null,
													String(ws.instrument || ws.symbol || "-"),
												),
												h("td", null, statusBadge(t.status)),
												h("td", { className: "q-num" }, String(m.n || 0)),
												h(
													"td",
													{ className: "q-num" },
													signed(m.expectancy_r, 4),
												),
												h(
													"td",
													{ className: "q-num" },
													num(m.profit_factor, 2),
												),
												h(
													"td",
													{ className: "q-num" },
													num(m.max_drawdown_r, 2),
												),
												h(
													"td",
													{ className: "q-wrap q-small" },
													reasons || t.error || "-",
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No settled historical replay runs yet."),
				),
			);
		}

		function WorkspacesView(props) {
			var workspaces = useJson("/workspace-list", props.rev);
			var replay = useJson("/replay-tests", props.rev);
			var symbols = useJson("/canonical-symbols", props.rev);
			var settings = useJson("/settings", props.rev);
			var [selectedId, setSelectedId] = React.useState(0);
			var gatePath = selectedId ? "/gate?workspace_id=" + selectedId : "/gate";
			var gate = useJson(gatePath, props.rev);
			var [showCreate, setShowCreate] = React.useState(false);
			var [windowEdit, setWindowEdit] = React.useState(null);
			var list = (workspaces.data && workspaces.data.workspaces) || [];
			var tests = (replay.data && replay.data.replay_tests) || [];
			var byWorkspace = {};
			tests.forEach(function (t) {
				if (!byWorkspace[t.workspace_id]) byWorkspace[t.workspace_id] = t;
			});
			var symbolMap = {};
			((symbols.data && symbols.data.symbols) || []).forEach(function (s) {
				symbolMap[s.canonical] = s;
			});
			var defaultDraft = {
				name: "",
				instrument: "XAUUSD",
				timeframe: "M15",
				start: "00:00",
				end: "23:59",
				wr: "60",
				rr: "2",
				dd: String((settings.data && settings.data.daily_dd_pct) || 3),
				family: "mean-reversion",
				params: "{}",
			};
			var [draft, setDraft] = React.useState(defaultDraft);
			React.useEffect(
				function () {
					if (settings.data && !draft.dd) {
						setDraft(function (prev) {
							return Object.assign({}, prev, {
								dd: String(settings.data.daily_dd_pct || 3),
							});
						});
					}
				},
				[settings.data],
			);

			function updateDraft(key, value) {
				setDraft(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}

			function createDraft() {
				var params;
				try {
					params = draft.params.trim() ? JSON.parse(draft.params) : {};
				} catch (err) {
					props.notify("Params must be valid JSON: " + String(err), "error");
					return;
				}
				var symbolInfo = symbolMap[draft.instrument] || {};
				var body = {
					name:
						draft.name.trim() ||
						"dashboard-" +
							draft.instrument.toLowerCase() +
							"-" +
							Date.now().toString(36),
					created_by: "dashboard",
					config: {
						instrument: draft.instrument,
						broker_symbol: symbolInfo.broker_symbol || draft.instrument,
						timeframe: draft.timeframe,
						session_start_utc: draft.start,
						session_end_utc: draft.end,
						target_wr: Number(draft.wr),
						target_rr: Number(draft.rr),
						daily_dd_pct: Number(draft.dd),
						strategy_family: draft.family,
						params: params,
					},
				};
				post("/workspaces", body)
					.then(function (res) {
						props.notify(
							"Draft #" + res.id + " created; historical replay is running.",
							"ok",
						);
						setShowCreate(false);
						setDraft(defaultDraft);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Create failed: " + String(err), "error");
					});
			}

			function act(label, fn) {
				fn()
					.then(function () {
						props.notify(label + " complete.", "ok");
						props.reload();
					})
					.catch(function (err) {
						props.notify(label + " failed: " + String(err), "error");
					});
			}

			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: workspaces.error || replay.error }),
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-row-tight" },
						h("span", { className: "q-badge" }, list.length + " workspaces"),
						h(
							"span",
							{ className: "q-muted q-small" },
							"Instantly backtested via historical replay. Live activation requires a passing gate.",
						),
					),
					h(
						"button",
						{
							className: "q-button q-button-primary",
							onClick: function () {
								setShowCreate(!showCreate);
							},
						},
						showCreate ? "Close form" : "New draft",
					),
				),
				showCreate
					? h(
							Card,
							{
								title: "Create draft workspace",
								sub: "Canonical instrument resolves to the broker symbol at runtime. Drafts run historical paper only.",
							},
							h(
								"div",
								{ className: "q-form-grid" },
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Name"),
									h("input", {
										className: "q-input",
										value: draft.name,
										placeholder: "optional",
										onChange: function (e) {
											updateDraft("name", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Canonical instrument"),
									h(
										"select",
										{
											className: "q-select",
											value: draft.instrument,
											onChange: function (e) {
												updateDraft("instrument", e.target.value);
											},
										},
										CANONICAL.map(function (c) {
											return h(
												"option",
												{ key: c, value: c },
												c +
													" -> " +
													((symbolMap[c] && symbolMap[c].broker_symbol) ||
														"unresolved"),
											);
										}),
									),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Timeframe"),
									h(
										"select",
										{
											className: "q-select",
											value: draft.timeframe,
											onChange: function (e) {
												updateDraft("timeframe", e.target.value);
											},
										},
										TIMEFRAMES.map(function (tf) {
											return h("option", { key: tf, value: tf }, tf);
										}),
									),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Strategy family"),
									h(
										"select",
										{
											className: "q-select",
											value: draft.family,
											onChange: function (e) {
												updateDraft("family", e.target.value);
											},
										},
										FAMILIES.map(function (f) {
											return h("option", { key: f, value: f }, f);
										}),
									),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Session start UTC"),
									h("input", {
										className: "q-input",
										value: draft.start,
										onChange: function (e) {
											updateDraft("start", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Session end UTC"),
									h("input", {
										className: "q-input",
										value: draft.end,
										onChange: function (e) {
											updateDraft("end", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Target WR %"),
									h("input", {
										className: "q-input",
										type: "number",
										value: draft.wr,
										onChange: function (e) {
											updateDraft("wr", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Target RR"),
									h("input", {
										className: "q-input",
										type: "number",
										step: "0.1",
										value: draft.rr,
										onChange: function (e) {
											updateDraft("rr", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field" },
									h("span", null, "Daily DD %"),
									h("input", {
										className: "q-input",
										type: "number",
										step: "0.1",
										value: draft.dd,
										onChange: function (e) {
											updateDraft("dd", e.target.value);
										},
									}),
								),
								h(
									"label",
									{ className: "q-field q-field-wide" },
									h("span", null, "StrategySpec params (JSON)"),
									h("textarea", {
										className: "q-textarea",
										value: draft.params,
										onChange: function (e) {
											updateDraft("params", e.target.value);
										},
									}),
								),
							),
							h(
								"div",
								{ className: "q-row" },
								h(
									"span",
									{ className: "q-muted q-small" },
									"Drafts do not create a realtime paper track until promotion.",
								),
								h(
									"button",
									{
										className: "q-button q-button-primary",
										onClick: createDraft,
									},
									"Create draft",
								),
							),
						)
					: null,
				h(
					Card,
					{
						title: "Workspace ledger",
						sub: "Click a workspace to inspect its unified R-gate.",
					},
					list.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Workspace"),
											h("th", null, "Canonical"),
											h("th", null, "TF"),
											h("th", null, "Family"),
											h("th", null, "Status"),
											h("th", null, "Replay"),
											h("th", null, "Params"),
											h("th", null, "Actions"),
										),
									),
									h(
										"tbody",
										null,
										list.map(function (ws) {
											var test = byWorkspace[ws.id];
											var params = ws.params || {};
											return h(
												"tr",
												{ key: ws.id },
												h(
													"td",
													null,
													h(
														"div",
														{ className: "q-strong" },
														"#" + ws.id + " " + (ws.name || ""),
													),
													h(
														"div",
														{ className: "q-small q-muted" },
														String(ws.created_by || "") +
															(ws.auto_generated ? " / auto" : ""),
													),
												),
												h(
													"td",
													null,
													h(
														"div",
														{ className: "q-strong" },
														String(ws.instrument || "-"),
													),
													h(
														"div",
														{ className: "q-mono q-muted" },
														String(ws.symbol || "-"),
													),
												),
												h("td", null, String(ws.timeframe || "-")),
												h(
													"td",
													{ className: "q-wrap" },
													String(ws.strategy_family || "-"),
												),
												h("td", null, statusBadge(ws.status)),
												h(
													"td",
													null,
													test
														? h(
																"div",
																{ className: "q-stack", style: { gap: "3px" } },
																statusBadge(test.status),
																h(
																	"span",
																	{ className: "q-small q-muted" },
																	"n=" +
																		num(test.metrics && test.metrics.n, 0) +
																		" E=" +
																		signed(
																			test.metrics && test.metrics.expectancy_r,
																			3,
																		) +
																		"R",
																),
															)
														: h("span", { className: "q-muted q-small" }, "-"),
												),
												h(
													"td",
													null,
													h(
														"pre",
														{
															className: "q-pre",
															style: { maxHeight: "86px", margin: 0 },
														},
														textOf(params),
													),
												),
												h(
													"td",
													null,
													h(
														"div",
														{ className: "q-row-tight" },
														h(
															"button",
															{
																className: "q-button q-button-sm",
																onClick: function () {
																	setSelectedId(ws.id);
																},
															},
															"Gate",
														),
														ws.status !== "live"
															? h(
																	"button",
																	{
																		className:
																			"q-button q-button-sm q-button-primary",
																		onClick: function () {
																			act("Activate", function () {
																				return post(
																					"/workspaces/" + ws.id + "/activate",
																					{},
																				);
																			});
																		},
																	},
																	"Activate",
																)
															: null,
														h(
															"button",
															{
																className: "q-button q-button-sm",
																onClick: function () {
																	setWindowEdit({
																		id: ws.id,
																		start: ws.session_start_utc || "00:00",
																		end: ws.session_end_utc || "23:59",
																	});
																},
															},
															"Window",
														),
														h(
															"button",
															{
																className: "q-button q-button-sm",
																onClick: function () {
																	act("Clone", function () {
																		return post(
																			"/workspaces/" + ws.id + "/clone",
																			{},
																		);
																	});
																},
															},
															"Clone",
														),
														ws.status !== "live"
															? h(
																	"button",
																	{
																		className:
																			"q-button q-button-sm q-button-danger",
																		onClick: function () {
																			act("Delete", function () {
																				return del("/workspaces/" + ws.id);
																			});
																		},
																	},
																	"Delete",
																)
															: null,
													),
												),
											);
										}),
									),
								),
							)
						: h(
								Empty,
								null,
								"No workspaces yet. The optimizer creates canonical drafts after bars finish backfilling.",
							),
				),
				selectedId
					? h(
							Card,
							{
								title: "Gate detail: workspace #" + selectedId,
								actions: h(
									"button",
									{
										className: "q-button q-button-sm",
										onClick: function () {
											setSelectedId(0);
										},
									},
									"Clear selection",
								),
							},
							h(GateSummary, { gate: gate.data || {} }),
						)
					: h(
							Card,
							{
								title: "Live gate",
								sub: "Select a workspace above to inspect another slot.",
							},
							h(GateSummary, { gate: gate.data || {} }),
						),
				windowEdit
					? h(
							"div",
							{
								className: "q-modal-backdrop",
								role: "dialog",
								"aria-modal": "true",
							},
							h(
								"div",
								{ className: "q-modal q-stack" },
								h(
									"h3",
									{ className: "q-card-title" },
									"Edit UTC session window",
								),
								h(
									"p",
									{ className: "q-card-sub" },
									"Only the UTC trading session window is mutable; every other config change requires a clone.",
								),
								h(
									"div",
									{ className: "q-form-grid" },
									h(
										"label",
										{ className: "q-field" },
										h("span", null, "Start UTC"),
										h("input", {
											className: "q-input",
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
										{ className: "q-field" },
										h("span", null, "End UTC"),
										h("input", {
											className: "q-input",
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
								),
								h(
									"div",
									{ className: "q-row" },
									h(
										"button",
										{
											className: "q-button",
											onClick: function () {
												setWindowEdit(null);
											},
										},
										"Cancel",
									),
									h(
										"button",
										{
											className: "q-button q-button-primary",
											onClick: function () {
												act("Trade window update", function () {
													return post(
														"/workspaces/" + windowEdit.id + "/trade-window",
														{
															session_start_utc: windowEdit.start,
															session_end_utc: windowEdit.end,
														},
													);
												});
												setWindowEdit(null);
											},
										},
										"Save window",
									),
								),
							),
						)
					: null,
			);
		}

		function offsetLabel(seconds) {
			var n = Number(seconds) || 0;
			var sign = n < 0 ? "-" : "+";
			var abs = Math.abs(n);
			var hours = Math.floor(abs / 3600);
			var mins = Math.round((abs % 3600) / 60);
			return (
				"UTC" + sign + hours + (mins ? ":" + String(mins).padStart(2, "0") : "")
			);
		}

		function BrokerWarnings(props) {
			var warnings = props.warnings || [];
			if (!warnings.length)
				return h(
					"div",
					{ className: "q-banner q-banner-ok q-wrap" },
					"Broker settings healthy: clock and symbol mappings verified.",
				);
			return h(
				"div",
				{ className: "q-stack", role: "alert" },
				warnings.map(function (w, idx) {
					var tone =
						w.severity === "error"
							? "q-banner q-banner-danger"
							: w.severity === "warning"
								? "q-banner q-banner-warn"
								: "q-banner";
					return h(
						"div",
						{
							key: (w.code || "warning") + "-" + idx,
							className: tone + " q-wrap",
						},
						"[" +
							String(w.severity || "warning").toUpperCase() +
							"] " +
							String(w.message || w.code || ""),
					);
				}),
			);
		}

		function BrokerView(props) {
			var broker = useJson("/broker", props.rev);
			var b = broker.data || {};
			var settings = b.settings || {};
			var warnings = b.warnings || [];
			var [form, setForm] = React.useState(null);
			React.useEffect(
				function () {
					var s = (broker.data && broker.data.settings) || null;
					if (s && !form) {
						setForm({
							trading_mode: s.trading_mode || "NORMAL",
							tz_offset_hours: String(Number(s.tz_offset_seconds || 0) / 3600),
							tz_dst_zone: s.tz_dst_zone || "",
						});
					}
				},
				[broker.data, form],
			);
			if (broker.error)
				return h(ErrorLine, {
					error: "Broker status unavailable: " + broker.error,
				});
			if (!form) return h(Empty, null, "Loading broker settings...");
			function setField(key, value) {
				setForm(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}
			function save() {
				var hours = Number(form.tz_offset_hours);
				if (!isFinite(hours)) {
					props.notify("Timezone offset must be a number of hours.", "error");
					return;
				}
				post("/broker/settings", {
					trading_mode: form.trading_mode,
					tz_offset_seconds: Math.round(hours * 3600),
					tz_dst_zone: String(form.tz_dst_zone || "").trim(),
				})
					.then(function () {
						props.notify("Broker settings saved.", "ok");
						props.reload();
					})
					.catch(function (err) {
						props.notify(
							"Broker settings save failed: " + String(err),
							"error",
						);
					});
			}
			function useDetected() {
				if (
					b.detected_offset_seconds === null ||
					b.detected_offset_seconds === undefined
				) {
					props.notify("No fresh broker clock detected yet.", "error");
					return;
				}
				setField(
					"tz_offset_hours",
					String(Number(b.detected_offset_seconds) / 3600),
				);
				setField(
					"tz_dst_zone",
					b.detected_offset_seconds !== b.effective_offset_seconds
						? ""
						: form.tz_dst_zone,
				);
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: broker.error }),
				h(BrokerWarnings, { warnings: warnings }),
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{
							title: "Broker characteristics",
							sub: "Per-broker account identity, wall-clock timezone and execution path. Human-owned settings.",
						},
						h(Kv, {
							items: [
								["Broker server", b.account ? b.account.server || "-" : "-"],
								[
									"Login",
									b.account && b.account.login ? String(b.account.login) : "-",
								],
								[
									"Equity",
									b.account
										? num(b.account.equity, 2) +
											" " +
											String(b.account.currency || "")
										: "-",
								],
								[
									"Configured standard offset",
									offsetLabel(settings.tz_offset_seconds),
								],
								[
									"Effective offset now",
									offsetLabel(b.effective_offset_seconds),
								],
								[
									"Detected broker offset",
									b.detected_offset_seconds === null ||
									b.detected_offset_seconds === undefined
										? "unavailable"
										: offsetLabel(b.detected_offset_seconds),
								],
								["DST zone", settings.tz_dst_zone || "fixed offset"],
								["Trading mode", settings.trading_mode || "-"],
							],
						}),
						h(
							"div",
							{ className: "q-small q-muted q-wrap" },
							"Time zone settings convert broker bar/tick/deal timestamps to UTC. FundedNext uses standard offset +2 hours with DST zone America/New_York (GMT+2 winter, GMT+3 during US DST).",
						),
					),
					h(
						Card,
						{
							title: "Broker settings",
							sub: "Saved in the control plane and sent with every bridge request. No env restart needed.",
						},
						h(
							"div",
							{ className: "q-form-grid" },
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Trading mode"),
								h(
									"select",
									{
										className: "q-input",
										value: form.trading_mode,
										onChange: function (e) {
											setField("trading_mode", e.target.value);
										},
									},
									h(
										"option",
										{ value: "NORMAL" },
										"NORMAL (MT5 API order_send)",
									),
									h(
										"option",
										{ value: "HERETIC" },
										"HERETIC (manual MT5 GUI path)",
									),
								),
							),
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Standard UTC offset (hours)"),
								h("input", {
									className: "q-input",
									type: "number",
									step: "0.25",
									min: "-12",
									max: "14",
									value: form.tz_offset_hours,
									onChange: function (e) {
										setField("tz_offset_hours", e.target.value);
									},
								}),
							),
							h(
								"label",
								{ className: "q-field q-field-wide" },
								h("span", null, "DST zone (IANA name, blank for fixed offset)"),
								h("input", {
									className: "q-input",
									type: "text",
									placeholder: "America/New_York",
									value: form.tz_dst_zone,
									onChange: function (e) {
										setField("tz_dst_zone", e.target.value);
									},
								}),
							),
						),
						h(
							"div",
							{ className: "q-row-tight" },
							h(
								"button",
								{ className: "q-button q-button-primary", onClick: save },
								"Save broker settings",
							),
							h(
								"button",
								{ className: "q-button", onClick: useDetected },
								"Use detected offset",
							),
							h(
								"button",
								{ className: "q-button q-button-ghost", onClick: props.reload },
								"Re-probe broker",
							),
						),
						h(
							"div",
							{ className: "q-small q-muted q-wrap" },
							"HERETIC uses the MT5 GUI dialog path so orders are recorded as manual. Changing this setting affects the next order/close/modify call immediately.",
						),
					),
				),
			);
		}

		function SymbolsView(props) {
			var symbols = useJson("/canonical-symbols", props.rev);
			var cursors = useJson("/cursors", props.rev);
			var list = (symbols.data && symbols.data.symbols) || [];
			var cursorList = (cursors.data && cursors.data.cursors) || [];
			var [edits, setEdits] = React.useState({});
			function saveOverride(canonicalName) {
				var value = String(edits[canonicalName] || "").trim();
				if (!value) {
					props.notify("Enter a broker symbol or use Restore auto.", "error");
					return;
				}
				post("/canonical-symbols/" + canonicalName, { broker_symbol: value })
					.then(function () {
						props.notify(
							"Manual symbol override saved for " + canonicalName + ".",
							"ok",
						);
						setEdits(function (prev) {
							return Object.assign({}, prev, { [canonicalName]: "" });
						});
						props.reload();
					})
					.catch(function (err) {
						props.notify("Symbol override failed: " + String(err), "error");
					});
			}
			function restoreAuto(canonicalName) {
				post("/canonical-symbols/" + canonicalName, { broker_symbol: "" })
					.then(function () {
						props.notify(
							"Auto-detection restored for " + canonicalName + ".",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Restore auto failed: " + String(err), "error");
					});
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: symbols.error || cursors.error }),
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-stack", style: { gap: "2px" } },
						h("h3", { className: "q-card-title" }, "Canonical symbol registry"),
						h(
							"div",
							{ className: "q-card-sub" },
							"Canonical XAUUSD, USTEC and BTCUSD map to broker-native symbols using live symbol_info facts. Never hardcoded contract specs.",
						),
					),
					h(
						"button",
						{
							className: "q-button q-button-primary",
							onClick: function () {
								props.notify("Refreshing canonical symbol map...", "");
								post("/canonical-symbols/refresh", {})
									.then(function () {
										props.notify("Canonical map refreshed.", "ok");
										props.reload();
									})
									.catch(function (err) {
										props.notify("Refresh failed: " + String(err), "error");
									});
							},
						},
						"Refresh from MT5",
					),
				),
				h(
					"div",
					{ className: "q-grid-3" },
					CANONICAL.map(function (canonicalName) {
						var info = list.find(function (item) {
							return item.canonical === canonicalName;
						}) || { canonical: canonicalName };
						return h(
							"div",
							{ key: canonicalName, className: "q-symbol-card" },
							h(
								"div",
								{ className: "q-row" },
								h("div", { className: "q-symbol-name" }, info.canonical),
								h(
									"span",
									{
										className: cls(
											"q-badge",
											info.resolved ? "q-badge-pos" : "q-badge-neg",
										),
									},
									info.resolved ? "resolved" : "unresolved",
								),
								info.manual
									? h("span", { className: "q-badge q-badge-warn" }, "manual")
									: null,
							),
							h(
								"div",
								{ className: "q-mono q-wrap" },
								info.broker_symbol || "no broker mapping",
							),
							h(
								"div",
								{ className: "q-small q-muted q-wrap" },
								info.description || "Awaiting broker symbol refresh.",
							),
							h(Kv, {
								items: [
									["Tick size", num(info.tick_size, 5)],
									["Tick value", num(info.tick_value, 5)],
									["Contract size", num(info.contract_size, 2)],
									["Digits", String(info.digits || 0)],
									["Volume min", num(info.volume_min, 3)],
									["Volume step", num(info.volume_step, 3)],
									["Updated", shortTime(info.updated_at)],
									["Source", info.manual ? "manual override" : "auto-detected"],
								],
							}),
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Manual broker symbol"),
								h("input", {
									className: "q-input",
									type: "text",
									placeholder: info.broker_symbol || "e.g. XAUUSD / NDX100",
									value: edits[canonicalName] || "",
									onChange: function (e) {
										var value = e.target.value;
										setEdits(function (prev) {
											return Object.assign({}, prev, {
												[canonicalName]: value,
											});
										});
									},
								}),
							),
							h(
								"div",
								{ className: "q-row-tight" },
								h(
									"button",
									{
										className: "q-button q-button-sm",
										onClick: function () {
											saveOverride(canonicalName);
										},
									},
									"Save override",
								),
								info.manual
									? h(
											"button",
											{
												className: "q-button q-button-ghost q-button-sm",
												onClick: function () {
													restoreAuto(canonicalName);
												},
											},
											"Restore auto",
										)
									: null,
							),
						);
					}),
				),
				h(
					Card,
					{
						title: "Replay cursors",
						sub: "Per broker-symbol/timeframe monotonic cursor; consumed bars are never replayed.",
					},
					cursorList.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Symbol"),
											h("th", null, "TF"),
											h("th", null, "Replay cursor UTC"),
											h("th", null, "Realtime cursor UTC"),
											h("th", null, "Active test"),
											h("th", null, "Updated"),
										),
									),
									h(
										"tbody",
										null,
										cursorList.map(function (c, idx) {
											return h(
												"tr",
												{ key: idx },
												h("td", null, c.symbol),
												h("td", null, c.timeframe),
												h("td", null, shortTime(c.replay_cursor_ts)),
												h("td", null, shortTime(c.realtime_cursor_ts)),
												h(
													"td",
													null,
													c.active_replay_test_id
														? "#" + c.active_replay_test_id
														: "-",
												),
												h("td", null, shortTime(c.updated_at)),
											);
										}),
									),
								),
							)
						: h(
								Empty,
								null,
								"Cursors appear after the core backfills history.",
							),
				),
			);
		}

		function ExecutionView(props) {
			var positions = useJson("/positions", props.rev);
			var trades = useJson("/trades", props.rev);
			var summary = useJson("/summary", props.rev);
			var equity = useJson("/equity-curve", props.rev);
			var pos = (positions.data && positions.data.positions) || [];
			var tradeList = (trades.data && trades.data.trades) || [];
			var sm = summary.data || {};
			var eqPoints = (equity.data && equity.data.points) || [];
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: positions.error || trades.error }),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, { label: "Open positions", value: num(pos.length, 0) }),
					h(Kpi, {
						label: "Closed live trades",
						value: num(sm.trades || 0, 0),
					}),
					h(Kpi, {
						label: "Net PnL",
						value: signed(sm.net_pnl, 2),
						tone: Number(sm.net_pnl) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, {
						label: "Expectancy",
						value: signed(sm.expectancy_r, 4) + "R",
						tone: Number(sm.expectancy_r) >= 0 ? "q-pos" : "q-neg",
					}),
					h(Kpi, { label: "Win rate", value: pct(sm.win_rate, 1) }),
				),
				h(
					Card,
					{
						title: "Equity curve",
						sub: "Live workspace closed-trade cumulative equity.",
					},
					h(LineChart, {
						values: eqPoints.map(function (p) {
							return p.equity;
						}),
						label: "equity curve",
					}),
				),
				h(
					Card,
					{
						title: "Broker positions",
						sub: "Synchronized from MT5; manual close uses the control plane only.",
					},
					pos.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Ticket"),
											h("th", null, "Symbol"),
											h("th", null, "Side"),
											h("th", { className: "q-num" }, "Volume"),
											h("th", { className: "q-num" }, "Open"),
											h("th", { className: "q-num" }, "SL"),
											h("th", { className: "q-num" }, "TP"),
											h("th", { className: "q-num" }, "PnL"),
										),
									),
									h(
										"tbody",
										null,
										pos.map(function (p) {
											return h(
												"tr",
												{ key: p.ticket },
												h("td", null, String(p.ticket)),
												h("td", null, String(p.symbol || "-")),
												h("td", null, String(p.side || p.type || "-")),
												h("td", { className: "q-num" }, num(p.volume, 3)),
												h("td", { className: "q-num" }, num(p.price_open, 5)),
												h("td", { className: "q-num" }, num(p.sl, 5)),
												h("td", { className: "q-num" }, num(p.tp, 5)),
												h("td", { className: "q-num" }, signed(p.pnl, 2)),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No open positions."),
				),
				h(
					Card,
					{
						title: "Closed trades",
						sub: "Most recent 200 executions with R multiple attribution.",
					},
					tradeList.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Closed UTC"),
											h("th", null, "Symbol"),
											h("th", null, "Side"),
											h("th", { className: "q-num" }, "Open -> close"),
											h("th", { className: "q-num" }, "R"),
											h("th", { className: "q-num" }, "PnL"),
											h("th", null, "Reason"),
										),
									),
									h(
										"tbody",
										null,
										tradeList.map(function (t) {
											return h(
												"tr",
												{ key: String(t.ticket) + "-" + String(t.closed_at) },
												h("td", null, shortTime(t.closed_at)),
												h("td", null, String(t.symbol || "-")),
												h("td", null, String(t.side || "-")),
												h(
													"td",
													{ className: "q-num" },
													num(t.open_price, 5) + " -> " + num(t.close_price, 5),
												),
												h(
													"td",
													{
														className: cls(
															"q-num",
															Number(t.r_multiple) >= 0 ? "q-pos" : "q-neg",
														),
													},
													signed(t.r_multiple, 3),
												),
												h("td", { className: "q-num" }, signed(t.pnl, 2)),
												h(
													"td",
													{ className: "q-wrap" },
													String(t.exit_reason || "-"),
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No closed live trades yet."),
				),
			);
		}

		function ReplayView(props) {
			var replay = useJson("/replay-tests", props.rev);
			var paper = useJson("/paper-tracks", props.rev);
			var cursors = useJson("/cursors", props.rev);
			var tests = (replay.data && replay.data.replay_tests) || [];
			var tracks = (paper.data && paper.data.paper_tracks) || [];
			var cursorList = (cursors.data && cursors.data.cursors) || [];
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: replay.error || paper.error }),
				h(
					Card,
					{
						title: "Historical replay tests",
						sub: "Each draft consumes the next 180-day window; 200 samples or timeout decides the gate.",
					},
					tests.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Test"),
											h("th", null, "Workspace"),
											h("th", null, "Instrument"),
											h("th", null, "Status"),
											h("th", null, "Window start"),
											h("th", null, "Last bar"),
											h("th", null, "Metrics"),
											h("th", null, "Reasons"),
										),
									),
									h(
										"tbody",
										null,
										tests.map(function (t) {
											var ws = t.workspace || {};
											var m = t.metrics || {};
											var reasons = Array.isArray(t.reasons)
												? t.reasons.join("; ")
												: textOf(t.reasons);
											return h(
												"tr",
												{ key: t.id },
												h("td", null, "#" + t.id),
												h(
													"td",
													null,
													"#" + t.workspace_id + " " + (ws.name || ""),
												),
												h(
													"td",
													null,
													String(ws.instrument || ws.symbol || "-"),
												),
												h("td", null, statusBadge(t.status)),
												h("td", null, shortTime(t.start_bar_ts)),
												h("td", null, shortTime(t.last_bar_ts)),
												h(
													"td",
													null,
													h(
														"div",
														{ className: "q-small q-mono" },
														"n=" +
															num(m.n, 0) +
															" E=" +
															signed(m.expectancy_r, 3) +
															" PF=" +
															num(m.profit_factor, 2) +
															" DD=" +
															num(m.max_drawdown_r, 1),
													),
												),
												h(
													"td",
													{ className: "q-wrap q-small" },
													reasons || t.error || "-",
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No replay tests yet."),
				),
				h(
					Card,
					{
						title: "Paper shadow tracks",
						sub: "Forward-only shadow audit; historical paper is the primary gate.",
					},
					tracks.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Track"),
											h("th", null, "Workspace"),
											h("th", null, "Instrument"),
											h("th", null, "Status"),
											h("th", null, "Last bar"),
											h("th", { className: "q-num" }, "Equity"),
											h("th", null, "Metrics"),
											h("th", null, "Open position"),
										),
									),
									h(
										"tbody",
										null,
										tracks.map(function (t) {
											var ws = t.workspace || {};
											var m = t.metrics || {};
											return h(
												"tr",
												{ key: t.id },
												h("td", null, "#" + t.id),
												h(
													"td",
													null,
													"#" + t.workspace_id + " " + (ws.name || ""),
												),
												h(
													"td",
													null,
													String(ws.instrument || ws.symbol || "-"),
												),
												h("td", null, statusBadge(t.status)),
												h("td", null, shortTime(t.last_bar_ts)),
												h("td", { className: "q-num" }, num(t.equity, 2)),
												h(
													"td",
													{ className: "q-small q-mono" },
													"n=" +
														num(m.n, 0) +
														" E=" +
														signed(m.expectancy_r, 3) +
														" PF=" +
														num(m.profit_factor, 2),
												),
												h(
													"td",
													null,
													t.open_position && Object.keys(t.open_position).length
														? h(
																"pre",
																{
																	className: "q-pre",
																	style: { maxHeight: "70px", margin: 0 },
																},
																textOf(t.open_position),
															)
														: "-",
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No value-adding paper tracks yet."),
				),
				h(
					Card,
					{ title: "Cursor runway" },
					cursorList.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "Symbol"),
											h("th", null, "TF"),
											h("th", null, "Replay cursor"),
											h("th", null, "Realtime cursor"),
											h("th", null, "Active test"),
										),
									),
									h(
										"tbody",
										null,
										cursorList.map(function (c, idx) {
											return h(
												"tr",
												{ key: idx },
												h("td", null, c.symbol),
												h("td", null, c.timeframe),
												h("td", null, shortTime(c.replay_cursor_ts)),
												h("td", null, shortTime(c.realtime_cursor_ts)),
												h(
													"td",
													null,
													c.active_replay_test_id
														? "#" + c.active_replay_test_id
														: "-",
												),
											);
										}),
									),
								),
							)
						: h(Empty),
				),
			);
		}

		function AILabView(props) {
			var pending = useJson("/rsi-pending?min_sample=15", props.rev);
			var cycles = useJson("/cycles", props.rev);
			var knowledge = useJson("/knowledge", props.rev);
			var p = pending.data || {};
			var cyc = (cycles.data && cycles.data.cycles) || [];
			var cards = (knowledge.data && knowledge.data.cards) || [];
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: pending.error || cycles.error }),
				h(
					"div",
					{ className: "q-grid-sidebar" },
					h(
						Card,
						{
							title: "Recursive Self Improvement status",
							sub: "Pull-based RSI orchestrator. Dedicated job model deepseek-v4.1-flash / reasoning effort max; global chat model untouched.",
						},
						h(Kv, {
							items: [
								["Pending", p.pending ? "YES" : "NO"],
								[
									"Reason",
									p.reason ||
										(p.trigger_reasons && p.trigger_reasons.join("; ")) ||
										"-",
								],
								["Workspace", p.workspace_id || p.live_workspace_id || "-"],
								["Slot status", p.slot_status || "-"],
								[
									"Instrument",
									p.instrument ||
										(p.workspace && p.workspace.instrument) ||
										"-",
								],
								[
									"Timeframe",
									p.timeframe || (p.workspace && p.workspace.timeframe) || "-",
								],
								["Trials so far", String(p.trials_so_far || 0)],
								[
									"Last failed replay",
									p.failed_replay_test_id ? "#" + p.failed_replay_test_id : "-",
								],
							],
						}),
						p.metrics
							? h("pre", { className: "q-pre" }, textOf(p.metrics))
							: null,
					),
					h(
						Card,
						{
							title: "Lessons & falsification cards",
							sub: "Execution-focused diagnostics survive workspace pruning.",
						},
						cards.length
							? h(
									"div",
									{ className: "q-list" },
									cards.slice(0, 8).map(function (card) {
										return h(
											"div",
											{ key: card.card_id, className: "q-lesson" },
											h(
												"div",
												{ className: "q-row" },
												h(
													"div",
													{ className: "q-lesson-title" },
													card.title || card.card_id,
												),
												h(
													"span",
													{ className: "q-badge" },
													card.card_type || "card",
												),
											),
											h(
												"div",
												{ className: "q-lesson-body" },
												card.summary || "",
											),
											card.verdict
												? h(
														"div",
														{ className: "q-small q-muted" },
														"verdict: " + card.verdict,
													)
												: null,
										);
									}),
								)
							: h(Empty, null, "No knowledge cards yet."),
					),
				),
				h(
					Card,
					{
						title: "RSI cycles",
						sub: "Every proposal and rejection is kept as a permanent trial record.",
					},
					cyc.length
						? h(
								"div",
								{ className: "q-scroll" },
								h(
									"table",
									{ className: "q-table" },
									h(
										"thead",
										null,
										h(
											"tr",
											null,
											h("th", null, "#"),
											h("th", null, "Created"),
											h("th", null, "Instrument"),
											h("th", null, "Outcome"),
											h("th", null, "Workspace"),
											h("th", { className: "q-num" }, "N"),
											h("th", null, "Config hash"),
											h("th", null, "Evidence"),
										),
									),
									h(
										"tbody",
										null,
										cyc.slice(0, 30).map(function (c) {
											return h(
												"tr",
												{ key: c.id },
												h("td", null, "#" + c.id),
												h("td", null, shortTime(c.created_at)),
												h(
													"td",
													null,
													String(c.instrument || "-") +
														" " +
														String(c.timeframe || ""),
												),
												h(
													"td",
													null,
													h(
														"span",
														{
															className: cls(
																"q-badge",
																c.outcome === "promoted"
																	? "q-badge-pos"
																	: c.outcome === "rejected"
																		? "q-badge-neg"
																		: "q-badge-warn",
															),
														},
														String(c.outcome || "recorded"),
													),
												),
												h(
													"td",
													null,
													c.created_workspace_id
														? "#" + c.created_workspace_id
														: "-",
												),
												h(
													"td",
													{ className: "q-num" },
													String(c.sample_size || 0),
												),
												h(
													"td",
													{ className: "q-mono" },
													String(c.config_hash || "-"),
												),
												h(
													"td",
													null,
													h(
														"pre",
														{
															className: "q-pre",
															style: { maxHeight: "100px", margin: 0 },
														},
														textOf(c.evidence),
													),
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No RSI cycles recorded yet."),
				),
			);
		}

		function ControlsView(props) {
			var settings = useJson("/settings", props.rev);
			var state = useJson("/state", props.rev);
			var s = settings.data || {};
			var presets = s.presets || [];
			var [form, setForm] = React.useState(null);
			React.useEffect(
				function () {
					if (s && s.profile && !form) {
						setForm({
							profile: s.profile || "custom",
							max_risk_pct: s.max_risk_pct,
							daily_dd_pct: s.daily_dd_pct,
							weekly_dd_pct: s.weekly_dd_pct,
							kill_dd_pct: s.kill_dd_pct,
							max_positions: s.max_positions,
							max_consec_losses: s.max_consec_losses,
							dd_mode: s.dd_mode || "trailing",
							profit_target_pct: s.profit_target_pct,
							execution_mode: s.execution_mode || "auto",
							no_weekend_holding: !!s.no_weekend_holding,
							no_overnight_holding: !!s.no_overnight_holding,
							gate_target_trades: s.gate_target_trades,
							gate_min_expectancy_r: s.gate_min_expectancy_r,
							gate_min_profit_factor: s.gate_min_profit_factor,
							gate_max_drawdown_r: s.gate_max_drawdown_r,
							gate_min_last50_r: s.gate_min_last50_r,
						});
					}
				},
				[s, form],
			);
			if (settings.error) return h(ErrorLine, { error: settings.error });
			if (!form) return h(Empty, null, "Loading guardrails...");

			function setField(key, value) {
				setForm(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}

			function choosePreset(name) {
				var preset = presets.find(function (p) {
					return p.profile === name;
				});
				if (!preset) {
					setForm(function (prev) {
						return Object.assign({}, prev, { profile: name });
					});
					return;
				}
				setForm(function (prev) {
					return Object.assign({}, prev, {
						profile: preset.profile,
						max_risk_pct: preset.max_risk_pct,
						daily_dd_pct: preset.daily_dd_pct,
						weekly_dd_pct: preset.weekly_dd_pct,
						kill_dd_pct: preset.kill_dd_pct,
						max_positions: preset.max_positions,
						max_consec_losses: preset.max_consec_losses,
						dd_mode: preset.dd_mode,
						profit_target_pct: preset.profit_target_pct,
						no_weekend_holding: !!preset.no_weekend_holding,
						no_overnight_holding: !!preset.no_overnight_holding,
					});
				});
			}

			function saveGuardrails() {
				var payload = {
					profile: form.profile,
					max_risk_pct: Number(form.max_risk_pct),
					daily_dd_pct: Number(form.daily_dd_pct),
					weekly_dd_pct: Number(form.weekly_dd_pct),
					kill_dd_pct: Number(form.kill_dd_pct),
					max_positions: Number(form.max_positions),
					max_consec_losses: Number(form.max_consec_losses),
					dd_mode: form.dd_mode,
					profit_target_pct: Number(form.profit_target_pct),
					no_weekend_holding: !!form.no_weekend_holding,
					no_overnight_holding: !!form.no_overnight_holding,
					gate_target_trades: Number(form.gate_target_trades),
					gate_min_expectancy_r: Number(form.gate_min_expectancy_r),
					gate_min_profit_factor: Number(form.gate_min_profit_factor),
					gate_max_drawdown_r: Number(form.gate_max_drawdown_r),
					gate_min_last50_r: Number(form.gate_min_last50_r),
				};
				if (form.execution_mode) payload.execution_mode = form.execution_mode;
				post("/settings/guardrails", payload)
					.then(function () {
						props.notify("Guardrails saved.", "ok");
						props.reload();
					})
					.catch(function (err) {
						props.notify("Guardrail save failed: " + String(err), "error");
					});
			}

			function toggleLive() {
				var allow = !s.allow_live;
				post("/settings/live", { allow: allow })
					.then(function () {
						props.notify(
							allow ? "Live execution enabled." : "Live execution paused.",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Live switch failed: " + String(err), "error");
					});
			}

			function haltOrResume() {
				var halted = state.data && state.data.halted;
				var req = halted
					? post("/resume", {})
					: post("/halt", { reason: "manual dashboard halt" });
				req
					.then(function () {
						props.notify(
							halted ? "System resumed." : "Emergency halt triggered.",
							halted ? "ok" : "error",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Halt/resume failed: " + String(err), "error");
					});
			}

			return h(
				"div",
				{ className: "q-stack" },
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{
							title: "Execution authority",
							sub: "Human-owned controls. The agent can never enable live trading or alter guardrails.",
						},
						h(Kv, {
							items: [
								["Live execution", s.allow_live ? "ENABLED" : "LOCKED"],
								["Execution mode", s.execution_mode || "auto"],
								[
									"Account halted",
									state.data && state.data.halted ? "YES" : "NO",
								],
								["WhatsApp verified", s.whatsapp_verified ? "YES" : "NO"],
								[
									"Open positions",
									String((state.data && state.data.open_positions) || 0),
								],
							],
						}),
						h(
							"div",
							{ className: "q-row-tight" },
							h(
								"button",
								{
									className: cls(
										"q-button",
										s.allow_live ? "q-button-danger" : "q-button-primary",
									),
									onClick: toggleLive,
								},
								s.allow_live ? "Disable live orders" : "Enable live orders",
							),
							h(
								"button",
								{ className: "q-button", onClick: haltOrResume },
								state.data && state.data.halted
									? "Resume system"
									: "Emergency halt",
							),
							h(
								"button",
								{
									className: "q-button q-button-danger",
									onClick: function () {
										post("/positions/close-all", {})
											.then(function (res) {
												props.notify(
													"Closed " + (res.closed || 0) + " position(s).",
													"ok",
												);
												props.reload();
											})
											.catch(function (err) {
												props.notify(
													"Close all failed: " + String(err),
													"error",
												);
											});
									},
								},
								"Close all positions",
							),
						),
					),
					h(
						Card,
						{
							title: "Account profile presets",
							sub: "Prop-firm or personal guardrail templates.",
						},
						h(
							"div",
							{ className: "q-list" },
							presets.map(function (preset) {
								return h(
									"button",
									{
										key: preset.profile,
										className: cls(
											"q-button",
											form.profile === preset.profile ? "q-button-primary" : "",
										),
										style: {
											justifyContent: "space-between",
											textAlign: "left",
										},
										onClick: function () {
											choosePreset(preset.profile);
										},
									},
									h("span", null, preset.label || preset.profile),
									h(
										"span",
										{ className: "q-small q-muted" },
										preset.profile === form.profile ? "selected" : "apply",
									),
								);
							}),
						),
					),
				),
				h(
					Card,
					{
						title: "Guardrails & gate thresholds",
						sub: "Changes are persisted in the account plane. Replay drafts are requeued when the profile hash changes.",
					},
					h(
						"div",
						{ className: "q-form-grid" },
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Profile"),
							h(
								"select",
								{
									className: "q-select",
									value: form.profile,
									onChange: function (e) {
										choosePreset(e.target.value);
									},
								},
								h("option", { value: "custom" }, "custom"),
								presets.map(function (p) {
									return h(
										"option",
										{ key: p.profile, value: p.profile },
										p.profile,
									);
								}),
							),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Max risk / trade %"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.05",
								value: form.max_risk_pct,
								onChange: function (e) {
									setField("max_risk_pct", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Daily DD %"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.1",
								value: form.daily_dd_pct,
								onChange: function (e) {
									setField("daily_dd_pct", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Weekly DD %"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.1",
								value: form.weekly_dd_pct,
								onChange: function (e) {
									setField("weekly_dd_pct", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Kill DD %"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.1",
								value: form.kill_dd_pct,
								onChange: function (e) {
									setField("kill_dd_pct", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Max positions"),
							h("input", {
								className: "q-input",
								type: "number",
								value: form.max_positions,
								onChange: function (e) {
									setField("max_positions", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Max consecutive losses"),
							h("input", {
								className: "q-input",
								type: "number",
								value: form.max_consec_losses,
								onChange: function (e) {
									setField("max_consec_losses", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "DD mode"),
							h(
								"select",
								{
									className: "q-select",
									value: form.dd_mode,
									onChange: function (e) {
										setField("dd_mode", e.target.value);
									},
								},
								h("option", { value: "trailing" }, "trailing"),
								h("option", { value: "static" }, "static"),
							),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Profit target %"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.1",
								value: form.profit_target_pct,
								onChange: function (e) {
									setField("profit_target_pct", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Gate target trades"),
							h("input", {
								className: "q-input",
								type: "number",
								value: form.gate_target_trades,
								onChange: function (e) {
									setField("gate_target_trades", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Gate min expectancy R"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.01",
								value: form.gate_min_expectancy_r,
								onChange: function (e) {
									setField("gate_min_expectancy_r", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Gate min profit factor"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.01",
								value: form.gate_min_profit_factor,
								onChange: function (e) {
									setField("gate_min_profit_factor", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Gate max drawdown R"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.5",
								value: form.gate_max_drawdown_r,
								onChange: function (e) {
									setField("gate_max_drawdown_r", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Gate min last-50 R"),
							h("input", {
								className: "q-input",
								type: "number",
								step: "0.01",
								value: form.gate_min_last50_r,
								onChange: function (e) {
									setField("gate_min_last50_r", e.target.value);
								},
							}),
						),
						h(
							"label",
							{ className: "q-field" },
							h("span", null, "Execution mode"),
							h(
								"select",
								{
									className: "q-select",
									value: form.execution_mode,
									onChange: function (e) {
										setField("execution_mode", e.target.value);
									},
								},
								h("option", { value: "auto" }, "auto"),
								h("option", { value: "assist" }, "assist"),
								h("option", { value: "full" }, "full"),
							),
						),
						h(
							"label",
							{ className: "q-check" },
							h("input", {
								type: "checkbox",
								checked: !!form.no_weekend_holding,
								onChange: function (e) {
									setField("no_weekend_holding", e.target.checked);
								},
							}),
							h("span", null, "No weekend holding"),
						),
						h(
							"label",
							{ className: "q-check" },
							h("input", {
								type: "checkbox",
								checked: !!form.no_overnight_holding,
								onChange: function (e) {
									setField("no_overnight_holding", e.target.checked);
								},
							}),
							h("span", null, "No overnight holding"),
						),
					),
					h(
						"div",
						{ className: "q-row" },
						h(
							"span",
							{ className: "q-muted q-small" },
							"Gate thresholds are human-owned; strategy edge is measured net of costs.",
						),
						h(
							"button",
							{
								className: "q-button q-button-primary",
								onClick: saveGuardrails,
							},
							"Save guardrails",
						),
					),
				),
			);
		}

		function SystemView(props) {
			var metrics = useJson("/metrics", props.rev);
			var state = useJson("/state", props.rev);
			var settings = useJson("/settings", props.rev);
			var symbols = useJson("/canonical-symbols", props.rev);
			var m = metrics.data || {};
			var st = state.data || {};
			var s = settings.data || {};
			return h(
				"div",
				{ className: "q-stack" },
				h(ErrorLine, { error: metrics.error || state.error }),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, { label: "Equity", value: num(st.equity, 2) }),
					h(Kpi, {
						label: "Migrations applied",
						value: num(m.migrations_applied || 0, 0),
					}),
					h(Kpi, {
						label: "DB connections",
						value: num(m.db_connections || 0, 0),
					}),
					h(Kpi, {
						label: "Open positions",
						value: num(m.open_positions || 0, 0),
					}),
					h(Kpi, { label: "Trades 24h", value: num(m.trades_24h || 0, 0) }),
					h(Kpi, {
						label: "Last bar",
						value: age(m.last_bar_at),
						sub: shortTime(m.last_bar_at),
					}),
				),
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{ title: "Control plane state" },
						h("pre", { className: "q-pre" }, textOf(st)),
					),
					h(
						Card,
						{ title: "Core metrics" },
						h("pre", { className: "q-pre" }, textOf(m)),
					),
					h(
						Card,
						{ title: "Settings snapshot" },
						h(
							"pre",
							{ className: "q-pre" },
							textOf(Object.assign({}, s, { presets: undefined })),
						),
					),
					h(
						Card,
						{ title: "Canonical registry" },
						((symbols.data && symbols.data.symbols) || []).map(function (sym) {
							return h(
								"div",
								{ key: sym.canonical, className: "q-lesson" },
								h(
									"div",
									{ className: "q-lesson-title" },
									sym.canonical + " -> " + (sym.broker_symbol || "unresolved"),
								),
								h(
									"div",
									{ className: "q-lesson-body" },
									sym.description || "-",
								),
							);
						}),
					),
				),
			);
		}

		function QuantPage() {
			var [rev, setRev] = React.useState(0);
			var [tab, setTab] = React.useState("overview");
			var [notice, setNotice] = React.useState({ text: "", kind: "" });
			var state = useJson("/state", rev);
			var settings = useJson("/settings", rev);
			var summary = useJson("/summary", rev);
			var broker = useJson("/broker", rev);
			var st = state.data || {};
			var s = settings.data || {};
			var brokerWarnings = (broker.data && broker.data.warnings) || [];

			function reload() {
				setRev(function (v) {
					return v + 1;
				});
			}

			function notify(text, kind) {
				setNotice({ text: text, kind: kind || "" });
			}

			function toggleLive() {
				var allow = !s.allow_live;
				post("/settings/live", { allow: allow })
					.then(function () {
						notify(
							allow ? "Live execution enabled." : "Live execution paused.",
							"ok",
						);
						reload();
					})
					.catch(function (err) {
						notify("Live switch failed: " + String(err), "error");
					});
			}

			function haltOrResume() {
				var halted = !!st.halted;
				var req = halted
					? post("/resume", {})
					: post("/halt", { reason: "manual dashboard halt" });
				req
					.then(function () {
						notify(
							halted ? "System resumed." : "Emergency halt triggered.",
							halted ? "ok" : "error",
						);
						reload();
					})
					.catch(function (err) {
						notify("Halt/resume failed: " + String(err), "error");
					});
			}

			function closeAll() {
				post("/positions/close-all", {})
					.then(function (res) {
						notify("Closed " + (res.closed || 0) + " open position(s).", "ok");
						reload();
					})
					.catch(function (err) {
						notify("Close all failed: " + String(err), "error");
					});
			}

			var live = !!(st.live_workspace_id && st.live_workspace_id > 0);
			var content = null;
			if (tab === "overview")
				content = h(OverviewView, {
					rev: rev,
					reload: reload,
					notify: notify,
					onNavigate: setTab,
				});
			else if (tab === "analytics")
				content = h(AnalyticsView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else if (tab === "workspaces")
				content = h(WorkspacesView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else if (tab === "symbols")
				content = h(SymbolsView, { rev: rev, reload: reload, notify: notify });
			else if (tab === "broker")
				content = h(BrokerView, { rev: rev, reload: reload, notify: notify });
			else if (tab === "execution")
				content = h(ExecutionView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else if (tab === "replay")
				content = h(ReplayView, { rev: rev, reload: reload, notify: notify });
			else if (tab === "ai")
				content = h(AILabView, { rev: rev, reload: reload, notify: notify });
			else if (tab === "controls")
				content = h(ControlsView, { rev: rev, reload: reload, notify: notify });
			else
				content = h(SystemView, { rev: rev, reload: reload, notify: notify });

			var statusItems = [
				{
					label: "Execution",
					value: live ? "Live slot #" + st.live_workspace_id : "No live slot",
					tone: live ? "q-pos" : "q-muted",
					dot: true,
				},
				{
					label: "System",
					value: st.halted ? "Halted" : "Running",
					tone: st.halted ? "q-neg" : "q-pos",
				},
				{
					label: "Orders",
					value: s.allow_live ? "Enabled" : "Locked",
					tone: s.allow_live ? "q-pos" : "q-warn",
				},
				{
					label: "Trading mode",
					value:
						(broker.data &&
							broker.data.settings &&
							broker.data.settings.trading_mode) ||
						"-",
					tone: "q-muted",
				},
				{ label: "Equity", value: num(st.equity, 2), tone: "" },
				{
					label: "Day P&L",
					value: signed(st.day_pnl, 2),
					tone: Number(st.day_pnl) >= 0 ? "q-pos" : "q-neg",
				},
				{
					label: "Closed trades",
					value: num((summary.data && summary.data.trades) || 0, 0),
					tone: "",
				},
			];

			return h(
				"div",
				{
					className: "q-root",
					style: {
						color:
							"var(--dt-foreground, var(--midground-base, var(--midground)))",
					},
				},
				h(
					"div",
					{ className: "q-shell" },
					h(
						"header",
						{ className: "q-masthead" },
						h(
							"div",
							{ className: "q-brand" },
							h(
								"div",
								{ className: "q-brand-copy" },
								h("div", { className: "q-brand-kicker" }, "Hermes Quant"),
								h("h1", { className: "q-brand-title" }, "Quant Control"),
								h(
									"div",
									{ className: "q-brand-sub" },
									"XAUUSD, USTEC and BTCUSD execution under deterministic gates and autonomous research.",
								),
							),
						),
						h(
							"div",
							{ className: "q-actions" },
							h(
								"button",
								{
									className: cls(
										"q-button",
										s.allow_live ? "q-button-danger" : "q-button-primary",
									),
									onClick: toggleLive,
								},
								s.allow_live ? "Lock live orders" : "Enable live orders",
							),
							h(
								"button",
								{
									className: cls(
										"q-button",
										st.halted ? "q-button-primary" : "q-button-danger",
									),
									onClick: haltOrResume,
								},
								st.halted ? "Resume" : "Emergency halt",
							),
							h(
								"button",
								{ className: "q-button", onClick: closeAll },
								"Close all",
							),
							h(
								"button",
								{ className: "q-button q-button-ghost", onClick: reload },
								"Refresh",
							),
						),
					),
					h(
						"div",
						{
							className: "q-status-ribbon",
							role: "status",
							"aria-label": "Account and execution status",
						},
						statusItems.map(function (item) {
							return h(
								"div",
								{ key: item.label, className: "q-status-item" },
								h("span", { className: "q-status-label" }, item.label),
								h(
									"span",
									{ className: cls("q-status-value", item.tone) },
									item.dot ? h("span", { className: "q-dot" }) : null,
									item.value,
								),
							);
						}),
					),
					h(Notice, {
						notice: notice,
						onClear: function () {
							setNotice({ text: "", kind: "" });
						},
					}),
					brokerWarnings.length
						? h(
								"div",
								{ className: "q-stack q-broker-warnings" },
								h(BrokerWarnings, { warnings: brokerWarnings }),
							)
						: null,
					state.error
						? h(ErrorLine, {
								error: "Control plane unavailable: " + state.error,
							})
						: null,
					h(
						"div",
						{ className: "q-workspace" },
						h(
							"nav",
							{ className: "q-tabs", "aria-label": "Quant sections" },
							TABS.map(function (item) {
								return h(
									"button",
									{
										key: item.id,
										type: "button",
										className: cls(
											"q-tab",
											tab === item.id ? "q-tab-active" : "",
										),
										"aria-current": tab === item.id ? "page" : undefined,
										onClick: function () {
											setTab(item.id);
										},
									},
									item.label,
								);
							}),
						),
						h("main", { className: "q-content" }, content),
					),
				),
			);
		}

		function HeaderPeek() {
			var state = useJson("/state", 0, 10000);
			var summary = useJson("/summary", 0, 15000);
			var st = state.data || {};
			var sm = summary.data || {};
			return h(
				"span",
				{
					className: "q-root q-header-peek",
					title: "Quant account equity and today's PnL",
				},
				"Quant " + num(st.equity, 2) + " (" + signed(st.day_pnl, 2) + ")",
				h(
					"span",
					{
						className: cls(
							"q-badge",
							st.halted ? "q-badge-neg" : "q-badge-pos",
						),
					},
					st.halted ? "halted" : "ok",
				),
				sm.trades !== undefined
					? h("span", { className: "q-badge" }, String(sm.trades) + " trades")
					: null,
			);
		}

		return { QuantPage: QuantPage, HeaderPeek: HeaderPeek };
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
