"""
sandbox_r8_crash_etf.py -- round 8, R8-2 POST-HOC robustness (R.3.5).
ASCII only.

NOT pre-registered. Added after R8-2 had passed its registered gates, to
remove the one thing the registered gates cannot detect: the 9-name basket
was picked with hindsight. Same engine, same episodes, same windows, same
200 paired draws, same gates B1-B6 (sandbox_r8_crash.judge); only the sleeve
vehicle changes to a broad ETF (0050.TW primary, 006208.TW cross-check):
  entry   open of the same entry session as the basket sleeve
  exit    close of bar 40 (entry session = bar 1), no stop
  costs   ETF fee both sides + 0.1% tax on the sell; +0.1% adverse price per
          side at the stress line (sandbox_r8_crash.SLEEVE_SLIP)
  control random non-overlapping dates, same ETF
The module sandbox_r8_crash is reused unchanged: its sleeve_ratio reads the
module-level SLEEVE_TAX (patched here to the ETF tax) and the arrays held on
the SleeveSet (replaced here by the ETF arrays).

Also prints the unconditional forward-return reference (open of day d to
close of bar 40, every session 2020-01-02 .. 2026-07-10, gross) for 0050 and
for the basket next to the per-episode numbers.

Commands:
  python archive/research/sandbox_r8_crash_etf.py run   # R8-2-etf.json
Run with PYTHONDONTWRITEBYTECODE=1.
"""
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r8_book as b                            # noqa: E402
import sandbox_r8_crash as cr                          # noqa: E402
import sandbox_r8_etf as etfmod                        # noqa: E402

c = b.c
SLOTS = b.SLOTS3
ETF_TAX = b.ETF_TAX
VEHICLES = ("0050.TW", "006208.TW")
UNCOND_FIRST = "2020-01-02"
UNCOND_LAST = "2026-07-10"
TUNING_DATE = "2026-07-18"            # sandbox_crash_entry.py first committed 16:55, r1 <= -5% trigger added 17:32
PROMPTING = "2026-07-17"              # the episode that prompted the single-day trigger


def etf_sleeve_set(env, eps, ticker):
    o, cl = env.etf_arrays(ticker)
    i0 = env.sidx[cr.START_2020]
    assert np.isfinite(o[i0:]).all() and np.isfinite(cl[i0:]).all()
    o, cl = np.nan_to_num(o, nan=1.0), np.nan_to_num(cl, nan=1.0)    # before ETF history; never used
    S = cr.SleeveSet(env, eps)
    S.O, S.C = o.reshape(-1, 1), cl.reshape(-1, 1)
    return S


def score_vehicle(env, eps, ticker, iters):
    old_tax = cr.SLEEVE_TAX
    cr.SLEEVE_TAX = ETF_TAX
    try:
        S = etf_sleeve_set(env, eps, ticker)
        bands, n_eps, raw = {}, {}, {}
        for scope in c.WINDOWS:
            acc, in_span = cr.band_scope(env, S, scope, iters)
            bands[scope] = {k: cr.summarize_band(acc, scope, k, iters, len(in_span)) for k in SLOTS}
            n_eps[scope] = len(in_span)
            raw[scope] = [e["start_date"] for e in in_span]
        canon = {k: cr.canonical(env, S, k) for k in SLOTS}
        table = cr.episode_table(env, S, canon)
        res, verdict = cr.judge(bands, canon, n_eps)
    finally:
        cr.SLEEVE_TAX = old_tax
    return dict(ticker=ticker, bands=bands, canonical=canon, judge=res, verdict=verdict,
                episodes_by_window=raw, episode_table=table)


# ------------------------------------------------ unconditional reference
def _gross_basket(O, C, i_e, i_x):
    o = O[i_e]
    ok = np.isfinite(o) & (o > 0) & np.isfinite(C[i_e:i_x + 1]).all(axis=0)
    if not ok.any():
        return float("nan")
    return float((C[i_x][ok] / o[ok]).mean() - 1.0)


