"""
sandbox_r8_tp.py -- round 8, R8-4: fixed take-profit between +15 and +20.
ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section R.0 (committed before any
return statistic of this file existed); definitions are frozen there.

Only +18 had ever been run (BACKTEST_LOG K.3). Here the shipped rule
(sandbox_money.BASE = scanner.exit_rules.DEFAULT_RULE, tp +20) is replayed
with tp = +15 (plateau neighbour of +16 only, not a candidate), +16, +17,
+18, +19 and everything else unchanged, on the same 556 trades.

Scoring per level: the seven win-rate gates (plateau by the neighbour rule
below, no removed bucket) and the K.2 money gates, REC and OLD each, at slip 0
and at the SLIP stress; the strict-slot band (3/5/8 slots, one position per
name, 200 same-day shuffles, paired on the base book) is REPORTED, not scored
(K.2 precedent).

PASS for a level (16..19) only if every gate passes in both windows AND both
neighbours (level-1, level+1; +20 = base is neutral) have the same sign on
dMean (SLIP stress line) in both windows.

Run with PYTHONDONTWRITEBYTECODE=1:
  python archive/research/sandbox_r8_tp.py run     # R8-4.json
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r8_book as b                            # noqa: E402

c, p24, g, m = b.c, b.p24, b.g, b.m
R = c.R
SLIP = c.SLIP
SLOTS = b.SLOTS3
LEVELS = (15, 16, 17, 18, 19)
CANDIDATES = (16, 17, 18, 19)


def at_open_plan(t, why, bar, plan):
    """r4_common.at_open with the plan's own levels (tp varies here)."""
    if why == "late":
        return True
    if why not in ("tp", "stop", "lock") or bar >= len(t["o"]):
        return False
    E = float(t["o"][0])
    op = float(t["o"][bar])
    if why == "tp":
        return plan["tp"] is not None and op >= E * (1 + plan["tp"])
    if why == "stop":
        return op <= E * (1 - plan["stop"])
    return op <= max(E * (1 - plan["stop"]), E * (1 + plan["lock"]))


def level_frame(ts, base0, plan, slip):
    """Frame of one plan: sandbox_money.evaluate + exit_bar / at_open /
    window, row-aligned with the base frame."""
    d = m.evaluate(ts, plan, slip)
    assert (d["sig"].to_numpy() == base0["sig"].to_numpy()).all()
    assert (d["sid"].astype(str).to_numpy() == base0["sid"].astype(str).to_numpy()).all()
    d = d.copy()
    d["exit_bar"] = d["bars"].astype(int) - 1
    d["at_open"] = [at_open_plan(t, w, int(eb), plan) for t, w, eb in zip(ts, d["why"], d["exit_bar"])]
    d["window"] = base0["window"].to_numpy()
    d.index = base0.index
    return d


def paths(U, ts, d):
    """Mark-to-market paths of a candidate plan (as Universe builds them)."""
    ms, mu = {}, {}
    for lab, t, eb in zip(d.index, ts, d["exit_bar"].astype(int)):
        E = float(t["o"][0])
        ms[lab] = np.array([U.sidx[t["dates"][j]] for j in range(eb)], int)
        mu[lab] = np.array([g.net(E, float(t["c"][j])) for j in range(eb)], float)
    return ms, mu


def book_band(env, ts, cand_frames, paths_by, scope, iters):
    U = env.U
    base_s = U.frames[SLIP]
    wm = (base_s["window"] == scope).to_numpy()
    acc = {}
    t0 = time.time()
    for order in b.shuffled_orders(env, scope, iters):
        Tb = b.trade_table(U, base_s[wm].loc[order])
        Tc = {L: b.trade_table(U, cand_frames[L][wm].loc[order], mtm=paths_by[L]) for L in cand_frames}
        for k in SLOTS:
            rb = b.run_daily(Tb, k, env.ordinal)
            acc.setdefault((k, "base"), []).append((rb["cagr"], rb["mdd_mtm"], rb["calmar"], rb["final"]))
            for L in cand_frames:
                r = b.run_daily(Tc[L], k, env.ordinal)
                acc.setdefault((k, L), []).append((r["cagr"], r["mdd_mtm"], r["calmar"], r["final"]))
    b._say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    out = {}
    for k in SLOTS:
        base = np.array(acc[(k, "base")], float)
        row = dict(base=dict(cagr_p50=float(np.percentile(base[:, 0], 50)),
                             mdd_p50=float(np.percentile(base[:, 1], 50)),
                             calmar_p50=float(np.percentile(base[:, 2], 50))))
        for L in cand_frames:
            v = np.array(acc[(k, L)], float)
            row[L] = dict(cagr=b.describe_pair(v[:, 0], base[:, 0]),
                          mdd_mtm=b.describe_pair(v[:, 1], base[:, 1]),
                          calmar=b.describe_pair(v[:, 2], base[:, 2]),
                          cagr_p50=float(np.percentile(v[:, 0], 50)),
                          mdd_p50=float(np.percentile(v[:, 1], 50)),
                          calmar_p50=float(np.percentile(v[:, 2], 50)))
        out[k] = row
    return out


