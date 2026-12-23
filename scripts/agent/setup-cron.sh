#!/usr/bin/env bash
# Register idempotent Hermes native cron jobs for autonomous pull-based RSI
# and USD macro/RAG curation.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

ENV_FILE="${ENV_FILE:-.env}"
export ENV_FILE
[[ -f "$ENV_FILE" ]] || {
	echo "setup-cron: missing $ENV_FILE; copy .env.example to .env and set real secrets" >&2
	exit 1
}
HERMES_BIN="/opt/hermes/.venv/bin/hermes"
RSI_MODEL="${RSI_MODEL:-deepseek-v4.1-flash}"
RSI_PROVIDER="${RSI_PROVIDER:-opencode-go}"
RSI_REASONING_EFFORT="${RSI_REASONING_EFFORT_OVERRIDE:-max}"

if docker compose version >/dev/null 2>&1; then
	DC=(docker compose)
else
	DC=(docker-compose)
fi

run_hermes() {
	"${DC[@]}" --profile hermes --env-file "$ENV_FILE" exec -T -u hermes -e HOME=/opt/data hermes \
		"$HERMES_BIN" "$@"
}

# Wait briefly for stage2-hook UID/GID setup when invoked right after `up -d`.
existing=""
for _ in $(seq 1 15); do
	if existing="$(run_hermes cron list 2>/dev/null)"; then
		break
	fi
	existing=""
	sleep 2
done

bash scripts/ops/ensure-hermes-plugins.sh

RSI_PROMPT="Call quant_rsi_pending with min_sample=15. If pending is false, stop immediately and reply 'NOOP: <reason>'. If pending is true (including failed historical replay diagnostics with no live workspace), execute the strategy-architect workflow: classify operational cost vs strategy mismatch from gross vs net diagnostics, recall falsification lessons, design a StrategySpec v2 candidate for the Canonical instrument (XAUUSD/USTEC/BTCUSD), run quant_backtest_wfo + perturbation check, audit with risk-auditor, and call quant_propose_draft ONLY when risk-auditor returns PASS. Use only aggregate diagnostics and research bars up to the cursor; never request raw holdout trades or bars. Optimize net expectancy/PF and drawdown sample-by-sample; treat 60% WR at 1:2 as an aspirational ceiling, not a guarantee. Never activate workspaces or place orders."

if ! grep -q "quant-rsi-cycle" <<<"$existing"; then
	run_hermes cron create "10m" \
		--name "quant-rsi-cycle" \
		--deliver local \
		--catch-up off \
		--timezone UTC \
		--model "$RSI_MODEL" \
		--provider "$RSI_PROVIDER" \
		--reasoning-effort "$RSI_REASONING_EFFORT" \
		--skill quant-doctrine \
		--skill strategy-architect \
		--skill risk-auditor \
		--skill usd-instrument-playbooks \
		"$RSI_PROMPT"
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

# Keep quant-rsi-cycle pinned to its dedicated model/effort and enforce strict
# least-privilege toolsets on autonomous cron jobs (no terminal, file,
# code_execution, browser, or cronjob tools — Hard Invariants #3 & #8).
rsi_id="$(
	"${DC[@]}" --profile hermes --env-file "$ENV_FILE" exec -T -u hermes -e HOME=/opt/data hermes \
		/opt/hermes/.venv/bin/python - "$RSI_MODEL" "$RSI_PROVIDER" "$RSI_REASONING_EFFORT" "$RSI_PROMPT" <<'PY'
import json, pathlib, sys
from datetime import UTC, datetime, timedelta
rsi_model, rsi_provider, rsi_effort, rsi_prompt = sys.argv[1:5]
p = pathlib.Path("/opt/data/cron/jobs.json")
if not p.exists():
    raise SystemExit(0)
data = json.loads(p.read_text())
policy = {
    "quant-rsi-cycle": ["trading", "skills", "memory"],
    "quant-macro-curation": ["trading", "skills", "web", "memory"],
}
changed = False
rsi_job_id = ""
for job in data.get("jobs", []):
    name = job.get("name", "")
    want = policy.get(name)
    if want and job.get("enabled_toolsets") != want:
        job["enabled_toolsets"] = want
        changed = True
    if name == "quant-rsi-cycle":
        schedule = job.get("schedule") or {}
        if schedule.get("minutes") != 10:
            job["schedule"] = {"kind": "interval", "minutes": 10, "display": "every 10m"}
            job["schedule_display"] = "every 10m"
            job["next_run_at"] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
            changed = True
        if job.get("prompt") != rsi_prompt:
            job["prompt"] = rsi_prompt
            changed = True
        if (
            job.get("model") != rsi_model
            or job.get("provider") != rsi_provider
            or job.get("reasoning_effort") != rsi_effort
        ):
            job["model"] = rsi_model
            job["provider"] = rsi_provider
            job["reasoning_effort"] = rsi_effort
            changed = True
            rsi_job_id = str(job.get("id", ""))
if changed:
    p.write_text(json.dumps(data, indent=2) + "\n")
if rsi_job_id:
    print(rsi_job_id)
PY
)"

if [ -n "$rsi_id" ]; then
	run_hermes cron edit "$rsi_id" \
		--model "$RSI_MODEL" \
		--provider "$RSI_PROVIDER" \
		--reasoning-effort "$RSI_REASONING_EFFORT"
	echo "setup-cron: pinned quant-rsi-cycle ($rsi_id) to $RSI_PROVIDER/$RSI_MODEL (effort=$RSI_REASONING_EFFORT)"
fi

run_hermes cron list
