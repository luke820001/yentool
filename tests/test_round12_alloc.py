"""
Round 12 (BACKTEST_LOG section V): the static 0050 allocation engine
(archive/research/sandbox_r12_alloc.py). Synthetic data only unless the opt-in
real-data parity (R12_REAL_PARITY=1) is switched on. ASCII only.

    python -m unittest tests.test_round12_alloc -v
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import sandbox_r12_alloc as al  # noqa: E402

FEE, TAX, STAX = 0.001425, 0.001, 0.003


def synth(n=520, seed=3):
    """A book curve and 0050 open / close arrays over n sessions (2 years of
    260 sessions starting 2024-01-02, so the calendar year changes once and
    then the year-2026 start follows)."""
    rng = np.random.default_rng(seed)
    eq = np.cumprod(1.0 + rng.normal(0.0006, 0.01, n))
    cl = 100.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.012, n))
    op = cl * (1.0 + rng.normal(0.0, 0.002, n))
    days = np.arange(n)
    # calendar year of every session: 0..249 -> 2024, 250..499 -> 2025, rest 2026
    years = np.where(days < 250, 2024, np.where(days < 500, 2025, 2026))
    return eq, op, cl, [int(y) for y in years]


class Identities(unittest.TestCase):
    def test_share_zero_is_the_book_curve_exactly(self):
        eq, op, cl, years = synth()
        rb = al.rebalance_indices(years)
        self.assertEqual(rb, [250, 500])
        for r in (rb, ()):
            out = al.combine(eq, op, cl, 0.0, r)
            self.assertTrue(np.array_equal(out, eq))

    def test_share_one_is_an_independently_computed_buy_and_hold(self):
        eq, op, cl, years = synth()
        ev = []
        out = al.combine(eq, op, cl, 1.0, al.rebalance_indices(years), events=ev)
        # independent: buy at the first open with the fee, mark at close net of fee + tax
        units = 1.0 / (op[0] * (1.0 + FEE))
        ref = np.array([units * c * (1.0 - FEE - TAX) for c in cl])
        self.assertTrue(np.allclose(out, ref, rtol=0, atol=1e-12))
        self.assertTrue(np.array_equal(out, al.buy_hold(op, cl)))
        self.assertEqual(ev, [])            # nothing to rebalance, nothing charged

    def test_no_rebalance_curve_is_the_plain_sum_of_the_two_parts(self):
        eq, op, cl, _ = synth()
        out = al.combine(eq, op, cl, 0.4, ())
        units = 0.4 / (op[0] * (1.0 + FEE))
        ref = units * cl * (1.0 - FEE - TAX) + 0.6 * eq
        self.assertTrue(np.allclose(out, ref, rtol=0, atol=1e-12))


class Rebalance(unittest.TestCase):
    def test_total_value_only_falls_by_the_cost_of_the_moved_amount(self):
        eq, op, cl, years = synth()
        for share in (0.25, 0.5, 0.75):
            ev = []
            al.combine(eq, op, cl, share, al.rebalance_indices(years), events=ev)
            self.assertTrue(len(ev) >= 1)
            for e in ev:
                before = e["A_before"] + e["B_before"]
                after = e["A_after"] + e["B_after"]
                # the buyer gets M * (1 - its liquidation cost) / (1 + fee)
                c_buy = (FEE + TAX) if e["kind"] == "buy_etf" else (FEE + STAX)
                loss = e["moved"] * (1.0 - (1.0 - c_buy) / (1.0 + FEE))
                self.assertAlmostEqual(before - after, loss, places=12)
                self.assertGreater(loss, 0.0)

    def test_after_a_rebalance_the_seller_sits_exactly_on_its_target(self):
        eq, op, cl, years = synth()
        ev = []
        al.combine(eq, op, cl, 0.5, al.rebalance_indices(years), events=ev)
        for e in ev:
            w = e["A_before"] + e["B_before"]
            if e["kind"] == "sell_etf":
                self.assertAlmostEqual(e["A_after"], 0.5 * w, places=12)
            else:
                self.assertAlmostEqual(e["B_after"], 0.5 * w, places=12)

    def test_never_rebalanced_has_no_trades_and_matches_until_the_first_year_change(self):
        eq, op, cl, years = synth()
        rb = al.rebalance_indices(years)
        ev_y, ev_n = [], []
        yearly = al.combine(eq, op, cl, 0.5, rb, events=ev_y)
        never = al.combine(eq, op, cl, 0.5, (), events=ev_n)
        self.assertEqual(ev_n, [])
        self.assertEqual(len(ev_y), len(rb))
        self.assertTrue(np.array_equal(yearly[:rb[0]], never[:rb[0]]))
        self.assertFalse(np.array_equal(yearly, never))

    def test_costs_are_charged_only_on_rebalance_trades(self):
        # book and 0050 both flat: the only value change is the entry fee and
        # the liquidation haircut; a yearly rebalance on a hair-sized drift
        # must move a hair-sized amount, never a fee on the whole position.
        n = 520
        eq = np.ones(n)
        op = np.full(n, 100.0)
        cl = np.full(n, 100.0)
        years = [2024] * 250 + [2025] * 250 + [2026] * 20
        ev = []
        out = al.combine(eq, op, cl, 0.5, al.rebalance_indices(years), events=ev)
        w0 = out[0]
        self.assertLess(abs(out[-1] / w0 - 1.0), 1e-3)
        for e in ev:
            self.assertLess(e["moved"], 1e-3)


class PathMetrics(unittest.TestCase):
    X = [1.0, 2.0, 1.0, 1.5, 3.0, 2.4, 2.1, 2.2, 3.5]

    def test_mdd_on_a_hand_made_path(self):
        self.assertAlmostEqual(al.dd_pct(self.X), -50.0, places=10)
        self.assertAlmostEqual(al.dd_pct([1.0, 1.1, 1.2]), 0.0, places=12)

    def test_longest_underwater_run(self):
        # idx 2,3 are under the peak 2.0 (2 sessions); idx 5,6,7 under 3.0 (3 sessions)
        self.assertEqual(al.longest_underwater(self.X), 3)
        self.assertEqual(al.longest_underwater([1.0, 2.0, 3.0]), 0)
        self.assertEqual(al.longest_underwater([3.0, 2.0, 2.5, 2.9, 2.99]), 4)

    def test_calendar_year_returns_start_from_one_and_chain(self):
        years = [2020, 2020, 2020, 2021, 2021, 2021, 2021, 2022, 2022]
        yr = al.year_returns(self.X, years)
        self.assertAlmostEqual(yr["2020"], 0.0, places=10)           # 1.0 -> 1.0
        self.assertAlmostEqual(yr["2021"], 110.0, places=10)         # 1.0 -> 2.1
        self.assertAlmostEqual(yr["2022"], 100.0 * (3.5 / 2.1 - 1.0), places=10)
        self.assertEqual(al.rebalance_indices(years), [3, 7])

    def test_metrics_cagr_calmar_and_segment(self):
        years = [2020, 2020, 2020, 2021, 2021, 2021, 2021, 2022, 2022]
        m = al.metrics(self.X, years, 0, 365.25 * 2.0, seg_k0=4)
        self.assertAlmostEqual(m["cagr"], 100.0 * (3.5 ** 0.5 - 1.0), places=9)
        self.assertAlmostEqual(m["mdd"], -50.0, places=10)
        self.assertAlmostEqual(m["calmar"], m["cagr"] / 50.0, places=9)
        self.assertEqual(m["underwater"], 3)
        self.assertAlmostEqual(m["worst_year"], 0.0, places=10)
        self.assertAlmostEqual(m["best_year"], 110.0, places=10)
        # segment from the close of session 4 (3.0): ends at 3.5, deepest 2.1 -> -30%
        self.assertAlmostEqual(m["seg_ret"], 100.0 * (3.5 / 3.0 - 1.0), places=10)
        self.assertAlmostEqual(m["seg_mdd"], -30.0, places=10)


class BookScaling(unittest.TestCase):
    def test_one_slot_book_compounds_multiplicatively_so_rescaling_scales_later_pnl(self):
        # the allocation engine treats the book as B(t) = scale * eq[t]; that is
        # exact only if the engine's sizes are proportional to equity. With one
        # slot and two sequential trades the final equity must be the product.
        import sandbox_r8_book as b
        import numpy as _np
        ret = _np.array([10.0, -5.0])
        T = dict(es=_np.array([1, 5]), xs=_np.array([3, 7]), ret=ret, sid=_np.array(["a", "b"]),
                 lab=_np.array([0, 1]), order={1: [0], 5: [1]},
                 mtm_s={0: _np.array([1, 2]), 1: _np.array([5, 6])},
                 mtm_u={0: _np.zeros(2), 1: _np.zeros(2)}, win=_np.array(["x", "x"]),
                 raw=ret, span=(1, 8))
        ordinal = _np.arange(12, dtype=float)
        r = b.run_daily(T, 1, ordinal)
        self.assertAlmostEqual(r["final"], 1.10 * 0.95, places=12)
        # a rescaled copy (all sizes follow equity) gives exactly scale * the curve
        c2 = al.combine(r["eq"], _np.full(8, 100.0), _np.full(8, 100.0), 0.0, [4])
        self.assertTrue(_np.array_equal(c2, r["eq"]))


@unittest.skipUnless(os.environ.get("R12_REAL_PARITY") == "1",
                     "needs the research data (set R12_REAL_PARITY=1)")
class RealDataParity(unittest.TestCase):
    def test_share_zero_equals_the_book_and_share_one_equals_buy_and_hold_on_real_data(self):
        import pandas as pd
        env = al.make_env("p1")
        import sandbox_r8_book as b
        from sandbox_r4_p24 import arrays
        U = env.U
        df = U.frame(0.0, "REC").sort_values(["entry", "rank"])
        A = arrays(df, U)
        s0, s1 = int(A["day_s"][0]), int(A["day_s"][-1])
        o, cl = al.etf_window(env, s0, s1)
        years = [int(env.cal[s][:4]) for s in range(s0, s1 + 1)]
        rb = al.rebalance_indices(years)
        T = b.trade_table(U, df)
        r = b.run_daily(T, 5, env.ordinal)
        self.assertTrue(np.array_equal(al.combine(r["eq"], o, cl, 0.0, rb), r["eq"]))
        csv = pd.read_csv(ROOT / "data" / "research_etf.csv", dtype={"date": str})
        e = csv[csv["ticker"] == "0050.TW"].set_index("date")
        dates = [env.cal[s] for s in range(s0, s1 + 1)]
        units = 1.0 / (float(e.loc[dates[0], "open"]) * (1.0 + FEE))
        ref = np.array([units * float(e.loc[d, "close"]) * (1.0 - FEE - TAX) for d in dates])
        self.assertTrue(np.allclose(al.combine(r["eq"], o, cl, 1.0, rb), ref, rtol=0, atol=1e-12))


if __name__ == "__main__":
    unittest.main()
