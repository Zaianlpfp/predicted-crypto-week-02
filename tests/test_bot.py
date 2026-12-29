"""Unit tests for the Calm Crypto Compass strategy math (stdlib only).

Run: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import math
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "compass_bot", Path(__file__).resolve().parent.parent / "python" / "main.py")
bot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bot)

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def market(drift=0.01, vol=0.02, funding=0.0, mom24=0.01):
    return {s: {"price": 100.0, "funding": funding, "drift": drift,
                "vol_daily": vol, "mom24": mom24} for s in bot.CAPS}


class TestTargets(unittest.TestCase):
    def test_caps_and_gross_respected(self):
        targets, scale, _ = bot.target_fractions(
            market(drift=0.05), True, 100_000, 100_000, NOW)
        for symbol, frac in targets.items():
            self.assertLessEqual(abs(frac), bot.CAPS[symbol] + 1e-9)
        self.assertLessEqual(sum(abs(v) for v in targets.values()),
                             bot.GROSS_CAP + 1e-9)
        self.assertEqual(scale, 1.0)

    def test_short_signal_goes_short(self):
        targets, _, _ = bot.target_fractions(
            market(drift=-0.02, mom24=-0.02), True, 100_000, 100_000, NOW)
        self.assertTrue(all(v < 0 for v in targets.values()))

    def test_build_floor_on_quiet_tape(self):
        targets, _, _ = bot.target_fractions(
            market(drift=0.0, mom24=0.0), True, 100_000, 100_000, NOW)
        self.assertAlmostEqual(sum(abs(v) for v in targets.values()),
                               bot.BUILD_FLOOR_GROSS, places=6)

    def test_floor_never_breaks_symbol_caps(self):
        m = market(drift=0.0, mom24=0.0)
        m["BTC-PERP.HYPERLIQUID"]["drift"] = 0.0004  # tiny lone signal
        targets, _, _ = bot.target_fractions(m, True, 100_000, 100_000, NOW)
        for symbol, frac in targets.items():
            self.assertLessEqual(abs(frac), bot.CAPS[symbol] + 1e-9)

    def test_extreme_funding_halves_target(self):
        plain, _, _ = bot.target_fractions(market(), False, 100_000, 100_000, NOW)
        funded, _, _ = bot.target_fractions(
            market(funding=0.001), False, 100_000, 100_000, NOW)
        for symbol in bot.CAPS:
            self.assertAlmostEqual(funded[symbol], plain[symbol] / 2, places=9)

    def test_profit_lock_and_endgame(self):
        _, scale, why = bot.target_fractions(market(), False, 106_500, 106_500, NOW)
        self.assertEqual((scale, why), (0.0, "profit-lock +6% flatten"))
        late = bot.RACE_END - timedelta(hours=2)
        _, scale, why = bot.target_fractions(market(), False, 100_000, 100_000, late)
        self.assertEqual((scale, why), (0.0, "endgame flatten"))
        mid = bot.RACE_END - timedelta(hours=8)
        _, scale, _ = bot.target_fractions(market(), False, 100_000, 100_000, mid)
        self.assertEqual(scale, 0.5)

    def test_no_floor_when_losing_after_build(self):
        targets, _, _ = bot.target_fractions(
            market(drift=0.0, mom24=0.0), False, 97_000, 100_000, NOW)
        self.assertTrue(all(v == 0 for v in targets.values()))


class TestMath(unittest.TestCase):
    def test_drift_and_vol_on_steady_climb(self):
        closes = [100.0 * (1.001 ** i) for i in range(96)]
        drift, vol, mom24 = bot.drift_and_vol(closes)
        self.assertGreater(drift, 0)
        self.assertGreater(mom24, 0)
        self.assertGreaterEqual(vol, 0.008)  # clamped floor

    def test_clip_never_exceeds_eight_percent(self):
        self.assertLessEqual(abs(bot.clip_size(50_000, 100_000, False, 0)), 8_000)
        self.assertAlmostEqual(bot.clip_size(10_000, 100_000, True, 5), 2_000)
        self.assertLess(bot.clip_size(-10_000, 100_000, True, 5), 0)

    def test_position_notional_sign(self):
        self.assertEqual(bot.position_notional({"qty": "-2", "market_value": "500"}, 250), -500)
        self.assertEqual(bot.position_notional({"qty": "2"}, 250), 500)
        self.assertEqual(bot.position_notional(None, 250), 0.0)

    def test_bind_nonce_shape(self):
        spec = importlib.util.spec_from_file_location(
            "compass_bind",
            Path(__file__).resolve().parent.parent / "python" / "bind.py")
        bind = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bind)
        nonce = bind.bind_nonce("predicted-crypto-week-02", "acct", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.bind_nonce(
            "predicted-crypto-week-02", "acct", "agt_x"))  # deterministic


if __name__ == "__main__":
    unittest.main()
