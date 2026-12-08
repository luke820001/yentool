"""
Round 7 (BACKTEST_LOG section Q) feature + outcome table. ASCII only.

Builds one row per event for the DISCOVERY sample (sandbox_r7_sample.py) and
for the 556 CONFIRMATION trades, with the pre-registered features (section
Q.0), the outcome under the shipped rule (net return, 0.5% slippage return,
exit reason) and coverage flags. Nothing here looks at an outcome to choose a
feature: the feature code never reads the return columns.

Timing (every feature is knowable before the next-session open):
  * flows and margin balances use sessions t-1 and earlier only;
  * monthly revenue: month M is visible on signal days after the 10th of M+1
    (rolled to the next session), sandbox_r4_p26.visible_month;
  * announcements: stamp DATE in the five sessions t-4..t (all of day t counts
    as known: entry is the next open). Pre-close variant (<= 13:30 on t) is
    stored as a separate column for the sensitivity only.

  python -X utf8 archive/research/sandbox_r7_features.py build
Output: $R7_DIR/features.pkl (default %TEMP%/yentool_round7).
"""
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
import sandbox_r4_p26 as p26                             # noqa: E402
import sandbox_r7_sample as smp                          # noqa: E402

OUT = smp.OUT
FEAT_PKL = os.path.join(OUT, "features.pkl")

# keyword classes on the announcement SUBJECT (section Q.0); a subject may
# belong to several classes. Chinese keywords as unicode escapes (ASCII file).
KEYWORDS = {
    "buyback": ("\u8cb7\u56de\u672c\u516c\u53f8", "\u5eab\u85cf\u80a1"),
    "raise": ("\u73fe\u91d1\u589e\u8cc7", "\u79c1\u52df", "\u8f49\u63db\u516c\u53f8\u50b5",
              "\u9644\u8a8d\u80a1\u6b0a", "\u6d77\u5916\u5b58\u8a17\u6191\u8b49", "\u52df\u96c6"),
    "results": ("\u81ea\u7d50", "\u640d\u76ca", "\u76c8\u9918", "\u8ca1\u6e2c",
                "\u8ca1\u52d9\u9810\u6e2c", "\u8ca1\u52d9\u5831\u544a", "\u8ca1\u52d9\u5831\u8868",
                "\u7a05\u524d"),
    "dividend": ("\u80a1\u5229", "\u9664\u6b0a", "\u9664\u606f", "\u914d\u606f", "\u914d\u80a1",
                 "\u76c8\u9918\u5206\u914d"),
    "clarify": ("\u6f84\u6e05", "\u5a92\u9ad4\u5831\u5c0e", "\u5a92\u9ad4\u5831\u8f09", "\u5831\u5c0e"),
    "asset": ("\u53d6\u5f97", "\u8655\u5206", "\u4f75\u8cfc", "\u5408\u4f75", "\u6536\u8cfc",
              "\u51fa\u552e", "\u8cfc\u8cb7", "\u8b93\u8207", "\u53d7\u8b93"),
    "conf": ("\u6cd5\u4eba\u8aaa\u660e\u6703", "\u6cd5\u8aaa\u6703",
             "\u6295\u8cc7\u4eba\u8aaa\u660e\u6703"),
}
CLASSES = tuple(KEYWORDS) + ("other",)
PRE_CLOSE = "13:30:00"


def classify(subject):
    hit = {k for k, kws in KEYWORDS.items() if any(w in subject for w in kws)}
    return hit if hit else {"other"}


def _ro(path):
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True)


