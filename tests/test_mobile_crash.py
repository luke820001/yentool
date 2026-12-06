"""
The crash-entry sleeve card on the phone, pinned to the BACKEND that writes
meta.crash (2026-12-06).

What this proves. scanner/crash_signal.build is run HERE on the November 2026
TAIEX closes (tests/test_crash_signal.NOV_2026) and on synthetic series, once
for every state it can publish: unknown (stale reference), idle, triggered,
active, done after a full hold, and done because no up-day came. Each block is
handed to tests/mobile_probe.js (--crash-grid), which drops it into the live
10-07 payload and renders every page with the app's own code. The probe checks
that the overview card appears exactly for triggered / active / done, prints
the backend's dates and session count, and that the overview minus the card,
the picks page and the positions page are byte-identical to the same payload
without meta.crash -- the card is display only.

The wording the owner reads is checked in the probe (Chinese); this file
passes codes, dates and numbers only and stays ASCII.

Skipped when node is missing. No network. Nothing under data/ is read or
written.

    python -m unittest tests.test_mobile_crash -v
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from scanner import crash_signal as cs
from tests.test_crash_signal import flat, nov, series

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "tests" / "mobile_probe.js"
APP = ROOT / "mobile" / "app.js"
NODE = shutil.which("node")


def _extend(dates, closes, n, step=1.002):
    """n more weekday sessions after the last date, drifting up by step."""
    d = date.fromisoformat(dates[-1]) + timedelta(days=1)
    dates, closes = list(dates), list(closes)
    last = closes[-1]
    for _ in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        last = round(last * step, 1)
        dates.append(d.isoformat())
        closes.append(last)
        d += timedelta(days=1)
    return dates, closes


def _case(name, crash, card, card_has=(), line_has=()):
    return {"name": name, "crash": crash,
            "expect": {"card": card, "card_has": list(card_has),
                       "line_has": list(line_has)}}


def grid():
    cases = []

    d, c = nov("2026-12-04")
    stale = cs.build(d, c, "2026-12-07")
    cases.append(_case("stale reference is unknown", stale, False,
                       line_has=["2026-12-04"]))

    d, c = nov("2026-11-02")
    cases.append(_case("11-02 idle", cs.build(d, c, "2026-11-02"), False,
                       line_has=["2026-11-02"]))

    fd, fc = series(flat(60))
    cases.append(_case("flat idle", cs.build(fd, fc, fd[-1]), False))

    d, c = nov("2026-11-06")
    trig = cs.build(d, c, "2026-11-06")
    cases.append(_case("11-06 triggered", trig, True,
                       card_has=["2026-11-03", "2026-11-04", "-10.44%"],
                       line_has=["2026-11-06"]))

    d, c = nov("2026-11-09")
    first = cs.build(d, c, "2026-11-09")
    cases.append(_case("11-09 entry day is active", first, True,
                       card_has=["2026-11-09", "41661.7", "0 / 40"]))

    d, c = nov("2026-12-04")
    act = cs.build(d, c, "2026-12-04")
    ep = act["episode"]
    cases.append(_case("12-04 active session 19", act, True,
                       card_has=["2026-11-09", "41661.7", "19 / 40", "36033.3",
                                 "2026-11-20", "%+.2f%%" % ep["since_entry_pct"],
                                 "2026-11-16", "-6.23%"],
                       line_has=["2026-12-04"]))

    dd, dc = _extend(*nov("2026-12-04"), n=25)
    done = cs.build(dd, dc, dd[-1])
    cases.append(_case("hold complete is done", done, True,
                       card_has=[done["episode"]["hold_end_date"], "2026-11-09"]))

    nd, nc = series(flat(40) + [100 * (0.99 ** i) for i in range(1, 30)])
    noup = cs.build(nd, nc, nd[-1])
    cases.append(_case("no up-day is done without an entry", noup, True,
                       card_has=[noup["episode"]["start_date"]]))
    return {"cases": cases}


class TheGridIsTheBackendsOwnOutput(unittest.TestCase):
    def setUp(self):
        self.cases = {c["name"]: c["crash"] for c in grid()["cases"]}

    def test_every_state_is_covered(self):
        states = {c["state"] for c in self.cases.values()}
        self.assertEqual(states, {cs.STATE_UNKNOWN, cs.STATE_IDLE, cs.STATE_TRIGGERED,
                                  cs.STATE_ACTIVE, cs.STATE_DONE})

    def test_the_states_are_the_ones_named(self):
        want = {"stale reference is unknown": cs.STATE_UNKNOWN,
                "11-02 idle": cs.STATE_IDLE, "flat idle": cs.STATE_IDLE,
                "11-06 triggered": cs.STATE_TRIGGERED,
                "11-09 entry day is active": cs.STATE_ACTIVE,
                "12-04 active session 19": cs.STATE_ACTIVE,
                "hold complete is done": cs.STATE_DONE,
                "no up-day is done without an entry": cs.STATE_DONE}
        self.assertEqual({k: v["state"] for k, v in self.cases.items()}, want)

    def test_the_done_cases_end_for_the_two_reasons(self):
        self.assertEqual(self.cases["hold complete is done"]["episode"]["end_reason"],
                         "hold_complete")
        noup = self.cases["no up-day is done without an entry"]["episode"]
        self.assertEqual(noup["end_reason"], "no_up_day")
        self.assertIsNone(noup["entry_date"])

    def test_every_block_is_display_only_json(self):
        for name, c in self.cases.items():
            self.assertIs(c["display_only"], True, name)
            json.dumps(c, allow_nan=False)


@unittest.skipIf(NODE is None, "node is not installed")
class ThePhoneDrawsWhatTheBackendWrote(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = grid()
        fd, path = tempfile.mkstemp(suffix=".json", prefix="yt_crash_grid_")
        with os.fdopen(fd, "w") as fh:
            json.dump(cls.payload, fh)
        try:
            cls.run_ = subprocess.run(
                [NODE, str(PROBE), "--crash-grid", path], cwd=str(ROOT),
                capture_output=True, timeout=300)
        finally:
            os.remove(path)
        text = cls.run_.stdout.decode("utf-8", "replace")
        cls.err = cls.run_.stderr.decode("utf-8", "replace")
        try:
            cls.out = json.loads(text)
        except ValueError:
            cls.out = {"pass": 0, "fail": -1,
                       "failures": ["unparseable probe output: " + text[-2000:]]}

    def test_every_check_passes(self):
        self.assertEqual(
            self.out.get("failures"), [],
            "probe failures:\n%s\n%s" % ("\n".join(self.out.get("failures") or []),
                                        self.err[-2000:]))
        self.assertEqual(self.run_.returncode, 0, self.err[-2000:])

    def test_every_backend_block_was_checked(self):
        self.assertEqual(self.out.get("crash_cases"), len(self.payload["cases"]))


class TheCardStaysDisplayOnly(unittest.TestCase):
    """Source-level guards on the crash section of mobile/app.js."""

    @classmethod
    def setUpClass(cls):
        text = APP.read_text(encoding="utf-8")
        start = text.index("// --- crash-entry sleeve (meta.crash")
        end = text.index("// The buy form's share hint")
        cls.block = text[start:end]
        cls.text = text

    def test_the_section_is_there(self):
        for name in ("function crashCardHtml", "function crashLineText",
                     "crashCardHtml(m) +", "crashCardHtml, crashLineText"):
            self.assertIn(name, self.text)

    def test_the_section_reads_no_row_and_writes_nothing(self):
        for word in ("STATE.rows", "buyVerdict", "localStorage", "fetch(",
                     "Buy_Ready", "Buy_Block", "STATE."):
            self.assertNotIn(word, self.block)

    def test_the_card_is_not_wired_into_the_picks(self):
        self.assertEqual(self.text.count("crashCardHtml(m) +"), 1)


if __name__ == "__main__":
    unittest.main()
