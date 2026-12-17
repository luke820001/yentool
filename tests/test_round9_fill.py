"""
Round 9, R9-0 / R9-1 (BACKTEST_LOG section S): entry at the signal-day close.
The close-phase entries of the daily engine (archive/research/sandbox_r8_book
.run_daily, round 9 hooks), the entry-price override of the replay, the limit-up
test and the fill scenarios of archive/research/sandbox_r9_fill.py. Synthetic
data only: no research DB, no cache, no network. ASCII only.

    python -m unittest tests.test_round9_fill -v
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
import sandbox_r9_fill as fl  # noqa: E402

b, c, g, p24 = k9.b, k9.c, k9.g, k9.p24

N = 40
ORD = 738000.0 + np.arange(N)


def table(trades, span, close=(), fallback=None):
    """trades: (entry session, exit session, ret %, sid) in priority order;
    `close` = row indices entered at the CLOSE of their session."""
    order, order_close = {}, {}
    for i, t in enumerate(trades):
        (order_close if i in close else order).setdefault(t[0], []).append(i)
    n = len(trades)
    T = dict(es=np.array([t[0] for t in trades], int), xs=np.array([t[1] for t in trades], int),
             ret=np.array([float(t[2]) for t in trades]), sid=np.array([t[3] for t in trades]),
             lab=np.arange(n), order=order,
             mtm_s={i: np.arange(t[0], t[1]) for i, t in enumerate(trades)},
             mtm_u={i: np.zeros(t[1] - t[0]) for i, t in enumerate(trades)},
             win=np.array(["ALL"] * n), raw=np.zeros(n), span=span)
    T["order_close"] = order_close
    T["fallback"] = dict(fallback or {})
    return T


# ---------------------------------------------------------------- limit up
class LimitUp(unittest.TestCase):
    def test_close_at_the_limit_is_limit_up(self):
        self.assertTrue(k9.near_limit_up(110.0, 100.0))
        self.assertTrue(k9.near_limit_up(109.5, 100.0))     # one tick (0.5) below 110
        self.assertFalse(k9.near_limit_up(108.0, 100.0))
        self.assertFalse(k9.near_limit_up(100.0, 100.0))

    def test_unusable_prices_are_not_limit_up(self):
        self.assertFalse(k9.near_limit_up(float("nan"), 100.0))
        self.assertFalse(k9.near_limit_up(110.0, 0.0))
        self.assertFalse(k9.near_limit_up(110.0, float("nan")))


# --------------------------------------------------------------- the replay
def trade(opens, highs, lows, closes, sig="2024-01-02"):
    n = len(opens)
    dates = ["2024-01-%02d" % (3 + i) if i < 28 else "2024-02-%02d" % (i - 27) for i in range(n)]
    return dict(sig=sig, sid="9999", rank=0, atr=5.0, dates=dates, o=np.array(opens, float),
                h=np.array(highs, float), l=np.array(lows, float), c=np.array(closes, float))


def flat_path(n=26, px=105.0):
    return [px] * n


class FirstFillOverride(unittest.TestCase):
    def test_replay_with_the_baseline_open_equals_the_baseline_replay(self):
        o = [105.0] + [106.0] * 25
        t = trade(o, [x + 1 for x in o], [x - 1 for x in o], o)
        for slip in (0.0, c.SLIP):
            a = c.replay(t, slip)
            r = k9.replay_with_first_fill(t, 105.0, slip)
            for key in ("ret", "exit", "bars", "why", "entry"):
                self.assertEqual(a[key], r[key], key)

    def test_take_profit_is_anchored_to_the_new_first_fill(self):
        # open 105, close of the signal day 100: tp = +20% of 100 = 120, not of 105
        o = [105.0, 110.0, 118.0, 119.0] + [119.0] * 22
        h = [106.0, 112.0, 121.0, 120.0] + [120.0] * 22
        l = [104.0, 109.0, 116.0, 118.0] + [118.0] * 22
        cl = [105.0, 111.0, 119.0, 119.0] + [119.0] * 22
        t = trade(o, h, l, cl)
        r = k9.replay_with_first_fill(t, 100.0, 0.0)
        self.assertEqual(r["why"], "tp")
        self.assertAlmostEqual(r["ret"], g.net(100.0, 120.0), places=9)
        r0 = c.replay(t, 0.0)
        self.assertNotEqual(r0["why"], "tp")         # +20% of 105 = 126 is never reached

    def test_stop_is_anchored_to_the_new_first_fill(self):
        # new fill 100 -> stop at 80; a low of 79 stops it out at 80 (bar open above it)
        o = [105.0, 100.0, 95.0, 90.0] + [90.0] * 22
        h = [106.0, 101.0, 96.0, 91.0] + [91.0] * 22
        l = [104.0, 99.0, 79.0, 89.0] + [89.0] * 22
        cl = [101.0, 100.0, 85.0, 90.0] + [90.0] * 22
        t = trade(o, h, l, cl)
        r = k9.replay_with_first_fill(t, 100.0, 0.0)
        self.assertEqual(r["why"], "stop")
        self.assertAlmostEqual(r["ret"], g.net(100.0, 80.0), places=9)

    def test_lock_arms_from_the_new_first_fill(self):
        # new fill 100: the +2.5% close of 103 arms the lock at +2% = 102
        o = [105.0, 102.0, 104.0, 103.0] + [103.0] * 22
        h = [106.0, 104.0, 105.0, 104.0] + [104.0] * 22
        l = [100.0, 102.0, 101.5, 102.5] + [102.5] * 22
        cl = [101.0, 103.0, 103.5, 103.0] + [103.0] * 22
        t = trade(o, h, l, cl)
        r = k9.replay_with_first_fill(t, 100.0, 0.0)
        self.assertEqual(r["why"], "lock")
        self.assertAlmostEqual(r["ret"], g.net(100.0, 102.0), places=9)

    def test_costs_are_the_baseline_entry_costs(self):
        o = [105.0] + [105.0] * 25
        t = trade(o, o, o, o)
        r = k9.replay_with_first_fill(t, 100.0, 0.0)
        # flat 105 vs a 100 fill: gross +5%, net of the buy fee and the sell fee + tax
        expect = (105.0 * (1 - g.SELL_COST) / (100.0 * (1 + g.BUY_COST)) - 1) * 100
        self.assertAlmostEqual(r["ret"], expect, places=9)


# ------------------------------------------------------------ fill scenarios
class FakeFacts(object):
    def __init__(self, gap, sig_limit):
        self.f = pd.DataFrame(dict(g=gap))
        self._cl = ~np.asarray(sig_limit, bool)

    @property
    def closable(self):
        return self._cl


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.facts = FakeFacts([0.02, -0.01, 0.0, 0.03, -0.02, 0.01], [False, False, False, False, True, True])

    def test_limit_up_signal_close_is_never_filled_at_the_close(self):
        sels = fl.arm_selected(self.facts, 50)
        for arm in ("E1", "E2", "E3", "E4"):
            self.assertFalse(sels[arm][:, 4].any(), arm)
            self.assertFalse(sels[arm][:, 5].any(), arm)

    def test_e0_none_e1_every_closable(self):
        sels = fl.arm_selected(self.facts, 10)
        self.assertFalse(sels["E0"].any())
        self.assertEqual(list(sels["E1"][0]), [True, True, True, True, False, False])

    def test_e2_fills_only_when_the_gap_is_not_positive(self):
        sels = fl.arm_selected(self.facts, 10)
        self.assertEqual(list(sels["E2"][0]), [False, True, True, False, False, False])

    def test_e3_e4_fill_rates(self):
        n = 3000
        gap = np.where(np.arange(n) % 2 == 0, 0.01, -0.01)
        facts = FakeFacts(gap, np.zeros(n, bool))
        sels = fl.arm_selected(facts, 40)
        self.assertAlmostEqual(sels["E3"].mean(), 0.5, delta=0.01)
        up, dn = sels["E4"][:, gap > 0].mean(), sels["E4"][:, gap <= 0].mean()
        self.assertAlmostEqual(up, 0.3, delta=0.01)
        self.assertAlmostEqual(dn, 0.8, delta=0.01)

    def test_masks_are_deterministic_and_independent_of_g(self):
        a = fl.arm_selected(self.facts, 20)
        bb = fl.arm_selected(self.facts, 20)
        self.assertTrue((a["E3"] == bb["E3"]).all())
        self.assertTrue((a["E4"] == bb["E4"]).all())


# -------------------------------------------------------- close-phase engine
class ClosePhase(unittest.TestCase):
    def test_default_hooks_do_not_change_a_plain_book(self):
        trades = [(2, 5, 10.0, "A"), (3, 7, -5.0, "B"), (3, 9, 4.0, "C"), (6, 12, 8.0, "D")]
        plain = table(trades, (1, 20))
        for key in ("order_close", "fallback"):
            del plain[key]
        hooked = table(trades, (1, 20))
        for slots in (1, 2, 3, 5):
            x = b.run_daily(plain, slots, ORD)
            y = b.run_daily(hooked, slots, ORD)
            self.assertEqual(list(x["taken"]), list(y["taken"]))
            for k in ("final", "cagr", "mdd", "mdd_mtm"):
                self.assertEqual(x[k], y[k])

    def test_close_entry_is_taken_at_the_close_of_the_signal_session(self):
        # row 0 is a close-phase entry at session 3, exits at session 6
        T = table([(3, 6, 10.0, "A")], (2, 8), close={0})
        r = b.run_daily(T, 1, ORD)
        self.assertEqual(list(r["taken"]), [0])
        self.assertAlmostEqual(r["final"], 1.10, places=12)

    def test_close_entry_needs_a_slot_at_the_close_not_at_the_next_open(self):
        # A holds the only slot and exits at the close of 3. The signal of B is
        # on session 3: at the close of 3 the slot is still A's, so the close
        # row finds none; the fallback open row at 4 gets the freed slot.
        T = table([(2, 3, 5.0, "A"), (3, 8, 7.0, "B"), (4, 8, 2.0, "B")], (2, 10),
                  close={1}, fallback={2: 1})
        r = b.run_daily(T, 1, ORD)
        self.assertEqual(list(r["taken"]), [0, 2])
        self.assertEqual(r["skip_slot"], 0)

    def test_fallback_is_silently_skipped_when_the_close_entry_was_taken(self):
        T = table([(3, 8, 7.0, "B"), (4, 8, 2.0, "B")], (2, 10), close={0}, fallback={1: 0})
        r = b.run_daily(T, 2, ORD)
        self.assertEqual(list(r["taken"]), [0])
        self.assertEqual(r["skip_slot"], 0)
        self.assertEqual(r["skip_name"], 0)

    def test_open_rows_of_unselected_signals_are_ordinary(self):
        T = table([(3, 8, 7.0, "B")], (2, 10))
        r = b.run_daily(T, 2, ORD)
        self.assertEqual(list(r["taken"]), [0])

    def test_close_entry_uses_the_open_equity_of_its_session(self):
        # session 3: A (open entry) is taken at the open with 1/2 of 1.0; the close
        # entry B is sized from the open equity 1.0 too (not after A's cost)
        T = table([(3, 6, 0.0, "A"), (3, 6, 10.0, "B")], (2, 8), close={1})
        r = b.run_daily(T, 2, ORD)
        self.assertEqual(list(r["taken"]), [0, 1])
        self.assertAlmostEqual(r["sizes"][0], 0.5, places=12)
        self.assertAlmostEqual(r["sizes"][1], 0.5, places=12)
        self.assertAlmostEqual(r["final"], 1.05, places=12)

    def test_close_entry_is_held_from_the_close_in_the_mtm(self):
        T = table([(3, 6, 10.0, "A")], (2, 8), close={0})
        T["mtm_s"][0] = np.array([3, 4, 5])
        T["mtm_u"][0] = np.array([-0.5, 2.0, 4.0])
        r = b.run_daily(T, 1, ORD)
        s = lambda k: k - r["s0"]
        self.assertAlmostEqual(r["eq"][s(2)], 1.0, places=12)
        self.assertAlmostEqual(r["eq"][s(3)], 0.995, places=12)
        self.assertAlmostEqual(r["eq"][s(5)], 1.04, places=12)
        self.assertAlmostEqual(r["eq"][s(6)], 1.10, places=12)

    def test_name_held_blocks_a_close_entry(self):
        T = table([(2, 9, 0.0, "A"), (3, 8, 7.0, "A")], (2, 10), close={1})
        r = b.run_daily(T, 3, ORD)
        self.assertEqual(list(r["taken"]), [0])


class ArmView(unittest.TestCase):
    def test_arm_view_splits_phases_and_links_fallbacks(self):
        # rows: 0 open row of signal X (entry 4), 1 its close row (entry 3), 2 open row of Y (entry 4)
        T = dict(es=np.array([4, 3, 4]), order={3: [1], 4: [0, 2]}, is_close=np.array([False, True, False]),
                 blabel=np.array([10, 10, 11]), _rows=3)
        v = k9.arm_view(T, {10})
        self.assertEqual(v["order"], {4: [0, 2]})
        self.assertEqual(v["order_close"], {3: [1]})
        self.assertEqual(v["fallback"], {0: 1})
        v0 = k9.arm_view(T, set())
        self.assertEqual(v0["order_close"], {})
        self.assertEqual(v0["fallback"], {})
        self.assertEqual(v0["order"], {4: [0, 2]})


if __name__ == "__main__":
    unittest.main()
