"""
The desktop crash-signal line (gui/app.py _crash_line / _crash_detail_text).

Display only: pure functions over the meta.crash dict, no Tk. The sentences are
read back from the dict (config/crash_text.json), so this file holds none.

    python -m unittest tests.test_gui_crash_line -v
"""
import unittest

import scanner.crash_signal as cs
from gui.app import _crash_detail_text, _crash_line
from tests.test_crash_signal import flat, nov, series


_SAME = object()


def line(c, today=_SAME):
    """_crash_line pinned to the data date, so no test depends on the clock."""
    if today is _SAME:
        today = c.get("as_of_date") if isinstance(c, dict) else None
    return _crash_line(c, today=today)


def built(closes):
    d, c = series(closes)
    return cs.build(d, c, d[-1])


def idle():
    return built(flat(30))


def triggered():
    return built(flat(30) + [94.0, 93.0, 92.0])


def active():
    return built(flat(30) + [94.0, 95.0, 94.0, 96.0])


def done_hold():
    return built(flat(30) + [94.0, 95.0] + [95.0 + 0.01 * i for i in range(1, 41)])


def done_no_up():
    return built(flat(30) + [94.0] + [94.0 - 0.01 * i for i in range(1, 16)])


def unknown_stale():
    d, c = nov("2026-11-20")
    return cs.build(d, c, "2026-11-23")


def garbage():
    return {
        "state": ["x"], "readouts": "abc", "thresholds": 7, "lit": None,
        "episode": "no", "last_episode": [1, 2], "reference": {"rows": [1, None, "z"],
                                                                "stop15": "q"},
        "text": {"headline": 5, "limits": "not a list", "triggers": [], "not_a_buy": {}},
        "as_of_date": 20261204, "is_current": "yes",
    }


class States(unittest.TestCase):
    def test_fixtures_are_the_states_we_think(self):
        self.assertEqual(
            [x["state"] for x in (idle(), triggered(), active(), done_hold(),
                                  done_no_up(), unknown_stale())],
            ["idle", "triggered", "active", "done", "done", "unknown"])

    def test_idle_is_dim_with_the_three_readouts(self):
        c = idle()
        text, tone = line(c)
        self.assertEqual(tone, "dim")
        self.assertTrue(text.startswith(c["text"]["headline"]))
        self.assertIn("+0.00%", text)
        self.assertEqual(text.count("+0.00%"), 3)
        self.assertNotIn(c["text"]["not_a_buy"], text)

    def test_unknown_is_orange_and_names_the_stale_date(self):
        c = unknown_stale()
        text, tone = line(c)
        self.assertEqual(tone, "warn")
        self.assertIn(c["text"]["headline"], text)
        self.assertIn("2026-11-20", text)

    def test_unknown_without_a_date_is_still_visible(self):
        c = cs.build([], [], None)
        text, tone = line(c)
        self.assertEqual((text, tone), (c["text"]["headline"], "warn"))

    def test_triggered_is_bold_with_trigger_and_not_a_buy(self):
        c = triggered()
        text, tone = line(c)
        self.assertEqual(tone, "alert")
        self.assertIn(c["text"]["headline"], text)
        self.assertIn(c["text"]["triggers"]["r1"], text)
        self.assertIn("-8.00%", text)       # 92 / 100 - 1, the worst 1-day... (5-day)
        self.assertIn(c["text"]["not_a_buy"], text)

    def test_active_has_reference_close_since_entry_low_and_not_a_buy(self):
        c = active()
        ep = c["episode"]
        text, tone = line(c)
        self.assertEqual(tone, "warn")
        self.assertIn(c["text"]["headline"], text)
        self.assertIn("{:,.1f}".format(ep["entry_close"]), text)
        self.assertIn("{:+,.2f}%".format(ep["since_entry_pct"]), text)
        self.assertIn("{:,.1f}".format(ep["low_close"]), text)
        self.assertIn(ep["low_date"][5:], text)
        self.assertIn(c["text"]["not_a_buy"], text)

    def test_done_after_hold_shows_the_result_and_is_dim(self):
        c = done_hold()
        text, tone = line(c)
        self.assertEqual(tone, "dim")
        self.assertIn(c["text"]["headline"], text)
        self.assertIn("{:+,.2f}%".format(c["episode"]["since_entry_pct"]), text)

    def test_done_without_an_up_day_says_so(self):
        c = done_no_up()
        self.assertEqual(c["episode"]["end_reason"], "no_up_day")
        text, tone = line(c)
        self.assertEqual(tone, "dim")
        self.assertIn(c["text"]["headline"], text)
        self.assertNotIn("%", text.replace(c["text"]["headline"], ""))

    def test_november_2026_real_series(self):
        d, c = nov("2026-12-04")
        crash = cs.build(d, c, "2026-12-04")
        text, tone = line(crash)
        self.assertEqual(tone, "warn")
        self.assertIn("2026-11-09", text)
        self.assertIn("41,661.7", text)
        self.assertIn("36,033.3", text)
        self.assertIn("11-20", text)

    def test_one_line(self):
        for c in (idle(), triggered(), active(), done_hold(), done_no_up(),
                  unknown_stale(), garbage(), None):
            text, _tone = line(c)
            self.assertNotIn("\n", text)


