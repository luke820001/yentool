"""
tests/test_research_monthly.py -- tools/research_monthly.py and its lib.

Synthetic data only: no research DB, no network, no r4_common import, so it runs
in CI. What is pinned here is the REPORT-ONLY contract of the monthly research
tool: the window split, the pre-registered drift verdict (incl. the small-sample
and the zero-new-trades branches), the parity comparison, the candidate queue
validation, the status logic that can NEVER reach `adopted_by_owner`, the report
rendering (month overwrite, history de-duplication) and the exit codes.

    python -m unittest tests.test_research_monthly -v
"""
import copy
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from tools import research_monthly as cli
from tools import research_monthly_lib as lib

ROOT = Path(__file__).resolve().parent.parent
CFG = lib.read_json(str(ROOT / "config" / "research_monthly.json"))
TEXT = lib.read_json(str(ROOT / "config" / "research_report_text.json"))
RF, FREEZE = "2023-09-18", "2026-09-09"


# --------------------------------------------------------------- windows
class TestWindows(unittest.TestCase):
    def test_partition_boundaries(self):
        self.assertEqual(lib.window_of("2023-09-17", RF, FREEZE), "OLD")
        self.assertEqual(lib.window_of("2023-09-18", RF, FREEZE), "REC")
        self.assertEqual(lib.window_of("2026-09-09", RF, FREEZE), "REC")
        self.assertEqual(lib.window_of("2026-09-10", RF, FREEZE), "NEW")

    def test_every_trade_in_exactly_one_window(self):
        df = pd.DataFrame({"sig": ["2020-01-02", "2023-09-18", "2026-09-09",
                                   "2026-09-10", "2026-12-01"], "ret": [1, 2, 3, 4, 5]})
        w = lib.add_windows(df, RF, FREEZE)
        self.assertEqual(list(w["window"]), ["OLD", "REC", "REC", "NEW", "NEW"])

    def test_stats_empty_and_plain(self):
        self.assertEqual(lib.window_stats([])["n"], 0)
        self.assertIsNone(lib.window_stats([])["win"])
        s = lib.window_stats([5.0, -1.0, 2.0, 0.0])
        self.assertEqual(s["n"], 4)
        self.assertAlmostEqual(s["win"], 50.0)          # 0.0 is not a win
        self.assertAlmostEqual(s["mean"], 1.5)

    def test_provisional_detection(self):
        cap = 20
        # enough bars: never provisional, whatever happened
        self.assertFalse(lib.is_provisional(26, "time", 25, cap))
        self.assertFalse(lib.is_provisional(20, "time", 19, cap))
        # short window but a price / late exit before the end: final
        self.assertFalse(lib.is_provisional(14, "tp", 13, cap))
        self.assertFalse(lib.is_provisional(14, "lock", 13, cap))
        self.assertFalse(lib.is_provisional(14, "late", 13, cap))
        # time exit BEFORE the last bar: genuine
        self.assertFalse(lib.is_provisional(16, "time", 9, cap))
        # time exit forced on the last available bar: cut by the end of data
        self.assertTrue(lib.is_provisional(14, "time", 13, cap))
        self.assertTrue(lib.is_provisional(10, "time", 9, cap))


# ----------------------------------------------------------------- drift
class TestDrift(unittest.TestCase):
    D = CFG["drift"]

    def _trades(self, n, win_frac, loss=-8.0, gain=3.0):
        wins = int(round(n * win_frac))
        rets = [gain] * wins + [loss] * (n - wins)
        sigs = ["2026-10-%02d" % (1 + i % 28) for i in range(n)]
        return rets, sigs

    def test_zero_new_trades_is_no_judgment(self):
        v = lib.drift_verdict([], [], 70.81, self.D)
        self.assertEqual(v["verdict"], "no_new_trades")
        self.assertEqual(v["n"], 0)

    def test_small_sample_is_no_judgment_even_when_terrible(self):
        rets, sigs = self._trades(self.D["min_new_trades"] - 1, 0.0)
        v = lib.drift_verdict(rets, sigs, 70.81, self.D)
        self.assertEqual(v["verdict"], "sample_too_small")
        self.assertEqual(v["reasons"], [])

    def test_alert_when_win_upper_bound_below_frozen(self):
        rets, sigs = self._trades(40, 0.30)
        v = lib.drift_verdict(rets, sigs, 70.81, self.D)
        self.assertEqual(v["verdict"], "alert")
        self.assertIn("win_upper_below_frozen", v["reasons"])
        self.assertLess(v["win_upper"], 70.81)

    def test_alert_when_mean_negative_even_with_good_win_rate(self):
        # 75% wins of +1, 25% losses of -10: mean -1.75, upper bound of win% > 70.81
        rets = [1.0] * 30 + [-10.0] * 10
        sigs = ["2026-10-%02d" % (1 + i % 28) for i in range(40)]
        v = lib.drift_verdict(rets, sigs, 70.81, self.D)
        self.assertEqual(v["verdict"], "alert")
        self.assertIn("mean_below_threshold", v["reasons"])

    def test_ok_when_nothing_crosses_a_line(self):
        rets, sigs = self._trades(60, 0.80, loss=-4.0, gain=3.0)
        v = lib.drift_verdict(rets, sigs, 70.81, self.D)
        self.assertEqual(v["verdict"], "ok")
        self.assertEqual(v["reasons"], [])

    def test_boundary_exactly_min_trades_is_judged(self):
        rets, sigs = self._trades(self.D["min_new_trades"], 0.0)
        self.assertEqual(lib.drift_verdict(rets, sigs, 70.81, self.D)["verdict"], "alert")

    def test_deterministic(self):
        rets, sigs = self._trades(40, 0.55)
        a = lib.drift_verdict(rets, sigs, 70.81, self.D)
        b = lib.drift_verdict(rets, sigs, 70.81, self.D)
        self.assertEqual(a["win_upper"], b["win_upper"])

    def test_bootstrap_counts_a_signal_day_once(self):
        # 30 identical wins on ONE day carry no more information than one draw
        rets, sigs = [3.0] * 30, ["2026-10-01"] * 30
        hi = lib.boot_percentile(rets, sigs, "win", 97.5, 500, 7)
        self.assertEqual(hi, 100.0)
        rets2 = [3.0] * 15 + [-8.0] * 15
        sigs2 = ["2026-10-01"] * 15 + ["2026-10-02"] * 15
        self.assertGreaterEqual(lib.boot_percentile(rets2, sigs2, "win", 97.5, 500, 7), 50.0)


class TestGateContext(unittest.TestCase):
    def test_crash_after_freeze_shuts_the_gate(self):
        dates = ["2026-%02d-%02d" % (m, d) for m in (7, 8, 9, 10, 11) for d in range(1, 29)]
        closes = [100 + i * 0.1 for i in range(len(dates))]
        fz = [i for i, d in enumerate(dates) if d <= "2026-09-09"]
        peak = closes[fz[-1]]
        for j in range(fz[-1] + 1, len(dates)):          # straight down afterwards
            closes[j] = peak * (1 - 0.006 * (j - fz[-1]))
        g = lib.gate_context(dates, closes, "2026-09-09")
        self.assertEqual(g["sessions"], len([d for d in dates if d > "2026-09-09"]))
        self.assertEqual(g["open"] + g["closed"], g["sessions"])
        self.assertGreater(g["closed"], g["open"])
        self.assertLess(g["max_drawdown_pct"], -10)
        self.assertGreaterEqual(g["longest_closed"], 1)

    def test_no_sessions_after_freeze(self):
        g = lib.gate_context(["2026-09-08", "2026-09-09"], [10, 11], "2026-09-09")
        self.assertEqual(g["sessions"], 0)
        self.assertIsNone(g["change_pct"])


# ---------------------------------------------------------------- parity
def _rec(ret=2.0, why="lock", feat=None, nbars=26, c0=10.0, exit_="2026-01-10"):
    n = nbars
    return dict(
        feat=feat or {"rank": 3.0, "ls": 71.5, "atr": 5.2},
        bars=dict(dates=["d%02d" % i for i in range(n)], o=np.full(n, c0),
                  h=np.full(n, c0 + 1), l=np.full(n, c0 - 1), c=np.full(n, c0)),
        res=dict(exit=exit_, why=why, ret=ret, ret_slip=ret - 0.2, bars=5))


def _set(n=4, **kw):
    return {("2025-01-%02d" % (i + 2), "100%d" % i): _rec(**kw) for i in range(n)}


