"""
sandbox_r11_rev.py -- round 11 (section U of docs/BACKTEST_LOG.md): a LOW-
TURNOVER version of round 10's monthly-revenue momentum sleeve. Same signal,
same universe, same costs; the differences are only

  * the sleeve trades every `every` months (default 3) and is only VALUED on
    the months in between (the monthly rebalance calendar of round 10 is the
    valuation grid);
  * it holds up to N = 20 names; at a rebalance a held name is KEPT (not sold,
    not bought, not re-weighted, no cost) if it is still in the month's
    eligible universe, still passes all three legs and ranks within the top
    `keep_rank` (= 2N = 40) of the month's eligible qualifiers; the empty seats
    are filled from the top of the ranking, skipping held names;
  * three phases (first rebalance 2019-02 / 2019-03 / 2019-04) are all run.

Pre-registered in docs/BACKTEST_LOG.md section U.0 (committed before any
quarterly / hysteresis return statistic of this file existed); definitions are
frozen there. ASCII only.

Round 10's code is imported and reused (Revenue, Market, Study, rank_picks,
b0_run, period_stats, ...). `simulate_sched` is round 10's `simulate` with two
optional additions (a per-month "trade or only value" flag and a callable that
decides the target list from the names currently held); with every month a
trade month and a stateless decider it reproduces round 10 bit for bit (see
`parity`).

Commands (run with PYTHONDONTWRITEBYTECODE=1):
  python archive/research/sandbox_r11_rev.py parity     # round-10 M1 headline through this code path
  python archive/research/sandbox_r11_rev.py run        # R11-rev.json, R11-holdings.json
  python archive/research/sandbox_r11_rev.py diag       # R11-diag.json (bug hunt)
  python archive/research/sandbox_r11_rev.py holdings L1 a   # print the rebalances of one run
"""
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r10_rev as r10                                # noqa: E402

ROOT = r10.ROOT
OUT_DIR = os.environ.get("R11_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round11", "results")
r10.OUT_DIR = OUT_DIR                                        # write_json of round 10 follows

SEED = 7
B1_SEED = SEED + 1111
B1_DRAWS = int(os.environ.get("R11_B1_DRAWS", "200"))
N_DEFAULT = 20
EVERY_DEFAULT = 3
PHASES = (0, 1, 2)
PHASE_NAME = {0: "a", 1: "b", 2: "c"}
SLIP_SWEEP = (("zero_cost", 0.0, 0.0, 0.0), ("slip0", 0.0, r10.FEE, r10.TAX),
              ("slip0.10", 0.001, r10.FEE, r10.TAX), ("slip0.25", 0.0025, r10.FEE, r10.TAX),
              ("slip0.50", r10.SLIP, r10.FEE, r10.TAX))

say = r10.say
write_json = r10.write_json


# ================================================================== spec
class Spec(object):
    """One schedule. every = months between rebalances; n = seats; keep_rank =
    a held name is kept only if its rank among the month's eligible qualifiers
    is <= keep_rank (1 = best); gated = the L2 market gate; gate_mode 'block'
    (gate closed: sell what fails the keep rule, buy nothing) or 'sell_all'
    (round 10's M2: gate closed = sell everything)."""

    def __init__(self, every=EVERY_DEFAULT, n=N_DEFAULT, keep_rank=None, gated=False,
                 thr=r10.THR_DEFAULT, gate_mode="block"):
        self.every = every
        self.n = n
        self.keep_rank = 2 * n if keep_rank is None else keep_rank
        self.gated = gated
        self.thr = thr
        self.gate_mode = gate_mode

    def label(self):
        return "every%d_n%d_keep%d_%s" % (self.every, self.n, self.keep_rank, "gated" if self.gated else "open")


def start_index(st, spec, phase):
    """First month index of a phase: the first k >= base with (k - phase) a
    multiple of `every`; base = 0, or the first month whose gate is defined for
    a gated variant."""
    base = st.first_k(True) if spec.gated else 0
    k = base
    while (k - phase) % spec.every != 0:
        k += 1
    return k


