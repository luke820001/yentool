"""
sandbox_r10_book.py -- round 10 (section T of docs/BACKTEST_LOG.md): the
combined book. The scanner's 556-trade strict-slot book (3 / 5 / 8 slots, REC
and OLD ledger periods, 200 same-day shuffles, stress line) with the monthly
revenue sleeve funded from idle cash exactly as round 8's crash sleeve was
(sandbox_r8_book.Sleeve), and the same slot filled with 0050 instead (T8).
ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section T.0; definitions frozen there.

How a month of the sleeve enters the book. The stand-alone simulation
(sandbox_r10_rev.simulate) gives, for month k, the equity curve of a unit
invested at the rebalance open (costs of that rebalance included) and the
pre-trade equity at the next rebalance open. The book receives one Sleeve per
month with ratio[j] = curve[j] / P[k] and a last element P[k+1] / P[k]; when
the next month is cash (gate closed, or nothing qualifies) the last element
also carries that month's liquidation cost (its stand-alone return). Notional
= min(0.30 x equity, idle cash) at each rebalance open; a stock entry that the
remaining cash cannot pay is skipped while a sleeve is open (engine rule).
Re-sizing from month to month costs nothing (the same for the 0050 sleeve).

Commands (run with PYTHONDONTWRITEBYTECODE=1):
  python archive/research/sandbox_r10_book.py base   # R10-base.json (556 trades, parity, round-9 cells)
  python archive/research/sandbox_r10_book.py run    # R10-book.json (T7, T8)
"""
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r9_common as k9                          # noqa: E402
import sandbox_r10_rev as rv                            # noqa: E402

b = k9.b
c, p24 = b.c, b.p24
SLIPS = c.SLIP
SLOTS = b.SLOTS3
FUND = 0.30
MDD_TOL = -2.0
BAND_ITERS = int(os.environ.get("R10_BAND_ITERS", "200"))


def say(*a):
    print(*a)
    sys.stdout.flush()


# ============================================================= baseline
def cmd_base():
    """T.1: reproduce 556 @ 70.81 / 69.52 and the round-8/9 baseline book
    cells (R.1 / S.1) before anything else; stop if they differ."""
    import sandbox_r9_fill as fill
    t0 = time.time()
    env = k9.frozen_env()
    par = b.cmd_parity(env)
    ts, d0, d1 = c.base("research")
    rec, old = c.stats(d0[c.wmask(d0, "REC")]), c.stats(d0[c.wmask(d0, "OLD")])
    assert len(d0) == 556 and abs(rec["win"] - 70.81) < 0.005 and abs(old["win"] - 69.52) < 0.005, (rec, old)
    U = env.U
    base_s = U.frames[SLIPS]
    book, bad = {}, []
    for scope in c.WINDOWS:
        wm = (base_s["window"] == scope).to_numpy()
        acc = {k: [] for k in SLOTS}
        for order in b.shuffled_orders(env, scope, BAND_ITERS):
            T = b.trade_table(U, base_s[wm].loc[order])
            for k in SLOTS:
                r = b.run_daily(T, k, env.ordinal)
                acc[k].append((r["cagr"], r["mdd_mtm"]))
        for k in SLOTS:
            a = np.array(acc[k])
            got = tuple(float(x) for x in np.percentile(a[:, 0], [10, 50, 90])) + (float(np.percentile(a[:, 1], 50)),)
            book["%s_%d" % (scope, k)] = dict(cagr=list(got[:3]), mdd_p50=got[3])
            exp = fill.R1_EXPECTED[(scope, k)]
            if any(abs(round(x, 1) - y) > 1e-9 for x, y in zip(got, exp)) and BAND_ITERS == 200:
                bad.append((scope, k, got, exp))
    out = dict(item="T.1", trades=len(d0), REC=rec, OLD=old, parity=par, book=book,
               mismatches=bad, runtime_s=round(time.time() - t0, 1))
    rv.write_json("R10-base.json", out)
    say("baseline: %d trades REC n=%d %.2f%% %+.2f | OLD n=%d %.2f%% %+.2f; mismatches vs R.1/S.1: %d"
        % (len(d0), rec["n"], rec["win"], rec["mean"], old["n"], old["win"], old["mean"], len(bad)))
    if bad:
        raise SystemExit("baseline does not reproduce R.1/S.1: %r" % (bad,))


