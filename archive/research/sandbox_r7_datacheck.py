"""
Round 7 (BACKTEST_LOG section Q.1) data coverage and cross-checks. ASCII only.
No outcome is read here.

  python -X utf8 archive/research/sandbox_r7_datacheck.py margin
  python -X utf8 archive/research/sandbox_r7_datacheck.py revenue [--finmind]
  python -X utf8 archive/research/sandbox_r7_datacheck.py ann
  python -X utf8 archive/research/sandbox_r7_datacheck.py events      # needs features.pkl

--finmind compares monthly revenue of a fixed list of stocks with FinMind's
anonymous per-stock endpoint (no token, 12 s spacing); the older per-stock
cache the round-4 study used (279 names) no longer exists on disk, so this
is the second source.
"""
import json
import os
import pickle
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np
import pandas as pd

import r4_common as r4                                   # noqa: E402  (chdir ROOT)

P = print


def ro(p):
    return sqlite3.connect("file:%s?mode=ro" % p, uri=True)


def margin():
    for b in ("tse", "otc"):
        con = ro(os.path.join("data", "research_margin_%s.db" % b))
        f = pd.read_sql("SELECT date, rows FROM fetched", con)
        P("== margin %s: fetched days %d (failed %d, empty %d), %s .. %s"
          % (b.upper(), len(f), int((f.rows < 0).sum()), int((f.rows == 0).sum()), f.date.min(), f.date.max()))
        d = pd.read_sql(
            "SELECT substr(date,1,4) AS y, COUNT(*) AS n, COUNT(DISTINCT date) AS days, COUNT(DISTINCT stock_id) AS sids, "
            "AVG(ABS(fin_prev+fin_buy-fin_sell-fin_repay-fin_bal)<0.5 AND ABS(sht_prev+sht_sell-sht_cover-sht_repay-sht_bal)<0.5) AS ident "
            "FROM margin GROUP BY y", con)
        d["rows_per_day"] = (d["n"] / d["days"]).round(0)
        P(d.to_string(index=False))
        con.close()


def revenue(finmind=False):
    con = ro(os.path.join("data", "research_revenue.db"))
    f = pd.read_sql("SELECT board, ym, suffix, rows FROM fetched", con)
    P("== revenue pages: %d fetched, failed %d, months %s .. %s" % (
        len(f), int((f.rows < 0).sum()), f.ym.min(), f.ym.max()))
    r = pd.read_sql("SELECT board, ym, stock_id, rev, rev_prev, rev_ly, yoy, suffix FROM revenue", con)
    con.close()
    r["year"] = r["ym"].str.slice(0, 4)
    P(r.groupby(["year", "board"]).agg(rows=("stock_id", "size"), months=("ym", "nunique")).unstack().to_string())
    ok = r.dropna(subset=["rev", "rev_ly", "yoy"])
    ok = ok[ok["rev_ly"] > 0]
    err = (ok["rev"] / ok["rev_ly"] - 1) * 100 - ok["yoy"]
    P("yoy column vs rev/rev_ly-1: rows %d, |diff| < 0.02pp in %.2f%%, < 0.1pp in %.2f%%" % (
        len(ok), 100 * (err.abs() < 0.02).mean(), 100 * (err.abs() < 0.1).mean()))
    # month-on-month link: rev_prev(M) must equal rev(M-1) of the previous page
    k = r.copy()
    k["z"] = k["ym"].str.slice(0, 4).astype(int) * 12 + k["ym"].str.slice(5, 7).astype(int)
    prev = k[["stock_id", "z", "rev"]].rename(columns={"rev": "rev_m1"})
    prev["z"] = prev["z"] + 1
    j = k.merge(prev, on=["stock_id", "z"], how="inner").dropna(subset=["rev_prev", "rev_m1"])
    P("rev_prev(M) == rev(M-1) of the previous page: %d pairs, equal in %.2f%%" % (
        len(j), 100 * (j["rev_prev"] == j["rev_m1"]).mean()))
    if finmind:
        import requests
        sids = ["2330", "3105", "6488", "5483", "8069", "3293", "6182", "4743", "1795", "3680",
                "2454", "3008", "6547", "3529", "6182", "5347"]
        sids = sorted(set(sids))
        tot = match = 0
        diffs = []
        for sid in sids:
            try:
                j2 = requests.get("https://api.finmindtrade.com/api/v4/data", params={
                    "dataset": "TaiwanStockMonthRevenue", "data_id": sid, "start_date": "2018-01-01"},
                    timeout=60).json()
            except Exception as e:
                P("  finmind %s failed: %s" % (sid, e))
                continue
            fm = {}
            for x in j2.get("data") or []:
                fm[(int(x["revenue_year"]), int(x["revenue_month"]))] = float(x["revenue"])
            mine = r[r["stock_id"] == sid].drop_duplicates("ym")
            n = eq = 0
            for ym, v in zip(mine["ym"], mine["rev"]):
                key = (int(ym[:4]), int(ym[5:7]))
                if key in fm and v == v:
                    n += 1
                    # MOPS pages are in thousand NTD, FinMind in NTD
                    if abs(fm[key] - v * 1000) <= 1000:
                        eq += 1
                    else:
                        diffs.append((sid, ym, v * 1000, fm[key]))
            P("  finmind %s: %d months compared, %d equal (thousand-NTD rounding)" % (sid, n, eq))
            tot += n
            match += eq
            time.sleep(12)
        P("finmind total: %d compared, %d equal (%.2f%%); first mismatches %s" % (
            tot, match, 100 * match / max(1, tot), diffs[:5]))


