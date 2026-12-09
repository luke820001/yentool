"""
sandbox_r8_overlay.py -- round 8, R8-1: idle-capital ETF overlay. ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section R.0 (commit made before any
return statistic of this file existed). Definitions are frozen there; this
script only executes them.

Question: while the market gate is open and part of the equity sits in cash
(few slots filled), does parking that idle cash in an index ETF raise the
money result without a worse drawdown, AND does the gate's timing add
anything beyond plain index exposure?

Variants (strict-slot, one-position-per-name book of sandbox_r8_book):
  base    no ETF
  main    0050.TW, gate-timed (buy idle cash at the open after a gate-open
          close, sell all at the open after a gate-closed close)
  alt     006208.TW instead of 0050 (A6-i)
  park50  only half of freed cash is parked (A6-iii)
  c1      control: always on, gate ignored
  c3      control: gate series circularly shifted by a random offset >= 60
Slip: stock exits at SLIP (0.5%) + ETF 0.1% adverse per trade (stress line);
the slip-0 line has neither (A6-ii).

Commands:
  python archive/research/sandbox_r8_overlay.py run          # R8-1.json
  python archive/research/sandbox_r8_overlay.py postfreeze   # descriptive only
    (postfreeze needs ROUND4_CACHE pointing at the 2026-12-07 research cache)
Run with PYTHONDONTWRITEBYTECODE=1.
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r8_book as b                            # noqa: E402

c, p24 = b.c, b.p24
SLIP = c.SLIP
SLOTS = b.SLOTS3
VARS_STRESS = ("base", "main", "alt", "park50", "c1", "c3")
YEARS = tuple(str(y) for y in range(2020, 2027))
OFFSET_MIN = 60


def make_etfs(env, slip_on):
    """The ETF configurations of one slip line: dict name -> Etf (c3 is built
    per draw because its gate is shifted)."""
    sl = b.ETF_SLIP if slip_on else 0.0
    o50, c50 = env.etf_arrays("0050.TW")
    o62, c62 = env.etf_arrays("006208.TW")
    return dict(
        main=b.Etf(o50, c50, env.gate_prev, slip=sl),
        alt=b.Etf(o62, c62, env.gate_prev, slip=sl),
        park50=b.Etf(o50, c50, env.gate_prev, slip=sl, park=0.5),
        c1=b.Etf(o50, c50, np.ones(env.n, bool), slip=sl),
        _arr=(o50, c50, sl))


def check_etf_span(env, s0, s1):
    for tk in ("0050.TW", "006208.TW"):
        o, cl = env.etf_arrays(tk)
        seg_o, seg_c = o[s0 - 1:s1 + 1], cl[s0 - 1:s1 + 1]
        assert np.isfinite(seg_o).all() and np.isfinite(seg_c).all(), (
            "%s has missing bars inside the span" % tk)


def run_variant(env, T, k, name, etfs, offset=None):
    if name == "base":
        return b.run_daily(T, k, env.ordinal)
    if name == "c3":
        o, cl, sl = etfs["_arr"]
        gp = np.roll(env.gate_prev, -int(offset))
        return b.run_daily(T, k, env.ordinal, etf=b.Etf(o, cl, gp, slip=sl))
    return b.run_daily(T, k, env.ordinal, etf=etfs[name])


def _m(r):
    return (r["cagr"], r["mdd_mtm"], r["calmar"], r["final"])


def band_scope(env, scope, iters):
    """Per-draw metrics of every variant, slot count, slip line."""
    U = env.U
    acc = {}
    rng3 = np.random.default_rng(b.SEED + 101)
    etf_s = make_etfs(env, True)
    etf_0 = make_etfs(env, False)
    s0, s1 = p24.arrays(U.frame(0.0, scope).sort_values(["entry", "rank"]), U)["day_s"][[0, -1]]
    check_etf_span(env, int(s0), int(s1))
    t0 = time.time()
    for it, order in enumerate(b.shuffled_orders(env, scope, iters)):
        off = int(rng3.integers(OFFSET_MIN, env.n - OFFSET_MIN))
        T_s = b.trade_table(U, U.frame(SLIP, scope).loc[order])
        T_0 = b.trade_table(U, U.frame(0.0, scope).loc[order])
        for k in SLOTS:
            for name in VARS_STRESS:
                r = run_variant(env, T_s, k, name, etf_s, off)
                acc.setdefault((k, "s", name), []).append(_m(r))
            for name in ("base", "main"):
                r = run_variant(env, T_0, k, name, etf_0, off)
                acc.setdefault((k, "0", name), []).append(_m(r))
    b._say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    return {key: np.array(v, float) for key, v in acc.items()}


def context_runs(env, scope):
    """C2 and buy-and-hold on the scope's span (ETF alone), both slip lines."""
    U = env.U
    A = p24.arrays(U.frame(0.0, scope).sort_values(["entry", "rank"]), U)
    span = (int(A["day_s"][0]), int(A["day_s"][-1]))
    out = {}
    T = b.empty_table(span)
    for lab, slip_on in (("stress", True), ("slip0", False)):
        e = make_etfs(env, slip_on)
        g1 = b.run_daily(T, 3, env.ordinal, etf=e["main"])
        bh = b.run_daily(T, 3, env.ordinal, etf=e["c1"])
        out[lab] = dict(gated_etf_only={x: g1[x] for x in ("cagr", "mdd_mtm", "calmar", "final")},
                        etf_buy_hold={x: bh[x] for x in ("cagr", "mdd_mtm", "calmar", "final")})
    return out


