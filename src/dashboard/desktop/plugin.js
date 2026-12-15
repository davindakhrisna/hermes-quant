import {
	ROUTES_AREA,
	SIDEBAR_NAV_AREA,
	STATUSBAR_AREAS,
} from "@hermes/plugin-sdk";
import React from "react";

const API_PREFIX = "/api/plugins/quant";
const STYLE_HREF = "/dashboard-plugins/quant/dist/style.css";
const BUNDLE_SRC = "/dashboard-plugins/quant/dist/index.js";

let factoryPromise = null;

function loadQuantFactory() {
	if (typeof window.__QUANT_DASHBOARD_FACTORY__ === "function") {
		return Promise.resolve(window.__QUANT_DASHBOARD_FACTORY__);
	}
	if (!factoryPromise) {
		factoryPromise = new Promise((resolve, reject) => {
			const script = document.createElement("script");
			script.src = BUNDLE_SRC;
			script.async = true;
			script.onload = () => {
				if (typeof window.__QUANT_DASHBOARD_FACTORY__ === "function") {
					resolve(window.__QUANT_DASHBOARD_FACTORY__);
				} else {
					factoryPromise = null;
					reject(new Error("Quant bundle did not export factory"));
				}
			};
			script.onerror = () => {
				factoryPromise = null;
				reject(new Error(`Failed to load ${BUNDLE_SRC}`));
			};
			document.head.appendChild(script);
		});
	}
	return factoryPromise;
}

function makeFetchJSON(ctx) {
	return function fetchJSON(path, opts) {
		let subPath = path;
		if (subPath.startsWith(API_PREFIX)) {
			subPath = subPath.slice(API_PREFIX.length) || "/";
		}
		const req = {};
		if (opts?.method) {
			req.method = opts.method;
		}
		if (opts?.body !== undefined) {
			req.body =
				typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body;
		}
		return ctx.rest(subPath, req);
	};
}

function useQuantComponents(sdk) {
	const [state, setState] = React.useState(() => {
		if (typeof window.__QUANT_DASHBOARD_FACTORY__ === "function") {
			return {
				components: window.__QUANT_DASHBOARD_FACTORY__(sdk),
				error: null,
			};
		}
		return { components: null, error: null };
	});

	React.useEffect(() => {
		if (state.components) {
			return undefined;
		}
		let alive = true;
		loadQuantFactory()
			.then((factory) => {
				if (alive) {
					setState({ components: factory(sdk), error: null });
				}
			})
			.catch((err) => {
				if (alive) {
					setState({ components: null, error: String(err) });
				}
			});
		return () => {
			alive = false;
		};
	}, [sdk, state.components]);

	return state;
}

export default {
	id: "quant",
	name: "Quant",
	description:
		"Autonomous quant control center: live execution guardrails, workspaces, macro regime, and RSI promotion.",
	defaultEnabled: true,
	register(ctx) {
		const link = document.createElement("link");
		link.rel = "stylesheet";
		link.href = STYLE_HREF;
		link.dataset.quantPluginCss = "1";
		document.head.appendChild(link);
		ctx.onDispose(() => link.remove());

		const sdk = { React, fetchJSON: makeFetchJSON(ctx) };

		function QuantRoute() {
			const { components, error } = useQuantComponents(sdk);
			if (error) {
				return React.createElement(
					"div",
					{ style: { padding: "16px", color: "var(--ui-danger)" } },
					`Quant plugin error: ${error}`,
				);
			}
			if (!components) {
				return React.createElement(
					"div",
					{ style: { padding: "16px", color: "var(--ui-text-secondary)" } },
					"Loading Quant control center...",
				);
			}
			return React.createElement(
				"div",
				{
					style: {
						height: "100%",
						width: "100%",
						overflowY: "auto",
						padding: "16px",
						boxSizing: "border-box",
					},
				},
				React.createElement(components.QuantPage),
			);
		}

		function QuantStatusPeek() {
			const { components } = useQuantComponents(sdk);
			if (!components) {
				return null;
			}
			return React.createElement(components.HeaderPeek);
		}

		ctx.registerMany([
			{
				id: "page",
				area: ROUTES_AREA,
				data: { path: "/quant" },
				render: () => React.createElement(QuantRoute),
			},
			{
				id: "nav",
				area: SIDEBAR_NAV_AREA,
				order: 60,
				data: { codicon: "graph", label: "Quant", path: "/quant" },
			},
			{
				id: "peek",
				area: STATUSBAR_AREAS.right,
				order: 70,
				render: () => React.createElement(QuantStatusPeek),
			},
		]);
	},
};
