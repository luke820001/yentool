"""
Round 7 (BACKTEST_LOG section Q) DISCOVERY stage. ASCII only.

Everything below follows the pre-registration in Q.0 (committed before any
outcome statistic was computed). Nothing is tuned after seeing a table.

  python -X utf8 archive/research/sandbox_r7_discover.py            # full run
  python -X utf8 archive/research/sandbox_r7_discover.py --no-perm  # skip the null

Input : $R7_DIR/features.pkl (sandbox_r7_features.py build)
Output: $R4_OUT_DIR (default %TEMP%/yentool_round4/results)/R7-discovery.json
        (stdout is the log; redirect it to R7-discovery.log)

Hypotheses: every cell (main effects and chip x information 2-way cells) with
n >= 100 events inside it and >= 100 events in its complement (same sample,
feature non-missing). Test: mean net return of the cell minus its complement,
cluster bootstrap by signal date (2000 draws, seed 7); z = diff / bootstrap
SD, two-sided normal-tail p; Benjamini-Hochberg q = 0.10 over ALL hypotheses.
"""
import json
import os
import pickle
import sys
import time
from math import erfc, sqrt

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np
import pandas as pd

import r4_common as r4                                   # noqa: E402  (chdir ROOT)
import sandbox_r7_features as ft                         # noqa: E402

SEED = 7
BOOT = 2000
Q = 0.10
MIN_CELL = 100
MIN_HALF = 30
MIN_SRC = 30
MIN_ABS_DIFF = 0.5
MAX_MONTH_SHARE = 0.25
NPERM = 20
OUT_DIR = os.environ.get("R4_OUT_DIR") or os.path.join(r4.CACHE, "results")
os.makedirs(OUT_DIR, exist_ok=True)
OUT_JSON = os.path.join(OUT_DIR, "R7-discovery%s.json" % ("-smoke" if "--smoke" in sys.argv else ""))

CONT = ["for5", "for20", "tru5", "tru20", "dlr5", "dlr20", "tru_share20",
        "mrg5", "mrg20", "mrg_vol", "sht_ratio", "sht_ratio_chg5"]
ANN_COLS = ["ann_" + c for c in ft.CLASSES] + ["ann_any", "ann_ge2"]


def P(*a):
    print(*a)
    sys.stdout.flush()


# ============================================================ cell building
def dord(sig):
    """Signal-date strings -> proleptic ordinals (unit-safe, unlike int64 of datetime)."""
    return pd.to_datetime(pd.Series(sig)).map(pd.Timestamp.toordinal).to_numpy()


def tercile_cuts(D):
    """33.3 / 66.7 percentiles on the FIRST time half of the discovery sample."""
    ords = dord(D["sig"])
    med = np.median(ords)
    first = D[ords <= med]
    cuts = {}
    for c in CONT:
        v = first[c].dropna().to_numpy()
        cuts[c] = (float(np.percentile(v, 100 / 3)), float(np.percentile(v, 200 / 3))) if len(v) > 30 else (np.nan, np.nan)
    return cuts, str(pd.Timestamp.fromordinal(int(med)).date())


def cells_for(F, cuts):
    """dict name -> dict(mask, defined, family) over the rows of F."""
    out = {}

    def add(name, fam, mask, defined, kind):
        out[name] = dict(mask=np.asarray(mask, bool) & np.asarray(defined, bool),
                         defined=np.asarray(defined, bool), family=fam, kind=kind)

    for c in CONT:
        lo, hi = cuts[c]
        x = F[c].to_numpy(float)
        d = ~np.isnan(x)
        add("%s:low" % c, "chip", x <= lo, d, "chip")
        add("%s:mid" % c, "chip", (x > lo) & (x <= hi), d, "chip")
        add("%s:high" % c, "chip", x > hi, d, "chip")
    s = F["tru_streak"].to_numpy(float)
    d = ~np.isnan(s)
    add("tru_streak:0", "chip", s == 0, d, "chip")
    add("tru_streak:1-2", "chip", (s >= 1) & (s <= 2), d, "chip")
    add("tru_streak:3+", "chip", s >= 3, d, "chip")
    x = F["tru_first"].to_numpy(float)
    add("tru_first:1", "chip", x == 1, ~np.isnan(x), "chip")
    ycls = F["yoy_cls"].to_numpy(object)
    yd = np.array([v is not None and v == v for v in ycls])
    for cls in ("neg", "0-20", "20-50", "50+"):
        add("yoy:%s" % cls, "rev", ycls == cls, yd, "info")
    for c, nm in (("pos3", "yoy3:pos3"), ("neg3", "yoy3:neg3"), ("accel_up", "accel:up"),
                  ("hi12", "hi12:1")):
        x = F[c].to_numpy(float)
        add(nm, "rev", x == 1, ~np.isnan(x), "info")
    cov = F["ann_covered"].to_numpy(float) == 1
    for c in ANN_COLS:
        x = F[c].to_numpy(float)
        add("%s:1" % c, "ann", x == 1, cov & ~np.isnan(x), "info")
    return out