# ============================================================== loaders
def load_series(sids, cal, margin=True):
    """dict name -> {sid: float array aligned to cal} for volume, inst nets,
    margin balances. margin=False skips the margin DBs and leaves the two
    margin series empty (callers that need flows only)."""
    sidset = set(sids)
    ci = {d: i for i, d in enumerate(cal)}
    n = len(cal)

    def pack(df, cols):
        out = {c: {} for c in cols}
        df = df[df["date"].isin(ci)]
        for sid, grp in df.groupby("stock_id"):
            idx = grp["date"].map(ci).to_numpy()
            for c in cols:
                a = np.full(n, np.nan)
                a[idx] = grp[c].to_numpy(float)
                out[c][sid] = a
        return out

    S = {}
    bars = r4.load_bars(sorted(sidset), cols=("Volume_Lot",))
    bars = bars[bars["Volume_Lot"] > 0]
    S.update(pack(bars, ["Volume_Lot"]))
    parts = []
    for b in ("otc", "tse"):
        con = _ro(os.path.join("data", "research_inst_%s.db" % b))
        d = pd.read_sql("SELECT stock_id, date, Foreign_Net, Trust_Net, Dealer_Net FROM data "
                        "WHERE date >= '2018-01-01'", con)
        con.close()
        parts.append(d)
    inst = pd.concat(parts, ignore_index=True)
    inst["stock_id"] = inst["stock_id"].astype(str)
    inst["date"] = inst["date"].astype(str).str.slice(0, 10)
    inst = inst[inst["stock_id"].isin(sidset)].drop_duplicates(["stock_id", "date"]).reset_index(drop=True)
    S.update(pack(inst, ["Foreign_Net", "Trust_Net", "Dealer_Net"]))
    if not margin:
        S.update(fin_bal={}, sht_bal={})
        return S
    parts = []
    for b in ("otc", "tse"):
        con = _ro(os.path.join("data", "research_margin_%s.db" % b))
        d = pd.read_sql("SELECT stock_id, date, fin_bal, sht_bal FROM margin", con)
        con.close()
        parts.append(d)
    mg = pd.concat(parts, ignore_index=True)
    mg["stock_id"] = mg["stock_id"].astype(str)
    mg = mg[mg["stock_id"].isin(sidset)].drop_duplicates(["stock_id", "date"]).reset_index(drop=True)
    S.update(pack(mg, ["fin_bal", "sht_bal"]))
    return S


def load_revenue():
    con = _ro(os.path.join("data", "research_revenue.db"))
    d = pd.read_sql("SELECT stock_id, ym, rev, rev_ly, yoy FROM revenue", con)
    con.close()
    d["stock_id"] = d["stock_id"].astype(str)
    d = d.drop_duplicates(["stock_id", "ym"])
    out = {}
    for sid, g_ in d.groupby("stock_id"):
        out[sid] = {(int(y[:4]), int(y[5:7])): (r, ly) for y, r, ly in
                    zip(g_["ym"], g_["rev"], g_["rev_ly"])}
    return out


def load_announcements():
    con = _ro(os.path.join("data", "research_announcements.db"))
    a = pd.read_sql("SELECT date, time, stock_id, subject FROM ann", con)
    f = pd.read_sql("SELECT date, rows FROM fetched", con)
    con.close()
    a["stock_id"] = a["stock_id"].astype(str)
    by = {}
    for sid, g_ in a.groupby("stock_id"):
        by[sid] = list(zip(g_["date"], g_["time"], g_["subject"]))
    ok = {d for d, n in zip(f["date"], f["rows"]) if n > 0}
    return by, ok


# ============================================================== features
def _flow(s, vol, ci, k, need):
    """sum(net over t-k..t-1) / sum(volume over the same sessions with a net)."""
    if s is None or ci - k < 0:
        return np.nan
    a = s[ci - k:ci]
    v = vol[ci - k:ci]
    ok = ~np.isnan(a) & ~np.isnan(v)
    if ok.sum() < need:
        return np.nan
    den = v[ok].sum()
    return float(np.clip(a[ok].sum() / den, -1, 1)) if den > 0 else np.nan


def chip_features(sid, ci, S):
    g = lambda name: S[name].get(sid)           # noqa: E731
    vol, fo, tr, dl = g("Volume_Lot"), g("Foreign_Net"), g("Trust_Net"), g("Dealer_Net")
    fb, sb = g("fin_bal"), g("sht_bal")
    f = {}
    if vol is None:
        vol = np.full(len(next(iter(S["Volume_Lot"].values()))), np.nan)
    f["for5"], f["for20"] = _flow(fo, vol, ci, 5, 4), _flow(fo, vol, ci, 20, 15)
    f["tru5"], f["tru20"] = _flow(tr, vol, ci, 5, 4), _flow(tr, vol, ci, 20, 15)
    f["dlr5"], f["dlr20"] = _flow(dl, vol, ci, 5, 4), _flow(dl, vol, ci, 20, 15)
    f["tru_streak"], f["tru_first"], f["tru_share20"] = np.nan, np.nan, np.nan
    if tr is not None and ci >= 21:
        last = tr[ci - 1]
        if not np.isnan(last):
            k = 0
            while ci - 1 - k >= 0 and tr[ci - 1 - k] > 0:
                k += 1
            f["tru_streak"] = float(k)
        w = tr[ci - 21:ci - 1]
        if (~np.isnan(w)).sum() >= 15 and not np.isnan(tr[ci - 1]):
            f["tru_first"] = float(tr[ci - 1] > 0 and not (w[~np.isnan(w)] > 0).any())
        w20 = tr[ci - 20:ci]
        ok = ~np.isnan(w20)
        if ok.sum() >= 15:
            f["tru_share20"] = float((w20[ok] > 0).mean())
    f["mrg5"] = f["mrg20"] = f["mrg_vol"] = f["sht_ratio"] = f["sht_ratio_chg5"] = np.nan
    if fb is not None and ci >= 21:
        def ratio(a, b):
            return a / b - 1 if (not np.isnan(a) and not np.isnan(b) and b >= 100) else np.nan
        f["mrg5"] = ratio(fb[ci - 1], fb[ci - 6])
        f["mrg20"] = ratio(fb[ci - 1], fb[ci - 21])
        v20 = vol[ci - 20:ci]
        if (~np.isnan(v20)).sum() >= 15 and not np.isnan(fb[ci - 1]):
            m = np.nanmean(v20)
            f["mrg_vol"] = fb[ci - 1] / m if m > 0 else np.nan
        if sb is not None:
            def sr(i):
                return sb[i] / fb[i] if (not np.isnan(fb[i]) and fb[i] >= 100 and not np.isnan(sb[i])) else np.nan
            f["sht_ratio"] = sr(ci - 1)
            a, b = sr(ci - 1), sr(ci - 6)
            f["sht_ratio_chg5"] = a - b if not (np.isnan(a) or np.isnan(b)) else np.nan
    return f


