"""Round-6 P6-1 (2026-12-06): meta-labelling -- a multivariate entry filter. ASCII only.

  cd D:/YenTool; PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 python -X utf8 archive/research/sandbox_r6_meta.py

Label: the trade wins under the shipped rule (net return > 0), slip 0.
Features: known at the signal-day close (list in FEATS). The 5-day institutional
flow uses the sessions t-5..t-1 only (published before the 15:00 scan), so no
same-evening publication assumption is needed. scikit-learn is NOT installed:
the model is an L2 logistic regression in numpy (IRLS), fixed C=0.1 (inverse
regularisation, intercept unpenalised), median-imputed, standardised on the
training block, clipped at +-3. The tree ensemble is skipped (no sklearn).

(a) expanding walk-forward, refit each calendar quarter, train = trades whose
    EXIT date is before the quarter start (label known), OOS = 2023-01-01+.
(b) purged 5-fold contiguous blocks: training trades whose [sig, exit] overlaps
    the test block's [first sig, last exit] are dropped. WEAKER evidence (the
    training set contains later data than the test block).
Filter (fixed in advance): skip the bottom 20% and, separately, 30% of the
predicted probability; the threshold is the 20/30th percentile of the model's
predictions on its own training block. Scored by r4.report_filter.
Permutation control: refit on label-shuffled data 300 times; real improvement
is placed in the null distribution.
Results -> $R4_OUT_DIR/R6-meta.json (default CACHE/results); redirect stdout to R6-meta.log.
"""
import os, sys, json, shutil, sqlite3, pickle, time
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "archive", "research"))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import numpy as np, pandas as pd
import r4_common as r4
OUT = os.environ.get("R4_OUT_DIR") or os.path.join(r4.CACHE, "results")
os.makedirs(OUT, exist_ok=True)

SEED = 7
C_PRIMARY = 0.1
NPERM = 300
BOOT = 2000
P = print
FEATS = ["ls", "rank", "atr", "dist52", "ret5", "ret20", "ret60", "rt", "bias", "ma20d", "ma60d",
         "lturn20", "vol_ratio", "day_chg", "range_pct", "close_pos", "str20", "taiex_d60",
         "otc_d20", "otc_d60", "n_core", "inst5"]
FEAT_PKL = os.path.join(OUT, "R6-meta-features.pkl")


# ----------------------------------------------------------------- features
def index_features():
    cal = r4.trade_calendar()
    tw = pd.read_csv(os.path.join("data", "research_taiex.csv"))
    tw["date"] = tw["date"].astype(str).str[:10]
    tw = tw[tw["date"].isin(set(cal))].reset_index(drop=True)
    c = pd.to_numeric(tw["close"], errors="coerce")
    tw["taiex_d60"] = c / c.rolling(60).mean() - 1
    tp = pd.read_csv(os.path.join("data", "research_tpex.csv"))[["date", "close"]]
    tp["date"] = tp["date"].astype(str).str[:10]
    c2 = pd.to_numeric(tp["close"], errors="coerce")
    tp["otc_d20"] = c2 / c2.rolling(20).mean() - 1
    tp["otc_d60"] = c2 / c2.rolling(60).mean() - 1
    return dict(zip(tw["date"], tw["taiex_d60"])), dict(zip(tp["date"], tp["otc_d20"])), dict(zip(tp["date"], tp["otc_d60"]))