def summarize_band(acc, scope, k, iters):
    """Gate numbers of one (scope, k): paired stats and per-variant bands."""
    g = lambda line, name: acc[(k, line, name)]
    base, main = g("s", "base"), g("s", "main")
    out = dict(scope=scope, slots=k, iters=iters)
    out["main"] = dict(cagr=b.describe_pair(main[:, 0], base[:, 0]),
                       mdd_mtm=b.describe_pair(main[:, 1], base[:, 1]),
                       calmar=b.describe_pair(main[:, 2], base[:, 2]))
    for name in ("alt", "park50", "c1", "c3"):
        v = g("s", name)
        out[name] = dict(cagr=b.describe_pair(v[:, 0], base[:, 0]),
                         mdd_mtm=b.describe_pair(v[:, 1], base[:, 1]),
                         calmar=b.describe_pair(v[:, 2], base[:, 2]))
    base0, main0 = g("0", "base"), g("0", "main")
    out["slip0"] = dict(cagr=b.describe_pair(main0[:, 0], base0[:, 0]),
                        mdd_mtm=b.describe_pair(main0[:, 1], base0[:, 1]),
                        calmar=b.describe_pair(main0[:, 2], base0[:, 2]))
    out["c3_calmar_p75"] = float(np.percentile(g("s", "c3")[:, 2], 75))
    out["c3_calmar_p50"] = float(np.percentile(g("s", "c3")[:, 2], 50))
    out["calmar_p50"] = {n: float(np.percentile(g("s", n)[:, 2], 50)) for n in VARS_STRESS}
    out["cagr_p50"] = {n: float(np.percentile(g("s", n)[:, 0], 50)) for n in VARS_STRESS}
    out["mdd_p50"] = {n: float(np.percentile(g("s", n)[:, 1], 50)) for n in VARS_STRESS}
    return out


def pass_AB(d, hi_cagr):
    """A1..A3 style tests on one describe_pair block set (main-like)."""
    return dict(
        dcagr=d["cagr"]["d"]["p50"], share=d["cagr"]["share_pos"],
        dmdd=d["mdd_mtm"]["d"]["p50"], dcalmar=d["calmar"]["d"]["p50"],
        a1=bool(d["cagr"]["d"]["p50"] >= hi_cagr and d["cagr"]["share_pos"] >= 90.0),
        a2=bool(d["mdd_mtm"]["d"]["p50"] >= -3.0),
        a3=bool(d["calmar"]["d"]["p50"] > 0.0))