# ============================================================== deciders
def signal_decider(st, spec, k0):
    """decide(j, held) for run-relative month j (absolute month k0 + j):
    returns the target list in rank order."""
    def decide(j, held):
        k = k0 + j
        ranking = r10.rank_picks(st.sigs[spec.thr][k], st.elig[k], 10 ** 9)
        gate_ok = (not spec.gated) or bool(st.gate_open[k])
        if spec.gated and not gate_ok and spec.gate_mode == "sell_all":
            return []
        rank_of = {i: r for r, i in enumerate(ranking)}
        chosen = set(i for i in held if i in rank_of and rank_of[i] < spec.keep_rank)
        if gate_ok:
            for i in ranking:
                if len(chosen) >= spec.n:
                    break
                chosen.add(i)
        return [i for i in ranking if i in chosen]
    return decide


def random_decider(st, spec, k0, rates, rng):
    """B1: same seats and schedule, random names. The number kept =
    round(rate_j x held) chosen uniformly among the names held; the rest of
    the seats come uniformly from the month's eligible universe (no signal),
    skipping names already held. A gated variant buys nothing on a closed
    gate."""
    def decide(j, held):
        k = k0 + j
        m = len(held)
        keep_n = int(np.floor(rates[j] * m + 0.5)) if m else 0
        keep_n = min(keep_n, m)
        kept = [int(x) for x in rng.choice(np.asarray(held, int), keep_n, replace=False)] if keep_n else []
        out = list(kept)
        gate_ok = (not spec.gated) or bool(st.gate_open[k])
        if gate_ok and len(out) < spec.n:
            pool = np.flatnonzero(st.elig[k])
            pool = pool[~np.isin(pool, np.asarray(held, int))]
            need = min(spec.n - len(out), len(pool))
            if need > 0:
                out += [int(x) for x in rng.choice(pool, need, replace=False)]
        return out
    return decide


# ============================================================ simulation
def simulate_sched(mkt, rebs, trade, decide, n_slots, slip=r10.SLIP, daily=True, dead_loss=0.0,
                   fee=r10.FEE, tax=r10.TAX, log=False):
    """round 10's `simulate` with a trade flag per month and a decider.

    rebs   = K+1 sessions (valuation grid; the last is the END boundary);
    trade  = K bools: True = rebalance at the open of month k, False = only
             valued (nothing sold or bought, no cost);
    decide = callable(j, held_sorted_list) -> target list of stock columns
             (called only on trade months).
    Everything else (sizing min(P / n_slots, cash / n_new), late and dead
    sales, costs only on fills) is round 10's code path."""
    K = len(rebs) - 1
    assert len(trade) == K
    buy_f = (1.0 + slip) * (1.0 + fee)
    sell_f = (1.0 - slip) * (1.0 - fee - tax)
    cash = 1.0
    held = {}
    pending = []
    P = np.empty(K + 1)
    n_buy = np.zeros(K, int)
    n_sell = np.zeros(K, int)
    n_keep = np.zeros(K, int)
    n_hold = np.zeros(K, int)
    n_before = np.zeros(K, int)
    traded = np.zeros(K)
    eq = np.full(mkt.T, np.nan) if daily else None
    events = [] if log else None
    snaps = [] if log else None
    OPEN, CLOSEF, HAS = mkt.OPEN, mkt.CLOSEF, mkt.HAS

    def settle(upto):
        nonlocal cash, pending
        if not pending:
            return
        rest = []
        for p in pending:
            if p[2] <= upto:
                cash += p[1] * p[3]
            else:
                rest.append(p)
        pending = rest

    def value_at_open(r):
        v = cash
        for i, sh in held.items():
            px = OPEN[r, i] if HAS[r, i] else CLOSEF[r - 1, i]
            v += sh * px
        for p in pending:
            v += p[1] * CLOSEF[r - 1, p[0]]
        return v

    for k in range(K):
        r = rebs[k]
        settle(r)
        Pk = value_at_open(r) if k > 0 else 1.0
        P[k] = Pk
        n_before[k] = len(held)
        if trade[k]:
            before = sorted(held)
            target = list(decide(k, before))
            tset = set(target)
            sold = 0
            for i in list(held):
                if i in tset:
                    continue
                sh = held.pop(i)
                sold += 1
                if HAS[r, i]:
                    px = OPEN[r, i] * sell_f
                    cash += sh * px
                    traded[k] += sh * OPEN[r, i]
                    if log:
                        events.append((k, i, "sell", r, float(OPEN[r, i]), float(sh)))
                elif mkt.LAST[i] < r:
                    px = CLOSEF[r - 1, i] * sell_f * (1.0 - dead_loss)
                    cash += sh * px
                    traded[k] += sh * CLOSEF[r - 1, i]
                    if log:
                        events.append((k, i, "sell_dead", r - 1, float(CLOSEF[r - 1, i]), float(sh)))
                else:
                    tx = mkt.next_bar(i, r)
                    pending.append((i, sh, tx, OPEN[tx, i] * sell_f))
                    traded[k] += sh * OPEN[tx, i]
                    if log:
                        events.append((k, i, "sell_late", tx, float(OPEN[tx, i]), float(sh)))
            new = [i for i in target if i not in held]
            keep = [i for i in target if i in held]
            n_keep[k] = len(keep)
            n_sell[k] = sold
            if new:
                amt = min(Pk / n_slots, max(cash, 0.0) / len(new))
                for i in new:
                    px = OPEN[r, i]
                    assert np.isfinite(px) and px > 0, "picked a name without a bar"
                    held[i] = amt / (px * buy_f)
                    cash -= amt
                    traded[k] += amt / buy_f
                    if log:
                        events.append((k, i, "buy", r, float(px), float(held[i])))
            n_buy[k] = len(new)
            if log:
                snaps.append(dict(k=k, held_before=before, kept=sorted(keep), target=sorted(target)))
        else:
            n_keep[k] = len(held)
        n_hold[k] = len(held)
        if daily:
            hi = rebs[k + 1]
            for s in range(r, hi):
                settle(s)
                v = cash
                for i, sh in held.items():
                    v += sh * CLOSEF[s, i]
                for p in pending:
                    v += p[1] * CLOSEF[s, p[0]]
                eq[s] = v
    settle(rebs[K])
    P[K] = value_at_open(rebs[K]) if K > 0 else 1.0
    with np.errstate(divide="ignore", invalid="ignore"):
        ret = P[1:] / P[:-1] - 1.0
    return dict(P=P, ret=ret, eq=eq, n_buy=n_buy, n_sell=n_sell, n_keep=n_keep, n_hold=n_hold,
                n_before=n_before, traded=traded, turnover=traded / P[:-1], events=events, snaps=snaps,
                trade=list(map(bool, trade)), rebs=list(rebs))