def build_X(ts, b0):
    if os.path.exists(FEAT_PKL):
        return pickle.load(open(FEAT_PKL, "rb"))
    t0 = time.time()
    cal = set(r4.trade_calendar())
    sids = sorted(set(t["sid"] for t in ts))
    raw = r4.load_bars(sids)
    raw = raw[raw["date"].isin(cal) & (raw["Volume_Lot"] > 0)]
    bars = {sid: b.reset_index(drop=True) for sid, b in raw.groupby("stock_id")}
    # institutional flow: read a private COPY of the research inst db
    src = os.path.join("data", "research_inst_otc.db")
    dst = os.path.join(OUT, "R6-meta-inst_otc_copy.db")
    if not os.path.exists(dst):
        shutil.copyfile(src, dst)
    con = sqlite3.connect(dst)
    inst = pd.read_sql("SELECT stock_id, date, Inst_Net FROM data WHERE stock_id IN (%s)"
                       % ",".join("?" * len(sids)), con, params=sids)
    con.close()
    inst["date"] = inst["date"].astype(str).str[:10]
    inst["stock_id"] = inst["stock_id"].astype(str)
    inst = {sid: g.drop_duplicates("date").set_index("date")["Inst_Net"] for sid, g in inst.groupby("stock_id")}
    taiex_d60, otc_d20, otc_d60 = index_features()
    n_core = b0.groupby("sig")["sid"].transform("size").to_numpy()
    rows = []
    miss_inst = 0
    for t, nc in zip(ts, n_core):
        b = bars[t["sid"]]
        i = int(b.index[b["date"] == t["sig"]][0])
        c, h, l, v = (b[k].to_numpy(float) for k in ("close", "high", "low", "Volume_Lot"))
        ret20 = c[i] / c[i - 20] - 1 if i >= 20 else np.nan
        vr = v[i] / v[i - 20:i].mean() if i >= 20 else np.nan
        dchg = c[i] / c[i - 1] - 1 if i >= 1 else np.nan
        rng = (h[i] - l[i]) / c[i]
        cpos = (c[i] - l[i]) / (h[i] - l[i]) if h[i] > l[i] else 0.5
        # inst flow over the 5 sessions BEFORE the signal day
        i5 = np.nan
        s = inst.get(t["sid"])
        if s is not None and i >= 5:
            ds = list(b["date"].iloc[i - 5:i])
            vals = s.reindex(ds)
            if vals.notna().sum() >= 3:
                den = v[i - 5:i][vals.notna().to_numpy()].sum()   # Inst_Net is in lots like Volume_Lot
                i5 = float(np.clip(vals.sum() / den, -1, 1)) if den > 0 else np.nan
            else:
                miss_inst += 1
        else:
            miss_inst += 1
        rows.append(dict(ls=t["ls"], rank=t["rank"], atr=t["atr"], dist52=t["dist52"], ret5=t["ret5"],
                         ret20=ret20, ret60=t["ret60"], rt=t["rt"], bias=t["bias"], ma20d=t["ma20d"],
                         ma60d=t["ma60d"], lturn20=np.log(t["turn20"]) if t["turn20"] and t["turn20"] > 0 else np.nan,
                         vol_ratio=vr, day_chg=dchg, range_pct=rng, close_pos=cpos, str20=t["str20"],
                         taiex_d60=taiex_d60.get(t["sig"], np.nan), otc_d20=otc_d20.get(t["sig"], np.nan),
                         otc_d60=otc_d60.get(t["sig"], np.nan), n_core=float(nc), inst5=i5))
    X = pd.DataFrame(rows)[FEATS]
    P("  features built in %.0fs; inst5 missing for %d / %d trades" % (time.time() - t0, miss_inst, len(X)))
    pickle.dump(X, open(FEAT_PKL, "wb"))
    return X


# -------------------------------------------------------------------- model
def prep(Xtr, Xte):
    med = np.nanmedian(Xtr, axis=0)
    med = np.where(np.isnan(med), 0.0, med)
    A = np.where(np.isnan(Xtr), med, Xtr)
    B = np.where(np.isnan(Xte), med, Xte)
    mu, sd = A.mean(0), A.std(0)
    sd = np.where(sd < 1e-12, 1.0, sd)
    return np.clip((A - mu) / sd, -3, 3), np.clip((B - mu) / sd, -3, 3)


def fit_logit(X, y, C=C_PRIMARY, iters=60):
    n, p = X.shape
    Xb = np.c_[np.ones(n), X]
    w = np.zeros(p + 1)
    pen = np.r_[0.0, np.ones(p)] / C
    for _ in range(iters):
        z = np.clip(Xb @ w, -30, 30)
        mu = 1 / (1 + np.exp(-z))
        g = Xb.T @ (mu - y) + pen * w
        H = (Xb * (mu * (1 - mu) + 1e-9)[:, None]).T @ Xb + np.diag(pen)
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-9:
            break
    return w


def predict(w, X):
    return 1 / (1 + np.exp(-np.clip(np.c_[np.ones(len(X)), X] @ w, -30, 30)))


