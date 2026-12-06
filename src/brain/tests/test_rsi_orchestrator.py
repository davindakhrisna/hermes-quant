"""Unit tests for Phase 4 enriched 6-class postmortem, market snapshot, and RSI orchestrator."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from news import Event
from postmortem import classify_trade
from rsi import build_market_snapshot, evaluate_rsi_trigger, propose_draft_via_gate


def _trend_bars(count: int = 240) -> list[dict]:
    rows: list[dict] = []
    price = 90_000.0
    for i in range(count):
        delta = 40.0 if (i // 60) % 2 == 0 else -30.0
        o = price
        c = o + delta
        rows.append(
            {
                "ts": 1700000000 + i * 900,
                "open": o,
                "high": max(o, c) + 25.0,
                "low": min(o, c) - 25.0,
                "close": c,
                "volume": 120,
            }
        )
        price = c
    return rows


class FakeCoreForRSI:
    def __init__(
        self,
        trades: list[dict],
        cycles: list[dict] | None = None,
        postmortems: list[dict] | None = None,
    ) -> None:
        self._trades = trades
        self._cycles = cycles or []
        self._postmortems = postmortems or []
        self._bars = _trend_bars(240)
        self.created_workspaces: list[dict] = []
        self.cards: dict[str, dict] = {}

    def state(self) -> dict:
        return {"live_workspace_id": 1, "halted": False, "equity": 1000.0}

    def workspace(self) -> dict:
        return {
            "id": 1,
            "instrument": "BTCUSD",
            "symbol": "BTCUSDm",
            "timeframe": "M15",
            "session_start_utc": "00:00",
            "session_end_utc": "00:00",
            "target_wr": 45.0,
            "target_rr": 1.8,
            "daily_dd_pct": 10.0,
            "strategy_family": "donchian-breakout",
            "params": {"lookback": 20, "stop_atr": 1.5, "reward_ratio": 2.0},
        }

    def trades(self, limit: int = 500, scope: str = "") -> list[dict]:
        return self._trades[:limit]

    def rsi_cycles(self) -> list[dict]:
        return self._cycles

    def record_rsi_cycle(self, row: dict) -> dict:
        self._cycles.append(row)
        return {"id": len(self._cycles)}

    def postmortems(self, limit: int = 50) -> list[dict]:
        return self._postmortems[:limit]

    def macro_bias(self, instrument: str = "BTCUSD") -> dict:
        return {
            "instrument": instrument,
            "directional_bias": 0.2,
            "regime": "range_bound",
            "stale": False,
        }

    def bars(self, symbol: str, timeframe: str, limit: int = 200) -> list[dict]:
        return self._bars[-limit:]

    def price(self, symbol: str) -> dict:
        return {"symbol": symbol, "bid": 91000.0, "ask": 91005.0, "time": 1700300000}

    def symbol(self, name: str) -> dict:
        return {"name": name, "tick_size": 0.01, "tick_value": 0.01, "digits": 2}

    def knowledge_cards(self, **_kwargs) -> list[dict]:
        return list(self.cards.values())

    def upsert_knowledge_card(self, payload: dict) -> dict:
        self.cards[payload["card_id"]] = payload
        return {"card_id": payload["card_id"], "status": "active"}

    def create_workspace(
        self, name: str, config: dict, created_by: str = "rsi-agent"
    ) -> dict:
        self.created_workspaces.append(
            {"name": name, "config": config, "created_by": created_by}
        )
        return {"id": 99}


class RSIOrchestratorTests(unittest.TestCase):
    def test_enriched_postmortem_reaches_news_slippage_and_panic_categories(
        self,
    ) -> None:
        ev = [Event("CPI", datetime(2026, 12, 6, 12, 0, tzinfo=UTC), 1)]
        near_news = classify_trade(
            {
                "r_multiple": -0.9,
                "exit_reason": "sl/tp",
                "closed_at": "2026-12-06T12:10:00Z",
            },
            news_events=ev,
        )
        self.assertEqual(near_news["category"], "news_shock")

        high_cost = classify_trade(
            {
                "r_multiple": -1.0,
                "pnl": -10.0,
                "commission": -1.5,
                "swap": -0.5,
                "exit_reason": "sl/tp",
            }
        )
        self.assertEqual(high_cost["category"], "liquidity_slippage")

        panic_loss = classify_trade(
            {"r_multiple": -1.0, "exit_reason": "sl/tp"}, vsi_regime="extreme_panic"
        )
        self.assertEqual(panic_loss["category"], "regime_shift")
        self.assertTrue(panic_loss["rewrite_allowed"])

    def test_market_snapshot_is_compact_with_vsi_and_kdas(self) -> None:
        core = FakeCoreForRSI(trades=[])
        snap = build_market_snapshot(core, "BTCUSDm", "M15", limit=200)
        self.assertEqual(len(snap["recent_bars"]), 5)
        self.assertIsNotNone(snap["dv_zscore"])
        self.assertIn("vsi", snap["dv_zscore"])
        self.assertIsNotNone(snap["indicators"]["kdas_swing_low_avwap"])

    def test_evaluate_rsi_trigger_fires_on_degraded_r_and_respects_cooldown(
        self,
    ) -> None:
        degraded_trades = [{"r_multiple": -0.4} for _ in range(35)]
        core = FakeCoreForRSI(trades=degraded_trades)
        packet = evaluate_rsi_trigger(core, min_sample=30)
        self.assertTrue(packet["pending"])
        self.assertTrue(packet["trigger_reasons"])

        # Cooldown blocks re-triggering when last cycle ran at sample_size=30 (< 10 new trades)
        core_cool = FakeCoreForRSI(
            trades=degraded_trades,
            cycles=[{"live_workspace_id": 1, "sample_size": 30}],
        )
        blocked = evaluate_rsi_trigger(core_cool, min_sample=30)
        self.assertFalse(blocked["pending"])
        self.assertEqual(blocked["reason"], "cooldown_active")

    def test_propose_draft_enforces_risk_audit_and_evidence_contract_in_code(
        self,
    ) -> None:
        core = FakeCoreForRSI(trades=[])
        # Missing risk_audit_verdict=PASS MUST be rejected in code
        res = propose_draft_via_gate(
            core,
            {
                "family": "dv-zscore-regime",
                "params": {"schema_version": 2},
                "hypothesis": "VSI guard cuts panic drawdown",
                "invalidation": "OOS E < 0",
                "evidence_anchors": ["kc_fomc_1"],
                "risk_audit_verdict": "FAIL",
            },
        )
        self.assertFalse(res["promoted"])
        self.assertEqual(len(core.created_workspaces), 0)

        # Missing evidence_anchors MUST be rejected in code
        res2 = propose_draft_via_gate(
            core,
            {
                "family": "dv-zscore-regime",
                "params": {"schema_version": 2},
                "hypothesis": "VSI guard cuts panic drawdown",
                "invalidation": "OOS E < 0",
                "evidence_anchors": [],
                "risk_audit_verdict": "PASS",
            },
        )
        self.assertFalse(res2["promoted"])


if __name__ == "__main__":
    unittest.main()
