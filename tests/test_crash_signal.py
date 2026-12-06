"""
scanner/crash_signal.py -- the crash-entry sleeve readout (meta.crash).

Display only: it must never change Buy_Ready, enter_ok, the regime or a gate,
and it must never raise into the scan. The episode rules are the sandbox's
(archive/research/sandbox_crash_entry.py); the reference numbers are
docs/STRATEGY.md section 4's.

    python -m unittest tests.test_crash_signal -v
"""
import json
import re
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import scanner.crash_signal as cs

ROOT = Path(__file__).resolve().parent.parent

# TAIEX closes (yfinance ^TWII through ingestion.market_index, 2026-12-06),
# one decimal. 10-23 is absent from the feed; 09-25, 09-28, 10-09, 10-26 are
# exchange holidays.
NOV_2026 = [
    ("2026-09-01", 46948.7), ("2026-09-02", 46164.7), ("2026-09-03", 45857.7), ("2026-09-04", 46551.1),
    ("2026-09-07", 47326.3), ("2026-09-08", 47105.8), ("2026-09-09", 47183.4), ("2026-09-10", 46940.5),
    ("2026-09-11", 46184.9), ("2026-09-14", 45862.5), ("2026-09-15", 45511.5), ("2026-09-16", 45848.9),
    ("2026-09-17", 46288.0), ("2026-09-18", 47180.8), ("2026-09-21", 47718.8), ("2026-09-22", 47800.2),
    ("2026-09-23", 48157.3), ("2026-09-24", 48024.6), ("2026-09-29", 47632.0), ("2026-09-30", 47940.1),
    ("2026-10-01", 48353.5), ("2026-10-02", 48475.7), ("2026-10-05", 49712.0), ("2026-10-06", 49822.6),
    ("2026-10-07", 49806.4), ("2026-10-08", 49313.4), ("2026-10-12", 49302.0), ("2026-10-13", 48341.3),
    ("2026-10-14", 48625.8), ("2026-10-15", 46969.9), ("2026-10-16", 47111.3), ("2026-10-19", 46822.1),
    ("2026-10-20", 46292.9), ("2026-10-21", 46887.8), ("2026-10-22", 46041.4), ("2026-10-27", 46096.2),
    ("2026-10-28", 47035.6), ("2026-10-29", 46368.3), ("2026-10-30", 45211.8), ("2026-11-02", 44920.1),
    ("2026-11-03", 43307.5), ("2026-11-04", 42948.9), ("2026-11-05", 41574.7), ("2026-11-06", 39701.6),
    ("2026-11-09", 41661.7), ("2026-11-10", 42711.9), ("2026-11-11", 44257.1), ("2026-11-12", 43091.9),
    ("2026-11-13", 43675.1), ("2026-11-16", 41040.1), ("2026-11-17", 40092.1), ("2026-11-18", 40194.9),
    ("2026-11-19", 38426.9), ("2026-11-20", 36033.3), ("2026-11-23", 36811.9), ("2026-11-24", 40122.4),
    ("2026-11-25", 38195.4), ("2026-11-26", 39151.8), ("2026-11-27", 39308.1), ("2026-11-30", 41119.6),
    ("2026-12-01", 41540.0), ("2026-12-02", 41252.0), ("2026-12-03", 42043.1), ("2026-12-04", 40963.5),
]


def series(closes, start="2025-01-01"):
    """Weekday dates for a list of closes."""
    d = date.fromisoformat(start)
    out = []
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out, list(closes)


def flat(n=30, level=100.0):
    return [level] * n


def nov(upto):
    pairs = [p for p in NOV_2026 if p[0] <= upto]
    return [p[0] for p in pairs], [p[1] for p in pairs]


