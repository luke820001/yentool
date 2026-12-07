"""Round-6 P6-2 (2026-12-06): post-crash recovery window. ASCII only.

  cd D:/YenTool; PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 python -X utf8 archive/research/sandbox_r6_postcrash.py

(i) descriptive: the 556 baseline trades split by whether the signal day lies
    in [first up-day, +40 sessions] of a deep TAIEX crash episode
    (scanner/crash_signal.py definitions: 1d <= -5%, 5d <= -7%, 20d <= -10%,
    episode gap 10 sessions, first up-day within 14 sessions after the first
    trigger).
(ii) candidate: inside that window only, the market gate is relaxed from
    TAIEX > MA20 and > MA60 to TAIEX > MA20. The ADDED CORE+ first-day OTC
    trades come from a universe rebuilt with r4_common.build_universe and a
    patched risk map (TAIEX > MA20 only); its full-risk-on subset is checked to
    be identical to the shipped research universe (no look-ahead / no drift).
Results -> $R4_OUT_DIR/R6-postcrash.json (default CACHE/results); redirect stdout to R6-postcrash.log.
"""
import os, sys, json, pickle
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "archive", "research"))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import numpy as np, pandas as pd
import r4_common as r4
OUT = os.environ.get("R4_OUT_DIR") or os.path.join(r4.CACHE, "results")
os.makedirs(OUT, exist_ok=True)
from scanner import crash_signal as cs  # noqa: E402

SEED = 7
HOLD_WIN = cs.HOLD_SESSIONS   # 40
P = print


def taiex_frame(cal):
    tw = pd.read_csv(os.path.join("data", "research_taiex.csv"))
    tw["date"] = tw["date"].astype(str).str[:10]
    tw = tw[tw["date"].isin(set(cal))].reset_index(drop=True)
    c = pd.to_numeric(tw["close"], errors="coerce")
    tw["close"] = c
    tw["ma20"] = c.rolling(20).mean()
    tw["ma60"] = c.rolling(60).mean()
    tw["ro"] = (c > tw["ma20"]) & (c > tw["ma60"])
    tw["ro20"] = c > tw["ma20"]
    return tw


def episodes(tw):
    """Episode list: start idx, last trigger idx, first up-day idx (or None),
    window [j, j+40] in series indices. Same grouping as crash_signal.evaluate."""
    dates = list(tw["date"])
    closes = [float(x) for x in tw["close"]]
    n = len(closes)
    rets = {k: cs._returns(closes, w) for k, w, _ in cs.TRIGGERS}
    trig = [i for i in range(n) if cs._fired(rets, i)]
    starts, prev = [], -10 ** 9
    for i in trig:
        if i - prev > cs.EPISODE_GAP:
            starts.append(i)
        prev = i
    eps = []
    for s in starts:
        j = None
        for k in range(s + 1, min(s + cs.UP_WINDOW + 1, n)):
            r = rets["r1"][k]
            if r is not None and r > 0:
                j = k
                break
        fired = sorted(set(k for k in trig if s <= k <= s + cs.EPISODE_GAP * 6 and cs._fired(rets, k)))
        eps.append(dict(start=s, start_date=dates[s], up=j, up_date=dates[j] if j is not None else None,
                        end=min(j + HOLD_WIN, n - 1) if j is not None else None,
                        end_date=dates[min(j + HOLD_WIN, n - 1)] if j is not None else None,
                        kinds=sorted(set(k for kk in [cs._fired(rets, i) for i in trig if s <= i <= (starts[starts.index(s) + 1] - 1 if starts.index(s) + 1 < len(starts) else n)] for k in kk))))
    return eps


def day_map(tw, eps):
    """date -> episode number (1-based) when inside [up-day, up-day+40]"""
    m = {}
    dates = list(tw["date"])
    for e_no, e in enumerate(eps, 1):
        if e["up"] is None:
            continue
        for i in range(e["up"], e["end"] + 1):
            m.setdefault(dates[i], e_no)
    return m


