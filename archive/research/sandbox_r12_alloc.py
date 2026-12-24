"""
sandbox_r12_alloc.py -- round 12 (section V of docs/BACKTEST_LOG.md): the static
0050 allocation table. ASCII only.

Measurement only. A share s of the starting capital sits in 0050 (adjusted
prices, bought at the first session's open), 1 - s in the scanner's strict-slot
book (sandbox_r8_book.run_daily, the round 8/9 baseline book). The two parts are
put back to s / 1 - s at the open of the first session of every calendar year
(and a "never rebalanced" line is kept).

Conventions (frozen in BACKTEST_LOG V.0):
  * 0050 position value = units * price * (1 - fee - tax)  (liquidation value,
    the round 8 ETF convention); buy = units = money / (open * (1 + fee)).
  * the scanner book is a scalable object: B(t) = scale * eq[t], eq = the
    book's own mark-to-market equity path run from 1.0. A rebalance changes
    `scale` only (all cash and positions scaled together; the book has no
    minimum-fee floor, so sizes scale with it).
  * rebalance at the open of session r: A = units * open[r] * etf_sell (0050
    marked at that open), B = scale * eq[r-1] (book at the previous close).
    The side above its target gives up M = excess over target (marked value,
    its own sale cost is already in the mark); the side below its target gains
    M * (1 - its liquidation cost rate) / (1 + fee). Nothing else is charged.
  * metrics are taken on the combined close-to-close curve: CAGR (calendar
    days / 365.25), MDD of the daily curve (round 8 `_dd`, first close is the
    first peak), Calmar, worst/best calendar-year return (first year from 1.0 at
    the first open, last year to the end; partial years count), longest
    underwater run (sessions with close < running max).

Commands (run each period in its own process; frozen_env patches a memo):
  python -X utf8 archive/research/sandbox_r12_alloc.py repro
  python -X utf8 archive/research/sandbox_r12_alloc.py run p1
  python -X utf8 archive/research/sandbox_r12_alloc.py run p2
  python -X utf8 archive/research/sandbox_r12_alloc.py hand      # re-derive cells
Run with PYTHONDONTWRITEBYTECODE=1.
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FEE = 0.001425
ETF_TAX = 0.001
STOCK_TAX = 0.003
SHARES = (0.0, 0.25, 0.5, 0.75, 1.0)
SLOTS = (3, 5, 8)
MODES = ("yearly", "never")
SEG_FROM = "2026-09-01"
ITERS = int(os.environ.get("R12_BAND_ITERS", "200"))
OUT_DIR = os.environ.get("R12_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round12", "results")


def _say(*a):
    print(*a)
    sys.stdout.flush()


# ============================================================ pure functions
def dd_pct(x):
    """Maximum drawdown in percent (negative), first element is the first peak."""
    x = np.asarray(x, float)
    return 100.0 * float((x / np.maximum.accumulate(x) - 1.0).min())


def longest_underwater(x):
    """Longest run of consecutive sessions with x below its running maximum."""
    x = np.asarray(x, float)
    under = x < np.maximum.accumulate(x)
    best = cur = 0
    for u in under:
        cur = cur + 1 if u else 0
        if cur > best:
            best = cur
    return int(best)


def year_returns(x, years):
    """{year: return %} of curve x (closes) with `years` the calendar year of
    each close; the first year is measured from 1.0 (the start capital)."""
    x = np.asarray(x, float)
    out = {}
    prev = 1.0
    n = len(x)
    for k in range(n):
        if k == n - 1 or years[k + 1] != years[k]:
            out[str(years[k])] = 100.0 * (x[k] / prev - 1.0)
            prev = x[k]
    return out


def rebalance_indices(years):
    """Indices k > 0 whose calendar year differs from session k-1."""
    return [k for k in range(1, len(years)) if years[k] != years[k - 1]]


def combine(eq, o, cl, share, rebalance_at=(), fee=FEE, etf_tax=ETF_TAX,
            stock_tax=STOCK_TAX, events=None):
    """Combined mark-to-market curve of `share` in 0050 and 1 - share in the
    book whose own curve is eq (closes of sessions 0..L-1, start capital 1.0).
    o, cl: 0050 adjusted open / close of the same sessions. rebalance_at:
    session indices (> 0) whose OPEN rebalances back to share. events: list to
    append one dict per executed rebalance trade."""
    eq = np.asarray(eq, float)
    L = len(eq)
    etf_sell = 1.0 - fee - etf_tax
    stk_sell = 1.0 - fee - stock_tax
    buy = 1.0 + fee
    units = share / (o[0] * buy)
    scale = 1.0 - share
    bounds = [0] + [int(k) for k in rebalance_at if 0 < k < L] + [L]
    out = np.empty(L)
    for j in range(len(bounds) - 1):
        a, b = bounds[j], bounds[j + 1]
        if a > 0:
            A = units * o[a] * etf_sell
            B = scale * eq[a - 1]
            target_a = share * (A + B)
            if A > target_a:
                m = A - target_a                       # 0050 is the seller
                units -= m / (o[a] * etf_sell)
                B_new = B + m * stk_sell / buy
                scale = B_new / eq[a - 1]
                kind = "sell_etf"
            elif A < target_a:
                m = B - (1.0 - share) * (A + B)        # the book is the seller
                units += m / (buy * o[a])
                B_new = B - m
                scale = B_new / eq[a - 1]
                kind = "buy_etf"
            else:
                m, kind, B_new = 0.0, None, B
            if events is not None and kind is not None:
                events.append(dict(k=a, kind=kind, moved=m, A_before=A, B_before=B,
                                   A_after=units * o[a] * etf_sell, B_after=B_new))
        out[a:b] = units * cl[a:b] * etf_sell + scale * eq[a:b]
    return out


def buy_hold(o, cl, fee=FEE, etf_tax=ETF_TAX):
    """Plain 0050 buy-and-hold curve (liquidation value), written separately
    from combine() so the tests can compare the two."""
    units = 1.0 / (o[0] * (1.0 + fee))
    return units * np.asarray(cl, float) * (1.0 - fee - etf_tax)


def metrics(curve, years, ordinal_first, ordinal_last, seg_k0=None):
    """The V12-1 per-cell outputs of one combined curve."""
    curve = np.asarray(curve, float)
    final = float(curve[-1])
    yrs = (ordinal_last - ordinal_first) / 365.25
    cagr = 100.0 * (final ** (1.0 / yrs) - 1.0) if final > 0 else -100.0
    mdd = dd_pct(curve)
    yr = year_returns(curve, years)
    out = dict(final=final, cagr=cagr, mdd=mdd, calmar=cagr / abs(mdd) if mdd else np.nan,
               worst_year=min(yr.values()), best_year=max(yr.values()),
               underwater=longest_underwater(curve))
    if seg_k0 is not None:
        base = curve[seg_k0]
        out["seg_ret"] = 100.0 * (curve[-1] / base - 1.0)
        out["seg_mdd"] = dd_pct(curve[seg_k0:])
    return out


METRIC_KEYS = ("cagr", "mdd", "calmar", "worst_year", "best_year", "underwater", "final")
SEG_KEYS = ("seg_ret", "seg_mdd")


# ============================================================== environment
def make_env(period):
    import sandbox_r8_book as b
    if period == "p1":
        import sandbox_r9_common as r9
        return r9.frozen_env()
    if period == "p2":
        return b.Env("research")
    raise ValueError(period)


def etf_window(env, s0, s1, ticker="0050.TW"):
    o, cl = env.etf_arrays(ticker)
    o, cl = o[s0:s1 + 1], cl[s0:s1 + 1]
    if not (np.isfinite(o).all() and np.isfinite(cl).all()):
        raise RuntimeError("0050 has missing bars inside %d..%d" % (s0, s1))
    return o, cl


def data_end_dates(env):
    import sandbox_r8_etf as etfmod
    e = etfmod.load("0050.TW")
    return dict(calendar_last=env.cal[-1], etf_last=str(e.index[-1]),
                etf_first=str(e.index[0]))


# ============================================================== the driver
def scope_table(env, scope, slip, order):
    """The trade table of one frame order (slip: False = 0, True = SLIP stress)."""
    import sandbox_r8_book as b
    sl = b.c.SLIP if slip else 0.0
    return b.trade_table(env.U, env.U.frame(sl, scope).loc[order])


def band_cells(env, scope, iters, span_end=None, seg_from=None, keep_eq=False):
    """For every shuffle x slot count x slip line: the book curve, then every
    share x rebalance mode. Returns {(k, slip, share, mode): array(iters x
    n_metrics)} plus bookkeeping."""
    import sandbox_r8_book as b
    U = env.U
    base0 = U.frame(0.0, scope).sort_values(["entry", "rank"])
    from sandbox_r4_p24 import arrays
    A = arrays(base0, U)
    s0 = int(A["day_s"][0])
    s1 = int(A["day_s"][-1])
    if span_end is not None:
        s1 = max(s1, int(span_end))
    span = (s0, s1)
    o, cl = etf_window(env, s0, s1)
    dates = [env.cal[s] for s in range(s0, s1 + 1)]
    years = [int(d[:4]) for d in dates]
    rb = rebalance_indices(years)
    seg_k0 = None
    if seg_from is not None:
        before = [k for k, d in enumerate(dates) if d < seg_from]
        seg_k0 = before[-1]
    o0, o1 = env.ordinal[s0], env.ordinal[s1]
    keys = list(METRIC_KEYS) + (list(SEG_KEYS) if seg_k0 is not None else [])
    acc = {}
    ident = 0.0
    t0 = time.time()
    for it, order in enumerate(b.shuffled_orders(env, scope, iters)):
        for slip in (False, True):
            T = scope_table(env, scope, slip, order)
            for k in SLOTS:
                r = b.run_daily(T, k, env.ordinal, span=span)
                eq = r["eq"]
                for share in SHARES:
                    for mode in MODES:
                        cur = combine(eq, o, cl, share, rb if mode == "yearly" else ())
                        if share == 0.0:
                            ident = max(ident, float(np.abs(cur - eq).max()))
                        m = metrics(cur, years, o0, o1, seg_k0)
                        acc.setdefault((k, int(slip), share, mode), []).append(
                            [m[x] for x in keys])
    _say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    out = {key: np.array(v, float) for key, v in acc.items()}
    meta = dict(scope=scope, s0=s0, s1=s1, first=dates[0], last=dates[-1], sessions=len(dates),
                ordinal_years=(o1 - o0) / 365.25, rebalance_dates=[dates[k] for k in rb],
                max_abs_diff_share0_vs_book=ident, keys=keys,
                seg_base=dates[seg_k0] if seg_k0 is not None else None)
    return out, meta


def pct3(a):
    q = np.percentile(np.asarray(a, float), [10, 50, 90])
    return dict(p10=float(q[0]), p50=float(q[1]), p90=float(q[2]))


def summarize(acc, meta):
    """Per-cell p10/p50/p90 of every metric, and the marginal (paired) change of
    each +25 points of 0050."""
    keys = meta["keys"]
    cells, marg = {}, {}
    for (k, slip, share, mode), arr in acc.items():
        cells["%d|%d|%d|%s" % (k, slip, round(share * 100), mode)] = {
            key: pct3(arr[:, i]) for i, key in enumerate(keys)}
    for k in SLOTS:
        for slip in (0, 1):
            for mode in MODES:
                for lo, hi in zip(SHARES[:-1], SHARES[1:]):
                    a, b2 = acc[(k, slip, lo, mode)], acc[(k, slip, hi, mode)]
                    ent = {}
                    for name in ("cagr", "mdd", "calmar"):
                        i = keys.index(name)
                        ent[name] = pct3(b2[:, i] - a[:, i])
                    marg["%d|%d|%d-%d|%s" % (k, slip, round(lo * 100), round(hi * 100), mode)] = ent
    return dict(cells=cells, marginal=marg)


def write_json(name, obj):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)

    def conv(x):
        if isinstance(x, dict):
            return {str(k): conv(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [conv(v) for v in x]
        if isinstance(x, (np.floating, np.integer)):
            return x.item()
        if isinstance(x, np.ndarray):
            return x.tolist()
        return x
    with open(path, "w", encoding="utf-8") as f:
        json.dump(conv(obj), f, indent=1)
    _say("wrote %s" % path)
    return path


# ============================================================== commands
S1_STRESS_P50 = {   # S.1 table, CAGR % p50, stress line
    (3, "REC"): 9.5, (3, "OLD"): 33.4, (5, "REC"): 17.5, (5, "OLD"): 20.2,
    (8, "REC"): 27.1, (8, "OLD"): 14.7}


def cmd_repro(iters=ITERS):
    """Reproduce 556 @ 70.81 / 69.52 and the S.1 baseline book cells."""
    env = make_env("p1")
    import sandbox_r8_book as b
    c = b.c
    U = env.U
    d0 = U.frames[0.0]
    res = dict(n=len(d0))
    for w in c.WINDOWS:
        st = c.stats(d0[c.wmask(d0, w)])
        res["trades_" + w] = dict(n=st["n"], win=round(st["win"], 2), mean=round(st["mean"], 2))
    _say("trades:", res["trades_REC"], res["trades_OLD"])
    assert res["n"] == 556
    assert (res["trades_REC"]["win"], res["trades_OLD"]["win"]) == (70.81, 69.52)
    cells = {}
    for scope in c.WINDOWS:
        base0 = U.frame(0.0, scope)
        for k in SLOTS:
            vals = []
            for order in b.shuffled_orders(env, scope, iters):
                T = b.trade_table(U, U.frame(c.SLIP, scope).loc[order])
                r = b.run_daily(T, k, env.ordinal)
                vals.append((r["cagr"], r["mdd_mtm"]))
            v = np.array(vals)
            p50 = float(np.percentile(v[:, 0], 50))
            cells["%d|%s" % (k, scope)] = dict(cagr_p50=p50, mdd_p50=float(np.percentile(v[:, 1], 50)),
                                               s1_table=S1_STRESS_P50[(k, scope)],
                                               match=round(p50, 1) == S1_STRESS_P50[(k, scope)])
            _say("  slots %d %s stress CAGR p50 %.2f (S.1 %.1f) %s" % (
                k, scope, p50, S1_STRESS_P50[(k, scope)], cells["%d|%s" % (k, scope)]["match"]))
    res["base_book_stress"] = cells
    res["all_match"] = all(v["match"] for v in cells.values())
    res["dates"] = data_end_dates(env)
    write_json("R12-repro.json", res)
    return res


def cmd_run(period, iters=ITERS):
    env = make_env(period)
    import sandbox_r8_book as b
    c = b.c
    dates = data_end_dates(env)
    out = dict(period=period, iters=iters, dates=dates, n_trades=len(env.U.frames[0.0]))
    if period == "p1":
        scopes = ("ALL",) + tuple(c.WINDOWS)
        span_end, seg_from = None, None
    else:
        scopes = ("ALL",)
        span_end = env.sidx[min(dates["calendar_last"], dates["etf_last"])]
        seg_from = SEG_FROM
    out["scopes"] = {}
    for scope in scopes:
        acc, meta = band_cells(env, scope, iters, span_end=span_end, seg_from=seg_from)
        assert meta["max_abs_diff_share0_vs_book"] == 0.0, meta["max_abs_diff_share0_vs_book"]
        out["scopes"][scope] = dict(meta=meta, **summarize(acc, meta))
        _say("  %s: %s .. %s (%d sessions)" % (scope, meta["first"], meta["last"], meta["sessions"]))
    write_json("R12-%s.json" % period, out)
    return out


def cmd_hand(period="p1"):
    """Print the pieces needed to re-derive the 100% 0050 line and one mixed
    cell (50% 0050, 5 slots, REC, first draw = rank order) by hand."""
    env = make_env(period)
    import sandbox_r8_book as b
    c = b.c
    U = env.U
    scope = "REC" if period == "p1" else "ALL"
    df = U.frame(0.0, scope).sort_values(["entry", "rank"])
    from sandbox_r4_p24 import arrays
    A = arrays(df, U)
    s0, s1 = int(A["day_s"][0]), int(A["day_s"][-1])
    if period == "p2":
        dd = data_end_dates(env)
        s1 = max(s1, env.sidx[min(dd["calendar_last"], dd["etf_last"])])
    o, cl = etf_window(env, s0, s1)
    dates = [env.cal[s] for s in range(s0, s1 + 1)]
    years = [int(d[:4]) for d in dates]
    rb = rebalance_indices(years)
    bh = buy_hold(o, cl)
    yrs = (env.ordinal[s1] - env.ordinal[s0]) / 365.25
    _say("%s %s: %s .. %s, open0 %.6f close_last %.6f" % (period, scope, dates[0], dates[-1], o[0], cl[-1]))
    _say("100%% 0050: final %.6f cagr %.4f mdd %.4f" % (bh[-1], 100 * (bh[-1] ** (1 / yrs) - 1), dd_pct(bh)))
    T = b.trade_table(U, U.frame(0.0, scope))
    r = b.run_daily(T, 5, env.ordinal, span=(s0, s1))
    mix = combine(r["eq"], o, cl, 0.5, rb)
    _say("book 5 slots slip0 rank order: final %.6f; 50/50 yearly: final %.6f mdd %.4f"
         % (r["final"], mix[-1], dd_pct(mix)))
    _say("rebalance dates:", [dates[k] for k in rb])


# ================================================================== tables
# ASCII rows only; the Chinese headers live in docs/BACKTEST_LOG.md.
def _f(x, d=1):
    return ("%." + str(d) + "f") % x


def cmd_show(period, scope, slip=0, mode="yearly"):
    """Table rows of one scope (docs V.2): slots x share, p50 [p10..p90]."""
    path = os.path.join(OUT_DIR, "R12-%s.json" % period)
    data = json.load(open(path, encoding="utf-8"))
    cells = data["scopes"][scope]["cells"]
    seg = "seg_ret" in cells["3|0|0|yearly"]
    for k in SLOTS:
        for sh in (0, 25, 50, 75, 100):
            c = cells["%d|%d|%d|%s" % (k, slip, sh, mode)]
            r = "| %d | %d%% | %s [%s..%s] | %s | %s | %s | %s | %s |" % (
                k, sh, _f(c["cagr"]["p50"]), _f(c["cagr"]["p10"]), _f(c["cagr"]["p90"]),
                _f(c["mdd"]["p50"]), _f(c["calmar"]["p50"], 2), _f(c["worst_year"]["p50"]),
                _f(c["best_year"]["p50"]), _f(c["underwater"]["p50"], 0))
            if seg:
                r += " %s / %s |" % (_f(c["seg_ret"]["p50"]), _f(c["seg_mdd"]["p50"]))
            print(r)


def cmd_marginal(period, scope, slip=0, mode="yearly"):
    """Rows: each +25 points of 0050 (paired per-draw differences, p50 [p10..p90])."""
    path = os.path.join(OUT_DIR, "R12-%s.json" % period)
    data = json.load(open(path, encoding="utf-8"))
    mg = data["scopes"][scope]["marginal"]
    for k in SLOTS:
        for lo, hi in ((0, 25), (25, 50), (50, 75), (75, 100)):
            e = mg["%d|%d|%d-%d|%s" % (k, slip, lo, hi, mode)]
            print("| %d | %d%% -> %d%% | %+.2f [%+.2f..%+.2f] | %+.2f | %+.2f |" % (
                k, lo, hi, e["cagr"]["p50"], e["cagr"]["p10"], e["cagr"]["p90"],
                e["mdd"]["p50"], e["calmar"]["p50"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "repro"
    if cmd == "repro":
        cmd_repro()
    elif cmd == "run":
        cmd_run(sys.argv[2])
    elif cmd == "hand":
        cmd_hand(sys.argv[2] if len(sys.argv) > 2 else "p1")
    elif cmd == "show":
        cmd_show(sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 0,
                 sys.argv[5] if len(sys.argv) > 5 else "yearly")
    elif cmd == "marginal":
        cmd_marginal(sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 0,
                     sys.argv[5] if len(sys.argv) > 5 else "yearly")
    else:
        raise SystemExit("usage: repro | run p1|p2 | hand [p1|p2] | show P SCOPE [slip] [mode] "
                         "| marginal P SCOPE [slip] [mode]")