class TriggerBoundaries(unittest.TestCase):
    # Plain `<=` on floats, as in the sandbox: a close one hundredth beyond
    # the threshold fires, one hundredth short does not.
    def test_one_day_minus_5_fires_minus_4_99_does_not(self):
        d, c = series(flat() + [94.99])
        self.assertTrue(cs.evaluate(d, c)["lit"]["r1"])
        d, c = series(flat() + [95.01])
        ev = cs.evaluate(d, c)
        self.assertFalse(ev["lit"]["r1"])
        self.assertEqual(ev["state"], cs.STATE_IDLE)

    def test_five_day_minus_7(self):
        # five gentle down days, none of them -5% on its own
        steps = [100.0, 98.5, 97.0, 95.5, 94.0, 92.99]
        d, c = series(flat(25) + steps)
        ev = cs.evaluate(d, c)
        self.assertTrue(ev["lit"]["r5"])
        self.assertFalse(ev["lit"]["r1"])
        d, c = series(flat(25) + steps[:-1] + [93.01])
        self.assertFalse(cs.evaluate(d, c)["lit"]["r5"])

    def test_twenty_day_minus_10(self):
        drift = [100.0 - 0.5 * i for i in range(20)] + [89.99]   # 100 -> 89.99
        d, c = series(flat(10) + drift)
        ev = cs.evaluate(d, c)
        self.assertTrue(ev["lit"]["r20"])
        self.assertFalse(ev["lit"]["r5"])
        d, c = series(flat(10) + drift[:-1] + [90.01])
        self.assertFalse(cs.evaluate(d, c)["lit"]["r20"])

    def test_readouts_and_thresholds(self):
        d, c = series(flat() + [94.99])
        out = cs.build(d, c, d[-1])
        self.assertEqual(out["thresholds"], {"r1": -5.0, "r5": -7.0, "r20": -10.0})
        self.assertEqual(out["readouts"]["r1"], -5.01)
        self.assertEqual(out["readouts"]["r20"], -5.01)


class Episodes(unittest.TestCase):
    def crash(self, gap_bars, tail_up=True):
        """a -5.1% day, gap_bars - 1 unchanged closes (not up days), another
        -5.1% day; the 5- and 20-day returns stay above their thresholds."""
        c = flat(30)
        c.append(c[-1] * 0.949)                     # trigger 1
        for _ in range(gap_bars - 1):
            c.append(c[-1])                         # unchanged: not an up day
        c.append(c[-1] * 0.949)                     # trigger 2
        if tail_up:
            c.append(c[-1] * 1.01)
        return series(c)

    def test_triggers_ten_bars_apart_are_one_episode(self):
        d, c = self.crash(10)
        ep = cs.evaluate(d, c)["episode"]
        self.assertEqual(ep["start_date"], d[30])
        self.assertEqual(ep["trigger_days"], 2)

    def test_eleven_bars_apart_is_a_new_episode(self):
        d, c = self.crash(11)
        ep = cs.evaluate(d, c)["episode"]
        self.assertEqual(ep["start_date"], d[41])
        self.assertEqual(ep["trigger_days"], 1)

    def test_entry_is_the_first_up_day_after_the_start(self):
        d, c = self.crash(10)
        ev = cs.evaluate(d, c)
        # no up day until the bar after trigger 2
        self.assertEqual(ev["episode"]["entry_date"], d[-1])
        self.assertEqual(ev["state"], cs.STATE_ACTIVE)
        self.assertEqual(ev["episode"]["session"], 0)

    def test_an_up_trigger_day_is_not_its_own_entry(self):
        # a 20-day trigger on an UP day: entry waits for a LATER up day
        # a +10% day to 110, a gentle 19-bar slide to 97 (no trigger), then
        # an UP day to 98: r20 = 98 / 110 - 1 = -10.9% fires on an up day
        slide = [110.0 - 13.0 / 19 * k for k in range(1, 20)]
        d, c = series(flat(30) + [110.0] + slide + [98.0, 97.5, 97.9])
        ev = cs.evaluate(d, c)
        self.assertEqual(ev["episode"]["start_date"], d[50])
        self.assertEqual(ev["episode"]["entry_date"], d[52])
        self.assertNotEqual(ev["episode"]["entry_date"], ev["episode"]["start_date"])

    def test_waiting_for_the_up_day(self):
        c = flat(30) + [94.0, 93.0, 92.0]
        d, c = series(c)
        ev = cs.evaluate(d, c)
        self.assertEqual(ev["state"], cs.STATE_TRIGGERED)
        self.assertIsNone(ev["episode"]["entry_date"])

    def test_no_up_day_within_the_window(self):
        c = flat(30) + [94.0] + [94.0 - 0.01 * i for i in range(1, 16)]
        d, c = series(c)
        ev = cs.evaluate(d, c)
        self.assertEqual(ev["state"], cs.STATE_DONE)
        self.assertEqual(ev["episode"]["end_reason"], "no_up_day")

    def test_hold_completes_then_shows_done_then_idle(self):
        base = flat(30) + [94.0, 95.0]                 # trigger, up day (entry)
        quiet = [95.0 + 0.01 * i for i in range(1, 60)]
        for extra, want in ((39, cs.STATE_ACTIVE), (40, cs.STATE_DONE),
                            (40 + cs.DONE_SHOW, cs.STATE_DONE),
                            (41 + cs.DONE_SHOW, cs.STATE_IDLE)):
            d, c = series(base + quiet[:extra])
            ev = cs.evaluate(d, c)
            self.assertEqual(ev["state"], want, extra)
        self.assertIsNone(ev["episode"])
        self.assertEqual(ev["last_episode"]["end_reason"], "hold_complete")
        self.assertEqual(ev["last_episode"]["session"], cs.HOLD_SESSIONS)


