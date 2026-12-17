"""
sandbox_r9_evict.py -- round 9, R9-2: slot eviction when the book is full.
ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section S.0 (committed before any
return statistic of this file existed); definitions are frozen there.

Event: a baseline signal is due at the open of session d, every slot is full
(after the day's normal exits) and the name is not held. Real arm: among the
holdings that have completed >= K bars and whose close of d-1 is below their
fill, sell the one with the lowest raw return at the open of d and enter the
signal in the freed slot (K = 5 primary, 3 and 7 neighbours). C1 evicts a
uniformly random holding with probability p (count-matched); C2 evicts the
HIGHEST raw return among holdings with >= K bars (no loss condition). S-base
(every exit's cash reusable at the same open) is a diagnostic base; every gate
compares the eviction arm with the better of base and S-base in that cell.

Run with PYTHONDONTWRITEBYTECODE=1:
  python archive/research/sandbox_r9_evict.py run     # R9-evict.json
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
K_MAIN, K_NEAR = 5, (3, 7)
MIN_EVENTS = 30
C1_SEED = SEED + 902
LINES = ("stress", "all")


def pct(a, q):
    return [float(x) for x in np.percentile(np.asarray(a, float), q)]


# =============================================================== evictor
class Evictor(object):
    """Engine hook: choose which open position to sell at the open of session
    s. mode 'real' | 'reverse' | 'random'. See the module doc."""

    def __init__(self, prep, K, mode, line="stress", p=0.0, rng=None):
        self.prep, self.K, self.mode, self.line = prep, int(K), mode, line
        self.p, self.rng = float(p), rng
        self.lab2i = {lab: i for i, lab in enumerate(prep.labels)}

    def choose(self, open_, s, T):
        prep = self.prep
        best, best_key = None, None
        pool = []
        for k, po in enumerate(open_):
            row = po[4]
            i = self.lab2i[T["lab"][row]]
            if prep.open_px(i, s) is None:
                continue                     # no bar that session: cannot be sold
            if self.mode == "random":
                pool.append((k, i))
                continue
            n, _ = prep.bars_done(i, s)
            if n < self.K:
                continue
            raw = prep.raw_return(i, s)
            if raw is None:
                continue
            if self.mode == "real":
                if raw >= 0:
                    continue
                key = (raw, int(T["es"][row]), k)
            else:                            # reverse: highest raw return
                key = (-raw, int(T["es"][row]), k)
            if best_key is None or key < best_key:
                best_key, best = key, (k, i)
        if self.mode == "random":
            if self.rng.random() >= self.p or not pool:
                return None
            k, i = pool[int(self.rng.integers(0, len(pool)))]
            return k, prep.sell_ret(i, s, self.line)
        if best is None:
            return None
        k, i = best
        return k, prep.sell_ret(i, s, self.line)


# =============================================================== one cell
def tables(env, prep, scope, line, orders):
    """The trade tables of a scope for every shuffle order, on a price line."""
    U = env.U
    df = prep.frame(line)
    df = df[df["window"] == scope]
    mtm = prep.mtm_paths(line) if line == "all" else (U.mtm_s, U.mtm_u)
    return [b.trade_table(U, df.loc[o], mtm=mtm) for o in orders]


def run_arm(env, T, k, **kw):
    r = b.run_daily(T, k, env.ordinal, **kw)
    return r


def metrics(r):
    return (r["cagr"], r["mdd_mtm"], r["calmar"], len(r["ev_log"]), r["n_events"], len(r["taken"]))


def choose_base(acc_base, acc_sbase):
    """The better comparison base of a cell: higher median CAGR (ties -> base)."""
    bb, ss = np.array(acc_base, float), np.array(acc_sbase, float)
    return "sbase" if np.median(ss[:, 0]) > np.median(bb[:, 0]) else "base"


def cell(env, prep, scope, k, line_tabs, iters):
    """All draws of one (scope, slots) cell. line_tabs[line] = list of tables.
    Returns the raw per-draw arrays."""
    out = {}
    ev = {K: Evictor(prep, K, "real", "stress") for K in (K_MAIN,) + K_NEAR}
    ev_all = Evictor(prep, K_MAIN, "real", "all")
    rev = Evictor(prep, K_MAIN, "reverse", "stress")
    acc = {key: [] for key in ("base", "sbase", "K3", "K5", "K7", "C2",
                               "base_all", "sbase_all", "K5_all")}
    for T in line_tabs["stress"]:
        acc["base"].append(metrics(run_arm(env, T, k)))
        acc["sbase"].append(metrics(run_arm(env, T, k, same_open_reuse=True)))
        acc["K3"].append(metrics(run_arm(env, T, k, evict=ev[3])))
        acc["K5"].append(metrics(run_arm(env, T, k, evict=ev[5])))
        acc["K7"].append(metrics(run_arm(env, T, k, evict=ev[7])))
        acc["C2"].append(metrics(run_arm(env, T, k, evict=rev)))
    for T in line_tabs["all"]:
        acc["base_all"].append(metrics(run_arm(env, T, k)))
        acc["sbase_all"].append(metrics(run_arm(env, T, k, same_open_reuse=True)))
        acc["K5_all"].append(metrics(run_arm(env, T, k, evict=ev_all)))
    n_real = float(np.median(np.array(acc["K5"], float)[:, 3]))
    n_event = float(np.median(np.array(acc["base"], float)[:, 4]))
    p = 0.0 if n_event <= 0 else min(1.0, n_real / n_event)
    rng = np.random.default_rng(C1_SEED)
    c1 = []
    for T in line_tabs["stress"]:
        evr = Evictor(prep, K_MAIN, "random", "stress", p=p, rng=rng)
        c1.append(metrics(run_arm(env, T, k, evict=evr)))
    acc["C1"] = c1
    return {kk: np.array(v, float) for kk, v in acc.items()}, dict(n_real=n_real, n_event=n_event, p=p)


def summarize_cell(acc, calib):
    A = acc
    which = choose_base(A["base"], A["sbase"])
    cmp_ = A[which]
    which_all = choose_base(A["base_all"], A["sbase_all"])
    cmp_all = A["sbase_all"] if which_all == "sbase" else A["base_all"]
    d = lambda x, ref: x[:, 0] - ref[:, 0]
    dm = lambda x, ref: x[:, 1] - ref[:, 1]
    res = dict(comparison_base=which, comparison_base_all=which_all, calib=calib,
               base=dict(cagr=pct(A["base"][:, 0], [10, 50, 90]), mdd=pct(A["base"][:, 1], [10, 50, 90])),
               sbase=dict(cagr=pct(A["sbase"][:, 0], [10, 50, 90]), mdd=pct(A["sbase"][:, 1], [10, 50, 90])),
               events_base_p50=float(np.median(A["base"][:, 4])))
    for key in ("K3", "K5", "K7", "C1", "C2"):
        x = A[key]
        res[key] = dict(cagr=pct(x[:, 0], [10, 50, 90]), mdd=pct(x[:, 1], [10, 50, 90]),
                        dcagr=pct(d(x, cmp_), [5, 10, 50, 90, 95]), dmdd=pct(dm(x, cmp_), [5, 50, 95]),
                        share_pos=100.0 * float((d(x, cmp_) > 1e-12).mean()),
                        evictions_p50=float(np.median(x[:, 3])), evictions_mean=float(x[:, 3].mean()),
                        dcagr_vs_base_p50=float(np.median(d(x, A["base"]))),
                        dcagr_vs_sbase_p50=float(np.median(d(x, A["sbase"]))))
    x = A["K5_all"]
    res["K5_all"] = dict(cagr=pct(x[:, 0], [10, 50, 90]), dcagr=pct(d(x, cmp_all), [5, 10, 50, 90, 95]),
                         share_pos=100.0 * float((d(x, cmp_all) > 1e-12).mean()),
                         base_all_cagr=pct(A["base_all"][:, 0], [10, 50, 90]),
                         sbase_all_cagr=pct(A["sbase_all"][:, 0], [10, 50, 90]))
    return res


# ================================================================ G6
def g6(env, prep, scope, k):
    """Trade level on the rank-order single path (stress line): for every
    eviction of the K=5 arm, the admitted trade's net return minus what the
    evicted position would still have earned from the open (as a fresh buy)."""
    U = env.U
    df = prep.frame("stress")
    df = df[df["window"] == scope].sort_values(["entry", "rank"])
    T = b.trade_table(U, df)
    ev = Evictor(prep, K_MAIN, "real", "stress")
    r = b.run_daily(T, k, env.ordinal, evict=ev)
    lab2i = ev.lab2i
    rows = []
    for e in r["ev_log"]:
        i_out = lab2i[T["lab"][e["out"]]]
        i_in = lab2i[T["lab"][e["inn"]]]
        fwd = prep.forward_return(i_out, e["s"], "stress")
        adm = float(prep.d1["ret"].iloc[i_in]) / 100.0
        rows.append(dict(s=int(e["s"]), fwd_out=fwd, admitted=adm, diff=adm - fwd))
    return rows, r


def g6_stats(rows):
    if not rows:
        return dict(n=0)
    diff = np.array([x["diff"] for x in rows]) * 100.0
    lo, hi = k9.cluster_ci(diff, np.array([x["s"] for x in rows]))
    return dict(n=len(rows), mean_out_fwd=float(np.mean([x["fwd_out"] for x in rows])) * 100.0,
                mean_admitted=float(np.mean([x["admitted"] for x in rows])) * 100.0,
                mean_diff=float(diff.mean()), ci_lo=lo, ci_hi=hi)


# ================================================================== run
def verdict(cells, g6res):
    """Gate table per slot count; the adoption verdict (all slot counts)."""
    out = {}
    for k in SLOTS:
        gates = {}
        ev_ok = True
        for scope in c.WINDOWS:
            cl = cells["%s_%d" % (scope, k)]
            ev_ok = ev_ok and cl["K5"]["evictions_p50"] >= MIN_EVENTS
        g1 = all(cells["%s_%d" % (s, k)]["K5"]["dcagr"][2] > 0 for s in c.WINDOWS)
        g2 = all(cells["%s_%d" % (s, k)]["K5"]["dmdd"][1] >= -2.0 for s in c.WINDOWS)
        g3 = all(cells["%s_%d" % (s, k)]["K5"]["dcagr"][2] > cells["%s_%d" % (s, k)]["C1"]["dcagr"][4]
                 for s in c.WINDOWS)
        g4 = all(cells["%s_%d" % (s, k)]["K5_all"]["dcagr"][2] > 0 for s in c.WINDOWS)
        g5 = all(cells["%s_%d" % (s, k)][K]["dcagr"][2] > 0 for s in c.WINDOWS for K in ("K3", "K7"))
        pooled = g6res[k]["pooled"]
        g6ok = bool(pooled.get("n", 0) > 0 and pooled["ci_lo"] > 0)
        c2_g1 = all(cells["%s_%d" % (s, k)]["C2"]["dcagr"][2] > 0 for s in c.WINDOWS)
        g7 = not c2_g1
        gates = dict(G1=bool(g1), G2=bool(g2), G3=bool(g3), G4=bool(g4), G5=bool(g5), G6=g6ok, G7=bool(g7))
        out[k] = dict(gates=gates, events_ok=bool(ev_ok), all_pass=bool(all(gates.values()) and ev_ok),
                      events_p50={s: cells["%s_%d" % (s, k)]["K5"]["evictions_p50"] for s in c.WINDOWS})
    out["adopted_as_candidate"] = bool(all(out[k]["all_pass"] for k in SLOTS))
    return out


def cmd_run():
    t0 = time.time()
    env = k9.frozen_env()
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    prep = k9.Prep(env)
    par_prep = prep.parity()
    k9.say("prep parity: %s" % par_prep)
    iters = k9.BAND_ITERS
    cells, g6res = {}, {}
    for scope in c.WINDOWS:
        orders = list(b.shuffled_orders(env, scope, iters))
        line_tabs = {line: tables(env, prep, scope, line, orders) for line in LINES}
        for k in SLOTS:
            t1 = time.time()
            acc, calib = cell(env, prep, scope, k, line_tabs, iters)
            cells["%s_%d" % (scope, k)] = summarize_cell(acc, calib)
            k9.say("  cell %s slots %d: %d draws, %.0fs  base %s  K5 evictions p50 %.0f (events p50 %.0f)"
                   % (scope, k, iters, time.time() - t1, cells["%s_%d" % (scope, k)]["comparison_base"],
                      cells["%s_%d" % (scope, k)]["K5"]["evictions_p50"], calib["n_event"]))
    for k in SLOTS:
        per = {}
        allrows = []
        for scope in c.WINDOWS:
            rows, r = g6(env, prep, scope, k)
            per[scope] = g6_stats(rows)
            per[scope]["evictions_single_path"] = len(rows)
            allrows += rows
        g6res[k] = dict(by_window=per, pooled=g6_stats(allrows))
    vd = verdict(cells, g6res)
    out = dict(item="R9-2", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=SEED,
               c1_seed=C1_SEED, slip=k9.SLIP, K=dict(main=K_MAIN, near=list(K_NEAR)),
               min_events=MIN_EVENTS, parity=par, prep_parity=par_prep, cells=cells,
               g6=g6res, verdict=vd, runtime_s=round(time.time() - t0, 1))
    k9.write_json("R9-evict.json", out)
    for k in SLOTS:
        k9.say("slots %d: %s events_ok=%s all_pass=%s" % (k, vd[k]["gates"], vd[k]["events_ok"], vd[k]["all_pass"]))
    k9.say("adopted_as_candidate: %s" % vd["adopted_as_candidate"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
