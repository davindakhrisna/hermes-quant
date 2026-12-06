#!/usr/bin/env bash
# Register idempotent Hermes native cron jobs for autonomous pull-based RSI
# and USD macro/RAG curation.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-$([ -f .env ] && echo .env || echo .env.example)}"
HERMES_BIN="/opt/hermes/.venv/bin/hermes"

run_hermes() {
	docker compose --env-file "$ENV_FILE" exec -T -u hermes -e HOME=/opt/data hermes \
		"$HERMES_BIN" "$@"
}

existing=$(run_hermes cron list 2>/dev/null || true)

if ! grep -q "quant-rsi-cycle" <<<"$existing"; then
	run_hermes cron create "30m" \
		--name "quant-rsi-cycle" \
		--deliver local \
		--catch-up off \
		--timezone UTC \
		--skill quant-doctrine \
		--skill strategy-architect \
		--skill risk-auditor \
		--skill usd-instrument-playbooks \
		"Call quant_rsi_pending with min_sample=15 (Phased RSI Ladder: 15->35->75->120->160->200). If pending is false, stop immediately and reply 'NOOP: <reason>'. If pending is true, execute the full strategy-architect workflow (diagnosis, falsification recall, StrategySpec v2 hypothesis targeting WR/RR + positive R-expectancy, quant_backtest_wfo + 15% perturbation check), then audit with risk-auditor, and call quant_propose_draft ONLY when risk-auditor returns PASS. Never activate workspaces or place orders."
	echo "setup-cron: created quant-rsi-cycle"
else
	echo "setup-cron: quant-rsi-cycle already exists"
fi

if ! grep -q "quant-macro-curation" <<<"$existing"; then
	run_hermes cron create "every 4h" \
		--name "quant-macro-curation" \
		--deliver local \
		--catch-up off \
		--continuity \
		--timezone UTC \
		--skill quant-doctrine \
		--skill macro-regime-analyst \
		--skill usd-instrument-playbooks \
		"Run macro-regime-analyst for BTCUSD, USTEC, and XAUUSD. Call quant_macro_bias for each instrument, quant_workspace_live + quant_market_snapshot for the live symbol, and quant_rag_search with a 7-day published_after cutoff. Ingest Grade S/A/B macro_event or market_regime Knowledge Cards via quant_rag_ingest only for material shifts, retract contradicted cards via quant_rag_retract, and report coverage gaps concisely."
	echo "setup-cron: created quant-macro-curation"
else
	echo "setup-cron: quant-macro-curation already exists"
fi

# Enforce strict least-privilege toolsets on autonomous cron jobs (no terminal,
# file, code_execution, browser, or cronjob tools — Hard Invariants #3 & #8).
docker compose --env-file "$ENV_FILE" exec -T -u hermes -e HOME=/opt/data hermes \
	/opt/hermes/.venv/bin/python -c '
import json, pathlib
p = pathlib.Path("/opt/data/cron/jobs.json")
if not p.exists():
    raise SystemExit(0)
data = json.loads(p.read_text())
policy = {
    "quant-rsi-cycle": ["trading", "skills", "memory"],
    "quant-macro-curation": ["trading", "skills", "web", "memory"],
}
changed = False
for job in data.get("jobs", []):
    name = job.get("name", "")
    want = policy.get(name)
    if want and job.get("enabled_toolsets") != want:
        job["enabled_toolsets"] = want
        changed = True
    if name == "quant-rsi-cycle" and "min_sample=30" in str(job.get("prompt", "")):
        job["prompt"] = str(job["prompt"]).replace(
            "min_sample=30",
            "min_sample=15 (Phased RSI Ladder: 15->35->75->120->160->200)",
        )
        changed = True
if changed:
    p.write_text(json.dumps(data, indent=2) + "\n")
    print("setup-cron: locked enabled_toolsets for autonomous quant jobs")
'

run_hermes cron list
