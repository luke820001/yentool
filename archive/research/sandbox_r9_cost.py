"""
sandbox_r9_cost.py -- round 9, R9-3: cost sensitivity (brokerage discount and
the NT$20 minimum fee by account size). ASCII only. Diagnostic, no gate.

Pre-registered in docs/BACKTEST_LOG.md section S.0.

The research return pays BUY_COST = 0.1425% on the buy and SELL_COST = 0.1425%
+ 0.3% tax on the sell (sandbox_entry_gate), no minimum fee. A broker
discount d scales only the 0.1425% part (tax unchanged): since a trade's net
return is a product of cost factors, the whole baseline (returns AND the
mark-to-market paths) is re-priced exactly by
    (1 + ret') = (1 + ret) * (1+B0)/(1-S0) * (1-S1)/(1+B1).
The NT$20 minimum fee is the sandbox_r4_p24.run_book formula, now an optional
hook of sandbox_r8_book.run_daily (`floor`).

Run with PYTHONDONTWRITEBYTECODE=1:
  python archive/research/sandbox_r9_cost.py run     # R9-cost.json
"""
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r9_common as k9                          # noqa: E402

b, c, m, g, p24 = k9.b, k9.c, k9.m, k9.g, k9.p24
SLOTS = k9.SLOTS
BROKER = 0.001425
TAX = 0.003
DISCOUNTS = (1.0, 0.6, 0.28)
CAPITALS = (100000, 300000, 1000000)
MIN_FEE = 20.0


def pct3(a):
    return [float(x) for x in np.percentile(np.asarray(a, float), [10, 50, 90])]


def reprice(x_pct, disc):
    """Re-price net returns (%, any array or scalar) from the research costs
    to broker fee BROKER * disc (tax unchanged)."""
    b0, s0 = g.BUY_COST, g.SELL_COST
    b1, s1 = BROKER * disc, BROKER * disc + TAX
    f = (1.0 + b0) / (1.0 - s0) * (1.0 - s1) / (1.0 + b1)
    return ((1.0 + np.asarray(x_pct, float) / 100.0) * f - 1.0) * 100.0


def priced_frame(df, disc):
    out = df.copy()
    out["ret"] = reprice(df["ret"].to_numpy(float), disc)
    return out


def priced_marks(U, disc):
    return U.mtm_s, {lab: reprice(v, disc) for lab, v in U.mtm_u.items()}


def floor_cfg(capital, disc):
    return None if capital is None else dict(capital=float(capital), rate=BROKER * disc, min_fee=MIN_FEE)


def analytic_drag(capital, slots, disc, ret_pct=0.0):
    """Extra round-trip cost (% of the slot) from the minimum fee alone, for a
    slot of capital/slots NT$ (equity at its starting value)."""
    n = capital / slots
    rate = BROKER * disc
    xb = max(0.0, MIN_FEE - rate * n)
    xs = max(0.0, MIN_FEE - rate * n * (1.0 + ret_pct / 100.0))
    return 100.0 * (xb + xs) / n


def run_cell(env, scope, k, discs, capitals, orders):
    """Paired draws of one (scope, slots): every (disc, capital) config on
    the same shuffles. Returns arrays (cagr, mdd, calmar, mean ret, taken)."""
    U = env.U
    base_s = U.frames[k9.SLIP]
    wm = (base_s["window"] == scope).to_numpy()
    cfgs = [(d, cap) for d in discs for cap in (None,) + tuple(capitals)]
    marks = {d: priced_marks(U, d) for d in discs}
    frames = {d: priced_frame(base_s[wm], d) for d in discs}
    acc = {cfg: [] for cfg in cfgs}
    for order in orders:
        Ts = {d: b.trade_table(U, frames[d].loc[order], mtm=marks[d]) for d in discs}
        for d, cap in cfgs:
            r = b.run_daily(Ts[d], k, env.ordinal, floor=floor_cfg(cap, d))
            acc[(d, cap)].append((r["cagr"], r["mdd_mtm"], r["calmar"],
                                  float(r["rets"].mean()) if len(r["rets"]) else np.nan, len(r["taken"])))
    return {cfg: np.array(v, float) for cfg, v in acc.items()}