def auc(score, y):
    y = np.asarray(y, bool)
    n1, n0 = y.sum(), (~y).sum()
    if n1 == 0 or n0 == 0:
        return np.nan
    r = pd.Series(score).rank().to_numpy()
    return (r[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)


def auc_ci(score, y, sig, iters=BOOT, seed=SEED):
    score, y, sig = np.asarray(score), np.asarray(y), np.asarray(sig)
    days = np.unique(sig)
    idx = {d: np.where(sig == d)[0] for d in days}
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(iters):
        pick = rng.integers(0, len(days), len(days))
        ii = np.concatenate([idx[days[k]] for k in pick])
        a = auc(score[ii], y[ii])
        if not np.isnan(a):
            out.append(a)
    return np.percentile(out, [2.5, 97.5])


# --------------------------------------------------------------- schemes
def quarter_of(s):
    return s[:4] + "Q" + str((int(s[5:7]) - 1) // 3 + 1)


def qstart(q):
    return "%s-%02d-01" % (q[:4], 3 * (int(q[5]) - 1) + 1)


def walk_forward(X, y, sig, exit_, C=C_PRIMARY, first="2023-01-01", min_train=60, pcts=(20, 30)):
    """Returns prob (nan where no OOS), thresholds {pct: array} per trade (from the
    quarter's training block), trained flag."""
    n = len(y)
    prob = np.full(n, np.nan)
    thr = {p: np.full(n, np.nan) for p in pcts}
    qs = sorted(set(quarter_of(s) for s in sig if s >= first))
    for q in qs:
        s0 = qstart(q)
        tr = np.where(exit_ < s0)[0]
        te = np.where(np.array([quarter_of(s) == q for s in sig]))[0]
        if len(tr) < min_train or y[tr].min() == y[tr].max() or len(te) == 0:
            continue
        A, B = prep(X[tr], X[te])
        w = fit_logit(A, y[tr], C)
        prob[te] = predict(w, B)
        ptr = predict(w, A)
        for p in pcts:
            thr[p][te] = np.percentile(ptr, p)
    return prob, thr


def purged_kfold(X, y, sig, exit_, C=C_PRIMARY, K=5, pcts=(20, 30)):
    n = len(y)
    order = np.argsort(sig, kind="mergesort")
    blocks = np.array_split(order, K)
    prob = np.full(n, np.nan)
    thr = {p: np.full(n, np.nan) for p in pcts}
    dropped = []
    for te in blocks:
        s_lo, s_hi = min(sig[te]), max(exit_[te])
        rest = np.setdiff1d(np.arange(n), te)
        overl = (sig[rest] <= s_hi) & (exit_[rest] >= s_lo)
        tr = rest[~overl]
        dropped.append(int(overl.sum()))
        A, B = prep(X[tr], X[te])
        w = fit_logit(A, y[tr], C)
        prob[te] = predict(w, B)
        ptr = predict(w, A)
        for p in pcts:
            thr[p][te] = np.percentile(ptr, p)
    return prob, thr, dropped


def keep_mask(prob, thr, p):
    k = prob >= thr[p]
    return np.where(np.isnan(prob), False, k)


# ---------------------------------------------------------------- scoring
def window_delta(df, keep, w):
    wm = r4.wmask(df, w)
    r = df["ret"].to_numpy(float)[wm]
    k = keep[wm]
    if k.sum() == 0:
        return np.nan, np.nan, 0
    return 100 * ((r[k] > 0).mean() - (r > 0).mean()), r[k].mean() - r.mean(), int(k.sum())


def main():
    ts, b0, bs = r4.base("research", "core")
    b0 = b0.reset_index(drop=True); bs = bs.reset_index(drop=True)
    X = build_X(ts, b0)
    Xv = X.to_numpy(float)
    y = (b0["ret"].to_numpy(float) > 0).astype(float)
    sig = b0["sig"].to_numpy(str); exit_ = b0["exit"].to_numpy(str)
    P("== data: %d trades, win share %.3f; features %d; missing share per feature:" % (len(y), y.mean(), len(FEATS)))
    P("  " + " ".join("%s:%.2f" % (f, X[f].isna().mean()) for f in FEATS if X[f].isna().mean() > 0))
    P("  inst5 unit sanity: median |inst5| %.4f, p95 %.4f (should be a share of volume, well below 1)"
      % (X["inst5"].abs().median(), X["inst5"].abs().quantile(.95)))
    out = dict(n=len(y), C=C_PRIMARY, feats=FEATS)

    # ------------------------------------------------------------- AUC first
    P("\n== OUT-OF-SAMPLE AUC (cluster bootstrap by signal day, %d draws)" % BOOT)
    pa, ta = walk_forward(Xv, y, sig, exit_)
    pb, tb, dropped = purged_kfold(Xv, y, sig, exit_)
    ma = ~np.isnan(pa)
    rec = sig >= r4.RECENT_FROM
    old = sig < r4.RECENT_FROM
    res_auc = {}
    for lab, pr, m in (("(a) walk-forward, all OOS (2023-01+)", pa, ma),
                       ("(a) walk-forward, REC only", pa, ma & rec),
                       ("(b) purged 5-fold, all", pb, np.ones(len(y), bool)),
                       ("(b) purged 5-fold, REC", pb, rec),
                       ("(b) purged 5-fold, OLD", pb, old)):
        a = auc(pr[m], y[m])
        lo, hi = auc_ci(pr[m], y[m], sig[m])
        P("  %-40s n=%3d AUC %.3f  95%% CI %.3f..%.3f  %s" % (lab, m.sum(), a, lo, hi,
                                                              "CI includes 0.5" if lo <= 0.5 <= hi else "CI excludes 0.5"))
        res_auc[lab] = (a, lo, hi, int(m.sum()))
    P("  purged folds dropped (overlap) per fold: %s" % dropped)
    out["auc"] = res_auc
    # sensitivity (EXPLORATORY, not a selection step)
    P("  EXPLORATORY sensitivity of the AUC to C (primary stays C=%.2f):" % C_PRIMARY)
    for C in (0.01, 1.0):
        pa2, _ = walk_forward(Xv, y, sig, exit_, C)
        pb2, _, _ = purged_kfold(Xv, y, sig, exit_, C)
        m2 = ~np.isnan(pa2)
        P("   C=%-5g (a) all %.3f  (a) REC %.3f  (b) all %.3f" % (C, auc(pa2[m2], y[m2]), auc(pa2[m2 & rec], y[m2 & rec]), auc(pb2, y)))
    # single-feature OOS-free AUCs, for orientation only
    P("  EXPLORATORY single-feature AUC (direction-free, in-sample, orientation only):")
    sf = {f: auc(np.nan_to_num(X[f].to_numpy(float), nan=np.nanmedian(X[f])), y) for f in FEATS}
    P("   " + " ".join("%s:%.3f" % (f, v) for f, v in sorted(sf.items(), key=lambda kv: -abs(kv[1] - .5))[:8]))
    A, _ = prep(Xv, Xv)
    w = fit_logit(A, y)
    P("  EXPLORATORY full-sample standardised coefficients (in-sample, not used for any decision):")
    P("   " + " ".join("%s:%+.2f" % (f, c) for f, c in sorted(zip(FEATS, w[1:]), key=lambda kv: -abs(kv[1]))[:10]))

    # ------------------------------------------------------------- filters
    P("\n== fixed-in-advance filters: skip the bottom 20%% / 30%% (reported although the AUC verdict above decides)")
    realized = {}
    reports = {}
    for scheme, prob, thr in (("a", pa, ta), ("b", pb, tb)):
        for pc in (20, 30):
            keep = keep_mask(prob, thr, pc)
            if scheme == "a":
                sel = np.where(ma)[0]
                dfb, dfs = b0.iloc[sel].reset_index(drop=True), bs.iloc[sel].reset_index(drop=True)
                kk = keep[sel]
                label = "(a) walk-forward skip bottom %d%%  [OOS subset 2023-01+; its OLD slice is 2023-01..09 only]" % pc
            else:
                dfb, dfs, kk = b0, bs, keep
                label = "(b) purged K-fold skip bottom %d%%" % pc
            P("   realised skip share: %.1f%% (target %d%%)" % (100 * (1 - kk.mean()), pc))
            realized["%s%d" % (scheme, pc)] = float(1 - kk.mean())
            rep = r4.report_filter(label, dfb, kk, base_slip=dfs, slots=(3, 5, 8))
            reports["%s%d" % (scheme, pc)] = dict(
                seven_ok=rep["seven_ok"], money_ok=rep["money_ok"], control_ok=rep["control_ok"],
                windows={w: dict(kept=rep["windows"][w]["kept"], base=rep["windows"][w]["base"],
                                 gates=rep["windows"][w]["gates"], money_gates=rep["windows"][w]["money_gates"],
                                 diff_ci=rep["windows"][w]["diff_ci"]) for w in r4.WINDOWS})
            P("   money band (100 draws, p50 CAGR / MDD) base vs kept:")
            bb = r4.money_band(dfb, (3, 5, 8), iters=100)
            bk = r4.money_band(dfb[kk], (3, 5, 8), iters=100)
            for (_, a_), (_, b_) in zip(bb.iterrows(), bk.iterrows()):
                P("     slots %d base %.1f / %.1f | kept %.1f / %.1f" % (a_.slots, a_.cagr_p50, a_.mdd_p50, b_.cagr_p50, b_.mdd_p50))
            # who is removed?
            wr = dfb[~kk]
            P("   removed %d trades: win %.1f%% mean %+.2f | exits %s" % (
                len(wr), 100 * (wr.ret > 0).mean(), wr.ret.mean(),
                " ".join("%s %d" % kv for kv in wr["why"].value_counts().items())))
    out["realised_skip"] = realized
    out["reports"] = reports
    json.dump(out, open(os.path.join(OUT, "R6-meta.json"), "w"), indent=1, default=str)

    # ------------------------------------------------------------- permutation control
    P("\n== label-permutation control (%d refits of the whole procedure on shuffled labels)" % NPERM)
    rng = np.random.default_rng(SEED)
    nul = {k: [] for k in ("auc_a", "auc_b", "a20_REC_dw", "a20_REC_dm", "a30_REC_dw", "a30_REC_dm",
                           "b20_REC_dw", "b20_REC_dm", "b20_OLD_dw", "b20_OLD_dm",
                           "b30_REC_dw", "b30_REC_dm", "b30_OLD_dw", "b30_OLD_dm")}
    t0 = time.time()
    for it in range(NPERM):
        yp = rng.permutation(y)
        # the training labels are permuted; evaluation uses the REAL labels / returns
        pa_, ta_ = walk_forward(Xv, yp, sig, exit_)
        pb_, tb_, _ = purged_kfold(Xv, yp, sig, exit_)
        mm = ~np.isnan(pa_)
        nul["auc_a"].append(auc(pa_[mm], y[mm])); nul["auc_b"].append(auc(pb_, y))
        for pc in (20, 30):
            ka = keep_mask(pa_, ta_, pc); kb = keep_mask(pb_, tb_, pc)
            dw, dm, _ = window_delta(b0, ka, "REC"); nul["a%d_REC_dw" % pc].append(dw); nul["a%d_REC_dm" % pc].append(dm)
            for w_ in ("REC", "OLD"):
                dw, dm, _ = window_delta(b0, kb, w_)
                nul["b%d_%s_dw" % (pc, w_)].append(dw); nul["b%d_%s_dm" % (pc, w_)].append(dm)
    P("  (%.0fs)" % (time.time() - t0))
    real = {"auc_a": auc(pa[ma], y[ma]), "auc_b": auc(pb, y)}
    for pc in (20, 30):
        ka = keep_mask(pa, ta, pc); kb = keep_mask(pb, tb, pc)
        dw, dm, _ = window_delta(b0, ka, "REC"); real["a%d_REC_dw" % pc] = dw; real["a%d_REC_dm" % pc] = dm
        for w_ in ("REC", "OLD"):
            dw, dm, _ = window_delta(b0, kb, w_)
            real["b%d_%s_dw" % (pc, w_)] = dw; real["b%d_%s_dm" % (pc, w_)] = dm
    P("  %-14s %9s  %-30s %s" % ("statistic", "real", "null p5 / p50 / p95", "real percentile in null"))
    pct = {}
    for k, v in nul.items():
        a = np.array(v, float); a = a[~np.isnan(a)]
        pr = 100 * ((a < real[k] - 1e-12).sum() + 0.5 * (np.abs(a - real[k]) <= 1e-12).sum()) / len(a)
        pct[k] = pr
        P("  %-14s %9.3f  %7.3f / %7.3f / %7.3f      %5.1f" % (k, real[k], *np.percentile(a, [5, 50, 95]), pr))
    out["perm"] = dict(real=real, pct=pct, null={k: list(map(float, v)) for k, v in nul.items()})
    json.dump(out, open(os.path.join(OUT, "R6-meta.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
