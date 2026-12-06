"""
2026-12-06: one bad row must not keep a whole session provisional, and a
failure that repeats itself must not be rescanned all night.

Evidence (Actions logs, scan.yml runs 2026-11-13 .. 12-03):
  * sup_gap_mismatch on 5202 (11-30) and 1416 (12-01, 12-03) was OUR rounding:
    Sup_Gap_Pct came from the raw MA10 while Support_Used was published to two
    decimals -- on a ~15 TWD stock that is 0.03 percentage points, past the
    check's tolerance. Reproduced from the yfinance history of both names.
  * close_outside_range on 2468 / 6148 / 3701 / 6140: every one of those bars
    closed exactly at the day's high or low (limit locks, closing auction), the
    exchange's own bar is consistent, and the scanner's integrity audit had
    already flagged the same row (integrity_not_ok x1: "ohlc:" flag,
    Integrity_OK false, never buyable).
  * Each such session was rescanned up to nine times, the last after 04:00.

    python -m unittest tests.test_check_isolation_retry -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import scanner.list_freeze as lf
from analyzer.support_resistance import calc_all
from scanner.result_checks import append_history, check_payload
from tests.test_list_freeze import (DATE, MODE, GateRun, final_block,
                                    good_meta, pages_payload)
from tests.test_result_checks import clean_payload, clean_quotes, clean_row, codes

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# root cause 1: Sup_Gap_Pct from the published (rounded) support
# --------------------------------------------------------------------------
def _frame(closes):
    n = len(closes)
    return pd.DataFrame({
        "date": pd.date_range("2026-06-01", periods=n, freq="B").strftime("%Y-%m-%d"),
        "open": closes, "high": [c + 0.3 for c in closes],
        "low": [c - 0.3 for c in closes], "close": closes,
        "Volume_Lot": [1000.0] * n,
    })


class SupportGapUsesThePublishedSupport(unittest.TestCase):
    def setUp(self):
        # a ~15 TWD name whose nearest support below the close is MA10 =
        # 14.745 -> published 14.74; the old code measured the gap from the raw
        # 14.745 and published 9.53 against an identity of 9.5658
        base = [round(12 + 0.05 * i, 2) for i in range(50)]
        last10 = [14.35, 14.35, 14.5, 14.45, 14.65, 14.7, 14.75, 14.8, 14.75, 16.15]
        self.closes = base + last10
        self.sr = calc_all(_frame(self.closes))

    def test_ma10_is_the_support_and_is_not_on_two_decimals(self):
        ma10 = sum(self.closes[-10:]) / 10
        self.assertNotEqual(round(ma10, 2), ma10)
        self.assertEqual(self.sr["Support_Used"], round(ma10, 2))

    def test_published_identity_holds(self):
        close, sup = 16.15, self.sr["Support_Used"]
        self.assertAlmostEqual(self.sr["Sup_Gap_Pct"],
                               round((close - sup) / sup * 100, 2), places=9)
        raw = (close - sum(self.closes[-10:]) / 10) / (sum(self.closes[-10:]) / 10) * 100
        # what the old code published differs by more than the check allows
        self.assertGreater(abs(round(raw, 2) - (close - sup) / sup * 100), 0.03)

    def test_the_check_passes_on_a_row_built_from_it(self):
        close = 16.15
        row = clean_row(close=close)
        row.update(Support_Used=self.sr["Support_Used"],
                   Sup_Gap_Pct=self.sr["Sup_Gap_Pct"],
                   Resist_60H=self.sr["Resist_60H"],
                   Res_Gap_Pct=self.sr["Res_Gap_Pct"],
                   Squeeze=self.sr["Squeeze"],
                   High_Today=16.45, Low_Today=15.85)
        p = clean_payload([row])
        rep = check_payload(p, quotes=clean_quotes(p["rows"]))
        self.assertNotIn("sup_gap_mismatch", codes(rep))
        self.assertNotIn("res_gap_mismatch", codes(rep))


# --------------------------------------------------------------------------
# isolation: a bar the row's own integrity audit already quarantined
# --------------------------------------------------------------------------
def _bad_bar_row(sid="2468", **over):
    """close 312 below a Low_Today of 313: the published low did not include
    the closing print (the 2026-11 pattern), and the integrity audit saw it."""
    r = clean_row(sid=sid)
    r.update(Low_Today=313.0, Integrity_OK=False, Integrity_Flags="ohlc:1",
             Buy_Ready=False, Buy_Block="integrity")
    r.update(over)
    return r


def _report(rows):
    p = clean_payload(rows)
    return check_payload(p, quotes=clean_quotes(p["rows"]))


def _item(rep, code):
    return [i for i in rep["items"] if i["code"] == code]


class OneBadRowIsIsolated(unittest.TestCase):
    def test_quarantined_row_is_recorded_at_warn_and_the_list_can_finalize(self):
        rep = _report([_bad_bar_row(), clean_row(sid="6426")])
        it = _item(rep, "close_outside_range")
        self.assertEqual(len(it), 1)
        self.assertEqual(it[0]["level"], "warn")
        self.assertEqual(it[0]["sample"], ["2468"])
        self.assertIn("isolated", it[0]["detail"])
        self.assertNotEqual(rep["status"], "fail")
        meta = good_meta(checks={"status": rep["status"]}, count=2,
                         scan_time=DATE + " 15:05:00")
        self.assertEqual(lf.finality(meta), (lf.STATE_FINAL, []))

    def test_the_code_still_reaches_the_history(self):
        rep = _report([_bad_bar_row()])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "h.json")
            append_history(path, rep, {"data_date": DATE, "scan_time": "t"})
            run = json.load(open(path, encoding="utf-8"))["runs"][-1]
        self.assertIn("close_outside_range", run["codes"])
        self.assertEqual(run["error_sig"], {})        # a warn is not a failure

    def test_a_row_that_claims_to_be_sound_still_fails(self):
        rep = _report([_bad_bar_row(Integrity_OK=True, Integrity_Flags="")])
        self.assertIn("close_outside_range", codes(rep, "error"))
        self.assertEqual(rep["status"], "fail")

    def test_untrustworthy_for_another_reason_is_not_isolation(self):
        rep = _report([_bad_bar_row(Integrity_Flags="split:1")])
        self.assertIn("close_outside_range", codes(rep, "error"))

    def test_a_buyable_row_is_never_isolated(self):
        rep = _report([_bad_bar_row(Buy_Ready=True, Buy_Block=None)])
        self.assertIn("close_outside_range", codes(rep, "error"))

    def test_one_unisolated_hit_fails_the_code(self):
        rep = _report([_bad_bar_row(),
                       _bad_bar_row(sid="3701", Integrity_OK=True, Integrity_Flags="")])
        it = _item(rep, "close_outside_range")
        self.assertEqual([i["level"] for i in it], ["error"])
        self.assertEqual(it[0]["count"], 2)

    def test_other_errors_on_the_isolated_row_are_not_softened(self):
        rep = _report([_bad_bar_row(Sup_Gap_Pct=99.0)])
        self.assertIn("sup_gap_mismatch", codes(rep, "error"))


# --------------------------------------------------------------------------
# retry bound
# --------------------------------------------------------------------------
SIG = {"close_outside_range": ["2468"]}


def run_entry(status="fail", sig=None, session=DATE, t="15:05"):
    return {"session_date": session, "scan_time": "{} {}:00".format(session, t),
            "status": status, "codes": sorted(sig or SIG),
            "error_sig": dict(SIG if sig is None else sig)}


def prov_status(reasons=("checks_fail",), session=DATE):
    block = lf.list_status_block(good_meta(
        session_date=session, data_date=session,
        checks={"status": "fail"}, scan_time=session + " 15:05:00"))
    block["reasons"] = list(reasons)
    block["state"] = lf.STATE_PROVISIONAL
    return lf.pages_status(pages_payload(block))


class FailureSignature(unittest.TestCase):
    def test_error_items_only(self):
        rep = {"items": [
            {"level": "error", "code": "a", "sample": ["2", "1"]},
            {"level": "warn", "code": "b", "sample": ["3"]},
            {"level": "info", "code": "c"}]}
        self.assertEqual(lf.failure_signature(rep), {"a": ["1", "2"]})
        self.assertEqual(lf.failure_signature(None), {})

    def test_history_carries_it(self):
        rep = _report([_bad_bar_row(Integrity_OK=True, Integrity_Flags="")])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "h.json")
            append_history(path, rep, {"data_date": DATE, "scan_time": "t"})
            run = json.load(open(path, encoding="utf-8"))["runs"][-1]
        self.assertEqual(run["error_sig"], {"close_outside_range": ["2468"]})


class RepeatedFailure(unittest.TestCase):
    def test_three_identical_failures_in_a_row(self):
        runs = [run_entry(t=t) for t in ("15:05", "16:20", "17:35")]
        got = lf.repeated_failure(runs, DATE)
        self.assertEqual((got["runs"], got["signature"]), (3, SIG))

    def test_two_are_not_enough(self):
        self.assertIsNone(lf.repeated_failure([run_entry(), run_entry()], DATE))

    def test_a_changed_failure_restarts_the_count(self):
        runs = [run_entry(), run_entry(),
                run_entry(sig={"close_outside_range": ["3701"]})]
        self.assertIsNone(lf.repeated_failure(runs, DATE))

    def test_a_pass_in_between_restarts_the_count(self):
        runs = [run_entry(), run_entry(), run_entry(status="warn", sig={}),
                run_entry(), run_entry()]
        self.assertIsNone(lf.repeated_failure(runs, DATE))

    def test_other_sessions_do_not_count(self):
        runs = [run_entry(session="2026-09-11")] * 3 + [run_entry()]
        self.assertIsNone(lf.repeated_failure(runs, DATE))

    def test_entries_without_a_signature_never_count(self):
        runs = [dict(run_entry(), error_sig=None) for _ in range(3)]
        self.assertIsNone(lf.repeated_failure(runs, DATE))
        old = [{k: v for k, v in run_entry().items() if k != "error_sig"}] * 3
        self.assertIsNone(lf.repeated_failure(old, DATE))


class RetryCap(unittest.TestCase):
    RUNS = [run_entry(t=t) for t in ("15:05", "16:20", "17:35")]

    def test_caps_a_checks_only_provisional_list(self):
        cap = lf.retry_cap(DATE, prov_status(), self.RUNS)
        self.assertEqual(cap["action"], lf.ACTION_CAPPED)
        self.assertEqual(cap["signature"], SIG)

    def test_transient_reasons_keep_the_retry(self):
        for extra in ("degraded", "data_lag", "regime_stale", "regime_unknown",
                      "too_early", "unchecked"):
            self.assertIsNone(lf.retry_cap(
                DATE, prov_status(("checks_fail", extra)), self.RUNS), extra)

    def test_forced_pages_unreachable_final_or_other_session(self):
        self.assertIsNone(lf.retry_cap(DATE, prov_status(), self.RUNS, forced=True))
        self.assertIsNone(lf.retry_cap(DATE, None, self.RUNS))
        final = lf.pages_status(pages_payload(final_block()))
        self.assertIsNone(lf.retry_cap(DATE, final, self.RUNS))
        self.assertIsNone(lf.retry_cap(DATE, prov_status(session="2026-09-11"),
                                       self.RUNS))

    def test_exit_code_is_new(self):
        self.assertEqual((lf.EXIT_FROZEN, lf.EXIT_AMENDED, lf.EXIT_RETRY_CAPPED),
                         (3, 4, 5))
        self.assertEqual(lf.SAME_FAILURE_CAP, 3)


class RetryCapInTheScan(GateRun):
    def _run(self, runs, pages):
        with tempfile.TemporaryDirectory() as d:
            hist = Path(d) / "scan_checks.json"
            hist.write_text(json.dumps({"runs": runs}), encoding="utf-8")
            import config.settings as cfg
            with mock.patch.object(cfg, "SCAN_CHECKS_FILE", hist):
                return self.run_scan({}, env={"PAGES_URL": "https://o.github.io/yentool"},
                                     pages=pages)

    def _pages(self, reasons=("checks_fail",)):
        block = lf.list_status_block(good_meta(checks={"status": "fail"},
                                               scan_time=DATE + " 15:05:00"))
        block["reasons"], block["state"] = list(reasons), lf.STATE_PROVISIONAL
        return pages_payload(block)

    def test_capped_before_any_fetch(self):
        import scan_headless as sh
        out = self._run(RetryCap.RUNS, self._pages())
        self.assertEqual(out, sh.CAPPED)
        self.m["refresh_market"].assert_not_called()
        self.m["get_candidate_list"].assert_not_called()
        self.assert_nothing_written()

    def test_a_transient_reason_still_rescans(self):
        out = self._run(RetryCap.RUNS, self._pages(("checks_fail", "regime_stale")))
        self.assertIsInstance(out, pd.DataFrame)
        self.m["refresh_market"].assert_called_once()

    def test_two_failures_still_rescan(self):
        out = self._run(RetryCap.RUNS[:2], self._pages())
        self.assertIsInstance(out, pd.DataFrame)

    def test_main_exits_5(self):
        import scan_headless as sh
        with mock.patch.object(sh, "run_scan", return_value=sh.CAPPED), \
                mock.patch("sys.argv", ["scan_headless.py"]):
            with self.assertRaises(SystemExit) as cm:
                sh.main()
        self.assertEqual(cm.exception.code, 5)


class WorkflowKnowsExit5(unittest.TestCase):
    def test_scan_yml_arm(self):
        yml = (ROOT / ".github" / "workflows" / "scan.yml").read_text(encoding="utf-8")
        case = yml.split('case "$code" in', 1)[1].split("esac", 1)[0]
        arm = case.split("\n            5)", 1)[1].split(";;", 1)[0]
        self.assertIn("published=false", arm)       # nothing to upload
        self.assertIn("frozen=true", arm)           # the commit step treats it as frozen
        self.assertNotIn('exit "$code"', arm)       # not a red build


if __name__ == "__main__":
    unittest.main()
