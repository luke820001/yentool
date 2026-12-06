"""
ingestion/stock_industry.py: the official industry table (TWSE / TPEX
openapi) -- parsing of both key styles, board precedence, the code -> name
join, the cache file (ASCII, one stock per line, atomic), the carry-forward
of a failed source, freshness, and the promise that no scoring module reads
it. No network: every answer is an inline payload. ASCII only (Chinese as
escapes).

    python -m unittest tests.test_stock_industry -v
"""
import json
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import ingestion.stock_industry as si

ROOT = Path(__file__).resolve().parent.parent

CEMENT = "\u6c34\u6ce5\u5de5\u696d"            # cement
SEMI = "\u534a\u5c0e\u9ad4\u696d"              # semiconductor
OTHER_TSE = "\u5176\u4ed6\u696d"               # 'other' (TSE spelling)
OTHER_OTC = "\u5176\u4ed6"                     # 'other' (OTC spelling)
CULTURE = "\u6587\u5316\u5275\u610f\u696d"     # cultural / creative (OTC only)


def tw(sid, code, asof="1151015"):
    return {si.K_ID_TW: sid, si.K_IND_TW: code, si.K_ASOF_TW: asof, "x": 1}


def tp(sid, code, asof="1151016"):
    return {si.K_ID_TP: sid, si.K_IND_TP: code, si.K_ASOF_TP: asof, "x": 1}


def tw_name(sid, name):
    return {si.K_ID_TW: sid, si.K_IND_TW: name}


def tp_name(sid, name):
    return {si.K_ID_TP: sid, si.K_IND_TW: name}


PAYLOADS = {
    si.PROFILE_URLS["TSE"]: [tw("1101", "01"), tw("2330", "24"), tw("2890", "17"),
                             {"junk": True}, tw("", "24"), tw("9999", "")],
    si.PROFILE_URLS["OTC"]: [tp("3105", "24"), tp("8044", "32"), tp("5483", "24"),
                             tp("2890", "17")],              # 2890 also on TSE: TSE wins
    si.PROFILE_URLS["EMG"]: [tp("7777", "22"), tp("3105", "99")],   # 3105 already OTC
    si.PROFILE_URLS["PUB"]: [tw("1234", "07"), tw("000104", "XX")],
    si.NAME_URLS["NAMES_TSE"]: [tw_name("1101", CEMENT), tw_name("2330", SEMI),
                                tw_name("2890", OTHER_TSE)],
    si.NAME_URLS["NAMES_OTC"]: [tp_name("3105", SEMI), tp_name("8044", CULTURE),
                                tp_name("2890", OTHER_OTC), tp_name("5483", SEMI)],
}

SMALL_FLOORS = mock.patch.object(si, "MIN_ROWS", {k: 1 for k in si.MIN_ROWS})


class FakeFetch:
    def __init__(self, fail=(), over=None):
        self.fail = tuple(fail)
        self.over = dict(over or {})
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if any(f in url for f in self.fail):
            raise RuntimeError("HTTP 503")
        if url in self.over:
            return self.over[url]
        return PAYLOADS[url]


class Parsers(unittest.TestCase):
    def test_profiles_twse_keys(self):
        got, asof = si.parse_profiles(PAYLOADS[si.PROFILE_URLS["TSE"]], "TSE")
        self.assertEqual(got, {"1101": "01", "2330": "24", "2890": "17"})
        self.assertEqual(asof, "2026-10-15")

    def test_profiles_tpex_keys_and_six_digit_ids(self):
        got, asof = si.parse_profiles(PAYLOADS[si.PROFILE_URLS["OTC"]], "OTC")
        self.assertEqual(got["8044"], "32")
        self.assertEqual(asof, "2026-10-16")
        pub, _ = si.parse_profiles(PAYLOADS[si.PROFILE_URLS["PUB"]], "PUB")
        self.assertEqual(pub, {"1234": "07", "000104": "XX"})

    def test_profiles_junk(self):
        for bad in (None, {}, "x", [1, "a", None]):
            self.assertEqual(si.parse_profiles(bad, "TSE"), ({}, None))
        got, _ = si.parse_profiles([tw("1101", "a1 ")], "TSE")
        self.assertEqual(got, {"1101": "A1"})

    def test_names(self):
        self.assertEqual(si.parse_names(PAYLOADS[si.NAME_URLS["NAMES_TSE"]], "NAMES_TSE")["1101"], CEMENT)
        self.assertEqual(si.parse_names(PAYLOADS[si.NAME_URLS["NAMES_OTC"]], "NAMES_OTC")["8044"], CULTURE)
        self.assertEqual(si.parse_names(None, "NAMES_TSE"), {})

    def test_roc_dates(self):
        self.assertEqual(si._roc_iso("1151016"), "2026-10-16")
        for bad in ("", None, "1151332", "115/10/16", "20261016"):
            self.assertIsNone(si._roc_iso(bad), bad)


