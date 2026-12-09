"""
sandbox_r8_addon.py -- round 8, R8-3: add on strength (pyramiding). ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section R.0 (committed before any
return statistic of this file existed); definitions are frozen there.

Rule under test: the first session k in bars 1..7 after entry (bar 0 = the
entry day) whose CLOSE is >= entry price x (1 + X), provided the position was
still held at that close, triggers an add of 0.5 unit at the OPEN of bar k+1
-- provided the position is still held at that open (an exit that fills AT
that open, or earlier, cancels it). Every exit level stays anchored to the
FIRST fill (the shipped scale-ladder convention), so the whole position
leaves on the same bar at the same price as the base trade: an add never
changes the exit, it only adds a second leg bought at the open of k+1 and
sold at the common exit price. The slip stress moves a stop / lock exit price
0.5% down for both legs, as everywhere else.

Accounting (BACKTEST_LOG R.0):
  ret_dep  return on the capital actually deployed (1.0 unit, or 1.5 when the
           add happened): the sandbox_money convention, used by the K.2 /
           seven-gate scoring (D1);
  ret_res  return on RESERVED capital (1.5 units reserved from entry for every
           trade: ret_dep x mult / 1.5): used by the strict-slot book (D2) and
           the matched-add control (D3).

Parity: with the add disabled the replay equals sandbox_money.replay on every
one of the 556 trades (return, exit date, bars) at slip 0 and at the stress;
the exit price taken from the replay's events also reproduces each base
return to 1e-9 (that is what lets the add leg share the exit).

Run with PYTHONDONTWRITEBYTECODE=1:
  python archive/research/sandbox_r8_addon.py run     # R8-3.json
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r8_book as b                            # noqa: E402
from sandbox_daily_plan import run_plan                # noqa: E402

c, p24, g, m = b.c, b.p24, b.g, b.m
R = c.R
SLIP = c.SLIP
SLOTS = b.SLOTS3
XS = (0.08, 0.05, 0.12)         # primary first
KMAX = 7
ADD_UNIT = 0.5
RESERVE = 1.0 + ADD_UNIT
BUY, SELL = g.BUY_COST, g.SELL_COST
CTRL_ITERS = 200


def add_fill_bar(closes, E, eb, at_open, X, kmax=KMAX):
    """Bar index of the add fill (open of bar k+1) or -1. closes: the trade's
    closes by bar (bar 0 = entry day); E: first fill; eb: exit bar; at_open:
    the exit fills AT the open of its bar. Only closes of bars 1..kmax are
    looked at, the first one >= E x (1 + X) decides (a failed add does not
    retry), and the add needs the position still held at the next open."""
    for j in range(1, kmax + 1):
        if j >= len(closes) or j > eb - 1:
            return -1
        v = float(closes[j])
        if v == v and v >= E * (1.0 + X):
            fb = j + 1
            if eb > fb or (eb == fb and not at_open):
                return fb
            return -1
    return -1


def add_leg_pnl(p_add, px_exit_eff):
    """P&L of the 0.5-unit leg (units of the price-1 position): bought at
    p_add, sold at the common exit price, fees as everywhere else."""
    return ADD_UNIT * (px_exit_eff * (1.0 - SELL) / p_add - (1.0 + BUY))


class Prep(object):
    """Per-trade facts shared by every X: entry, exit bar / price, reason."""

    def __init__(self):
        self.ts, self.d0, self.d1 = c.base("research")
        self.n = len(self.ts)
        self.E = np.array([float(t["o"][0]) for t in self.ts])
        self.eb = self.d0["exit_bar"].to_numpy(int)
        self.ato = self.d0["at_open"].to_numpy(bool)
        self.why = self.d0["why"].to_numpy()
        self.px = np.zeros(self.n)
        for i, t in enumerate(self.ts):
            pnl, cap, ev = run_plan(t, m.BASE, hold=R["hold_bars"])
            assert ev[-1][0] == self.eb[i], (i, ev[-1], self.eb[i])
            self.px[i] = float(ev[-1][2])
        self.stoplock = np.array([w in ("stop", "lock") for w in self.why])

    def px_eff(self, slip):
        return self.px * np.where(self.stoplock, 1.0 - slip, 1.0)

    def parity(self):
        """Exit price from the events reproduces every base return; the
        add-disabled replay is the base frame itself."""
        worst = 0.0
        for slip, d in ((0.0, self.d0), (SLIP, self.d1)):
            pe = self.px_eff(slip)
            for i in range(self.n):
                worst = max(worst, abs(g.net(self.E[i], pe[i]) - float(d["ret"].iloc[i])))
        assert worst < 1e-9, worst
        # add disabled == sandbox_money.replay, field by field
        diffs = 0
        for slip, d in ((0.0, self.d0), (SLIP, self.d1)):
            for i, t in enumerate(self.ts):
                r = m.replay(t, m.BASE, slip)
                row = d.iloc[i]
                if (abs(r["ret"] - row["ret"]) > 1e-12 or r["exit"] != row["exit"]
                        or r["bars"] != row["bars"] or r["mult"] != row["mult"]):
                    diffs += 1
        assert diffs == 0, diffs
        return dict(trades=self.n, max_abs_px_return_diff=worst, replay_diffs=diffs)

    def trigger(self, X):
        """Per trade: add bar index f = k+1 (or -1), only valid adds."""
        f = np.full(self.n, -1, int)
        for i, t in enumerate(self.ts):
            f[i] = add_fill_bar(t["c"], self.E[i], self.eb[i], self.ato[i], X)
        return f

    def add_ret(self, i, fb, slip):
        """Net return (%) of the added half from its own fill (open of bar
        fb) to the common exit price, on the capital of that half."""
        p_add = float(self.ts[i]["o"][fb])
        pe = self.px_eff(slip)[i]
        pnl = add_leg_pnl(p_add, pe)
        return pnl, 100.0 * pnl / (ADD_UNIT * (1.0 + BUY))

    def frames(self, X, slip, f=None):
        """Candidate frame (same rows as the base frame) with ret = ret_dep and
        mult = 1.0 / 1.5, plus add_bar / add_pnl."""
        base = self.d0 if slip == 0.0 else self.d1
        f = self.trigger(X) if f is None else f
        ret = base["ret"].to_numpy(float).copy()
        mult = np.ones(self.n)
        add_pnl = np.zeros(self.n)
        for i in np.flatnonzero(f >= 0):
            pnl_add, _ = self.add_ret(i, int(f[i]), slip)
            pnl1 = base["ret"].iloc[i] / 100.0 * (1.0 + BUY)
            ret[i] = 100.0 * (pnl1 + pnl_add) / (RESERVE * (1.0 + BUY))
            mult[i] = RESERVE
            add_pnl[i] = pnl_add
        out = base.copy()
        out["ret"] = ret
        out["mult"] = mult
        out["add_bar"] = f
        out["add_pnl"] = add_pnl
        return out

    def mtm_paths(self, U, f):
        """Per-trade net value paths (% of the 1.5-unit reserved slot), keyed
        by the frame index label, for the strict-slot book."""
        ms, mu = {}, {}
        for i, lab in enumerate(self.d0.index):
            t, E, eb = self.ts[i], self.E[i], self.eb[i]
            ms[lab] = U.mtm_s[lab]
            cl = np.array([float(t["c"][j]) for j in range(eb)])
            pnl1 = cl / E * (1.0 - SELL) - (1.0 + BUY)
            if f[i] >= 0:
                p_add = float(t["o"][int(f[i])])
                add = np.zeros(eb)
                for j in range(int(f[i]), eb):
                    add[j] = ADD_UNIT * (cl[j] / p_add * (1.0 - SELL)) - ADD_UNIT * (1.0 + BUY)
                pnl1 = pnl1 + add
            mu[lab] = 100.0 * pnl1 / (RESERVE * (1.0 + BUY))
        return ms, mu


def book_band(env, P, X_cands, scope, iters):
    """Strict-slot band: base book vs each candidate X, same draws."""
    U = env.U
    base_s = U.frames[SLIP]
    cand = {X: P.frames(X, SLIP) for X in X_cands}
    paths = {X: P.mtm_paths(U, P.trigger(X)) for X in X_cands}
    acc = {}
    t0 = time.time()
    for order in b.shuffled_orders(env, scope, iters):
        wmask = (base_s["window"] == scope).to_numpy()
        Tb = b.trade_table(U, base_s[wmask].loc[order])
        Tc = {X: b.trade_table(U, cand[X][wmask].loc[order], mtm=paths[X]) for X in X_cands}
        for k in SLOTS:
            rb = b.run_daily(Tb, k, env.ordinal)
            acc.setdefault((k, "base"), []).append((rb["cagr"], rb["mdd_mtm"], rb["calmar"], rb["final"]))
            for X in X_cands:
                r = b.run_daily(Tc[X], k, env.ordinal)
                acc.setdefault((k, X), []).append((r["cagr"], r["mdd_mtm"], r["calmar"], r["final"]))
    b._say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    out = {}
    for k in SLOTS:
        base = np.array(acc[(k, "base")], float)
        row = {}
        for X in X_cands:
            v = np.array(acc[(k, X)], float)
            row[X] = dict(cagr=b.describe_pair(v[:, 0], base[:, 0]),
                          mdd_mtm=b.describe_pair(v[:, 1], base[:, 1]),
                          calmar=b.describe_pair(v[:, 2], base[:, 2]),
                          cagr_p50=float(np.percentile(v[:, 0], 50)),
                          mdd_p50=float(np.percentile(v[:, 1], 50)))
        row["base"] = dict(cagr_p50=float(np.percentile(base[:, 0], 50)),
                           mdd_p50=float(np.percentile(base[:, 1], 50)))
        out[k] = row
    return out


def control(P, X, f, slip, scope, iters=CTRL_ITERS):
    """D3: the same number of 0.5-unit adds at the same bar indices, on random
    trades still held at that open (a trade at most once); mean ret_res."""
    base = P.d1 if slip else P.d0
    wm = (base["window"] == scope).to_numpy()
    idx = np.flatnonzero(wm)
    real = [i for i in idx if f[i] >= 0]
    pnl1 = base["ret"].to_numpy(float) / 100.0 * (1.0 + BUY)
    denom = RESERVE * (1.0 + BUY)
    res_real = pnl1[idx].copy()
    pos = {i: n for n, i in enumerate(idx)}
    for i in real:
        res_real[pos[i]] += P.add_ret(i, int(f[i]), slip)[0]
    cand_mean = float((100.0 * res_real / denom).mean())
    elig = {}
    for fb in {int(f[i]) for i in real}:
        elig[fb] = np.array([i for i in idx if (P.eb[i] > fb or (P.eb[i] == fb and not P.ato[i]))],
                            int)
    rng = np.random.default_rng(b.SEED + 303)
    means = []
    for _ in range(iters):
        res = pnl1[idx].copy()
        used = set()
        for i in real:
            fb = int(f[i])
            pool = [j for j in elig[fb] if j not in used]
            j = int(pool[rng.integers(0, len(pool))])
            used.add(j)
            res[pos[j]] += P.add_ret(j, fb, slip)[0]
        means.append(float((100.0 * res / denom).mean()))
    means = np.array(means)
    return dict(n_adds=len(real), cand_mean=cand_mean, ctrl_p50=float(np.percentile(means, 50)),
                ctrl_p95=float(np.percentile(means, 95)), ctrl_p05=float(np.percentile(means, 5)),
                passed=bool(cand_mean > np.percentile(means, 95)))


def added_half(P, f, slip):
    out = {}
    for w in c.WINDOWS:
        wm = (P.d0["window"] == w).to_numpy()
        rets = [P.add_ret(i, int(f[i]), slip)[1] for i in np.flatnonzero(wm) if f[i] >= 0]
        r = np.array(rets, float)
        out[w] = dict(n=len(r), win=100.0 * float((r > 0).mean()) if len(r) else None,
                      mean=float(r.mean()) if len(r) else None)
    return out


def cmd_run():
    t0 = time.time()
    env = b.Env("research")
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    P = Prep()
    par_add = P.parity()
    b._say("add-disabled parity: %s" % par_add)
    iters = b.BAND_ITERS
    rep, ctrl, half, nadds = {}, {}, {}, {}
    f_of = {X: P.trigger(X) for X in XS}
    for X in XS:
        f = f_of[X]
        r = b.report_variant(P.d0, P.frames(X, 0.0, f), P.d1, P.frames(X, SLIP, f))
        rep[X] = r
        nadds[X] = {w: int(((f >= 0) & (P.d0["window"] == w).to_numpy()).sum()) for w in c.WINDOWS}
        half[X] = dict(stress=added_half(P, f, SLIP), slip0=added_half(P, f, 0.0))
    for w in c.WINDOWS:
        ctrl[w] = control(P, XS[0], f_of[XS[0]], SLIP, w)
    bands = {w: book_band(env, P, XS, w, iters) for w in c.WINDOWS}
    # verdict
    d1 = bool(rep[XS[0]]["gates_ok"])
    d2 = {}
    for k in SLOTS:
        for w in c.WINDOWS:
            x = bands[w][k][XS[0]]
            d2[(k, w)] = dict(dcagr=x["cagr"]["d"]["p50"], share=x["cagr"]["share_pos"],
                              dmdd=x["mdd_mtm"]["d"]["p50"], dcalmar=x["calmar"]["d"]["p50"],
                              ok=bool(x["cagr"]["d"]["p50"] > 0 and x["cagr"]["share_pos"] >= 90.0
                                      and x["mdd_mtm"]["d"]["p50"] >= -3.0
                                      and x["calmar"]["d"]["p50"] > 0))
    d2ok = all(v["ok"] for v in d2.values())
    d3ok = all(ctrl[w]["passed"] for w in c.WINDOWS)
    d4 = {}
    for X in XS[1:]:
        for w in c.WINDOWS:
            prim = rep[XS[0]]["windows"][w]["dmean_stress"]
            cur = rep[X]["windows"][w]["dmean_stress"]
            same = bool(np.sign(prim) == np.sign(cur))
            dc = {}
            for k in SLOTS:
                a = bands[w][k][XS[0]]["cagr"]["d"]["p50"]
                z = bands[w][k][X]["cagr"]["d"]["p50"]
                dc[k] = bool(np.sign(a) == np.sign(z))
            d4[(X, w)] = dict(dmean_primary=prim, dmean=cur, same_dmean=same, same_dcagr=dc)
    d4ok = all(v["same_dmean"] and all(v["same_dcagr"].values()) for v in d4.values())
    verdict = "PASS" if (d1 and d2ok and d3ok and d4ok) else "REJECTED"
    out = dict(item="R8-3", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=b.SEED,
               slip=SLIP, xs=list(XS), kmax=KMAX, add_unit=ADD_UNIT, parity=par,
               add_disabled_parity=par_add, n_adds=nadds, added_half=half, report=rep,
               control=ctrl, bands=bands, D1=d1, D2=d2, D2_ok=d2ok, D3_ok=d3ok, D4=d4, D4_ok=d4ok,
               verdict=verdict, runtime_s=round(time.time() - t0, 1))
    b.write_json("R8-3.json", out)
    b._say("R8-3 verdict %s  D1 %s D2 %s D3 %s D4 %s" % (verdict, d1, d2ok, d3ok, d4ok))
    for w in c.WINDOWS:
        wr = rep[XS[0]]["windows"][w]
        b._say("  %s n_adds %d base mean %+.2f cand %+.2f win %.1f/%.1f gates %s money %s"
               % (w, nadds[XS[0]][w], wr["base"]["mean"], wr["cand"]["mean"], wr["base"]["win"],
                  wr["cand"]["win"], wr["gates"], wr["money_gates"]))
        b._say("  control %s" % ctrl[w])
    for kw, v in d2.items():
        b._say("  D2 %s %s" % (kw, v))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
