"""
sandbox_r9_fill.py -- round 9, R9-0 (fillability diagnostic) and R9-1 (entry
at the signal-day close). ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section S.0 (committed before any
return statistic of this file existed); definitions are frozen there.

R9-1 is a measurement of the size of the overnight gap and a bracket of fill
scenarios; it is NOT adoptable in this round whatever the result.

Run with PYTHONDONTWRITEBYTECODE=1:
  python archive/research/sandbox_r9_fill.py run     # R9-fill.json
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r9_common as k9                          # noqa: E402

b, c, m, g = k9.b, k9.c, k9.m, k9.g
SLOTS = k9.SLOTS
SEED = k9.SEED
MASK_SEED = SEED + 901
ARMS = ("E0", "E1", "E2", "E3", "E4")
LINES = ("stress", "slip0")


def pct(a, q):
    return [float(x) for x in np.percentile(np.asarray(a, float), q)]


def trade_stats(df):
    r = df["ret"].to_numpy(float)
    if not len(r):
        return dict(n=0, win=None, mean=None)
    return dict(n=len(r), win=100.0 * float((r > 0).mean()), mean=float(r.mean()))


# ================================================================== R9-0
def r90(facts, prep):
    f = facts.f
    out = {}
    for scope in ("ALL",) + tuple(c.WINDOWS):
        sel = np.ones(len(f), bool) if scope == "ALL" else (f["window"] == scope).to_numpy()
        ff = f[sel]
        d = dict(n=int(sel.sum()),
                 open_limit_up=int(ff["open_limit_up"].sum()),
                 open_locked=int(ff["open_locked"].sum()),
                 flagged_below_9_9=int((ff["open_limit_up"] & (ff["g"] < 0.099)).sum()),
                 sig_limit_up=int(ff["sig_limit_up"].sum()))
        for line, base in (("slip0", prep.d0), ("stress", prep.d1)):
            bd = base[sel]
            keep_a = np.ones(len(bd), bool)
            keep_b = ~ff["open_limit_up"].to_numpy(bool)
            d["win_mean_%s" % line] = dict(as_is=trade_stats(bd[keep_a]),
                                           removed_limit_up_open=trade_stats(bd[keep_b]),
                                           only_limit_up_open=trade_stats(bd[~keep_b]))
        out[scope] = d
    out["engine_treatment"] = ("the baseline engine fills every entry at the open of d with no "
                               "check for a limit-up open or a locked session")
    return out


# ================================================================== g stats
def g_stats(facts):
    f = facts.f
    out = {}

    def one(sel):
        ff = f[sel]
        gg = ff["g"].to_numpy(float)
        lo, hi = k9.cluster_ci(gg, ff["sig"].to_numpy())
        return dict(n=int(len(gg)), mean=float(gg.mean()) * 100, median=float(np.median(gg)) * 100,
                    share_pos=100.0 * float((gg > 0).mean()), share_zero=100.0 * float((gg == 0).mean()),
                    ci_lo=lo * 100, ci_hi=hi * 100)
    for scope in ("ALL",) + tuple(c.WINDOWS):
        sel = np.ones(len(f), bool) if scope == "ALL" else (f["window"] == scope).to_numpy()
        out[scope] = one(sel)
    for y in sorted(set(s[:4] for s in f["sig"])):
        out["year_" + y] = one(f["sig"].str.slice(0, 4).to_numpy() == y)
    out["closable_only"] = one(facts.closable)
    out["sig_limit_up_n"] = int((~facts.closable).sum())
    out["g_le_0_closable_n"] = int(((f["g"] <= 0) & facts.closable).sum())
    return out


# ============================================================ per-trade arms
def draw_masks(n, iters):
    rng = np.random.default_rng(MASK_SEED)
    return rng.random((iters, n))


def arm_selected(facts, iters):
    """Boolean matrices (arm -> [iters or 1, n]) of which trades are filled at
    the signal-day close."""
    cl = facts.closable
    gg = facts.f["g"].to_numpy(float)
    U = draw_masks(len(cl), iters)
    p4 = np.where(gg <= 0, 0.8, 0.3)
    return dict(E0=np.zeros((1, len(cl)), bool),
                E1=cl[None, :].copy(),
                E2=(cl & (gg <= 0))[None, :],
                E3=(U < 0.5) & cl[None, :],
                E4=(U < p4[None, :]) & cl[None, :])


def arm_returns(sel_row, ret0, ret1):
    return np.where(sel_row, ret1, ret0)


def per_trade(facts, prep, sels, rets):
    """rets[line] = (ret0, ret1) per-trade arrays (all 556). Returns the per-
    arm, per-line, per-window stats and paired differences vs E0."""
    f = facts.f
    out = {}
    for line in LINES:
        r0, r1 = rets[line]
        out[line] = {}
        for scope in c.WINDOWS:
            wm = (f["window"] == scope).to_numpy()
            sigs = f["sig"].to_numpy()[wm]
            base_df = pd.DataFrame(dict(sig=sigs, ret=r0[wm]))
            row = {}
            row["E0"] = trade_stats(base_df)
            for arm in ("E1", "E2"):
                rr = arm_returns(sels[arm][0], r0, r1)[wm]
                cand = pd.DataFrame(dict(sig=sigs, ret=rr))
                st = trade_stats(cand)
                lo, hi = m.paired_dmean(base_df, cand)
                st.update(dmean=st["mean"] - row["E0"]["mean"], dwin=st["win"] - row["E0"]["win"],
                          ci_lo=float(lo), ci_hi=float(hi), n_filled=int(sels[arm][0][wm].sum()))
                row[arm] = st
            for arm in ("E3", "E4"):
                means, wins, dm = [], [], []
                for sel_row in sels[arm]:
                    rr = arm_returns(sel_row, r0, r1)[wm]
                    means.append(rr.mean())
                    wins.append(100.0 * (rr > 0).mean())
                    dm.append(rr.mean() - r0[wm].mean())
                row[arm] = dict(mean_p05_p50_p95=pct(means, [5, 50, 95]),
                                win_p05_p50_p95=pct(wins, [5, 50, 95]),
                                dmean_p05_p50_p95=pct(dm, [5, 50, 95]),
                                n_filled_p50=float(np.median(sels[arm][:, wm].sum(axis=1))))
            out[line][scope] = row
    return out


# ================================================================== books
def book_band(env, prep, facts, sels, scope, iters):
    """Paired strict-slot band over the same-day shuffles: arms E0..E4, 3/5/8
    slots, both price lines. E3/E4 draw k uses mask row k."""
    U = env.U
    f = facts.f
    wmask = (f["window"] == scope).to_numpy()
    labs_scope = set(f.index[wmask])
    lines = {}
    for line, slip in (("stress", k9.SLIP), ("slip0", 0.0)):
        close_df, ms_c, mu_c = k9.close_fill_frames(env, prep, facts, slip)
        close_df = close_df[close_df["window"] == scope]
        ms_c = {kk: v for kk, v in ms_c.items() if (kk - k9.CLOSE_LABEL) in labs_scope}
        mu_c = {kk: v for kk, v in mu_c.items() if (kk - k9.CLOSE_LABEL) in labs_scope}
        base_df = prep.frame(line)
        base_df = base_df[base_df["window"] == scope]
        lines[line] = (base_df, close_df, ms_c, mu_c, (U.mtm_s, U.mtm_u))
    labels = list(f.index)
    pos_of = {lab: i for i, lab in enumerate(labels)}
    sel_labels = {arm: [set(labels[j] for j in np.flatnonzero(sels[arm][r] & wmask))
                        for r in range(sels[arm].shape[0])] for arm in ARMS}
    acc = {}
    t0 = time.time()
    for kdraw, order in enumerate(b.shuffled_orders(env, scope, iters)):
        for line in LINES:
            base_df, close_df, ms_c, mu_c, bm = lines[line]
            T = k9.build_full_table(env, base_df, close_df, ms_c, mu_c, bm, order)
            span = (int(T["es"].min()), int(T["xs"].max()))
            for arm in ARMS:
                rows = sel_labels[arm]
                selected = rows[kdraw] if len(rows) > 1 else rows[0]
                V = k9.arm_view(T, selected)
                for k in SLOTS:
                    r = b.run_daily(V, k, env.ordinal, span=span)
                    acc.setdefault((line, arm, k), []).append((r["cagr"], r["mdd_mtm"], r["calmar"],
                                                                r["final"], len(r["taken"])))
    k9.say("  R9-1 band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    out = {}
    for line in LINES:
        for k in SLOTS:
            base = np.array(acc[(line, "E0", k)], float)
            row = {"E0": dict(cagr=pct(base[:, 0], [10, 50, 90]), mdd=pct(base[:, 1], [10, 50, 90]),
                              taken_p50=float(np.median(base[:, 4])))}
            for arm in ARMS[1:]:
                v = np.array(acc[(line, arm, k)], float)
                d_c, d_m = v[:, 0] - base[:, 0], v[:, 1] - base[:, 1]
                row[arm] = dict(cagr=pct(v[:, 0], [10, 50, 90]), mdd=pct(v[:, 1], [10, 50, 90]),
                                dcagr_p05_p50_p95=pct(d_c, [5, 50, 95]),
                                dmdd_p05_p50_p95=pct(d_m, [5, 50, 95]),
                                share_pos=100.0 * float((d_c > 1e-12).mean()),
                                taken_p50=float(np.median(v[:, 4])))
            out["%s_%d" % (line, k)] = row
    return out


def reading(pt, bands):
    """The pre-registered reading (S.0): (a) E1 beats E0 by >= +0.30 pp in both
    windows with the paired CI above 0, stress line; (b) E4 median dCAGR >= 0
    at all three slot counts in both windows (stress line)."""
    a = {}
    for scope in c.WINDOWS:
        x = pt["stress"][scope]["E1"]
        a[scope] = dict(dmean=x["dmean"], ci_lo=x["ci_lo"], ok=bool(x["dmean"] >= 0.30 and x["ci_lo"] > 0))
    a_ok = all(v["ok"] for v in a.values())
    bb = {}
    for scope in c.WINDOWS:
        for k in SLOTS:
            v = bands[scope]["stress_%d" % k]["E4"]["dcagr_p05_p50_p95"][1]
            bb["%s_%d" % (scope, k)] = dict(dcagr_p50=v, ok=bool(v >= 0))
    b_ok = all(v["ok"] for v in bb.values())
    return dict(a=a, a_ok=a_ok, b=bb, b_ok=b_ok, worth_paper_test=bool(a_ok and b_ok))


def cmd_run():
    t0 = time.time()
    env = k9.frozen_env()
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    prep = k9.Prep(env)
    par_prep = prep.parity()
    k9.say("prep parity: %s" % par_prep)
    facts = k9.Facts(env)
    iters = k9.BAND_ITERS
    f = facts.f
    base_rec = c.stats(prep.d0[c.wmask(prep.d0, "REC")])
    base_old = c.stats(prep.d0[c.wmask(prep.d0, "OLD")])
    k9.say("baseline: REC n=%d %.2f%% %+.2f | OLD n=%d %.2f%% %+.2f"
           % (base_rec["n"], base_rec["win"], base_rec["mean"], base_old["n"], base_old["win"], base_old["mean"]))
    d90 = r90(facts, prep)
    gst = g_stats(facts)
    sels = arm_selected(facts, iters)
    rets = {}
    for line in LINES:
        r0 = prep.ret_line(line)
        slip = k9.SLIP if line == "stress" else 0.0
        r1 = r0.copy()
        for i in np.flatnonzero(facts.closable):
            r1[i] = prep.replay_close_fill(i, float(f["close_t"].iloc[i]), slip)["ret"]
        rets[line] = (r0, r1)
    pt = per_trade(facts, prep, sels, rets)
    bands = {scope: book_band(env, prep, facts, sels, scope, iters) for scope in c.WINDOWS}
    rd = reading(pt, bands)
    out = dict(item="R9-0/R9-1", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=SEED,
               mask_seed=MASK_SEED, slip=k9.SLIP, parity=par, prep_parity=par_prep,
               baseline=dict(REC=base_rec, OLD=base_old, n=len(f)),
               r90=d90, g=gst, per_trade=pt, bands=bands, reading=rd,
               runtime_s=round(time.time() - t0, 1))
    k9.write_json("R9-fill.json", out)
    k9.say("reading: a_ok=%s b_ok=%s -> worth_paper_test=%s" % (rd["a_ok"], rd["b_ok"], rd["worth_paper_test"]))


# R.2 (docs/BACKTEST_LOG.md): baseline strict-slot book, stress line, 200 shuffles:
# (CAGR p10, p50, p90, MtM MDD p50), printed with one decimal
R1_EXPECTED = {("REC", 3): (1.7, 9.5, 18.8, -36.6), ("OLD", 3): (28.1, 33.4, 39.0, -25.4),
               ("REC", 5): (12.0, 17.5, 24.2, -25.2), ("OLD", 5): (18.6, 20.2, 22.0, -23.4),
               ("REC", 8): (24.5, 27.1, 29.5, -15.9), ("OLD", 8): (14.2, 14.7, 14.7, -14.2)}


def cmd_base():
    """S.1: reproduce the frozen baseline (556 trades, 70.81 / 69.52), the
    engine parity (432 runs) and the R.2 baseline book numbers; stop on a miss."""
    t0 = time.time()
    env = k9.frozen_env()
    par = b.cmd_parity(env)
    ts, d0, d1 = c.base("research")
    rec, old = c.stats(d0[c.wmask(d0, "REC")]), c.stats(d0[c.wmask(d0, "OLD")])
    assert len(d0) == 556 and abs(rec["win"] - 70.81) < 0.005 and abs(old["win"] - 69.52) < 0.005, (rec, old)
    U = env.U
    base_s = U.frames[k9.SLIP]
    book, bad = {}, []
    for scope in c.WINDOWS:
        wm = (base_s["window"] == scope).to_numpy()
        acc = {k: [] for k in SLOTS}
        for order in b.shuffled_orders(env, scope, k9.BAND_ITERS):
            T = b.trade_table(U, base_s[wm].loc[order])
            for k in SLOTS:
                r = b.run_daily(T, k, env.ordinal)
                acc[k].append((r["cagr"], r["mdd_mtm"]))
        for k in SLOTS:
            a = np.array(acc[k])
            got = tuple(pct(a[:, 0], [10, 50, 90])) + (float(np.percentile(a[:, 1], 50)),)
            book["%s_%d" % (scope, k)] = dict(cagr=list(got[:3]), mdd_p50=got[3])
            exp = R1_EXPECTED[(scope, k)]
            if any(abs(round(x, 1) - y) > 1e-9 for x, y in zip(got, exp)) and k9.BAND_ITERS == 200:
                bad.append((scope, k, got, exp))
    out = dict(item="S.1", trades=len(d0), REC=rec, OLD=old, parity=par, book=book,
               mismatches=bad, runtime_s=round(time.time() - t0, 1))
    k9.write_json("R9-base.json", out)
    k9.say("baseline: %d trades REC n=%d %.2f%% %+.2f | OLD n=%d %.2f%% %+.2f; mismatches vs R.2: %d"
           % (len(d0), rec["n"], rec["win"], rec["mean"], old["n"], old["win"], old["mean"], len(bad)))
    if bad:
        raise SystemExit("baseline does not reproduce R.2: %r" % (bad,))


def cmd_diag():
    """POST-HOC (not registered; written after the R9-1 numbers were seen):
    where does the entry-price gain of E1 go? Per baseline exit reason, the
    mean of E1 - E0 per trade on the stress line, and how often the exit
    reason changes. Only used to explain the result, never to decide."""
    env = k9.frozen_env()
    prep = k9.Prep(env)
    facts = k9.Facts(env)
    f = facts.f
    why0 = prep.d1["why"].to_numpy()
    r0 = prep.ret_line("stress")
    r1, why1 = r0.copy(), why0.copy()
    for i in np.flatnonzero(facts.closable):
        r = prep.replay_close_fill(i, float(f["close_t"].iloc[i]), k9.SLIP)
        r1[i], why1[i] = r["ret"], r["why"]
    gap = f["g"].to_numpy(float) * 100.0
    out = {}
    for scope in ("ALL",) + tuple(c.WINDOWS):
        sel = facts.closable & (np.ones(len(f), bool) if scope == "ALL" else (f["window"] == scope).to_numpy())
        rows = {}
        for w in sorted(set(why0[sel])):
            mk = sel & (why0 == w)
            rows[w] = dict(n=int(mk.sum()), mean_e0=float(r0[mk].mean()), mean_e1=float(r1[mk].mean()),
                           mean_diff=float((r1[mk] - r0[mk]).mean()), mean_gap_pct=float(gap[mk].mean()),
                           reason_changed=int((why1[mk] != why0[mk]).sum()))
        out[scope] = dict(by_exit=rows, n=int(sel.sum()), mean_diff=float((r1[sel] - r0[sel]).mean()),
                          mean_gap_pct=float(gap[sel].mean()))
    k9.write_json("R9-fill-diag.json", out)
    for scope, v in out.items():
        k9.say("%s: n %d mean gap %+.2f mean E1-E0 %+.2f" % (scope, v["n"], v["mean_gap_pct"], v["mean_diff"]))
        for w, x in v["by_exit"].items():
            k9.say("   %-5s n %3d gap %+5.2f  E0 %+6.2f E1 %+6.2f diff %+5.2f  reason changed %d"
                   % (w, x["n"], x["mean_gap_pct"], x["mean_e0"], x["mean_e1"], x["mean_diff"], x["reason_changed"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    elif cmd == "base":
        cmd_base()
    elif cmd == "diag":
        cmd_diag()
    else:
        raise SystemExit("usage: base | run | diag")