class November2026(unittest.TestCase):
    def test_triggers_and_dates(self):
        d, c = nov("2026-12-04")
        ep = cs.evaluate(d, c)["episode"]
        by = {t["kind"]: t for t in ep["triggers"]}
        self.assertEqual((by["r20"]["first_date"], by["r20"]["first_pct"]),
                         ("2026-11-03", -10.44))
        self.assertEqual((by["r5"]["first_date"], by["r5"]["first_pct"]),
                         ("2026-11-04", -8.69))
        self.assertEqual(by["r1"]["first_date"], "2026-11-16")
        self.assertEqual(by["r1"]["first_pct"], -6.03)
        self.assertEqual((by["r1"]["last_date"], by["r1"]["worst_pct"]),
                         ("2026-11-20", -6.23))
        self.assertEqual(by["r1"]["days"], 2)
        self.assertEqual(ep["start_date"], "2026-11-03")

    def test_active_session_19_on_12_04(self):
        d, c = nov("2026-12-04")
        out = cs.build(d, c, "2026-12-04")
        self.assertEqual(out["state"], cs.STATE_ACTIVE)
        ep = out["episode"]
        self.assertEqual((ep["entry_date"], ep["entry_close"]), ("2026-11-09", 41661.7))
        self.assertEqual(ep["session"], 19)
        self.assertEqual((ep["low_date"], ep["low_close"]), ("2026-11-20", 36033.3))
        self.assertEqual(ep["since_entry_pct"], round((40963.5 / 41661.7 - 1) * 100, 2))
        self.assertEqual(out["lit"], {"r1": False, "r5": False, "r20": False})
        self.assertIn("2026-11-09", out["text"]["headline"])

    def test_the_story_day_by_day(self):
        for day, want in (("2026-11-02", cs.STATE_IDLE),
                          ("2026-11-03", cs.STATE_TRIGGERED),
                          ("2026-11-06", cs.STATE_TRIGGERED),
                          ("2026-11-09", cs.STATE_ACTIVE)):
            d, c = nov(day)
            self.assertEqual(cs.build(d, c, day)["state"], want, day)


class FailClosed(unittest.TestCase):
    def test_stale_index_is_unknown_and_lights_nothing(self):
        d, c = nov("2026-11-20")
        out = cs.build(d, c, "2026-11-23")
        self.assertEqual(out["state"], cs.STATE_UNKNOWN)
        self.assertFalse(out["ok"])
        self.assertFalse(out["is_current"])
        self.assertEqual(out["as_of_date"], "2026-11-20")
        self.assertEqual(out["lit"], {"r1": False, "r5": False, "r20": False})
        self.assertIsNone(out["episode"])

    def test_unknown_reference_is_not_current(self):
        d, c = nov("2026-11-20")
        self.assertEqual(cs.build(d, c, None)["state"], cs.STATE_UNKNOWN)

    def test_bars_after_the_session_are_ignored(self):
        d, c = nov("2026-12-04")
        out = cs.build(d, c, "2026-11-06")
        self.assertEqual((out["as_of_date"], out["state"]),
                         ("2026-11-06", cs.STATE_TRIGGERED))

    def test_too_short_is_unknown(self):
        d, c = series(flat(10))
        self.assertEqual(cs.build(d, c, d[-1])["state"], cs.STATE_UNKNOWN)

    def test_never_raises(self):
        for args in ((["x"], ["y"], "2026-01-01"), (None, None, None),
                     ([1, 2], [float("nan"), -1], "2026-01-01")):
            out = cs.build(*args)
            self.assertEqual(out["state"], cs.STATE_UNKNOWN)
        with mock.patch("storage.data_store.load_sheet", side_effect=RuntimeError("x")):
            self.assertEqual(cs.get_crash_signal("2026-12-04")["state"], cs.STATE_UNKNOWN)
        with mock.patch.object(cs, "evaluate", side_effect=ZeroDivisionError):
            d, c = nov("2026-12-04")
            out = cs.build(d, c, "2026-12-04")
            self.assertEqual(out["state"], cs.STATE_UNKNOWN)
            self.assertFalse(out["ok"])

    def test_export_helper_never_raises(self):
        from scanner import result_export as rx
        with mock.patch.object(cs, "get_crash_signal", side_effect=RuntimeError):
            self.assertEqual(rx._crash("2026-12-04")["state"], "unknown")

    def test_json_safe(self):
        d, c = nov("2026-12-04")
        json.dumps(cs.build(d, c, "2026-12-04"), allow_nan=False)