def st(df):
    s = r4.stats(df)
    return "n=%3d win %5.1f%% mean %+6.2f sum %+7.1f" % (s["n"], s["win"] if s["n"] else float("nan"),
                                                            s["mean"] if s["n"] else float("nan"), s["sum"])


def exit_mix(df):
    if not len(df):
        return "-"
    g = df.groupby("why")["ret"].agg(["size", "mean"])
    return " ".join("%s %d@%+.1f" % (k, r["size"], r["mean"]) for k, r in g.iterrows())


def gates_add(base_w, comb_w, base_slip_w, comb_slip_w, added_w):
    """Seven-gate style comparison comb (= base + added) vs base inside one window."""
    sb, sc = r4.stats(base_w), r4.stats(comb_w)
    bl_b, bl_c = r4.boot_lo(base_w, "win"), r4.boot_lo(comb_w, "win")
    bm_b, bm_c = r4.boot_lo(base_w, "mean"), r4.boot_lo(comb_w, "mean")
    # halves: cut on base window order
    order = np.sort(base_w["sig"].to_numpy())
    cut = order[len(order) // 2]
    hb = [r4.stats(base_w[base_w["sig"] < cut]), r4.stats(base_w[base_w["sig"] >= cut])]
    hc = [r4.stats(comb_w[comb_w["sig"] < cut]), r4.stats(comb_w[comb_w["sig"] >= cut])]
    qb = r4.quarters(comb_w, base_w)
    # paired by-signal-day bootstrap of mean(comb) - mean(base)
    rb = base_w["ret"].to_numpy(float); kb = base_w["sig"].to_numpy()
    ra = added_w["ret"].to_numpy(float); ka = added_w["sig"].to_numpy()
    days = np.unique(np.concatenate([kb, ka]))
    grp = [(rb[kb == d], ra[ka == d]) for d in days]
    rng = np.random.default_rng(SEED)
    dd = []
    for _ in range(1500):
        pick = rng.integers(0, len(grp), len(grp))
        xb = np.concatenate([grp[i][0] for i in pick]); xa = np.concatenate([grp[i][1] for i in pick])
        if len(xb) == 0:
            continue
        dd.append(np.concatenate([xb, xa]).mean() - xb.mean())
    lo, hi = np.percentile(dd, [2.5, 97.5])
    ss_b, ss_c = r4.stats(base_slip_w), r4.stats(comb_slip_w)
    res = dict(base=sb, comb=sc, boot_win=(bl_c, bl_b), boot_mean=(bm_c, bm_b), halves_base=hb, halves_comb=hc,
               quarters=qb, dci=(lo, hi), slip_base=ss_b, slip_comb=ss_c)
    g = dict(win=sc["win"] >= sb["win"], bootlo=bl_c >= bl_b,
             halves=all(hc[i]["win"] >= hb[i]["win"] for i in (0, 1)),
             quarters=qb["win"][0] >= qb["win"][1] - 1, slip=ss_c["win"] >= ss_b["win"])
    k = dict(mean=sc["mean"] > sb["mean"], win1pp=sc["win"] >= sb["win"] - 1.0, bootmean=bm_c >= bm_b,
             halves=all(hc[i]["mean"] >= hb[i]["mean"] for i in (0, 1)),
             q80=qb["mean"][0] >= 0.8 * qb["mean"][1], ci=lo > 0, slip=ss_c["mean"] > ss_b["mean"])
    res["gates"], res["money_gates"] = g, k
    return res


def main():
    ts, b0, bs = r4.base("research", "core")
    cal = r4.trade_calendar()
    tw = taiex_frame(cal)
    eps = episodes(tw)
    P("== deep-crash episodes on the research TAIEX series (%s .. %s, %d sessions)"
      % (tw["date"].iloc[0], tw["date"].iloc[-1], len(tw)))
    for i, e in enumerate(eps, 1):
        P("  ep%d start %s kinds %s up-day %s window end %s" % (i, e["start_date"], ",".join(e["kinds"]), e["up_date"], e["end_date"]))
    dm = day_map(tw, eps)
    ro_map = dict(zip(tw["date"], tw["ro"])); ro20_map = dict(zip(tw["date"], tw["ro20"]))
    b0 = b0.copy(); bs = bs.copy()
    b0["ep"] = b0["sig"].map(lambda d: dm.get(d, 0))
    bs["ep"] = b0["ep"].to_numpy()
    out = dict(episodes=eps)

    # ------------------------------------------------------------ (i) descriptive
    P("\n== (i) baseline 556 trades: inside [first up-day, +40 sessions] vs outside")
    for w in r4.WINDOWS:
        wm = r4.wmask(b0, w)
        x = b0[wm]
        P("  %s inside : %s | %s" % (w, st(x[x.ep > 0]), exit_mix(x[x.ep > 0])))
        P("  %s outside: %s | %s" % (w, st(x[x.ep == 0]), exit_mix(x[x.ep == 0])))
    x = b0
    P("  ALL inside : %s | %s" % (st(x[x.ep > 0]), exit_mix(x[x.ep > 0])))
    P("  ALL outside: %s | %s" % (st(x[x.ep == 0]), exit_mix(x[x.ep == 0])))
    P("  per episode (baseline trades inside the window):")
    for i, e in enumerate(eps, 1):
        y = b0[b0.ep == i]
        P("   ep%d %s..%s : %s" % (i, e["up_date"], e["end_date"], st(y) if len(y) else "n=0"))
    P("  leave-one-episode-out of the INSIDE set (baseline trades):")
    ins_all = b0[b0.ep > 0]
    for e_no in sorted(ins_all.ep.unique()):
        y = ins_all[ins_all.ep != e_no]
        P("   without ep%d: %s" % (e_no, st(y)))
    y = ins_all[~ins_all.ep.isin([3, 8])]
    P("   without ep3 and ep8: %s" % st(y))
    P("  episodes with >=1 baseline trade inside: %d; with >=5 trades: %d"
      % (int((ins_all.groupby("ep").size() >= 1).sum()), int((ins_all.groupby("ep").size() >= 5).sum())))
    # simple permutation view: is 'inside' different from a random same-size subset?
    ins = (b0.ep > 0).to_numpy()
    r = b0["ret"].to_numpy(float)
    rng = np.random.default_rng(SEED)
    k = int(ins.sum())
    sw = []; sm = []
    for _ in range(2000):
        idx = rng.choice(len(r), k, replace=False)
        sw.append(100 * (r[idx] > 0).mean()); sm.append(r[idx].mean())
    kw, km = 100 * (r[ins] > 0).mean(), r[ins].mean()
    P("  inside (n=%d) win %.1f%% sits at pct %.1f of random same-size subsets; mean %+.2f at pct %.1f"
      % (k, kw, 100 * np.mean(np.array(sw) < kw), km, 100 * np.mean(np.array(sm) < km)))
    out["desc"] = dict(n_inside=k)

    # ------------------------------------------------------------ (ii) superset universe
    P("\n== (ii) rebuilding the research universe with risk_on = TAIEX > MA20 only (patched risk map)")
    feats = r4.load_features()
    Ptab = pd.read_pickle(os.path.join(r4.CACHE, "sel_P_research_n20.pkl"))
    orig = r4._risk_maps

    def patched(cal_):
        tw_ = pd.read_csv(os.path.join("data", "research_taiex.csv"))
        tw_ = tw_[tw_["date"].isin(cal_)].reset_index(drop=True)
        c = pd.to_numeric(tw_["close"], errors="coerce")
        tw_["risk_on"] = c > c.rolling(20).mean()
        tw_["str20"] = c / c.rolling(20).mean() - 1
        return dict(zip(tw_["date"], tw_["risk_on"])), dict(zip(tw_["date"], tw_["str20"]))
    r4._risk_maps = patched
    try:
        U = r4.build_universe(Ptab, feats)
    finally:
        r4._risk_maps = orig
    P("  superset universe: %d trades (shipped research universe 1550)" % len(U))
    ref = r4.load_universe("research")
    sub = [t for t in U if ro_map.get(t["sig"], False)]
    ok, why = r4.same_trades(ref, sub)
    P("  parity: superset restricted to full risk_on == shipped universe: %s (%d vs %d)" % (why, len(sub), len(ref)))
    out["parity"] = dict(ok=bool(ok), why=why)
    if not ok:
        P("  PARITY FAILED: stop")
        json.dump(out, open(os.path.join(OUT, "R6-postcrash.json"), "w"), indent=1, default=str)
        return
    added_ts = [t for t in U if dm.get(t["sig"], 0) > 0 and ro20_map.get(t["sig"], False)
                and not ro_map.get(t["sig"], False) and r4.g.passes(t, r4.g.BASE_GATE)]
    P("  ADDED CORE+ first-day OTC trades (in window, TAIEX>MA20, not >MA60): %d" % len(added_ts))
    if not added_ts:
        P("  nothing admitted")
        return
    ad0 = r4.evaluate(added_ts); ad1 = r4.evaluate(added_ts, r4.SLIP)
    ad0["ep"] = [dm[t["sig"]] for t in added_ts]; ad1["ep"] = ad0["ep"].to_numpy()
    P("  added trades (slip 0): " + st(ad0) + " | " + exit_mix(ad0))
    P("  added trades (slip %.3f): %s" % (r4.SLIP, st(ad1)))
    for w in r4.WINDOWS:
        wm = r4.wmask(ad0, w)
        P("   %s added: %s | %s" % (w, st(ad0[wm]), exit_mix(ad0[wm])))
    P("  per episode (added trades):")
    for e_no in sorted(ad0.ep.unique()):
        y = ad0[ad0.ep == e_no]
        e = eps[e_no - 1]
        P("   ep%d %s..%s : %s | %s" % (e_no, e["up_date"], e["end_date"], st(y), exit_mix(y)))
    nep = int((ad0.groupby("ep").size() > 0).sum())
    P("  episodes carrying added trades: %d" % nep)
    P("  added trades list:")
    for _, row in ad0.iterrows():
        P("    ep%d %s %s ret %+6.2f %s" % (row["ep"], row["sig"], row["sid"], row["ret"], row["why"]))
    out["added"] = ad0.drop(columns=[]).to_dict("records")

    # ------------------------------------------------------------ gates: base + added vs base
    comb0 = pd.concat([b0.drop(columns=["ep"]), ad0.drop(columns=["ep"])], ignore_index=True)
    comb1 = pd.concat([bs.drop(columns=["ep"]), ad1.drop(columns=["ep"])], ignore_index=True)
    comb0 = comb0.sort_values(["sig", "rank"], kind="mergesort").reset_index(drop=True)
    comb1 = comb1.sort_values(["sig", "rank"], kind="mergesort").reset_index(drop=True)
    P("\n== base + added vs base, per window")
    gres = {}
    for w in r4.WINDOWS:
        bw = b0[r4.wmask(b0, w)]; bsw = bs[r4.wmask(bs, w)]
        cw = comb0[r4.wmask(comb0, w)]; csw = comb1[r4.wmask(comb1, w)]
        aw = ad0[r4.wmask(ad0, w)]
        if not len(aw):
            P("  %s: no added trades" % w)
            continue
        r = gates_add(bw, cw, bsw, csw, aw)
        gres[w] = r
        P("  %s base %s | comb %s" % (w, st(bw), st(cw)))
        P("     bootLo win %.1f (base %.1f) mean %+.2f (base %+.2f) | dmean CI %+.2f..%+.2f | slip win %.1f (base %.1f) mean %+.2f (base %+.2f)"
          % (r["boot_win"][0], r["boot_win"][1], r["boot_mean"][0], r["boot_mean"][1], r["dci"][0], r["dci"][1],
             r["slip_comb"]["win"], r["slip_base"]["win"], r["slip_comb"]["mean"], r["slip_base"]["mean"]))
        P("     halves win comb %.1f/%.1f base %.1f/%.1f | quarters win %d/%d mean %d/%d"
          % (r["halves_comb"][0]["win"], r["halves_comb"][1]["win"], r["halves_base"][0]["win"], r["halves_base"][1]["win"],
             r["quarters"]["win"][0], r["quarters"]["win"][1], r["quarters"]["mean"][0], r["quarters"]["mean"][1]))
        P("     gates %s" % r["gates"]); P("     money gates %s" % r["money_gates"])
    out["gates"] = {w: {k: v for k, v in r.items() if k in ("gates", "money_gates", "dci")} for w, r in gres.items()}

    P("\n== leave-one-episode-out (added trades only; REC and OLD pooled)")
    allr = ad0["ret"].to_numpy(float)
    P("  all episodes: n=%d win %.1f%% mean %+.2f" % (len(allr), 100 * (allr > 0).mean(), allr.mean()))
    for e_no in sorted(ad0.ep.unique()):
        y = ad0[ad0.ep != e_no]
        if len(y):
            r_ = y["ret"].to_numpy(float)
            P("  without ep%d: n=%d win %.1f%% mean %+.2f sum %+.1f" % (e_no, len(r_), 100 * (r_ > 0).mean(), r_.mean(), r_.sum()))
    P("  baseline mean/win for reference: win %.1f%% mean %+.2f" % (100 * (b0.ret > 0).mean(), b0.ret.mean()))

    P("\n== money view (strict slots), base vs base+added, slip 0")
    mb, mc = r4.money(b0, (3, 5, 8)), r4.money(comb0, (3, 5, 8))
    for (_, a), (_, b) in zip(mb.iterrows(), mc.iterrows()):
        P("  base  " + r4.money_line(a)); P("  comb  " + r4.money_line(b))
    P("  money band (same-day random priority, 100 draws; p10/p50/p90 CAGR, MDD p50)")
    bb = r4.money_band(b0, (3, 5, 8), iters=100); bc = r4.money_band(comb0, (3, 5, 8), iters=100)
    for (_, a), (_, b) in zip(bb.iterrows(), bc.iterrows()):
        P("   slots %d base CAGR %.1f/%.1f/%.1f MDD %.1f | comb CAGR %.1f/%.1f/%.1f MDD %.1f"
          % (a.slots, a.cagr_p10, a.cagr_p50, a.cagr_p90, a.mdd_p50, b.cagr_p10, b.cagr_p50, b.cagr_p90, b.mdd_p50))
    # frequency
    P("  frequency: base %s | comb %s" % (r4.gaps(b0), r4.gaps(comb0)))

    # ------------------------------------------------------------ control: added vs random CORE+ ro20-not-ro60 days outside windows
    P("\n== reference: CORE+ first-day OTC trades on TAIEX>MA20-but-not->MA60 days OUTSIDE the crash windows")
    out_ts = [t for t in U if dm.get(t["sig"], 0) == 0 and ro20_map.get(t["sig"], False)
              and not ro_map.get(t["sig"], False) and r4.g.passes(t, r4.g.BASE_GATE)]
    if out_ts:
        o0 = r4.evaluate(out_ts)
        P("  outside windows: " + st(o0) + " | " + exit_mix(o0))
        for w in r4.WINDOWS:
            P("   %s: %s" % (w, st(o0[r4.wmask(o0, w)])))
    json.dump(out, open(os.path.join(OUT, "R6-postcrash.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
