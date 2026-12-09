"""
sandbox_r8_crash.py -- round 8, R8-2: crash sleeve funded from idle capital.
ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section R.0 (committed before any
return statistic of this file existed); definitions are frozen there.

Triggers, episode grouping, first-up-day and the 40-session hold are the
SHIPPED scanner/crash_signal.py definitions (imported read-only for its
constants and helpers, never modified): a trigger day is any TAIEX session
with 1-day <= -5%, 5-day <= -7% or 20-day <= -10%; a new episode starts when
no trigger fired in the previous 10 sessions; the entry day is the first
TAIEX up-day within 14 sessions after the episode's first trigger; the basket
(sandbox_crash_entry.BASKET, equal weight) is bought at the NEXT open and
sold at the close of the 40th session (entry session = day 1); no stop.

Commands:
  python archive/research/sandbox_r8_crash.py run   # R8-2.json (+ Nov-2026)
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
from scanner import crash_signal as cs                 # noqa: E402  (read only)

c, p24 = b.c, b.p24
SLIP = c.SLIP
SLOTS = b.SLOTS3
BASKET = ["2330", "2454", "2308", "2317", "2382", "3231", "6669", "3661", "3443"]
SLEEVE_TAX = 0.003
SLEEVE_SLIP = 0.001
FUNDS = (0.30, 0.15, 0.50)
HOLD = cs.HOLD_SESSIONS
START_2020 = "2020-01-02"
FROZEN_LAST = "2026-09-09"
MIN_EPISODES = 3
CTRL_ITERS = 200


# ================================================================= episodes
def load_taiex():
    tx = pd.read_csv(os.path.join(c.ROOT, "data", "research_taiex.csv"), dtype={"date": str})
    tx["date"] = tx["date"].str.slice(0, 10)
    return tx.sort_values("date").reset_index(drop=True)


def find_episodes(dates, closes):
    """Every episode of the shipped definitions. Each: start (first trigger
    index), trigger_days, kinds, up (first up-day index or None), entry,
    exit (TAIEX session indices; None when they lie beyond the data)."""
    n = len(closes)
    rets = {key: cs._returns(closes, w) for key, w, _t in cs.TRIGGERS}
    trig = [i for i in range(n) if cs._fired(rets, i)]
    starts, prev = [], -10 ** 9
    for i in trig:
        if i - prev > cs.EPISODE_GAP:
            starts.append(i)
        prev = i
    out = []
    for e, s in enumerate(starts):
        nxt = starts[e + 1] if e + 1 < len(starts) else n
        days = [i for i in trig if s <= i < nxt]
        kinds = sorted({k for i in days for k in cs._fired(rets, i)})
        up = None
        for k in range(s + 1, min(s + cs.UP_WINDOW + 1, n)):
            r = rets["r1"][k]
            if r is not None and r > 0:
                up = k
                break
        entry = up + 1 if up is not None and up + 1 < n else None
        exit_ = up + HOLD if up is not None and up + HOLD < n else None
        out.append(dict(start=s, start_date=dates[s], kinds=kinds, trigger_days=[dates[i] for i in days],
                        up=up, up_date=dates[up] if up is not None else None,
                        entry=entry, entry_date=dates[entry] if entry is not None else None,
                        exit=exit_, exit_date=dates[exit_] if exit_ is not None else None))
    return out


# ================================================================== basket
def basket_frames(dates):
    """(O, C) arrays (len(dates) x 9): research open / close of the basket on
    each date; close is forward-filled (halts), open is NaN when missing."""
    df = c.load_bars(BASKET, cols=("open", "close"))
    O = df.pivot(index="date", columns="stock_id", values="open").reindex(dates)[BASKET]
    C = df.pivot(index="date", columns="stock_id", values="close").reindex(dates)[BASKET]
    C = C.ffill()
    return O.to_numpy(float), C.to_numpy(float)


def sleeve_ratio(O, C, i_e, i_x, slip_on):
    """Net value of one unit invested at the open of index i_e, at the close
    of every index i_e..i_x (equal weight over the names with a price at
    entry). Costs: fee + adverse price on the buy; fee + tax + adverse price
    on the sell."""
    sl = SLEEVE_SLIP if slip_on else 0.0
    buy = (1.0 + sl) * (1.0 + b.FEE)
    sell = (1.0 - sl) * (1.0 - b.FEE - SLEEVE_TAX)
    o = O[i_e]
    ok = np.isfinite(o) & (o > 0) & np.isfinite(C[i_e:i_x + 1]).all(axis=0)
    if not ok.any():
        return None
    r = (C[i_e:i_x + 1][:, ok] * sell) / (o[ok] * buy)
    return r.mean(axis=1), int(ok.sum())


# ==================================================================== runs
def scope_span(env, scope):
    A = p24.arrays(env.U.frame(0.0, scope).sort_values(["entry", "rank"]), env.U)
    s0, s1 = int(A["day_s"][0]), int(A["day_s"][-1])
    if scope in ("ALL", "OLD"):
        s0 = env.sidx[START_2020]
    return s0, s1


class SleeveSet(object):
    """The shipped episodes mapped onto the research calendar of one Env."""

    def __init__(self, env, eps):
        self.env = env
        cal = env.cal
        self.O, self.C = basket_frames(cal)
        self.eps = []
        for e in eps:
            if e["entry_date"] is None or e["entry_date"] > cal[-1]:
                continue
            assert e["entry_date"] in env.sidx, e["entry_date"]
            s_e = env.sidx[e["entry_date"]]
            trunc = False
            if e["exit_date"] is None or e["exit_date"] > cal[-1]:
                s_x, trunc = env.n - 1, True
            else:
                assert e["exit_date"] in env.sidx, e["exit_date"]
                s_x = env.sidx[e["exit_date"]]
            self.eps.append(dict(e, s_e=s_e, s_x=s_x, trunc=trunc))

    def sleeve(self, ep, f, slip_on):
        rr = sleeve_ratio(self.O, self.C, ep["s_e"], ep["s_x"], slip_on)
        if rr is None:
            return None
        return b.Sleeve(ep["s_e"], ep["s_x"], f, rr[0], tag=ep["start_date"])

    def in_scope(self, span):
        return [e for e in self.eps if span[0] <= e["s_e"] <= span[1]]

    def build(self, eps, f, slip_on):
        out = []
        for e in eps:
            sv = self.sleeve(e, f, slip_on)
            if sv is not None:
                out.append(sv)
        return out


def run_pair(env, T, k, span, sleeves):
    base = b.run_daily(T, k, env.ordinal, span=span)
    cand = b.run_daily(T, k, env.ordinal, span=span, sleeves=sleeves)
    return base, cand


def _m(r):
    return (r["cagr"], r["mdd_mtm"], r["calmar"], r["final"])


def band_scope(env, S, scope, iters):
    U = env.U
    span = scope_span(env, scope)
    eps = S.in_scope(span)
    sl = {(f, s): S.build(eps, f, s) for f in FUNDS for s in (True, False)}
    acc = {}
    t0 = time.time()
    for it, order in enumerate(b.shuffled_orders(env, scope, iters)):
        T_s = b.trade_table(U, U.frame(SLIP, scope).loc[order])
        T_0 = b.trade_table(U, U.frame(0.0, scope).loc[order])
        for k in SLOTS:
            base = b.run_daily(T_s, k, env.ordinal, span=span)
            acc.setdefault((k, "s", "base"), []).append(_m(base))
            for f in FUNDS:
                r = b.run_daily(T_s, k, env.ordinal, span=span, sleeves=sl[(f, True)])
                acc.setdefault((k, "s", "f%02d" % round(100 * f)), []).append(_m(r))
                if f == 0.30:
                    acc.setdefault((k, "s", "skip_fund"), []).append((r["skip_fund"], 0, 0, 0))
            base0 = b.run_daily(T_0, k, env.ordinal, span=span)
            r0 = b.run_daily(T_0, k, env.ordinal, span=span, sleeves=sl[(0.30, False)])
            acc.setdefault((k, "0", "base"), []).append(_m(base0))
            acc.setdefault((k, "0", "f30"), []).append(_m(r0))
    b._say("  band %s: %d draws, %.0fs, %d episodes in span" % (scope, iters, time.time() - t0, len(eps)))
    return {key: np.array(v, float) for key, v in acc.items()}, eps


def summarize_band(acc, scope, k, iters, n_eps):
    out = dict(scope=scope, slots=k, iters=iters, episodes=n_eps)
    base = acc[(k, "s", "base")]
    for name in ("f30", "f15", "f50"):
        v = acc[(k, "s", name)]
        out[name] = dict(cagr=b.describe_pair(v[:, 0], base[:, 0]),
                         mdd_mtm=b.describe_pair(v[:, 1], base[:, 1]),
                         calmar=b.describe_pair(v[:, 2], base[:, 2]))
    b0, v0 = acc[(k, "0", "base")], acc[(k, "0", "f30")]
    out["slip0"] = dict(cagr=b.describe_pair(v0[:, 0], b0[:, 0]),
                        mdd_mtm=b.describe_pair(v0[:, 1], b0[:, 1]),
                        calmar=b.describe_pair(v0[:, 2], b0[:, 2]))
    out["skip_fund_p50"] = float(np.percentile(acc[(k, "s", "skip_fund")][:, 0], 50))
    out["cagr_p50"] = {n: float(np.percentile(acc[(k, "s", n)][:, 0], 50))
                       for n in ("base", "f30", "f15", "f50")}
    out["mdd_p50"] = {n: float(np.percentile(acc[(k, "s", n)][:, 1], 50))
                      for n in ("base", "f30", "f15", "f50")}
    out["calmar_p50"] = {n: float(np.percentile(acc[(k, "s", n)][:, 2], 50))
                         for n in ("base", "f30", "f15", "f50")}
    return out


def random_dates(rng, lo, hi, n, gap):
    """n sorted entry sessions in [lo, hi] with pairwise distance >= gap."""
    for _ in range(10000):
        pick = np.sort(rng.integers(lo, hi + 1, n))
        if n == 1 or (np.diff(pick) >= gap).all():
            return pick
    raise RuntimeError("could not place %d non-overlapping sleeves" % n)


def canonical(env, S, k):
    """ALL single canonical path: base, all sleeves, leave-one-out, control."""
    U = env.U
    span = scope_span(env, "ALL")
    T = b.trade_table(U, U.frame(SLIP, "ALL").sort_values(["entry", "rank"]))
    eps = S.in_scope(span)
    sl_all = S.build(eps, 0.30, True)
    base = b.run_daily(T, k, env.ordinal, span=span)
    full = b.run_daily(T, k, env.ordinal, span=span, sleeves=sl_all)
    out = dict(span=[env.cal[span[0]], env.cal[span[1]]],
               base=dict(final=base["final"], cagr=base["cagr"], mdd_mtm=base["mdd_mtm"],
                         calmar=base["calmar"]),
               full=dict(final=full["final"], cagr=full["cagr"], mdd_mtm=full["mdd_mtm"],
                         calmar=full["calmar"], skip_fund=full["skip_fund"]),
               sleeves=full["sleeves"])
    total_gain = full["final"] - base["final"]
    loo = []
    for j, e in enumerate(eps):
        rest = [s for s in sl_all if s.tag != e["start_date"]]
        r = b.run_daily(T, k, env.ordinal, span=span, sleeves=rest)
        loo.append(dict(episode=e["start_date"], final=r["final"], cagr=r["cagr"],
                        dcagr=r["cagr"] - base["cagr"],
                        contribution=full["final"] - r["final"],
                        share_of_gain=(100.0 * (full["final"] - r["final"]) / total_gain
                                       if total_gain > 0 else float("nan"))))
    out["loo"] = loo
    out["total_gain"] = total_gain
    # control: same number of sleeves on random non-overlapping dates
    n = len([s for s in full["sleeves"] if s["notional"] > 1e-12])
    rng = np.random.default_rng(b.SEED + 202)
    d_ctrl = []
    for _ in range(CTRL_ITERS):
        pick = random_dates(rng, span[0], span[1] - HOLD + 1, max(n, 1), HOLD)
        svs = []
        for s_e in pick:
            rr = sleeve_ratio(S.O, S.C, int(s_e), int(s_e) + HOLD - 1, True)
            if rr is not None:
                svs.append(b.Sleeve(int(s_e), int(s_e) + HOLD - 1, 0.30, rr[0], tag=str(s_e)))
        r = b.run_daily(T, k, env.ordinal, span=span, sleeves=svs)
        d_ctrl.append(r["cagr"] - base["cagr"])
    d_ctrl = np.array(d_ctrl)
    out["control"] = dict(n_sleeves=n, iters=CTRL_ITERS,
                          dcagr_p10=float(np.percentile(d_ctrl, 10)),
                          dcagr_p50=float(np.percentile(d_ctrl, 50)),
                          dcagr_p90=float(np.percentile(d_ctrl, 90)),
                          real_dcagr=full["cagr"] - base["cagr"],
                          real_beats_p90=bool(full["cagr"] - base["cagr"] > np.percentile(d_ctrl, 90)))
    return out


def episode_table(env, S, canon):
    """One row per episode. A sleeve still short of 40 sessions when the book
    ends is marked at the book's last session (R.0: the end of the span), not
    at the end of the price data."""
    rows = []
    tx = load_taiex().set_index("date")["close"]
    end_all = scope_span(env, "ALL")[1]
    for e in S.eps:
        s_end = min(e["s_x"], end_all) if e["trunc"] else e["s_x"]
        rr = sleeve_ratio(S.O, S.C, e["s_e"], s_end, True)
        r0 = sleeve_ratio(S.O, S.C, e["s_e"], s_end, False)
        row = dict(trigger_date=e["start_date"], kinds=e["kinds"], up_date=e["up_date"],
                   entry_date=e["entry_date"], exit_date=env.cal[s_end], truncated=e["trunc"],
                   sessions_held=int(s_end - e["s_e"] + 1),
                   basket_ret_stress_pct=100.0 * float(rr[0][-1] - 1.0) if rr else None,
                   basket_ret_slip0_pct=100.0 * float(r0[0][-1] - 1.0) if r0 else None,
                   names=rr[1] if rr else 0,
                   taiex_ret_pct=100.0 * float(tx[env.cal[s_end]] / tx[e["up_date"]] - 1.0),
                   pct_equity={})
        for k in SLOTS:
            for s in canon[k]["sleeves"]:
                if s["tag"] == e["start_date"]:
                    row["pct_equity"][k] = s["pct_equity"]
        rows.append(row)
    return rows


def judge(bands, canon, n_eps):
    res = {}
    for k in SLOTS:
        row = dict(slots=k)
        judge_w = {}
        for w in c.WINDOWS:
            bd = bands[w][k]
            d = bd["f30"]
            judge_w[w] = dict(
                episodes=n_eps[w], judgeable=bool(n_eps[w] >= MIN_EPISODES),
                dcagr=d["cagr"]["d"]["p50"], share=d["cagr"]["share_pos"],
                dmdd=d["mdd_mtm"]["d"]["p50"], dcalmar=d["calmar"]["d"]["p50"],
                b1=bool(d["cagr"]["d"]["p50"] > 0 and d["cagr"]["share_pos"] >= 90.0),
                b2=bool(d["mdd_mtm"]["d"]["p50"] >= -3.0),
                b3=bool(d["calmar"]["d"]["p50"] > 0))
        row["windows"] = judge_w
        cn = canon[k]
        loo_ok = all(x["dcagr"] > 0 for x in cn["loo"])
        shares = [x["share_of_gain"] for x in cn["loo"]]
        share_ok = bool(cn["total_gain"] > 0 and all(s <= 50.0 for s in shares))
        row["B4"] = dict(loo_all_positive=bool(loo_ok), max_share=float(np.nanmax(shares)) if shares else None,
                         ok=bool(loo_ok and share_ok))
        row["B5"] = cn["control"]
        b6 = {}
        for name in ("f15", "f50"):
            b6[name] = {}
            for w in c.WINDOWS:
                d = bands[w][k][name]
                b6[name][w] = bool(d["cagr"]["d"]["p50"] > 0 and d["mdd_mtm"]["d"]["p50"] >= -3.0
                                   and d["calmar"]["d"]["p50"] > 0)
        row["B6"] = b6
        row["flags"] = dict(
            B1=all(judge_w[w]["b1"] for w in c.WINDOWS), B2=all(judge_w[w]["b2"] for w in c.WINDOWS),
            B3=all(judge_w[w]["b3"] for w in c.WINDOWS), B4=row["B4"]["ok"],
            B5=bool(cn["control"]["real_beats_p90"]),
            B6=all(b6[n][w] for n in b6 for w in c.WINDOWS))
        row["judgeable"] = all(judge_w[w]["judgeable"] for w in c.WINDOWS)
        row["pass_all"] = bool(row["judgeable"] and all(row["flags"].values()))
        res[k] = row
    judgeable = all(res[k]["judgeable"] for k in SLOTS)
    if not judgeable:
        verdict = "NOT JUDGEABLE (a window has fewer than %d episodes): information only" % MIN_EPISODES
    elif all(res[k]["pass_all"] for k in SLOTS):
        verdict = "PASS"
    else:
        verdict = "REJECTED"
    return res, verdict


# ===================================================== Nov-2026 (descriptive)
def nov_episode():
    """Latest episode(s) with the data available today; no verdict."""
    tx = load_taiex()
    dates, closes = list(tx["date"]), [float(x) for x in tx["close"]]
    eps = find_episodes(dates, closes)
    O, C = basket_frames(dates)
    out = []
    n = len(dates)
    for e in eps[-2:]:
        if e["entry"] is None:
            out.append(dict(e, note="no entry yet"))
            continue
        last = n - 1
        i_e = e["entry"]
        i_x = min(i_e + HOLD - 1, last)
        elapsed = i_x - i_e + 1
        rr = sleeve_ratio(O, C, i_e, i_x, True)
        r0 = sleeve_ratio(O, C, i_e, i_x, False)
        tcl = np.array(closes)
        rows = dict(
            trigger_dates=e["trigger_days"], kinds=e["kinds"], up_date=e["up_date"],
            entry_date=e["entry_date"], bars_elapsed=elapsed, hold=HOLD,
            finished=bool(elapsed >= HOLD), last_date=dates[i_x],
            basket_ret_so_far_stress_pct=100.0 * float(rr[0][-1] - 1.0) if rr else None,
            basket_ret_so_far_slip0_pct=100.0 * float(r0[0][-1] - 1.0) if r0 else None,
            worst_mark_stress_pct=100.0 * float(rr[0].min() - 1.0) if rr else None,
            worst_mark_date=dates[i_e + int(np.argmin(rr[0]))] if rr else None,
            taiex_ret_since_up_day_pct=100.0 * float(tcl[i_x] / tcl[e["up"]] - 1.0),
            taiex_ret_since_entry_open_pct=None, names=rr[1] if rr else 0)
        out.append(rows)
    return out


def cmd_run():
    t0 = time.time()
    env = b.Env("research")
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    tx = load_taiex()
    dates, closes = list(tx["date"]), [float(x) for x in tx["close"]]
    eps_all = find_episodes(dates, closes)
    eps = [e for e in eps_all if e["start_date"] <= FROZEN_LAST]
    S = SleeveSet(env, eps)
    iters = b.BAND_ITERS
    bands, n_eps, raw_eps = {}, {}, {}
    for scope in c.WINDOWS:
        acc, in_span = band_scope(env, S, scope, iters)
        bands[scope] = {k: summarize_band(acc, scope, k, iters, len(in_span)) for k in SLOTS}
        n_eps[scope] = len(in_span)
        raw_eps[scope] = [e["start_date"] for e in in_span]
    canon = {k: canonical(env, S, k) for k in SLOTS}
    table = episode_table(env, S, canon)
    res, verdict = judge(bands, canon, n_eps)
    nov = nov_episode()
    out = dict(item="R8-2", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=b.SEED,
               slip=SLIP, sleeve_slip=SLEEVE_SLIP, tax=SLEEVE_TAX, fee=b.FEE, funds=list(FUNDS),
               episodes_all=[{k: v for k, v in e.items() if k in
                              ("start_date", "kinds", "up_date", "entry_date", "exit_date", "trigger_days")}
                             for e in eps_all],
               episodes_by_window=raw_eps, episode_table=table, parity=par, bands=bands,
               canonical=canon, judge=res, verdict=verdict, nov2026=nov,
               runtime_s=round(time.time() - t0, 1))
    b.write_json("R8-2.json", out)
    b._say("R8-2 verdict: %s" % verdict)
    for k in SLOTS:
        r = res[k]
        b._say("slots %d flags %s judgeable %s" % (k, r["flags"], r["judgeable"]))
        for w in c.WINDOWS:
            x = r["windows"][w]
            b._say("  %s n_ep %d dCAGR %+.2f (share %.0f%%) dMDD %+.2f dCalmar %+.3f"
                   % (w, x["episodes"], x["dcagr"], x["share"], x["dmdd"], x["dcalmar"]))
        b._say("  B4 %s B5 %s" % (r["B4"], r["B5"]))
    for row in table:
        b._say(str(row))
    b._say(str(nov))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
