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
			"session-vwap",
		];
		var TABS = [
			{ id: "overview", label: "Overview" },
			{ id: "trading", label: "Trading" },
			{ id: "strategies", label: "Strategies" },
			{ id: "ai", label: "AI & RSI" },
			{ id: "accounts", label: "Accounts & Risk" },
		];
		var RuntimeContext = React.createContext(null);
		var HEALTH_CHECK_ORDER = [
			"container",
			"rpyc_connection",
			"account_session",
			"algo_trading",
			"order_check_dry_run",
			"gui_agent_dry_run",
			"win_gui_ready",
		];
		var HEALTH_CHECK_LABELS = {
			container: "Container",
			rpyc_connection: "RPyC connection",
			account_session: "Account session",
			algo_trading: "Algo trading",
			order_check_dry_run: "Order check (dry run)",
			gui_agent_dry_run: "GUI agent (dry run)",
			win_gui_ready: "Win GUI ready",
			x11_automation: "X11 automation",
			symbol_lookup: "Symbol lookup",
			bridge_dry_run: "Bridge dry run",
		};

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
			if (value === null || value === undefined || value === "") return "-";
			var n = Number(value);
			if (!isFinite(n)) return "-";
			return (n > 0 ? "+" : "") + num(n, digits === undefined ? 2 : digits);
		}

		function pct(value, digits) {
			if (value === null || value === undefined || value === "") return "-";
			var n = Number(value);
			if (!isFinite(n)) return "-";
			return num(n, digits === undefined ? 1 : digits) + "%";
		}

		function withUnit(value, unit) {
			return value === "-" ? "-" : value + unit;
		}

		function finiteNumber(value) {
			if (value === null || value === undefined || value === "") return null;
			var n = Number(value);
			return isFinite(n) ? n : null;
		}

		function toneFor(value) {
			var n = finiteNumber(value);
			if (n === null) return "";
			return n >= 0 ? "q-pos" : "q-neg";
		}

		function orDash(value) {
			if (value === null || value === undefined || value === "") return "-";
			return String(value);
		}

		function errorMessage(err) {
			var raw;
			var start;
			var parsed;
			var detail;
			var nested;
			if (err === null || err === undefined) return "unknown error";
			raw = err && err.message ? String(err.message) : String(err);
			raw = raw.replace(/^Error:\s*/, "");
			start = raw.indexOf("{");
			if (start >= 0) {
				try {
					parsed = JSON.parse(raw.slice(start));
					detail =
						parsed &&
						(parsed.detail !== undefined ? parsed.detail : parsed.error);
					if (detail !== undefined && detail !== null) {
						if (typeof detail === "string") {
							raw = detail.replace(/^Error:\s*/, "");
							try {
								nested = JSON.parse(raw);
								if (nested && nested.error) raw = String(nested.error);
							} catch (nestedErr) {
								raw = detail;
							}
						} else {
							raw = textOf(detail);
						}
					}
				} catch (parseErr) {
					raw = raw.replace(/^Error:\s*/, "");
				}
			}
			return raw || "unknown error";
		}

		function confirmAction(message) {
			if (typeof window === "undefined" || typeof window.confirm !== "function")
				return false;
			return window.confirm(message);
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

		function legacyCopyText(value) {
			if (typeof document === "undefined" || !document.body) return false;
			var area = document.createElement("textarea");
			area.value = value;
			area.setAttribute("readonly", "");
			area.style.position = "fixed";
			area.style.top = "0";
			area.style.left = "0";
			area.style.opacity = "0";
			document.body.appendChild(area);
			area.focus();
			area.select();
			var ok = false;
			try {
				ok = document.execCommand("copy");
			} catch (err) {
				ok = false;
			}
			document.body.removeChild(area);
			return ok;
		}

		function copyText(value) {
			var text = String(value === undefined || value === null ? "" : value);
			if (
				typeof navigator !== "undefined" &&
				navigator.clipboard &&
				typeof navigator.clipboard.writeText === "function"
			) {
				return navigator.clipboard
					.writeText(text)
					.then(function () {
						return true;
					})
					.catch(function () {
						return legacyCopyText(text);
					});
			}
			return Promise.resolve(legacyCopyText(text));
		}

		function normalizeHealthStatus(value) {
			if (value === true) return "pass";
			if (value === false) return "fail";
			var s = String(value === undefined || value === null ? "" : value)
				.trim()
				.toLowerCase();
			if (
				s === "pass" ||
				s === "passed" ||
				s === "ok" ||
				s === "healthy" ||
				s === "success" ||
				s === "ready" ||
				s === "true"
			)
				return "pass";
			if (s === "warn" || s === "warning" || s === "degraded") return "warn";
			if (
				s === "fail" ||
				s === "failed" ||
				s === "error" ||
				s === "unhealthy" ||
				s === "false"
			)
				return "fail";
			if (
				s === "skip" ||
				s === "skipped" ||
				s === "n/a" ||
				s === "not_applicable"
			)
				return "skip";
			if (!s) return "info";
			return s;
		}

		function healthStatusLabel(status) {
			if (status === "pass") return "PASS";
			if (status === "warn") return "WARN";
			if (status === "fail") return "FAIL";
			if (status === "skip") return "SKIP";
			return String(status || "info").toUpperCase();
		}

		function healthStatusTone(status) {
			if (status === "pass") return "q-badge-pos";
			if (status === "warn") return "q-badge-warn";
			if (status === "fail") return "q-badge-neg";
			return "";
		}

		function normalizeHealthCheck(key, raw) {
			if (raw === null || raw === undefined) return null;
			var status;
			var detail;
			var extras = [];
			if (typeof raw === "object" && !Array.isArray(raw)) {
				if (raw.status !== undefined) status = raw.status;
				else if (raw.state !== undefined) status = raw.state;
				else if (raw.result !== undefined) status = raw.result;
				else if (raw.ok !== undefined) status = raw.ok;
				else if (raw.passed !== undefined) status = raw.passed;
				else if (raw.pass !== undefined) status = raw.pass;
				else status = "info";
				detail =
					raw.detail ||
					raw.message ||
					raw.error ||
					raw.reason ||
					raw.hint ||
					raw.text ||
					"";
				if (!detail) {
					Object.keys(raw).forEach(function (k) {
						if (
							[
								"status",
								"state",
								"result",
								"ok",
								"passed",
								"pass",
								"detail",
								"message",
								"error",
								"reason",
								"hint",
								"text",
								"key",
								"name",
								"check",
								"id",
							].indexOf(k) < 0
						) {
							extras.push(k + "=" + textOf(raw[k]));
						}
					});
					detail = extras.join(" · ");
				}
			} else {
				status = raw;
				detail = "";
			}
			return {
				key: String(key),
				label: HEALTH_CHECK_LABELS[key] || String(key).replace(/_/g, " "),
				status: normalizeHealthStatus(status),
				detail: String(detail || ""),
			};
		}

		function extractHealthChecks(payload) {
			var source = payload && typeof payload === "object" ? payload : {};
			var wrapped = false;
			var container = source;
			if (source.checks !== undefined && source.checks !== null) {
				container = source.checks;
				wrapped = true;
			} else if (source.results !== undefined && source.results !== null) {
				container = source.results;
				wrapped = true;
			} else if (source.items !== undefined && source.items !== null) {
				container = source.items;
				wrapped = true;
			}
			var items = [];
			var seen = {};
			function add(key, raw) {
				var k = String(key || "").trim();
				if (!k || seen[k]) return;
				var item = normalizeHealthCheck(k, raw);
				if (!item) return;
				seen[k] = true;
				items.push(item);
			}
			if (Array.isArray(container)) {
				container.forEach(function (entry, idx) {
					if (!entry || typeof entry !== "object") return;
					var k =
						entry.key ||
						entry.name ||
						entry.check ||
						entry.id ||
						"check_" + (idx + 1);
					add(k, entry);
				});
				return items;
			}
			if (container && typeof container === "object") {
				HEALTH_CHECK_ORDER.forEach(function (key) {
					if (Object.prototype.hasOwnProperty.call(container, key))
						add(key, container[key]);
				});
				Object.keys(container).forEach(function (key) {
					var lower = key.toLowerCase();
					if (seen[key]) return;
					if (
						[
							"ok",
							"passed",
							"pass",
							"error",
							"message",
							"detail",
							"summary",
							"mode",
							"trading_mode",
							"instance",
							"slug",
							"instance_slug",
							"duration_ms",
							"checked_at",
							"timestamp",
						].indexOf(lower) >= 0
					)
						return;
					var value = container[key];
					if (value === null || value === undefined) return;
					if (!wrapped) {
						if (typeof value !== "object") return;
					} else if (typeof value === "number" || typeof value === "function") {
						return;
					}
					add(key, value);
				});
			}
			return items;
		}

		function healthOverall(payload) {
			if (!payload || typeof payload !== "object") return "info";
			var checks = extractHealthChecks(payload);
			var statuses = checks.map(function (item) {
				return item.status;
			});
			if (
				payload.ok === false ||
				payload.passed === false ||
				statuses.indexOf("fail") >= 0
			)
				return "fail";
			if (statuses.indexOf("warn") >= 0) return "warn";
			if (
				payload.ok === true ||
				payload.passed === true ||
				statuses.indexOf("pass") >= 0
			)
				return "pass";
			if (
				statuses.length &&
				statuses.every(function (status) {
					return status === "skip";
				})
			)
				return "warn";
			return "info";
		}

		function instanceContainerState(inst) {
			if (!inst || !inst.container) return "unknown";
			return inst.container.health || inst.container.state || "unknown";
		}

		function instanceHealthy(inst) {
			if (!inst || inst.halted) return false;
			var state = String(instanceContainerState(inst)).toLowerCase();
			var containerOk = state === "healthy" || state === "running";
			return containerOk && !inst.last_error;
		}

		function instanceStatusText(inst) {
			if (!inst) return "UNKNOWN";
			if (inst.halted) return "HALTED";
			if (inst.enabled === false) return "PAUSED";
			return "ACTIVE";
		}

		function instanceStatusTone(inst) {
			if (!inst) return "";
			if (inst.halted) return "q-badge-neg";
			if (inst.enabled === false) return "q-badge-warn";
			return "q-badge-live";
		}

		function accountHealthBadge(inst) {
			if (!inst) return { label: "UNKNOWN", tone: "" };
			if (inst.halted) return { label: "HALTED", tone: "q-badge-neg" };
			if (instanceHealthy(inst))
				return { label: "HEALTHY", tone: "q-badge-pos" };
			if (inst.enabled === false)
				return { label: "PAUSED", tone: "q-badge-warn" };
			return { label: "DEGRADED", tone: "q-badge-warn" };
		}

		function instanceOptionLabel(inst) {
			var name = String((inst && (inst.name || inst.slug)) || "MT5");
			if (inst && inst.is_primary && name.toLowerCase().indexOf("primary") < 0)
				name = "Primary " + name;
			return inst && inst.broker_server
				? name + " (" + inst.broker_server + ")"
				: name;
		}

		function dealTimeLabel(value) {
			var ms;
			if (value === null || value === undefined || value === "") return "-";
			if (typeof value === "number" || /^\d+(\.\d+)?$/.test(String(value))) {
				ms = Number(value) * 1000;
				if (isFinite(ms)) return shortTime(new Date(ms).toISOString());
			}
			return shortTime(value);
		}

		function CopyButton(props) {
			var pair = React.useState("");
			var copied = pair[0];
			var setCopied = pair[1];
			var timerRef = React.useRef(null);
			React.useEffect(function () {
				return function () {
					if (timerRef.current) clearTimeout(timerRef.current);
				};
			}, []);
			function onClick() {
				copyText(props.text || "").then(function (ok) {
					setCopied(ok ? "Copied" : "Copy failed");
					if (timerRef.current) clearTimeout(timerRef.current);
					timerRef.current = setTimeout(function () {
						setCopied("");
					}, 1800);
				});
			}
			return h(
				"button",
				{
					type: "button",
					className: cls("q-button q-button-sm", props.className || ""),
					"aria-live": "polite",
					onClick: onClick,
				},
				copied || props.label || "Copy",
			);
		}

		function AlertModal(props) {
			var open = !!props.alert;
			React.useEffect(
				function () {
					if (!open || typeof document === "undefined") return undefined;
					function onKey(event) {
						if (event.key === "Escape" || event.key === "Esc") {
							props.onDismiss();
						}
					}
					document.addEventListener("keydown", onKey);
					return function () {
						document.removeEventListener("keydown", onKey);
					};
				},
				[open, props.onDismiss],
			);
			if (!props.alert) return null;
			var alert = props.alert;
			var details = alert.details || alert.message || "";
			return h(
				"div",
				{
					className: "q-overlay q-alert-backdrop",
					role: "presentation",
					onClick: function (event) {
						if (event.target === event.currentTarget) props.onDismiss();
					},
				},
				h(
					"div",
					{
						className: "q-alert-dialog",
						role: "alertdialog",
						"aria-modal": "true",
						"aria-labelledby": "q-alert-title",
						"aria-describedby": "q-alert-message",
						tabIndex: -1,
					},
					h(
						"div",
						{ className: "q-alert-head" },
						h(
							"div",
							null,
							h(
								"div",
								{ className: "q-alert-kicker" },
								alert.kind === "critical" ? "Critical alert" : "Error alert",
							),
							h(
								"h2",
								{ id: "q-alert-title", className: "q-alert-title" },
								alert.title || "Something went wrong",
							),
						),
						h(
							"button",
							{
								type: "button",
								className: "q-icon-button",
								"aria-label": "Dismiss alert",
								onClick: props.onDismiss,
							},
							"×",
						),
					),
					h(
						"p",
						{ id: "q-alert-message", className: "q-alert-message" },
						alert.message || "",
					),
					h("pre", { className: "q-alert-detail", tabIndex: 0 }, details),
					alert.timestamp
						? h(
								"div",
								{ className: "q-small q-muted" },
								"Captured " + alert.timestamp,
							)
						: null,
					h(
						"div",
						{ className: "q-alert-actions" },
						h(CopyButton, { text: details, label: "Copy error" }),
						h(
							"button",
							{
								type: "button",
								className: "q-button q-button-primary",
								onClick: props.onDismiss,
								autoFocus: true,
							},
							"Dismiss",
						),
					),
				),
			);
		}

		function ToastStack(props) {
			var toasts = props.toasts || [];
			return h(
				"div",
				{
					className: "q-toast-stack",
					role: "status",
					"aria-live": "polite",
					"aria-atomic": "false",
				},
				toasts.map(function (item) {
					var tone =
						item.kind === "ok" ? "ok" : item.kind === "warn" ? "warn" : "info";
					return h(
						"div",
						{ key: item.id, className: "q-toast q-toast-" + tone },
						h("span", {
							className: "q-toast-mark",
							"aria-hidden": "true",
						}),
						h("span", { className: "q-toast-text q-wrap" }, item.text),
						h(
							"button",
							{
								type: "button",
								className: "q-toast-close",
								"aria-label": "Dismiss notification",
								onClick: function () {
									props.onDismiss(item.id);
								},
							},
							"×",
						),
					);
				}),
			);
		}

		function useHealthCheck(notify) {
			var pair = React.useState({});
			var states = pair[0];
			var setStates = pair[1];
			var mountedRef = React.useRef(true);
			React.useEffect(function () {
				mountedRef.current = true;
				return function () {
					mountedRef.current = false;
				};
			}, []);
			function run(inst, requestedMode) {
				var overall;
				var checks;
				var lines;
				var full;
				if (!inst || !inst.slug) return;
				var mode = String(
					requestedMode || inst.trading_mode || "NORMAL",
				).toUpperCase();
				setStates(function (prev) {
					var old = prev[inst.slug] || {};
					return Object.assign({}, prev, {
						[inst.slug]: {
							loading: true,
							mode: mode,
							testedMode: mode,
							result: old.result || null,
							error: null,
							updatedAt: old.updatedAt || null,
						},
					});
				});
				post(
					"/mt5/instances/" + encodeURIComponent(inst.slug) + "/health-check",
					{ mode: mode },
				)
					.then(function (res) {
						if (!mountedRef.current) return;
						setStates(function (prev) {
							return Object.assign({}, prev, {
								[inst.slug]: {
									loading: false,
									mode: mode,
									testedMode: mode,
									result: res || {},
									error: null,
									updatedAt: new Date().toISOString(),
								},
							});
						});
						if (typeof notify === "function") {
							overall = healthOverall(res);
							if (overall === "fail") {
								checks = extractHealthChecks(res);
								lines = checks
									.map(function (item) {
										return (
											item.label +
											": " +
											healthStatusLabel(item.status) +
											(item.detail ? " - " + item.detail : "")
										);
									})
									.join("\n");
								notify(
									"MT5 dry-run failed for " +
										(inst.name || inst.slug) +
										": " +
										(lines || textOf(res)),
									"error",
								);
							} else if (overall === "warn") {
								notify(
									"MT5 dry-run completed with warnings for " +
										(inst.name || inst.slug) +
										".",
									"warn",
								);
							} else {
								notify(
									"Dry-run health check passed for " +
										(inst.name || inst.slug) +
										".",
									"ok",
								);
							}
						}
					})
					.catch(function (err) {
						if (!mountedRef.current) return;
						full = errorMessage(err);
						setStates(function (prev) {
							return Object.assign({}, prev, {
								[inst.slug]: {
									loading: false,
									mode: mode,
									testedMode: mode,
									result: null,
									error: full,
									updatedAt: new Date().toISOString(),
								},
							});
						});
						if (typeof notify === "function") {
							notify(
								"MT5 health check failed for " +
									(inst.name || inst.slug) +
									": " +
									full,
								"error",
							);
						}
					});
			}
			return { states: states, run: run };
		}

		function HealthResultPanel(props) {
			var state = props.state;
			var inst = props.inst;
			var onRun = props.onRun;
			if (!state) return null;
			var testMode =
				state.testedMode ||
				state.mode ||
				(inst && inst.trading_mode) ||
				"NORMAL";
			var alternate = testMode === "HERETIC" ? "NORMAL" : "HERETIC";
			var result = state.result;
			var checks = result ? extractHealthChecks(result) : [];
			var overall = result ? healthOverall(result) : "info";
			var resultFailed =
				!!result && (overall === "fail" || result.ok === false);
			var resultErrorText = "";
			var summaryText =
				result &&
				(result.summary || result.message || result.error || result.detail)
					? String(
							result.summary || result.message || result.error || result.detail,
						)
					: "";
			if (resultFailed) {
				resultErrorText = String(
					result.error || result.summary || result.message || "",
				);
				if (checks.length) {
					resultErrorText =
						(resultErrorText ? resultErrorText + "\n" : "") +
						checks
							.map(function (item) {
								return (
									item.label +
									": " +
									healthStatusLabel(item.status) +
									(item.detail ? " - " + item.detail : "")
								);
							})
							.join("\n");
				}
				if (!resultErrorText) resultErrorText = textOf(result);
			}
			return h(
				"div",
				{ className: "q-health-panel" },
				h(
					"div",
					{ className: "q-health-head" },
					h(
						"div",
						{ className: "q-row-tight" },
						h("span", { className: "q-strong" }, "Dry-run health check"),
						h("span", { className: "q-badge" }, "Mode " + testMode),
						result
							? h(
									"span",
									{
										className: cls("q-badge", healthStatusTone(overall)),
									},
									overall === "pass"
										? "PASS"
										: overall === "warn"
											? "WARN"
											: overall === "fail"
												? "FAIL"
												: "DONE",
								)
							: null,
					),
					state.loading
						? h("span", { className: "q-small q-muted" }, "Running checks...")
						: h(
								"div",
								{ className: "q-row-tight" },
								h(
									"button",
									{
										type: "button",
										className: "q-button q-button-sm",
										disabled: !inst || state.loading,
										onClick: function () {
											onRun(inst, alternate);
										},
									},
									"Test alternate (" + alternate + ")",
								),
								h(
									"button",
									{
										type: "button",
										className: "q-button q-button-sm q-button-ghost",
										disabled: !inst || state.loading,
										onClick: function () {
											onRun(inst, testMode);
										},
									},
									"Re-run",
								),
							),
				),
				state.loading
					? h(
							"div",
							{ className: "q-health-loading" },
							h("span", {
								className: "q-spinner",
								"aria-hidden": "true",
							}),
							"Running dry-run health checks for " +
								(inst ? inst.name || inst.slug : "account") +
								" in " +
								state.mode +
								" mode...",
						)
					: null,
				state.error
					? h(
							"div",
							{ className: "q-health-error" },
							h(
								"div",
								{ className: "q-row-tight" },
								h("span", { className: "q-badge q-badge-neg" }, "ERROR"),
								h(
									"span",
									{ className: "q-strong" },
									"Health check request failed",
								),
							),
							h("pre", { className: "q-health-pre" }, state.error),
							h(CopyButton, { text: state.error, label: "Copy error" }),
						)
					: null,
				resultFailed
					? h(
							"div",
							{ className: "q-health-error" },
							h(
								"div",
								{ className: "q-row-tight" },
								h("span", { className: "q-badge q-badge-neg" }, "FAILED"),
								h(
									"span",
									{ className: "q-strong" },
									"Dry-run reported failures",
								),
							),
							h("pre", { className: "q-health-pre" }, resultErrorText),
							h(CopyButton, {
								text: resultErrorText,
								label: "Copy error",
							}),
						)
					: null,
				result
					? h(
							"div",
							{ className: "q-stack", style: { gap: "8px" } },
							summaryText
								? h("div", { className: "q-small q-muted q-wrap" }, summaryText)
								: null,
							checks.length
								? h(
										"div",
										{ className: "q-health-checks" },
										checks.map(function (item) {
											return h(
												"div",
												{ key: item.key, className: "q-health-check" },
												h(
													"div",
													{ className: "q-health-check-head" },
													h("span", { className: "q-strong" }, item.label),
													h(
														"span",
														{
															className: cls(
																"q-badge",
																healthStatusTone(item.status),
															),
														},
														healthStatusLabel(item.status),
													),
												),
												item.detail
													? h(
															"div",
															{ className: "q-small q-muted q-wrap" },
															item.detail,
														)
													: null,
											);
										}),
									)
								: h(
										"div",
										{ className: "q-small q-muted" },
										"Dry-run completed without individual check entries.",
									),
							state.updatedAt
								? h(
										"div",
										{ className: "q-small q-muted" },
										"Checked " + shortTime(state.updatedAt),
									)
								: null,
						)
					: null,
			);
		}

		function useJson(path, rev, interval) {
			var initial = {
				path: path,
				data: null,
				error: null,
				loading: !!path,
				stale: false,
				updatedAt: 0,
			};
			var state = React.useState(initial);
			var value = state[0];
			var setValue = state[1];
			React.useEffect(
				function () {
					var alive = true;
					var inFlight = false;
					var handle = null;
					var period = interval || POLL_MS;
					var requestPath = path;
					if (!path) {
						setValue({
							path: "",
							data: null,
							error: null,
							loading: false,
							stale: false,
							updatedAt: 0,
						});
						return function () {};
					}
					setValue(function (prev) {
						if (prev.path === requestPath) {
							return Object.assign({}, prev, {
								loading: prev.data === null,
							});
						}
						return {
							path: requestPath,
							data: null,
							error: null,
							loading: true,
							stale: false,
							updatedAt: 0,
						};
					});
					function hidden() {
						return (
							typeof document !== "undefined" &&
							document.visibilityState === "hidden"
						);
					}
					function stopTimer() {
						if (handle !== null) {
							clearInterval(handle);
							handle = null;
						}
					}
					function startTimer() {
						if (handle === null && alive && !hidden()) {
							handle = setInterval(tick, period);
						}
					}
					function publishError(err, targetPath) {
						if (!alive) return;
						setValue(function (prev) {
							var same = prev.path === targetPath;
							var lastData = same ? prev.data : null;
							return {
								path: targetPath,
								data: lastData,
								error: String(err),
								loading: false,
								stale: lastData !== null && lastData !== undefined,
								updatedAt: same ? prev.updatedAt : 0,
							};
						});
					}
					function tick() {
						if (!alive || inFlight || hidden()) return;
						inFlight = true;
						var settled = false;
						var timeoutId = setTimeout(function () {
							if (settled) return;
							settled = true;
							inFlight = false;
							publishError(new Error("request timeout"), requestPath);
						}, 15000);
						Promise.resolve()
							.then(function () {
								return SDK.fetchJSON(API + requestPath);
							})
							.then(function (data) {
								if (settled) return;
								settled = true;
								clearTimeout(timeoutId);
								inFlight = false;
								if (!alive) return;
								setValue({
									path: requestPath,
									data: data,
									error: null,
									loading: false,
									stale: false,
									updatedAt: Date.now(),
								});
							})
							.catch(function (err) {
								if (settled) return;
								settled = true;
								clearTimeout(timeoutId);
								inFlight = false;
								publishError(err, requestPath);
							});
					}
					function onVisibility() {
						if (hidden()) {
							stopTimer();
						} else {
							tick();
							startTimer();
						}
					}
					if (!hidden()) {
						tick();
						startTimer();
					}
					if (
						typeof document !== "undefined" &&
						typeof document.addEventListener === "function"
					) {
						document.addEventListener("visibilitychange", onVisibility);
					}
					return function () {
						alive = false;
						stopTimer();
						if (
							typeof document !== "undefined" &&
							typeof document.removeEventListener === "function"
						) {
							document.removeEventListener("visibilitychange", onVisibility);
						}
					};
				},
				[path, rev, interval],
			);
			if (value.path !== path) {
				if (!path)
					return {
						path: "",
						data: null,
						error: null,
						loading: false,
						stale: false,
						updatedAt: 0,
					};
				return {
					path: path,
					data: null,
					error: null,
					loading: true,
					stale: false,
					updatedAt: 0,
				};
			}
			return value;
		}

		function usePending() {
			var state = React.useState("");
			var pending = state[0];
			var setPending = state[1];
			var busyRef = React.useRef(false);
			var mountedRef = React.useRef(true);
			React.useEffect(function () {
				mountedRef.current = true;
				return function () {
					mountedRef.current = false;
				};
			}, []);
			function start(key) {
				if (busyRef.current) return false;
				busyRef.current = true;
				if (mountedRef.current) setPending(key || "busy");
				return true;
			}
			function finish() {
				busyRef.current = false;
				if (mountedRef.current) setPending("");
			}
			return { pending: pending, start: start, finish: finish };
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

		function patch(path, body) {
			return request(path, {
				method: "PATCH",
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
							props.actions || props.right
								? h(
										"div",
										{ className: "q-row-tight" },
										props.actions || props.right,
									)
								: null,
						)
					: null,
				props.children,
			);
		}

		function ErrorLine(props) {
			if (!props.error) return null;
			return h(
				"div",
				{ className: "q-data-note q-neg q-small q-wrap", role: "status" },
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

		function DataErrors(props) {
			var runtime = RuntimeContext ? React.useContext(RuntimeContext) : null;
			var sources = props.sources || [];
			var items = [];
			sources.forEach(function (pair) {
				var name = pair[0];
				var src = pair[1];
				if (!src || !src.error) return;
				items.push({
					name: name,
					stale: !!src.stale,
					title: name + (src.stale ? " refresh failed" : " unavailable"),
					detail: errorMessage(src.error),
				});
			});
			if (!items.length) return null;
			return h(
				"div",
				{ className: "q-data-status", role: "status" },
				h("span", { className: "q-data-dot", "aria-hidden": "true" }),
				h(
					"span",
					{ className: "q-small q-muted q-wrap" },
					items
						.map(function (item) {
							return (
								item.title +
								(item.stale ? " (showing last known snapshot)" : "")
							);
						})
						.join(" · "),
				),
				runtime && runtime.notify
					? h(
							"button",
							{
								type: "button",
								className: "q-link-button",
								onClick: function () {
									runtime.notify(
										items
											.map(function (item) {
												return item.name + ": " + item.detail;
											})
											.join("\n"),
										"error",
									);
								},
							},
							"Details",
						)
					: null,
			);
		}

		function StaleBadge(props) {
			if (!props.stale) return null;
			return h(
				"span",
				{
					className: "q-badge q-badge-warn",
					title: "Refresh failed; showing last known data.",
				},
				"stale",
			);
		}

		function EmptyState(props) {
			var source = props.source;
			if (source && (source.data === null || source.data === undefined)) {
				if (source.loading)
					return h(Empty, null, props.loadingText || "Loading...");
				if (source.error)
					return h(
						Empty,
						null,
						props.errorText || "Unavailable — refresh failed.",
					);
			}
			return h(
				Empty,
				null,
				props.emptyText || props.children || "No records yet.",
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
			var valueNum = finiteNumber(props.value);
			var targetNum = finiteNumber(props.target);
			var value = 0;
			if (targetNum === null || targetNum <= 0) targetNum = 1;
			if (valueNum !== null) {
				value = Math.max(0, Math.min(100, (valueNum / targetNum) * 100));
			}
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
			var gate = props.gate;
			var loaded = gate !== null && gate !== undefined;
			var data = gate || {};
			var metrics = data.metrics || {};
			var reasons = data.reasons || [];
			var sources = data.sources || {};
			var loading = props.loading;
			var error = props.error;
			var stale = props.stale;
			var passed;
			var progress;
			var target;
			var tone;
			if (!loaded) {
				if (loading) return h(Empty, null, "Loading gate verdict...");
				if (error)
					return h(ErrorLine, {
						error: "Gate verdict unavailable: " + errorMessage(error),
					});
				return h(Empty, null, "No gate verdict available yet.");
			}
			passed = data.pass === true;
			progress =
				data.progress !== undefined && data.progress !== null
					? data.progress
					: metrics.n;
			target =
				data.target !== undefined && data.target !== null ? data.target : null;
			tone = passed ? "q-badge-pos" : "q-badge-neg";
			return h(
				"div",
				{ className: "q-stack" },
				error
					? h(ErrorLine, {
							error:
								"Gate verdict refresh failed (showing last known snapshot): " +
								errorMessage(error),
						})
					: null,
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-row-tight" },
						h(
							"span",
							{ className: cls("q-badge", tone) },
							passed ? "GATE PASS" : "GATE FAIL",
						),
						h(StaleBadge, { stale: stale }),
						h(
							"span",
							{ className: "q-muted q-small" },
							num(progress, 0) +
								" / " +
								(target !== null ? num(target, 0) : "-") +
								" samples",
						),
					),
					h(
						"span",
						{ className: "q-muted q-small" },
						"sources: hist " +
							num(sources.historical_paper, 0) +
							" | paper " +
							num(sources.paper, 0) +
							" | live " +
							num(sources.live, 0),
					),
				),
				h(Progress, {
					value: progress,
					target: target !== null ? target : progress,
					pass: passed,
				}),
				h(
					"div",
					{ className: "q-kpi-grid q-kpi-grid-compact" },
					h(Kpi, {
						label: "Expectancy",
						value: withUnit(signed(metrics.expectancy_r, 4), "R"),
						tone: toneFor(metrics.expectancy_r),
					}),
					h(Kpi, {
						label: "Profit factor",
						value: num(metrics.profit_factor, 2),
						tone:
							finiteNumber(metrics.profit_factor) === null
								? ""
								: Number(metrics.profit_factor) >= 1.15
									? "q-pos"
									: "q-warn",
					}),
					h(Kpi, {
						label: "Max DD",
						value: withUnit(num(metrics.max_drawdown_r, 2), "R"),
						tone:
							finiteNumber(metrics.max_drawdown_r) === null
								? ""
								: Number(metrics.max_drawdown_r) <= 18
									? "q-pos"
									: "q-neg",
					}),
					h(Kpi, {
						label: "Last 50",
						value: withUnit(signed(metrics.last50_expectancy_r, 4), "R"),
						tone: toneFor(metrics.last50_expectancy_r),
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
							passed
								? stale || error
									? "Last known snapshot passed; refresh failed so the verdict may be stale."
									: "All deterministic gate checks passed."
								: "Gate checks have not passed.",
						),
			);
		}

		function linePoints(values, width, height) {
			var series = (values || []).map(finiteNumber).filter(function (v) {
				return v !== null;
			});
			if (!series.length)
				return { line: "", area: "", min: 0, max: 0, points: [] };
			var safeWidth = finiteNumber(width);
			var safeHeight = finiteNumber(height);
			var min = Math.min.apply(null, series);
			var max = Math.max.apply(null, series);
			var pad = 4;
			var range = max - min;
			var points;
			var line;
			var area;
			if (safeWidth === null || safeWidth <= 0) safeWidth = 720;
			if (safeHeight === null || safeHeight <= 0) safeHeight = 190;
			points = series.map(function (v, idx) {
				var x =
					series.length === 1
						? safeWidth / 2
						: pad + (idx / (series.length - 1)) * (safeWidth - pad * 2);
				var y =
					range === 0
						? safeHeight / 2
						: safeHeight - pad - ((v - min) / range) * (safeHeight - pad * 2);
				return [Number(x.toFixed(2)), Number(y.toFixed(2))];
			});
			line = points
				.map(function (p, idx) {
					return (idx ? "L" : "M") + p[0] + " " + p[1];
				})
				.join(" ");
			area =
				series.length > 1
					? line +
						" L " +
						points[points.length - 1][0] +
						" " +
						(safeHeight - pad) +
						" L " +
						points[0][0] +
						" " +
						(safeHeight - pad) +
						" Z"
					: "";
			return {
				line: line,
				area: area,
				min: min,
				max: max,
				points: points,
			};
		}

		function LineChart(props) {
			var values = (props.values || []).map(finiteNumber).filter(function (v) {
				return v !== null;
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
					chart.area
						? h("path", { className: "q-chart-area", d: chart.area })
						: null,
					values.length > 1
						? h("path", { className: "q-chart-line", d: chart.line })
						: null,
					values.length === 1
						? h("circle", {
								className: "q-chart-dot",
								cx: chart.points[0][0],
								cy: chart.points[0][1],
								r: 4,
							})
						: null,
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
			if (!values.length)
				return h(Empty, null, props.empty || "No R samples yet.");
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
			var scopeState = React.useState("all");
			var scope = scopeState[0];
			var setScope = scopeState[1];
			var mt5Res = useJson("/mt5/instances", props.rev, 15000);
			var state = useJson("/state", props.rev);
			var settings = useJson("/settings", props.rev);
			var gate = useJson("/gate", props.rev);
			var slots = useJson("/slots", props.rev);
			var cycles = useJson("/cycles", props.rev);
			var pending = useJson("/rsi-pending?min_sample=15", props.rev);
			var health = useHealthCheck(props.notify);
			var mt5Data = mt5Res.data || {};
			var mt5List = Array.isArray(mt5Data.instances) ? mt5Data.instances : [];
			var mt5PortalURL = mt5Data.portal_url || "";
			var validScope = "all";
			var selectedInst = null;
			var st = state.data || {};
			var s = settings.data || {};
			var slotList = (slots.data && slots.data.slots) || [];
			var cyc = (cycles.data && cycles.data.cycles) || [];
			var pendingData = pending.data || {};
			var hasMt5 = mt5List.length > 0;
			var totalEquity = 0;
			var totalBalance = 0;
			var totalFreeMargin = 0;
			var combinedDayPnl = 0;
			var totalOpen = 0;
			var healthyCount = 0;
			var haltedCount = 0;
			var currencies = {};
			var currencyKeys = [];
			var currencyLabel = "";
			var pendingStatus = "";
			var cyclesCount = "";
			var healthState = null;
			var acctBadge = null;
			var statusText = "";
			var cState = "unknown";
			var selector = null;
			var overallKpis = null;
			var breakdown = null;
			var overviewGrid = null;
			var detailKpis = null;
			var detailCard = null;
			if (mt5List.length) {
				mt5List.forEach(function (inst) {
					if (inst.slug === scope) validScope = scope;
				});
				selectedInst =
					mt5List.find(function (item) {
						return item.slug === validScope;
					}) || null;
				if (validScope === "all") selectedInst = null;
			}
			mt5List.forEach(function (inst) {
				var eq = finiteNumber(inst.equity);
				var bal = finiteNumber(inst.balance);
				var freeMargin = finiteNumber(inst.margin_free);
				var day = finiteNumber(inst.day_pnl);
				var open = finiteNumber(inst.open_positions);
				if (eq !== null) totalEquity += eq;
				if (bal !== null) totalBalance += bal;
				if (freeMargin !== null) totalFreeMargin += freeMargin;
				if (day !== null) combinedDayPnl += day;
				if (open !== null) totalOpen += open;
				if (instanceHealthy(inst)) healthyCount += 1;
				if (inst.halted) haltedCount += 1;
				if (inst.currency) currencies[inst.currency] = true;
			});
			currencyKeys = Object.keys(currencies);
			currencyLabel = hasMt5
				? currencyKeys.length === 1
					? currencyKeys[0]
					: currencyKeys.length > 1
						? "mixed"
						: ""
				: "";
			if (!hasMt5) {
				totalEquity = finiteNumber(st.equity) || 0;
				combinedDayPnl = finiteNumber(st.day_pnl) || 0;
				totalOpen = finiteNumber(st.open_positions) || 0;
				haltedCount = st.halted ? 1 : 0;
				healthyCount = state.data && !st.halted ? 1 : 0;
			}
			pendingStatus =
				pending.data !== null && pending.data !== undefined
					? pendingData.pending
						? "PENDING"
						: pendingData.reason ||
							(pendingData.trigger_reasons &&
								pendingData.trigger_reasons.join("; ")) ||
							"collecting"
					: pending.error
						? "unavailable"
						: pending.loading
							? "loading..."
							: "unavailable";
			cyclesCount =
				cycles.data !== null && cycles.data !== undefined
					? String(cyc.length)
					: cycles.error
						? "unavailable"
						: cycles.loading
							? "loading..."
							: "-";
			if (mt5List.length) {
				selector = h(
					"div",
					{ className: "q-scope-bar" },
					h(
						"div",
						{
							className: "q-segmented",
							role: "group",
							"aria-label": "Account scope",
						},
						h(
							"button",
							{
								type: "button",
								className: cls(
									"q-seg-button",
									validScope === "all" ? "q-seg-active" : "",
								),
								"aria-pressed": validScope === "all",
								onClick: function () {
									setScope("all");
								},
							},
							"Overall (All Accounts)",
						),
						mt5List.map(function (inst) {
							return h(
								"button",
								{
									key: inst.slug,
									type: "button",
									className: cls(
										"q-seg-button",
										validScope === inst.slug ? "q-seg-active" : "",
									),
									"aria-pressed": validScope === inst.slug,
									onClick: function () {
										setScope(inst.slug);
									},
								},
								instanceOptionLabel(inst),
							);
						}),
					),
					h(
						"button",
						{
							type: "button",
							className: "q-button q-button-sm",
							onClick: function () {
								props.onNavigate("accounts");
							},
						},
						"Manage accounts",
					),
				);
			}
			if (validScope === "all") {
				overallKpis = h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Total equity",
						value: num(totalEquity, 2),
						sub: hasMt5
							? (currencyLabel ? currencyLabel + " · " : "") +
								"Across " +
								mt5List.length +
								" MT5 accounts"
							: state.data
								? "Core account equity"
								: "State unavailable",
						tone: toneFor(combinedDayPnl),
					}),
					h(Kpi, {
						label: "Total balance",
						value: hasMt5 ? num(totalBalance, 2) : "-",
						sub: hasMt5
							? (currencyLabel ? currencyLabel + " · " : "") +
								"Free margin " +
								num(totalFreeMargin, 2)
							: "No MT5 accounts",
					}),
					h(Kpi, {
						label: "Combined day P&L",
						value: signed(combinedDayPnl, 2),
						sub: "Today UTC",
						tone: toneFor(combinedDayPnl),
					}),
					h(Kpi, {
						label: "Open positions",
						value: num(totalOpen, 0),
						sub: "Across all accounts",
					}),
					h(Kpi, {
						label: "Accounts healthy",
						value:
							healthyCount +
							" / " +
							(hasMt5 ? mt5List.length : state.data ? 1 : 0),
						sub: "Container health",
						tone:
							healthyCount > 0 && healthyCount === (hasMt5 ? mt5List.length : 1)
								? "q-pos"
								: "q-warn",
					}),
					h(Kpi, {
						label: "Halted accounts",
						value: num(haltedCount, 0),
						sub: haltedCount ? "Action required" : "No halts",
						tone: haltedCount ? "q-neg" : "q-pos",
					}),
				);
				breakdown = h(
					Card,
					{
						title: "Accounts breakdown",
						sub: hasMt5
							? healthyCount +
								" of " +
								mt5List.length +
								" healthy · " +
								haltedCount +
								" halted"
							: "No MT5 accounts reported by the control plane.",
						actions: h(
							"button",
							{
								type: "button",
								className: "q-button q-button-sm",
								onClick: function () {
									props.onNavigate("accounts");
								},
							},
							"Open accounts",
						),
					},
					hasMt5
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
											h("th", null, "Account"),
											h("th", null, "Server / login"),
											h("th", { className: "q-num" }, "Equity"),
											h("th", { className: "q-num" }, "Day P&L"),
											h("th", null, "Mode"),
											h("th", null, "Status"),
											h("th", null, ""),
										),
									),
									h(
										"tbody",
										null,
										mt5List.map(function (inst) {
											var badge = accountHealthBadge(inst);
											var acctText = inst.broker_login
												? String(inst.broker_login) +
													"@" +
													(inst.broker_server || "-")
												: inst.broker_server || "Not logged in";
											return h(
												"tr",
												{ key: inst.slug },
												h(
													"td",
													null,
													h(
														"div",
														{ className: "q-strong" },
														inst.name || inst.slug,
														inst.is_primary
															? h(
																	"span",
																	{
																		className:
																			"q-badge q-badge-live q-inline-badge",
																	},
																	"PRIMARY",
																)
															: null,
													),
													h(
														"div",
														{ className: "q-small q-muted q-mono" },
														inst.slug,
													),
												),
												h(
													"td",
													{ className: "q-small q-mono q-wrap" },
													acctText,
												),
												h(
													"td",
													{ className: "q-num q-mono" },
													inst.equity > 0
														? num(inst.equity, 2) + " " + (inst.currency || "")
														: "-",
												),
												h(
													"td",
													{
														className: cls(
															"q-num q-mono",
															toneFor(inst.day_pnl),
														),
													},
													signed(inst.day_pnl, 2),
												),
												h(
													"td",
													null,
													h(
														"span",
														{ className: "q-badge q-mono" },
														inst.trading_mode || "-",
													),
												),
												h(
													"td",
													null,
													h(
														"span",
														{ className: cls("q-badge", badge.tone) },
														badge.label,
													),
												),
												h(
													"td",
													null,
													h(
														"button",
														{
															type: "button",
															className: "q-button q-button-sm",
															onClick: function () {
																setScope(inst.slug);
															},
														},
														"Inspect",
													),
												),
											);
										}),
									),
								),
							)
						: h(Empty, null, "No MT5 instances reported yet."),
				);
				overviewGrid = h(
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
										type: "button",
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("strategies");
										},
									},
									"Strategies",
								),
							},
							h(GateSummary, {
								gate: gate.data,
								loading: gate.loading,
								error: gate.error,
								stale: gate.stale,
							}),
						),
						h(
							Card,
							{
								title: "Active instrument slots",
								sub: "One live workspace and persistent paper shadows per canonical instrument.",
								actions: h(
									"button",
									{
										type: "button",
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("strategies");
										},
									},
									"Strategies",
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
													h("th", { className: "q-num" }, "Trades"),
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
								: h(EmptyState, {
										source: slots,
										loadingText: "Loading instrument slots...",
										errorText: "Instrument slots unavailable (refresh failed).",
										emptyText:
											"No paper or live slots yet. The optimizer seeds canonical drafts automatically.",
									}),
						),
					),
					h(
						"div",
						{ className: "q-stack" },
						h(
							Card,
							{
								title: "RSI research",
								sub: "Pull-based Recursive Self Improvement orchestration.",
								actions: h(
									"button",
									{
										type: "button",
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("ai");
										},
									},
									"Open AI & RSI",
								),
							},
							h(Kv, {
								items: [
									["Status", pendingStatus],
									["RSI cycles", cyclesCount],
									[
										"Latest outcome",
										cyc.length ? String(cyc[0].outcome || "-") : "-",
									],
									[
										"Latest instrument",
										cyc.length ? String(cyc[0].instrument || "-") : "-",
									],
									[
										"Pending reason",
										pendingData.reason ||
											(pendingData.trigger_reasons &&
												pendingData.trigger_reasons[0]) ||
											"-",
									],
								],
							}),
						),
						h(
							Card,
							{
								title: "Risk profile",
								sub: settings.data
									? String(s.profile || "custom")
									: "Settings unavailable",
								actions: h(
									"button",
									{
										type: "button",
										className: "q-button q-button-sm",
										onClick: function () {
											props.onNavigate("accounts");
										},
									},
									"Edit guardrails",
								),
							},
							h(Kv, {
								items: [
									["Max risk / trade", pct(s.max_risk_pct, 2)],
									["Daily DD ceiling", pct(s.daily_dd_pct, 2)],
									["Weekly DD ceiling", pct(s.weekly_dd_pct, 2)],
									["Kill switch DD", pct(s.kill_dd_pct, 2)],
									[
										"Max positions",
										s.max_positions !== undefined && s.max_positions !== null
											? String(s.max_positions)
											: "-",
									],
									[
										"Gate target",
										s.gate_target_trades !== undefined &&
										s.gate_target_trades !== null
											? String(s.gate_target_trades) + " trades"
											: "-",
									],
									[
										"Gate thresholds",
										settings.data
											? "E >= " +
												withUnit(num(s.gate_min_expectancy_r, 4), "R") +
												", PF >= " +
												num(s.gate_min_profit_factor, 2) +
												", DD <= " +
												withUnit(num(s.gate_max_drawdown_r, 2), "R")
											: "-",
									],
								],
							}),
						),
					),
				);
			} else if (selectedInst) {
				healthState = health.states[selectedInst.slug] || null;
				acctBadge = accountHealthBadge(selectedInst);
				statusText = instanceStatusText(selectedInst);
				cState = instanceContainerState(selectedInst);
				detailKpis = h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Account equity",
						value:
							selectedInst.equity > 0
								? num(selectedInst.equity, 2) +
									" " +
									(selectedInst.currency || "")
								: "-",
						sub: "Peak " + num(selectedInst.peak_equity, 2),
						tone: toneFor(selectedInst.day_pnl),
					}),
					h(Kpi, {
						label: "Balance",
						value:
							num(selectedInst.balance, 2) +
							" " +
							(selectedInst.currency || ""),
						sub: "Day start " + num(selectedInst.day_start_equity, 2),
					}),
					h(Kpi, {
						label: "Day P&L",
						value: signed(selectedInst.day_pnl, 2),
						sub: "Today UTC",
						tone: toneFor(selectedInst.day_pnl),
					}),
					h(Kpi, {
						label: "Free margin",
						value:
							num(selectedInst.margin_free, 2) +
							" " +
							(selectedInst.currency || ""),
						sub: selectedInst.leverage
							? "Leverage 1:" + selectedInst.leverage
							: "Leverage -",
					}),
					h(Kpi, {
						label: "Open positions",
						value: num(selectedInst.open_positions || 0, 0),
						sub:
							selectedInst.max_risk_pct !== undefined &&
							selectedInst.max_risk_pct !== null
								? "Risk cap " + num(selectedInst.max_risk_pct, 2) + "%"
								: "Risk cap global",
					}),
					h(Kpi, {
						label: "Mode & status",
						value: selectedInst.trading_mode || "-",
						sub: statusText + " · Container " + String(cState).toUpperCase(),
					}),
				);
				detailCard = h(
					Card,
					{
						title: selectedInst.name || selectedInst.slug,
						sub:
							"MT5 account " +
							selectedInst.slug +
							" · Container " +
							selectedInst.container_name +
							(selectedInst.broker_server
								? " · " + selectedInst.broker_server
								: ""),
						actions: h(
							"div",
							{ className: "q-row-tight" },
							h(
								"span",
								{ className: cls("q-badge", acctBadge.tone) },
								acctBadge.label,
							),
							statusText !== acctBadge.label
								? h(
										"span",
										{
											className: cls(
												"q-badge",
												instanceStatusTone(selectedInst),
											),
										},
										statusText,
									)
								: null,
							h(
								"button",
								{
									type: "button",
									className: "q-button q-button-sm q-button-primary",
									disabled: healthState && healthState.loading,
									onClick: function () {
										health.run(
											selectedInst,
											selectedInst.trading_mode || "NORMAL",
										);
									},
								},
								healthState && healthState.loading
									? "Checking..."
									: "Check Health (Dry Run)",
							),
							h(
								"button",
								{
									type: "button",
									className: "q-button q-button-sm",
									onClick: function () {
										props.onNavigate("accounts");
									},
								},
								"Manage Accounts",
							),
							mt5PortalURL
								? h(
										"a",
										{
											className: "q-button q-button-sm",
											href:
												mt5PortalURL +
												"/?instance=" +
												encodeURIComponent(selectedInst.slug),
											target: "_blank",
											rel: "noopener noreferrer",
										},
										"Open desktop",
									)
								: null,
						),
					},
					h(Kv, {
						items: [
							[
								"Broker account",
								selectedInst.broker_login
									? String(selectedInst.broker_login) +
										"@" +
										(selectedInst.broker_server || "-")
									: "Not logged in",
							],
							["Broker server", selectedInst.broker_server || "-"],
							[
								"Container",
								(selectedInst.container_name || "-") +
									" · " +
									String(cState).toUpperCase(),
							],
							["Trading mode", selectedInst.trading_mode || "-"],
							["Status", statusText],
							["Halt reason", selectedInst.halt_reason || "-"],
							["Last error", selectedInst.last_error || "-"],
							[
								"Broker timezone",
								offsetLabel(selectedInst.tz_offset_seconds) +
									(selectedInst.tz_dst_zone
										? " · " + selectedInst.tz_dst_zone
										: ""),
							],
							[
								"Last sync",
								selectedInst.last_sync_at
									? age(selectedInst.last_sync_at)
									: "Never synced",
							],
							[
								"Risk caps",
								"risk " +
									(selectedInst.max_risk_pct !== undefined &&
									selectedInst.max_risk_pct !== null
										? num(selectedInst.max_risk_pct, 2) + "%"
										: "global") +
									" · daily " +
									(selectedInst.daily_dd_pct !== undefined &&
									selectedInst.daily_dd_pct !== null
										? num(selectedInst.daily_dd_pct, 2) + "%"
										: "global") +
									" · kill " +
									(selectedInst.kill_dd_pct !== undefined &&
									selectedInst.kill_dd_pct !== null
										? num(selectedInst.kill_dd_pct, 2) + "%"
										: "global"),
							],
							["Primary instance", selectedInst.is_primary ? "YES" : "NO"],
						],
					}),
					selectedInst.halt_reason || selectedInst.last_error
						? h(
								"div",
								{ className: "q-small q-neg q-wrap" },
								"Halt/Error: " +
									(selectedInst.halt_reason || selectedInst.last_error),
							)
						: null,
					healthState ? h("div", { className: "q-divider" }) : null,
					h(HealthResultPanel, {
						state: healthState,
						inst: selectedInst,
						onRun: function (target, runMode) {
							health.run(target, runMode);
						},
					}),
				);
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [
						["MT5 instances", mt5Res],
						["State", state],
						["Settings", settings],
						["Slots", slots],
						["RSI cycles", cycles],
						["RSI pending", pending],
						["R-Gate", gate],
					],
				}),
				selector,
				validScope === "all"
					? h(
							"div",
							{ className: "q-stack" },
							overallKpis,
							breakdown,
							overviewGrid,
						)
					: h("div", { className: "q-stack" }, detailKpis, detailCard),
			);
		}

		function TradingView(props) {
			var positions = useJson("/positions", props.rev);
			var trades = useJson("/trades", props.rev);
			var summary = useJson("/summary", props.rev);
			var equity = useJson("/equity-curve", props.rev);
			var slots = useJson("/slots", props.rev);
			var deals = useJson("/deals?days=7", props.rev, 15000);
			var reconciliation = useJson("/reconciliation", props.rev, 15000);
			var mt5ExecRes = useJson("/mt5/executions?limit=50", props.rev, 15000);
			var pos = (positions.data && positions.data.positions) || [];
			var tradeList = (trades.data && trades.data.trades) || [];
			var sm = summary.data || {};
			var eqPoints = (equity.data && equity.data.points) || [];
			var slotList = (slots.data && slots.data.slots) || [];
			var dealList = (deals.data && deals.data.deals) || [];
			var recon = reconciliation.data || {};
			var mt5Execs = (mt5ExecRes.data && mt5ExecRes.data.executions) || [];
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
			var liveRs = tradeList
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
			var hasSlotOrTradeData = slots.data !== null || trades.data !== null;
			var chartEmpty = hasSlotOrTradeData
				? slots.error || trades.error
					? "R distribution unavailable (refresh failed)."
					: "No R samples yet."
				: slots.error || trades.error
					? "R distribution unavailable (refresh failed)."
					: "Loading R distribution...";
			var lastEquity =
				eqPoints.length > 0 ? eqPoints[eqPoints.length - 1].equity : null;
			var missingAtBroker = Array.isArray(recon.missing_at_broker)
				? recon.missing_at_broker
				: [];
			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [
						["Positions", positions],
						["Trades", trades],
						["Summary", summary],
						["Equity curve", equity],
						["Slots", slots],
						["Deals", deals],
						["Reconciliation", reconciliation],
						["MT5 executions", mt5ExecRes],
					],
				}),
				h(
					"div",
					{ className: "q-kpi-grid" },
					h(Kpi, {
						label: "Open positions",
						value: positions.data ? num(pos.length, 0) : "-",
						sub: "Broker synchronized",
					}),
					h(Kpi, {
						label: "Closed trades",
						value: summary.data ? num(sm.trades, 0) : "-",
						sub: "Live ledger",
					}),
					h(Kpi, {
						label: "Win rate",
						value: summary.data ? pct(sm.win_rate, 1) : "-",
					}),
					h(Kpi, {
						label: "Expectancy",
						value: summary.data
							? withUnit(signed(sm.expectancy_r, 4), "R")
							: "-",
						tone: toneFor(sm.expectancy_r),
					}),
					h(Kpi, {
						label: "Net PnL",
						value: summary.data ? signed(sm.net_pnl, 2) : "-",
						tone: toneFor(sm.net_pnl),
					}),
					h(Kpi, {
						label: "Live equity",
						value: lastEquity !== null ? num(lastEquity, 2) : "-",
						sub: "Closed-trade curve",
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
						equity.data
							? h(LineChart, {
									values: eqPoints.map(function (p) {
										return p.equity;
									}),
									label: "live equity",
								})
							: h(EmptyState, {
									source: equity,
									loadingText: "Loading equity curve...",
									errorText: "Equity curve unavailable (refresh failed).",
									emptyText: "No live equity points yet.",
								}),
					),
					h(
						Card,
						{
							title: "Cumulative R curve",
							sub: "R samples from active slots or live trades when slots are empty.",
						},
						hasSlotOrTradeData
							? h(LineChart, {
									values: cumulative,
									label: "cumulative R",
									empty:
										slots.error || trades.error
											? "Cumulative R unavailable (refresh failed)."
											: "No R samples yet.",
								})
							: h(EmptyState, {
									source: slots.error ? slots : trades,
									loadingText: "Loading cumulative R curve...",
									errorText: "Cumulative R unavailable (refresh failed).",
									emptyText: "No R samples yet.",
								}),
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
						h(Histogram, { values: chartRs, empty: chartEmpty }),
					),
					h(
						Card,
						{
							title: "Per-slot performance",
							sub: "Historical paper is excluded here; review replay tests in Strategies.",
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
							: h(EmptyState, {
									source: slots,
									loadingText: "Loading slot performance...",
									errorText:
										"Per-slot performance unavailable (refresh failed).",
									emptyText: "No active slots yet.",
								}),
					),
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
												h("td", { className: "q-mono" }, String(p.ticket)),
												h(
													"td",
													{ className: "q-mono" },
													String(p.symbol || "-"),
												),
												h("td", null, positionSide(p)),
												h("td", { className: "q-num" }, num(p.volume, 3)),
												h("td", { className: "q-num" }, num(p.price_open, 5)),
												h("td", { className: "q-num" }, num(p.sl, 5)),
												h("td", { className: "q-num" }, num(p.tp, 5)),
												h(
													"td",
													{
														className: cls("q-num", toneFor(positionPnl(p))),
													},
													signed(positionPnl(p), 2),
												),
											);
										}),
									),
								),
							)
						: h(EmptyState, {
								source: positions,
								loadingText: "Loading broker positions...",
								errorText: "Broker positions unavailable (refresh failed).",
								emptyText: "No open positions.",
							}),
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
												h(
													"td",
													{ className: "q-mono" },
													String(t.symbol || "-"),
												),
												h("td", null, String(t.side || "-")),
												h(
													"td",
													{ className: "q-num q-mono" },
													num(t.open_price, 5) + " -> " + num(t.close_price, 5),
												),
												h(
													"td",
													{
														className: cls(
															"q-num q-mono",
															toneFor(t.r_multiple),
														),
													},
													signed(t.r_multiple, 3),
												),
												h(
													"td",
													{
														className: cls("q-num q-mono", toneFor(t.pnl)),
													},
													signed(t.pnl, 2),
												),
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
						: h(EmptyState, {
								source: trades,
								loadingText: "Loading closed trades...",
								errorText: "Closed trades unavailable (refresh failed).",
								emptyText: "No closed live trades yet.",
							}),
				),
				h(
					"div",
					{ className: "q-grid-2" },
					h(
						Card,
						{
							title: "Broker deals & fills",
							sub: deals.data
								? "Broker deal history for the last " +
									String(deals.data.days || 7) +
									" days."
								: "Broker deal history and fill audit.",
						},
						dealList.length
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
												h("th", null, "Time UTC"),
												h("th", null, "Ticket"),
												h("th", null, "Order"),
												h("th", null, "Symbol"),
												h("th", null, "Side"),
												h("th", null, "Entry"),
												h("th", { className: "q-num" }, "Volume"),
												h("th", { className: "q-num" }, "Price"),
												h("th", { className: "q-num" }, "Profit"),
											),
										),
										h(
											"tbody",
											null,
											dealList.slice(0, 100).map(function (d, idx) {
												var side =
													d.type === 0 || d.type === "0"
														? "BUY"
														: d.type === 1 || d.type === "1"
															? "SELL"
															: String(d.type || "-");
												var entry =
													d.entry === 0 || d.entry === "0"
														? "IN"
														: d.entry === 1 || d.entry === "1"
															? "OUT"
															: String(d.entry || "-");
												return h(
													"tr",
													{ key: String(d.ticket || idx) + "-" + idx },
													h("td", null, dealTimeLabel(d.time)),
													h(
														"td",
														{ className: "q-mono" },
														String(d.ticket || "-"),
													),
													h(
														"td",
														{ className: "q-mono" },
														String(d.order || "-"),
													),
													h(
														"td",
														{ className: "q-mono" },
														String(d.symbol || "-"),
													),
													h("td", null, side),
													h("td", null, entry),
													h(
														"td",
														{ className: "q-num q-mono" },
														num(d.volume, 3),
													),
													h(
														"td",
														{ className: "q-num q-mono" },
														num(d.price, 5),
													),
													h(
														"td",
														{
															className: cls("q-num q-mono", toneFor(d.profit)),
														},
														signed(d.profit, 2),
													),
												);
											}),
										),
									),
								)
							: h(EmptyState, {
									source: deals,
									loadingText: "Loading broker deals...",
									errorText: "Broker deals unavailable (refresh failed).",
									emptyText: "No broker deals in the selected window.",
								}),
					),
					h(
						Card,
						{
							title: "Reconciliation",
							sub: "Recorded fills matched against broker deal history for the last 7 days.",
						},
						reconciliation.data
							? h(
									"div",
									{ className: "q-stack" },
									h(
										"div",
										{ className: "q-kpi-grid q-kpi-grid-compact" },
										h(Kpi, {
											label: "Recorded fills",
											value: num(recon.fills, 0),
										}),
										h(Kpi, {
											label: "Broker deals",
											value: num(recon.broker_deals, 0),
										}),
										h(Kpi, {
											label: "Matched",
											value: num(recon.matched, 0),
											tone:
												recon.fills !== undefined &&
												recon.matched === recon.fills &&
												missingAtBroker.length === 0
													? "q-pos"
													: "q-warn",
										}),
										h(Kpi, {
											label: "Net profit",
											value: signed(recon.net_profit, 2),
											tone: toneFor(recon.net_profit),
										}),
									),
									missingAtBroker.length
										? h(
												"div",
												{ className: "q-small q-neg q-wrap" },
												"Missing at broker: " + missingAtBroker.join(", "),
											)
										: h(
												"div",
												{ className: "q-small q-muted" },
												"All recorded fills matched broker deals.",
											),
								)
							: h(EmptyState, {
									source: reconciliation,
									loadingText: "Loading reconciliation report...",
									errorText: "Reconciliation unavailable (refresh failed).",
									emptyText: "No reconciliation report yet.",
								}),
					),
				),
				h(
					Card,
					{
						title: "MT5 fan-out executions",
						sub: "Secondary MT5 account executions mirrored from primary live trades.",
					},
					mt5Execs.length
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
											h("th", null, "Instance"),
											h("th", null, "Symbol"),
											h("th", null, "Side"),
											h("th", { className: "q-num" }, "Lot"),
											h("th", null, "Ticket"),
											h("th", null, "State"),
											h("th", { className: "q-num" }, "Profit"),
											h("th", null, "Detail"),
										),
									),
									h(
										"tbody",
										null,
										mt5Execs.map(function (ex) {
											var exTone =
												ex.state === "open" || ex.state === "closed"
													? "q-badge-pos"
													: ex.state === "skipped"
														? "q-badge-warn"
														: "q-badge-neg";
											return h(
												"tr",
												{ key: ex.id },
												h(
													"td",
													null,
													ex.instance_name || ex.instance_slug || "-",
												),
												h("td", { className: "q-mono" }, ex.symbol || "-"),
												h(
													"td",
													{ className: "q-mono" },
													String(ex.side || "").toUpperCase(),
												),
												h(
													"td",
													{ className: "q-num q-mono" },
													ex.volume > 0 ? num(ex.volume, 2) : "-",
												),
												h("td", { className: "q-mono" }, ex.ticket || "-"),
												h(
													"td",
													null,
													h(
														"span",
														{ className: cls("q-badge", exTone) },
														String(ex.state || "").toUpperCase(),
													),
												),
												h(
													"td",
													{
														className: cls("q-num q-mono", toneFor(ex.profit)),
													},
													ex.profit === null || ex.profit === undefined
														? "-"
														: signed(ex.profit, 2),
												),
												h(
													"td",
													{ className: "q-small q-wrap" },
													ex.error_message || "-",
												),
											);
										}),
									),
								),
							)
						: h(EmptyState, {
								source: mt5ExecRes,
								loadingText: "Loading MT5 fan-out executions...",
								errorText:
									"MT5 fan-out executions unavailable (refresh failed).",
								emptyText: "No fan-out executions recorded yet.",
							}),
				),
			);
		}

		function WorkspacesView(props) {
			var workspaces = useJson("/workspace-list", props.rev);
			var replay = useJson("/replay-tests", props.rev);
			var symbols = useJson("/canonical-symbols", props.rev);
			var settings = useJson("/settings", props.rev);
			var pendingState = usePending();
			var pending = pendingState.pending;
			var [selectedId, setSelectedId] = React.useState(0);
			var [showCreate, setShowCreate] = React.useState(false);
			var [windowEdit, setWindowEdit] = React.useState(null);
			var list = (workspaces.data && workspaces.data.workspaces) || [];
			var selectedInList =
				selectedId > 0 &&
				list.some(function (ws) {
					return ws.id === selectedId;
				});
			var effectiveSelectedId = selectedInList ? selectedId : 0;
			var gatePath = effectiveSelectedId
				? "/gate?workspace_id=" + effectiveSelectedId
				: "/gate";
			var gate = useJson(gatePath, props.rev);
			var tests = (replay.data && replay.data.replay_tests) || [];
			var byWorkspace = {};
			tests.forEach(function (t) {
				if (!byWorkspace[t.workspace_id]) byWorkspace[t.workspace_id] = t;
			});
			var symbolMap = {};
			((symbols.data && symbols.data.symbols) || []).forEach(function (s) {
				symbolMap[s.canonical] = s;
			});
			React.useEffect(
				function () {
					if (workspaces.data && selectedId > 0 && !selectedInList) {
						setSelectedId(0);
					}
				},
				[workspaces.data, selectedId, selectedInList],
			);
			React.useEffect(
				function () {
					if (
						workspaces.data &&
						windowEdit &&
						!list.some(function (ws) {
							return ws.id === windowEdit.id;
						})
					) {
						setWindowEdit(null);
					}
				},
				[workspaces.data, windowEdit],
			);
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
			var [draftDirty, setDraftDirty] = React.useState(false);
			React.useEffect(
				function () {
					if (settings.data && !draftDirty) {
						setDraft(function (prev) {
							return Object.assign({}, prev, {
								dd: String(settings.data.daily_dd_pct || 3),
							});
						});
					}
				},
				[settings.data, draftDirty],
			);

			function updateDraft(key, value) {
				setDraftDirty(true);
				setDraft(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}

			function createDraft() {
				var params;
				var symbolInfo;
				var body;
				try {
					params = draft.params.trim() ? JSON.parse(draft.params) : {};
				} catch (err) {
					props.notify("Params must be valid JSON: " + String(err), "error");
					return;
				}
				symbolInfo = symbolMap[draft.instrument] || {};
				body = {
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
				if (!pendingState.start("create")) return;
				post("/workspaces", body)
					.then(function (res) {
						pendingState.finish();
						props.notify(
							"Draft #" + res.id + " created; historical replay is running.",
							"ok",
						);
						setShowCreate(false);
						setDraft(defaultDraft);
						setDraftDirty(false);
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify("Create failed: " + errorMessage(err), "error");
					});
			}

			function runAction(key, fn, options) {
				var opts = options || {};
				if (!pendingState.start(key)) return;
				fn()
					.then(function (res) {
						pendingState.finish();
						props.notify(
							opts.success ||
								(opts.label ? opts.label + " complete." : "Action complete."),
							"ok",
						);
						if (opts.onSuccess) opts.onSuccess(res);
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify(
							(opts.failure ||
								(opts.label ? opts.label + " failed" : "Action failed")) +
								": " +
								errorMessage(err),
							"error",
						);
					});
			}

			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [
						["Workspaces", workspaces],
						["Replay tests", replay],
						["Canonical symbols", symbols],
						["Settings", settings],
					],
				}),
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-row-tight" },
						h(
							"span",
							{ className: "q-badge" },
							workspaces.data
								? list.length + " workspaces"
								: workspaces.error
									? "workspaces unavailable"
									: "loading workspaces...",
						),
						h(StaleBadge, { stale: workspaces.stale }),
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
										disabled: pending !== "",
									},
									pending === "create" ? "Creating..." : "Create draft",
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
																		withUnit(
																			signed(
																				test.metrics &&
																					test.metrics.expectancy_r,
																				3,
																			),
																			"R",
																		),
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
																		disabled: pending !== "",
																		onClick: function () {
																			if (
																				!confirmAction(
																					"Activate workspace #" +
																						ws.id +
																						" as the single live workspace? The account must be flat (no open positions or pending intents). Activation will be refused if not flat and never closes positions automatically.",
																				)
																			)
																				return;
																			runAction(
																				"activate-" + ws.id,
																				function () {
																					return post(
																						"/workspaces/" +
																							ws.id +
																							"/activate",
																						{},
																					);
																				},
																				{
																					label: "Activate",
																					success:
																						"Workspace #" +
																						ws.id +
																						" is now live.",
																					failure:
																						"Activation refused (positions were not closed)",
																				},
																			);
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
																disabled: pending !== "",
																onClick: function () {
																	runAction(
																		"clone-" + ws.id,
																		function () {
																			return post(
																				"/workspaces/" + ws.id + "/clone",
																				{},
																			);
																		},
																		{
																			label: "Clone",
																			success:
																				"Workspace #" + ws.id + " cloned.",
																		},
																	);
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
																		disabled: pending !== "",
																		onClick: function () {
																			if (
																				!confirmAction(
																					"Delete workspace #" +
																						ws.id +
																						" (" +
																						(ws.name || "unnamed") +
																						")? This cannot be undone.",
																				)
																			)
																				return;
																			runAction(
																				"delete-" + ws.id,
																				function () {
																					return del("/workspaces/" + ws.id);
																				},
																				{
																					label: "Delete",
																					success:
																						"Workspace #" + ws.id + " deleted.",
																					onSuccess: function () {
																						if (selectedId === ws.id)
																							setSelectedId(0);
																						if (
																							windowEdit &&
																							windowEdit.id === ws.id
																						)
																							setWindowEdit(null);
																					},
																				},
																			);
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
						: h(EmptyState, {
								source: workspaces,
								loadingText: "Loading workspaces...",
								errorText: "Workspaces unavailable (refresh failed).",
								emptyText:
									"No workspaces yet. The optimizer creates canonical drafts after bars finish backfilling.",
							}),
				),
				effectiveSelectedId
					? h(
							Card,
							{
								title: "Gate detail: workspace #" + effectiveSelectedId,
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
							h(GateSummary, {
								gate: gate.data,
								loading: gate.loading,
								error: gate.error,
								stale: gate.stale,
							}),
						)
					: h(
							Card,
							{
								title: "Live gate",
								sub: "Select a workspace above to inspect another slot.",
							},
							h(GateSummary, {
								gate: gate.data,
								loading: gate.loading,
								error: gate.error,
								stale: gate.stale,
							}),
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
											disabled: pending === "window-" + windowEdit.id,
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
											disabled: pending === "window-" + windowEdit.id,
											onClick: function () {
												if (
													!confirmAction(
														"Save UTC session window " +
															windowEdit.start +
															" to " +
															windowEdit.end +
															" for workspace #" +
															windowEdit.id +
															"? This changes the live trading schedule.",
													)
												)
													return;
												runAction(
													"window-" + windowEdit.id,
													function () {
														return post(
															"/workspaces/" + windowEdit.id + "/trade-window",
															{
																session_start_utc: windowEdit.start,
																session_end_utc: windowEdit.end,
															},
														);
													},
													{
														label: "Trade window update",
														success: "Trade window updated.",
														onSuccess: function () {
															setWindowEdit(null);
														},
													},
												);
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
			var n = finiteNumber(seconds);
			if (n === null) return "-";
			var sign = n < 0 ? "-" : "+";
			var abs = Math.abs(n);
			var hours = Math.floor(abs / 3600);
			var mins = Math.round((abs % 3600) / 60);
			return (
				"UTC" + sign + hours + (mins ? ":" + String(mins).padStart(2, "0") : "")
			);
		}

		function brokerFormFrom(settings) {
			var s = settings || {};
			return {
				trading_mode: s.trading_mode || "NORMAL",
				tz_offset_hours: String(Number(s.tz_offset_seconds || 0) / 3600),
				tz_dst_zone: s.tz_dst_zone || "",
			};
		}

		function detectedOffsetPatch(broker, form) {
			var detected = broker ? broker.detected_offset_seconds : null;
			var settings = (broker && broker.settings) || {};
			var current = form || {};
			var detectedNum = finiteNumber(detected);
			var effectiveNum = finiteNumber(
				broker ? broker.effective_offset_seconds : null,
			);
			var baseNum = finiteNumber(settings.tz_offset_seconds);
			var serverZone = String(settings.tz_dst_zone || "").trim();
			var formZone = String(current.tz_dst_zone || "").trim();
			var dstShift = 0;
			if (detected === null || detected === undefined)
				return { error: "No fresh broker clock detected yet." };
			if (detectedNum === null)
				return { error: "Detected broker offset is invalid." };
			if (effectiveNum !== null && detectedNum === effectiveNum) {
				if (serverZone && baseNum !== null) {
					dstShift = effectiveNum - baseNum;
					if (dstShift < 0) dstShift = 0;
					return {
						tz_offset_hours: String((detectedNum - dstShift) / 3600),
						tz_dst_zone: serverZone,
						message:
							"Detected offset " +
							offsetLabel(detectedNum) +
							" matches effective offset; kept standard " +
							offsetLabel(detectedNum - dstShift) +
							" with DST zone " +
							serverZone +
							".",
					};
				}
				if (formZone) {
					return {
						unchanged: true,
						message:
							"Detected offset matches effective offset while a DST zone is set; left offset and zone unchanged to avoid double-counting DST.",
					};
				}
				return {
					tz_offset_hours: String(detectedNum / 3600),
					tz_dst_zone: "",
					message:
						"Detected offset " +
						offsetLabel(detectedNum) +
						" applied as fixed offset.",
				};
			}
			return {
				tz_offset_hours: String(detectedNum / 3600),
				tz_dst_zone: "",
				message:
					"Detected offset " +
					offsetLabel(detectedNum) +
					" applied as fixed offset (DST zone cleared).",
			};
		}

		function BrokerWarnings(props) {
			var warnings = props.warnings || [];
			var hasError = warnings.some(function (w) {
				return w.severity === "error";
			});
			var tone = props.stale
				? "q-badge-warn"
				: warnings.length
					? hasError
						? "q-badge-neg"
						: "q-badge-warn"
					: "q-badge-pos";
			return h(
				"div",
				{ className: "q-broker-health" },
				h(
					"span",
					{ className: cls("q-badge", tone) },
					props.stale
						? "BROKER HEALTH UNKNOWN"
						: warnings.length
							? warnings.length +
								" BROKER WARNING" +
								(warnings.length > 1 ? "S" : "")
							: "BROKER HEALTHY",
				),
				warnings.length
					? h(
							"div",
							{ className: "q-warning-list" },
							warnings.map(function (w, idx) {
								return h(
									"div",
									{
										key: (w.code || "warning") + "-" + idx,
										className: cls(
											"q-small q-wrap",
											w.severity === "error" ? "q-neg" : "q-warn",
										),
									},
									String(w.severity || "warning").toUpperCase() +
										": " +
										String(w.message || w.code || ""),
								);
							}),
						)
					: null,
			);
		}

		function MT5InstancesPanel(props) {
			var listRes = useJson("/mt5/instances", props.rev, 15000);
			var pendingState = usePending();
			var pending = pendingState.pending;
			var health = useHealthCheck(props.notify);
			var slugState = React.useState("");
			var slug = slugState[0];
			var setSlug = slugState[1];
			var nameState = React.useState("");
			var displayName = nameState[0];
			var setDisplayName = nameState[1];
			var modeState = React.useState(props.defaultMode || "HERETIC");
			var mode = modeState[0];
			var setMode = modeState[1];
			var modeTouchedRef = React.useRef(false);
			var riskState = React.useState("");
			var maxRisk = riskState[0];
			var setMaxRisk = riskState[1];
			var data = listRes.data || {};
			var instances = Array.isArray(data.instances) ? data.instances : [];
			var maxInstances = data.max_instances || 5;
			var portalURL = data.portal_url || "";
			React.useEffect(
				function () {
					if (!modeTouchedRef.current && props.defaultMode) {
						setMode(props.defaultMode);
					}
				},
				[props.defaultMode],
			);
			function createInstance() {
				var cleanSlug = String(slug || "")
					.trim()
					.toLowerCase();
				var riskVal;
				var payload;
				if (!/^[a-z0-9][a-z0-9-]{1,23}$/.test(cleanSlug)) {
					props.notify(
						"Slug must be 2-24 lowercase letters, digits, or hyphens.",
						"error",
					);
					return;
				}
				payload = {
					slug: cleanSlug,
					name: String(displayName || "").trim() || cleanSlug.toUpperCase(),
					trading_mode: mode,
				};
				if (String(maxRisk || "").trim() !== "") {
					riskVal = Number(maxRisk);
					if (!isFinite(riskVal) || riskVal <= 0 || riskVal > 10) {
						props.notify("Max risk % must be between 0 and 10.", "error");
						return;
					}
					payload.max_risk_pct = riskVal;
				}
				if (!pendingState.start("mt5-create")) return;
				post("/mt5/instances", payload)
					.then(function () {
						setSlug("");
						setDisplayName("");
						setMaxRisk("");
						props.notify(
							"Created MT5 container '" +
								cleanSlug +
								"'. Open the MT5 terminal portal to log in to your broker.",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify(
							"Create MT5 instance failed: " + errorMessage(err),
							"error",
						);
					})
					.finally(pendingState.finish);
			}
			function toggleEnabled(inst) {
				if (inst.is_primary) return;
				if (!pendingState.start("mt5-toggle-" + inst.slug)) return;
				patch("/mt5/instances/" + encodeURIComponent(inst.slug), {
					enabled: !inst.enabled,
				})
					.then(function () {
						props.notify(
							inst.name +
								(inst.enabled
									? " paused from trade fan-out."
									: " enabled for trade fan-out."),
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Update failed: " + errorMessage(err), "error");
					})
					.finally(pendingState.finish);
			}
			function resumeInstance(inst) {
				if (inst.is_primary) return;
				if (!pendingState.start("mt5-resume-" + inst.slug)) return;
				patch("/mt5/instances/" + encodeURIComponent(inst.slug), {
					halted: false,
				})
					.then(function () {
						props.notify("Resumed " + inst.name + ".", "ok");
						props.reload();
					})
					.catch(function (err) {
						props.notify("Resume failed: " + errorMessage(err), "error");
					})
					.finally(pendingState.finish);
			}
			function restartInstance(inst) {
				if (
					!window.confirm(
						"Restart MT5 Docker container for '" + inst.name + "'?",
					)
				) {
					return;
				}
				if (!pendingState.start("mt5-restart-" + inst.slug)) return;
				post("/mt5/instances/" + encodeURIComponent(inst.slug) + "/restart", {})
					.then(function () {
						props.notify(
							"Restarted MT5 container for " + inst.name + ".",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						props.notify("Restart failed: " + errorMessage(err), "error");
					})
					.finally(pendingState.finish);
			}
			function deleteInstance(inst, force) {
				if (inst.is_primary) return;
				var promptText = force
					? "Instance '" +
						inst.name +
						"' has open tracked positions. Force-delete the Docker container AND its persistent MT5 volume permanently?"
					: "Permanently delete MT5 instance '" +
						inst.name +
						"'? This destroys Docker container '" +
						inst.container_name +
						"' and its config volume forever.";
				if (!window.confirm(promptText)) return;
				if (!pendingState.start("mt5-delete-" + inst.slug)) return;
				del(
					"/mt5/instances/" +
						encodeURIComponent(inst.slug) +
						(force ? "?force=true" : ""),
				)
					.then(function () {
						props.notify(
							"Permanently deleted MT5 instance '" + inst.name + "'.",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						var msg = errorMessage(err);
						if (!force && msg.toLowerCase().indexOf("open position") >= 0) {
							pendingState.finish();
							deleteInstance(inst, true);
							return;
						}
						props.notify("Delete failed: " + msg, "error");
					})
					.finally(pendingState.finish);
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(
					Card,
					{
						title:
							"MT5 Accounts & Containers (" +
							instances.length +
							" / " +
							maxInstances +
							")",
						sub: "Fan-out execution mirrors live orders across every enabled MT5 instance with independent lot sizing per account. The primary MT5 instance is mandatory and cannot be deleted.",
						actions: portalURL
							? h(
									"a",
									{
										className: "q-button q-button-sm",
										href: portalURL,
										target: "_blank",
										rel: "noopener noreferrer",
									},
									"Open MT5 selector portal",
								)
							: null,
					},
					h(DataErrors, { sources: [["MT5 instances", listRes]] }),
					instances.length
						? h(
								"div",
								{ className: "q-mt5-grid" },
								instances.map(function (inst) {
									var cState = instanceContainerState(inst);
									var cTone =
										cState === "healthy" || cState === "running"
											? "q-badge-pos"
											: "q-badge-warn";
									var badge = accountHealthBadge(inst);
									var acctText = inst.broker_login
										? inst.broker_login + "@" + (inst.broker_server || "-")
										: "Not logged in";
									var healthState = health.states[inst.slug] || null;
									return h(
										"div",
										{ key: inst.slug, className: "q-mt5-card" },
										h(
											"div",
											{ className: "q-mt5-head" },
											h(
												"div",
												{ className: "q-mt5-title" },
												h(
													"div",
													{ className: "q-strong" },
													inst.name || inst.slug,
												),
												h(
													"div",
													{ className: "q-small q-muted q-mono" },
													inst.slug,
													inst.is_primary
														? h(
																"span",
																{
																	className:
																		"q-badge q-badge-live q-inline-badge",
																},
																"PRIMARY",
															)
														: null,
												),
											),
											h(
												"div",
												{ className: "q-row-tight" },
												h(
													"span",
													{ className: cls("q-badge", cTone) },
													String(cState).toUpperCase(),
												),
												badge.label !== String(cState).toUpperCase()
													? h(
															"span",
															{ className: cls("q-badge", badge.tone) },
															badge.label,
														)
													: null,
											),
										),
										h(
											"div",
											{ className: "q-mt5-meta" },
											h(
												"div",
												{ className: "q-small q-mono q-wrap" },
												acctText,
											),
											h(
												"span",
												{ className: "q-badge q-mono" },
												inst.trading_mode || "-",
											),
										),
										h(
											"div",
											{ className: "q-mt5-stats" },
											h(
												"div",
												null,
												h("div", { className: "q-small q-muted" }, "Equity"),
												h(
													"div",
													{ className: "q-strong q-mono" },
													inst.equity > 0
														? num(inst.equity, 2) + " " + (inst.currency || "")
														: "-",
												),
											),
											h(
												"div",
												null,
												h("div", { className: "q-small q-muted" }, "Balance"),
												h("div", { className: "q-mono" }, num(inst.balance, 2)),
											),
											h(
												"div",
												null,
												h("div", { className: "q-small q-muted" }, "Day P&L"),
												h(
													"div",
													{
														className: cls("q-mono", toneFor(inst.day_pnl)),
													},
													signed(inst.day_pnl, 2),
												),
											),
											h(
												"div",
												null,
												h("div", { className: "q-small q-muted" }, "Open"),
												h(
													"div",
													{ className: "q-mono" },
													num(inst.open_positions || 0, 0),
												),
											),
										),
										inst.halt_reason || inst.last_error
											? h(
													"div",
													{ className: "q-small q-neg q-wrap" },
													inst.halt_reason || inst.last_error,
												)
											: null,
										h(
											"div",
											{ className: "q-row-tight q-mt5-actions" },
											h(
												"button",
												{
													type: "button",
													className: "q-button q-button-sm q-button-primary",
													disabled: healthState && healthState.loading,
													onClick: function () {
														health.run(inst, inst.trading_mode || "NORMAL");
													},
												},
												healthState && healthState.loading
													? "Checking..."
													: "Check Health",
											),
											portalURL
												? h(
														"a",
														{
															className: "q-button q-button-sm",
															href:
																portalURL +
																"/?instance=" +
																encodeURIComponent(inst.slug),
															target: "_blank",
															rel: "noopener noreferrer",
														},
														"Desktop",
													)
												: null,
											!inst.is_primary
												? h(
														"button",
														{
															type: "button",
															className: "q-button q-button-sm",
															disabled: pending !== "",
															onClick: function () {
																toggleEnabled(inst);
															},
														},
														inst.enabled ? "Pause" : "Enable",
													)
												: null,
											!inst.is_primary && inst.halted
												? h(
														"button",
														{
															type: "button",
															className: "q-button q-button-sm",
															disabled: pending !== "",
															onClick: function () {
																resumeInstance(inst);
															},
														},
														"Resume",
													)
												: null,
											h(
												"button",
												{
													type: "button",
													className: "q-button q-button-sm q-button-ghost",
													disabled: pending !== "",
													onClick: function () {
														restartInstance(inst);
													},
												},
												pending === "mt5-restart-" + inst.slug
													? "Restarting..."
													: "Restart",
											),
											inst.is_primary
												? h(
														"span",
														{ className: "q-small q-muted" },
														"Protected",
													)
												: h(
														"button",
														{
															type: "button",
															className: "q-button q-button-sm q-button-danger",
															disabled: pending !== "",
															onClick: function () {
																deleteInstance(inst, false);
															},
														},
														pending === "mt5-delete-" + inst.slug
															? "Deleting..."
															: "Delete",
													),
										),
										h(HealthResultPanel, {
											state: healthState,
											inst: inst,
											onRun: function (target, runMode) {
												health.run(target, runMode);
											},
										}),
									);
								}),
							)
						: h(EmptyState, {
								source: listRes,
								loadingText: "Loading MT5 containers...",
								errorText: "MT5 instances unavailable (refresh failed).",
								emptyText: "No MT5 containers registered yet.",
							}),
					h("div", { className: "q-divider" }),
					h(
						"div",
						{ className: "q-stack" },
						h("div", { className: "q-strong" }, "Add MT5 instance"),
						h(
							"div",
							{ className: "q-form-grid" },
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Instance slug"),
								h("input", {
									className: "q-input",
									type: "text",
									placeholder: "ftmo-100k",
									value: slug,
									onChange: function (e) {
										setSlug(e.target.value);
									},
								}),
							),
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Display name"),
								h("input", {
									className: "q-input",
									type: "text",
									placeholder: "FTMO 100k",
									value: displayName,
									onChange: function (e) {
										setDisplayName(e.target.value);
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
										value: mode,
										onChange: function (e) {
											modeTouchedRef.current = true;
											setMode(e.target.value);
										},
									},
									h("option", { value: "HERETIC" }, "HERETIC (GUI manual)"),
									h("option", { value: "NORMAL" }, "NORMAL (API)"),
								),
							),
							h(
								"label",
								{ className: "q-field" },
								h("span", null, "Max risk % override (optional)"),
								h("input", {
									className: "q-input",
									type: "number",
									step: "0.1",
									min: "0.05",
									max: "10",
									placeholder: "Inherit global",
									value: maxRisk,
									onChange: function (e) {
										setMaxRisk(e.target.value);
									},
								}),
							),
						),
						h(
							"div",
							{ className: "q-row-tight" },
							h(
								"button",
								{
									type: "button",
									className: "q-button q-button-primary",
									disabled: pending !== "" || instances.length >= maxInstances,
									onClick: createInstance,
								},
								pending === "mt5-create"
									? "Creating container..."
									: "Create MT5 instance",
							),
							h(
								"span",
								{ className: "q-small q-muted" },
								"Spins up a dedicated MT5 Docker container + persistent volume immediately.",
							),
						),
					),
				),
			);
		}

		function BrokerView(props) {
			var polledBroker = useJson(
				props.broker ? "" : "/broker",
				props.rev,
				30000,
			);
			var broker = props.broker || polledBroker;
			var pendingState = usePending();
			var pending = pendingState.pending;
			var b = broker.data || {};
			var settings = b.settings || {};
			var warnings = b.warnings || [];
			var [form, setForm] = React.useState(null);
			var [formDirty, setFormDirty] = React.useState(false);
			var dirtyRef = React.useRef(false);
			var editVersionRef = React.useRef(0);
			React.useEffect(
				function () {
					var s = (broker.data && broker.data.settings) || null;
					if (!s) return;
					setForm(function (prev) {
						if (prev && dirtyRef.current) return prev;
						return brokerFormFrom(s);
					});
				},
				[broker.data],
			);
			if (!broker.data) {
				return h(
					"div",
					{ className: "q-stack" },
					h(DataErrors, { sources: [["Broker", broker]] }),
					h(EmptyState, {
						source: broker,
						loadingText: "Loading broker settings...",
						errorText: "Broker settings unavailable (refresh failed).",
					}),
				);
			}
			if (!form) {
				if (!broker.data.settings)
					return h(
						"div",
						{ className: "q-stack" },
						h(Empty, null, "Broker settings missing from response."),
					);
				return h(Empty, null, "Loading broker settings...");
			}
			function setField(key, value) {
				dirtyRef.current = true;
				editVersionRef.current += 1;
				setFormDirty(true);
				setForm(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}
			function save() {
				var hours;
				var startVersion;
				if (!form) return;
				hours = Number(form.tz_offset_hours);
				if (form.tz_offset_hours === "" || !isFinite(hours)) {
					props.notify("Timezone offset must be a number of hours.", "error");
					return;
				}
				if (
					!confirmAction(
						"Save broker settings (" +
							String(form.trading_mode || "") +
							", standard offset " +
							String(form.tz_offset_hours) +
							"h, DST zone " +
							(String(form.tz_dst_zone || "").trim() || "none") +
							")? This changes timestamp conversion and execution settings immediately.",
					)
				)
					return;
				if (!pendingState.start("broker-save")) return;
				startVersion = editVersionRef.current;
				post("/broker/settings", {
					trading_mode: form.trading_mode,
					tz_offset_seconds: Math.round(hours * 3600),
					tz_dst_zone: String(form.tz_dst_zone || "").trim(),
				})
					.then(function (res) {
						pendingState.finish();
						if (editVersionRef.current === startVersion) {
							dirtyRef.current = false;
							setFormDirty(false);
							if (res && res.settings) setForm(brokerFormFrom(res.settings));
						}
						props.notify("Broker settings saved.", "ok");
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify(
							"Broker settings save failed: " + errorMessage(err),
							"error",
						);
					});
			}
			function useDetected() {
				var patch = detectedOffsetPatch(b, form);
				if (patch.error) {
					props.notify(patch.error, "error");
					return;
				}
				if (patch.unchanged) {
					props.notify(patch.message, "");
					return;
				}
				dirtyRef.current = true;
				editVersionRef.current += 1;
				setFormDirty(true);
				setForm(function (prev) {
					return Object.assign({}, prev, {
						tz_offset_hours: patch.tz_offset_hours,
						tz_dst_zone: patch.tz_dst_zone,
					});
				});
				props.notify(patch.message, "");
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, { sources: [["Broker", broker]] }),
				h(BrokerWarnings, { warnings: warnings, stale: broker.stale }),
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
							"Time zone settings convert broker bar, tick and deal timestamps to UTC. Use the broker standard offset plus an IANA DST zone when the server observes daylight saving.",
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
										className: "q-select",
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
								{
									className: "q-button q-button-primary",
									disabled: pending !== "",
									onClick: save,
								},
								pending === "broker-save"
									? "Saving..."
									: "Save broker settings",
							),
							h(
								"button",
								{
									className: "q-button",
									disabled: pending !== "",
									onClick: useDetected,
								},
								"Use detected offset",
							),
							h(
								"button",
								{
									className: "q-button q-button-ghost",
									disabled: pending !== "",
									onClick: props.reload,
								},
								"Re-probe broker",
							),
							h(StaleBadge, { stale: broker.stale }),
							formDirty
								? h("span", { className: "q-muted q-small" }, "Unsaved changes")
								: null,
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
			var pendingState = usePending();
			var pending = pendingState.pending;
			var list = (symbols.data && symbols.data.symbols) || [];
			var [edits, setEdits] = React.useState({});
			function saveOverride(canonicalName) {
				var value = String(edits[canonicalName] || "").trim();
				if (!value) {
					props.notify("Enter a broker symbol or use Restore auto.", "error");
					return;
				}
				if (
					!confirmAction(
						"Save manual broker symbol " +
							value +
							" for canonical " +
							canonicalName +
							"? This overrides auto-detection.",
					)
				)
					return;
				if (!pendingState.start("symbol-" + canonicalName)) return;
				post("/canonical-symbols/" + canonicalName, { broker_symbol: value })
					.then(function () {
						pendingState.finish();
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
						pendingState.finish();
						props.notify(
							"Symbol override failed: " + errorMessage(err),
							"error",
						);
					});
			}
			function restoreAuto(canonicalName) {
				if (
					!confirmAction(
						"Restore auto broker symbol mapping for canonical " +
							canonicalName +
							"?",
					)
				)
					return;
				if (!pendingState.start("symbol-" + canonicalName)) return;
				post("/canonical-symbols/" + canonicalName, { broker_symbol: "" })
					.then(function (res) {
						pendingState.finish();
						var unresolved =
							res && Array.isArray(res.unresolved) ? res.unresolved : [];
						if (unresolved.length) {
							props.notify(
								"Auto-detection restored with unresolved symbols: " +
									unresolved.join(", "),
								"error",
							);
						} else {
							props.notify(
								"Auto-detection restored for " + canonicalName + ".",
								"ok",
							);
						}
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify("Restore auto failed: " + errorMessage(err), "error");
					});
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [["Canonical symbols", symbols]],
				}),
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
					h(StaleBadge, { stale: symbols.stale }),
					h(
						"button",
						{
							className: "q-button q-button-primary",
							disabled: pending !== "",
							onClick: function () {
								if (!pendingState.start("symbol-refresh")) return;
								props.notify("Refreshing canonical symbol map...", "");
								post("/canonical-symbols/refresh", {})
									.then(function (res) {
										pendingState.finish();
										var unresolved =
											res && Array.isArray(res.unresolved)
												? res.unresolved
												: [];
										if (unresolved.length) {
											props.notify(
												"Canonical map refreshed with unresolved symbols: " +
													unresolved.join(", "),
												"error",
											);
										} else {
											props.notify("Canonical map refreshed.", "ok");
										}
										props.reload();
									})
									.catch(function (err) {
										pendingState.finish();
										props.notify(
											"Refresh failed: " + errorMessage(err),
											"error",
										);
									});
							},
						},
						pending === "symbol-refresh" ? "Refreshing..." : "Refresh from MT5",
					),
				),
				symbols.data
					? h(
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
											? h(
													"span",
													{ className: "q-badge q-badge-warn" },
													"manual",
												)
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
											[
												"Digits",
												info.digits !== undefined && info.digits !== null
													? String(info.digits)
													: "-",
											],
											["Volume min", num(info.volume_min, 3)],
											["Volume step", num(info.volume_step, 3)],
											["Updated", shortTime(info.updated_at)],
											[
												"Source",
												info.resolved
													? info.manual
														? "manual override"
														: "auto-detected"
													: "-",
											],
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
												disabled: pending !== "",
												onClick: function () {
													saveOverride(canonicalName);
												},
											},
											pending === "symbol-" + canonicalName
												? "Saving..."
												: "Save override",
										),
										info.manual
											? h(
													"button",
													{
														className: "q-button q-button-ghost q-button-sm",
														disabled: pending !== "",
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
						)
					: h(EmptyState, {
							source: symbols,
							loadingText: "Loading canonical symbol registry...",
							errorText:
								"Canonical symbol registry unavailable (refresh failed).",
						}),
			);
		}

		function positionSide(position) {
			var side;
			var type;
			var upper;
			if (!position) return "-";
			side = position.side;
			type = position.type;
			if (side !== undefined && side !== null && side !== "")
				return String(side);
			if (type === 0 || type === "0") return "BUY";
			if (type === 1 || type === "1") return "SELL";
			if (typeof type === "string") {
				upper = type.toUpperCase();
				if (upper === "BUY" || upper === "SELL") return upper;
			}
			return "-";
		}

		function positionPnl(position) {
			if (!position) return null;
			if (position.profit !== undefined && position.profit !== null)
				return position.profit;
			if (position.pnl !== undefined && position.pnl !== null)
				return position.pnl;
			return null;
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
				h(DataErrors, {
					sources: [
						["Replay tests", replay],
						["Paper tracks", paper],
						["Replay cursors", cursors],
					],
				}),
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
						: h(EmptyState, {
								source: replay,
								loadingText: "Loading replay tests...",
								errorText: "Replay tests unavailable (refresh failed).",
								emptyText: "No replay tests yet.",
							}),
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
						: h(EmptyState, {
								source: paper,
								loadingText: "Loading paper tracks...",
								errorText: "Paper tracks unavailable (refresh failed).",
								emptyText: "No value-adding paper tracks yet.",
							}),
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
						: h(EmptyState, {
								source: cursors,
								loadingText: "Loading replay cursors...",
								errorText: "Replay cursors unavailable (refresh failed).",
								emptyText: "No replay cursors yet.",
							}),
				),
			);
		}

		function StrategiesView(props) {
			return h(
				"div",
				{ className: "q-stack" },
				h(WorkspacesView, props),
				h(ReplayView, props),
			);
		}
		function SamplingLadder(props) {
			var ladder = props.ladder;
			if (!ladder) {
				return h(
					"div",
					{ className: "q-small q-muted" },
					"Sampling ladder unavailable until the live workspace has samples.",
				);
			}
			var milestones = Array.isArray(ladder.milestones)
				? ladder.milestones
				: [15, 35, 75, 120, 160, 200];
			var currentN = finiteNumber(ladder.current_n);
			var targetN = finiteNumber(ladder.target_n);
			if (currentN === null) currentN = 0;
			if (targetN === null || targetN <= 0) targetN = 200;
			return h(
				"div",
				{ className: "q-ladder" },
				h(
					"div",
					{ className: "q-row" },
					h(
						"div",
						{ className: "q-row-tight" },
						h("span", { className: "q-strong" }, "Sampling ladder"),
						h(
							"span",
							{ className: "q-badge q-mono" },
							num(currentN, 0) + " / " + num(targetN, 0),
						),
						h(
							"span",
							{
								className: cls(
									"q-badge",
									ladder.meets_expectations ? "q-badge-pos" : "q-badge-warn",
								),
							},
							ladder.meets_expectations
								? "MEETS EXPECTATIONS"
								: String(ladder.phase || "collecting").toUpperCase(),
						),
					),
					h(
						"span",
						{ className: "q-small q-muted" },
						"Next milestone " +
							(ladder.next_milestone !== undefined &&
							ladder.next_milestone !== null
								? String(ladder.next_milestone)
								: "-"),
					),
				),
				h(Progress, {
					value: currentN,
					target: targetN,
					pass: !!ladder.meets_expectations,
				}),
				h(
					"div",
					{ className: "q-ladder-milestones", "aria-hidden": "true" },
					milestones.map(function (m) {
						var value = Number(m);
						var reached = currentN >= value;
						var isNext = Number(ladder.next_milestone) === value;
						return h(
							"span",
							{
								key: String(m),
								className: cls(
									"q-ladder-step",
									reached ? "is-reached" : "",
									isNext ? "is-next" : "",
								),
							},
							String(m),
						);
					}),
				),
				h(Kv, {
					items: [
						["Phase", ladder.phase || "-"],
						[
							"Realized WR",
							pct(ladder.realized_wr, 1) +
								" / target " +
								pct(ladder.target_wr, 1) +
								" / BE " +
								pct(ladder.breakeven_wr, 1),
						],
						[
							"Realized RR",
							num(ladder.realized_rr, 2) +
								" / target " +
								num(ladder.target_rr, 2),
						],
						[
							"Expectancy upper 95",
							withUnit(num(ladder.expectancy_upper_95, 3), "R"),
						],
						["WR upper 95", pct(ladder.wr_upper_95, 1)],
						["Last-50 upper 95", withUnit(num(ladder.last50_upper_95, 3), "R")],
					],
				}),
			);
		}

		function AILabView(props) {
			var pending = useJson("/rsi-pending?min_sample=15", props.rev, 10000);
			var cycles = useJson("/cycles", props.rev, 15000);
			var knowledge = useJson("/knowledge", props.rev, 30000);
			var proposalsRes = useJson("/proposals", props.rev, 15000);
			var postmortemsRes = useJson("/postmortems?limit=15", props.rev, 30000);
			var macroBtc = useJson("/macro-bias?instrument=BTCUSD", props.rev, 30000);
			var macroNdx = useJson("/macro-bias?instrument=USTEC", props.rev, 30000);
			var macroXau = useJson("/macro-bias?instrument=XAUUSD", props.rev, 30000);
			var pendingState = usePending();
			var pendingKey = pendingState.pending;
			var p = pending.data || {};
			var cyc = (cycles.data && cycles.data.cycles) || [];
			var cards = (knowledge.data && knowledge.data.cards) || [];
			var proposalList =
				(proposalsRes.data && proposalsRes.data.proposals) || [];
			var postmortems =
				(postmortemsRes.data && postmortemsRes.data.postmortems) || [];
			var macroRows = [
				["BTCUSD", macroBtc],
				["USTEC", macroNdx],
				["XAUUSD", macroXau],
			];
			var ladder = p.sampling_ladder || null;
			var pendingStatus =
				pending.data !== null && pending.data !== undefined
					? p.pending
						? "PENDING"
						: p.reason || "collecting"
					: pending.error
						? "UNAVAILABLE"
						: "loading...";
			var triggerReasons = Array.isArray(p.trigger_reasons)
				? p.trigger_reasons
				: [];
			var warningReasons = Array.isArray(p.warning_reasons)
				? p.warning_reasons
				: [];
			var pmCounts = p.postmortem_counts || {};
			var pmCountKeys = Object.keys(pmCounts);
			function decideProposal(proposal, action) {
				var label = action === "promote" ? "Promote" : "Reject";
				var prompt =
					action === "promote"
						? "Promote proposal #" +
							proposal.id +
							" to a new draft workspace? Drafts are never live."
						: "Reject proposal #" +
							proposal.id +
							" permanently? This cannot be undone.";
				if (!confirmAction(prompt)) return;
				if (!pendingState.start("proposal-" + proposal.id + "-" + action))
					return;
				post("/proposals/" + proposal.id + "/" + action, {})
					.then(function () {
						pendingState.finish();
						props.notify(
							label + " complete for proposal #" + proposal.id + ".",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify(label + " failed: " + errorMessage(err), "error");
					});
			}
			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [
						["RSI pending", pending],
						["RSI cycles", cycles],
						["Knowledge cards", knowledge],
						["Proposals", proposalsRes],
						["Postmortems", postmortemsRes],
						["Macro bias BTCUSD", macroBtc],
						["Macro bias USTEC", macroNdx],
						["Macro bias XAUUSD", macroXau],
					],
				}),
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
								title: "RSI trigger & sampling ladder",
								sub: "Pull-based orchestrator. Dedicated job model deepseek-v4.1-flash / effort max; global chat model untouched.",
							},
							h(
								"div",
								{ className: "q-row-tight" },
								h(
									"span",
									{
										className: cls(
											"q-badge",
											p.pending
												? "q-badge-warn"
												: p.warning
													? "q-badge-warn"
													: "q-badge-pos",
										),
									},
									pendingStatus,
								),
								p.warning
									? h("span", { className: "q-badge q-badge-warn" }, "WARNING")
									: null,
								triggerReasons.length
									? h(
											"span",
											{ className: "q-badge q-badge-neg" },
											triggerReasons.length + " trigger(s)",
										)
									: null,
							),
							h(Kv, {
								items: [
									["Reason", pending.data ? p.reason || "-" : "-"],
									[
										"Workspace",
										pending.data
											? p.workspace_id || p.live_workspace_id || "-"
											: "-",
									],
									["Slot status", pending.data ? p.slot_status || "-" : "-"],
									[
										"Instrument",
										p.instrument ||
											(p.workspace && p.workspace.instrument) ||
											"-",
									],
									[
										"Timeframe",
										p.timeframe ||
											(p.workspace && p.workspace.timeframe) ||
											"-",
									],
									[
										"Trials so far",
										p.trials_so_far !== undefined && p.trials_so_far !== null
											? String(p.trials_so_far)
											: "-",
									],
									[
										"Last failed replay",
										p.failed_replay_test_id
											? "#" + p.failed_replay_test_id
											: "-",
									],
									[
										"Trigger reasons",
										triggerReasons.length ? triggerReasons.join("; ") : "-",
									],
									[
										"Warning reasons",
										warningReasons.length ? warningReasons.join("; ") : "-",
									],
									[
										"Postmortem counts",
										pmCountKeys.length
											? pmCountKeys
													.map(function (key) {
														return key + ": " + pmCounts[key];
													})
													.join(" · ")
											: "-",
									],
								],
							}),
							ladder ? h("div", { className: "q-divider" }) : null,
							h(SamplingLadder, { ladder: ladder }),
							p.metrics
								? h(
										"div",
										{ className: "q-small q-muted q-wrap q-mono" },
										"E=" +
											withUnit(signed(p.metrics.expectancy_r, 3), "R") +
											" · PF=" +
											num(p.metrics.profit_factor, 2) +
											" · N=" +
											num(p.metrics.n, 0) +
											" · DD=" +
											pct(p.metrics.max_drawdown_pct, 1),
									)
								: null,
						),
						h(
							Card,
							{
								title: "RSI cycles history",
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
															c.sample_size !== undefined &&
																c.sample_size !== null
																? String(c.sample_size)
																: "-",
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
																	style: { maxHeight: "90px", margin: 0 },
																},
																textOf(c.evidence),
															),
														),
													);
												}),
											),
										),
									)
								: h(EmptyState, {
										source: cycles,
										loadingText: "Loading RSI cycles...",
										errorText: "RSI cycles unavailable (refresh failed).",
										emptyText: "No RSI cycles recorded yet.",
									}),
						),
					),
					h(
						"div",
						{ className: "q-stack" },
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
								: h(EmptyState, {
										source: knowledge,
										loadingText: "Loading knowledge cards...",
										errorText: "Knowledge cards unavailable (refresh failed).",
										emptyText: "No knowledge cards yet.",
									}),
						),
						h(
							Card,
							{
								title: "Macro bias",
								sub: "Latest directional bias snapshot per canonical instrument.",
							},
							h(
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
											h("th", null, "Instrument"),
											h("th", { className: "q-num" }, "Bias"),
											h("th", null, "Regime"),
											h("th", null, "VSI"),
											h("th", { className: "q-num" }, "Confidence"),
											h("th", null, "Valid until"),
										),
									),
									h(
										"tbody",
										null,
										macroRows.map(function (pair) {
											var instrument = pair[0];
											var res = pair[1];
											var d = res.data || {};
											var stale = d.stale;
											return h(
												"tr",
												{ key: instrument },
												h("td", { className: "q-strong q-mono" }, instrument),
												h(
													"td",
													{
														className: cls(
															"q-num q-mono",
															toneFor(d.directional_bias),
														),
													},
													res.data
														? signed(d.directional_bias, 3) +
																(stale ? " (stale)" : "")
														: res.error
															? "unavailable"
															: "-",
												),
												h("td", null, res.data ? orDash(d.regime) : "-"),
												h("td", null, res.data ? orDash(d.vsi_regime) : "-"),
												h(
													"td",
													{ className: "q-num" },
													res.data && finiteNumber(d.confidence) !== null
														? pct(Number(d.confidence) * 100, 0)
														: "-",
												),
												h(
													"td",
													{ className: "q-small" },
													res.data ? shortTime(d.valid_until) : "-",
												),
											);
										}),
									),
								),
							),
							h(
								"div",
								{ className: "q-small q-muted q-wrap" },
								macroRows
									.map(function (pair) {
										var d = pair[1].data || {};
										return d.rationale ? pair[0] + ": " + d.rationale : "";
									})
									.filter(Boolean)
									.join(" · ") || "No macro rationale recorded yet.",
							),
						),
					),
				),
				h(
					Card,
					{
						title: "Proposals",
						sub: "Quarantined drafts promoted only after deterministic gate checks.",
					},
					proposalList.length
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
											h("th", null, "Workspace"),
											h("th", null, "Status"),
											h("th", null, "Created"),
											h("th", null, "Metrics"),
											h("th", null, "Config"),
											h("th", null, "Actions"),
										),
									),
									h(
										"tbody",
										null,
										proposalList.map(function (proposal) {
											var m = proposal.metrics || {};
											return h(
												"tr",
												{ key: proposal.id },
												h("td", null, "#" + proposal.id),
												h("td", null, "#" + proposal.workspace_id),
												h(
													"td",
													null,
													h(
														"span",
														{ className: "q-badge q-badge-warn" },
														String(proposal.status || "-"),
													),
												),
												h("td", null, shortTime(proposal.created_at)),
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
													h(
														"pre",
														{
															className: "q-pre",
															style: { maxHeight: "80px", margin: 0 },
														},
														textOf(proposal.config),
													),
												),
												h(
													"td",
													null,
													String(proposal.status) === "quarantined"
														? h(
																"div",
																{ className: "q-row-tight" },
																h(
																	"button",
																	{
																		type: "button",
																		className:
																			"q-button q-button-sm q-button-primary",
																		disabled: pendingKey !== "",
																		onClick: function () {
																			decideProposal(proposal, "promote");
																		},
																	},
																	"Promote",
																),
																h(
																	"button",
																	{
																		type: "button",
																		className:
																			"q-button q-button-sm q-button-danger",
																		disabled: pendingKey !== "",
																		onClick: function () {
																			decideProposal(proposal, "reject");
																		},
																	},
																	"Reject",
																),
															)
														: "-",
												),
											);
										}),
									),
								),
							)
						: h(EmptyState, {
								source: proposalsRes,
								loadingText: "Loading proposals...",
								errorText: "Proposals unavailable (refresh failed).",
								emptyText: "No quarantined proposals.",
							}),
				),
				h(
					Card,
					{
						title: "Postmortems",
						sub: "Recent trade diagnostics and rewrite flags from the live ledger.",
					},
					postmortems.length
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
											h("th", null, "Category"),
											h("th", { className: "q-num" }, "P&L(R)"),
											h("th", null, "Rewrite allowed"),
											h("th", null, "Workspace"),
											h("th", null, "Created"),
											h("th", null, "Evidence"),
										),
									),
									h(
										"tbody",
										null,
										postmortems.map(function (pm, idx) {
											return h(
												"tr",
												{ key: String(pm.ticket || idx) + "-" + idx },
												h(
													"td",
													{ className: "q-mono" },
													String(pm.ticket || "-"),
												),
												h("td", null, String(pm.category || "-")),
												h(
													"td",
													{
														className: cls("q-num q-mono", toneFor(pm.pnl_r)),
													},
													signed(pm.pnl_r, 3),
												),
												h("td", null, pm.rewrite_allowed ? "YES" : "NO"),
												h(
													"td",
													null,
													pm.workspace_id ? "#" + pm.workspace_id : "-",
												),
												h("td", null, shortTime(pm.created_at)),
												h(
													"td",
													null,
													h(
														"pre",
														{
															className: "q-pre",
															style: { maxHeight: "70px", margin: 0 },
														},
														textOf(pm.evidence),
													),
												),
											);
										}),
									),
								),
							)
						: h(EmptyState, {
								source: postmortemsRes,
								loadingText: "Loading postmortems...",
								errorText: "Postmortems unavailable (refresh failed).",
								emptyText: "No postmortems recorded yet.",
							}),
				),
			);
		}

		function guardrailFormFrom(data) {
			var s = data || {};
			return {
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
			};
		}

		function whatsappFormFrom(data) {
			var w = data || {};
			return {
				chat_id: w.chat_id || "",
				lead_seconds:
					w.lead_seconds !== undefined && w.lead_seconds !== null
						? String(w.lead_seconds)
						: "0",
			};
		}

		function ControlsView(props) {
			var settings = useJson("/settings", props.rev);
			var whatsapp = useJson("/copilot/whatsapp", props.rev, 30000);
			var pendingState = usePending();
			var pending = pendingState.pending;
			var s = settings.data || {};
			var presets = s.presets || [];
			var wa = whatsapp.data || {};
			var [form, setForm] = React.useState(null);
			var [formDirty, setFormDirty] = React.useState(false);
			var dirtyRef = React.useRef(false);
			var editVersionRef = React.useRef(0);
			var [waForm, setWaForm] = React.useState(null);
			var waDirtyRef = React.useRef(false);
			var waEditVersionRef = React.useRef(0);
			React.useEffect(
				function () {
					if (!settings.data) return;
					setForm(function (prev) {
						if (prev && dirtyRef.current) return prev;
						return guardrailFormFrom(settings.data);
					});
				},
				[settings.data],
			);
			React.useEffect(
				function () {
					if (!whatsapp.data) return;
					setWaForm(function (prev) {
						if (prev && waDirtyRef.current) return prev;
						return whatsappFormFrom(whatsapp.data);
					});
				},
				[whatsapp.data],
			);
			if (!form) {
				return h(
					"div",
					{ className: "q-stack" },
					h(DataErrors, {
						sources: [
							["Settings", settings],
							["WhatsApp", whatsapp],
						],
					}),
					h(
						Empty,
						null,
						settings.error
							? "Guardrails unavailable (refresh failed)."
							: "Loading guardrails...",
					),
				);
			}

			function setField(key, value) {
				dirtyRef.current = true;
				editVersionRef.current += 1;
				setFormDirty(true);
				setForm(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}

			function choosePreset(name) {
				var preset = presets.find(function (p) {
					return p.profile === name;
				});
				dirtyRef.current = true;
				editVersionRef.current += 1;
				setFormDirty(true);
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
				var payload;
				var startVersion;
				if (
					(form.execution_mode === "assist" ||
						form.execution_mode === "full") &&
					!(settings.data && settings.data.whatsapp_verified)
				) {
					props.notify(
						"Verify the Hermes WhatsApp connection in the Modes & WhatsApp section before enabling Assist or Full mode.",
						"error",
					);
					return;
				}
				if (
					!confirmAction(
						"Save guardrail changes? This applies immediately to live risk limits, execution mode (" +
							orDash(form.execution_mode) +
							"), and gate thresholds.",
					)
				)
					return;
				payload = {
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
				if (!pendingState.start("guardrails-save")) return;
				startVersion = editVersionRef.current;
				post("/settings/guardrails", payload)
					.then(function (res) {
						pendingState.finish();
						if (editVersionRef.current === startVersion) {
							dirtyRef.current = false;
							setFormDirty(false);
							if (res && res.profile) setForm(guardrailFormFrom(res));
						}
						props.notify("Guardrails saved.", "ok");
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify(
							"Guardrail save failed: " + errorMessage(err),
							"error",
						);
					});
			}

			function setWaField(key, value) {
				waDirtyRef.current = true;
				waEditVersionRef.current += 1;
				setWaForm(function (prev) {
					return Object.assign({}, prev, { [key]: value });
				});
			}

			function saveWhatsApp() {
				var chatId;
				var lead;
				var payload;
				if (!waForm) return;
				chatId = String(waForm.chat_id || "").trim();
				lead = Number(waForm.lead_seconds);
				if (!isFinite(lead) || lead < 0 || lead > 600) {
					props.notify(
						"Lead seconds must be a number between 0 and 600.",
						"error",
					);
					return;
				}
				if (
					whatsapp.data &&
					chatId === String(wa.chat_id || "").trim() &&
					Math.round(lead) === Number(wa.lead_seconds)
				) {
					props.notify("WhatsApp settings unchanged.", "");
					return;
				}
				if (
					!confirmAction(
						"Save WhatsApp target? Changing the target revokes verification and resets Assist/Full modes to auto.",
					)
				)
					return;
				if (!pendingState.start("whatsapp-save")) return;
				var saveVersion = waEditVersionRef.current;
				payload = { chat_id: chatId, lead_seconds: Math.round(lead) };
				post("/copilot/whatsapp", payload)
					.then(function (res) {
						pendingState.finish();
						if (waEditVersionRef.current === saveVersion) {
							waDirtyRef.current = false;
							if (res && res.chat_id !== undefined)
								setWaForm(whatsappFormFrom(res));
						}
						props.notify(
							waEditVersionRef.current === saveVersion
								? "WhatsApp target saved."
								: "WhatsApp target saved (newer edits kept).",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify("WhatsApp save failed: " + errorMessage(err), "error");
					});
			}

			function testWhatsApp() {
				if (
					!confirmAction(
						"Send a WhatsApp verification test through Hermes? Delivery confirms the connection and unlocks Assist/Full modes; it may take a moment.",
					)
				)
					return;
				if (!pendingState.start("whatsapp-test")) return;
				post("/copilot/whatsapp/test", {})
					.then(function (res) {
						pendingState.finish();
						props.notify(
							(res && res.message) || "WhatsApp verification passed.",
							"ok",
						);
						props.reload();
					})
					.catch(function (err) {
						pendingState.finish();
						props.notify("WhatsApp test failed: " + errorMessage(err), "error");
						props.reload();
					});
			}

			return h(
				"div",
				{ className: "q-stack" },
				h(DataErrors, {
					sources: [
						["Settings", settings],
						["WhatsApp", whatsapp],
					],
				}),
				h(
					"div",
					{ className: "q-stack" },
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
										disabled: pending !== "",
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
								h(
									"option",
									{
										value: "assist",
										disabled: !(settings.data && s.whatsapp_verified),
									},
									"assist",
								),
								h(
									"option",
									{
										value: "full",
										disabled: !(settings.data && s.whatsapp_verified),
									},
									"full",
								),
							),
							h(
								"span",
								{ className: "q-small q-muted" },
								settings.data && s.whatsapp_verified
									? "Verified WhatsApp connection: Assist and Full are unlocked."
									: "Assist and Full require a verified WhatsApp connection (see Modes & WhatsApp below).",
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
						h(StaleBadge, { stale: settings.stale }),
						formDirty
							? h("span", { className: "q-muted q-small" }, "Unsaved changes")
							: null,
						h(
							"button",
							{
								className: "q-button q-button-primary",
								disabled: pending !== "",
								onClick: saveGuardrails,
							},
							pending === "guardrails-save" ? "Saving..." : "Save guardrails",
						),
					),
				),
				h(
					Card,
					{
						title: "Modes & WhatsApp verification",
						sub: "Assist and Full execution modes require a verified Hermes WhatsApp connection.",
					},
					h(
						"div",
						{ className: "q-stack" },
						h(Kv, {
							items: [
								[
									"WhatsApp connection",
									whatsapp.data
										? wa.verified
											? "VERIFIED"
											: "NOT VERIFIED"
										: settings.data
											? s.whatsapp_verified
												? "VERIFIED"
												: "NOT VERIFIED"
											: "UNKNOWN",
								],
								["Chat ID", whatsapp.data ? orDash(wa.chat_id) : "-"],
								[
									"Lead seconds",
									whatsapp.data &&
									wa.lead_seconds !== undefined &&
									wa.lead_seconds !== null
										? String(wa.lead_seconds)
										: "-",
								],
								["Driver", whatsapp.data ? orDash(wa.driver) : "-"],
								[
									"Verified at",
									whatsapp.data ? shortTime(wa.verified_at) : "-",
								],
							],
						}),
						waForm
							? h(
									"div",
									{ className: "q-form-grid" },
									h(
										"label",
										{ className: "q-field" },
										h("span", null, "WhatsApp chat ID"),
										h("input", {
											className: "q-input",
											type: "text",
											placeholder: "e.g. 441234567890",
											value: waForm.chat_id,
											onChange: function (e) {
												setWaField("chat_id", e.target.value);
											},
										}),
									),
									h(
										"label",
										{ className: "q-field" },
										h("span", null, "Notification lead seconds (0-600)"),
										h("input", {
											className: "q-input",
											type: "number",
											min: "0",
											max: "600",
											value: waForm.lead_seconds,
											onChange: function (e) {
												setWaField("lead_seconds", e.target.value);
											},
										}),
									),
								)
							: h(
									"div",
									{ className: "q-small q-muted q-wrap" },
									whatsapp.data
										? "Loading WhatsApp form..."
										: whatsapp.error
											? "WhatsApp configuration unavailable (refresh failed)."
											: "Loading WhatsApp configuration...",
								),
						h(
							"div",
							{ className: "q-row-tight" },
							h(
								"button",
								{
									className: "q-button q-button-primary",
									disabled: pending !== "" || !waForm,
									onClick: saveWhatsApp,
								},
								pending === "whatsapp-save"
									? "Saving..."
									: "Save WhatsApp target",
							),
							h(
								"button",
								{
									className: "q-button",
									disabled: pending !== "",
									onClick: testWhatsApp,
								},
								pending === "whatsapp-test"
									? "Sending test..."
									: "Send verification test",
							),
							h(StaleBadge, { stale: whatsapp.stale }),
						),
						h(
							"div",
							{ className: "q-small q-muted q-wrap" },
							"Save the target first, then send the verification test. A successful test marks WhatsApp verified and unlocks Assist and Full in the guardrails form above.",
						),
					),
				),
			);
		}

		function AccountsView(props) {
			var sharedBroker = props.broker || null;
			var polledBroker = useJson(
				sharedBroker ? "" : "/broker",
				props.rev,
				30000,
			);
			var broker = sharedBroker || polledBroker;
			var defaultMode =
				(broker.data &&
					broker.data.settings &&
					broker.data.settings.trading_mode) ||
				"HERETIC";
			return h(
				"div",
				{ className: "q-stack" },
				h(MT5InstancesPanel, {
					rev: props.rev,
					notify: props.notify,
					reload: props.reload,
					defaultMode: defaultMode,
				}),
				h(BrokerView, Object.assign({}, props, { broker: broker })),
				h(SymbolsView, props),
				h(ControlsView, props),
			);
		}

		function QuantPage() {
			var revState = React.useState(0);
			var rev = revState[0];
			var setRev = revState[1];
			var tabState = React.useState("overview");
			var tab = tabState[0];
			var setTab = tabState[1];
			var toastState = React.useState([]);
			var toasts = toastState[0];
			var setToasts = toastState[1];
			var alertState = React.useState(null);
			var alert = alertState[0];
			var setAlert = alertState[1];
			var pendingState = usePending();
			var pending = pendingState.pending;
			var toastTimersRef = React.useRef({});
			var toastSeqRef = React.useRef(0);
			var autoAlertRef = React.useRef({ sig: "", at: 0 });
			var state = useJson("/state", rev, 5000);
			var settings = useJson("/settings", rev, 10000);
			var broker = useJson("/broker", rev, 30000);
			var metrics = useJson("/metrics", rev, 15000);
			var st = state.data || {};
			var s = settings.data || {};
			var m = metrics.data || {};
			var brokerSettings = (broker.data && broker.data.settings) || {};
			var anyStale =
				state.stale || settings.stale || broker.stale || metrics.stale;
			var live = !!(st.live_workspace_id && st.live_workspace_id > 0);
			var lastBarAt = m.last_bar_at || st.last_bar_at;
			var statusItems = [
				{
					label: "Execution",
					value: state.data
						? live
							? "Live slot #" + st.live_workspace_id
							: "No live slot"
						: state.error
							? "unavailable"
							: "loading...",
					tone: state.data && live ? "q-pos" : "q-muted",
					dot: true,
				},
				{
					label: "System",
					value: state.data
						? st.halted
							? "Halted"
							: "Running"
						: state.error
							? "unavailable"
							: "loading...",
					tone: state.data ? (st.halted ? "q-neg" : "q-pos") : "q-muted",
				},
				{
					label: "Orders",
					value: settings.data
						? s.allow_live
							? "Enabled"
							: "Locked"
						: settings.error
							? "unavailable"
							: "loading...",
					tone: settings.data ? (s.allow_live ? "q-pos" : "q-warn") : "q-muted",
				},
				{
					label: "Trading mode",
					value:
						brokerSettings.trading_mode || (broker.error ? "unavailable" : "-"),
					tone: "q-muted",
					title: "Broker execution mode from control-plane settings",
				},
				{
					label: "Bar freshness",
					value: metrics.data
						? lastBarAt
							? age(lastBarAt)
							: "no bars"
						: metrics.error
							? "unavailable"
							: "loading...",
					tone: "q-muted",
					title: lastBarAt ? "Last bar UTC " + shortTime(lastBarAt) : "",
				},
				{
					label: "Database",
					value: metrics.data
						? num(m.migrations_applied, 0) + " migrations"
						: metrics.error
							? "unavailable"
							: "loading...",
					tone: "q-muted",
					title: metrics.data
						? "DB connections " + num(m.db_connections, 0)
						: "",
				},
			];
			var content = null;
			var runtimeValue = { notify: notify, raiseAlert: raiseAlert };
			React.useEffect(
				function () {
					var errs = [];
					var sig;
					var now;
					if (state.error) errs.push("State: " + errorMessage(state.error));
					if (settings.error)
						errs.push("Settings: " + errorMessage(settings.error));
					if (broker.error) errs.push("Broker: " + errorMessage(broker.error));
					if (metrics.error)
						errs.push("Metrics: " + errorMessage(metrics.error));
					if (!errs.length) return;
					sig = errs.join(" | ");
					now = Date.now();
					if (
						autoAlertRef.current.sig === sig &&
						now - autoAlertRef.current.at < 60000
					)
						return;
					autoAlertRef.current = { sig: sig, at: now };
					raiseAlert(
						"Connection issue",
						"Some control-plane feeds could not be refreshed.",
						errs.join("\n"),
						"critical",
					);
				},
				[state.error, settings.error, broker.error, metrics.error],
			);
			React.useEffect(function () {
				return function () {
					Object.keys(toastTimersRef.current).forEach(function (id) {
						clearTimeout(toastTimersRef.current[id]);
					});
					toastTimersRef.current = {};
				};
			}, []);
			function reload() {
				setRev(function (v) {
					return v + 1;
				});
			}
			function dismissToast(id) {
				if (toastTimersRef.current[id]) {
					clearTimeout(toastTimersRef.current[id]);
					delete toastTimersRef.current[id];
				}
				setToasts(function (prev) {
					return prev.filter(function (item) {
						return item.id !== id;
					});
				});
			}
			function pushToast(text, kind) {
				var id = ++toastSeqRef.current;
				var tone = kind === "ok" ? "ok" : kind === "warn" ? "warn" : "info";
				var next;
				if (!text) return;
				next = {
					id: id,
					text: String(text),
					kind: tone,
				};
				setToasts(function (prev) {
					return prev.concat([next]).slice(-4);
				});
				toastTimersRef.current[id] = setTimeout(function () {
					dismissToast(id);
				}, 4000);
			}
			function raiseAlert(title, message, details, level) {
				setAlert({
					title: title || "Something went wrong",
					message: String(message || details || ""),
					details: String(details || message || ""),
					kind: level || "error",
					timestamp:
						new Date().toISOString().replace("T", " ").slice(0, 19) + " UTC",
				});
			}
			function notify(text, kind) {
				var raw = String(text || "");
				var idx;
				var title;
				var message;
				if (!raw) return;
				if (kind === "error") {
					idx = raw.indexOf(":");
					if (idx > 0 && idx < 90) {
						title = raw.slice(0, idx);
						message = raw.slice(idx + 1).trim();
					} else {
						title = "Action failed";
						message = raw;
					}
					raiseAlert(title, message || raw, raw, "error");
					return;
				}
				pushToast(raw, kind || "info");
			}
			function toggleLive() {
				var allow;
				if (!settings.data) {
					notify(
						"Settings unavailable; cannot change live order state.",
						"error",
					);
					return;
				}
				allow = !s.allow_live;
				if (
					!confirmAction(
						allow
							? "Enable live orders? The engine may place real orders within guardrails immediately."
							: "Disable live orders? New orders will be blocked; existing positions are not closed.",
					)
				)
					return;
				if (!pendingState.start("live-toggle")) return;
				post("/settings/live", { allow: allow })
					.then(function () {
						pendingState.finish();
						notify(
							allow ? "Live execution enabled." : "Live execution disabled.",
							"ok",
						);
						reload();
					})
					.catch(function (err) {
						pendingState.finish();
						notify("Live switch failed: " + errorMessage(err), "error");
					});
			}
			function haltOrResume() {
				var halted;
				if (!state.data || state.error) {
					notify(
						"System state unavailable or stale; halt/resume requires a fresh loaded snapshot.",
						"error",
					);
					return;
				}
				halted = !!state.data.halted;
				if (
					!confirmAction(
						halted
							? "Resume the system? Trading will resume under guardrails."
							: "Emergency halt? This halts the account and closes open positions; new orders are blocked.",
					)
				)
					return;
				if (!pendingState.start("halt")) return;
				(halted
					? post("/resume", {})
					: post("/halt", { reason: "manual dashboard halt" })
				)
					.then(function () {
						pendingState.finish();
						notify(
							halted ? "System resumed." : "Emergency halt triggered.",
							halted ? "ok" : "warn",
						);
						reload();
					})
					.catch(function (err) {
						pendingState.finish();
						notify("Halt/resume failed: " + errorMessage(err), "error");
					});
			}
			function closeAll() {
				if (
					!confirmAction(
						"Close ALL open positions now? This sends market closes for every open position and cannot be undone.",
					)
				)
					return;
				if (!pendingState.start("close-all")) return;
				post("/positions/close-all", {})
					.then(function (res) {
						pendingState.finish();
						notify("Closed " + (res.closed || 0) + " open position(s).", "ok");
						reload();
					})
					.catch(function (err) {
						pendingState.finish();
						notify("Close all failed: " + errorMessage(err), "error");
					});
			}
			if (tab === "overview")
				content = h(OverviewView, {
					rev: rev,
					reload: reload,
					notify: notify,
					onNavigate: setTab,
				});
			else if (tab === "trading")
				content = h(TradingView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else if (tab === "strategies")
				content = h(StrategiesView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else if (tab === "ai")
				content = h(AILabView, {
					rev: rev,
					reload: reload,
					notify: notify,
				});
			else
				content = h(AccountsView, {
					rev: rev,
					reload: reload,
					notify: notify,
					broker: broker,
				});
			return h(
				RuntimeContext.Provider,
				{ value: runtimeValue },
				h(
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
										"Multi-account MT5 execution, R-gate governance, and autonomous RSI research.",
									),
								),
							),
							h(
								"div",
								{ className: "q-actions" },
								h(
									"button",
									{
										type: "button",
										className: cls(
											"q-button",
											s.allow_live ? "q-button-danger" : "q-button-primary",
										),
										disabled: !settings.data || pending !== "",
										onClick: toggleLive,
									},
									pending === "live-toggle"
										? s.allow_live
											? "Disabling..."
											: "Enabling..."
										: s.allow_live
											? "Disable live orders"
											: "Enable live orders",
								),
								h(
									"button",
									{
										type: "button",
										className: cls(
											"q-button",
											st.halted ? "q-button-primary" : "q-button-danger",
										),
										disabled: !state.data || !!state.error || pending !== "",
										onClick: haltOrResume,
									},
									!state.data || state.error
										? "Halt (state unavailable)"
										: pending === "halt"
											? st.halted
												? "Resuming..."
												: "Halting..."
											: st.halted
												? "Resume"
												: "Emergency halt",
								),
								h(
									"button",
									{
										type: "button",
										className: "q-button",
										disabled: pending !== "",
										onClick: closeAll,
									},
									pending === "close-all" ? "Closing..." : "Close all",
								),
								h(
									"button",
									{
										type: "button",
										className: "q-button",
										onClick: reload,
									},
									"Refresh",
								),
								h(StaleBadge, { stale: anyStale }),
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
									{
										key: item.label,
										className: "q-status-item",
										title: item.title || undefined,
									},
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
					h(AlertModal, {
						alert: alert,
						onDismiss: function () {
							setAlert(null);
						},
					}),
					h(ToastStack, { toasts: toasts, onDismiss: dismissToast }),
				),
			);
		}

		function HeaderPeek() {
			var state = useJson("/state", 0, 10000);
			var summary = useJson("/summary", 0, 15000);
			var st = state.data || {};
			var sm = summary.data || {};
			var stateOk = state.data !== null && state.data !== undefined;
			var summaryOk = summary.data !== null && summary.data !== undefined;
			var badgeClass = "q-badge";
			var badgeText = "unknown";
			if (state.error) {
				if (stateOk) {
					badgeClass += " q-badge-warn";
					badgeText = "stale";
				} else {
					badgeClass += " q-badge-neg";
					badgeText = "error";
				}
			} else if (!stateOk) {
				badgeClass += " q-badge-warn";
				badgeText = state.loading ? "loading" : "unknown";
			} else if (st.halted) {
				badgeClass += " q-badge-neg";
				badgeText = "halted";
			} else {
				badgeClass += " q-badge-pos";
				badgeText = "ok";
			}
			return h(
				"span",
				{
					className: "q-root q-header-peek",
					title: state.error
						? "Quant status error: " + errorMessage(state.error)
						: "Quant account equity and today's PnL",
				},
				h(
					"span",
					{ className: "q-peek-main" },
					stateOk
						? "Quant " + num(st.equity, 2) + " (" + signed(st.day_pnl, 2) + ")"
						: "Quant unavailable",
				),
				h("span", { className: badgeClass }, badgeText),
				summaryOk && sm.trades !== undefined
					? h(
							"span",
							{ className: "q-badge q-peek-trades" },
							String(sm.trades) + " trades",
						)
					: summary.error
						? h(
								"span",
								{ className: "q-badge q-badge-warn q-peek-trades" },
								"summary unavailable",
							)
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