def revenue_features(sid, sig, cal, REV):
    out = dict(yoy=np.nan, yoy_cls=None, pos3=np.nan, neg3=np.nan, accel_up=np.nan, hi12=np.nan,
               rev_month=None)
    rv = REV.get(sid)
    if not rv:
        return out
    y, m = p26.visible_month(sig, cal)

    def get(k):
        z = p26._add_months(y, m, k)
        return rv.get(z)

    def yoy_at(k):
        v = get(k)
        if v is None or v[0] is None or v[1] is None or v[1] <= 0:
            return np.nan
        return v[0] / v[1] - 1

    y0 = yoy_at(0)
    if np.isnan(y0):
        return out
    out["rev_month"] = "%04d-%02d" % (y, m)
    out["yoy"] = y0
    out["yoy_cls"] = "neg" if y0 < 0 else "0-20" if y0 < 0.2 else "20-50" if y0 < 0.5 else "50+"
    y1, y2 = yoy_at(-1), yoy_at(-2)
    if not (np.isnan(y1) or np.isnan(y2)):
        out["pos3"] = float(y0 > 0 and y1 > 0 and y2 > 0)
        out["neg3"] = float(y0 < 0 and y1 < 0 and y2 < 0)
    if not np.isnan(y1):
        out["accel_up"] = float(y0 - y1 > 0)
    prev = [get(k) for k in range(-11, 0)]
    cur = get(0)
    if all(p is not None and p[0] is not None for p in prev) and cur and cur[0] is not None:
        out["hi12"] = float(cur[0] >= max(p[0] for p in prev))
    return out


def announcement_features(sid, ci, cal, ANN, OKD):
    d0, d1 = cal[ci - 4], cal[ci]
    window = cal[ci - 4:ci + 1]
    covered = all(d in OKD for d in window)
    out = dict(ann_covered=float(covered))
    items = [(d, t, s) for (d, t, s) in ANN.get(sid, ()) if d0 <= d <= d1]
    out["ann_n"] = float(len(items)) if covered else np.nan
    for c in CLASSES:
        out["ann_" + c] = np.nan
        out["annpre_" + c] = np.nan
    out["ann_any"] = out["ann_ge2"] = out["annpre_any"] = np.nan
    if not covered:
        return out
    seen = set()
    cls_hit, cls_pre = set(), set()
    n_pre = 0
    for d, t, s in items:
        if (d, t, s) in seen:
            continue
        seen.add((d, t, s))
        h = classify(s)
        cls_hit |= h
        if not (d == d1 and t > PRE_CLOSE):
            cls_pre |= h
            n_pre += 1
    out["ann_n"] = float(len(seen))
    for c in CLASSES:
        out["ann_" + c] = float(c in cls_hit)
        out["annpre_" + c] = float(c in cls_pre)
    out["ann_any"] = float(len(seen) >= 1)
    out["ann_ge2"] = float(len(seen) >= 2)
    out["annpre_any"] = float(n_pre >= 1)
    return out


# ===================================================== arbitrary (sid, sig)
_PAIR_CACHE = {}
CHIP_COLS = ("for5", "for20", "tru5", "tru20", "dlr5", "dlr20", "tru_streak", "tru_first",
             "tru_share20", "mrg5", "mrg20", "mrg_vol", "sht_ratio", "sht_ratio_chg5")