class TestParity(unittest.TestCase):
    CUT = "2026-08-26"

    def test_identical(self):
        old = _set()
        res = lib.parity_compare(old, copy.deepcopy(old), self.CUT)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n_identical"], 4)

    def test_one_trade_changed_return(self):
        old, new = _set(), _set()
        k = sorted(new)[1]
        new[k]["res"]["ret"] += 0.01
        res = lib.parity_compare(old, new, self.CUT)
        self.assertFalse(res["ok"])
        self.assertEqual(res["n_differing"], 1)
        self.assertIn(k[1], res["differing"][0])

    def test_one_trade_changed_exit_or_feature_or_bar(self):
        for mutate in (lambda r: r["res"].update(why="stop"),
                       lambda r: r["feat"].update(ls=71.6),
                       lambda r: r["res"].update(exit="2026-01-11")):
            old, new = _set(), _set()
            mutate(new[sorted(new)[0]])
            self.assertFalse(lib.parity_compare(old, new, self.CUT)["ok"])
        old, new = _set(), _set()
        new[sorted(new)[0]]["bars"]["h"][3] += 0.01
        res = lib.parity_compare(old, new, self.CUT)
        self.assertFalse(res["ok"])
        self.assertIn("bar h differs", res["differing"][0])

    def test_one_trade_missing_and_one_extra(self):
        old, new = _set(), _set()
        gone = sorted(new)[2]
        del new[gone]
        res = lib.parity_compare(old, new, self.CUT)
        self.assertFalse(res["ok"])
        self.assertEqual(res["n_missing"], 1)
        new = _set()
        new[("2025-06-02", "9999")] = _rec()
        res = lib.parity_compare(_set(), new, self.CUT)
        self.assertFalse(res["ok"])
        self.assertEqual(res["n_extra"], 1)

    def test_signal_after_cutoff_is_newly_eligible_not_an_alarm(self):
        new = _set()
        new[("2026-08-31", "9999")] = _rec()
        res = lib.parity_compare(_set(), new, self.CUT)
        self.assertTrue(res["ok"])
        self.assertEqual(res["n_newly_eligible"], 1)

    def test_longer_forward_window_in_new_data_is_fine(self):
        old, new = _set(nbars=14), _set(nbars=26)
        self.assertTrue(lib.parity_compare(old, new, self.CUT)["ok"])

    def test_nan_features_compare_equal(self):
        old = {("2025-01-02", "1"): _rec(feat={"ls": float("nan")})}
        new = {("2025-01-02", "1"): _rec(feat={"ls": float("nan")})}
        self.assertTrue(lib.parity_compare(old, new, self.CUT)["ok"])

    def test_headline_matches(self):
        pin = CFG["pinned_baseline"]
        got = {"REC": dict(n=346, win=70.8092485, mean=1.9526),
               "OLD": dict(n=210, win=69.5238, mean=2.0404)}
        self.assertTrue(lib.headline_matches(got, pin)[0])
        got["REC"]["n"] = 345
        ok, bad = lib.headline_matches(got, pin)
        self.assertFalse(ok)
        self.assertTrue(any("REC n" in b for b in bad))


# ------------------------------------------------------------ candidates
class TestCandidates(unittest.TestCase):
    def _entry(self, **kw):
        e = {"id": "demo-one", "registered": "2026-12-07", "hypothesis": "one line",
             "module": "archive/research/candidates/example_str20_floor.py",
             "function": "keep_mask", "expected_direction": "up",
             "status": "watching", "source": "BACKTEST_LOG X"}
        e.update(kw)
        return e

    def _validate(self, *entries, today="2026-12-07"):
        return lib.validate_candidates({"candidates": list(entries)}, today, str(ROOT))

    def test_shipped_queue_is_valid(self):
        doc = lib.read_json(str(ROOT / "config" / "research_candidates.json"))
        lib.validate_candidates(doc, "2026-12-08", str(ROOT))
        for e in doc["candidates"]:
            self.assertNotEqual(e["status"], "adopted_by_owner")
            if e.get("example"):
                self.assertFalse(e.get("enabled", True))     # never run by accident

    def test_valid_entry_passes(self):
        self.assertEqual(len(self._validate(self._entry())), 1)

    def test_unknown_status_is_an_error(self):
        with self.assertRaises(lib.ConfigError) as cm:
            self._validate(self._entry(status="approved"))
        self.assertIn("unknown status", str(cm.exception))

    def test_missing_module_is_an_error(self):
        with self.assertRaises(lib.ConfigError) as cm:
            self._validate(self._entry(module="archive/research/candidates/nope.py"))
        self.assertIn("does not exist", str(cm.exception))

    def test_module_outside_candidates_dir_is_an_error(self):
        with self.assertRaises(lib.ConfigError):
            self._validate(self._entry(module="scanner/exit_rules.py"))
        with self.assertRaises(lib.ConfigError):
            self._validate(self._entry(module="archive/research/candidates/../r4_common.py"))

    def test_future_registered_date_is_an_error(self):
        with self.assertRaises(lib.ConfigError) as cm:
            self._validate(self._entry(registered="2026-12-08"))
        self.assertIn("future", str(cm.exception))

    def test_other_errors(self):
        for bad in (dict(expected_direction="sideways"), dict(registered="12/07/2026"),
                    dict(hypothesis=""), dict(hypothesis="a\nb"), dict(function="not valid"),
                    dict(id="Bad Id"), dict(source=""), dict(enabled="yes")):
            with self.assertRaises(lib.ConfigError, msg=str(bad)):
                self._validate(self._entry(**bad))
        with self.assertRaises(lib.ConfigError):
            self._validate(self._entry(), self._entry())      # duplicate id
        with self.assertRaises(lib.ConfigError):
            lib.validate_candidates({"candidates": "x"}, "2026-12-07", str(ROOT))

    def test_all_errors_are_listed_together(self):
        with self.assertRaises(lib.ConfigError) as cm:
            self._validate(self._entry(status="x", registered="2999-01-01"))
        self.assertIn("unknown status", str(cm.exception))
        self.assertIn("future", str(cm.exception))


class TestStatusLogic(unittest.TestCase):
    MIN = 30

    def _view(self, base_n=40, base=(60.0, 1.0), kept=(70.0, 2.0), kept_n=20):
        return dict(base=dict(n=base_n, win=base[0], mean=base[1]),
                    kept=dict(n=kept_n, win=kept[0], mean=kept[1]))

    def _e(self, status="watching", direction="up"):
        return dict(status=status, expected_direction=direction)

    def test_all_three_conditions_give_awaiting_owner(self):
        st, why, n = lib.decide_status(self._e(), True, self._view(), self.MIN)
        self.assertEqual((st, why, n), ("awaiting_owner", "all_conditions_met", 40))

    def test_each_missing_condition_keeps_watching(self):
        st, why, _ = lib.decide_status(self._e(), False, self._view(), self.MIN)
        self.assertEqual((st, why), ("watching", "gates_failed"))
        st, why, n = lib.decide_status(self._e(), True, self._view(base_n=29), self.MIN)
        self.assertEqual((st, why, n), ("watching", "post_sample_small", 29))
        st, why, _ = lib.decide_status(self._e(), True,
                                       self._view(kept=(50.0, 0.5)), self.MIN)
        self.assertEqual((st, why), ("watching", "post_direction_disagrees"))

    def test_boundary_sample_counts(self):
        self.assertEqual(lib.decide_status(self._e(), True, self._view(base_n=30), self.MIN)[0],
                         "awaiting_owner")

    def test_direction_down_mirrors(self):
        v = self._view(kept=(50.0, 0.2))
        self.assertEqual(lib.decide_status(self._e(direction="down"), True, v, self.MIN)[0],
                         "awaiting_owner")
        self.assertEqual(lib.decide_status(self._e(direction="up"), True, v, self.MIN)[0],
                         "watching")

    def test_direction_needs_both_win_and_mean(self):
        v = self._view(kept=(55.0, 2.0))            # mean up but win down
        self.assertEqual(lib.decide_status(self._e(), True, v, self.MIN)[0], "watching")
        v = self._view(kept=(0, 0), kept_n=0)       # nothing kept
        v["kept"].update(win=None, mean=None)
        self.assertEqual(lib.decide_status(self._e(), True, v, self.MIN)[0], "watching")

    def test_only_watching_moves_and_adopted_is_never_produced(self):
        views = [self._view(), self._view(base_n=5), self._view(kept=(10.0, -3.0))]
        for status in ("watching", "rejected", "awaiting_owner"):
            for gates in (True, False):
                for v in views:
                    for d in ("up", "down"):
                        out = lib.decide_status(self._e(status, d), gates, v, self.MIN)[0]
                        self.assertNotEqual(out, "adopted_by_owner")
                        if status != "watching":
                            self.assertEqual(out, status)     # untouched
        # an entry the OWNER marked adopted stays exactly as it is
        self.assertEqual(lib.decide_status(self._e("adopted_by_owner"), True, self._view(),
                                           self.MIN)[0], "adopted_by_owner")

    def test_post_window_view_uses_only_trades_after_registration(self):
        df = pd.DataFrame({"sig": ["2026-12-01", "2026-12-08", "2026-12-09", "2026-12-10"],
                           "ret": [9.0, 1.0, -2.0, 3.0]})
        keep = np.array([True, True, False, True])
        v = lib.post_window_view(df, keep, "2026-12-07")
        self.assertEqual(v["base"]["n"], 3)                   # the 12-01 trade is excluded
        self.assertEqual(v["kept"]["n"], 2)
        self.assertAlmostEqual(v["kept"]["mean"], 2.0)


class _FakeR4(object):
    """Just enough of r4_common for step_candidates."""
    R = {"ride_cap": 20}
    calls = []

    def __init__(self, ts, d0, d1, passes=True):
        self._b = (ts, d0, d1)
        self.passes = passes

    def base(self, kind, gate):
        return self._b

    def report_filter(self, label, base_df, keep, base_slip=None, slots=(3,), quiet=False):
        self.calls.append((label, int(np.asarray(keep).sum())))
        return dict(candidate=self.passes, seven_ok=self.passes, money_ok=self.passes,
                    control_ok=self.passes, windows={})


