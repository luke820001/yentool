"""
Round 9, R9-2 (BACKTEST_LOG section S): slot eviction when the book is full
(archive/research/sandbox_r9_evict.py and the round 9 hooks of
sandbox_r8_book.run_daily). Synthetic trade tables and price paths only: no
research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round9_evict -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import sandbox_r9_common as k9  # noqa: E402
import sandbox_r9_evict as ev  # noqa: E402

b, c, g, p24 = k9.b, k9.c, k9.g, k9.p24

N = 60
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


class StubPrep(object):
    """What Evictor reads from Prep, for hand-made positions. Position i:
    a fill price, closes by session from its entry session, opens by session."""

    def __init__(self, entries, closes, opens):
        self.labels = list(range(len(entries)))
        self.entries, self.closes, self.opens = entries, closes, opens

    def bars_done(self, i, s):
        e = self.entries[i]
        n = max(0, min(s - e, len(self.closes[i])))
        return n, n - 1

    def raw_return(self, i, s):
        n, k = self.bars_done(i, s)
        return None if k < 0 else self.closes[i][k]          # closes[] are already raw returns

    def open_px(self, i, s):
        return self.opens[i].get(s)

    def sell_ret(self, i, s, line="stress"):
        return self.opens[i][s]                                # the open IS the return % in this stub


def make(entries_raw, slots_sid, sell_at):
    """Positions all entered at session 2 (index 0..n-1) with raw returns
    `entries_raw[i]` at every close; sold (if evicted) with return sell_at[i] %."""
    n = len(entries_raw)
    closes = [[r] * 30 for r in entries_raw]
    opens = [{s: sell_at[i] for s in range(0, 60)} for i in range(n)]
    return StubPrep([2] * n, closes, opens)


class EvictionRule(unittest.TestCase):
    def book(self, raws, K=5, sell_at=None, extra_signal_at=10, slots=None, mode="real"):
        n = len(raws)
        slots = n if slots is None else slots
        sell_at = sell_at or [0.0] * n
        trades = [(2, 40, 0.0, "S%d" % i) for i in range(n)]
        trades.append((extra_signal_at, 20, 10.0, "NEW"))
        T = table(trades, (2, 30))
        prep = make(raws, None, sell_at)
        evictor = ev.Evictor(prep, K, mode, "stress", p=1.0, rng=np.random.default_rng(1))
        r = b.run_daily(T, slots, ORD, evict=evictor)
        return T, r

    def test_evicts_the_lowest_raw_return_among_old_losers(self):
        T, r = self.book([-0.03, -0.08, -0.02, 0.05], K=5)
        self.assertEqual(len(r["ev_log"]), 1)
        self.assertEqual(r["ev_log"][0]["out"], 1)            # -8% is the lowest
        self.assertEqual(r["ev_log"][0]["inn"], 4)
        self.assertIn(4, list(r["taken"]))
        self.assertEqual(r["skip_slot"], 0)

    def test_nothing_is_evicted_when_the_book_is_not_full(self):
        T, r = self.book([-0.03, -0.08], K=5, slots=3)
        self.assertEqual(len(r["ev_log"]), 0)
        self.assertEqual(r["n_events"], 0)
        self.assertIn(2, list(r["taken"]))

    def test_empty_candidate_set_skips_the_signal_as_in_the_baseline(self):
        T, r = self.book([0.02, 0.0, 0.05], K=5)             # nobody is below its fill
        self.assertEqual(len(r["ev_log"]), 0)
        self.assertEqual(r["skip_slot"], 1)
        self.assertNotIn(3, list(r["taken"]))
        self.assertEqual(r["n_events"], 1)

    def test_only_holdings_that_completed_k_bars_qualify(self):
        # signal at session 5: the positions entered at 2 have 3 completed bars < K = 5
        T, r = self.book([-0.2, -0.1], K=5, extra_signal_at=5)
        self.assertEqual(len(r["ev_log"]), 0)
        self.assertEqual(r["skip_slot"], 1)
        # at session 7 they have 5: eligible
        T, r = self.book([-0.2, -0.1], K=5, extra_signal_at=7)
        self.assertEqual(len(r["ev_log"]), 1)
        self.assertEqual(r["ev_log"][0]["out"], 0)
        # a smaller K makes the earlier signal eligible too
        T, r = self.book([-0.2, -0.1], K=3, extra_signal_at=5)
        self.assertEqual(len(r["ev_log"]), 1)

    def test_a_held_name_is_not_a_reason_to_evict(self):
        trades = [(2, 40, 0.0, "A"), (2, 40, 0.0, "B"), (10, 20, 10.0, "A")]
        T = table(trades, (2, 30))
        prep = make([-0.1, -0.2], None, [0.0, 0.0])
        r = b.run_daily(T, 2, ORD, evict=ev.Evictor(prep, 5, "real"))
        self.assertEqual(len(r["ev_log"]), 0)
        self.assertEqual(r["skip_slot"], 1)
        self.assertEqual(r["n_events"], 0)

    def test_ties_go_to_the_earlier_entry_then_the_lower_slot(self):
        trades = [(2, 40, 0.0, "A"), (3, 40, 0.0, "B"), (12, 20, 0.0, "NEW")]
        T = table(trades, (2, 30))
        prep = StubPrep([2, 3], [[-0.1] * 30, [-0.1] * 30], [{s: 0.0 for s in range(60)}] * 2)
        r = b.run_daily(T, 2, ORD, evict=ev.Evictor(prep, 5, "real"))
        self.assertEqual(r["ev_log"][0]["out"], 0)

    def test_a_position_without_a_bar_that_session_cannot_be_sold(self):
        trades = [(2, 40, 0.0, "A"), (2, 40, 0.0, "B"), (10, 20, 0.0, "NEW")]
        T = table(trades, (2, 30))
        prep = StubPrep([2, 2], [[-0.3] * 30, [-0.1] * 30], [{}, {s: 0.0 for s in range(60)}])
        r = b.run_daily(T, 2, ORD, evict=ev.Evictor(prep, 5, "real"))
        self.assertEqual(r["ev_log"][0]["out"], 1)            # A (worse) has no bar at 10

    def test_reverse_control_takes_the_highest_raw_return_without_the_loss_filter(self):
        T, r = self.book([0.05, -0.08, 0.01], K=5, mode="reverse")
        self.assertEqual(r["ev_log"][0]["out"], 0)
        T, r = self.book([-0.03, -0.08, 0.04], K=5, mode="reverse")
        self.assertEqual(r["ev_log"][0]["out"], 2)

    def test_reverse_still_needs_k_bars(self):
        T, r = self.book([0.05, 0.02], K=5, extra_signal_at=5, mode="reverse")
        self.assertEqual(len(r["ev_log"]), 0)


class Accounting(unittest.TestCase):
    def test_proceeds_conserve_cash_when_nothing_costs(self):
        # three slots, equal size 1/3. Position 1 (-8%) is sold at -6%; NEW earns +10% over 10 sessions
        trades = [(2, 40, 0.0, "S0"), (2, 40, 0.0, "S1"), (2, 40, 0.0, "S2"), (10, 20, 10.0, "NEW")]
        T = table(trades, (2, 30))
        prep = make([-0.03, -0.08, 0.05], None, [0.0, -6.0, 0.0])
        r = b.run_daily(T, 3, ORD, evict=ev.Evictor(prep, 5, "real"))
        size = 1.0 / 3.0
        # evicted: size*(1-0.06); NEW: eq0/3 with eq0 = 1 (cost basis, no unrealised in sizing)
        # the others stay open at their baseline return 0 and exit at session 40 (beyond the span)
        eq_at_open = 1.0
        self.assertAlmostEqual(r["sizes"][3], eq_at_open / 3.0, places=12)
        # at the close of session 20: the two untouched positions at cost, the sale
        # proceeds of the evicted one, minus the cost of NEW, plus NEW's proceeds
        s = lambda k: k - r["s0"]
        real_20 = 2 * size + size * 0.94 - size + size * 1.10
        self.assertAlmostEqual(r["real"][s(20)], real_20, places=12)

    def test_evicted_position_is_marked_only_until_the_close_before_the_sale(self):
        trades = [(2, 40, 0.0, "S0"), (2, 40, 0.0, "S1"), (10, 20, 0.0, "NEW")]
        T = table(trades, (2, 30))
        T["mtm_s"][1] = np.arange(2, 40)
        T["mtm_u"][1] = np.full(38, -10.0)                    # -10% of its slot at every close
        prep = make([-0.05, -0.2], None, [0.0, -10.0])
        r = b.run_daily(T, 2, ORD, evict=ev.Evictor(prep, 5, "real"))
        s = lambda k: k - r["s0"]
        self.assertEqual(r["ev_log"][0]["out"], 1)
        # before the sale (close of 9): the mark is in
        self.assertAlmostEqual(r["eq"][s(9)] - r["real"][s(9)], -0.05, places=12)
        # after the sale (close of 10): realised -10% of 1/2, no further mark
        self.assertAlmostEqual(r["eq"][s(10)] - r["real"][s(10)], 0.0, places=12)
        self.assertAlmostEqual(r["real"][s(10)], 0.5 * 0.9 + 0.5 + 0.0, places=12)

    def test_sale_and_buy_share_one_open_without_a_free_slot_overshoot(self):
        trades = [(2, 40, 0.0, "S0"), (3, 40, 0.0, "S1"), (12, 30, 0.0, "NEW")]
        T = table(trades, (2, 32))
        prep = StubPrep([2, 3], [[-0.1] * 40, [-0.2] * 40], [{s: 0.0 for s in range(60)}] * 2)
        r = b.run_daily(T, 2, ORD, evict=ev.Evictor(prep, 5, "real"))
        # never more than 2 positions at once
        entries = [(T["es"][i], T["xs"][i]) for i in r["taken"]]
        held = np.zeros(N)
        for i in r["taken"]:
            e = int(T["es"][i])
            x = r["evicted"].get(int(i), int(T["xs"][i]) + 1) - 1 if int(i) in r["evicted"] else int(T["xs"][i])
            held[e:x + 1] += 1
        self.assertLessEqual(held.max(), 2)

    def test_default_run_has_no_evictions(self):
        trades = [(2, 40, 0.0, "S0"), (2, 40, 0.0, "S1"), (10, 20, 10.0, "NEW")]
        T = table(trades, (2, 30))
        r = b.run_daily(T, 2, ORD)
        self.assertEqual(r["ev_log"], [])
        self.assertEqual(r["skip_slot"], 1)
        self.assertEqual(r["n_events"], 1)


class RandomControl(unittest.TestCase):
    def test_expected_eviction_count_matches_p_times_events(self):
        # one slot, a holder that never leaves and a stream of new names: every signal is an event
        events = 400
        trades = [(2, 55, 0.0, "H")] + [(3 + i % 50, 3 + i % 50, 0.0, "N%d" % i) for i in range(events)]
        trades = sorted(trades, key=lambda t: t[0])
        T = table(trades, (2, 56))
        n = len(trades)
        prep = StubPrep([2] * n, [[-0.1] * 60 for _ in range(n)], [{s: 0.0 for s in range(80)} for _ in range(n)])
        for p in (0.1, 0.3, 0.6):
            counts = []
            for seed in range(20):
                evr = ev.Evictor(prep, 5, "random", "stress", p=p, rng=np.random.default_rng(seed))
                r = b.run_daily(T, 1, ORD, evict=evr)
                counts.append((len(r["ev_log"]), r["n_events"]))
            mean_ev = np.mean([x[0] for x in counts])
            mean_n = np.mean([x[1] for x in counts])
            self.assertGreater(mean_n, 100)
            self.assertAlmostEqual(mean_ev / mean_n, p, delta=0.05)

    def test_random_mode_needs_no_loss_and_no_age(self):
        trades = [(2, 40, 0.0, "A"), (3, 40, 0.0, "NEW")]
        T = table(trades, (2, 30))
        prep = StubPrep([2], [[0.5] * 30], [{s: 0.0 for s in range(60)}])
        r = b.run_daily(T, 1, ORD, evict=ev.Evictor(prep, 5, "random", "stress", p=1.0,
                                                   rng=np.random.default_rng(3)))
        self.assertEqual(len(r["ev_log"]), 1)

    def test_p_zero_never_evicts(self):
        trades = [(2, 40, 0.0, "A"), (10, 20, 0.0, "NEW")]
        T = table(trades, (2, 30))
        prep = StubPrep([2], [[0.5] * 30], [{s: 0.0 for s in range(60)}])
        r = b.run_daily(T, 1, ORD, evict=ev.Evictor(prep, 5, "random", "stress", p=0.0,
                                                   rng=np.random.default_rng(3)))
        self.assertEqual(len(r["ev_log"]), 0)


class SBase(unittest.TestCase):
    def test_same_open_reuse_frees_a_slot_whose_exit_is_due_that_day(self):
        T = table([(2, 5, 1.0, "A"), (5, 7, 1.0, "B")], (2, 9))
        base = b.run_daily(T, 1, ORD)
        s_base = b.run_daily(T, 1, ORD, same_open_reuse=True)
        self.assertEqual(list(base["taken"]), [0])
        self.assertEqual(list(s_base["taken"]), [0, 1])

    def test_default_off_is_strict(self):
        T = table([(2, 5, 1.0, "A"), (6, 7, 1.0, "B")], (2, 9))
        self.assertEqual(list(b.run_daily(T, 1, ORD)["taken"]), [0, 1])


class Floor(unittest.TestCase):
    def test_no_floor_binds_when_the_proportional_fee_exceeds_it(self):
        T = table([(2, 5, 3.0, "A")], (2, 9))
        x = b.run_daily(T, 1, ORD)
        y = b.run_daily(T, 1, ORD, floor=dict(capital=1e9, rate=0.001425, min_fee=20.0))
        self.assertEqual(x["final"], y["final"])

    def test_floor_matches_the_run_book_formula(self):
        T = table([(2, 5, 3.0, "A")], (2, 9))
        cap = 10000.0
        r = b.run_daily(T, 1, ORD, floor=dict(capital=cap, rate=0.001425, min_fee=20.0))
        notional = cap * 1.0
        xb = max(0.0, 20.0 - 0.001425 * notional)
        xs = max(0.0, 20.0 - 0.001425 * notional * 1.03)
        expect = 1.0 + (3.0 - 100 * (xb + xs) / notional) / 100.0
        self.assertAlmostEqual(r["final"], expect, places=12)


class DefaultParity(unittest.TestCase):
    """The daily engine with every round 9 hook off == sandbox_r4_p24.run_book
    + mtm_and_use on a synthetic frame (the project's reference book)."""

    def test_matches_p24_book_on_a_synthetic_frame(self):
        rng = np.random.default_rng(5)
        dates = [str(d.date()) for d in pd.bdate_range("2024-01-01", periods=120)]
        rows = []
        for i in range(60):
            e = int(rng.integers(0, 100))
            x = e + int(rng.integers(1, 12))
            rows.append(dict(sig=dates[max(e - 1, 0)], sid="S%d" % int(rng.integers(0, 25)), rank=i % 7,
                             entry=dates[e], exit=dates[x], bars=x - e + 1, ret=float(rng.normal(1.0, 6.0)),
                             why="time", mult=1.0, exit_bar=x - e, at_open=bool(rng.integers(0, 2)),
                             window="OLD"))
        df = pd.DataFrame(rows).sort_values(["entry", "rank"]).reset_index(drop=True)

        class U(object):
            pass
        u = U()
        u.sidx = {d: i for i, d in enumerate(dates)}
        u.ordinal = {d: pd.Timestamp(d).toordinal() for d in dates}
        u.mtm_s = {lab: np.arange(u.sidx[df.loc[lab, "entry"]], u.sidx[df.loc[lab, "exit"]]) for lab in df.index}
        u.mtm_u = {lab: np.linspace(0, df.loc[lab, "ret"], max(1, len(u.mtm_s[lab])))[:len(u.mtm_s[lab])]
                   for lab in df.index}
        ordinal = np.array([pd.Timestamp(d).toordinal() for d in dates], float)
        A = p24.arrays(df, u)
        T = b.trade_table(u, df)
        for per_name in (False, True):
            for k in (1, 2, 3, 5, 8):
                ref = p24.run_book(A, k, "strict", per_name=per_name)
                mu = p24.mtm_and_use(u, A, ref, k)
                mine = b.run_daily(T, k, ordinal, per_name=per_name)
                self.assertEqual(list(ref["taken"]), list(mine["taken"]))
                for x, y in ((ref["final"], mine["final"]), (ref["cagr"], mine["cagr"]),
                             (ref["mdd"], mine["mdd"]), (mu["mdd_mtm"], mine["mdd_mtm"])):
                    self.assertAlmostEqual(float(x), float(y), places=9)
                # the minimum-fee hook is the run_book formula
                ref_f = p24.run_book(A, k, "strict", per_name=per_name, capital=30000)
                mine_f = b.run_daily(T, k, ordinal, per_name=per_name,
                                     floor=dict(capital=30000.0, rate=p24.FEE_RATE, min_fee=p24.FEE_MIN))
                self.assertEqual(list(ref_f["taken"]), list(mine_f["taken"]))
                self.assertAlmostEqual(float(ref_f["final"]), float(mine_f["final"]), places=9)


if __name__ == "__main__":
    unittest.main()