def reference(eps_all):
    tx = cr.load_taiex()
    dates = list(tx["date"])
    n = len(dates)
    O, C = cr.basket_frames(dates)
    series = {}
    for tk in VEHICLES:
        e = etfmod.load(tk)
        series[tk] = (e["open"].reindex(dates).to_numpy(float), e["close"].reindex(dates).to_numpy(float))
    names = {"basket": None, "0050.TW": None, "006208.TW": None}

    def fwd(name, i_e, i_x):
        if name == "basket":
            return _gross_basket(O, C, i_e, i_x)
        o, cl = series[name]
        return float(cl[i_x] / o[i_e] - 1.0)

    uncond = {}
    first = dates.index(UNCOND_FIRST)
    for name in names:
        v = []
        for d in range(first, n - cr.HOLD + 1):
            if dates[d] > UNCOND_LAST:
                break
            r = fwd(name, d, d + cr.HOLD - 1)
            if np.isfinite(r):
                v.append(r)
        v = np.array(v) * 100.0
        uncond[name] = dict(n=int(len(v)), mean=float(v.mean()), median=float(np.median(v)),
                            pct_positive=float((v > 0).mean() * 100.0))
    rows = []
    for e in eps_all:
        if e["entry"] is None:
            continue
        i_e = e["entry"]
        i_x = min(i_e + cr.HOLD - 1, n - 1)
        row = dict(trigger_date=e["start_date"], entry_date=e["entry_date"], bars=int(i_x - i_e + 1),
                   exit_date=dates[i_x], before_tuning=bool(e["start_date"] < PROMPTING),
                   prompted_tuning=bool(e["start_date"] == PROMPTING),
                   entry_after_tuning=bool(e["entry_date"] >= TUNING_DATE))
        for name in names:
            row[name] = 100.0 * fwd(name, i_e, i_x)
        rows.append(row)
    full = [r for r in rows if r["bars"] >= cr.HOLD]
    summ = {}
    for name in names:
        v = np.array([r[name] for r in full])
        pre = np.array([r[name] for r in full if r["before_tuning"]])
        post = np.array([r[name] for r in full if not r["before_tuning"]])
        summ[name] = dict(n_full=int(len(v)), mean=float(v.mean()), median=float(np.median(v)),
                          pre_n=int(len(pre)), pre_mean=float(pre.mean()) if len(pre) else None,
                          post_n=int(len(post)), post_mean=float(post.mean()) if len(post) else None,
                          wins=int((v > 0).sum()))
    return dict(uncond=uncond, episodes=rows, episode_summary=summ,
                uncond_window=[UNCOND_FIRST, UNCOND_LAST], calendar_last=dates[-1])


def benchmark(env):
    """Context only (no verdict): 0050 buy-and-hold and gated-0050-only over the
    ALL span of the stock book, with real costs and with no cost at all."""
    U = env.U
    A = b.p24.arrays(U.frame(0.0, "ALL").sort_values(["entry", "rank"]), U)
    span = (int(A["day_s"][0]), int(A["day_s"][-1]))
    T = b.empty_table(span)
    o, cl = env.etf_arrays("0050.TW")
    out = dict(span=[env.cal[span[0]], env.cal[span[1]]])
    gate_sw = int((env.gate[span[0] + 1:span[1] + 1] != env.gate[span[0]:span[1]]).sum())
    out["gate_switches"] = gate_sw
    out["years"] = float((span[1] - span[0] + 1) / 252.0)
    for lab, kw in (("stress", dict(slip=b.ETF_SLIP)), ("fee_tax_only", dict(slip=0.0)),
                    ("zero_cost", dict(slip=0.0, fee=0.0, tax=0.0))):
        g = b.run_daily(T, 3, env.ordinal, etf=b.Etf(o, cl, env.gate_prev, **kw))
        h = b.run_daily(T, 3, env.ordinal, etf=b.Etf(o, cl, np.ones(env.n, bool), **kw))
        out[lab] = dict(gated=dict(cagr=g["cagr"], mdd_mtm=g["mdd_mtm"]),
                        buy_hold=dict(cagr=h["cagr"], mdd_mtm=h["mdd_mtm"]))
    return out


def cmd_run():
    t0 = time.time()
    env = b.Env("research")
    tx = cr.load_taiex()
    eps_all = cr.find_episodes(list(tx["date"]), [float(x) for x in tx["close"]])
    eps = [e for e in eps_all if e["start_date"] <= cr.FROZEN_LAST]
    iters = b.BAND_ITERS
    out = dict(item="R8-2-etf", status="POST-HOC (not pre-registered)", built=time.strftime("%Y-%m-%d %H:%M"),
               iters=iters, seed=b.SEED, slip=cr.SLIP, sleeve_slip=cr.SLEEVE_SLIP, fee=b.FEE, etf_tax=ETF_TAX,
               funds=list(cr.FUNDS), vehicles={})
    for tk in VEHICLES:
        b._say("== vehicle %s" % tk)
        out["vehicles"][tk] = score_vehicle(env, eps, tk, iters)
        v = out["vehicles"][tk]
        b._say("%s verdict (same gates): %s" % (tk, v["verdict"]))
        for k in SLOTS:
            r = v["judge"][k]
            b._say("  slots %d flags %s" % (k, r["flags"]))
            for w in c.WINDOWS:
                x = r["windows"][w]
                b._say("    %s dCAGR %+.2f share %.0f%% dMDD %+.2f dCalmar %+.3f"
                       % (w, x["dcagr"], x["share"], x["dmdd"], x["dcalmar"]))
            b._say("    B4 %s B5 %s" % (r["B4"], r["B5"]))
    out["benchmark"] = benchmark(env)
    b._say("benchmark: %s" % out["benchmark"])
    out["reference"] = reference(eps_all)
    out["runtime_s"] = round(time.time() - t0, 1)
    b.write_json("R8-2-etf.json", out)
    ref = out["reference"]
    b._say("unconditional (%s..%s): %s" % (UNCOND_FIRST, UNCOND_LAST, ref["uncond"]))
    for r in ref["episodes"]:
        b._say(str(r))
    b._say(str(ref["episode_summary"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
