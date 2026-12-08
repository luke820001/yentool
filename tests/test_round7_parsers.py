"""
Round 7 research fetchers: parser unit tests on tiny fixtures (no network, no
database). ASCII only; Chinese keywords are built from code points.
"""
import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ingestion import announcement_history as ah  # noqa: E402
from ingestion import margin_history as mh  # noqa: E402
from ingestion import revenue_history as rh  # noqa: E402

CODE = mh._KW_CODE


class MarginParse(unittest.TestCase):
    def test_twse_row_positions_and_identity(self):
        row = ["2330", "TSMC", "668", "132", "0", "12,704", "13,240", "99,999",
               "178", "21", "0", "2,352", "2,195", "99,999", "6", " "]
        j = {"stat": "OK", "tables": [
            {"title": "summary", "fields": ["a", "b"], "data": [["x", "1"]]},
            {"title": "detail", "fields": [CODE, "n"] + ["f"] * 14, "data": [row, ["ABC", "x"]]}]}
        df = mh.parse_twse_margin(j, "2018-03-02")
        self.assertEqual(len(df), 1)
        r = df.iloc[0]
        self.assertEqual((r.fin_prev, r.fin_buy, r.fin_sell, r.fin_bal), (12704, 668, 132, 13240))
        self.assertEqual((r.sht_prev, r.sht_sell, r.sht_cover, r.sht_bal), (2352, 21, 178, 2195))
        self.assertEqual(r.offset_qty, 6)
        self.assertEqual(mh.identity_rate(df), 1.0)

    def test_tpex_row_positions_and_identity(self):
        row = ["3105", "name", "7,657", "432", "223", "0", "7,866", "1", "0.5", "9",
               "2,717", "93", "342", "0", "2,468", "0", "0.0", "9", "9", ""]
        j = {"stat": "ok", "tables": [{"fields": ["f"] * 20, "data": [row]}]}
        df = mh.parse_tpex_margin(j, "2018-03-02")
        r = df.iloc[0]
        self.assertEqual((r.fin_prev, r.fin_buy, r.fin_sell, r.fin_bal), (7657, 432, 223, 7866))
        self.assertEqual((r.sht_prev, r.sht_sell, r.sht_cover, r.sht_bal), (2717, 93, 342, 2468))
        self.assertEqual(mh.identity_rate(df), 1.0)

    def test_non_trading_day_is_empty(self):
        self.assertEqual(len(mh.parse_twse_margin({"stat": "no data"}, "2018-03-03")), 0)
        self.assertEqual(len(mh.parse_tpex_margin({"stat": "ok", "tables": []}, "2018-03-03")), 0)

    def test_store_marks_failure_and_replaces_day(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.db")
            conn = mh._open(p)
            row = ["2330", "T", "1", "1", "0", "10", "10", "9", "0", "0", "0", "0", "0", "9", "0", " "]
            j = {"stat": "OK", "tables": [{"fields": [CODE, "n"] + ["f"] * 14, "data": [row]}]}
            df = mh.parse_twse_margin(j, "2020-01-02")
            mh.store_day(conn, "TSE", "2020-01-02", df)
            mh.store_day(conn, "TSE", "2020-01-02", df)      # replace, not duplicate
            mh.store_day(conn, "TSE", "2020-01-03", None)    # failure
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM margin").fetchone()[0], 1)
            conn.close()
            self.assertEqual(mh.fetched_dates(p, "TSE"), {"2020-01-02"})
            self.assertEqual(mh.fetched_dates(p, "TSE", include_failed=True),
                             {"2020-01-02", "2020-01-03"})


_REV_HTML = (
    "<table><tr align=right><td align=center>1264</td><td align=left>name</td>"
    "<td nowrap>   334,621</td><td nowrap>  214,923</td><td nowrap> 322,242</td>"
    "<td nowrap>55.69</td><Td nowrap>3.84</Td><td nowrap>960,511</td><td nowrap>874,618</td>"
    "<td nowrap>9.82</td><td align=center>-</td></tr>"
    "<tr align=right><td align=center>1780</td><td align=left>n2</td>"
    "<td nowrap>84,084</td><td nowrap>64,227</td><td nowrap></td><td nowrap>30.91</td>"
    "<Td nowrap>-</Td><td nowrap>220,038</td><td nowrap>186,469</td><td nowrap>18.00</td>"
    "<td align=center>x</td></tr>"
    "<tr align=right><th nowrap colspan=2>total</th><td>1</td></tr></table>")


class RevenueParse(unittest.TestCase):
    def test_rows_numbers_and_blanks(self):
        rows = rh.parse_page(_REV_HTML)
        self.assertEqual([r["stock_id"] for r in rows], ["1264", "1780"])
        self.assertEqual((rows[0]["rev"], rows[0]["rev_ly"], rows[0]["yoy"]), (334621.0, 322242.0, 3.84))
        self.assertIsNone(rows[1]["rev_ly"])
        self.assertIsNone(rows[1]["yoy"])
        self.assertEqual(rows[1]["remark"], "x")


_ANN_HTML = (
    "<reportName>x</reportName><TABLE><tr class='even'> <td align=center>&nbsp;113/12/05</td>"
    "<td align=center>&nbsp;17:32:29</td><td align=center><pre>&nbsp;2025</pre></td>"
    "<td align=center>&nbsp;name</td><td style='text-align:left !important;'>&nbsp;subject A\n\nmore</td>"
    "<td><form><input type='hidden' name='h08' value='body'></form></td> </tr>"
    "<tr class='odd'> <td align=center>&nbsp;113/12/06</td><td align=center>&nbsp;09:01:00</td>"
    "<td align=center><pre>&nbsp;6446</pre></td><td align=center>&nbsp;n2</td>"
    "<td style='text-align:left !important;'>&nbsp;subject B</td><td></td> </tr>"
    "<tr class='odd'> <td>bad date</td><td>x</td><td>1</td><td>n</td><td>s</td></tr>")


class AnnouncementParse(unittest.TestCase):
    def test_roc_date_and_rows(self):
        self.assertEqual(ah.roc_to_iso("113/12/05"), "2024-12-05")
        self.assertIsNone(ah.roc_to_iso("bad"))
        rows = ah.parse_page(_ANN_HTML)
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["date"], rows[0]["time"], rows[0]["stock_id"]),
                         ("2024-12-05", "17:32:29", "2025"))
        self.assertEqual(rows[0]["subject"], "subject A more")
        self.assertEqual(rows[1]["stock_id"], "6446")

    def test_store_deduplicates_across_pages(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.db")
            conn = ah._open(p)
            for r in ah.parse_page(_ANN_HTML) * 2:
                conn.execute("INSERT OR IGNORE INTO ann VALUES (?,?,?,?,?)",
                             (r["date"], r["time"], r["stock_id"], r["name"], r["subject"]))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ann").fetchone()[0], 2)
            conn.close()


if __name__ == "__main__":
    unittest.main()
