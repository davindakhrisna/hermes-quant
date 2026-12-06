import unittest

from engine import Bar
from runner import (
    apply_macro_bias_filter,
    build_intent,
    effective_risk_pct,
    manage_open_positions,
    should_act,
)
from strategy import ScalpMomentum, make_strategy


class RunnerTests(unittest.TestCase):
    def state(self, **overrides):
        base = {"halted": False, "live_workspace_id": 1, "open_positions": 0}
        base.update(overrides)
        return base

    def test_act_on_new_bar(self) -> None:
        self.assertTrue(
            should_act(self.state(), last_bar_ts=10, last_acted_ts=None, signal=1)
        )

    def test_no_second_action_on_same_bar(self) -> None:
        self.assertFalse(
            should_act(self.state(), last_bar_ts=10, last_acted_ts=10, signal=1)
        )

    def test_no_action_when_halted(self) -> None:
        self.assertFalse(
            should_act(
                self.state(halted=True), last_bar_ts=10, last_acted_ts=None, signal=1
            )
        )

    def test_no_action_with_open_position(self) -> None:
        self.assertFalse(
            should_act(
                self.state(open_positions=1),
                last_bar_ts=10,
                last_acted_ts=None,
                signal=1,
            )
        )

    def test_no_action_without_live_workspace(self) -> None:
        self.assertFalse(
            should_act(
                self.state(live_workspace_id=0),
                last_bar_ts=10,
                last_acted_ts=None,
                signal=1,
            )
        )

    def test_no_action_without_signal(self) -> None:
        self.assertFalse(
            should_act(self.state(), last_bar_ts=10, last_acted_ts=None, signal=0)
        )

    def test_build_intent_uses_live_tick_and_configured_reward_ratio(self) -> None:
        ws = {"symbol": "BTCUSDm", "target_rr": 1.5, "params": {"reward_ratio": 1.5}}
        sym = {
            "tick_size": 0.01,
            "tick_value": 0.01,
            "volume_step": 0.01,
            "volume_min": 0.01,
            "digits": 2,
        }
        tick = {"bid": 90000.0, "ask": 90020.0}
        strat = ScalpMomentum(fast=3, slow=8, reward_ratio=1.5)
        intent = build_intent(
            ws,
            {"live_workspace_id": 1, "equity": 500.0},
            sym,
            tick,
            strat,
            stop_distance=50.0,
            last_ts=1700000000,
            signal=1,
            fallback_close=89900.0,
            risk_pct=0.25,
        )
        self.assertIsNotNone(intent)
        # Uses live ask (90020), NOT stale bar close (89900), and 1.5R TP (NOT hardcoded 2R)
        self.assertEqual(intent["sl"], 89970.0)
        self.assertEqual(intent["tp"], 90095.0)

    def test_effective_risk_pct_capped_by_guardrails(self) -> None:
        self.assertEqual(
            effective_risk_pct({"params": {"risk_pct": 1.0}}, {"max_risk_pct": 0.5}),
            0.5,
        )
        self.assertEqual(
            effective_risk_pct({"params": {"risk_pct": 0.2}}, {"max_risk_pct": 0.5}),
            0.2,
        )

    def test_manage_open_positions_tightens_sl_to_breakeven(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.modified: list[tuple[str, float | None, float | None]] = []

            def positions(self) -> list[dict]:
                return [
                    {
                        "ticket": 101,
                        "symbol": "BTCUSDm",
                        "type": 0,
                        "price_open": 90000.0,
                        "sl": 89500.0,
                    }
                ]

            def symbol(self, _name: str) -> dict:
                return {"digits": 2, "tick_size": 0.01}

            def modify_position(
                self,
                ticket: str | int,
                sl: float | None = None,
                tp: float | None = None,
            ) -> dict:
                self.modified.append((str(ticket), sl, tp))
                return {"ticket": str(ticket), "sl": sl}

        client = FakeClient()
        ws = {"symbol": "BTCUSDm"}
        strat = make_strategy({"exit": {"be_trigger_r": 1.0}}, "donchian-breakout")
        bars = [Bar(1700000000, 90500, 90700, 90400, 90600)]  # +1.2R above 90000
        moved = manage_open_positions(client, ws, strat, bars, {})
        self.assertEqual(moved, 1)
        self.assertEqual(client.modified, [("101", 90000.0, None)])

    def test_apply_macro_bias_filter_blocks_opposing_and_fails_safe_on_stale(
        self,
    ) -> None:
        bearish = {"directional_bias": -0.60, "confidence": 0.70, "stale": False}
        # Opposing long blocked
        sig, note = apply_macro_bias_filter(
            1, bearish, mode="filter_opposing", threshold=0.45
        )
        self.assertEqual(sig, 0)
        self.assertIn("macro_filter_blocked_long", note)
        # Aligned short allowed
        sig2, note2 = apply_macro_bias_filter(
            -1, bearish, mode="filter_opposing", threshold=0.45
        )
        self.assertEqual(sig2, -1)
        self.assertEqual(note2, "")
        # Stale macro bias fails safe (never blocks trading!)
        stale = {"directional_bias": -0.90, "confidence": 0.90, "stale": True}
        sig3, _ = apply_macro_bias_filter(
            1, stale, mode="filter_opposing", threshold=0.45
        )
        self.assertEqual(sig3, 1)