def all_hypotheses(F, cells, base_mask):
    """Main-effect and 2-way hypotheses on the rows where base_mask holds.
    Returns list of dict(name, mask, comp, parents)."""
    hyps = []
    for nm, c in cells.items():
        m = c["mask"] & base_mask
        comp = c["defined"] & ~c["mask"] & base_mask
        hyps.append(dict(name=nm, mask=m, comp=comp, parents=(), kind=c["kind"]))
    chip = [k for k, v in cells.items() if v["kind"] == "chip"]
    info = [k for k, v in cells.items() if v["kind"] == "info"]
    for a in chip:
        for b in info:
            m = cells[a]["mask"] & cells[b]["mask"] & base_mask
            if m.sum() < MIN_CELL:
                continue
            dfn = cells[a]["defined"] & cells[b]["defined"] & base_mask
            comp = dfn & ~m
            hyps.append(dict(name="%s & %s" % (a, b), mask=m, comp=comp, parents=(a, b), kind="2way"))
    return [h for h in hyps if h["mask"].sum() >= MIN_CELL and h["comp"].sum() >= MIN_CELL]


# ============================================================== statistics
def bh(p, q=Q):
    p = np.asarray(p, float)
    m = len(p)
    order = np.argsort(p)
    ranked = p[order] * m / (np.arange(m) + 1)
    adj = np.minimum.accumulate(ranked[::-1])[::-1]
    adj = np.minimum(adj, 1.0)
    out = np.empty(m)
    out[order] = adj
    k = np.where(p[order] <= q * (np.arange(m) + 1) / m)[0]
    return out, (int(order[: k.max() + 1].size) if len(k) else 0)


def cluster_boot_z(ret, dates_idx, G, Mc, Mp, W):
    """Bootstrap mean(cell) - mean(comp) by signal-date cluster for all
    hypotheses at once. Mc, Mp: (N x H) bool; W: (B x G) draw counts."""
    N = len(ret)
    E = np.zeros((G, N))
    E[dates_idx, np.arange(N)] = 1.0
    Sc = E @ (Mc * ret[:, None])
    Nc = E @ Mc.astype(float)
    Sp = E @ (Mp * ret[:, None])
    Np_ = E @ Mp.astype(float)
    num_c, den_c = W @ Sc, W @ Nc
    num_p, den_p = W @ Sp, W @ Np_
    with np.errstate(invalid="ignore", divide="ignore"):
        d = num_c / den_c - num_p / den_p
    d[~np.isfinite(d)] = np.nan
    sd = np.nanstd(d, axis=0, ddof=1)
    base = (Sc.sum(0) / Nc.sum(0)) - (Sp.sum(0) / Np_.sum(0))
    lo, hi = np.nanpercentile(d, [2.5, 97.5], axis=0)
    return base, sd, lo, hi


def pnorm2(z):
    return np.array([erfc(abs(x) / sqrt(2)) if np.isfinite(x) else 1.0 for x in z])


def stats_of(df, m):
    s = df[m]
    if not len(s):
        return dict(n=0, win=np.nan, mean=np.nan, slip=np.nan, tp=np.nan)
    return dict(n=int(len(s)), win=float(100 * (s["ret"] > 0).mean()), mean=float(s["ret"].mean()),
                slip=float(s["ret_slip"].mean()), tp=float(100 * s["tp"].mean()))


