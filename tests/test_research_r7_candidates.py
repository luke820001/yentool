"""
The two round-7 candidates pre-registered on 2026-12-08 (BACKTEST_LOG Q.6), the
monthly revenue refresh and the coverage line of the monthly report.
Synthetic data only: no research DB, no network. ASCII only.

    python -m unittest tests.test_research_r7_candidates -v
"""
import copy
import importlib.util
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "archive" / "research"))
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import sandbox_r7_features as ft  # noqa: E402
from ingestion import revenue_history as rh  # noqa: E402
from tools import research_monthly as cli  # noqa: E402
from tools import research_monthly_lib as lib  # noqa: E402

TEXT = lib.read_json(str(ROOT / "config" / "research_report_text.json"))
CAND_DIR = ROOT / "archive" / "research" / "candidates"


def _load(name):
    spec = importlib.util.spec_from_file_location("t_" + name, str(CAND_DIR / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FOR = _load("r7_for20_high")
YOY = _load("r7_yoy_nonneg")


# ------------------------------------------------------------------ masks
class TestForMask(unittest.TestCase):
    def test_cut_is_the_pinned_discovery_value(self):
        self.assertEqual(FOR.CUT, 0.016098309358528406)
        self.assertEqual(round(FOR.CUT * 100, 2), 1.61)          # "+1.61%" in Q.2

    def test_strictly_above_the_cut_is_taken_missing_is_not(self):
        c = FOR.CUT
        x = [np.nan, -0.5, 0.0, c, c + 1e-9, 0.2, 1.0]
        self.assertEqual(list(FOR.take_mask(x)), [False, False, False, False, True, True, True])

    def test_coverage_marks_missing(self):
        self.assertEqual(list(FOR.available_mask([np.nan, 0.0, 0.5])), [False, True, True])

    def test_keep_mask_and_coverage_use_the_feature_lookup(self):
        orig = FOR._for20
        FOR._for20 = lambda ts: np.array([0.05, np.nan, 0.0, 0.02][:len(ts)])
        try:
            ts = [{"sid": "1", "sig": "x"}] * 4
            self.assertEqual(list(FOR.keep_mask(ts, None)), [True, False, False, True])
            self.assertEqual(list(FOR.coverage(ts, None)), [True, False, True, True])
        finally:
            FOR._for20 = orig


class TestYoyMask(unittest.TestCase):
    def test_only_negative_is_dropped_missing_is_taken(self):
        cls = ["neg", "0-20", "20-50", "50+", None, float("nan")]
        self.assertEqual(list(YOY.take_mask(cls)), [False, True, True, True, True, True])

    def test_coverage_marks_missing(self):
        cls = ["neg", None, float("nan"), "50+"]
        self.assertEqual(list(YOY.available_mask(cls)), [True, False, False, True])

    def test_keep_mask_and_coverage_use_the_feature_lookup(self):
        orig = YOY._yoy_cls
        YOY._yoy_cls = lambda ts: ["neg", None, "0-20"]
        try:
            ts = [{"sid": "1", "sig": "x"}] * 3
            self.assertEqual(list(YOY.keep_mask(ts, None)), [False, True, True])
            self.assertEqual(list(YOY.coverage(ts, None)), [True, False, True])
        finally:
            YOY._yoy_cls = orig


# ------------------------------------------------- feature timing (t-1 rule)
def _cal():
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-11-03", "2026-03-31")]


def _series(cal, fn):
    n = len(cal)
    S = {k: {} for k in ("Volume_Lot", "Foreign_Net", "Trust_Net", "Dealer_Net",
                         "fin_bal", "sht_bal")}
    S["Volume_Lot"]["X"] = np.full(n, 1000.0)
    S["Foreign_Net"]["X"] = np.array([fn(i) for i in range(n)], float)
    return S


class TestFeatureTiming(unittest.TestCase):
    def test_for20_ignores_day_t_and_later(self):
        cal = _cal()
        sig = cal[60]
        i = 60
        S = _series(cal, lambda k: 30.0)
        a = ft.features_for_pairs([("X", sig)], S=S, REV={}, cal=cal)["for20"].iloc[0]
        self.assertAlmostEqual(a, 30.0 * 20 / (1000.0 * 20))
        S["Foreign_Net"]["X"][i] = 1e9                     # signal day itself
        S["Foreign_Net"]["X"][i + 1:] = -1e9               # everything after
        b = ft.features_for_pairs([("X", sig)], S=S, REV={}, cal=cal)["for20"].iloc[0]
        self.assertEqual(a, b)
        S["Foreign_Net"]["X"][i - 1] = 1e9                 # t-1 does count
        c = ft.features_for_pairs([("X", sig)], S=S, REV={}, cal=cal)["for20"].iloc[0]
        self.assertNotEqual(a, c)

    def test_for20_needs_fifteen_data_days_and_is_clipped(self):
        cal = _cal()
        S = _series(cal, lambda k: 30.0)
        S["Foreign_Net"]["X"][60 - 20:60 - 5] = np.nan      # 15 missing -> only 5 data days
        f = ft.features_for_pairs([("X", cal[60])], S=S, REV={}, cal=cal)["for20"].iloc[0]
        self.assertTrue(np.isnan(f))
        S2 = _series(cal, lambda k: 1e9)
        g = ft.features_for_pairs([("X", cal[60])], S=S2, REV={}, cal=cal)["for20"].iloc[0]
        self.assertEqual(g, 1.0)

    def test_signal_day_outside_the_calendar_is_missing_not_an_error(self):
        cal = _cal()
        S = _series(cal, lambda k: 30.0)
        F = ft.features_for_pairs([("X", "2030-01-01"), ("Y", cal[60])], S=S, REV={}, cal=cal)
        self.assertTrue(np.isnan(F["for20"].iloc[0]) and np.isnan(F["for20"].iloc[1]))

    def test_revenue_month_visible_only_after_the_10th(self):
        cal = _cal()
        REV = {"X": {(2025, 12): (110.0, 100.0), (2026, 1): (50.0, 100.0)}}
        S = _series(cal, lambda k: 0.0)
        # Feb 10 is not "after" the 10th: January is still hidden, December counts
        r10 = ft.features_for_pairs([("X", "2026-02-10")], S=S, REV=REV, cal=cal).iloc[0]
        self.assertEqual(r10["rev_month"], "2025-12")
        self.assertEqual(r10["yoy_cls"], "0-20")
        r11 = ft.features_for_pairs([("X", "2026-02-11")], S=S, REV=REV, cal=cal).iloc[0]
        self.assertEqual(r11["rev_month"], "2026-01")
        self.assertEqual(r11["yoy_cls"], "neg")
        # a figure that does not exist yet changes nothing for an earlier day
        REV2 = copy.deepcopy(REV)
        REV2["X"][(2026, 2)] = (1.0, 100.0)                  # February, public only after Mar 10
        r = ft.features_for_pairs([("X", "2026-03-10")], S=S, REV=REV2, cal=cal).iloc[0]
        self.assertEqual(r["rev_month"], "2026-01")

    def test_missing_revenue_gives_a_missing_class(self):
        cal = _cal()
        S = _series(cal, lambda k: 0.0)
        F = ft.features_for_pairs([("X", "2026-02-20"), ("Z", "2026-02-20")], S=S,
                                  REV={"X": {(2026, 1): (None, 100.0)}}, cal=cal)
        self.assertTrue(all(c is None or c != c for c in F["yoy_cls"]))
        self.assertEqual(list(YOY.take_mask(list(F["yoy_cls"]))), [True, True])
        self.assertEqual(list(YOY.available_mask(list(F["yoy_cls"]))), [False, False])


# ------------------------------------------------------------ revenue store
def _html(rows):
    out = ["<html><table>"]
    for sid, rev in rows:
        out.append("<tr align=right><td align=center>%s</td><td align=left>N%s</td>"
                   "<td>%s</td><td>100</td><td>90</td><td>1.0</td><td>2.0</td><td>3</td>"
                   "<td>4</td><td>5.0</td><td></td></tr>" % (sid, sid, rev))
    out.append("</table></html>")
    return "".join(out)


class TestRevenueRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = os.path.join(self.tmp, "rev.db")
        self.calls = []
        self.orig = rh.fetch_page
        self.addCleanup(setattr, rh, "fetch_page", self.orig)

    def _seed(self, months=((2026, 9), (2026, 10))):
        rh.fetch_page = lambda b, y, m, s, tries=3: _html([("1101", 111)])
        rh.backfill(self.db, list(months), sleep=0, log=lambda *a: None)

    def _fake(self, fn):
        def f(b, y, m, s, tries=3):
            self.calls.append((b, "%04d-%02d" % (y, m), s))
            return fn(b, y, m, s)
        rh.fetch_page = f

    def _rev(self, ym):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT rev FROM revenue WHERE ym=? AND board='TSE' AND suffix=0",
                               (ym,)).fetchall()
        finally:
            con.close()

    def test_fetches_only_the_latest_stored_month_and_the_new_ones(self):
        self._seed()
        self._fake(lambda b, y, m, s: _html([("1101", 222)]))
        rec = rh.refresh(self.db, (2026, 11), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["months"], ["2026-10", "2026-11"])
        self.assertEqual(sorted({c[1] for c in self.calls}), ["2026-10", "2026-11"])
        self.assertEqual(len(self.calls), 8)                  # 2 months x 2 boards x 2 suffixes
        self.assertEqual(self._rev("2026-09"), [(111.0,)])    # older months untouched
        self.assertEqual(self._rev("2026-10"), [(222.0,)])    # latest stored month revised
        self.assertEqual(self._rev("2026-11"), [(222.0,)])

    def test_nothing_new_still_rechecks_only_the_latest_month(self):
        self._seed()
        self._fake(lambda b, y, m, s: _html([("1101", 111)]))
        rec = rh.refresh(self.db, (2026, 10), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["months"], ["2026-10"])
        self.assertEqual(len(self.calls), 4)

    def test_failed_refetch_keeps_the_stored_rows_and_is_reported(self):
        self._seed()
        self._fake(lambda b, y, m, s: None)
        rec = rh.refresh(self.db, (2026, 11), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["status"], "partial")
        self.assertEqual(len(rec["kept"]), 4)                 # 2026-10 pages kept
        self.assertEqual(len(rec["failed"]), 4)               # 2026-11 pages never stored
        self.assertEqual(self._rev("2026-10"), [(111.0,)])

    def test_an_empty_page_never_erases_a_stored_month(self):
        self._seed()
        self._fake(lambda b, y, m, s: "<html>blocked</html>")
        rec = rh.refresh(self.db, (2026, 10), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["status"], "partial")
        self.assertEqual(self._rev("2026-10"), [(111.0,)])

    def test_month_not_published_yet_is_reported_as_empty_not_failed(self):
        self._seed()
        self._fake(lambda b, y, m, s: "" if (y, m) == (2026, 11) else _html([("1101", 111)]))
        rec = rh.refresh(self.db, (2026, 11), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["status"], "ok")
        self.assertEqual(len(rec["empty"]), 4)
        # the next run fetches 2026-10 and 2026-11 again (latest month WITH rows is 10)
        self.calls = []
        rh.refresh(self.db, (2026, 11), sleep=0, log=lambda *a: None)
        self.assertEqual(sorted({c[1] for c in self.calls}), ["2026-10", "2026-11"])

    def test_missing_store_is_not_created(self):
        self._fake(lambda b, y, m, s: _html([("1101", 1)]))
        rec = rh.refresh(self.db, (2026, 11), sleep=0, log=lambda *a: None)
        self.assertEqual(rec["status"], "missing")
        self.assertFalse(os.path.exists(self.db))
        self.assertEqual(self.calls, [])

    def test_previous_month(self):
        self.assertEqual(rh.previous_month("2026-12-08"), (2026, 11))
        self.assertEqual(rh.previous_month("2027-01-05"), (2026, 12))


class _Args(object):
    def __init__(self, **kw):
        self.no_refresh = self.offline = self.dry_run = False
        self.__dict__.update(kw)


class _Ctx(object):
    def __init__(self, **kw):
        self.args = _Args(**kw)
        self.today = "2026-12-08"


class TestTopupRevenue(unittest.TestCase):
    def setUp(self):
        self.orig = rh.refresh
        self.addCleanup(setattr, rh, "refresh", self.orig)
        self.called = []

    def _patch(self, rec=None, exc=None):
        def f(db, target, sleep=3.0, log=print):
            self.called.append(target)
            if exc:
                raise exc
            return rec
        rh.refresh = f

    def test_skipped_under_no_refresh_offline_and_dry_run(self):
        self._patch(rec=dict(status="ok"))
        for kw in (dict(no_refresh=True), dict(offline=True), dict(dry_run=True)):
            st = {}
            rec = cli.topup_revenue(_Ctx(**kw), st)
            self.assertEqual(rec["status"], "skipped", kw)
        self.assertEqual(self.called, [])

    def test_target_is_the_previous_calendar_month(self):
        self._patch(rec=dict(status="ok", failed=[], kept=[]))
        st = {}
        cli.topup_revenue(_Ctx(), st)
        self.assertEqual(self.called, [(2026, 11)])
        self.assertNotIn("warnings", st)

    def test_exception_is_a_warning_not_a_crash_and_not_an_error(self):
        self._patch(exc=RuntimeError("boom at C:\\Users\\someone\\data\\x.db"))
        st = dict(errors=[])
        rec = cli.topup_revenue(_Ctx(), st)
        self.assertEqual(rec["status"], "failed")
        self.assertEqual(st["errors"], [])
        self.assertEqual(len(st["warnings"]), 1)
        self.assertTrue(st["warnings"][0].startswith("revenue:"))

    def test_partial_and_missing_become_warnings_and_a_good_run_clears_them(self):
        self._patch(rec=dict(status="partial", failed=["TSE 2026-11 _0"], kept=[]))
        st = {"warnings": ["other: keep me"]}
        cli.topup_revenue(_Ctx(), st)
        self.assertEqual(len(st["warnings"]), 2)
        self._patch(rec=dict(status="missing"))
        cli.topup_revenue(_Ctx(), st)
        self.assertEqual(len(st["warnings"]), 2)
        self.assertTrue(any("backfill_revenue_history" in w for w in st["warnings"]))
        self._patch(rec=dict(status="ok", failed=[], kept=[]))
        cli.topup_revenue(_Ctx(), st)
        self.assertEqual(st["warnings"], ["other: keep me"])


# ------------------------------------------------ coverage in the candidate step
class _FakeR4(object):
    R = {"ride_cap": 20}

    def __init__(self, ts, d0):
        self._b = (ts, d0, d0.copy())

    def base(self, kind, gate):
        return self._b

    def report_filter(self, label, base_df, keep, base_slip=None, slots=(3,), quiet=False):
        return dict(candidate=True, seven_ok=True, money_ok=True, control_ok=True, windows={})


class _Mod(object):
    @staticmethod
    def keep_mask(ts, df):
        return np.array([t["f"] is not None for t in ts])


class _ModCov(_Mod):
    @staticmethod
    def coverage(ts, df):
        return np.array([t["f"] is not None for t in ts])


class TestCoverageInCandidateStep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # 40 trades before and 40 after the registration date; every 4th has no feature
        self.ts, rows = [], []
        for i in range(80):
            sig = "2026-12-%02d" % (1 + i) if i < 7 else "2027-%02d-%02d" % (1 + i // 28, 1 + i % 28)
            self.ts.append(dict(sig=sig, sid=str(3000 + i), f=None if i % 4 == 0 else 1.0,
                                dates=["x"] * 26))
            rows.append(dict(sig=sig, sid=str(3000 + i), ret=3.0 if i % 2 else -1.0,
                             why="lock", exit_bar=5))
        self.d0 = pd.DataFrame(rows)
        self.post = int((self.d0["sig"] > "2026-12-08").sum())
        self.post_missing = int(((self.d0["sig"] > "2026-12-08")
                                 & np.array([t["f"] is None for t in self.ts])).sum())

    def _run(self, mod):
        doc = {"candidates": [{
            "id": "demo", "registered": "2026-12-08", "hypothesis": "demo",
            "module": "archive/research/candidates/example_str20_floor.py",
            "function": "keep_mask", "expected_direction": "up", "status": "watching",
            "enabled": True, "source": "demo"}]}
        path = os.path.join(self.tmp, "cands.json")
        lib.write_json(path, doc)

        class C(object):
            pass
        c = C()
        c.args = _Args(only=None)
        c.cand_path, c.today, c.cfg, c.cache_dir = path, "2026-12-08", \
            lib.read_json(str(ROOT / "config" / "research_monthly.json")), self.tmp
        st = {"parity": {"status": "ok"}}
        fake = _FakeR4(self.ts, self.d0)
        o1, o2 = cli.get_r4, cli._load_candidate_module
        cli.get_r4 = lambda cache: fake
        cli._load_candidate_module = lambda entry: mod
        try:
            cli.step_candidates(c, st)
        finally:
            cli.get_r4, cli._load_candidate_module = o1, o2
        return st["candidates"]["items"][0]

    def test_coverage_counts_are_recorded_when_the_module_has_the_function(self):
        item = self._run(_ModCov)
        self.assertEqual(item["coverage"], dict(total=80, missing=20, post_n=self.post,
                                                post_missing=self.post_missing))

    def test_no_coverage_function_no_coverage_key(self):
        self.assertNotIn("coverage", self._run(_Mod))

    def test_coverage_failure_is_recorded_and_the_gate_run_completes(self):
        class Bad(_Mod):
            @staticmethod
            def coverage(ts, df):
                raise ValueError("no data")
        item = self._run(Bad)
        self.assertIn("ValueError", item["coverage"]["error"])
        self.assertIn("status", item)


class TestCoverageInReport(unittest.TestCase):
    def _state(self, cov=None):
        item = dict(id="demo", status="watching", registered="2026-12-08", post_n=3,
                    gates="7:ok K2:ok I4:ok", reason="post_sample_small")
        if cov is not None:
            item["coverage"] = cov
        return dict(month="2026-12", run_date="2026-12-08", freeze_date="2026-09-09",
                    recent_from="2023-09-18", errors=[],
                    candidates=dict(min_post_trades=30, items=[item]))

    def test_report_without_coverage_has_no_coverage_section(self):
        a = lib.render_report(self._state(), TEXT)
        self.assertNotIn(TEXT["h_coverage"], a)
        self.assertEqual(a, lib.render_report(self._state(cov=None), TEXT))

    def test_report_with_coverage_shows_the_missing_counts(self):
        body = lib.render_report(self._state(dict(total=556, missing=6, post_n=12,
                                                  post_missing=2)), TEXT)
        self.assertIn(TEXT["h_coverage"], body)
        self.assertIn("| demo | 556 | 6 | 12 | 2 |", body)
        self.assertLess(body.index(TEXT["h_candidates"]), body.index(TEXT["h_coverage"]))

    def test_coverage_error_is_shown(self):
        body = lib.render_report(self._state(dict(error="ValueError: no data")), TEXT)
        self.assertIn("ValueError: no data", body)

    def test_history_keeps_post_missing_only_for_candidates_that_have_coverage(self):
        rec = lib.history_record(self._state(dict(total=5, missing=1, post_n=2, post_missing=1)), 0)
        self.assertEqual(rec["candidates"]["demo"]["post_missing"], 1)
        rec = lib.history_record(self._state(), 0)
        self.assertNotIn("post_missing", rec["candidates"]["demo"])

    def test_revenue_line_and_warning_in_the_report(self):
        st = self._state()
        st["data_end"] = "2026-12-07"
        st["refresh"] = dict(status="ok", old_end="2026-12-04", new_end="2026-12-07",
                             revenue=dict(status="partial", latest_before="2026-10",
                                          target="2026-11", fetched=8, failed=["a"],
                                          kept=[], empty=["TSE 2026-11 _0"]))
        st["warnings"] = ["revenue: 1 page(s) not refreshed: a"]
        body = lib.render_report(st, TEXT)
        self.assertIn("2026-11", body.split(TEXT["h_data"])[1].split(TEXT["h_parity"])[0])
        self.assertIn("revenue: 1 page(s)", body.split(TEXT["h_data"])[0])   # in the conclusion
        # a skipped revenue refresh prints nothing
        st["refresh"]["revenue"] = dict(status="skipped")
        st["warnings"] = []
        self.assertNotIn("MOPS", lib.render_report(st, TEXT))


# ------------------------------------------------------------------- files
class TestFiles(unittest.TestCase):
    def test_new_python_files_are_ascii(self):
        for rel in ("archive/research/candidates/r7_for20_high.py",
                    "archive/research/candidates/r7_yoy_nonneg.py",
                    "archive/research/sandbox_r7_features.py",
                    "ingestion/revenue_history.py",
                    "tests/test_research_r7_candidates.py"):
            (ROOT / rel).read_bytes().decode("ascii")

    def test_queue_entries_are_registered_watching_and_valid(self):
        doc = lib.read_json(str(ROOT / "config" / "research_candidates.json"))
        entries = lib.validate_candidates(doc, "2026-12-08", str(ROOT))
        by = {e["id"]: e for e in entries}
        for cid, mod in (("r7-for20-high", "r7_for20_high"), ("r7-yoy-nonneg", "r7_yoy_nonneg")):
            e = by[cid]
            self.assertEqual((e["registered"], e["status"], e["expected_direction"]),
                             ("2026-12-08", "watching", "up"))
            self.assertTrue(e.get("enabled", True))
            self.assertTrue(e["module"].endswith(mod + ".py"))
            self.assertIn("never tested on the 556", e["source"])
            self.assertTrue(callable(getattr(_load(mod), "coverage")))


if __name__ == "__main__":
    unittest.main()