class NeverRaises(unittest.TestCase):
    BAD = (None, {}, [], "x", 5, garbage(),
           {"version": 1, "ok": False, "state": "unknown", "display_only": True},
           {"state": "active"}, {"state": "triggered", "episode": {"triggers": "zz"}},
           {"state": "done", "episode": {"since_entry_pct": "n/a"}},
           {"state": "idle", "readouts": {"r1": float("nan"), "r5": None, "r20": "q"}},
           {"state": "active", "episode": {"entry_close": float("inf"),
                                           "low_date": 5, "low_close": object()}})

    def test_line_returns_text_and_a_known_tone(self):
        for c in self.BAD:
            text, tone = line(c)
            self.assertIsInstance(text, str, c)
            self.assertTrue(text, c)
            self.assertIn(tone, ("dim", "warn", "alert"), c)

    def test_detail_returns_nonempty_text(self):
        for c in self.BAD:
            body = _crash_detail_text(c)
            self.assertIsInstance(body, str, c)
            self.assertTrue(body, c)

    def test_minimal_failure_dict_is_unknown_orange(self):
        text, tone = line({"version": 1, "ok": False, "state": "unknown",
                                  "display_only": True})
        self.assertEqual(tone, "warn")
        self.assertTrue(text)

    def test_none_uses_the_builtin_unknown_wording(self):
        self.assertEqual(line(None), line({}))
        self.assertEqual(line(None)[1], "warn")

    def test_non_string_headline_falls_back(self):
        text, _tone = line({"state": "unknown", "text": {"headline": 5}})
        self.assertEqual(text, line(None)[0])


class Detail(unittest.TestCase):
    ALL = (idle, triggered, active, done_hold, done_no_up, unknown_stale)

    def test_contains_title_headline_not_a_buy_and_every_limit(self):
        for make in self.ALL:
            c = make()
            body = _crash_detail_text(c)
            self.assertIn(c["text"]["title"], body, make.__name__)
            self.assertIn(c["text"]["headline"], body, make.__name__)
            self.assertIn(c["text"]["not_a_buy"], body, make.__name__)
            self.assertTrue(c["text"]["limits"])
            for lim in c["text"]["limits"]:
                self.assertIn(lim, body, make.__name__)

    def test_reference_table_has_every_row_and_cell(self):
        body = _crash_detail_text(active())
        for row in cs.REFERENCE["rows"]:
            self.assertIn("{} ".format(row["episodes"]), body)
            for hold in ("hold20", "hold40", "hold60"):
                cell = row[hold]
                if cell:
                    self.assertIn("{}% / {:+.1f}%".format(cell["win"], cell["mean"]), body)
        for t in cs.REFERENCE["timing_hold20"]:
            self.assertIn("{}% / {:+.2f}%".format(t["win"], t["mean"]), body)

    def test_stop15_note(self):
        s = cs.REFERENCE["stop15"]
        body = _crash_detail_text(active())
        self.assertIn("{}% ".format(s["win_from"]), body)
        self.assertIn("{}%".format(s["win_to"]), body)
        self.assertIn("{:+.1f}%".format(s["mean_from"]), body)
        self.assertIn("{:+.1f}%".format(s["mean_to"]), body)

    def test_triggered_lists_each_trigger_that_fired(self):
        c = built(flat(30) + [94.0, 93.0, 92.0])
        body = _crash_detail_text(c)
        for tr in c["episode"]["triggers"]:
            self.assertIn(c["text"]["triggers"][tr["kind"]], body)
            self.assertIn(tr["first_date"], body)

    def test_active_detail_has_entry_session_and_low(self):
        c = active()
        ep = c["episode"]
        body = _crash_detail_text(c)
        self.assertIn(ep["entry_date"], body)
        self.assertIn("{:,.1f}".format(ep["entry_close"]), body)
        self.assertIn(ep["low_date"], body)

    def test_idle_after_a_finished_episode_describes_last_episode(self):
        quiet = [95.0 + 0.01 * i for i in range(1, 60)]
        c = built(flat(30) + [94.0, 95.0] + quiet)
        self.assertEqual(c["state"], "idle")
        self.assertIsNotNone(c["last_episode"])
        body = _crash_detail_text(c)
        self.assertIn(c["last_episode"]["start_date"], body)
        self.assertIn(c["last_episode"]["hold_end_date"], body)

    def test_failure_dict_still_shows_title_free_fallback(self):
        body = _crash_detail_text({"version": 1, "ok": False, "state": "unknown",
                                   "display_only": True})
        self.assertTrue(body)