def run_sched(st, spec, phase, slip=r10.SLIP, fee=r10.FEE, tax=r10.TAX, daily=True, dead_loss=0.0,
              log=False, decider=None, k0=None):
    """One variant / phase. decider = callable(k0) -> decide; default the
    signal decider."""
    if k0 is None:
        k0 = start_index(st, spec, phase)
    rebs = st.rebs_all[k0:]
    K = len(rebs) - 1
    trade = np.array([(j % spec.every) == 0 for j in range(K)])
    decide = signal_decider(st, spec, k0) if decider is None else decider(k0)
    res = simulate_sched(st.mkt, rebs, trade, decide, spec.n, slip=slip, daily=daily,
                         dead_loss=dead_loss, fee=fee, tax=tax, log=log)
    res["k0"] = k0
    res["yms"] = st.yms_all[k0:st.K]
    res["spec"] = spec
    res["phase"] = phase
    return res


def keep_rates(run):
    """Per-month keep rate of the real run (kept / held before) on trade
    months, 0 where nothing was held, for the random benchmark."""
    K = len(run["ret"])
    rates = np.zeros(K)
    for j in range(K):
        if run["trade"][j] and run["n_before"][j] > 0:
            rates[j] = run["n_keep"][j] / float(run["n_before"][j])
    return rates


def overall_keep_rate(run):
    num = sum(int(run["n_keep"][j]) for j in range(len(run["ret"])) if run["trade"][j] and run["n_before"][j] > 0)
    den = sum(int(run["n_before"][j]) for j in range(len(run["ret"])) if run["trade"][j] and run["n_before"][j] > 0)
    return None if den == 0 else num / float(den)