def features_for_pairs(pairs, S=None, REV=None, cal=None):
    """Chip + revenue features for an arbitrary list of (stock id, signal day)
    pairs, using exactly chip_features() and revenue_features() above (the
    pre-registered section Q.0 definitions; nothing is re-implemented).
    Margin and announcement features are not computed here (the two section Q
    candidates registered on 2026-12-08 need only for20 and yoy_cls).

    Returns a DataFrame (one row per pair, in order) with sid, sig and every
    chip_features / revenue_features column. A signal day that is not a
    research session gets all-missing chip columns. S / REV / cal can be
    injected (tests); when they are not, they come from the research DBs and
    the result of the last call is memoised for the process."""
    pairs = [(str(a), str(b)) for a, b in pairs]
    inject = S is not None or REV is not None or cal is not None
    key = tuple(pairs)
    if not inject and key in _PAIR_CACHE:
        return _PAIR_CACHE[key].copy()
    if cal is None:
        cal = r4.trade_calendar()
    cidx = {d: i for i, d in enumerate(cal)}
    if S is None:
        S = load_series(sorted({a for a, _ in pairs}), cal, margin=False)
    if REV is None:
        REV = load_revenue()
    rows = []
    for sid, sig in pairs:
        r = dict(sid=sid, sig=sig)
        if sig in cidx:
            r.update(chip_features(sid, cidx[sig], S))
        else:
            r.update({k: np.nan for k in CHIP_COLS})
        r.update(revenue_features(sid, sig, cal, REV))
        rows.append(r)
    F = pd.DataFrame(rows)
    if not inject:
        _PAIR_CACHE.clear()
        _PAIR_CACHE[key] = F.copy()
    return F


# ================================================================ build
def build():
    t0 = time.time()
    D, conf = smp.discovery_trades()
    events = [dict(t, grp="DISC") for t in D] + [dict(t, src="CONF", grp="CONF") for t in conf]
    cal = r4.trade_calendar()
    cidx = {d: i for i, d in enumerate(cal)}
    sids = sorted({t["sid"] for t in events})
    print("events %d, stocks %d" % (len(events), len(sids)))
    S = load_series(sids, cal)
    REV = load_revenue()
    ANN, OKD = load_announcements()
    print("loaded in %.0fs; announcement days with rows: %d" % (time.time() - t0, len(OKD)))
    rows = []
    for t in events:
        ci = cidx[t["sig"]]
        r = dict(sid=t["sid"], sig=t["sig"], src=t["src"], grp=t["grp"])
        r.update(chip_features(t["sid"], ci, S))
        r.update(revenue_features(t["sid"], t["sig"], cal, REV))
        r.update(announcement_features(t["sid"], ci, cal, ANN, OKD))
        rows.append(r)
    F = pd.DataFrame(rows)
    # outcomes (after all features are built; features never read them)
    for slip, col in ((0.0, "ret"), (r4.SLIP, "ret_slip")):
        ev = r4.evaluate(events, slip)
        F[col] = ev["ret"].to_numpy()
        if slip == 0.0:
            F["why"] = ev["why"].to_numpy()
            F["tp"] = (ev["why"] == "tp").astype(float).to_numpy()
            F["entry"] = ev["entry"].to_numpy()
            F["exit"] = ev["exit"].to_numpy()
            F["rank"] = ev["rank"].to_numpy()
            F["window"] = ev["window"].to_numpy()
    F["year"] = F["sig"].str.slice(0, 4)
    pickle.dump(F, open(FEAT_PKL, "wb"), protocol=pickle.HIGHEST_PROTOCOL)
    print("wrote %s: %d rows, %d columns, %.0fs" % (FEAT_PKL, len(F), F.shape[1], time.time() - t0))
    return F


def coverage(F):
    """Share of non-missing values per feature and year (no outcomes)."""
    cols = ["for5", "for20", "tru5", "tru20", "dlr5", "dlr20", "tru_streak", "tru_first",
            "tru_share20", "mrg5", "mrg20", "mrg_vol", "sht_ratio", "sht_ratio_chg5", "yoy",
            "pos3", "accel_up", "hi12", "ann_any"]
    return F[F["grp"] == "DISC"].groupby("year")[cols].apply(lambda x: x.notna().mean()).round(2)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        F = build()
        print(coverage(F).to_string())
    elif cmd == "coverage":
        F = pickle.load(open(FEAT_PKL, "rb"))
        print(coverage(F).to_string())