class Staleness(unittest.TestCase):
    MAKERS = (idle, triggered, active, done_hold, done_no_up, unknown_stale)

    @staticmethod
    def _shift(c, days):
        import datetime
        a = datetime.date.fromisoformat(c["as_of_date"])
        return (a + datetime.timedelta(days=days)).isoformat()

    def test_the_data_date_is_the_last_part_in_every_state(self):
        sep = chr(0xFF5C)
        for make in self.MAKERS:
            c = make()
            last = line(c)[0].split(sep)[-1]
            self.assertIn(c["as_of_date"], last, make.__name__)

    def test_date_printed_once_on_the_unknown_line(self):
        c = unknown_stale()
        self.assertEqual(line(c)[0].count(c["as_of_date"]), 1)

    def test_fresh_has_no_hint_and_keeps_the_tone(self):
        for make in self.MAKERS:
            c = make()
            base_tone = line(c)[1]
            for days in (0, 4):
                text, tone = line(c, today=self._shift(c, days))
                self.assertEqual(tone, base_tone, (make.__name__, days))
                self.assertEqual(text, line(c)[0], (make.__name__, days))

    def test_five_and_seventy_five_days_add_the_hint_and_force_warn(self):
        for make in self.MAKERS:
            c = make()
            fresh = line(c)[0]
            for days in (5, 75):
                text, tone = line(c, today=self._shift(c, days))
                self.assertNotEqual(text, fresh, (make.__name__, days))
                self.assertIn(" {} ".format(days), text, (make.__name__, days))
                self.assertEqual(tone, "alert" if make is triggered else "warn",
                                 (make.__name__, days))

    def test_triggered_stays_alert_when_stale(self):
        c = triggered()
        self.assertEqual(line(c, today=self._shift(c, 75))[1], "alert")

    def test_today_may_be_a_date_a_datetime_or_a_string(self):
        import datetime
        c = idle()
        want = line(c, today=self._shift(c, 10))
        d = datetime.date.fromisoformat(self._shift(c, 10))
        self.assertEqual(line(c, today=d), want)
        self.assertEqual(line(c, today=datetime.datetime(d.year, d.month, d.day, 9, 30)), want)

    def test_garbage_dates_do_not_raise_and_add_no_hint(self):
        c = idle()
        fresh = line(c)
        for today in ("not a date", "", 12345, object(), [], {}):
            self.assertEqual(line(c, today=today), fresh, repr(today))
        for as_of in (None, "", "garbage", 20261204, ["x"]):
            d = dict(c, as_of_date=as_of)
            text, tone = line(d, today="2026-12-07")
            self.assertTrue(text)
            self.assertIn(tone, ("dim", "warn", "alert"))
        text, _tone = _crash_line(dict(c, as_of_date="garbage"))
        self.assertTrue(text)

    def test_default_today_is_the_clock(self):
        import datetime
        c = dict(idle(), as_of_date="2000-01-01")
        text, tone = _crash_line(c)
        self.assertEqual(tone, "warn")
        n = (datetime.date.today() - datetime.date(2000, 1, 1)).days
        self.assertIn(" {} ".format(n), text)

    def test_detail_gets_the_same_note(self):
        c = idle()
        old = _crash_detail_text(c, today=self._shift(c, 75))
        self.assertIn(" 75 ", old)
        fresh = _crash_detail_text(c, today=self._shift(c, 4))
        self.assertNotIn(" 4 ", fresh.splitlines()[3])
        self.assertIn(c["as_of_date"], fresh)
        self.assertNotEqual(old, fresh)
        for today in ("zz", None, 5):
            self.assertTrue(_crash_detail_text(c, today=today))


class Wiring(unittest.TestCase):
    """Source-level pins (no display needed): refreshed with the regime, and
    never read by the buy rule's helpers."""

    @staticmethod
    def _body(src, header):
        start = src.index(header)
        end = src.find("\n    def ", start + 10)
        return src[start:end if end > 0 else None]

    def setUp(self):
        from pathlib import Path
        self.src = (Path(__file__).resolve().parent.parent / "gui" / "app.py").read_text(
            encoding="utf-8")

    def test_refreshed_after_a_scan_next_to_the_regime(self):
        body = self._body(self.src, "def _after_scan_refresh")
        self.assertLess(body.index("_update_regime_banner()"),
                        body.index("_update_crash_banner()"))

    def test_gate_helpers_never_read_the_crash_dict(self):
        for header in ("def _enter_ok", "def _disturbed", "def _update_regime_banner"):
            self.assertNotIn("crash", self._body(self.src, header).lower(), header)


class Hygiene(unittest.TestCase):
    def test_this_file_is_ascii(self):
        from pathlib import Path
        raw = Path(__file__).read_bytes()
        self.assertTrue(all(b < 128 for b in raw))


if __name__ == "__main__":
    unittest.main()
