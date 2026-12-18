"""
Round 10 (BACKTEST_LOG section T): the combined book plumbing
(archive/research/sandbox_r10_book.py) and the shared round-8 engine it reuses.
Synthetic data only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round10_book -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import sandbox_r10_rev as rv  # noqa: E402
import sandbox_r10_book as bk  # noqa: E402

FEE, TAX = rv.FEE, rv.TAX


def make_market(T=80, N=4, price=100.0, vol=1e6, board=None, start="2020-01-01"):
    cal = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, periods=T)]
    sids = ["%04d" % (1101 + i) for i in range(N)]
    return (cal, sids, np.full((T, N), price), np.full((T, N), price), np.full((T, N), vol),
            board if board is not None else ["TSE"] * N)


class SleevePlumbing(unittest.TestCase):
    def test_ratio_chain_equals_standalone(self):
        # per-month ratios (as the book builds them) multiply to the stand-alone total
        picks = [[0, 1], [0, 2], [], [1], [1]]
        cal, sids, O, C, V, board = make_market(T=110)
        rng = np.random.default_rng(3)
        px = 100 * np.cumprod(1 + rng.normal(0, 0.01, (len(cal), 4)), axis=0)
        mk = rv.Market(cal, sids, px, px, V, board)
        rebs = [10, 30, 50, 70, 90, 105]
        r = rv.simulate(mk, rebs, picks, slip=rv.SLIP, fee=FEE, tax=TAX)
        r["yms"] = ["m%d" % k for k in range(5)]
        sl = bk.revenue_sleeves(r)
        self.assertEqual(len(sl), 4)                             # the cash month has no sleeve
        total = float(np.prod([s.ratio[-1] for s in sl]))
        self.assertAlmostEqual(total, r["P"][-1], places=10)
        for s in sl:
            self.assertEqual(len(s.ratio), s.s_x - s.s_e + 1)

    def test_etf_sleeve_charges_only_the_ends_of_a_run(self):

        class St(object):
            pass
        st = St()
        T = 120
        st.eo = 100.0 * np.cumprod(np.full(T, 1.001))
        st.ec = st.eo * 1.0005
        rebs = [10, 30, 50, 70, 90]
        on = [True, True, False, True]
        sl = bk.etf_sleeves(st, rebs, on)
        self.assertEqual(len(sl), 3)
        buy_f = (1 + rv.ETF_SLIP) * (1 + FEE)
        sell_f = (1 - rv.ETF_SLIP) * (1 - FEE - rv.ETF_TAX)
        # run 1 = months 0,1: buy cost on month 0's path, sell cost on month 1's last element
        self.assertAlmostEqual(sl[0].ratio[-1], st.eo[30] / st.eo[10] / buy_f)
        self.assertAlmostEqual(sl[1].ratio[-1], st.eo[50] / st.eo[30] * sell_f)
        self.assertAlmostEqual(sl[2].ratio[-1], st.eo[90] / st.eo[70] / buy_f * sell_f)


class SharedEnginesUnchanged(unittest.TestCase):
    """The round-8 book engine is imported, never edited: with the optional
    pieces off (and with a zero-size sleeve) it reproduces itself bit for bit."""

    def table(self):
        import sandbox_r8_book as b
        trades = [(2, 10, 5.0, "a"), (3, 12, -2.0, "b"), (11, 20, 3.0, "c"), (13, 25, 1.0, "d")]
        order = {}
        for i, t in enumerate(trades):
            order.setdefault(t[0], []).append(i)
        n = len(trades)
        return b, dict(es=np.array([t[0] for t in trades], int), xs=np.array([t[1] for t in trades], int),
                       ret=np.array([float(t[2]) for t in trades]), sid=np.array([t[3] for t in trades]),
                       lab=np.arange(n), order=order,
                       mtm_s={i: np.arange(t[0], t[1]) for i, t in enumerate(trades)},
                       mtm_u={i: np.zeros(t[1] - t[0]) for i, t in enumerate(trades)},
                       win=np.array(["ALL"] * n), raw=np.zeros(n), span=(2, 30))

    def test_no_sleeve_equals_zero_size_sleeve(self):
        b, T = self.table()
        ordv = 738000.0 + np.arange(40)
        base = b.run_daily(T, 2, ordv)
        sv = b.Sleeve(5, 14, 0.0, np.ones(10))
        zero = b.run_daily(T, 2, ordv, sleeves=[sv])
        for k in ("final", "cagr", "mdd", "mdd_mtm", "skip_slot", "skip_name"):
            self.assertEqual(base[k], zero[k], k)
        self.assertTrue(np.array_equal(base["eq"], zero["eq"]))

    def test_sleeve_is_funded_from_idle_cash_only(self):
        b, T = self.table()
        ordv = 738000.0 + np.arange(40)
        # one slot: the book is fully invested from session 2 to 10 -> no idle cash at 5
        T1 = dict(T)
        r = b.run_daily(T1, 1, ordv, sleeves=[b.Sleeve(5, 8, 0.30, np.full(4, 1.5))])
        self.assertEqual(r["sleeves"][0]["notional"], 0.0)
        # at session 15 the slot is free (first trade left, second left): cash is funded
        r2 = b.run_daily(T1, 8, ordv, sleeves=[b.Sleeve(15, 17, 0.30, np.full(3, 1.0))])
        self.assertGreater(r2["sleeves"][0]["notional"], 0.0)




class Judge(unittest.TestCase):
    def cell(self, rev, etf, dmdd, share=80.0):
        z = dict(p50=0.0)
        return dict(dcagr=dict(z, p50=rev), dmdd=dict(z, p50=dmdd), dcagr_share_pos=share)

    def test_t7_needs_positive_dcagr_and_mdd_within_2(self):
        def build(rev, etf, dmdd):
            res = {}
            for w in ("REC", "OLD"):
                res[w] = {}
                for k in (3, 5, 8):
                    res[w][k] = {"M1_rev": self.cell(rev, etf, dmdd), "M1_etf": self.cell(etf, 0, 0)}
            return res
        ok = bk.judge(build(3.0, 1.0, -1.5), ("M1",))["M1"]
        self.assertTrue(ok["T7"] and ok["T8"])
        self.assertFalse(bk.judge(build(-0.1, -1.0, -1.5), ("M1",))["M1"]["T7"])      # dCAGR <= 0
        self.assertFalse(bk.judge(build(3.0, 1.0, -2.5), ("M1",))["M1"]["T7"])        # MDD 2.5 deeper
        self.assertFalse(bk.judge(build(3.0, 5.0, -1.0), ("M1",))["M1"]["T8"])        # 0050 does better

    def test_one_failing_cell_fails_the_gate(self):
        res = {}
        for w in ("REC", "OLD"):
            res[w] = {k: {"M1_rev": self.cell(3.0, 1.0, 0.0), "M1_etf": self.cell(1.0, 0, 0)} for k in (3, 5, 8)}
        res["OLD"][8]["M1_rev"] = self.cell(-0.5, 1.0, 0.0)
        j = bk.judge(res, ("M1",))["M1"]
        self.assertFalse(j["T7"])
        self.assertFalse(j["T8"])


if __name__ == "__main__":
    unittest.main()
