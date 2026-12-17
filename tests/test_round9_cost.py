"""
Round 9, R9-3 (BACKTEST_LOG section S): the cost re-pricing and the minimum
fee of archive/research/sandbox_r9_cost.py. Synthetic numbers only. ASCII only.

    python -m unittest tests.test_round9_cost -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import sandbox_r9_cost as co  # noqa: E402

g = co.g


class Reprice(unittest.TestCase):
    def test_full_fee_is_the_identity(self):
        x = np.array([-20.5, -3.0, 0.0, 1.2, 20.0])
        np.testing.assert_allclose(co.reprice(x, 1.0), x, atol=1e-12)

    def test_matches_a_direct_net_return(self):
        E, px = 100.0, 112.0
        for disc in (1.0, 0.6, 0.28):
            b1, s1 = co.BROKER * disc, co.BROKER * disc + co.TAX
            direct = (px * (1 - s1) / (E * (1 + b1)) - 1) * 100
            self.assertAlmostEqual(float(co.reprice(g.net(E, px), disc)), direct, places=10)

    def test_tax_is_not_discounted(self):
        # a round trip at 0 gross return costs fee*2*disc + tax
        for disc in (1.0, 0.28):
            r = float(co.reprice(g.net(100.0, 100.0), disc))
            self.assertAlmostEqual(r, -100 * (2 * co.BROKER * disc + co.TAX), delta=0.01)

    def test_lower_fee_is_never_worse(self):
        x = np.linspace(-20, 20, 41)
        self.assertTrue((co.reprice(x, 0.28) > co.reprice(x, 0.6)).all())
        self.assertTrue((co.reprice(x, 0.6) > co.reprice(x, 1.0)).all())


class MinFee(unittest.TestCase):
    def test_floor_does_not_bind_for_a_large_slot(self):
        self.assertEqual(co.analytic_drag(3000000, 3, 1.0), 0.0)

    def test_floor_binds_for_a_small_slot_and_grows_as_the_slot_shrinks(self):
        a = co.analytic_drag(100000, 8, 0.28)
        b = co.analytic_drag(100000, 3, 0.28)
        self.assertGreater(a, b)
        self.assertGreater(b, 0.0)

    def test_hand_value(self):
        # NT$10,000 slot at 28% of 0.1425%: proportional 3.99 < 20 -> 16.01 extra each side
        rate = co.BROKER * 0.28
        expect = 100 * ((20 - rate * 10000) * 2) / 10000
        self.assertAlmostEqual(co.analytic_drag(10000, 1, 0.28), expect, places=9)

    def test_config_helper(self):
        self.assertIsNone(co.floor_cfg(None, 1.0))
        cfg = co.floor_cfg(100000, 0.6)
        self.assertAlmostEqual(cfg["rate"], 0.001425 * 0.6)
        self.assertEqual(cfg["min_fee"], 20.0)


if __name__ == "__main__":
    unittest.main()