def cmd_run():
    t0 = time.time()
    env = k9.frozen_env()
    par = b.cmd_parity(env, slots=(3, 5, 8), n_shuffles=1)
    prep = k9.Prep(env)
    U = env.U
    iters = k9.BAND_ITERS
    out_cells = {}
    for scope in c.WINDOWS:
        orders = list(b.shuffled_orders(env, scope, iters))
        for k in SLOTS:
            t1 = time.time()
            acc = run_cell(env, scope, k, DISCOUNTS, CAPITALS, orders)
            row = {}
            for (d, cap), v in acc.items():
                key = "disc%d_cap%s" % (round(100 * d), "none" if cap is None else cap)
                row[key] = dict(cagr=pct3(v[:, 0]), mdd=pct3(v[:, 1]), calmar=pct3(v[:, 2]),
                                mean_ret=pct3(v[:, 3]), taken_p50=float(np.median(v[:, 4])))
            # paired value of each discount step (no floor)
            a100, a60, a28 = (acc[(1.0, None)], acc[(0.6, None)], acc[(0.28, None)])
            row["step_100_to_60"] = dict(dcagr=pct3(a60[:, 0] - a100[:, 0]), dmean=float(np.median(a60[:, 3] - a100[:, 3])))
            row["step_60_to_28"] = dict(dcagr=pct3(a28[:, 0] - a60[:, 0]), dmean=float(np.median(a28[:, 3] - a60[:, 3])))
            row["step_100_to_28"] = dict(dcagr=pct3(a28[:, 0] - a100[:, 0]), dmean=float(np.median(a28[:, 3] - a100[:, 3])))
            for d in DISCOUNTS:
                for cap in CAPITALS:
                    key = "floor_cost_disc%d_cap%d" % (round(100 * d), cap)
                    v, ref = acc[(d, cap)], acc[(d, None)]
                    row[key] = dict(dcagr=pct3(v[:, 0] - ref[:, 0]), dmean=float(np.median(v[:, 3] - ref[:, 3])))
            out_cells["%s_%d" % (scope, k)] = row
            k9.say("  cell %s slots %d: %.0fs" % (scope, k, time.time() - t1))
    # ALL single path (rank priority), same configs
    allp = {}
    base_s = U.frames[k9.SLIP]
    for k in SLOTS:
        for d in DISCOUNTS:
            Fr = priced_frame(base_s.sort_values(["entry", "rank"]), d)
            T = b.trade_table(U, Fr, mtm=priced_marks(U, d))
            for cap in (None,) + CAPITALS:
                r = b.run_daily(T, k, env.ordinal, floor=floor_cfg(cap, d))
                allp["slots%d_disc%d_cap%s" % (k, round(100 * d), "none" if cap is None else cap)] = dict(
                    cagr=r["cagr"], mdd_mtm=r["mdd_mtm"], mean_ret=float(r["rets"].mean()), taken=len(r["taken"]))
    # floor hook parity with p24.run_book(capital=...)
    worst = 0.0
    for cap in CAPITALS:
        for k in SLOTS:
            Fr = base_s.sort_values(["entry", "rank"])
            A = p24.arrays(Fr, U)
            ref = p24.run_book(A, k, "strict", per_name=True, capital=cap)
            T = b.trade_table(U, Fr)
            mine = b.run_daily(T, k, env.ordinal, floor=dict(capital=float(cap), rate=p24.FEE_RATE, min_fee=p24.FEE_MIN))
            assert list(ref["taken"]) == list(mine["taken"]), (cap, k)
            worst = max(worst, abs(ref["final"] - mine["final"]), abs(ref["cagr"] - mine["cagr"]))
    assert worst < 1e-9, worst
    analytic = {}
    for cap in CAPITALS:
        for k in SLOTS:
            for d in DISCOUNTS:
                analytic["cap%d_slots%d_disc%d" % (cap, k, round(100 * d))] = dict(
                    slot_ntd=cap / k, floor_drag_pct_per_roundtrip=analytic_drag(cap, k, d))
    consts = dict(buy_cost=repr(g.BUY_COST), sell_cost=repr(g.SELL_COST), broker_rate=repr(BROKER),
                  sell_tax=repr(TAX),
                  research_files="archive/research/sandbox_entry_gate.py (BUY_COST, SELL_COST)",
                  p24_fee_rate=repr(p24.FEE_RATE), p24_fee_min=repr(p24.FEE_MIN),
                  p24_fee_source=p24.FEE_SRC)
    out = dict(item="R9-3", built=time.strftime("%Y-%m-%d %H:%M"), iters=iters, seed=k9.SEED,
               slip=k9.SLIP, parity=par, floor_parity_max_abs_diff=worst, constants=consts,
               discounts=list(DISCOUNTS), capitals=list(CAPITALS), cells=out_cells,
               all_path=allp, analytic=analytic, runtime_s=round(time.time() - t0, 1))
    k9.write_json("R9-cost.json", out)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