def diff_mean(df, mask, comp, col="ret"):
    a, b = df.loc[mask, col], df.loc[comp, col]
    if len(a) == 0 or len(b) == 0:
        return np.nan
    return float(a.mean() - b.mean())


def conditions(df, h, diff, parent_diffs):
    """The eight pre-registered gates (the BH gate is added by the caller).
    df: the discovery frame; h: hypothesis dict with mask/comp aligned to df."""
    sign = 1.0 if diff > 0 else -1.0
    mask, comp = h["mask"], h["comp"]
    n_cell = int(mask.sum())
    out = {"n": n_cell >= MIN_CELL, "size": abs(diff) >= MIN_ABS_DIFF}
    # halves: cut at the median signal date of the events this hypothesis uses
    used = mask | comp
    dts = dord(df["sig"])
    med = np.median(dts[used])
    first, second = used & (dts <= med), used & (dts > med)
    hv = []
    for part in (first, second):
        mc, mp = mask & part, comp & part
        hv.append(None if (mc.sum() < MIN_HALF or mp.sum() == 0) else diff_mean(df, mc, mp))
    out["halves"] = all(v is not None and sign * v > 0 for v in hv)
    out["slip"] = sign * diff_mean(df, mask, comp, "ret_slip") > 0
    years = sorted(set(df.loc[used, "year"]))
    loyo = {}
    ok = True
    for y in years:
        keep = (df["year"] != y).to_numpy()
        v = diff_mean(df, mask & keep, comp & keep)
        loyo[y] = v
        if not (np.isfinite(v) and sign * v > 0):
            ok = False
    out["loyo"] = ok
    src = df["src"].to_numpy()
    sv = {}
    ok = True
    for nm, grp in (("OTC", src == "OTC_NC"), (("TSE"), (src == "TSE_CORE") | (src == "TSE_NC"))):
        mc, mp = mask & grp, comp & grp
        if mc.sum() < MIN_SRC or mp.sum() == 0:
            sv[nm] = None
            ok = False
        else:
            v = diff_mean(df, mc, mp)
            sv[nm] = v
            ok = ok and sign * v > 0
    out["sources"] = ok
    months = df["sig"].str.slice(0, 7).to_numpy()
    cm = pd.Series(months[mask]).value_counts()
    top = cm.index[0]
    share = float(cm.iloc[0] / cm.sum())
    keep = months != top
    v = diff_mean(df, mask & keep, comp & keep)
    out["episode"] = bool(share < MAX_MONTH_SHARE and np.isfinite(v) and sign * v > 0)
    out["parents"] = all(sign * diff > sign * pd_ for pd_ in parent_diffs) if parent_diffs else True
    detail = dict(halves=hv, loyo=loyo, sources=sv, top_month=top, top_month_share=share,
                  diff_wo_top_month=v)
    return out, detail


def per_year(df, mask, comp):
    rows = {}
    for y in sorted(set(df["year"])):
        k = (df["year"] == y).to_numpy()
        a, b = mask & k, comp & k
        rows[y] = dict(n_cell=int(a.sum()), n_comp=int(b.sum()),
                       diff=diff_mean(df, a, b) if a.sum() and b.sum() else None)
    return rows