def ann():
    con = ro(os.path.join("data", "research_announcements.db"))
    f = pd.read_sql("SELECT date, rows FROM fetched", con)
    P("== announcement query days fetched %d (failed %d, empty %d): %s .. %s" % (
        len(f), int((f.rows < 0).sum()), int((f.rows == 0).sum()), f.date.min(), f.date.max()))
    a = pd.read_sql("SELECT date, time, stock_id, subject FROM ann", con)
    con.close()
    a["year"] = a["date"].str.slice(0, 4)
    f["year"] = f["date"].str.slice(0, 4)
    P(pd.concat([a.groupby("year").size().rename("announcements"),
                 f.groupby("year").size().rename("days_fetched"),
                 a.groupby("year")["stock_id"].nunique().rename("companies")], axis=1).to_string())
    # second source: TWSE open data holds the latest day's listed-company announcements
    try:
        import requests
        j = requests.get("https://openapi.twse.com.tw/v1/opendata/t187ap04_L", timeout=60).json()
        keys = list(j[0].keys())
        kd = [k for k in keys if k.strip() and "1" not in k][0]
        d_iso = {}
        for x in j:
            dd = str(x.get(keys[1], "")).strip()      # speech date (ROC yyymmdd)
            if len(dd) == 7:
                iso = "%04d-%s-%s" % (int(dd[:3]) + 1911, dd[3:5], dd[5:7])
                d_iso.setdefault(iso, set()).add((str(x.get(keys[3], "")).strip()))
        for iso, s in sorted(d_iso.items())[-2:]:
            mine = set(a.loc[(a["date"] == iso), "stock_id"])
            P("openapi vs ours on %s: openapi companies %d, ours %d, openapi covered by ours %.1f%%" % (
                iso, len(s), len(mine), 100 * len(s & mine) / max(1, len(s))))
    except Exception as e:
        P("openapi cross-check failed: %s" % e)


def events():
    F = pickle.load(open(os.path.join(os.environ.get("R7_DIR") or os.path.join(os.environ["TEMP"], "yentool_round7"),
                                      "features.pkl"), "rb"))
    D = F[F["grp"] == "DISC"]
    cols = ["for20", "tru20", "tru_first", "mrg5", "mrg20", "mrg_vol", "sht_ratio", "sht_ratio_chg5",
            "yoy", "pos3", "accel_up", "hi12", "ann_covered"]
    P("== feature availability (share of events with a value), discovery sample, by year")
    P(D.groupby("year")[cols].apply(lambda x: x.notna().mean() if True else x).round(2).to_string())
    P("announcement-covered events: %d of %d; years: %s" % (
        int((D["ann_covered"] == 1).sum()), len(D), D[D["ann_covered"] == 1].groupby("year").size().to_dict()))
    C = F[F["grp"] == "CONF"]
    P("== same for the 556 confirmation trades")
    P(C[cols].notna().mean().round(2).to_string())


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "margin":
        margin()
    elif cmd == "revenue":
        revenue("--finmind" in sys.argv)
    elif cmd == "ann":
        ann()
    elif cmd == "events":
        events()
