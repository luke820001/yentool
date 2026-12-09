"""
Round 8, R8-3 (BACKTEST_LOG section R): the add-on-strength trigger and the
added leg of archive/research/sandbox_r8_addon.py. Synthetic closes only.
ASCII only.

    python -m unittest tests.test_round8_addon -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import sandbox_r8_addon as ad  # noqa: E402

E = 100.0
X = 0.08


class AddTrigger(unittest.TestCase):
    def test_first_close_at_or_above_threshold_in_bars_1_to_7_fills_next_open(self):
        closes = [100, 101, 103, 108.0, 112, 90, 90, 90, 90, 90]
        # bar 3 closes exactly +8%: fill at the open of bar 4 (exit far away)
        self.assertEqual(ad.add_fill_bar(closes, E, 9, False, X), 4)

    def test_bar_zero_close_and_bars_after_7_never_trigger(self):
        c0 = [130, 100, 100, 100, 100, 100, 100, 100, 130, 130]
        self.assertEqual(ad.add_fill_bar(c0, E, 9, False, X), -1)
        c7 = [100, 100, 100, 100, 100, 100, 100, 108.5, 100, 100]
        self.assertEqual(ad.add_fill_bar(c7, E, 9, False, X), 8)       # bar 7 is the last one looked at

    def test_trigger_uses_closes_only_not_highs_or_later_information(self):
        # an add decided on bar 2 does not depend on what bar 5 does
        a = [100, 100, 109, 100, 100, 100, 100, 100, 100, 100]
        b = [100, 100, 109, 150, 50, 100, 100, 100, 100, 100]
        self.assertEqual(ad.add_fill_bar(a, E, 9, False, X), 3)
        self.assertEqual(ad.add_fill_bar(b, E, 9, False, X), 3)

    def test_no_add_when_the_position_is_gone_before_the_fill_open(self):
        closes = [100, 109, 109, 109, 109, 109, 109, 109, 109, 109]
        # trigger on bar 1 -> fill open of bar 2
        self.assertEqual(ad.add_fill_bar(closes, E, 5, False, X), 2)
        self.assertEqual(ad.add_fill_bar(closes, E, 2, True, X), -1)    # sold AT that open
        self.assertEqual(ad.add_fill_bar(closes, E, 2, False, X), 2)    # sold later that day: held at the open
        self.assertEqual(ad.add_fill_bar(closes, E, 1, False, X), -1)   # exited on bar 1 itself

    def test_failed_add_does_not_retry_on_a_later_bar(self):
        closes = [100, 109, 112, 115, 115, 115, 115, 115, 115, 115]
        self.assertEqual(ad.add_fill_bar(closes, E, 2, True, X), -1)

    def test_neighbour_levels(self):
        closes = [100, 106, 110, 100, 100, 100, 100, 100, 100, 100]
        self.assertEqual(ad.add_fill_bar(closes, E, 9, False, 0.05), 2)
        self.assertEqual(ad.add_fill_bar(closes, E, 9, False, 0.08), 3)
        self.assertEqual(ad.add_fill_bar(closes, E, 9, False, 0.12), -1)


class AddLeg(unittest.TestCase):
    def test_flat_price_leg_loses_exactly_the_round_trip_fee(self):
        pnl = ad.add_leg_pnl(110.0, 110.0)
        self.assertAlmostEqual(pnl, -0.5 * (ad.BUY + ad.SELL), places=12)

    def test_leg_gains_when_exit_is_above_the_add_price(self):
        self.assertGreater(ad.add_leg_pnl(110.0, 120.0), 0.0)
        self.assertLess(ad.add_leg_pnl(110.0, 100.0), 0.0)


if __name__ == "__main__":
    unittest.main()