def b1_cagrs(st, spec, phase, rates, k0, rebs, yms, halves, draws=B1_DRAWS, seed=B1_SEED):
    """draws random runs of the same schedule; CAGR of each half / all."""
    rng = np.random.default_rng([seed, int(spec.gated), phase, spec.every, spec.n])
    out = {hn: [] for hn in halves}
    for _ in range(draws):
        r = run_sched(st, spec, phase, daily=False, k0=k0,
                      decider=lambda kk: random_decider(st, spec, kk, rates, rng))
        for hn, (a, b) in halves.items():
            out[hn].append(r10.period_stats(st.mkt, rebs, yms, a, b, r["ret"], None)["cagr"])
    res = {}
    for hn, v in out.items():
        v = [x for x in v if x is not None]          # an empty half has no CAGR
        res[hn] = (dict(p5=float(np.percentile(v, 5)), p50=float(np.percentile(v, 50)),
                        p95=float(np.percentile(v, 95)), draws=len(v)) if v else None)
    return res


# ============================================================ diagnostics
def positions_from_events(st, run):
    """Round trips (name, entry month, gross open-to-exit return) from the
    event log; positions still open at the end exit at the end boundary."""
    mkt = st.mkt
    rebs = run["rebs"]
    end = rebs[-1]
    openp = {}
    out = []
    for (k, i, kind, s, px, sh) in run["events"]:
        if kind == "buy":
            openp[i] = (k, px)
        else:
            k0_, p0 = openp.pop(i)
            out.append((st.yms_all[run["k0"] + k0_], mkt.sids[i], px / p0 - 1.0))
    for i, (k0_, p0) in openp.items():
        x = mkt.OPEN[end, i] if mkt.HAS[end, i] else mkt.CLOSEF[end - 1, i]
        out.append((st.yms_all[run["k0"] + k0_], mkt.sids[i], float(x / p0 - 1.0)))
    return out


def concentration(positions):
    r = np.array([p[2] for p in positions])
    srt = np.sort(np.log1p(r))[::-1]
    tot = float(np.log1p(r).sum())
    order = np.argsort(r)
    return dict(n=len(r), mean_pct=100.0 * float(r.mean()), median_pct=100.0 * float(np.median(r)),
                share_up=float((r > 0).mean()), total_log=tot,
                top10_share_of_sum_log=float(srt[:10].sum() / tot) if tot > 0 else None,
                best10=[positions[j] for j in order[::-1][:10]], worst10=[positions[j] for j in order[:10]],
                over_100pct=int((r > 1.0).sum()), under_minus_50pct=int((r < -0.5).sum()))


def buy_gaps(st, run):
    """Buys whose open was >= 9.5% / >= 5% above the previous close."""
    mkt = st.mkt
    gaps = []
    for (k, i, kind, s, px, sh) in run["events"]:
        if kind == "buy":
            gaps.append(float(mkt.OPEN[s, i] / mkt.CLOSEF[s - 1, i] - 1.0))
    g = np.array(gaps)
    return dict(buys=int(len(g)), ge_9_5=int((g >= 0.095).sum()), ge_5=int((g >= 0.05).sum()),
                mean_gap_pct=100.0 * float(g.mean()) if len(g) else None)


def holdings_dump(st, run, label):
    mkt = st.mkt
    rows = []
    ev = {}
    for e in run["events"]:
        ev.setdefault(e[0], []).append(e)
    for sn in run["snaps"]:
        j = sn["k"]
        k = run["k0"] + j
        r = run["rebs"][j]
        sig = st.sigs[r10.THR_DEFAULT][k]
        rank = {i: x for x, i in enumerate(r10.rank_picks(sig, st.elig[k], 10 ** 9))}
        names = lambda ids: [dict(sid=mkt.sids[i], rank=(rank[i] + 1 if i in rank else None)) for i in ids]
        sold = [e[1] for e in ev.get(j, []) if e[2].startswith("sell")]
        bought = [e[1] for e in ev.get(j, []) if e[2] == "buy"]
        rows.append(dict(rebalance_month=st.yms_all[k], date=mkt.cal[r], revenue_month=st.known[k],
                         equity_before=float(run["P"][j]), gate_open=bool(st.gate_open[k]),
                         qualifiers=len(rank), held_before=names(sn["held_before"]), kept=names(sn["kept"]),
                         sold=names(sold), bought=names(bought), held_after=len(sn["target"])))
    return dict(label=label, phase=PHASE_NAME[run["phase"]], first=run["yms"][0], rebalances=rows)