class TestCandidateStep(unittest.TestCase):
    """step_candidates end to end with a fake harness: what it writes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # 60 baseline trades after the registration date, str20 floor = 0.04:
        # the str20 >= 0.04 half is better than the rest
        self.ts, rows = [], []
        for i in range(60):
            good = i % 2 == 0
            self.ts.append(dict(sig="2026-12-%02d" % (8 + i % 20), sid=str(2000 + i),
                                str20=0.05 if good else 0.0, dates=["x"] * 26))
            rows.append(dict(sig=self.ts[-1]["sig"], sid=self.ts[-1]["sid"],
                             ret=4.0 if good else -3.0, why="lock", exit_bar=5))
        self.d0 = pd.DataFrame(rows)
        self.d1 = self.d0.copy()

    def _ctx(self, status="watching", registered="2026-12-07", enabled=True, direction="up",
             parity="ok", today="2026-12-07"):
        doc = {"candidates": [{
            "id": "demo-floor", "registered": registered, "hypothesis": "demo",
            "module": "archive/research/candidates/example_str20_floor.py",
            "function": "keep_mask", "expected_direction": direction, "status": status,
            "enabled": enabled, "source": "BACKTEST_LOG N.2"}]}
        path = os.path.join(self.tmp, "cands.json")
        lib.write_json(path, doc)

        class A:
            only = None
        a = A()

        class C:
            pass
        c = C()
        c.args, c.cand_path, c.today, c.cfg = a, path, today, CFG
        c.cache_dir = self.tmp
        return c, {"parity": {"status": parity}}

    def _run(self, ctx, state, passes=True, **kw):
        fake = _FakeR4(self.ts, self.d0, self.d1, passes=passes)
        orig = cli.get_r4
        cli.get_r4 = lambda cache: fake
        try:
            cli.step_candidates(ctx, state)
        finally:
            cli.get_r4 = orig
        return lib.read_json(ctx.cand_path)["candidates"][0]

    def test_all_conditions_write_awaiting_owner_and_nothing_else(self):
        ctx, st = self._ctx()
        entry = self._run(ctx, st)
        self.assertEqual(entry["status"], "awaiting_owner")
        self.assertEqual(entry["awaiting_since"], "2026-12-07")
        self.assertEqual(st["candidates"]["items"][0]["status"], "awaiting_owner")
        self.assertEqual(st["candidates"]["items"][0]["post_n"], 60)

    def test_failed_gates_stay_watching(self):
        ctx, st = self._ctx()
        entry = self._run(ctx, st, passes=False)
        self.assertEqual(entry["status"], "watching")
        self.assertEqual(st["candidates"]["items"][0]["reason"], "gates_failed")

    def test_post_window_too_small_stays_watching_with_count(self):
        ctx, st = self._ctx(registered="2026-12-25", today="2026-12-30")   # few trades after
        entry = self._run(ctx, st)
        self.assertEqual(entry["status"], "watching")
        item = st["candidates"]["items"][0]
        self.assertEqual(item["reason"], "post_sample_small")
        self.assertLess(item["post_n"], 30)

    def test_wrong_direction_stays_watching(self):
        ctx, st = self._ctx(direction="down")
        entry = self._run(ctx, st)
        self.assertEqual(entry["status"], "watching")

    def test_disabled_rejected_and_adopted_entries_are_not_run(self):
        for status, enabled in (("watching", False), ("rejected", True),
                                ("awaiting_owner", True), ("adopted_by_owner", True)):
            ctx, st = self._ctx(status=status, enabled=enabled)
            _FakeR4.calls = []
            entry = self._run(ctx, st)
            self.assertEqual(entry["status"], status)
            self.assertEqual(_FakeR4.calls, [], status)

    def test_failed_parity_skips_candidates(self):
        ctx, st = self._ctx(parity="failed")
        _FakeR4.calls = []
        entry = self._run(ctx, st)
        self.assertEqual(entry["status"], "watching")
        self.assertEqual(_FakeR4.calls, [])
        self.assertEqual(st["candidates"]["items"][0]["reason"], "skipped_parity")

    def test_invalid_queue_raises_config_error(self):
        ctx, st = self._ctx(registered="2999-01-01")
        with self.assertRaises(lib.ConfigError):
            self._run(ctx, st)

    def test_only_runs_one_regardless_of_status_and_records_nothing(self):
        ctx, st = self._ctx(status="rejected", enabled=False)
        ctx.args.only = "demo-floor"
        entry = self._run(ctx, st)
        self.assertEqual(entry["status"], "rejected")           # file untouched
        self.assertEqual(len(st["candidates"]["manual"]), 1)


# --------------------------------------------------------------- refresh
def _tail(n=30, base=10.0, vol=100000):
    d = pd.date_range("2026-07-27", periods=n, freq="B").strftime("%Y-%m-%d")
    return pd.DataFrame({"date": d, "open": base, "high": base + 0.1, "low": base - 0.1,
                         "close": base, "volume_share": vol})


def _new(tail, k=3, mult=1.0, base=10.0, vmult=1.0, overlap_mult=None):
    """A fresh fetch: the overlap re-scaled by overlap_mult (a dividend after
    the old fetch) and k brand-new sessions."""
    om = mult if overlap_mult is None else overlap_mult
    old = tail.copy()
    for c in ("open", "high", "low", "close"):
        old[c] = old[c] * om
    old["volume_share"] = old["volume_share"] * vmult
    d = pd.date_range(tail["date"].iloc[-1], periods=k + 1, freq="B")[1:].strftime("%Y-%m-%d")
    fresh = pd.DataFrame({"date": d, "open": base, "high": base + 0.1, "low": base - 0.1,
                          "close": base, "volume_share": 120000 * vmult})
    out = pd.concat([old, fresh], ignore_index=True)
    out["stock_id"] = "1234"
    return out


class TestAlignNewRows(unittest.TestCase):
    def test_unchanged_basis_appends_only_new_dates_untouched(self):
        tail = _tail()
        rows, info = lib.align_new_rows(tail, _new(tail), tail["date"].iloc[-1])
        self.assertEqual(info["status"], "ok")
        self.assertEqual(len(rows), 3)
        self.assertTrue((rows["close"] == 10.0).all())
        self.assertEqual(info["price_ratio"], 1.0)

    def test_dividend_rebase_brings_new_bars_onto_the_stored_basis(self):
        tail = _tail()
        # after an ex-dividend the whole fetched history is 5% lower than stored;
        # the new post-ex bars are the real (lower) prices: 9.5
        fresh = _new(tail, overlap_mult=0.95, base=9.5)
        rows, info = lib.align_new_rows(tail, fresh, tail["date"].iloc[-1])
        self.assertEqual(info["status"], "rebased")
        self.assertAlmostEqual(info["price_ratio"], 0.95, places=6)
        # 9.5 / 0.95 = 10.0: continues the stored series, no seam
        self.assertTrue(np.allclose(rows["close"], 10.0))
        self.assertEqual(info["volume_ratio"], 1.0)

    def test_split_rebases_volume_too(self):
        tail = _tail()
        # 2-for-1: history re-based to half price and double volume
        fresh = _new(tail, overlap_mult=0.5, vmult=2.0, base=5.0)
        rows, info = lib.align_new_rows(tail, fresh, tail["date"].iloc[-1])
        self.assertAlmostEqual(info["price_ratio"], 0.5, places=6)
        self.assertAlmostEqual(info["volume_ratio"], 2.0, places=6)
        self.assertTrue(np.allclose(rows["close"], 10.0))
        self.assertTrue(np.allclose(rows["volume_share"], 120000))

    def test_noise_below_tolerance_is_not_a_rebase(self):
        tail = _tail()
        fresh = _new(tail, overlap_mult=1.001)
        rows, info = lib.align_new_rows(tail, fresh, tail["date"].iloc[-1], tol=0.003)
        self.assertEqual(info["status"], "ok")
        self.assertTrue((rows["close"] == 10.0).all())

    def test_no_overlap_appends_nothing(self):
        tail = _tail()
        fresh = _new(tail)
        fresh = fresh[fresh["date"] > tail["date"].iloc[-1]]       # no stored dates in it
        rows, info = lib.align_new_rows(tail, fresh, tail["date"].iloc[-1])
        self.assertEqual(info["status"], "no_overlap")
        self.assertEqual(len(rows), 0)

    def test_new_stock_and_nothing_new(self):
        tail = _tail()
        rows, info = lib.align_new_rows(tail.iloc[0:0], _new(tail), "")
        self.assertEqual(info["status"], "new_stock")
        self.assertEqual(len(rows), len(_new(tail)))
        rows, info = lib.align_new_rows(tail, tail.assign(stock_id="1"), tail["date"].iloc[-1])
        self.assertEqual(info["status"], "nothing_new")
        self.assertEqual(len(rows), 0)


class TestFrozenPartGuards(unittest.TestCase):
    def test_new_stock_rows_start_after_the_freeze(self):
        df = _tail(40).assign(stock_id="9")
        rows = lib.new_stock_rows(df, df["date"].iloc[20], df["date"].iloc[35])
        self.assertTrue((rows["date"] > df["date"].iloc[20]).all())
        self.assertEqual(rows["date"].max(), df["date"].iloc[35])
        self.assertEqual(len(rows), 15)

    def test_fingerprint_detects_a_touched_old_bar_but_not_new_ones(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        db = os.path.join(tmp, "a.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE data (date TEXT, stock_id TEXT, open REAL, high REAL, "
                    "low REAL, close REAL, volume_share INTEGER)")
        con.executemany("INSERT INTO data VALUES (?,?,?,?,?,?,?)",
                        [("2026-09-0%d" % d, "1", 1, 2, 0.5, 1.5, 100) for d in range(1, 10)])
        con.commit()
        fp = lib.frozen_fingerprint(db, "2026-09-09")
        con.execute("INSERT INTO data VALUES ('2026-09-10','1',1,2,0.5,1.5,100)")
        con.commit()
        self.assertEqual(lib.frozen_fingerprint(db, "2026-09-09"), fp)       # newer bar: same
        con.execute("UPDATE data SET close = 1.6 WHERE date = '2026-09-03'")
        con.commit()
        self.assertNotEqual(lib.frozen_fingerprint(db, "2026-09-09"), fp)    # old bar touched
        con.close()


class TestCheckSessions(unittest.TestCase):
    OLD = "2026-09-09"

    def _tx(self, dates):
        return set(dates)

    def test_all_ok(self):
        counts = {"2026-09-10": 1900, "2026-09-11": 1910}
        r = lib.check_sessions(counts, self._tx(counts), self.OLD, 1930, 0.8)
        self.assertTrue(r["ok"])
        self.assertEqual([s["status"] for s in r["sessions"]], ["ok", "ok"])
        self.assertEqual(r["last_ok"], "2026-09-11")

    def test_phantom_session_on_a_closed_day(self):
        counts = {"2026-09-10": 1900, "2026-09-11": 1500, "2026-09-14": 1900}
        tx = self._tx(["2026-09-10", "2026-09-14"])
        r = lib.check_sessions(counts, tx, self.OLD, 1930, 0.8)
        self.assertEqual(r["phantom"], ["2026-09-11"])
        self.assertTrue(r["ok"])

    def test_trailing_partial_is_trimmed_not_a_hole(self):
        counts = {"2026-09-10": 1900, "2026-09-11": 600}
        r = lib.check_sessions(counts, self._tx(counts), self.OLD, 1930, 0.8)
        self.assertTrue(r["ok"])
        self.assertEqual(r["trailing_bad"], ["2026-09-11"])
        self.assertEqual(r["last_ok"], "2026-09-10")

    def test_interior_partial_or_missing_session_is_a_hole(self):
        counts = {"2026-09-10": 1900, "2026-09-11": 700, "2026-09-14": 1900}
        r = lib.check_sessions(counts, self._tx(counts), self.OLD, 1930, 0.8)
        self.assertFalse(r["ok"])
        self.assertEqual(r["interior_bad"], ["2026-09-11"])
        counts = {"2026-09-10": 1900, "2026-09-14": 1900}
        tx = self._tx(["2026-09-10", "2026-09-11", "2026-09-14"])
        r = lib.check_sessions(counts, tx, self.OLD, 1930, 0.8)
        self.assertFalse(r["ok"])
        self.assertEqual(r["interior_bad"], ["2026-09-11"])

    def test_session_newer_than_the_index_is_kept_and_reported(self):
        counts = {"2026-09-10": 1900, "2026-09-11": 1900}
        r = lib.check_sessions(counts, self._tx(["2026-09-10"]), self.OLD, 1930, 0.8)
        self.assertEqual(r["unconfirmed"], ["2026-09-11"])
        self.assertEqual(r["last_ok"], "2026-09-11")
        self.assertTrue(r["ok"])

    def test_inst_days(self):
        ok = lib.check_inst_days({"d1": 800, "d2": 790}, set(), ["d1", "d2"], 0.8, 800)
        self.assertTrue(ok["ok"])
        bad = lib.check_inst_days({"d1": 800, "d2": 100}, {"d3"}, ["d1", "d2", "d3", "d4"],
                                  0.8, 800)
        self.assertFalse(bad["ok"])
        self.assertEqual(len(bad["problems"]), 3)

    def test_latest_completed_session(self):
        f = lib.latest_completed_session
        self.assertEqual(f(datetime(2026, 12, 7, 16, 0)), "2026-12-07")     # Monday after close
        self.assertEqual(f(datetime(2026, 12, 7, 11, 0)), "2026-12-04")     # Monday morning
        self.assertEqual(f(datetime(2026, 12, 6, 12, 0)), "2026-12-04")     # Sunday
        self.assertEqual(f(datetime(2026, 12, 5, 20, 0)), "2026-12-04")     # Saturday


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "a.db")
        con = sqlite3.connect(self.db)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE data (x INTEGER)")
        con.executemany("INSERT INTO data VALUES (?)", [(i,) for i in range(100)])
        con.commit()
        con.close()
        self.csv = os.path.join(self.tmp, "t.csv")
        with open(self.csv, "w") as fh:
            fh.write("date,close\n2026-01-01,1.0\n")

    def test_backup_once_copies_content(self):
        dest = os.path.join(self.tmp, "backup_research_2026-09-09")
        r = lib.make_backup([self.db, self.csv], dest, 2.0)
        self.assertEqual(r["status"], "made")
        con = sqlite3.connect(os.path.join(dest, "a.db"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM data").fetchone()[0], 100)
        con.close()
        self.assertTrue(os.path.exists(os.path.join(dest, "t.csv")))

    def test_existing_backup_is_skipped_and_untouched(self):
        dest = os.path.join(self.tmp, "backup_research_2026-09-09")
        os.makedirs(dest)
        marker = os.path.join(dest, "keep.txt")
        with open(marker, "w") as fh:
            fh.write("x")
        r = lib.make_backup([self.db], dest, 2.0)
        self.assertEqual(r["status"], "exists")
        self.assertEqual(os.listdir(dest), ["keep.txt"])

    def test_not_enough_disk_refuses_before_writing(self):
        dest = os.path.join(self.tmp, "backup_research_x")
        with self.assertRaises(OSError):
            lib.make_backup([self.db], dest, 1e15)
        self.assertFalse(os.path.exists(dest))
        self.assertFalse(os.path.exists(dest + ".partial"))


# ---------------------------------------------------------------- report
def _full_state(**over):
    st = dict(
        month="2026-12", run_date="2026-12-07", data_end="2026-12-04",
        freeze_date=FREEZE, recent_from=RF, errors=[],
        refresh=dict(status="ok", old_end=FREEZE, new_end="2026-12-04",
                     sessions=[dict(date="2026-09-10", n=1900, ratio=0.98, status="ok"),
                               dict(date="2026-09-11", n=1500, ratio=0.78, status="partial")],
                     rows_added=1234, stocks_touched=1900, n_rebased=12, phantom=["2026-10-09"],
                     stocks_behind=20, taiex_end="2026-12-04",
                     inst_otc=dict(end="2026-12-04", ok=True, problems=[]),
                     inst_tse=dict(end="2026-12-04", ok=False, problems=["2026-10-01 fetch failed"]),
                     backup=dict(status="made", dest="data/backup_research_2026-09-09", mb=750)),
        parity=dict(status="ok", n_old=556, n_identical=556, n_truncated=0, n_newly_eligible=2,
                    cap=20, cutoff_sig="2026-08-26", truncated_listing=[],
                    headline=dict(REC=dict(n=346, win=70.81, mean=1.95, pinned_n=346,
                                           pinned_win=70.81, pinned_mean=1.95),
                                  OLD=dict(n=210, win=69.52, mean=2.04, pinned_n=210,
                                           pinned_win=69.52, pinned_mean=2.04))),
        baseline=dict(
            windows=dict(OLD=dict(n=210, win=69.5, mean=2.04, slip_win=69.5, slip_mean=1.84),
                         REC=dict(n=348, win=70.7, mean=1.96, slip_win=70.4, slip_mean=1.76),
                         NEW=dict(n=0, win=None, mean=None, slip_win=None, slip_mean=None)),
            money=dict(OLD=[dict(slots=3, taken=60, offered=200, cagr=20.1, mdd=-30.2)],
                       REC=[], NEW=[]),
            drift=dict(verdict="no_new_trades", n=0, min_new_trades=20, win=None, mean=None,
                       win_upper=None, frozen_win=70.81, reasons=[]),
            gate=dict(sessions=60, closed=35, open=25, longest_closed=35, first="2026-09-10",
                      last="2026-12-04", change_pct=-20.0, max_drawdown_pct=-27.7),
            provisional_total=1, provisional_new=1, newly_complete=["2026-08-31 1234: tp +19.30%"],
            live_record=dict(since="2026-06-25", through="2026-09-23", closed=8, win_pct=62.5,
                             mean_pct=-1.18, source="mobile/scan_result.json", stale=True)),
        candidates=dict(min_post_trades=30, items=[
            dict(id="demo", status="watching", registered="2026-12-07", post_n=3,
                 gates="7:ok K2:ok I4:ok", reason="post_sample_small")]))
    st.update(over)
    return st


class TestReport(unittest.TestCase):
    def test_every_text_key_exists_and_all_sections_present(self):
        body = lib.render_report(_full_state(), TEXT)
        for h in ("h_conclusion", "h_data", "h_parity", "h_baseline", "h_candidates", "h_notdone"):
            self.assertIn(TEXT[h], body)
        self.assertIn(TEXT["h_drift"], body)
        self.assertIn(TEXT["h_live"], body)
        self.assertLess(body.index(TEXT["h_conclusion"]), body.index(TEXT["h_data"]))
        # conclusion first, and it states the never-adopts promise
        self.assertIn(TEXT["concl_never_adopts"], body)

    def test_zero_new_trades_says_so_in_plain_words(self):
        body = lib.render_report(_full_state(), TEXT)
        concl = body.split(TEXT["h_data"])[0]
        self.assertIn("35", concl)                  # gate closed 35 sessions
        self.assertIn("-27.7", concl)
        self.assertIn(TEXT["concl_rule_no_new"].split("{")[0][:12], concl)
        self.assertNotIn(TEXT["concl_rule_alert"].split("{")[0], concl)

    def test_each_verdict_branch_renders(self):
        for v, key in (("sample_too_small", "concl_rule_small"), ("ok", "concl_rule_ok"),
                       ("alert", "concl_rule_alert"), ("no_new_trades", "concl_rule_no_new")):
            st = _full_state()
            st["baseline"]["drift"].update(verdict=v, n=25, win=60.0, mean=-1.0, win_upper=65.0,
                                           reasons=["win_upper_below_frozen"] if v == "alert" else [])
            body = lib.render_report(st, TEXT)
            self.assertIn(TEXT[key].split("{")[0][:10], body, v)

    def test_parity_failed_report_blocks_judgment_and_lists_differences(self):
        st = _full_state()
        st["parity"].update(status="failed", n_identical=550, n_differing=2, n_missing=1, n_extra=0,
                            differing=["2025-01-02 1000: ret: 1.0 -> 1.1"], missing=["x y"])
        body = lib.render_report(st, TEXT)
        self.assertIn(TEXT["concl_rule_blocked"], body)
        self.assertIn("2025-01-02 1000", body)
        self.assertIn(TEXT["parity_result_failed"].split("{")[0], body)

    def test_candidates_waiting_and_empty(self):
        st = _full_state()
        st["candidates"]["items"][0].update(status="awaiting_owner", reason="all_conditions_met")
        body = lib.render_report(st, TEXT)
        self.assertIn("demo", body.split(TEXT["h_data"])[0])          # named in the conclusion
        self.assertIn(TEXT["status_awaiting_owner"], body)
        st["candidates"]["items"] = []
        self.assertIn(TEXT["cand_empty"], lib.render_report(st, TEXT))

    def test_minimal_state_does_not_crash(self):
        st = dict(month="2026-12", run_date="2026-12-07", freeze_date=FREEZE,
                  recent_from=RF, errors=[])
        body = lib.render_report(st, TEXT)
        self.assertIn(TEXT["h_conclusion"], body)

    def test_no_sessions_after_freeze_is_not_called_a_crash(self):
        st = _full_state()
        st["baseline"]["gate"] = dict(sessions=0, closed=0, open=0, longest_closed=0,
                                      max_drawdown_pct=None)
        body = lib.render_report(st, TEXT)
        self.assertIn(TEXT["concl_rule_no_sessions"].split("{")[0], body)
        self.assertNotIn("-%", body)

    def test_refresh_skipped_still_reports_parity_ok(self):
        st = _full_state(refresh=dict(status="skipped", old_end="2026-09-09",
                                      new_end="2026-09-09"))
        concl = lib.render_report(st, TEXT).split(TEXT["h_data"])[0]
        self.assertIn(TEXT["concl_data_skipped_ok"].split("{")[0], concl)

    def test_refresh_skipped_wording(self):
        st = _full_state(refresh=dict(status="skipped", old_end="2026-09-09", new_end="2026-09-09"))
        body = lib.render_report(st, TEXT)
        self.assertIn(TEXT["data_skipped"].split("{")[0], body)

    def test_text_file_is_complete_for_every_status_and_reason(self):
        for k in ("status_" + s for s in lib.STATUSES):
            self.assertIn(k, TEXT)
        for k in ("session_ok", "session_partial", "session_missing", "session_phantom",
                  "session_unconfirmed", "window_OLD", "window_REC", "window_NEW"):
            self.assertIn(k, TEXT)
        for v in lib.VERDICTS:
            self.assertIn("drift_verdict_" + v, TEXT)


# ----------------------------------------------------------- live record
def _scan_doc(through="2026-12-07", closed=13):
    return {"meta": {"live_record": {
        "since": "2026-06-25", "through": through,
        "tradable": {"closed": closed, "open": 1, "win_pct": 53.8, "mean_pct": -2.74,
                     "sum_pct": -35.6}}}}


class TestLiveRecord(unittest.TestCase):
    URL = "https://example.invalid/scan_result.json"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.local = os.path.join(self.tmp, "local_scan.json")
        with open(self.local, "w", encoding="utf-8") as fh:
            json.dump(_scan_doc("2026-09-23", 8), fh)

    def test_download_wins_and_is_labelled_with_the_url_and_saved(self):
        calls = []

        def fetch(u):
            calls.append(u)
            return json.dumps(_scan_doc()).encode("utf-8")
        save = os.path.join(self.tmp, "cache", "dl.json")
        lr = lib.load_live_record(self.URL, self.local, "2026-12-07", fetch, save_to=save)
        self.assertEqual(calls, [self.URL])
        self.assertEqual(lr["source"], self.URL)
        self.assertEqual((lr["closed"], lr["through"]), (13, "2026-12-07"))
        self.assertFalse(lr["stale"])
        self.assertNotIn("fallback", lr)
        self.assertTrue(os.path.exists(save))

    def test_download_failure_falls_back_to_local_and_says_so(self):
        def boom(u):
            raise OSError("no network")
        lr = lib.load_live_record(self.URL, self.local, "2026-12-07", boom)
        self.assertEqual(lr["fallback"], "download_failed")
        self.assertEqual(lr["closed"], 8)
        self.assertTrue(lr["stale"])
        self.assertEqual(lr["source"], "local_scan.json")     # file name only
        body = lib.render_report(_full_state(baseline=dict(
            _full_state()["baseline"], live_record=lr)), TEXT)
        self.assertIn(TEXT["live_why_download_failed"], body)
        self.assertIn(TEXT["live_fallback"].split("{")[0], body)
        self.assertIn(TEXT["live_stale"].split("{")[0], body)

    def test_unparseable_download_falls_back(self):
        for raw in (b"not json", b"{}", json.dumps({"meta": {}}).encode()):
            lr = lib.load_live_record(self.URL, self.local, "2026-12-07", lambda u, r=raw: r)
            self.assertEqual(lr["fallback"], "parse_failed", raw)

    def test_nothing_usable_is_none(self):
        def boom(u):
            raise OSError("x")
        self.assertIsNone(lib.load_live_record(
            self.URL, os.path.join(self.tmp, "missing.json"), "2026-12-07", boom))

    def test_no_url_means_local_only_without_a_fallback_note(self):
        lr = lib.load_live_record(None, self.local, "2026-12-07", None)
        self.assertNotIn("fallback", lr)
        self.assertEqual(lr["closed"], 8)

    def _ctx(self, extra):
        args = cli.build_parser().parse_args(
            ["baseline", "--cache-dir", os.path.join(self.tmp, "c")] + extra)
        return cli.Ctx(args)

    def test_cli_offline_flag_skips_the_download_no_refresh_does_not(self):
        calls = []

        def fetch(u):
            calls.append(u)
            return json.dumps(_scan_doc()).encode("utf-8")
        ctx = self._ctx(["--no-refresh"])
        ctx.cfg["live_record_url"] = self.URL
        lr = cli.read_live_record(ctx, "2026-12-07", fetch=fetch)
        self.assertEqual(calls, [self.URL])
        self.assertEqual(lr["source"], self.URL)
        self.assertTrue(os.path.exists(os.path.join(ctx.cache_dir, "live_record_download.json")))
        calls[:] = []
        ctx = self._ctx(["--offline"])
        ctx.cfg["live_record_url"] = self.URL
        cli.read_live_record(ctx, "2026-12-07", fetch=fetch)
        self.assertEqual(calls, [])

    def test_cli_explicit_path_overrides_and_never_downloads(self):
        ctx = self._ctx(["--live-record", self.local])
        ctx.cfg["live_record_url"] = self.URL

        def fetch(u):
            raise AssertionError("must not download")
        lr = cli.read_live_record(ctx, "2026-12-07", fetch=fetch)
        self.assertEqual(lr["closed"], 8)
        self.assertEqual(lr["source"], "local_scan.json")

    def test_shipped_config_names_the_published_file(self):
        self.assertTrue(CFG["live_record_url"].startswith("https://"))
        bad = copy.deepcopy(CFG)
        bad["live_record_url"] = "C:/x/scan_result.json"
        with self.assertRaises(lib.ConfigError):
            lib.validate_config(bad)


class TestNoLocalPathsInReport(unittest.TestCase):
    def test_display_path(self):
        root = os.path.join(tempfile.gettempdir(), "repo_root")
        inside = os.path.join(root, "mobile", "scan_result.json")
        self.assertEqual(lib.display_path(inside, root), "mobile/scan_result.json")
        outside = os.path.join(tempfile.gettempdir(), "elsewhere", "scan.json")
        self.assertEqual(lib.display_path(outside, root), "scan.json")
        sibling = root + "_other"                     # shares a string prefix
        self.assertEqual(lib.display_path(os.path.join(sibling, "a.json"), root), "a.json")
        self.assertEqual(lib.display_path(root, root), "repo_root")

    def test_safe_rel(self):
        self.assertEqual(lib.safe_rel(r"data\backup_research_x"), "data/backup_research_x")
        self.assertEqual(lib.safe_rel(r"C:\Users\someone\a.json"), "a.json")
        self.assertEqual(lib.safe_rel("/home/someone/a.json"), "a.json")
        self.assertEqual(lib.safe_rel("https://host/a.json"), "https://host/a.json")

    def test_rendered_report_has_no_drive_letter_or_profile_path(self):
        import re
        st = _full_state()
        st["baseline"]["live_record"]["source"] = r"C:\Users\someone\AppData\x\scan.json"
        st["refresh"]["backup"]["dest"] = r"D:\somewhere\data\backup_research_2026-09-09"
        body = lib.render_report(st, TEXT)
        self.assertIsNone(re.search(r"[A-Za-z]:[\\/]", body.replace("https://", "")))
        for needle in ("Users", "AppData", "someone"):
            self.assertNotIn(needle, body)
        # a real path inside the repo stays readable
        st["baseline"]["live_record"]["source"] = "mobile/scan_result.json"
        self.assertIn("mobile/scan_result.json", lib.render_report(st, TEXT))


class TestHistoryAndMonthOverwrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _ctx(self, month, today):
        class C:
            pass
        c = C()
        c.month, c.today, c.report_dir = month, today, self.tmp
        c.text_path = str(ROOT / "config" / "research_report_text.json")
        c.cfg = CFG
        c.cache_dir = os.path.join(self.tmp, "cache")
        c.data_end = lambda: "2026-12-04"
        return c

    def test_history_replaces_same_month_and_sorts(self):
        p = os.path.join(self.tmp, "history.json")
        lib.update_history(p, dict(month="2026-12", run_date="a"))
        lib.update_history(p, dict(month="2026-11", run_date="b"))
        h = lib.update_history(p, dict(month="2026-12", run_date="c"))
        self.assertEqual([x["month"] for x in h], ["2026-11", "2026-12"])
        self.assertEqual(h[1]["run_date"], "c")
        raw = open(p, "rb").read()
        raw.decode("ascii")                                     # history.json is ASCII

    def test_rerunning_the_month_overwrites_report_and_replaces_record(self):
        c = self._ctx("2026-12", "2026-12-07")
        st = _full_state()
        cli.step_report(c, st)
        first = Path(self.tmp, "2026-12.md").read_text(encoding="utf-8")
        st2 = _full_state(run_date="2026-12-20")
        st2["baseline"]["drift"].update(verdict="sample_too_small", n=5)
        c.today = "2026-12-20"
        cli.step_report(c, st2)
        second = Path(self.tmp, "2026-12.md").read_text(encoding="utf-8")
        self.assertNotEqual(first, second)
        self.assertEqual(len([f for f in os.listdir(self.tmp) if f.endswith(".md")]), 1)
        hist = lib.read_json(os.path.join(self.tmp, "history.json"))
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["run_date"], "2026-12-20")
        self.assertEqual(hist[0]["drift"], "sample_too_small")

    def test_history_record_has_the_stable_keys(self):
        rec = lib.history_record(_full_state(), 0)
        for k in ("month", "run_date", "data_end", "parity_ok", "windows", "alerts",
                  "candidates", "drift", "exit_code", "refresh"):
            self.assertIn(k, rec)
        self.assertTrue(rec["parity_ok"])
        self.assertEqual(rec["candidates"]["demo"]["post_n"], 3)
        json.dumps(rec)


# ------------------------------------------------------------ exit codes
class TestExitCodes(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(lib.final_exit_code(_full_state()), 0)

    def test_data_alarm_beats_everything(self):
        st = _full_state()
        st["parity"]["status"] = "failed"
        st["baseline"]["drift"]["verdict"] = "alert"
        st["errors"] = ["boom"]
        self.assertEqual(lib.final_exit_code(st), 2)
        st = _full_state()
        st["refresh"]["status"] = "hole"
        self.assertEqual(lib.final_exit_code(st), 2)
        st["refresh"]["status"] = "failed"
        self.assertEqual(lib.final_exit_code(st), 2)

    def test_drift_alert_and_awaiting_owner_are_3(self):
        st = _full_state()
        st["baseline"]["drift"]["verdict"] = "alert"
        self.assertEqual(lib.final_exit_code(st), 3)
        st = _full_state()
        st["candidates"]["items"][0]["status"] = "awaiting_owner"
        self.assertEqual(lib.final_exit_code(st), 3)

    def test_small_sample_and_no_trades_are_not_alerts(self):
        st = _full_state()
        for v in ("no_new_trades", "sample_too_small", "ok"):
            st["baseline"]["drift"]["verdict"] = v
            self.assertEqual(lib.final_exit_code(st), 0, v)

    def test_tool_error_is_1_but_not_over_an_alarm(self):
        st = _full_state()
        st["errors"] = ["step failed"]
        self.assertEqual(lib.final_exit_code(st), 1)
        st["baseline"]["drift"]["verdict"] = "alert"
        self.assertEqual(lib.final_exit_code(st), 1)

    def test_main_returns_1_on_a_bad_config(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bad = os.path.join(tmp, "cfg.json")
        with open(bad, "w") as fh:
            json.dump({"freeze_date": "nope"}, fh)
        self.assertEqual(cli.main(["report", "--config", bad]), 1)
        self.assertEqual(cli.main(["report", "--config", os.path.join(tmp, "missing.json")]), 1)


class TestConfigFiles(unittest.TestCase):
    def test_shipped_config_validates(self):
        lib.validate_config(copy.deepcopy(CFG))
        self.assertEqual(CFG["freeze_date"], "2026-09-09")
        self.assertEqual(CFG["drift"]["min_new_trades"], 20)
        self.assertEqual(CFG["candidates"]["min_post_trades"], 30)

    def test_bad_config_values_are_rejected(self):
        for path, val in (("freeze_date", "2026-9-9"), ("drift.min_new_trades", 0),
                          ("candidates.min_post_trades", "x"), ("drift.boot_upper_pct", 120)):
            c = copy.deepcopy(CFG)
            node = c
            *head, last = path.split(".")
            for h in head:
                node = node[h]
            node[last] = val
            with self.assertRaises(lib.ConfigError, msg=path):
                lib.validate_config(c)

    def test_new_python_files_are_ascii(self):
        for rel in ("tools/research_monthly.py", "tools/research_monthly_lib.py",
                    "tests/test_research_monthly.py",
                    "archive/research/candidates/example_str20_floor.py"):
            (ROOT / rel).read_bytes().decode("ascii")

    def test_candidate_modules_live_where_the_validator_expects_and_are_callable(self):
        import importlib.util
        for e in lib.read_json(str(ROOT / "config" / "research_candidates.json"))["candidates"]:
            spec = importlib.util.spec_from_file_location("c_" + e["id"].replace("-", "_"),
                                                          str(ROOT / e["module"]))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            fn = getattr(mod, e["function"])
            self.assertTrue(callable(fn), e["id"])
            if e.get("example"):        # only the format example is runnable on toy dicts
                mask = fn([{"str20": 0.05}, {"str20": 0.0}, {"str20": None},
                           {"str20": float("nan")}, {}], None)
                self.assertEqual(list(mask), [True, False, False, False, False])


# ------------------------------------------------------- auto adoption
def _awaiting_state(**over):
    st = _full_state(**over)
    st["candidates"]["items"] = [
        dict(id="demo", status="awaiting_owner", registered="2026-12-07", post_n=40,
             gates="7:ok K2:ok I4:ok", reason="awaiting_adoption")]
    return st


class TestAutoAdoptWording(unittest.TestCase):
    def test_shipped_switch_is_on_and_documented(self):
        self.assertIs(CFG["auto_adopt"], True)
        self.assertTrue(CFG.get("auto_adopt_note"))
        self.assertTrue(lib.is_auto_adopt(CFG))

    def test_switch_must_be_a_bool_and_absent_means_off(self):
        c = copy.deepcopy(CFG)
        c["auto_adopt"] = "yes"
        with self.assertRaises(lib.ConfigError):
            lib.validate_config(c)
        del c["auto_adopt"]
        lib.validate_config(c)
        self.assertFalse(lib.is_auto_adopt(c))

    def test_auto_on_says_it_will_be_put_live_not_waiting_for_the_owner(self):
        body = lib.render_report(_awaiting_state(auto_adopt=True), TEXT)
        concl = body.split(TEXT["h_data"])[0]
        self.assertIn("demo", concl)
        self.assertIn(TEXT["concl_owner_waiting_auto"].split("{")[0], concl)
        self.assertNotIn(TEXT["concl_owner_waiting"].split("{")[0], body)
        self.assertNotIn(TEXT["concl_never_adopts"], body)
        self.assertIn(TEXT["concl_never_adopts_auto"], concl)
        self.assertIn("auto_adopt", concl)
        self.assertIn("git revert", concl)
        self.assertIn(TEXT["status_awaiting_owner_auto"], body)
        self.assertIn(TEXT["cand_explain_auto"].split("{")[0], body)
        notdone = body.split(TEXT["h_notdone"])[1]
        for k in TEXT["notdone_items_auto"]:
            self.assertIn(k, notdone)
        self.assertIn("auto_adopt", notdone)
        self.assertIn("git revert", notdone)
        self.assertNotIn(TEXT["notdone_items"][1], notdone)    # "only you can set adopted"

    def test_auto_off_is_worded_exactly_as_before(self):
        plain = lib.render_report(_awaiting_state(), TEXT)
        off = lib.render_report(_awaiting_state(auto_adopt=False), TEXT)
        self.assertEqual(plain, off)
        self.assertIn(TEXT["concl_owner_waiting"].split("{")[0], off)
        self.assertIn(TEXT["concl_never_adopts"], off)
        self.assertIn(TEXT["status_awaiting_owner"], off)
        self.assertIn(TEXT["cand_explain"].split("{")[0], off)
        for k in TEXT["notdone_items"]:
            self.assertIn(k, off)
        self.assertNotIn("auto_adopt", off)
        self.assertNotIn(TEXT["concl_owner_waiting_auto"].split("{")[0], off)

    def test_no_candidate_waiting_wording(self):
        on = lib.render_report(_full_state(auto_adopt=True), TEXT)
        self.assertIn(TEXT["concl_owner_none_auto"], on)
        off = lib.render_report(_full_state(auto_adopt=False), TEXT)
        self.assertIn(TEXT["concl_owner_none"], off)

    def test_adopted_candidates_are_listed_with_date_and_commit(self):
        st = _full_state(auto_adopt=True)
        st["candidates"]["items"] = [
            dict(id="demo-a", status="adopted_auto", registered="2026-12-07", post_n="-",
                 gates="-", reason="adopted", adopted_date="2027-01-05",
                 adopted_commit="abc1234def5678", strategy_version="v9"),
            dict(id="demo-b", status="adopted_by_owner", registered="2026-12-07", post_n="-",
                 gates="-", reason="adopted", adopted_date="2027-02-02",
                 adopted_commit="1234567")]
        body = lib.render_report(st, TEXT)
        self.assertIn("2027-01-05", body)
        self.assertIn("abc1234def56", body)
        self.assertIn("v9", body)
        self.assertIn("2027-02-02", body)
        self.assertIn(TEXT["status_adopted_auto"], body)
        self.assertIn(TEXT["status_adopted_by_owner"], body)
        self.assertIn(TEXT["h_adopted"], body)
        self.assertIn(TEXT["adopted_by_auto"], body)
        self.assertIn(TEXT["adopted_by_owner"], body)
        self.assertEqual(lib.final_exit_code(st), 0)      # adopted is not "attention"

    def test_adopted_baseline_note_says_pre_adoption_plus_filters(self):
        st = _full_state(auto_adopt=True)
        st["baseline"]["adopted"] = [dict(id="demo-a", of=556, kept=300)]
        st["baseline"]["pre_adoption_n"] = dict(OLD=210, REC=346, NEW=0)
        body = lib.render_report(st, TEXT)
        sec = body.split(TEXT["h_baseline"])[1].split(TEXT["h_candidates"])[0]
        self.assertIn("demo-a", sec)
        self.assertIn("556", sec)
        self.assertIn("300", sec)
        self.assertIn("70.81", sec)
        plain = lib.render_report(_full_state(auto_adopt=True), TEXT)
        self.assertNotIn(TEXT["baseline_adopted_note"].split("{")[0], plain)
        rec = lib.history_record(st, 0)
        self.assertEqual(rec["adopted_filters"], ["demo-a"])
        self.assertNotIn("adopted_filters", lib.history_record(_full_state(), 0))

    def test_step_report_takes_the_switch_from_the_config(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)

        class C:
            pass
        for flag in (True, False):
            c = C()
            c.month, c.today, c.report_dir = "2026-12", "2026-12-07", tmp
            c.text_path = str(ROOT / "config" / "research_report_text.json")
            c.cfg = dict(CFG, auto_adopt=flag)
            c.cache_dir = os.path.join(tmp, "cache")
            c.data_end = lambda: "2026-12-04"
            cli.step_report(c, _awaiting_state())
            body = Path(tmp, "2026-12.md").read_text(encoding="utf-8")
            self.assertEqual("auto_adopt" in body, flag)


class TestAdoptLib(unittest.TestCase):
    SHA = "abc1234"

    def _doc(self, status="awaiting_owner"):
        return {"candidates": [
            {"id": "demo-one", "registered": "2026-12-07", "hypothesis": "h",
             "module": "archive/research/candidates/example_str20_floor.py",
             "function": "keep_mask", "expected_direction": "up", "status": status,
             "source": "BACKTEST_LOG X"}]}

    def _adopt(self, doc, **kw):
        a = dict(cid="demo-one", by="auto", commit=self.SHA, date="2027-01-05",
                 today="2027-01-05", auto_adopt=True)
        a.update(kw)
        return lib.adopt_candidate(doc, **a)

    def test_success_writes_status_date_commit_version_and_a_record(self):
        doc = self._doc()
        rec = self._adopt(doc, strategy_version="2027.01-demo", commit="ABC1234DEF")
        e = doc["candidates"][0]
        self.assertEqual(e["status"], "adopted_auto")
        self.assertEqual((e["adopted_date"], e["adopted_commit"], e["strategy_version"]),
                         ("2027-01-05", "abc1234def", "2027.01-demo"))
        self.assertEqual((rec["kind"], rec["month"], rec["candidate"], rec["by"]),
                         ("adoption", "2027-01", "demo-one", "auto"))
        lib.validate_candidates(doc, "2027-01-05", str(ROOT))      # still a valid queue

    def test_owner_path_writes_adopted_by_owner_even_with_the_switch_off(self):
        doc = self._doc()
        self._adopt(doc, by="owner", auto_adopt=False)
        self.assertEqual(doc["candidates"][0]["status"], "adopted_by_owner")

    def test_every_refusal_leaves_the_doc_untouched(self):
        for status in ("watching", "rejected", "adopted_auto", "adopted_by_owner"):
            doc = self._doc(status)
            before = copy.deepcopy(doc)
            with self.assertRaises(lib.AdoptRefused, msg=status):
                self._adopt(doc)
            self.assertEqual(doc, before)
        bad = (dict(cid="nope"), dict(commit="xyz"), dict(commit="abc12"),
               dict(commit="a" * 41), dict(commit=None), dict(date="2027-1-5"),
               dict(date="2027-01-06"), dict(by="me"), dict(auto_adopt=False),
               dict(strategy_version="  "))
        for kw in bad:
            doc = self._doc()
            before = copy.deepcopy(doc)
            with self.assertRaises(lib.AdoptRefused, msg=str(kw)):
                self._adopt(doc, **kw)
            self.assertEqual(doc, before, str(kw))

    def test_sha_boundaries(self):
        for sha in ("a" * 7, "0123456789abcdef" * 2 + "01234567"):
            self._adopt(self._doc(), commit=sha)

    def test_adopted_statuses_never_come_out_of_decide_status(self):
        view = dict(base=dict(n=40, win=60.0, mean=1.0), kept=dict(n=20, win=70.0, mean=2.0))
        for st in ("adopted_auto", "adopted_by_owner"):
            self.assertEqual(lib.decide_status(dict(status=st, expected_direction="up"),
                                               True, view, 30)[0], st)
        for st in ("watching", "rejected", "awaiting_owner"):
            out = lib.decide_status(dict(status=st, expected_direction="up"), True, view, 30)[0]
            self.assertNotIn(out, lib.ADOPTED_STATUSES)

    def test_guard_needs_a_clean_run_and_one_adoption_per_month(self):
        run = dict(month="2027-01", run_date="2027-01-03", exit_code=3, parity_ok=True)
        self.assertEqual(lib.auto_adopt_guard([run], "2027-01"), [])
        self.assertTrue(lib.auto_adopt_guard([], "2027-01"))                 # no run at all
        self.assertTrue(lib.auto_adopt_guard([run], "2027-02"))              # other month
        self.assertTrue(lib.auto_adopt_guard([dict(run, exit_code=2)], "2027-01"))
        self.assertTrue(lib.auto_adopt_guard([dict(run, parity_ok=False)], "2027-01"))
        prior = dict(kind="adoption", month="2027-01", candidate="x", by="auto", commit="abc1234")
        self.assertTrue(lib.auto_adopt_guard([run, prior], "2027-01"))
        self.assertEqual(lib.auto_adopt_guard([run, dict(prior, by="owner")], "2027-01"), [])

    def test_validate_candidates_checks_adopted_fields_when_present(self):
        doc = self._doc("adopted_auto")
        lib.validate_candidates(doc, "2027-01-05", str(ROOT))    # fields may be absent
        doc["candidates"][0].update(adopted_date="2027-01-05", adopted_commit="abc1234")
        lib.validate_candidates(doc, "2027-01-05", str(ROOT))
        for k, v in (("adopted_commit", "zz"), ("adopted_date", "soon")):
            d = copy.deepcopy(doc)
            d["candidates"][0][k] = v
            with self.assertRaises(lib.ConfigError):
                lib.validate_candidates(d, "2027-01-05", str(ROOT))

    def test_history_keeps_adoption_records_across_month_reruns(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "history.json")
        lib.update_history(p, dict(month="2027-01", run_date="a", exit_code=3))
        rec = self._adopt(self._doc())
        lib.append_adoption(p, rec)
        lib.append_adoption(p, rec)                            # a retry does not duplicate
        h = lib.update_history(p, dict(month="2027-01", run_date="b", exit_code=0))
        self.assertEqual([(x.get("kind"), x.get("run_date")) for x in h],
                         [(None, "b"), ("adoption", None)])
        lib.update_history(p, dict(month="2026-12", run_date="c"))
        self.assertEqual([x["month"] for x in lib.read_history(p)],
                         ["2026-12", "2027-01", "2027-01"])
        open(p, "rb").read().decode("ascii")


class TestAdoptCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "cfg.json")
        self.cands = os.path.join(self.tmp, "cands.json")
        self.rep = os.path.join(self.tmp, "reports")
        self.hist = os.path.join(self.rep, "history.json")
        lib.write_json(self.cfg, dict(CFG, auto_adopt=True))
        self._queue("awaiting_owner")
        lib.write_json(self.hist, [dict(month="2027-01", run_date="2027-01-03",
                                        exit_code=3, parity_ok=True)])

    def _queue(self, status):
        lib.write_json(self.cands, {"candidates": [
            {"id": "demo-one", "registered": "2026-12-07", "hypothesis": "h",
             "module": "archive/research/candidates/example_str20_floor.py",
             "function": "keep_mask", "expected_direction": "up", "status": status,
             "source": "BACKTEST_LOG X"}]})

    def _run(self, *extra, cfg=None):
        argv = ["adopt", "demo-one", "--commit", "abc1234", "--today", "2027-01-05",
                "--config", cfg or self.cfg, "--candidates", self.cands,
                "--report-dir", self.rep] + list(extra)
        return cli.main(argv)

    def _bytes(self):
        return (open(self.cands, "rb").read(), open(self.hist, "rb").read())

    def test_success_writes_the_queue_and_the_history(self):
        self.assertEqual(self._run("--strategy-version", "v1"), 0)
        e = lib.read_json(self.cands)["candidates"][0]
        self.assertEqual((e["status"], e["adopted_date"], e["adopted_commit"],
                          e["strategy_version"]), ("adopted_auto", "2027-01-05", "abc1234", "v1"))
        h = lib.read_json(self.hist)
        self.assertEqual(h[-1]["kind"], "adoption")
        self.assertEqual((h[-1]["candidate"], h[-1]["commit"], h[-1]["by"]),
                         ("demo-one", "abc1234", "auto"))
        self.assertEqual(h[0]["run_date"], "2027-01-03")          # the run record is intact

    def test_explicit_date_and_owner(self):
        self.assertEqual(self._run("--by", "owner", "--date", "2027-01-04"), 0)
        e = lib.read_json(self.cands)["candidates"][0]
        self.assertEqual((e["status"], e["adopted_date"]), ("adopted_by_owner", "2027-01-04"))

    def test_refused_when_not_awaiting_nothing_written(self):
        for status in ("watching", "rejected", "adopted_auto"):
            self._queue(status)
            before = self._bytes()
            self.assertEqual(self._run(), 1, status)
            self.assertEqual(self._bytes(), before, status)

    def test_refused_without_the_switch_for_auto_but_owner_may(self):
        off = os.path.join(self.tmp, "off.json")
        lib.write_json(off, dict(CFG, auto_adopt=False))
        before = self._bytes()
        self.assertEqual(self._run(cfg=off), 1)
        self.assertEqual(self._bytes(), before)
        self.assertEqual(self._run("--by", "owner", cfg=off), 0)

    def test_refused_on_bad_sha_missing_commit_unknown_id(self):
        before = self._bytes()
        self.assertEqual(cli.main(["adopt", "demo-one", "--commit", "nothex!", "--today",
                                   "2027-01-05", "--config", self.cfg, "--candidates", self.cands,
                                   "--report-dir", self.rep]), 1)
        self.assertEqual(cli.main(["adopt", "demo-one", "--today", "2027-01-05",
                                   "--config", self.cfg, "--candidates", self.cands,
                                   "--report-dir", self.rep]), 1)
        self.assertEqual(cli.main(["adopt", "--commit", "abc1234", "--today", "2027-01-05",
                                   "--config", self.cfg, "--candidates", self.cands,
                                   "--report-dir", self.rep]), 1)
        self.assertEqual(cli.main(["adopt", "other", "--commit", "abc1234", "--today",
                                   "2027-01-05", "--config", self.cfg, "--candidates",
                                   self.cands, "--report-dir", self.rep]), 1)
        self.assertEqual(self._bytes(), before)

    def test_auto_refused_after_a_data_alarm_or_without_a_run(self):
        lib.write_json(self.hist, [dict(month="2027-01", run_date="2027-01-03",
                                        exit_code=2, parity_ok=False)])
        before = self._bytes()
        self.assertEqual(self._run(), 1)
        self.assertEqual(self._bytes(), before)
        lib.write_json(self.hist, [])
        before = self._bytes()
        self.assertEqual(self._run(), 1)
        self.assertEqual(self._bytes(), before)

    def test_second_automatic_adoption_in_the_same_month_is_refused(self):
        self.assertEqual(self._run(), 0)
        doc = lib.read_json(self.cands)
        doc["candidates"].append(dict(doc["candidates"][0], id="demo-two", status="awaiting_owner"))
        lib.write_json(self.cands, doc)
        before = self._bytes()
        self.assertEqual(cli.main(["adopt", "demo-two", "--commit", "def5678", "--today",
                                   "2027-01-20", "--config", self.cfg, "--candidates", self.cands,
                                   "--report-dir", self.rep]), 1)
        self.assertEqual(self._bytes(), before)

    def test_adopt_needs_no_data_and_calls_no_git(self):
        import inspect
        src = inspect.getsource(cli.cmd_adopt) + inspect.getsource(lib.adopt_candidate)
        for word in ("subprocess", "Popen", "os.system", "check_output"):
            self.assertNotIn(word, src)


class TestAdoptedInTheRun(unittest.TestCase):
    """Adopted candidates: skipped by the candidate run, filters applied to the
    baseline sample, nothing ever sets an adopted status by itself."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ts, rows = [], []
        for i in range(60):
            good = i % 2 == 0
            self.ts.append(dict(sig="2026-12-%02d" % (8 + i % 20), sid=str(2000 + i),
                                str20=0.05 if good else 0.0, dates=["x"] * 26))
            rows.append(dict(sig=self.ts[-1]["sig"], sid=self.ts[-1]["sid"],
                             ret=4.0 if good else -3.0, why="lock", exit_bar=5))
        self.d0 = pd.DataFrame(rows)
        self.d1 = self.d0.copy()

    def _entry(self, cid, status, **kw):
        e = {"id": cid, "registered": "2026-12-07", "hypothesis": "demo",
             "module": "archive/research/candidates/example_str20_floor.py",
             "function": "keep_mask", "expected_direction": "up", "status": status,
             "source": "BACKTEST_LOG N.2", "adopted_date": "2027-01-05",
             "adopted_commit": "abc1234"} if status.startswith("adopted") else {
            "id": cid, "registered": "2026-12-07", "hypothesis": "demo",
            "module": "archive/research/candidates/example_str20_floor.py",
            "function": "keep_mask", "expected_direction": "up", "status": status,
            "source": "BACKTEST_LOG N.2"}
        e.update(kw)
        return e

    def _ctx(self, entries, auto=True):
        path = os.path.join(self.tmp, "cands.json")
        lib.write_json(path, {"candidates": entries})

        class A:
            only = None

        class C:
            pass
        c = C()
        c.args, c.cand_path, c.today = A(), path, "2027-01-10"
        c.cfg = dict(CFG, auto_adopt=auto)
        c.cache_dir = self.tmp
        return c, {"parity": {"status": "ok"}}

    def _run_step(self, ctx, st):
        fake = _FakeR4(self.ts, self.d0, self.d1)
        orig = cli.get_r4
        cli.get_r4 = lambda cache: fake
        try:
            cli.step_candidates(ctx, st)
        finally:
            cli.get_r4 = orig
        return lib.read_json(ctx.cand_path)["candidates"]

    def test_adopted_entries_are_not_rerun_and_are_listed_with_their_commit(self):
        for status in lib.ADOPTED_STATUSES:
            ctx, st = self._ctx([self._entry("demo-a", status)])
            _FakeR4.calls = []
            out = self._run_step(ctx, st)
            self.assertEqual(out[0]["status"], status)
            self.assertEqual(_FakeR4.calls, [])
            item = st["candidates"]["items"][0]
            self.assertEqual((item["status"], item["reason"], item["adopted_commit"]),
                             (status, "adopted", "abc1234"))

    def test_only_refuses_an_adopted_candidate(self):
        ctx, st = self._ctx([self._entry("demo-a", "adopted_auto")])
        ctx.args.only = "demo-a"
        with self.assertRaises(lib.ConfigError):
            self._run_step(ctx, st)

    def test_awaiting_owner_is_kept_and_labelled_as_waiting_for_adoption(self):
        ctx, st = self._ctx([self._entry("demo-w", "awaiting_owner")])
        out = self._run_step(ctx, st)
        self.assertEqual(out[0]["status"], "awaiting_owner")
        self.assertEqual(st["candidates"]["items"][0]["reason"], "awaiting_adoption")
        self.assertEqual(lib.final_exit_code(st), 3)

    def test_the_run_never_writes_an_adopted_status_even_when_auto_is_on(self):
        for auto in (True, False):
            ctx, st = self._ctx([self._entry("demo-w", "watching")], auto=auto)
            out = self._run_step(ctx, st)
            self.assertEqual(out[0]["status"], "awaiting_owner")
            self.assertNotIn("adopted_date", out[0])
            self.assertNotIn("adopted_commit", out[0])

    def test_a_new_candidate_is_judged_against_the_live_rule(self):
        # demo-a (str20 >= 0.04) is live: the other candidate only sees those 30 trades
        ctx, st = self._ctx([self._entry("demo-a", "adopted_auto"),
                             self._entry("demo-b", "watching")])
        _FakeR4.calls = []
        self._run_step(ctx, st)
        self.assertEqual(_FakeR4.calls, [("demo-b", 30)])
        self.assertEqual(st["candidates"]["items"][1]["post_n"], 30)

    def test_apply_adopted_filters(self):
        adopted = [self._entry("demo-a", "adopted_auto")]
        ts, d0, d1, info = cli.apply_adopted_filters(adopted, self.ts, self.d0, self.d1)
        self.assertEqual((len(ts), len(d0), len(d1)), (30, 30, 30))
        self.assertTrue(all(t["str20"] >= 0.04 for t in ts))
        self.assertEqual([t["sid"] for t in ts], list(d0["sid"]))
        self.assertEqual((info[0]["id"], info[0]["kept"], info[0]["of"]), ("demo-a", 30, 60))
        self.assertEqual(list(d0.index), list(range(30)))
        # nothing adopted: the very same objects come back
        same = cli.apply_adopted_filters([], self.ts, self.d0, self.d1)
        self.assertIs(same[0], self.ts)
        self.assertIs(same[1], self.d0)
        self.assertEqual(same[3], [])

    def test_combined_filters_are_an_and(self):
        m = lib.combine_masks([np.array([1, 1, 0, 0], bool), np.array([1, 0, 1, 0], bool)], 4)
        self.assertEqual(list(m), [True, False, False, False])
        self.assertEqual(list(lib.combine_masks([], 3)), [True, True, True])
        with self.assertRaises(lib.ConfigError):
            lib.combine_masks([np.array([True])], 3)

    def test_parity_step_does_not_use_the_adopted_filters(self):
        import inspect
        src = inspect.getsource(cli.step_parity)
        self.assertNotIn("adopted", src)
        self.assertIn("adopted", inspect.getsource(cli.step_baseline))


if __name__ == "__main__":
    unittest.main(verbosity=2)