# ================================================================== main
def main():
    perm = "--no-perm" not in sys.argv
    t0 = time.time()
    F = pickle.load(open(ft.FEAT_PKL, "rb"))
    D = F[F["grp"] == "DISC"].reset_index(drop=True)
    if "--smoke" in sys.argv:       # mechanics check only: outcomes replaced by noise
        r0 = np.random.default_rng(1)
        pm = r0.permutation(len(D))
        for c in ("ret", "ret_slip", "tp"):
            D[c] = D[c].to_numpy()[pm]
        P("SMOKE RUN: outcome columns permuted, numbers below are meaningless")
    P("discovery events %d; confirmation rows %d" % (len(D), int((F["grp"] == "CONF").sum())))
    cuts, med_date = tercile_cuts(D)
    P("tercile cut points from the first half (signal date <= %s):" % med_date)
    for c in CONT:
        P("  %-15s %+.5f %+.5f" % (c, cuts[c][0], cuts[c][1]))
    cells = cells_for(D, cuts)
    hyps = all_hypotheses(D, cells, np.ones(len(D), bool))
    kinds = pd.Series([h["kind"] for h in hyps]).value_counts().to_dict()
    n_main_defined = len(cells)
    P("cells defined: %d main-effect cells; hypotheses (n>=%d in cell and complement): %d  %s"
      % (n_main_defined, MIN_CELL, len(hyps), kinds))
    # ---- coverage of the announcement sample
    cov = D["ann_covered"].fillna(0).to_numpy() == 1
    P("announcement-covered events: %d of %d (%s .. %s)" % (
        int(cov.sum()), len(D), D.loc[cov, "sig"].min() if cov.any() else "-",
        D.loc[cov, "sig"].max() if cov.any() else "-"))
    ret = D["ret"].to_numpy(float)
    dates = D["sig"].to_numpy()
    ud, di = np.unique(dates, return_inverse=True)
    G = len(ud)
    rng = np.random.default_rng(SEED)
    W = rng.multinomial(G, np.ones(G) / G, size=BOOT).astype(float)
    Mc = np.stack([h["mask"] for h in hyps], axis=1)
    Mp = np.stack([h["comp"] for h in hyps], axis=1)
    diff, sd, lo, hi = cluster_boot_z(ret, di, G, Mc, Mp, W)
    z = diff / sd
    p = pnorm2(z)
    adj, nrej = bh(p)
    P("hypotheses %d, BH(q=%.2f) rejections %d, bootstrap %.0fs" % (len(hyps), Q, nrej, time.time() - t0))
    # ---- calibration: returns shuffled within year
    null_counts = []
    if perm:
        yrs = D["year"].to_numpy()
        rp = np.random.default_rng(SEED + 1)
        for _ in range(NPERM):
            r2 = ret.copy()
            for y in np.unique(yrs):
                ix = np.where(yrs == y)[0]
                r2[ix] = ret[rp.permutation(ix)]
            d2, s2, _, _ = cluster_boot_z(r2, di, G, Mc, Mp, W)
            p2 = pnorm2(d2 / s2)
            null_counts.append(bh(p2)[1])
        P("null calibration (returns shuffled within year, %d runs): BH rejections mean %.2f max %d"
          % (NPERM, float(np.mean(null_counts)), int(max(null_counts))))
    # ---- per-hypothesis table
    name_ix = {h["name"]: i for i, h in enumerate(hyps)}
    rows = []
    for i, h in enumerate(hyps):
        sc, sp = stats_of(D, h["mask"]), stats_of(D, h["comp"])
        rows.append(dict(name=h["name"], kind=h["kind"], n=sc["n"], n_comp=sp["n"],
                         win=sc["win"], win_comp=sp["win"], mean=sc["mean"], mean_comp=sp["mean"],
                         slip=sc["slip"], slip_comp=sp["slip"], tp=sc["tp"], tp_comp=sp["tp"],
                         diff=float(diff[i]), ci_lo=float(lo[i]), ci_hi=float(hi[i]),
                         z=float(z[i]), p=float(p[i]), p_bh=float(adj[i]),
                         bh=bool(adj[i] <= Q)))
    T = pd.DataFrame(rows)
    P("")
    P("== top 25 hypotheses by |z| (all numbers; * = BH pass)")
    top = T.reindex(T["z"].abs().sort_values(ascending=False).index).head(25)
    for _, r in top.iterrows():
        P("%s %-52s n %4d/%4d win %5.1f/%5.1f mean %+5.2f/%+5.2f slip %+5.2f/%+5.2f tp %4.1f/%4.1f "
          "diff %+5.2f [%+5.2f,%+5.2f] z %+5.2f p %.4f pBH %.3f"
          % ("*" if r["bh"] else " ", r["name"], r["n"], r["n_comp"], r["win"], r["win_comp"],
             r["mean"], r["mean_comp"], r["slip"], r["slip_comp"], r["tp"], r["tp_comp"],
             r["diff"], r["ci_lo"], r["ci_hi"], r["z"], r["p"], r["p_bh"]))
    # ---- full gates on every BH passer (and on the top 10 by |z| as info)
    check = set(T.index[T["bh"]].tolist()) | set(top.index[:10].tolist())
    results = {}
    passers = []
    for i in sorted(check):
        h = hyps[i]
        pdiffs = []
        for par in h["parents"]:
            j = name_ix.get(par)
            pdiffs.append(float(diff[j]) if j is not None else diff_mean(
                D, cells[par]["mask"], cells[par]["defined"] & ~cells[par]["mask"]))
        cond, detail = conditions(D, h, float(diff[i]), pdiffs)
        cond["bh"] = bool(T.loc[i, "bh"])
        allok = all(cond[k] for k in ("n", "size", "halves", "slip", "loyo", "sources", "episode",
                                      "parents", "bh"))
        results[h["name"]] = dict(conditions=cond, detail=detail, passed=allok,
                                  per_year=per_year(D, h["mask"], h["comp"]),
                                  parent_diffs=pdiffs)
        if allok:
            passers.append(i)
    P("")
    P("== gate table (rows: BH passers + top 10 by |z|)")
    P("%-52s %s" % ("hypothesis", " ".join("%-8s" % k for k in
                                         ("bh", "size", "halves", "slip", "loyo", "sources", "episode", "parents", "ALL"))))
    for nm, r in results.items():
        c = r["conditions"]
        P("%-52s %s" % (nm, " ".join("%-8s" % ("ok" if c[k] else "FAIL") for k in
                                     ("bh", "size", "halves", "slip", "loyo", "sources", "episode", "parents"))
                        + " %-8s" % ("PASS" if r["passed"] else "no")))
    P("")
    P("== per-year mean difference (cell - complement; n_cell) for the rows above")
    for nm, r in results.items():
        P("%-52s %s" % (nm, "  ".join("%s %s(%d)" % (y, "%+5.2f" % v["diff"] if v["diff"] is not None else "  -  ",
                                                      v["n_cell"]) for y, v in r["per_year"].items())))
        d = r["detail"]
        P("%-52s halves %s | sources %s | top month %s %.0f%% | diff w/o it %+.2f" % (
            "", ["%.2f" % v if v is not None else "-" for v in d["halves"]],
            {k: ("%.2f" % v if v is not None else "-") for k, v in d["sources"].items()},
            d["top_month"], 100 * d["top_month_share"], d["diff_wo_top_month"]))
    # ---- selection (<= 3, Jaccard < 0.5 against already selected)
    P("")
    order = sorted(passers, key=lambda i: (adj[i], -abs(diff[i])))
    sel = []
    for i in order:
        if len(sel) == 3:
            break
        mi = hyps[i]["mask"]
        if any((mi & hyps[j]["mask"]).sum() / max(1, (mi | hyps[j]["mask"]).sum()) >= 0.5 for j in sel):
            continue
        sel.append(i)
    P("patterns passing every discovery gate: %d; sent to confirmation: %d" % (len(passers), len(sel)))
    for i in sel:
        P("  SELECT %s direction %s diff %+.2f pBH %.4f" % (
            hyps[i]["name"], "good" if diff[i] > 0 else "bad", diff[i], adj[i]))
    out = dict(
        n_discovery=len(D), tercile_cut_date=med_date, cuts=cuts, n_hypotheses=len(hyps),
        n_main_cells=n_main_defined, kinds=kinds, bh_rejections=nrej, null_bh=null_counts,
        n_ann_covered=int(cov.sum()),
        table=T.to_dict(orient="records"), gates=results,
        selected=[dict(name=hyps[i]["name"], direction="good" if diff[i] > 0 else "bad",
                       diff=float(diff[i]), p_bh=float(adj[i])) for i in sel])
    json.dump(out, open(OUT_JSON, "w"), default=lambda o: None if o != o else str(o), indent=1)
    P("wrote %s (%.0fs)" % (OUT_JSON, time.time() - t0))


if __name__ == "__main__":
    main()