class DisplayOnly(unittest.TestCase):
    def test_no_gate_reads_it(self):
        for rel in ("scanner/scan_mode.py", "scanner/market_regime.py",
                    "scanner/holding_tracker.py", "scanner/list_freeze.py",
                    "portfolio/sync.py"):
            p = ROOT / rel
            if p.exists():
                self.assertNotIn("crash_signal", p.read_text(encoding="utf-8"), rel)

    def test_marked_display_only(self):
        d, c = nov("2026-12-04")
        out = cs.build(d, c, "2026-12-04")
        self.assertIs(out["display_only"], True)
        self.assertIsNone(out["rules"]["stop"])
        self.assertEqual(out["rules"]["hold"], 40)

    def test_module_is_ascii(self):
        raw = (ROOT / "scanner" / "crash_signal.py").read_bytes()
        self.assertTrue(all(b < 128 for b in raw))


class Texts(unittest.TestCase):
    def test_json_has_every_key_and_placeholders_work(self):
        data = json.loads((ROOT / "config" / "crash_text.json").read_text(encoding="utf-8"))
        for k in cs._TEXT_FALLBACK:
            self.assertIn(k, data, k)
        self.assertIn("{session}", data["active"])
        self.assertTrue(any("6" in x and "7" in x for x in data["limits"]))

    def test_missing_json_falls_back_to_ascii(self):
        with mock.patch.object(cs, "_TEXT_FILE", ROOT / "config" / "nope.json"):
            d, c = nov("2026-12-04")
            out = cs.build(d, c, "2026-12-04")
        self.assertTrue(out["text"]["headline"].isascii())
        self.assertIn("19", out["text"]["headline"])


class ReferenceMatchesStrategy(unittest.TestCase):
    """The reference numbers must be the ones STRATEGY section 4 publishes."""

    def setUp(self):
        self.doc = (ROOT / "docs" / "STRATEGY.md").read_text(encoding="utf-8")

    def test_section_4_2_rows(self):
        rows = {r["trigger"]: r for r in cs.REFERENCE["rows"]}
        for key, label in (("r5", "5日 -7%"), ("r20", "20日 -10%")):
            line = next(l for l in self.doc.splitlines()
                        if l.startswith("| **深（" + label))
            for hold in ("hold20", "hold40", "hold60"):
                cell = rows[key][hold]
                self.assertIn("{}% / +{}%".format(cell["win"], cell["mean"]),
                              line, (key, hold))

    def test_single_day_row_4_1(self):
        line = next(l for l in self.doc.splitlines() if "單日 `<= −5%`" in l)
        r = {x["trigger"]: x for x in cs.REFERENCE["rows"]}["r1"]
        self.assertIn("| 4 次 |", line)
        self.assertIn("94% / +12.9%", line)
        self.assertIn("100% / +34%", line)
        self.assertEqual((r["episodes"], r["hold20"]["win"], r["hold60"]["win"]),
                         (4, 94, 100))

    def test_episode_counts_and_timing(self):
        for label, n in (("5 日 `<= −7%`", 7), ("20 日 `<= −10%`", 6)):
            line = next(l for l in self.doc.splitlines() if label in l)
            self.assertIn("| {} 次 |".format(n), line)
        for t in cs.REFERENCE["timing_hold20"]:
            self.assertIn("{}% / +{}".format(t["win"], t["mean"]), self.doc)
        s = cs.REFERENCE["stop15"]
        self.assertIn("{}%→{}%".format(s["win_from"], s["win_to"]), self.doc)
        self.assertIn("+{}%→+{}%".format(s["mean_from"], s["mean_to"]), self.doc)