def judge(bands, canon):
    """Verdict per slot count from the per-scope band summaries and the ALL
    canonical-path yearly table."""
    res = {}
    for k in SLOTS:
        rec, old = bands["REC"][k], bands["OLD"][k]
        row = dict(slots=k)
        row["A1_A3"] = {w: pass_AB(bd["main"], 1.0) for w, bd in (("REC", rec), ("OLD", old))}
        a1 = all(row["A1_A3"][w]["a1"] for w in ("REC", "OLD"))
        a2 = all(row["A1_A3"][w]["a2"] for w in ("REC", "OLD"))
        a3 = all(row["A1_A3"][w]["a3"] for w in ("REC", "OLD"))
        a4 = {}
        for w, bd in (("REC", rec), ("OLD", old)):
            cal = bd["calmar_p50"]
            a4[w] = dict(main=cal["main"], c1=cal["c1"], c3_p75=bd["c3_calmar_p75"],
                         c3_p50=bd["c3_calmar_p50"],
                         beats_c1=bool(cal["main"] > cal["c1"]),
                         beats_c3_p75=bool(cal["main"] >= bd["c3_calmar_p75"]))
        row["A4"] = a4
        a4ok = all(a4[w]["beats_c1"] and a4[w]["beats_c3_p75"] for w in ("REC", "OLD"))
        yb, ym = canon[k]["base"]["yearly"], canon[k]["main"]["yearly"]
        yrs = [y for y in YEARS if y in yb and y in ym]
        diffs = {y: ym[y] - yb[y] for y in yrs}
        n_ok = sum(1 for y in yrs if diffs[y] >= -1e-9)
        worst = min(diffs.values())
        row["A5"] = dict(years=len(yrs), n_ge_base=n_ok, worst_diff=worst, diffs=diffs,
                         ok=bool(n_ok >= 5 and worst >= -8.0))
        a6 = {}
        for name in ("alt", "park50"):
            a6[name] = {w: pass_AB({"cagr": bd[name]["cagr"], "mdd_mtm": bd[name]["mdd_mtm"],
                                    "calmar": bd[name]["calmar"]}, 1e-12)
                        for w, bd in (("REC", rec), ("OLD", old))}
        a6["slip0"] = {w: pass_AB(bd["slip0"], 1e-12) for w, bd in (("REC", rec), ("OLD", old))}
        row["A6"] = a6
        # A6 needs dCAGR p50 > 0 (the sign only, not A1's 1.0 pp and 90% share),
        # A2 and A3
        a6ok = all((v[w]["dcagr"] > 0 and v[w]["a2"] and v[w]["a3"])
                   for v in a6.values() for w in ("REC", "OLD"))
        row["flags"] = dict(A1=a1, A2=a2, A3=a3, A4=a4ok, A5=row["A5"]["ok"], A6=a6ok)
        f = row["flags"]
        row["pass_all"] = all(f.values())
        row["a123"] = bool(a1 and a2 and a3)
        res[k] = row
    allpass = all(res[k]["pass_all"] for k in SLOTS)
    a123 = all(res[k]["a123"] for k in SLOTS)
    a4_all = all(res[k]["flags"]["A4"] for k in SLOTS)
    if allpass:
        verdict = "PASS"
    elif a123 and not a4_all:
        verdict = "INFO: plain index exposure (A1-A3 hold, A4 fails)"
    else:
        verdict = "REJECTED"
    return res, verdict


def canonical(env, k, name, scope="ALL"):
    """ALL single canonical path (rank order) at the stress line."""
    U = env.U
    etfs = make_etfs(env, True)
    T = b.trade_table(U, U.frame(SLIP, scope).sort_values(["entry", "rank"]))
    r = run_variant(env, T, k, name, etfs, 0)
    return dict(final=r["final"], cagr=r["cagr"], mdd_mtm=r["mdd_mtm"], calmar=r["calmar"],
                yearly=b.yearly_mtm(env, r), taken=len(r["taken"]), skip_slot=r["skip_slot"],
                skip_name=r["skip_name"],
                etf_share_mean=float(np.mean(r["etf_val"] / np.maximum(r["eq"], 1e-12))))


def cmd_run():
    t0 = time.time()
    env = b.Env("research")
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    iters = b.BAND_ITERS
    bands, raw = {}, {}
    for scope in c.WINDOWS:
        acc = band_scope(env, scope, iters)
        raw[scope] = acc
        bands[scope] = {k: summarize_band(acc, scope, k, iters) for k in SLOTS}
    ctx = {w: context_runs(env, w) for w in c.WINDOWS + ("ALL",)}
    canon = {k: {n: canonical(env, k, n) for n in VARS_STRESS if n != "c3"} for k in SLOTS}
    # ALL canonical for c3 is not needed; c1 and park50 and alt kept for the table
    res, verdict = judge(bands, canon)
    # window facts
    facts = {}
    for scope in c.WINDOWS + ("ALL",):
        A = p24.arrays(env.U.frame(0.0, scope).sort_values(["entry", "rank"]), env.U)
        s0, s1 = int(A["day_s"][0]), int(A["day_s"][-1])
        gg = env.gate[s0:s1 + 1]
        facts[scope] = dict(first=env.cal[s0], last=env.cal[s1], sessions=int(s1 - s0 + 1),
                            gate_open_share=100.0 * float(gg.mean()),
                            gate_switches=int((gg[1:] != gg[:-1]).sum()),
                            offered=len(A["entry"]))
    out = dict(item="R8-1", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=b.SEED,
               slip=SLIP, etf_slip=b.ETF_SLIP, etf_tax=b.ETF_TAX, fee=b.FEE,
               parity=par, facts=facts, bands=bands, context=ctx, canonical=canon,
               judge=res, verdict=verdict, runtime_s=round(time.time() - t0, 1))
    b.write_json("R8-1.json", out)
    _print(out)