# ============================================================ evaluation
def eval_phase(st, spec, phase, b1=True):
    mkt = st.mkt
    main = run_sched(st, spec, phase, log=True)
    k0, yms, rebs = main["k0"], main["yms"], main["rebs"]
    b0 = r10.b0_run(mkt, st.eo, st.ec, rebs)
    halves = r10.half_slices(yms)
    K = len(yms)
    o = dict(phase=PHASE_NAME[phase], first=yms[0], last=yms[-1], months=K, k0=k0,
             rebalances=int(sum(main["trade"])))
    o["stats"] = {hn: dict(sleeve=r10.period_stats(mkt, rebs, yms, a, b, main["ret"], main["eq"]),
                           b0=r10.period_stats(mkt, rebs, yms, a, b, b0["ret"], b0["eq"]))
                  for hn, (a, b) in halves.items()}
    ex = main["ret"] - b0["ret"]
    o["months_beating"] = {hn: (100.0 * float((ex[a:b] > 0).mean()) if b > a else None)
                           for hn, (a, b) in halves.items()}
    lo, hi = r10.paired_boot_mean(ex)
    o["excess_mean_pct"] = 100.0 * float(ex.mean())
    o["excess_ci_pct"] = [100.0 * lo, 100.0 * hi]
    o["per_year_excess_log"] = r10.per_year_excess(yms, main["ret"], b0["ret"])
    tot = sum(o["per_year_excess_log"].values())
    o["total_excess_log"] = tot
    o["per_year_share"] = {y: (v / tot if tot != 0 else None) for y, v in o["per_year_excess_log"].items()}
    o["per_year_sleeve_pct"] = r10.year_returns(yms, main["ret"])
    o["per_year_b0_pct"] = r10.year_returns(yms, b0["ret"])
    yrs = r10.years_between(mkt, rebs[0], rebs[-1])
    avg_eq = float(np.mean(main["P"][:-1]))
    o["turnover_annual_x_equity"] = float(main["traded"].sum() / avg_eq / yrs)
    o["turnover_monthly_mean_pct"] = 100.0 * float(main["turnover"].mean())
    o["turnover_per_rebalance_pct"] = 100.0 * float(np.mean([main["turnover"][j] for j in range(K) if main["trade"][j]]))
    o["names_held_mean"] = float(np.mean(main["n_hold"]))
    o["keep_rate"] = overall_keep_rate(main)
    o["n_bought_total"] = int(main["n_buy"].sum())
    # slippage sweep (all halves)
    sweep = {}
    for name, slip, fee, tax in SLIP_SWEEP:
        r = run_sched(st, spec, phase, slip=slip, fee=fee, tax=tax, daily=False)
        sweep[name] = {hn: r10.period_stats(mkt, rebs, yms, a, b, r["ret"], None)["cagr"]
                       for hn, (a, b) in halves.items()}
    o["sweep"] = sweep
    o["sweep_b0"] = {hn: o["stats"][hn]["b0"]["cagr"] for hn in halves}
    md = run_sched(st, spec, phase, dead_loss=1.0, daily=False)
    o["dead100"] = {hn: r10.period_stats(mkt, rebs, yms, a, b, md["ret"], None)["cagr"]
                    for hn, (a, b) in halves.items()}
    pos = positions_from_events(st, main)
    o["concentration"] = concentration(pos)
    o["buy_gaps"] = buy_gaps(st, main)
    if b1:
        rates = keep_rates(main)
        o["b1"] = b1_cagrs(st, spec, phase, rates, k0, rebs, yms, halves)
    o["_hold"] = holdings_dump(st, main, "%s_%s" % (spec.label(), PHASE_NAME[phase]))
    return o, main, b0


def neighbour_specs(gated):
    return {
        "N10": Spec(every=3, n=10, keep_rank=20, gated=gated),
        "N30": Spec(every=3, n=30, keep_rank=60, gated=gated),
        "EVERY2": Spec(every=2, n=20, keep_rank=40, gated=gated),
        "EVERY6": Spec(every=6, n=20, keep_rank=40, gated=gated),
        "NOHYST": Spec(every=3, n=20, keep_rank=20, gated=gated),
    }