class PublishedAndChecked(unittest.TestCase):
    def test_export_puts_meta_crash_next_to_the_regime(self):
        import tempfile
        import pandas as pd
        from scanner import result_export as rx
        d, c = nov("2026-12-04")
        fake = cs.build(d, c, "2026-12-04")
        names = ("MOBILE_DIR", "MOBILE_DATA_FILE", "MOBILE_QUOTES_FILE",
                 "PRICE_VOLUME_FILE", "PORTFOLIO_LEDGER_FILE")
        originals = {n: getattr(rx, n) for n in names}
        with tempfile.TemporaryDirectory() as tmp,                 mock.patch.object(cs, "get_crash_signal", return_value=fake) as g:
            try:
                rx.MOBILE_DIR = Path(tmp)
                rx.MOBILE_DATA_FILE = Path(tmp) / "scan_result.json"
                rx.MOBILE_QUOTES_FILE = Path(tmp) / "quotes.json"
                rx.PRICE_VOLUME_FILE = Path(tmp) / "pv.db"
                rx.PORTFOLIO_LEDGER_FILE = Path(tmp) / "ledger.db"
                out = rx.export_scan_result_json(
                    pd.DataFrame([{"Stock_ID": "8069", "Stock_Name": "T",
                                   "Data_Date": "2026-12-04"}]),
                    "mode_prelaunch", "2026-12-04 15:05:00",
                    session_date="2026-12-04")
                payload = json.loads(Path(out).read_text(encoding="utf-8"))
            finally:
                for n, v in originals.items():
                    setattr(rx, n, v)
        g.assert_called_once_with("2026-12-04")
        crash = payload["meta"]["crash"]
        self.assertEqual(crash["state"], "active")
        self.assertEqual(crash["episode"]["session"], 19)
        self.assertIn("regime", payload["meta"])
        # display only: nothing about the rows changed
        self.assertNotIn("Buy_Ready", payload["rows"][0])

    def _check(self, crash, **meta):
        from scanner.result_checks import check_payload
        from tests.test_result_checks import clean_payload, clean_quotes
        p = clean_payload()
        p["meta"]["crash"] = crash
        p["meta"].update(meta)
        return check_payload(p, quotes=clean_quotes(p["rows"]))

    def _codes(self, rep):
        return {i["code"]: i["level"] for i in rep["items"]
                if i["code"].startswith("crash") or i["column"].startswith("meta.crash")}

    def _good(self):
        from tests.test_result_checks import DATE
        d, c = nov("2026-12-04")
        out = cs.build(d, c, "2026-12-04")
        out["as_of_date"] = DATE      # align with the fixture's regime
        out["episode"]["entry_date"] = DATE
        out["episode"]["start_date"] = "2026-09-01"
        return out

    def test_a_good_readout_is_silent(self):
        rep = self._check(self._good())
        self.assertEqual(self._codes(rep), {})
        self.assertNotEqual(rep["status"], "fail")

    def test_absent_is_info(self):
        from scanner.result_checks import check_payload
        from tests.test_result_checks import clean_payload, clean_quotes
        p = clean_payload()
        rep = check_payload(p, quotes=clean_quotes(p["rows"]))
        self.assertEqual(self._codes(rep), {"crash_absent": "info"})

    def test_lit_while_stale_warns_but_never_fails(self):
        bad = self._good()
        bad["is_current"] = False
        rep = self._check(bad)
        self.assertEqual(self._codes(rep).get("crash_lit_while_stale"), "warn")
        self.assertNotEqual(rep["status"], "fail")

    def test_inconsistent_episode_and_shape(self):
        bad = self._good()
        bad["episode"]["session"] = 45
        self.assertIn("crash_episode_inconsistent", self._codes(self._check(bad)))
        self.assertIn("crash_shape", self._codes(self._check({"state": "lit"})))
        bad = self._good()
        bad["as_of_date"] = "2026-09-11"
        self.assertIn("crash_vs_regime_as_of", self._codes(self._check(bad)))


if __name__ == "__main__":
    unittest.main()