class Merge(unittest.TestCase):
    def profiles(self):
        return {b: si.parse_profiles(PAYLOADS[u], b)[0] for b, u in si.PROFILE_URLS.items()}

    def test_board_precedence(self):
        stocks = si.merge_boards(self.profiles())
        self.assertEqual(stocks["2890"], ["17", "TSE"])      # TSE before OTC
        self.assertEqual(stocks["3105"], ["24", "OTC"])      # OTC before EMG
        self.assertEqual(stocks["7777"], ["22", "EMG"])
        self.assertEqual(stocks["1234"], ["07", "PUB"])

    def test_code_table_prefers_tse_spelling_and_falls_back_to_otc(self):
        stocks = si.merge_boards(self.profiles())
        names = {b: si.parse_names(PAYLOADS[u], b) for b, u in si.NAME_URLS.items()}
        table = si.code_table(stocks, names)
        self.assertEqual(table["01"], CEMENT)
        self.assertEqual(table["24"], SEMI)
        self.assertEqual(table["17"], OTHER_TSE)             # both sources name 2890: TSE spelling
        self.assertEqual(table["32"], CULTURE)               # OTC-only code
        self.assertIsNone(table["07"])                       # no company of code 07 is named
        self.assertIsNone(table["XX"])
        self.assertEqual(set(table), {"01", "24", "17", "32", "22", "07", "XX"})


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "stock_industry.json"
        SMALL_FLOORS.start()
        self.addCleanup(SMALL_FLOORS.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def refresh(self, fetch=None, **kw):
        logs = []
        cache = si.refresh(cache_path=self.path, fetch=fetch or FakeFetch(), log=logs.append, **kw)
        return cache, logs


class Refresh(CacheCase):
    def test_first_run_writes_ascii_one_stock_per_line(self):
        cache, logs = self.refresh()
        self.assertEqual(cache["stocks"]["2330"], ["24", "TSE"])
        self.assertEqual(cache["industries"]["24"], SEMI)
        raw = self.path.read_bytes()
        self.assertTrue(all(b < 128 for b in raw))
        self.assertNotIn(b"\r", raw)
        self.assertTrue(re.search(rb'(?m)^    "2330": \["24","TSE"\]', raw))
        back = json.loads(raw.decode("ascii"))
        self.assertEqual(back["industries"]["01"], CEMENT)
        self.assertEqual(si.load_cache(self.path)["stocks"], cache["stocks"])
        self.assertTrue(all(cache["sources"][s]["ok"] for s in si.REQUIRED))
        self.assertEqual(cache["sources"]["TSE"]["as_of"], "2026-10-15")
        self.assertEqual(cache["sources"]["OTC"]["rows"], 4)
        self.assertTrue(logs)

    def test_lookup_helpers(self):
        cache, _ = self.refresh()
        self.assertEqual(si.industry_of("8044", cache), {"code": "32", "name": CULTURE, "board": "OTC"})
        self.assertEqual(si.industry_of(1101, cache)["name"], CEMENT)
        self.assertIsNone(si.industry_of("0000", cache))
        self.assertEqual(si.code_map(cache)["7777"], "22")
        self.assertEqual(si.industry_of("1234", cache)["name"], None)

    def test_failed_source_keeps_the_last_good_block(self):
        self.refresh()
        fetch = FakeFetch(fail=("mopsfin_t187ap03_O",))
        cache, logs = self.refresh(fetch=fetch, force=True)
        self.assertFalse(cache["sources"]["OTC"]["ok"])
        self.assertIn("HTTP 503", cache["sources"]["OTC"]["error"])
        self.assertEqual(cache["stocks"]["8044"], ["32", "OTC"])     # carried forward
        self.assertTrue(cache["sources"]["TSE"]["ok"])
        self.assertTrue(any("FAILED" in x for x in logs))
        self.assertFalse(si.is_fresh(cache))                          # a required source is down

    def test_short_answer_is_a_failure_not_the_market(self):
        self.refresh()
        with mock.patch.object(si, "MIN_ROWS", dict(si.MIN_ROWS, TSE=50)):
            cache, _ = self.refresh(force=True)
        self.assertFalse(cache["sources"]["TSE"]["ok"])
        self.assertIn("only 3 rows", cache["sources"]["TSE"]["error"])
        self.assertEqual(cache["stocks"]["2330"], ["24", "TSE"])

    def test_fresh_cache_is_not_refetched(self):
        cache, _ = self.refresh()
        fetch = FakeFetch()
        again, logs = self.refresh(fetch=fetch)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(again["stocks"], cache["stocks"])
        self.assertTrue(any("fresh" in x for x in logs))
        upd = date.fromisoformat(cache["updated_at"][:10])
        stale = upd + timedelta(days=si.MAX_AGE_DAYS + 1)
        self.assertFalse(si.is_fresh(cache, today=stale.isoformat()))
        self.assertTrue(si.is_fresh(cache, today=cache["updated_at"][:10]))
        again, _ = self.refresh(fetch=fetch, force=True)
        self.assertEqual(len(fetch.calls), 6)

    def test_corrupt_file_reads_as_empty(self):
        self.path.write_text("{not json", encoding="ascii")
        self.assertEqual(si.load_cache(self.path)["stocks"], {})
        self.path.write_text("[1,2]", encoding="ascii")
        self.assertEqual(si.load_cache(self.path)["industries"], {})

    def test_cli_exit_code(self):
        with mock.patch.object(si, "_Fetcher", lambda *a, **k: FakeFetch()):
            self.assertEqual(si.main(["--path", str(self.path)]), 0)
        with mock.patch.object(si, "_Fetcher", lambda *a, **k: FakeFetch(fail=("t187ap14_L",))):
            self.assertEqual(si.main(["--path", str(self.path), "--force"]), 1)


class NeverScored(unittest.TestCase):
    def test_no_scoring_module_imports_it(self):
        for sub in ("scanner", "analyzer", "portfolio"):
            for p in (ROOT / sub).glob("*.py"):
                self.assertNotIn("stock_industry", p.read_text(encoding="utf-8", errors="replace"), p)

    def test_module_is_pure_ascii(self):
        raw = (ROOT / "ingestion" / "stock_industry.py").read_bytes()
        self.assertTrue(all(b < 128 for b in raw))


if __name__ == "__main__":
    unittest.main()
