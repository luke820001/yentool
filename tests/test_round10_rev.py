"""
Round 10 (BACKTEST_LOG section T): the monthly-revenue momentum sleeve as a
stand-alone portfolio (archive/research/sandbox_r10_rev.py). Synthetic revenue
and price arrays only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round10_rev -v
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

FEE, TAX = rv.FEE, rv.TAX


# ----------------------------------------------------------------- helpers
def month_list(a, b):
    return [rv.ym_str(i) for i in range(rv.ym_int(a), rv.ym_int(b) + 1)]


def revenue_frame(series):
    """series: {sid: (rev list, rev_ly list)} over 2018-01 ..; one row per month."""
    rows = []
    for sid, (r, ly) in series.items():
        for k, (a, bb) in enumerate(zip(r, ly)):
            rows.append(dict(ym=rv.ym_str(rv.ym_int("2018-01") + k), stock_id=sid, rev=a, rev_ly=bb))
    return pd.DataFrame(rows)


def base_series(n=30, ly=100.0):
    return [100.0] * n, [ly] * n


def make_market(T=80, N=4, price=100.0, vol=1e6, board=None, start="2020-01-01"):
    cal = [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, periods=T)]
    sids = ["%04d" % (1101 + i) for i in range(N)]
    O = np.full((T, N), price)
    C = np.full((T, N), price)
    V = np.full((T, N), vol)
    return cal, sids, O, C, V, (board if board is not None else ["TSE"] * N)


class RebalanceTiming(unittest.TestCase):
    def test_first_session_strictly_after_the_10th(self):
        cal = ["2020-02-07", "2020-02-10", "2020-02-11", "2020-02-12"]
        self.assertEqual(rv.rebalance_session(cal, "2020-02"), 2)          # the 10th is a session

    def test_10th_on_a_weekend(self):
        cal = ["2020-02-07", "2020-02-12", "2020-02-13"]                    # 8/9 weekend, 10/11 closed
        self.assertEqual(rv.rebalance_session(cal, "2020-02"), 1)
        cal2 = ["2020-02-07", "2020-02-11", "2020-02-12"]
        self.assertEqual(rv.rebalance_session(cal2, "2020-02"), 1)

    def test_calendar_end(self):
        self.assertIsNone(rv.rebalance_session(["2020-02-07", "2020-02-10"], "2020-02"))

    def test_plan_ends_where_the_month_completes(self):
        cal = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-01", "2019-06-20")]
        plan = rv.rebalance_plan(cal, "2019-02")
        self.assertEqual([p[0] for p in plan], ["2019-02", "2019-03", "2019-04", "2019-05", "2019-06"])
        self.assertTrue(all(cal[s] > p + "-10" for p, s in plan))


class SignalLegs(unittest.TestCase):
    def setUp(self):
        n = 30
        s = {}
        # A: passes all three legs at month index 20 (2019-09)
        a = [100.0] * n
        a[18], a[19], a[20] = 130.0, 140.0, 160.0
        s["1000"] = (a, [100.0] * n)
        # B: YoY only +10% at the latest month -> leg 1 fails
        b = [100.0] * n
        b[18], b[19], b[20] = 105.0, 108.0, 110.0
        s["1001"] = (b, [100.0] * n)
        # C: strong YoY and acceleration but a huge earlier 3-month sum -> leg 2 fails
        cc = [100.0] * n
        cc[12], cc[13], cc[14] = 1000.0, 1000.0, 1000.0
        cc[18], cc[19], cc[20] = 130.0, 140.0, 160.0
        s["1002"] = (cc, [100.0] * n)
        # D: latest YoY below the previous month's -> leg 3 fails
        d = [100.0] * n
        d[18], d[19], d[20] = 130.0, 200.0, 160.0
        s["1003"] = (d, [100.0] * n)
        # E: passes with a bigger three-month YoY than A
        e = [100.0] * n
        e[18], e[19], e[20] = 150.0, 180.0, 250.0
        s["1004"] = (e, [100.0] * n)
        self.rev = rv.Revenue.from_frame(revenue_frame(s))
        self.ym = rv.ym_str(rv.ym_int("2018-01") + 20)

    def idx(self, sid):
        return self.rev.sids.index(sid)

    def test_three_legs_separately(self):
        g = self.rev.signal(self.ym)
        i = self.idx
        self.assertTrue(g["leg1"][i("1000")] and g["leg2"][i("1000")] and g["leg3"][i("1000")])
        self.assertFalse(g["leg1"][i("1001")])
        self.assertTrue(g["leg1"][i("1002")] and g["leg3"][i("1002")])
        self.assertFalse(g["leg2"][i("1002")])
        self.assertTrue(g["leg1"][i("1003")] and g["leg2"][i("1003")])
        self.assertFalse(g["leg3"][i("1003")])
        self.assertEqual(sorted(self.rev.sids[x] for x in np.flatnonzero(g["qual"])), ["1000", "1004"])

    def test_threshold_moves_leg_one(self):
        a = self.idx("1000")                                      # YoY +60% at the latest month
        self.assertTrue(self.rev.signal(self.ym, thr=0.30)["leg1"][a])
        self.assertTrue(self.rev.signal(self.ym, thr=0.10)["leg1"][a])
        self.assertFalse(self.rev.signal(self.ym, thr=0.70)["leg1"][a])
        self.assertTrue(self.rev.signal(self.ym, thr=0.05)["leg1"][self.idx("1001")])   # +10% > +5%
        self.assertFalse(self.rev.signal(self.ym, thr=0.20)["leg1"][self.idx("1001")])

    def test_yoy_of_three_month_sum(self):
        g = self.rev.signal(self.ym)
        a = self.idx("1000")
        self.assertAlmostEqual(g["s3"][a], 430.0)
        self.assertAlmostEqual(g["yoy3"][a], 430.0 / 300.0 - 1.0)

    def test_ties_in_leg2_count_as_highest(self):
        s = {"1000": base_series()}
        r, ly = s["1000"]
        r[18], r[19], r[20] = 130.0, 140.0, 160.0
        r[10], r[11], r[12] = 130.0, 140.0, 160.0           # an equal earlier window
        rev = rv.Revenue.from_frame(revenue_frame({"1000": (r, ly)}))
        g = rev.signal(self.ym)
        self.assertTrue(g["leg2"][0])

    def test_needs_thirteen_months_of_history(self):
        # a stock whose rows start late has no 12 full windows
        full = base_series()
        r, ly = full
        r = [float("nan")] * 14 + r[14:]
        r[18], r[19], r[20] = 130.0, 140.0, 160.0
        ly = [float("nan")] * 14 + ly[14:]
        rev = rv.Revenue.from_frame(revenue_frame({"1000": (r, ly)}), months=month_list("2018-01", "2020-06"))
        g = rev.signal(self.ym)
        self.assertFalse(g["leg2"][0])
        self.assertFalse(g["qual"][0])


class NoLookAhead(unittest.TestCase):
    def build(self, plant=None):
        n = 30
        r, ly = base_series(n)
        r[18], r[19], r[20] = 130.0, 140.0, 160.0
        rev_s, ly_s = list(r), list(ly)
        if plant:
            for k, (a, bb) in plant.items():
                rev_s[k], ly_s[k] = a, bb
        return rv.Revenue.from_frame(revenue_frame({"1000": (rev_s, ly_s)}),
                                     months=month_list("2018-01", "2020-06"))

    def test_future_month_is_invisible(self):
        known = rv.ym_str(rv.ym_int("2018-01") + 20)
        clean = self.build().signal(known)
        # a planted spike in month 21 (the month AFTER the known one) and later
        dirty = self.build({21: (1e9, 1.0), 22: (1e9, 1.0), 25: (5.0, 1e9)}).signal(known)
        for key in clean:
            self.assertTrue(np.array_equal(clean[key], dirty[key], equal_nan=True), key)

    def test_rebalance_month_reads_the_previous_month_only(self):
        # rebalance in calendar month Y uses revenue month Y-1; planting a value
        # in month Y itself must not change the picks
        rebalance_ym = rv.ym_str(rv.ym_int("2018-01") + 21)          # 2019-10
        known = rv.prev_ym(rebalance_ym)                              # 2019-09 = index 20
        a = self.build().signal(known)
        b = self.build({21: (1e9, 1.0)}).signal(known)
        self.assertTrue(np.array_equal(a["qual"], b["qual"]))
        self.assertTrue(np.array_equal(a["yoy3"], b["yoy3"], equal_nan=True))

    def test_missing_row_is_not_filled_from_a_later_page(self):
        n = 30
        r, ly = base_series(n)
        r[18], r[19], r[20] = 130.0, 140.0, 160.0
        r[15] = float("nan")                       # no own row in month 15
        rev = rv.Revenue.from_frame(revenue_frame({"1000": (r, ly)}),
                                    months=month_list("2018-01", "2020-06"))
        known = rv.ym_str(rv.ym_int("2018-01") + 20)
        g = rev.signal(known)
        self.assertFalse(g["leg2"][0])             # a hole inside the 12 windows -> leg fails
        # and the later pages' rev_ly of month 27 (== month 15) did not patch it
        self.assertTrue(np.isnan(rev.X[12 + 15, 0]))


class RankingAndTopN(unittest.TestCase):
    def sig(self, yoy3, qual):
        return dict(yoy3=np.array(yoy3, float), qual=np.array(qual, bool))

    def test_rank_by_three_month_yoy_descending_top_n(self):
        s = self.sig([0.5, 0.9, 0.7, 0.8, 0.6], [1, 1, 1, 1, 1])
        self.assertEqual(rv.rank_picks(s, np.ones(5, bool), 3), [1, 3, 2])

    def test_ties_break_by_smaller_id(self):
        s = self.sig([0.5, 0.9, 0.9, 0.9], [1, 1, 1, 1])
        self.assertEqual(rv.rank_picks(s, np.ones(4, bool), 2), [1, 2])

    def test_only_qualifiers_and_eligible(self):
        s = self.sig([0.5, 0.9, 0.7, 0.8], [1, 1, 0, 1])
        el = np.array([1, 0, 1, 1], bool)
        self.assertEqual(rv.rank_picks(s, el, 10), [3, 0])

    def test_fewer_than_n_returns_what_qualifies(self):
        s = self.sig([0.5, 0.9], [1, 0])
        self.assertEqual(rv.rank_picks(s, np.ones(2, bool), 10), [0])
        self.assertEqual(rv.rank_picks(self.sig([0.5], [0]), np.ones(1, bool), 10), [])


class Eligibility(unittest.TestCase):
    def test_price_liquidity_bar_and_board(self):
        T, N = 60, 4
        cal, sids, O, C, V, board = make_market(T, N, board=["TSE", "TSE", "TSE", "OTC"])
        C[:, 1] = 8.0                       # close below NT$10
        O[:, 1] = 8.0
        V[:, 2] = 1000.0                    # traded value 100k a day: illiquid
        mk = rv.Market(cal, sids, O, C, V, board)
        r = 30
        ok = mk.eligible_price(r, otc_from=None)
        self.assertEqual(list(ok), [True, False, False, True])      # 1e6 x 100 = 1e8 a day
        self.assertEqual(list(mk.eligible_price(r, otc_from="2099-01-01")), [True, False, False, False])
        # no bar on the rebalance day
        mk.HAS[r, 0] = False
        self.assertFalse(mk.eligible_price(r, otc_from=None)[0])

    def test_threshold_is_30_million_over_twenty_sessions(self):
        cal, sids, O, C, V, board = make_market(60, 2)
        V[:, 0] = 300000.0                  # 100 x 300k = 30M exactly
        V[:, 1] = 299000.0
        mk = rv.Market(cal, sids, O, C, V, board)
        e = mk.eligible_price(30, otc_from=None)
        self.assertEqual(list(e), [True, False])

    def test_liquidity_uses_only_sessions_before_the_rebalance(self):
        cal, sids, O, C, V, board = make_market(60, 1)
        V[30, 0] = 1e12                      # a monster volume ON the rebalance day
        V[:30, 0] = 1000.0
        mk = rv.Market(cal, sids, O, C, V, board)
        self.assertFalse(mk.eligible_price(30, otc_from=None)[0])

    def test_needs_fifteen_bars_in_the_window(self):
        cal, sids, O, C, V, board = make_market(60, 1)
        mk = rv.Market(cal, sids, O, C, V, board)
        mk.HAS[10:25, 0] = False             # 15 of the 20 sessions 10..29 missing -> 5 bars
        mk2 = rv.Market(cal, sids, np.where(mk.HAS, O, np.nan), np.where(mk.HAS, C, np.nan), V, board)
        self.assertFalse(mk2.eligible_price(30, otc_from=None)[0])


class Simulation(unittest.TestCase):
    def market(self, T=70, N=4, **kw):
        cal, sids, O, C, V, board = make_market(T, N, **kw)
        return cal, sids, O, C, V, board

    def run_flat(self, picks, rebs, slip=0.0, fee=0.0, tax=0.0, n_slots=10, **kw):
        cal, sids, O, C, V, board = self.market()
        mk = rv.Market(cal, sids, O, C, V, board)
        return mk, rv.simulate(mk, rebs, picks, slip=slip, fee=fee, tax=tax, n_slots=n_slots, **kw)

    def test_equal_weight_and_cash_conservation(self):
        cal, sids, O, C, V, board = self.market()
        # prices rise differently; zero cost
        for k in range(len(cal)):
            C[k, 0] = 100 + k
            O[k, 0] = 100 + k
            C[k, 1] = 100 + 2 * k
            O[k, 1] = 100 + 2 * k
        mk = rv.Market(cal, sids, O, C, V, board)
        r = rv.simulate(mk, [10, 30, 50], [[0, 1], [0, 1]], slip=0, fee=0, tax=0, n_slots=4, log=True)
        buys = [e for e in r["events"] if e[2] == "buy"]
        self.assertEqual(len(buys), 2)
        # each bought notional = P / n_slots = 0.25 at the open of session 10
        for (_k, i, _a, s, px, sh) in buys:
            self.assertAlmostEqual(sh * px, 0.25)
        # equity at the first close = cash 0.5 + two 0.25 positions marked at close
        self.assertAlmostEqual(r["eq"][10], 0.5 + 0.25 * (110 / 110.0) + 0.25 * (120 / 120.0))
        # month 1: survivors untouched (no re-weighting): same shares
        self.assertEqual(r["n_buy"][1], 0)
        self.assertEqual(r["n_sell"][1], 0)
        self.assertEqual(r["n_keep"][1], 2)
        # P[1] is the value at the open of session 30 of the carried positions
        sh0 = 0.25 / 110.0
        sh1 = 0.25 / 120.0
        self.assertAlmostEqual(r["P"][1], 0.5 + sh0 * 130 + sh1 * 160)

    def test_costs_only_on_changes(self):
        picks = [[0, 1], [0, 1], [0, 2]]
        mk, r = self.run_flat(picks, [10, 25, 40, 60], slip=rv.SLIP, fee=FEE, tax=TAX, n_slots=10)
        buy_f = (1 + rv.SLIP) * (1 + FEE)
        sell_f = (1 - rv.SLIP) * (1 - FEE - TAX)
        # month 0: two buys of 0.1 each
        self.assertAlmostEqual(r["P"][1], 1.0 - 0.2 + 0.2 / buy_f)
        # month 1: nothing traded, flat prices -> no change at all
        self.assertEqual((r["n_buy"][1], r["n_sell"][1]), (0, 0))
        self.assertAlmostEqual(r["P"][2], r["P"][1])
        self.assertEqual(r["ret"][1], 0.0)
        # month 2: name 1 sold, name 2 bought; name 0 untouched
        self.assertEqual((r["n_buy"][2], r["n_sell"][2], r["n_keep"][2]), (1, 1, 1))
        v = 0.1 / buy_f                  # value of one old position (flat prices)
        cash_after_sell = (r["P"][2] - 2 * v) + v * sell_f
        amt = min(r["P"][2] / 10.0, cash_after_sell / 1.0)
        expect = (cash_after_sell - amt) + amt / buy_f + v
        self.assertAlmostEqual(r["P"][3], expect)

    def test_fewer_qualifiers_leave_cash(self):
        mk, r = self.run_flat([[0, 1, 2], []], [10, 30, 50], n_slots=10)
        self.assertAlmostEqual(r["eq"][10], 1.0)                 # nothing lost without costs
        self.assertEqual(r["n_hold"][0], 3)
        self.assertEqual(r["n_hold"][1], 0)                      # month 1 is cash
        self.assertAlmostEqual(r["P"][2], 1.0)

    def test_one_new_name_when_cash_is_short(self):
        cal, sids, O, C, V, board = self.market()
        C[:, 0] = O[:, 0] = np.linspace(100, 400, len(cal))      # survivor quadruples
        mk = rv.Market(cal, sids, O, C, V, board)
        r = rv.simulate(mk, [10, 40, 60], [[0], [0, 1]], slip=0, fee=0, tax=0, n_slots=2, log=True)
        # month 0 buys 0.5 of name 0; at session 40 equity is ~ 0.5 + 0.5 * price ratio
        P1 = r["P"][1]
        buys = [e for e in r["events"] if e[0] == 1 and e[2] == "buy"]
        self.assertEqual(len(buys), 1)
        # cash on hand is 0.5 (the survivor drifted up and is NOT trimmed); new size = min(P/2, 0.5)
        notional = buys[0][4] * buys[0][5]
        self.assertAlmostEqual(notional, min(P1 / 2.0, 0.5))
        self.assertLessEqual(notional, 0.5 + 1e-12)

    def test_missing_bar_exit_waits_for_the_next_open(self):
        cal, sids, O, C, V, board = self.market()
        mk0 = rv.Market(cal, sids, O, C, V, board)
        # name 1 has no bar on sessions 30..33 (halt); it is held from session 10 and
        # dropped at the rebalance on session 30
        for s in range(30, 34):
            O[s, 1] = np.nan
            C[s, 1] = np.nan
        O[34, 1] = 90.0
        C[34, 1] = 90.0
        mk = rv.Market(cal, sids, O, C, V, board)
        r = rv.simulate(mk, [10, 30, 50], [[0, 1], [0]], slip=0, fee=0, tax=0, n_slots=10, log=True)
        late = [e for e in r["events"] if e[2] == "sell_late"]
        self.assertEqual(len(late), 1)
        self.assertEqual(late[0][3], 34)                         # the next session with a bar
        self.assertAlmostEqual(late[0][4], 90.0)
        # until the sale it is marked at its last close (100) -> equity 1.0 flat
        self.assertAlmostEqual(r["eq"][31], 1.0)
        self.assertLess(r["eq"][35], 1.0)                        # the 90 open realised

    def test_vanished_name_exits_at_its_last_close(self):
        cal, sids, O, C, V, board = self.market()
        for s in range(25, len(cal)):
            O[s, 1] = np.nan
            C[s, 1] = np.nan
        C[24, 1] = 50.0
        O[24, 1] = 50.0
        mk = rv.Market(cal, sids, O, C, V, board)
        a = rv.simulate(mk, [10, 30, 50], [[1], []], slip=0, fee=0, tax=0, n_slots=10, log=True)
        sells = [e for e in a["events"] if e[2] == "sell_dead"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0][3], 29)                        # the close before the rebalance
        self.assertAlmostEqual(sells[0][4], 50.0)
        z = rv.simulate(mk, [10, 30, 50], [[1], []], slip=0, fee=0, tax=0, n_slots=10, dead_loss=1.0)
        self.assertAlmostEqual(z["P"][2], a["P"][2] - 0.1 * 0.5)  # the 0.1 position (worth 0.05) is gone

    def test_gate_closed_month_is_cash_and_costs_the_sale(self):
        mk, r = self.run_flat([[0, 1], [], [0]], [10, 25, 40, 60], slip=rv.SLIP, fee=FEE, tax=TAX)
        self.assertEqual(r["n_hold"][1], 0)
        self.assertLess(r["ret"][1], 0.0)                        # only the sale cost
        self.assertEqual(r["ret"][2] <= 0.0, True)


class Benchmarks(unittest.TestCase):
    def test_random_draws_only_from_the_months_eligible_set(self):
        st = rv.Study.__new__(rv.Study)
        st.K = 4
        st.elig = [np.array([1, 1, 0, 0, 1, 0, 1, 1, 1, 1, 1, 1, 1, 1], bool),
                   np.zeros(14, bool),
                   np.array([0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], bool),
                   np.ones(14, bool)]
        draws = st.b1_picks(draws=30, n=5, seed=11)
        self.assertEqual(len(draws), 30)
        for row in draws:
            for k, p in enumerate(row):
                self.assertTrue(set(p) <= set(np.flatnonzero(st.elig[k]).tolist()))
                self.assertEqual(len(p), min(5, int(st.elig[k].sum())))
                self.assertEqual(len(set(p)), len(p))
        self.assertEqual(draws[0][1], [])
        # not the same draw twice
        self.assertNotEqual(draws[0][3], draws[1][3])

    def test_b0_open_to_open(self):
        cal, sids, O, C, V, board = make_market(60, 1)
        mk = rv.Market(cal, sids, O, C, V, board)
        eo = 100.0 * np.cumprod(np.full(60, 1.002))
        ec = eo * 1.001
        b0 = rv.b0_run(mk, eo, ec, [5, 25, 45])
        self.assertAlmostEqual(b0["ret"][0], eo[25] / eo[5] - 1.0)
        self.assertAlmostEqual(b0["ret"][1], eo[45] / eo[25] - 1.0)
        self.assertAlmostEqual(b0["eq"][5], ec[5] / eo[5])


class Statistics(unittest.TestCase):
    def test_cagr_and_mdd(self):
        self.assertAlmostEqual(rv.cagr_pct([0.1, 0.1], 2.0), 10.0)
        self.assertAlmostEqual(rv.mdd_pct([1.0, 2.0, 1.0, 1.5]), -50.0)

    def test_halves_by_rebalance_month(self):
        yms = ["2022-11", "2022-12", "2023-01", "2023-02"]
        self.assertEqual(rv.half_slices(yms)["H1"], (0, 2))
        self.assertEqual(rv.half_slices(yms)["H2"], (2, 4))

    def test_per_year_excess_sums_to_total(self):
        yms = ["2020-01", "2020-02", "2021-01"]
        s = np.array([0.1, 0.0, 0.2])
        b = np.array([0.0, 0.0, 0.1])
        py = rv.per_year_excess(yms, s, b)
        self.assertAlmostEqual(sum(py.values()), np.log(1.1) + np.log(1.2) - np.log(1.1))

    def test_gates_each_toggle(self):
        base = dict(
            stats={h: dict(sleeve=dict(cagr=20.0, mdd=-20.0), b0=dict(cagr=10.0, mdd=-18.0))
                   for h in ("H1", "H2", "ALL")},
            months_beating={"H1": 60.0, "H2": 55.0, "ALL": 57.0}, excess_ci_pct=[0.1, 2.0],
            b1={"H1": dict(p95=15.0), "H2": dict(p95=15.0)},
            neighbours={n: dict(cagr=12.0) for n in ("N5", "N20", "YOY10", "YOY30")},
            total_excess_log=1.0, per_year_share={"2020": 0.4, "2021": 0.6 - 0.2, "2022": 0.2})
        g = rv.gates_standalone(base)
        self.assertEqual([g[k] for k in ("T1", "T2", "T3", "T4", "T5", "T6")], [True] * 6)
        bad = dict(base)
        bad["stats"] = {h: dict(sleeve=dict(cagr=20.0 if h == "H1" else 5.0, mdd=-30.0),
                                b0=dict(cagr=10.0, mdd=-18.0)) for h in ("H1", "H2", "ALL")}
        g = rv.gates_standalone(bad)
        self.assertFalse(g["T1"])                       # H2 CAGR below B0
        self.assertFalse(g["T2"])                       # 12 points deeper
        self.assertFalse(g["T3"])
        bad2 = dict(base, excess_ci_pct=[-0.1, 2.0])
        self.assertFalse(rv.gates_standalone(bad2)["T4"])
        bad3 = dict(base, per_year_share={"2020": 0.6, "2021": 0.4})
        self.assertFalse(rv.gates_standalone(bad3)["T6"])
        bad4 = dict(base, neighbours={n: dict(cagr=12.0 if n != "N20" else 9.0)
                                      for n in ("N5", "N20", "YOY10", "YOY30")})
        self.assertFalse(rv.gates_standalone(bad4)["T5"])


class GateSeries(unittest.TestCase):
    def test_undefined_before_the_sixtieth_row(self):
        dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-01", periods=100)]
        close = list(np.linspace(100, 200, 100))
        risk, defined = rv.risk_on_from_closes(dates, dates, close)
        self.assertFalse(defined[58])
        self.assertTrue(defined[59])
        self.assertTrue(risk[80])                       # a steady rise is risk-on
        self.assertFalse(risk[10])


if __name__ == "__main__":
    unittest.main()