def median_of(v):
    v = sorted(v)
    m = len(v)
    return float(v[m // 2]) if m % 2 else float(0.5 * (v[m // 2 - 1] + v[m // 2]))


def eval_neighbours(st, gated):
    out = {}
    for name, spec in neighbour_specs(gated).items():
        cs, bs = [], []
        for ph in range(spec.every):
            run = run_sched(st, spec, ph, daily=False)
            rebs = run["rebs"]
            yrs = r10.years_between(st.mkt, rebs[0], rebs[-1])
            cs.append(r10.cagr_pct(run["ret"], yrs))
            b0 = r10.b0_run(st.mkt, st.eo, st.ec, rebs)
            bs.append(r10.cagr_pct(b0["ret"], yrs))
        out[name] = dict(cagr_by_phase=cs, b0_by_phase=bs, cagr_median=median_of(cs), b0_median=median_of(bs),
                         beats=bool(median_of(cs) > median_of(bs)))
    return out


def pick_phases(phase_res):
    """(median phase, worst phase) by full-period stress CAGR."""
    order = sorted(phase_res, key=lambda p: phase_res[p]["stats"]["ALL"]["sleeve"]["cagr"])
    return order[1], order[0]


def cost_fragile(o):
    sw, b = o["sweep"], o["sweep_b0"]["ALL"]
    beats = {k: sw[k]["ALL"] > b for k in sw}
    low = beats["slip0"] or beats["slip0.10"]
    high_fail = (not beats["slip0.25"]) or (not beats["slip0.50"])
    return bool(low and high_fail)


def gates_u(med, worst, nb):
    """U1-U6 and U9 for one variant: med / worst = eval_phase dicts."""
    g = {}
    s = med["stats"]
    h = ("H1", "H2")
    g["U1_med"] = bool(all(s[x]["sleeve"]["cagr"] > s[x]["b0"]["cagr"] for x in h))
    g["U1_worst"] = bool(worst["stats"]["ALL"]["sleeve"]["cagr"] > worst["stats"]["ALL"]["b0"]["cagr"])
    g["U9_cost_fragile"] = cost_fragile(med)
    g["U1"] = bool(g["U1_med"] and g["U1_worst"] and not g["U9_cost_fragile"])
    g["U2"] = bool(all(s[x]["sleeve"]["mdd"] >= s[x]["b0"]["mdd"] - 5.0 for x in h))
    g["U3"] = bool(all(s[x]["sleeve"]["cagr"] > med["b1"][x]["p95"] for x in h)) if "b1" in med else None
    g["U4"] = bool(all(med["months_beating"][x] >= 50.0 for x in h) and med["excess_ci_pct"][0] > 0)
    g["U5_count"] = int(sum(1 for v in nb.values() if v["beats"]))
    g["U5"] = bool(g["U5_count"] >= 4)
    tot = med["total_excess_log"]
    sh = [v for v in med["per_year_share"].values() if v is not None]
    g["U6"] = bool(tot > 0 and all(v <= 0.5 for v in sh))
    return g


def evaluate_variant(st, gated, label, b1=True):
    spec = Spec(every=EVERY_DEFAULT, n=N_DEFAULT, gated=gated)
    phase_res, runs, holds = {}, {}, {}
    for ph in PHASES:
        o, main, _b0 = eval_phase(st, spec, ph, b1=b1)
        holds[PHASE_NAME[ph]] = o.pop("_hold")
        phase_res[ph] = o
        runs[ph] = main
        say("  %s phase %s: first %s months %d  CAGR full %.1f H1 %.1f H2 %.1f | B0 %.1f %.1f %.1f | MDD %.1f vs %.1f"
            % (label, o["phase"], o["first"], o["months"],
               o["stats"]["ALL"]["sleeve"]["cagr"], o["stats"]["H1"]["sleeve"]["cagr"], o["stats"]["H2"]["sleeve"]["cagr"],
               o["stats"]["ALL"]["b0"]["cagr"], o["stats"]["H1"]["b0"]["cagr"], o["stats"]["H2"]["b0"]["cagr"],
               o["stats"]["ALL"]["sleeve"]["mdd"], o["stats"]["ALL"]["b0"]["mdd"]))
    med, worst = pick_phases(phase_res)
    nb = eval_neighbours(st, gated)
    gates = gates_u(phase_res[med], phase_res[worst], nb)
    # the gate columns per phase too (reported, only the median phase judges)
    per_phase_gates = {PHASE_NAME[p]: gates_u(phase_res[p], phase_res[worst], nb) for p in PHASES}
    out = dict(label=label, gated=gated, spec=dict(every=spec.every, n=spec.n, keep_rank=spec.keep_rank),
               headline_phase=PHASE_NAME[med], worst_phase=PHASE_NAME[worst],
               phases={PHASE_NAME[p]: phase_res[p] for p in PHASES}, neighbours=nb, gates=gates,
               per_phase_gates=per_phase_gates)
    return out, runs, holds


# ================================================================== parity
def parity(st):
    """Round 10's headline through the extended code path: monthly, N = 10,
    no hysteresis, stateless. Must be bit-identical (np.array_equal)."""
    out = {}
    for label, gated, mode in (("M1", False, "block"), ("M2", True, "sell_all")):
        spec = Spec(every=1, n=10, keep_rank=10, gated=gated, gate_mode=mode)
        k0 = st.first_k(gated)
        ours = run_sched(st, spec, 0, daily=True, k0=k0)
        ref = st.run_variant(gated)
        same_ret = bool(np.array_equal(ours["ret"], ref["ret"]))
        same_eq = bool(np.array_equal(ours["eq"], ref["eq"], equal_nan=True))
        yrs = r10.years_between(st.mkt, ref["rebs"][0], ref["rebs"][-1])
        b0 = r10.b0_run(st.mkt, st.eo, st.ec, ref["rebs"])
        out[label] = dict(identical_returns=same_ret, identical_equity=same_eq,
                          cagr=r10.cagr_pct(ours["ret"], yrs), cagr_round10=r10.cagr_pct(ref["ret"], yrs),
                          b0_cagr=r10.cagr_pct(b0["ret"], yrs), months=len(ref["ret"]),
                          max_abs_diff=float(np.max(np.abs(ours["ret"] - ref["ret"]))))
        say("parity %s: identical returns %s equity %s, stress CAGR %.2f (round 10 %.2f), B0 %.2f"
            % (label, same_ret, same_eq, out[label]["cagr"], out[label]["cagr_round10"], out[label]["b0_cagr"]))
    return out


# =============================================================== commands
def cmd_parity():
    st = r10.build_study()
    out = parity(st)
    write_json("R11-parity.json", out)
    assert out["M1"]["identical_returns"] and out["M2"]["identical_returns"], "parity broken"
    assert abs(round(out["M1"]["cagr"], 2) - 20.77) < 0.006 and abs(round(out["M1"]["b0_cagr"], 1) - 27.7) < 0.06, out


def cmd_run():
    t0 = time.time()
    st = r10.build_study()
    par = parity(st)
    assert par["M1"]["identical_returns"] and par["M2"]["identical_returns"], "parity broken"
    assert abs(round(par["M1"]["cagr"], 2) - 20.77) < 0.006 and abs(round(par["M1"]["b0_cagr"], 1) - 27.7) < 0.06, par
    res = dict(item="U-standalone", built=time.strftime("%Y-%m-%d %H:%M"), seed=SEED, b1_draws=B1_DRAWS,
               b1_seed=B1_SEED, parity=par)
    holds = {}
    for label, gated in (("L1", False), ("L2", True)):
        o, _runs, h = evaluate_variant(st, gated, label)
        res[label] = o
        holds[label] = h
        say("%s headline phase %s (worst %s) gates %s" % (label, o["headline_phase"], o["worst_phase"], o["gates"]))
    res["runtime_s"] = round(time.time() - t0, 1)
    write_json("R11-rev.json", res)
    write_json("R11-holdings.json", holds)


def cmd_diag():
    """Bug hunt (written after the registered numbers were seen)."""
    from sandbox_r11_diag import run_diag
    run_diag(r10.build_study())


def cmd_holdings(label, phase):
    st = r10.build_study()
    gated = label == "L2"
    spec = Spec(every=EVERY_DEFAULT, n=N_DEFAULT, gated=gated)
    ph = {v: k for k, v in PHASE_NAME.items()}[phase]
    run = run_sched(st, spec, ph, log=True)
    d = holdings_dump(st, run, "%s_%s" % (label, phase))
    print(json.dumps(r10.jsonable(d), indent=1))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    elif cmd == "parity":
        cmd_parity()
    elif cmd == "diag":
        cmd_diag()
    elif cmd == "holdings":
        cmd_holdings(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit("usage: parity | run | diag | holdings L1|L2 a|b|c")
