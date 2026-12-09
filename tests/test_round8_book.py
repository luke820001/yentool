"""
Round 8 (BACKTEST_LOG section R): the daily capital engine of
archive/research/sandbox_r8_book.py. Synthetic trade tables and price paths
only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round8_book -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import sandbox_r8_book as b  # noqa: E402

N = 40
ORD = 738000.0 + np.arange(N)


def table(trades, span):
    """trades: (entry session, exit session, ret %, sid) in priority order."""
    order = {}
    for i, t in enumerate(trades):
        order.setdefault(t[0], []).append(i)
    n = len(trades)
    return dict(es=np.array([t[0] for t in trades], int), xs=np.array([t[1] for t in trades], int),
                ret=np.array([float(t[2]) for t in trades]), sid=np.array([t[3] for t in trades]),
                lab=np.arange(n), order=order,
                mtm_s={i: np.arange(t[0], t[1]) for i, t in enumerate(trades)},
                mtm_u={i: np.zeros(t[1] - t[0]) for i, t in enumerate(trades)},
                win=np.array(["ALL"] * n), raw=np.zeros(n), span=span)


def flat_etf(gp, price=1.0, **kw):
    o = np.full(N, price)
    return b.Etf(o, o.copy(), np.asarray(gp, bool), **kw)


def gp_from_gate(gate):
    gate = np.asarray(gate, bool)
    return np.concatenate([[False], gate[:-1]])


class OverlayParity(unittest.TestCase):
    def test_zero_return_zero_cost_etf_equals_base_book(self):
        trades = [(2, 5, 10.0, "A"), (3, 7, -5.0, "B"), (3, 9, 4.0, "C"), (6, 12, 8.0, "D"),
                  (10, 14, -20.0, "E"), (11, 16, 6.0, "F")]
        T = table(trades, (1, 20))
        gate = np.array([(i // 3) % 2 == 0 for i in range(N)])
        for slots in (1, 2, 3, 5):
            base = b.run_daily(T, slots, ORD)
            etf = flat_etf(gp_from_gate(gate), fee=0.0, tax=0.0, slip=0.0)
            ov = b.run_daily(T, slots, ORD, etf=etf)
            self.assertEqual(list(base["taken"]), list(ov["taken"]))
            for k in ("final", "cagr", "mdd", "mdd_mtm"):
                self.assertAlmostEqual(base[k], ov[k], places=10, msg=(slots, k))

    def test_base_book_matches_hand_computation(self):
        # one slot, two sequential trades: 1.0 * 1.10 * 0.95
        T = table([(2, 4, 10.0, "A"), (6, 8, -5.0, "B")], (2, 8))
        r = b.run_daily(T, 1, ORD)
        self.assertAlmostEqual(r["final"], 1.10 * 0.95, places=12)


class EtfAccounting(unittest.TestCase):
    def test_round_trip_costs_exactly_the_stated_costs(self):
        # no stocks; buy at the open of session 1, sell at the open of 4
        gp = np.zeros(N, bool)
        gp[1:4] = True
        etf = flat_etf(gp, fee=0.001425, tax=0.001, slip=0.001)
        r = b.run_daily(b.empty_table((1, 12)), 3, ORD, etf=etf)
        expect = (1 - 0.001) * (1 - 0.001425 - 0.001) / ((1 + 0.001) * (1 + 0.001425))
        self.assertAlmostEqual(r["final"], expect, places=12)
        self.assertEqual(r["units_end"], 0.0)

    def test_no_value_created_without_costs(self):
        # price path: equity after a round trip = sell open / buy open
        o = np.full(N, 1.0)
        o[1], o[4] = 2.0, 3.0
        cl = o.copy()
        gp = np.zeros(N, bool)
        gp[1:4] = True
        etf = b.Etf(o, cl, gp, fee=0.0, tax=0.0, slip=0.0)
        r = b.run_daily(b.empty_table((1, 12)), 3, ORD, etf=etf)
        self.assertAlmostEqual(r["final"], 3.0 / 2.0, places=12)

    def test_mark_is_net_of_sell_cost(self):
        gp = np.ones(N, bool)
        etf = flat_etf(gp, fee=0.001425, tax=0.001, slip=0.0)
        r = b.run_daily(b.empty_table((1, 6)), 3, ORD, etf=etf)
        # still holding at the end: marked at the liquidation value
        expect = (1 - 0.001425 - 0.001) / (1 + 0.001425)
        self.assertAlmostEqual(r["final"], expect, places=12)


class GateLagAndStrictCash(unittest.TestCase):
    def test_gate_change_never_trades_before_next_open(self):
        gate = np.zeros(N, bool)
        gate[5:9] = True                    # open at the CLOSE of 5..8, closed at 9
        etf = flat_etf(gp_from_gate(gate), fee=0.0, tax=0.0, slip=0.0)
        r = b.run_daily(b.empty_table((1, 14)), 3, ORD, etf=etf)
        held = r["etf_val"] > 0
        s = lambda k: k - r["s0"]
        self.assertFalse(held[s(5)])        # gate opened at close 5: not held that day
        self.assertTrue(held[s(6)])         # bought at the open of 6
        self.assertTrue(held[s(9)])         # gate closed at close 9: still held that day
        self.assertFalse(held[s(10)])       # sold at the open of 10

    def test_cash_freed_by_an_exit_is_available_next_session_only(self):
        T = table([(2, 5, 10.0, "A")], (1, 9))
        etf = flat_etf(np.ones(N, bool), fee=0.0, tax=0.0, slip=0.0)
        r = b.run_daily(T, 1, ORD, etf=etf)
        s = lambda k: k - r["s0"]
        self.assertAlmostEqual(r["etf_val"][s(5)], 0.0, places=12)      # freed at the close of 5
        self.assertAlmostEqual(r["etf_val"][s(6)], 1.10, places=12)     # invested at the open of 6
        # the first session is invested at its own open (idle cash 1.0 before the entry... all in stock)
        self.assertAlmostEqual(r["etf_val"][s(1)], 1.0, places=12)

    def test_slot_freed_on_day_d_is_reusable_on_d_plus_one(self):
        T = table([(2, 5, 1.0, "A"), (5, 7, 1.0, "B"), (6, 8, 1.0, "C")], (2, 9))
        r = b.run_daily(T, 1, ORD)
        self.assertEqual(list(r["taken"]), [0, 2])
        self.assertEqual(r["skip_slot"], 1)

    def test_stock_entry_sells_just_enough_etf_at_the_open(self):
        # two slots; idle cash sits in the ETF; the entry at session 4 is paid by selling ETF
        T = table([(4, 8, 0.0, "A")], (1, 12))
        etf = flat_etf(np.ones(N, bool), fee=0.0, tax=0.0, slip=0.0)
        r = b.run_daily(T, 2, ORD, etf=etf)
        s = lambda k: k - r["s0"]
        self.assertAlmostEqual(r["etf_val"][s(3)], 1.0, places=12)
        self.assertAlmostEqual(r["etf_val"][s(4)], 0.5, places=12)      # half sold for the slot
        self.assertAlmostEqual(r["final"], 1.0, places=12)

    def test_park_fraction_keeps_the_rest_as_cash_without_creeping(self):
        gp = np.ones(N, bool)
        etf = flat_etf(gp, fee=0.0, tax=0.0, slip=0.0, park=0.5)
        r = b.run_daily(b.empty_table((1, 10)), 3, ORD, etf=etf)
        for k in range(len(r["eq"])):
            self.assertAlmostEqual(r["etf_val"][k], 0.5, places=12)     # not 0.75, 0.875, ...
            self.assertAlmostEqual(r["cash"][k], 0.5, places=12)


class SleeveFunding(unittest.TestCase):
    def test_notional_capped_by_idle_cash(self):
        # two slots, both full: no idle cash, sleeve notional 0
        T = table([(2, 12, 0.0, "A"), (2, 12, 0.0, "B")], (2, 14))
        sv = b.Sleeve(3, 6, 0.5, np.ones(4))
        r = b.run_daily(T, 2, ORD, sleeves=[sv])
        self.assertAlmostEqual(r["sleeves"][0]["notional"], 0.0, places=12)
        # one slot used: idle cash 0.5; f = 0.8 -> capped at 0.5
        T = table([(2, 12, 0.0, "A")], (2, 14))
        ratio = np.array([1.0, 1.05, 1.1, 1.2])
        r = b.run_daily(T, 2, ORD, sleeves=[b.Sleeve(3, 6, 0.8, ratio)])
        self.assertAlmostEqual(r["sleeves"][0]["notional"], 0.5, places=12)
        self.assertAlmostEqual(r["final"], 1.0 + 0.5 * 0.2, places=12)

    def test_notional_is_fraction_of_equity_when_cash_allows(self):
        T = table([(2, 12, 0.0, "A")], (2, 14))
        r = b.run_daily(T, 4, ORD, sleeves=[b.Sleeve(3, 5, 0.3, np.ones(3))])
        self.assertAlmostEqual(r["sleeves"][0]["notional"], 0.3, places=12)
        self.assertAlmostEqual(r["sleeves"][0]["pct_equity"], 30.0, places=9)

    def test_stock_signal_skipped_when_sleeve_leaves_too_little_cash(self):
        T = table([(2, 14, 0.0, "A"), (4, 9, 0.0, "B"), (8, 12, 0.0, "C")], (2, 16))
        sv = b.Sleeve(3, 6, 0.6, np.ones(4))
        r = b.run_daily(T, 3, ORD, sleeves=[sv])
        # eq0 = 1: A takes 1/3, sleeve takes 0.6, cash 0.0667 < 1/3: B skipped;
        # the sleeve is back in cash after session 6, so C is taken
        self.assertEqual(list(r["taken"]), [0, 2])
        self.assertEqual(r["skip_fund"], 1)

    def test_no_funding_test_without_a_sleeve(self):
        # run_book convention: slots are always filled even when equity fell
        T = table([(2, 4, -20.0, "A"), (2, 10, 0.0, "B"), (2, 10, 0.0, "C"), (5, 9, 0.0, "D")], (2, 12))
        r = b.run_daily(T, 3, ORD)
        self.assertEqual(r["skip_fund"], 0)
        self.assertIn(3, list(r["taken"]))


class MtmAndYearly(unittest.TestCase):
    def test_mtm_equity_marks_open_positions(self):
        T = table([(2, 6, 10.0, "A")], (2, 8))
        T["mtm_u"][0] = np.array([0.0, 2.0, -3.0, 4.0])      # % of the slot at closes 2..5
        r = b.run_daily(T, 1, ORD)
        s = lambda k: k - r["s0"]
        self.assertAlmostEqual(r["eq"][s(3)], 1.02, places=12)
        self.assertAlmostEqual(r["eq"][s(4)], 0.97, places=12)
        self.assertAlmostEqual(r["eq"][s(6)], 1.10, places=12)
        self.assertAlmostEqual(r["mdd_mtm"], 100 * (0.97 / 1.02 - 1), places=9)


if __name__ == "__main__":
    unittest.main()
