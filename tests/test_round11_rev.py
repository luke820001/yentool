"""
Round 11 (BACKTEST_LOG section U): the low-turnover revenue sleeve
(archive/research/sandbox_r11_rev.py, sandbox_r11_diag.py). Synthetic arrays
only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round11_rev -v
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import sandbox_r10_rev as r10  # noqa: E402
import sandbox_r11_rev as r11  # noqa: E402
import sandbox_r11_diag as dg  # noqa: E402

FEE, TAX, SLIP = r10.FEE, r10.TAX, r10.SLIP


class FakeStudy(object):
    """The attributes of round 10's Study that round 11 reads, on synthetic
    arrays. Months are 20 sessions apart; K months plus the end boundary."""

    def __init__(self, T=330, N=60, K=14, seed=1, flat=False, gate=None, gate_first=2):
        cal = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2019-01-02", periods=T)]
        sids = ["%04d" % (1101 + i) for i in range(N)]
        rng = np.random.default_rng(seed)
        if flat:
            O = np.full((T, N), 100.0)
            C = np.full((T, N), 100.0)
        else:
            O = 100.0 * np.cumprod(1 + rng.normal(0.0005, 0.012, (T, N)), axis=0)
            C = O * (1 + rng.normal(0, 0.003, (T, N)))
        V = np.full((T, N), 1e6)
        self.mkt = r10.Market(cal, sids, O, C, V, ["TSE"] * N)
        self.K = K
        self.rebs_all = [10 + 20 * k for k in range(K + 1)]
        self.yms_all = [r10.ym_str(r10.ym_int("2019-02") + k) for k in range(K + 1)]
        self.known = [r10.prev_ym(y) for y in self.yms_all[:K]]
        self.eo = O[:, 0].copy()
        self.ec = C[:, 0].copy()
        self.elig = [np.ones(N, bool) for _ in range(K)]
        yoy = [100.0 - np.arange(N) + rng.normal(0, 3, N) for _ in range(K)]
        self.sigs = {0.2: [dict(yoy3=y, qual=np.ones(N, bool), yoy=y, yoy_prev=y, s3=y) for y in yoy]}
        self.gate_open = np.array([True] * K if gate is None else gate, bool)
        self._gate_first = gate_first
        self.risk = np.ones(T, bool)
        self.defined = np.ones(T, bool)

    def first_k(self, gated):
        return self._gate_first if gated else 0

    def set_ranking(self, k, order, qual=None):
        """Month k's ranking = `order` (best first); names not listed get the
        worst keys."""
        N = self.mkt.N
        y = np.full(N, -1000.0) - np.arange(N)
        for r, i in enumerate(order):
            y[i] = 1000.0 - r
        self.sigs[0.2][k]["yoy3"] = y
        q = np.ones(N, bool) if qual is None else np.asarray(qual, bool)
        self.sigs[0.2][k]["qual"] = q


def spec3(**kw):
    return r11.Spec(every=3, n=20, **kw)


# =================================================================== parity
class ParityWithRound10(unittest.TestCase):
    def test_monthly_stateless_settings_reproduce_round10_bit_for_bit(self):
        for gated, mode in ((False, "block"), (True, "sell_all")):
            st = FakeStudy(seed=3, gate=[True, False, True, True, False, True, True, True, False, True, True, True, True, True])
            spec = r11.Spec(every=1, n=10, keep_rank=10, gated=gated, gate_mode=mode)
            k0 = st.first_k(gated)
            ours = r11.run_sched(st, spec, 0, k0=k0)
            picks = [r10.rank_picks(st.sigs[0.2][k], st.elig[k], 10) for k in range(st.K)]
            if gated:
                picks = [p if st.gate_open[k] else [] for k, p in enumerate(picks)]
            ref = r10.simulate(st.mkt, st.rebs_all[k0:], picks[k0:], slip=SLIP, n_slots=10)
            self.assertTrue(np.array_equal(ours["ret"], ref["ret"]))
            self.assertTrue(np.array_equal(ours["P"], ref["P"]))
            self.assertTrue(np.array_equal(ours["eq"], ref["eq"], equal_nan=True))
            self.assertTrue(np.array_equal(ours["n_buy"], ref["n_buy"]))
            self.assertTrue(np.array_equal(ours["n_keep"], ref["n_keep"]))

    def test_keep_rank_equal_to_n_keeps_exactly_the_top_n(self):
        # no hysteresis: the target is always the top n, whatever is held
        st = FakeStudy(seed=4)
        spec = r11.Spec(every=1, n=10, keep_rank=10)
        run = r11.run_sched(st, spec, 0, log=True)
        for sn in run["snaps"]:
            k = sn["k"]
            self.assertEqual(sn["target"], sorted(r10.rank_picks(st.sigs[0.2][k], st.elig[k], 10)))


# ============================================================== keep rule
class KeepRule(unittest.TestCase):
    def setUp(self):
        self.st = FakeStudy(flat=True)
        N = self.st.mkt.N
        # month 0: names 0..59 ranked by index; the sleeve buys names 0..19
        self.st.set_ranking(0, list(range(N)))
        # month 3: a hand-built ranking
        top15 = [0, 1, 2, 4, 6, 8, 10, 12, 13, 14, 15, 16, 17, 18, 19]
        mid = list(range(20, 44))                       # 24 names -> ranks 16..39
        order = top15 + mid + [9, 11] + [44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 5]
        self.order = order
        self.assertEqual(order.index(9) + 1, 40)
        self.assertEqual(order.index(11) + 1, 41)
        qual = np.ones(N, bool)
        qual[3] = False                                  # name 3 loses a leg
        self.st.set_ranking(3, order, qual)
        self.st.elig[3][7] = False                       # name 7 no longer eligible (e.g. illiquid)
        self.spec = spec3()
        self.decide = r11.signal_decider(self.st, self.spec, 0)

    def test_first_rebalance_buys_the_top_twenty(self):
        t0 = self.decide(0, [])
        self.assertEqual(t0, list(range(20)))

    def test_kept_only_if_eligible_qualifying_and_rank_within_40(self):
        held = list(range(20))
        t = self.decide(3, held)
        s = set(t)
        self.assertNotIn(3, s)                           # not a qualifier any more
        self.assertNotIn(7, s)                           # not eligible
        self.assertIn(9, s)                              # rank exactly 40 is kept
        self.assertNotIn(11, s)                          # rank 41 is sold
        self.assertNotIn(5, s)                           # rank far beyond 40 is sold
        for i in (0, 1, 2, 4, 6, 8, 10, 12, 13, 14, 15, 16, 17, 18, 19):
            self.assertIn(i, s)

    def test_empty_seats_are_filled_from_the_top_skipping_held_names(self):
        t = self.decide(3, list(range(20)))
        self.assertEqual(len(t), 20)
        # 16 kept (15 + name 9); the 4 new ones are the first four ranks that are not held
        new = [i for i in t if i >= 20]
        self.assertEqual(sorted(new), [20, 21, 22, 23])
        # the list is in rank order (round 10's order of picks)
        self.assertEqual(t, [i for i in self.order if i in set(t)])

    def test_fewer_qualifiers_than_seats_leave_cash(self):
        st = FakeStudy(flat=True)
        qual = np.zeros(st.mkt.N, bool)
        qual[:7] = True
        st.set_ranking(0, list(range(60)), qual)
        t = r11.signal_decider(st, spec3(), 0)(0, [])
        self.assertEqual(t, list(range(7)))

    def test_held_name_without_a_bar_is_not_eligible_hence_sold(self):
        st = FakeStudy(flat=True)
        st.set_ranking(0, list(range(60)))
        st.elig[3] = st.elig[3].copy()
        st.elig[3][5] = False                            # eligibility needs a bar on the day
        t = r11.signal_decider(st, spec3(), 0)(3, [5, 6])
        self.assertNotIn(5, t)
        self.assertIn(6, t)

    def test_gate_closed_sells_failures_keeps_the_rest_and_buys_nothing(self):
        st = FakeStudy(flat=True, gate=[True] * 14)
        st.set_ranking(3, self.order, np.where(np.arange(60) == 3, False, True))
        st.gate_open[3] = False
        spec = spec3(gated=True)
        t = r11.signal_decider(st, spec, 0)(3, list(range(20)))
        kept = set([0, 1, 2, 4, 6, 8, 10, 12, 13, 14, 15, 16, 17, 18, 19] + [9])
        self.assertEqual(set(t), kept)                   # 3, 5, 7 and 11 fail the keep rule; nobody new
        # the 'sell_all' mode of round 10's M2 sells everything on a closed gate
        spec2 = r11.Spec(every=1, n=10, keep_rank=10, gated=True, gate_mode="sell_all")
        self.assertEqual(r11.signal_decider(st, spec2, 0)(3, list(range(20))), [])


# ============================================================== simulator
class Simulation(unittest.TestCase):
    def test_new_buys_sized_equity_over_n_capped_by_cash_kept_untouched_and_free(self):
        st = FakeStudy(flat=True)
        mk = st.mkt
        buy_f = (1 + SLIP) * (1 + FEE)
        sell_f = (1 - SLIP) * (1 - FEE - TAX)
        plan = {0: list(range(20)), 3: list(range(2, 22))}      # drop 0, 1 ; add 20, 21
        trade = np.array([True, False, False, True, False, False])
        rebs = st.rebs_all[:7]
        run = r11.simulate_sched(mk, rebs, trade, lambda j, held: plan[j], 20, slip=SLIP, fee=FEE, tax=TAX, log=True)
        ev = run["events"]
        shares0 = {e[1]: e[5] for e in ev if e[0] == 0 and e[2] == "buy"}
        self.assertEqual(len(shares0), 20)
        for sh in shares0.values():
            self.assertAlmostEqual(sh * 100.0 * buy_f, 1.0 / 20)
        # month 3: sells 0 and 1 (cost), buys 20 and 21; the other 18 are not traded at all
        k3 = [e for e in ev if e[0] == 3]
        self.assertEqual(sorted((e[1], e[2]) for e in k3), [(0, "sell"), (1, "sell"), (20, "buy"), (21, "buy")])
        P3 = run["P"][3]
        self.assertAlmostEqual(P3, 20 * (1.0 / 20) / buy_f)     # flat prices: only the buy cost so far
        cash3 = 2 * shares0[0] * 100.0 * sell_f
        want = min(P3 / 20, cash3 / 2)
        self.assertLess(cash3 / 2, P3 / 20)                     # the cash cap binds
        for e in k3:
            if e[2] == "buy":
                self.assertAlmostEqual(e[5] * 100.0 * buy_f, want)
        # kept names: same share count, never an event after month 0
        for i in range(2, 20):
            self.assertEqual([e for e in ev if e[1] == i and e[0] > 0], [])
        self.assertEqual(run["n_keep"][3], 18)
        self.assertEqual((run["n_buy"][3], run["n_sell"][3]), (2, 2))

    def test_no_trades_between_rebalances_and_no_cost_there(self):
        st = FakeStudy(seed=9)
        run = r11.run_sched(st, spec3(), 0, log=True)
        trade_months = {j for j in range(len(run["ret"])) if j % 3 == 0}
        self.assertEqual({e[0] for e in run["events"]} <= trade_months, True)
        for j in range(len(run["ret"])):
            if j not in trade_months:
                self.assertEqual((run["n_buy"][j], run["n_sell"][j]), (0, 0))
                self.assertEqual(run["traded"][j], 0.0)
                self.assertFalse(run["trade"][j])
                # the month's return is pure price movement of the held names
                self.assertEqual(run["n_hold"][j], run["n_hold"][j - 1] if j else 0)

    def test_valuation_months_use_the_open_of_the_held_names(self):
        st = FakeStudy(seed=11)
        mk = st.mkt
        trade = np.array([True, False, False])
        rebs = st.rebs_all[:4]
        run = r11.simulate_sched(mk, rebs, trade, lambda j, held: [0, 1], 10, slip=0, fee=0, tax=0, log=True)
        sh = {e[1]: e[5] for e in run["events"]}
        want = 0.8 + sum(sh[i] * mk.OPEN[rebs[1], i] for i in (0, 1))
        self.assertAlmostEqual(run["P"][1], want)

    def test_cash_conserved_and_rechain_by_hand_matches(self):
        for gated in (False, True):
            st = FakeStudy(seed=5, gate=[True, True, False, True, True, False, True, True, True, False, True, True, True, True])
            spec = spec3(gated=gated)
            for ph in r11.PHASES:
                run = r11.run_sched(st, spec, ph, log=True)
                dump = r11.holdings_dump(st, run, "t")
                eq, nb = dg.replay_from_dump(st, dump, spec.n)
                self.assertLess(float(np.max(np.abs(eq - run["P"]))), 1e-12)
                self.assertEqual(nb, 0)

    def test_zero_cost_flat_prices_keep_equity_at_one(self):
        st = FakeStudy(flat=True)
        run = r11.run_sched(st, spec3(), 0, slip=0, fee=0, tax=0)
        self.assertTrue(np.allclose(run["P"], 1.0))
        self.assertTrue(np.allclose(run["eq"][np.isfinite(run["eq"])], 1.0))

    def test_stale_price_of_a_halted_kept_name_is_the_last_close(self):
        st = FakeStudy(flat=True)
        mk = st.mkt
        # name 0 has no bar in sessions 30..49 (halted over the whole of month 1); price 100 -> 80 before
        O = mk.OPEN.copy()
        C = mk.CLOSE.copy()
        V = np.full(O.shape, 1e6)
        C[25:30, 0] = 80.0
        O[25:30, 0] = 80.0
        O[30:50, 0] = np.nan
        C[30:50, 0] = np.nan
        V[30:50, 0] = np.nan
        mk2 = r10.Market(mk.cal, mk.sids, O, C, V, mk.board)
        trade = np.array([True, False, False])
        rebs = [10, 30, 50, 70]
        run = r11.simulate_sched(mk2, rebs, trade, lambda j, held: [0, 1], 10, slip=0, fee=0, tax=0, log=True)
        sh0 = [e[5] for e in run["events"] if e[1] == 0][0]
        sh1 = [e[5] for e in run["events"] if e[1] == 1][0]
        # P at the open of session 30: name 0 marked at the previous close 80, not at 100
        self.assertAlmostEqual(run["P"][1], 0.8 + sh0 * 80.0 + sh1 * 100.0)


# ============================================================ phases / gate
class Phases(unittest.TestCase):
    def test_three_phases_rebalance_on_their_own_months(self):
        st = FakeStudy()
        for ph, first in ((0, "2019-02"), (1, "2019-03"), (2, "2019-04")):
            run = r11.run_sched(st, spec3(), ph, daily=False)
            self.assertEqual(run["yms"][0], first)
            months = [run["yms"][j] for j in range(len(run["ret"])) if run["trade"][j]]
            idx = [r10.ym_int(m) for m in months]
            self.assertTrue(all(b - a == 3 for a, b in zip(idx, idx[1:])))
            self.assertEqual(months[0], first)

    def test_gated_phase_starts_on_the_lattice_at_or_after_the_first_defined_gate(self):
        st = FakeStudy(gate_first=11)                   # the gate is defined from month index 11 (= 2020-01)
        firsts = {ph: r11.start_index(st, spec3(gated=True), ph) for ph in r11.PHASES}
        self.assertEqual(firsts, {0: 12, 1: 13, 2: 11})
        self.assertEqual([st.yms_all[k] for k in (12, 13, 11)], ["2020-02", "2020-03", "2020-01"])
        self.assertEqual({ph: r11.start_index(st, spec3(), ph) for ph in r11.PHASES}, {0: 0, 1: 1, 2: 2})

    def test_neighbour_specs(self):
        nb = r11.neighbour_specs(False)
        self.assertEqual((nb["N10"].n, nb["N10"].keep_rank, nb["N10"].every), (10, 20, 3))
        self.assertEqual((nb["N30"].n, nb["N30"].keep_rank), (30, 60))
        self.assertEqual((nb["EVERY2"].every, nb["EVERY2"].keep_rank), (2, 40))
        self.assertEqual((nb["EVERY6"].every, nb["EVERY6"].keep_rank), (6, 40))
        self.assertEqual((nb["NOHYST"].n, nb["NOHYST"].keep_rank, nb["NOHYST"].every), (20, 20, 3))
        self.assertTrue(all(s.gated for s in r11.neighbour_specs(True).values()))

    def test_median_helper(self):
        self.assertEqual(r11.median_of([3.0, 1.0, 2.0]), 2.0)
        self.assertEqual(r11.median_of([4.0, 1.0]), 2.5)


# ============================================================ look-ahead
class NoLookAheadInTheKeepDecision(unittest.TestCase):
    def test_future_revenue_cannot_change_the_full_ranking(self):
        n = 30
        rows = []
        rng = np.random.default_rng(2)
        for s in range(12):
            base = 100.0 + rng.normal(0, 5, n)
            ly = np.full(n, 100.0)
            base[18:21] = [130 + 4 * s, 140 + 5 * s, 160 + 6 * s]
            for k in range(n):
                rows.append(dict(ym=r10.ym_str(r10.ym_int("2018-01") + k), stock_id="%04d" % (1000 + s),
                                 rev=float(base[k]), rev_ly=float(ly[k])))
        df = pd.DataFrame(rows)
        months = [r10.ym_str(r10.ym_int("2018-01") + k) for k in range(n)]
        rev = r10.Revenue.from_frame(df, months=months)
        known = months[20]
        clean = r10.rank_picks(rev.signal(known), np.ones(12, bool), 10 ** 9)
        REV, RLY = rev.REV.copy(), rev.RLY.copy()
        REV[21:] = 1e9 * rng.random(REV[21:].shape)
        RLY[21:] = 1.0
        dirty = r10.Revenue(rev.months, rev.sids, REV, RLY)
        self.assertEqual(r10.rank_picks(dirty.signal(known), np.ones(12, bool), 10 ** 9), clean)
        self.assertGreater(len(clean), 3)


# ================================================================ B1
class RandomBenchmark(unittest.TestCase):
    def setUp(self):
        self.st = FakeStudy(flat=True)
        self.st.elig[2] = np.ones(60, bool)
        self.st.elig[2][50:] = False                     # names 50.. are not in the month's universe

    def decide(self, rates, k=2, held=None, spec=None, seed=0):
        spec = spec or spec3()
        rng = np.random.default_rng(seed)
        dec = r11.random_decider(self.st, spec, 0, rates, rng)
        return dec(k, list(range(20)) if held is None else held)

    def test_kept_count_follows_the_real_keep_rate_and_fill_is_fresh_and_eligible(self):
        rates = np.zeros(14)
        rates[2] = 0.25
        t = self.decide(rates)
        held = set(range(20))
        kept = [i for i in t if i in held]
        fresh = [i for i in t if i not in held]
        self.assertEqual(len(kept), 5)
        self.assertEqual(len(t), 20)
        self.assertEqual(len(set(t)), 20)
        self.assertTrue(all(20 <= i < 50 for i in fresh))   # never held, always in the month's universe

    def test_rate_extremes_and_rounding(self):
        r = np.zeros(14)
        self.assertEqual([i for i in self.decide(r) if i < 20], [])      # keep nothing
        r[2] = 1.0
        self.assertEqual(sorted(self.decide(r)), list(range(20)))        # keep all -> nothing to fill
        r[2] = 0.25
        t = self.decide(r, held=list(range(10)))                         # 2.5 -> 3 (half up)
        self.assertEqual(len([i for i in t if i < 10]), 3)

    def test_closed_gate_buys_nothing(self):
        st = FakeStudy(flat=True, gate=[True] * 14)
        st.gate_open[2] = False
        rates = np.full(14, 0.5)
        dec = r11.random_decider(st, spec3(gated=True), 0, rates, np.random.default_rng(1))
        t = dec(2, list(range(20)))
        self.assertEqual(len(t), 10)
        self.assertTrue(set(t) <= set(range(20)))

    def test_real_keep_rate_is_kept_over_held_before_on_trade_months(self):
        st = FakeStudy(seed=6)
        run = r11.run_sched(st, spec3(), 0, daily=False)
        rates = r11.keep_rates(run)
        for j in range(len(run["ret"])):
            if run["trade"][j] and run["n_before"][j]:
                self.assertAlmostEqual(rates[j], run["n_keep"][j] / run["n_before"][j])
            else:
                self.assertEqual(rates[j], 0.0)
        tot_keep = sum(run["n_keep"][j] for j in range(len(rates)) if run["trade"][j] and run["n_before"][j])
        tot_held = sum(run["n_before"][j] for j in range(len(rates)) if run["trade"][j] and run["n_before"][j])
        self.assertAlmostEqual(r11.overall_keep_rate(run), tot_keep / tot_held)

    def test_b1_run_is_deterministic_and_keeps_the_real_rate(self):
        st = FakeStudy(seed=8)
        spec = spec3()
        real = r11.run_sched(st, spec, 0, daily=False)
        rates = r11.keep_rates(real)
        halves = r10.half_slices(real["yms"])
        a = r11.b1_cagrs(st, spec, 0, rates, real["k0"], real["rebs"], real["yms"], halves, draws=6)
        b = r11.b1_cagrs(st, spec, 0, rates, real["k0"], real["rebs"], real["yms"], halves, draws=6)
        self.assertEqual(a, b)
        # one random draw by hand: the kept counts equal round(rate x held)
        rng = np.random.default_rng(3)
        rd = r11.run_sched(st, spec, 0, daily=False, k0=real["k0"],
                           decider=lambda kk: r11.random_decider(st, spec, kk, rates, rng))
        for j in range(len(rd["ret"])):
            if rd["trade"][j] and rd["n_before"][j]:
                self.assertEqual(rd["n_keep"][j], int(np.floor(rates[j] * rd["n_before"][j] + 0.5)))


# ============================================================ statistics
class Gates(unittest.TestCase):
    def phase(self, c1=20.0, c2=22.0, b=10.0, mdd=-20.0):
        st = {h: dict(sleeve=dict(cagr=(c1 if h == "H1" else c2), mdd=mdd), b0=dict(cagr=b, mdd=-18.0))
              for h in ("H1", "H2")}
        st["ALL"] = dict(sleeve=dict(cagr=21.0, mdd=mdd), b0=dict(cagr=b, mdd=-18.0))
        return dict(stats=st, months_beating={"H1": 60.0, "H2": 55.0, "ALL": 57.0}, excess_ci_pct=[0.1, 2.0],
                    b1={"H1": dict(p95=15.0), "H2": dict(p95=15.0)}, total_excess_log=1.0,
                    per_year_share={"2020": 0.4, "2021": 0.4, "2022": 0.2},
                    sweep={k: {"ALL": 21.0} for k in ("zero_cost", "slip0", "slip0.10", "slip0.25", "slip0.50")},
                    sweep_b0={"ALL": 10.0})

    def nb(self, wins=5):
        return {k: dict(beats=(i < wins)) for i, k in enumerate(("N10", "N30", "EVERY2", "EVERY6", "NOHYST"))}

    def test_all_pass(self):
        g = r11.gates_u(self.phase(), self.phase(), self.nb())
        self.assertTrue(all(g[k] for k in ("U1", "U2", "U3", "U4", "U5", "U6")))
        self.assertFalse(g["U9_cost_fragile"])

    def test_each_gate_can_fail(self):
        base = self.phase()
        worse = self.phase(c2=5.0)
        self.assertFalse(r11.gates_u(worse, base, self.nb())["U1"])
        lowworst = self.phase()
        lowworst["stats"]["ALL"]["sleeve"]["cagr"] = 5.0
        self.assertFalse(r11.gates_u(base, lowworst, self.nb())["U1"])
        self.assertFalse(r11.gates_u(self.phase(mdd=-30.0), base, self.nb())["U2"])
        b3 = self.phase()
        b3["b1"]["H2"]["p95"] = 30.0
        self.assertFalse(r11.gates_u(b3, base, self.nb())["U3"])
        b4 = self.phase()
        b4["excess_ci_pct"] = [-0.2, 2.0]
        self.assertFalse(r11.gates_u(b4, base, self.nb())["U4"])
        self.assertTrue(r11.gates_u(base, base, self.nb(4))["U5"])
        self.assertFalse(r11.gates_u(base, base, self.nb(3))["U5"])
        b6 = self.phase()
        b6["per_year_share"] = {"2020": 0.6, "2021": 0.4}
        self.assertFalse(r11.gates_u(b6, base, self.nb())["U6"])
        b6b = self.phase()
        b6b["total_excess_log"] = -0.1
        self.assertFalse(r11.gates_u(b6b, base, self.nb())["U6"])

    def test_cost_fragile_marker_fails_u1(self):
        p = self.phase()
        p["sweep"] = {"zero_cost": {"ALL": 14.0}, "slip0": {"ALL": 12.0}, "slip0.10": {"ALL": 11.0},
                      "slip0.25": {"ALL": 9.0}, "slip0.50": {"ALL": 7.0}}
        self.assertTrue(r11.cost_fragile(p))
        g = r11.gates_u(p, p, self.nb())
        self.assertFalse(g["U1"])
        self.assertTrue(g["U9_cost_fragile"])

    def test_pick_phases_median_and_worst_by_full_cagr(self):
        res = {0: dict(stats={"ALL": dict(sleeve=dict(cagr=28.0))}),
               1: dict(stats={"ALL": dict(sleeve=dict(cagr=23.0))}),
               2: dict(stats={"ALL": dict(sleeve=dict(cagr=17.0))})}
        self.assertEqual(r11.pick_phases(res), (1, 2))


class Diagnostics(unittest.TestCase):
    def test_positions_and_gaps_from_the_event_log(self):
        st = FakeStudy(seed=12)
        run = r11.run_sched(st, spec3(), 0, log=True)
        pos = r11.positions_from_events(st, run)
        n_buys = sum(1 for e in run["events"] if e[2] == "buy")
        self.assertEqual(len(pos), n_buys)                        # every round trip, open ones included
        g = r11.buy_gaps(st, run)
        self.assertEqual(g["buys"], n_buys)
        c = r11.concentration(pos)
        self.assertEqual(c["n"], n_buys)

    def test_keep_rule_audit_finds_no_violation_on_a_synthetic_run(self):
        for gated in (False, True):
            st = FakeStudy(seed=13)
            spec = spec3(gated=gated)
            run = r11.run_sched(st, spec, 0, log=True)
            dump = r11.holdings_dump(st, run, "t")
            self.assertEqual(dg.audit_keep_rule(st, spec, run, dump), [])


@unittest.skipUnless(os.environ.get("R11_REAL_PARITY") == "1" and os.path.exists(r10.PRICES_DB)
                     and os.path.exists(r10.REVENUE_DB),
                     "opt-in (needs the gitignored research data, ~20 s): R11_REAL_PARITY=1")
class RealDataParity(unittest.TestCase):
    def test_round10_m1_headline_through_the_round11_code_path(self):
        st = r10.build_study()
        out = r11.parity(st)
        self.assertTrue(out["M1"]["identical_returns"] and out["M1"]["identical_equity"])
        self.assertTrue(out["M2"]["identical_returns"])
        self.assertAlmostEqual(out["M1"]["cagr"], 20.77, places=2)
        self.assertAlmostEqual(out["M1"]["b0_cagr"], 27.7, places=1)


if __name__ == "__main__":
    unittest.main()