def _print(out):
    b._say("R8-1 verdict: %s" % out["verdict"])
    for k in SLOTS:
        r = out["judge"][k]
        b._say("slots %d flags %s pass_all %s" % (k, r["flags"], r["pass_all"]))
        for w in ("REC", "OLD"):
            x = r["A1_A3"][w]
            b._say("  %s dCAGR %+.2f (share %.0f%%) dMDD %+.2f dCalmar %+.3f | A4 main %.3f c1 %.3f c3p75 %.3f"
                   % (w, x["dcagr"], x["share"], x["dmdd"], x["dcalmar"], r["A4"][w]["main"],
                      r["A4"][w]["c1"], r["A4"][w]["c3_p75"]))
        b._say("  A5 %s" % {y: round(v, 1) for y, v in r["A5"]["diffs"].items()})


def cmd_diag():
    """POST-HOC diagnostic (not pre-registered, run after the verdict): is the
    overlay's loss a cost effect? Same gate-timed 0050 overlay on the slip-0
    stock book with (a) no ETF cost at all, (b) fee + tax only (the slip-0
    line of the registration). Also the ETF turnover per year."""
    env = b.Env("research")
    U = env.U
    o50, c50 = env.etf_arrays("0050.TW")
    cfgs = dict(
        zero=b.Etf(o50, c50, env.gate_prev, slip=0.0, fee=0.0, tax=0.0),
        fee_tax=b.Etf(o50, c50, env.gate_prev, slip=0.0),
        stress=b.Etf(o50, c50, env.gate_prev, slip=b.ETF_SLIP))
    out = dict(iters=b.BAND_ITERS, note="post-hoc diagnostic, not part of R.0")
    for scope in c.WINDOWS:
        acc = {}
        for order in b.shuffled_orders(env, scope, b.BAND_ITERS):
            T0 = b.trade_table(U, U.frame(0.0, scope).loc[order])
            for k in SLOTS:
                rb = b.run_daily(T0, k, env.ordinal)
                acc.setdefault((k, "base"), []).append((rb["cagr"], rb["mdd_mtm"], 0.0))
                for name, e in cfgs.items():
                    r = b.run_daily(T0, k, env.ordinal, etf=e)
                    turn = (r["etf_bought"] + r["etf_sold"]) / max(float(np.mean(r["eq"])), 1e-12) / r["yrs"]
                    acc.setdefault((k, name), []).append((r["cagr"], r["mdd_mtm"], turn))
        for k in SLOTS:
            base = np.array(acc[(k, "base")], float)
            row = {}
            for name in cfgs:
                v = np.array(acc[(k, name)], float)
                row[name] = dict(dcagr_p50=float(np.percentile(v[:, 0] - base[:, 0], 50)),
                                 dmdd_p50=float(np.percentile(v[:, 1] - base[:, 1], 50)),
                                 turnover_per_year_p50=float(np.percentile(v[:, 2], 50)))
            out.setdefault(scope, {})[k] = row
    b.write_json("R8-1-diag.json", out)
    b._say(str(out))


def cmd_postfreeze():
    """Descriptive: window 2026-09-10..2026-12-07 with the 2026-12-07 cache."""
    cache = os.environ.get("ROUND4_CACHE", "")
    assert "2026-12-07" in cache.replace("\\", "/"), "set ROUND4_CACHE to the 2026-12-07 cache"
    env = b.Env("research")
    U = env.U
    first, last = "2026-09-10", "2026-12-07"
    s0, s1 = env.sidx[first], env.sidx[last]
    check_etf_span(env, s0, s1)
    df = U.frame(SLIP, "ALL")
    df = df[df["entry"] >= first].sort_values(["entry", "rank"])
    T = b.trade_table(U, df)
    assert (T["xs"] <= s1).all()
    etfs = make_etfs(env, True)
    gg = env.gate[s0:s1 + 1]
    res = dict(window=[first, last], sessions=int(s1 - s0 + 1), gate_closed=int((~gg).sum()),
               trades_in_window=int(len(df)), n_all=int(len(U.frame(SLIP, "ALL"))), slots={})
    tx = pd.read_csv(os.path.join(c.ROOT, "data", "research_taiex.csv"), dtype={"date": str})
    tx = tx.set_index("date")["close"]
    res["taiex_return_pct"] = 100.0 * float(tx[last] / tx[env.cal[s0 - 1]] - 1.0)
    for k in SLOTS:
        row = {}
        for name in ("base", "main", "c1"):
            r = b.run_daily(T, k, env.ordinal, etf=None if name == "base" else etfs[name],
                            span=(s0, s1))
            row[name] = dict(final=r["final"], ret_pct=100.0 * (r["final"] - 1.0),
                             mdd_mtm=r["mdd_mtm"], taken=len(r["taken"]))
        res["slots"][k] = row
    b.write_json("R8-1-postfreeze.json", res)
    b._say(str(res))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    elif cmd == "postfreeze":
        cmd_postfreeze()
    elif cmd == "diag":
        cmd_diag()
    else:
        raise SystemExit("usage: run | postfreeze | diag")