# ============================================================== sleeves
def month_ratio(run, k):
    """Unit path of month k of a stand-alone run: ratio over the sessions
    rebs[k] .. rebs[k+1]-1 (len = rebs[k+1] - rebs[k])."""
    rebs, P, eq = run["rebs"], run["P"], run["eq"]
    s_e, s_x = rebs[k], rebs[k + 1] - 1
    path = eq[s_e:s_x + 1] / P[k]
    last = P[k + 1] / P[k]
    if k + 1 < len(run["ret"]) and run["n_hold"][k + 1] == 0:
        last *= 1.0 + run["ret"][k + 1]          # liquidation cost of the cash month
    path = path.copy()
    path[-1] = last
    return s_e, s_x, path


def revenue_sleeves(run, f=FUND):
    """One b.Sleeve per month in which the stand-alone sleeve holds names."""
    out = []
    for k in range(len(run["ret"])):
        if run["n_hold"][k] == 0:
            continue
        s_e, s_x, path = month_ratio(run, k)
        out.append(b.Sleeve(s_e, s_x, f, path, tag=run["yms"][k]))
    return out


def etf_sleeves(st, rebs, on, f=FUND, slip=rv.ETF_SLIP):
    """0050 in the same slot: months where `on[k]`, one open-to-open path per
    month, buy cost on the first month of a run of on-months, sell cost on
    the last; nothing between consecutive months."""
    eo, ec = st.eo, st.ec
    buy_f = (1.0 + slip) * (1.0 + rv.FEE)
    sell_f = (1.0 - slip) * (1.0 - rv.FEE - rv.ETF_TAX)
    out = []
    K = len(rebs) - 1
    for k in range(K):
        if not on[k]:
            continue
        s_e, s_x = rebs[k], rebs[k + 1] - 1
        path = ec[s_e:s_x + 1] / eo[s_e]
        path = path.copy()
        path[-1] = eo[rebs[k + 1]] / eo[s_e]
        first = (k == 0) or (not on[k - 1])
        last = (k == K - 1) or (not on[k + 1])
        if first:
            path = path / buy_f
        if last:
            path[-1] = path[-1] * sell_f
        out.append(b.Sleeve(s_e, s_x, f, path, tag=str(k)))
    return out


def variant_sleeves(st, gated):
    """(revenue sleeves, 0050 sleeves) of a variant on the stress line."""
    run = st.run_variant(gated)
    rev_sl = revenue_sleeves(run)
    k0 = run["k0"]
    K = len(run["ret"])
    on = [(bool(st.gate_open[k0 + j]) if gated else True) for j in range(K)]
    etf_sl = etf_sleeves(st, run["rebs"], on)
    return rev_sl, etf_sl, run


# ================================================================ bands
def scope_span(env, scope):
    A = p24.arrays(env.U.frame(0.0, scope).sort_values(["entry", "rank"]), env.U)
    return int(A["day_s"][0]), int(A["day_s"][-1])


def _m(r):
    return (r["cagr"], r["mdd_mtm"], r["calmar"], r["final"], r["skip_fund"])


def band_scope(env, sets, scope, iters):
    """sets: {name: sleeves}. Returns acc[(k, name)] arrays over the shuffles
    (name 'base' = no sleeve)."""
    U = env.U
    span = scope_span(env, scope)
    acc = {}
    t0 = time.time()
    for order in b.shuffled_orders(env, scope, iters):
        T = b.trade_table(U, U.frame(SLIPS, scope).loc[order])
        for k in SLOTS:
            acc.setdefault((k, "base"), []).append(_m(b.run_daily(T, k, env.ordinal, span=span)))
            for name, sl in sets.items():
                acc.setdefault((k, name), []).append(
                    _m(b.run_daily(T, k, env.ordinal, span=span, sleeves=sl)))
    say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    return {key: np.array(v, float) for key, v in acc.items()}, span


def single_path(env, sets, scope):
    U = env.U
    span = scope_span(env, scope)
    T = b.trade_table(U, U.frame(SLIPS, scope).sort_values(["entry", "rank"]))
    out = {}
    for k in SLOTS:
        base = b.run_daily(T, k, env.ordinal, span=span)
        row = dict(base=dict(cagr=base["cagr"], mdd=base["mdd_mtm"], final=base["final"]))
        for name, sl in sets.items():
            r = b.run_daily(T, k, env.ordinal, span=span, sleeves=sl)
            row[name] = dict(cagr=r["cagr"], mdd=r["mdd_mtm"], final=r["final"], skip_fund=r["skip_fund"],
                             sleeves_funded=len([s for s in r["sleeves"] if s["notional"] > 1e-12]),
                             pct_equity_mean=float(np.mean([s["pct_equity"] for s in r["sleeves"]])) if r["sleeves"] else 0.0)
        out[k] = row
    return out, span