def exits_table(df):
    ex = df.groupby("why")["ret"].agg(["size", "mean"])
    return {k: dict(n=int(v["size"]), mean=float(v["mean"])) for k, v in ex.iterrows()}


def cmd_run():
    t0 = time.time()
    env = b.Env("research")
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    U = env.U
    ts, d0, d1 = c.base("research")
    # parity: tp +20 through the same path == the base frames
    chk0 = level_frame(ts, d0, dict(m.BASE, tp=R["tp_pct"]), 0.0)
    chk1 = level_frame(ts, d0, dict(m.BASE, tp=R["tp_pct"]), SLIP)
    worst = max(float(np.abs(chk0["ret"].to_numpy() - d0["ret"].to_numpy()).max()),
                float(np.abs(chk1["ret"].to_numpy() - d1["ret"].to_numpy()).max()))
    same_exit = bool((chk0["exit"].to_numpy() == d0["exit"].to_numpy()).all()
                     and (chk0["at_open"].to_numpy() == d0["at_open"].to_numpy()).all())
    assert worst < 1e-12 and same_exit, (worst, same_exit)
    par_tp = dict(max_abs_ret_diff=worst, same_exit_and_at_open=same_exit)
    b._say("tp +20 parity: %s" % par_tp)
    f0, fs, pth, rep = {}, {}, {}, {}
    for L in LEVELS:
        plan = dict(m.BASE, tp=L / 100.0)
        f0[L] = level_frame(ts, d0, plan, 0.0)
        fs[L] = level_frame(ts, d0, plan, SLIP)
        pth[L] = paths(U, ts, fs[L])
        rep[L] = b.report_variant(d0, f0[L], d1, fs[L])
        rep[L]["exits"] = exits_table(f0[L])
    bands = {w: book_band(env, ts, fs, pth, w, b.BAND_ITERS) for w in c.WINDOWS}
    # verdict per candidate level
    out_levels = {}
    for L in LEVELS:
        row = dict(level=L, gates_ok=rep[L]["gates_ok"], seven_ok=rep[L]["seven_ok"],
                   money_ok=rep[L]["money_ok"],
                   dmean_stress={w: rep[L]["windows"][w]["dmean_stress"] for w in c.WINDOWS},
                   dmean={w: rep[L]["windows"][w]["dmean"] for w in c.WINDOWS})
        if L in CANDIDATES:
            nb = {}
            for N in (L - 1, L + 1):
                for w in c.WINDOWS:
                    me = row["dmean_stress"][w]
                    if N == 20:
                        nb[(N, w)] = True            # base is neutral
                    else:
                        nv = rep[N]["windows"][w]["dmean_stress"]
                        nb[(N, w)] = bool(np.sign(nv) == np.sign(me))
            row["neighbours_same_sign"] = nb
            row["plateau_ok"] = all(nb.values())
            row["pass"] = bool(row["gates_ok"] and row["plateau_ok"])
        out_levels[L] = row
    verdict = {L: out_levels[L]["pass"] for L in CANDIDATES}
    out = dict(item="R8-4", built=time.strftime("%Y-%m-%d %H:%M"), iters=b.BAND_ITERS, seed=b.SEED,
               slip=SLIP, levels=list(LEVELS), parity=par, tp20_parity=par_tp,
               base=dict(exits=exits_table(d0),
                         REC=c.stats(d0[c.wmask(d0, "REC")]), OLD=c.stats(d0[c.wmask(d0, "OLD")]),
                         REC_stress=c.stats(d1[c.wmask(d1, "REC")]),
                         OLD_stress=c.stats(d1[c.wmask(d1, "OLD")])),
               report=rep, bands=bands, levels_verdict=out_levels, verdict=verdict,
               runtime_s=round(time.time() - t0, 1))
    b.write_json("R8-4.json", out)
    b._say("R8-4 verdict per level: %s" % verdict)
    for L in LEVELS:
        r = rep[L]
        for w in c.WINDOWS:
            x = r["windows"][w]
            b._say("  tp+%d %s win %.1f (base %.1f) mean %+.2f (base %+.2f) ci %+.2f..%+.2f gates %s money %s"
                   % (L, w, x["cand"]["win"], x["base"]["win"], x["cand"]["mean"], x["base"]["mean"],
                      x["diff_ci"][0], x["diff_ci"][1], x["gates"], x["money_gates"]))
        b._say("   -> %s" % out_levels[L])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