def summarize(acc, k, names):
    base = acc[(k, "base")]
    out = dict(base_cagr_p50=float(np.percentile(base[:, 0], 50)),
               base_mdd_p50=float(np.percentile(base[:, 1], 50)))
    for name in names:
        v = acc[(k, name)]
        d = b.describe_pair(v[:, 0], base[:, 0])
        dm = b.describe_pair(v[:, 1], base[:, 1])
        out[name] = dict(cagr_p50=float(np.percentile(v[:, 0], 50)), mdd_p50=float(np.percentile(v[:, 1], 50)),
                         dcagr=d["d"], dcagr_share_pos=d["share_pos"], dmdd=dm["d"],
                         skip_fund_p50=float(np.percentile(v[:, 4], 50)))
    return out


def judge(res, variants):
    """T7 and T8 per variant. res[scope][k] = summarize(...)."""
    out = {}
    for var in variants:
        rows = {}
        t7_all, t8_all = True, True
        for k in SLOTS:
            for w in c.WINDOWS:
                s = res[w][k]
                rev_name, etf_name = var + "_rev", var + "_etf"
                d_rev = s[rev_name]["dcagr"]["p50"]
                d_etf = s[etf_name]["dcagr"]["p50"]
                dm = s[rev_name]["dmdd"]["p50"]
                t7 = bool(d_rev > 0 and dm >= MDD_TOL)
                t8 = bool(d_rev > d_etf)
                rows["%s_%d" % (w, k)] = dict(dcagr_rev=d_rev, dcagr_etf=d_etf, dmdd_rev=dm,
                                              share_pos=s[rev_name]["dcagr_share_pos"], T7=t7, T8=t8)
                t7_all = t7_all and t7
                t8_all = t8_all and t8
        out[var] = dict(cells=rows, T7=t7_all, T8=t8_all)
    return out


# ================================================================ command
def cmd_run():
    t0 = time.time()
    env = k9.frozen_env()
    assert list(env.cal) == rv.trade_calendar_from_db(), "calendar differs from the research calendar"
    st = rv.build_study()
    assert list(st.mkt.cal) == list(env.cal)
    # the scanner's own gate as r4_common builds it must equal the one used here
    ro = np.array([bool(x) for x in env.gate])
    chk = int((ro[st.rebs_all[0] - 1:] != st.risk[st.rebs_all[0] - 1:]).sum())
    say("gate check vs r4_common.risk_on from the first rebalance on: %d differing sessions "
        "(the undefined stretch before the 60th TAIEX row is False there)" % chk)
    sets, runs = {}, {}
    for var, gated in (("M1", False), ("M2", True)):
        rev_sl, etf_sl, run = variant_sleeves(st, gated)
        sets[var + "_rev"], sets[var + "_etf"] = rev_sl, etf_sl
        runs[var] = run
        say("%s: %d revenue sleeve-months, %d 0050 sleeve-months, first %s last %s"
            % (var, len(rev_sl), len(etf_sl), run["yms"][0], run["yms"][-1]))
    names = list(sets)
    res, spans, canon = {}, {}, {}
    for scope in c.WINDOWS:
        acc, span = band_scope(env, sets, scope, BAND_ITERS)
        res[scope] = {k: summarize(acc, k, names) for k in SLOTS}
        spans[scope] = [env.cal[span[0]], env.cal[span[1]]]
    for scope in ("ALL",) + tuple(c.WINDOWS):
        canon[scope], sp = single_path(env, sets, scope)
        spans.setdefault(scope, [env.cal[sp[0]], env.cal[sp[1]]])
    verdict = judge(res, ("M1", "M2"))
    out = dict(item="T-book", built=time.strftime("%Y-%m-%d %H:%M"), iters=BAND_ITERS, fund=FUND,
               spans=spans, sleeve_months={n: len(v) for n, v in sets.items()},
               bands=res, single_path=canon, judge=verdict, runtime_s=round(time.time() - t0, 1))
    rv.write_json("R10-book.json", out)
    for var in ("M1", "M2"):
        say("%s: T7 %s T8 %s" % (var, verdict[var]["T7"], verdict[var]["T8"]))
        for key, row in verdict[var]["cells"].items():
            say("  %s dCAGR rev %+.2f etf %+.2f dMDD %+.2f share %.0f%% T7 %s T8 %s"
                % (key, row["dcagr_rev"], row["dcagr_etf"], row["dmdd_rev"], row["share_pos"],
                   row["T7"], row["T8"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "base":
        cmd_base()
    elif cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: base | run")
