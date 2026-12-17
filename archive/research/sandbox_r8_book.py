"""
sandbox_r8_book.py -- round 8 (section R of docs/BACKTEST_LOG.md): the daily
capital engine. ASCII only.

Why it exists. Rounds 1-7 tested entry filters and exits on the 556 baseline
trades. Round 8 tests how CAPITAL is used (idle cash, a crash sleeve, adds,
take-profit level), so it needs a book that marks every session, holds cash
explicitly, and can park cash in an ETF. This is that book.

It is the strict-slot, one-position-per-name book of sandbox_r4_p24.run_book
(same arithmetic, same order of operations) re-written as a daily loop, so that

  * with every feature off it reproduces run_book + mtm_and_use (final, CAGR,
    realized MDD, MtM MDD, taken) to <= 1e-9 on every window x slip x slot
    count (command `parity`, tests/test_round8_book.py);
  * an index ETF can hold the idle cash while the market gate is open
    (R8-1), with the ETF return forced to zero and every cost zero the result
    equals the base book (second parity);
  * a crash-sleeve (a basket bought at a fixed session, sold at a fixed
    session) can be funded from idle cash (R8-2).

Conventions (all inherited from run_book):
  * slot size = equity / slots, equity = cash + open stock positions AT COST
    + realized P&L (open positions are not marked up for sizing); with an ETF
    the ETF is added at its prior-close liquidation value (net of sell cost);
  * an entry fills at the OPEN of its session; cash freed by an exit on
    session d is available at the open of d+1 (strict);
  * run_book never tests cash (a slot is always filled at equity/slots, so a
    book can run a little over-committed after losses); this engine keeps that
    convention, so cash may go slightly negative. It is financed at 0% and the
    ETF is sold first to cover it. The ONLY funding test is while a crash
    sleeve is open (R8-2): a stock entry whose size exceeds cash is skipped.

ETF rules (R8-1). gate_prev[s] = the market gate as known at the close of
session s-1 (risk_on of r4_common._risk_maps). At the open of s: if the gate
is open, idle cash is bought into the ETF; if closed, the whole ETF is sold.
A stock entry at that open is paid from cash first, then by selling just
enough ETF at the same open. Costs per ETF trade: broker fee both sides,
0.1% transaction tax on sells, and (stress) 0.1% adverse price each way.
`park` < 1 keeps the rest of freshly freed cash as cash: a reserve counter
exempts that cash from later top-ups so the ETF share does not creep to 100%
(and no daily rebalancing trades are generated).

MtM equity at the close of s = cash + ETF value (net of sell cost) + stock
positions at cost + their unrealized net P&L + crash sleeve value.
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import r4_common as c                                  # noqa: E402  (chdir ROOT)
import sandbox_r4_p24 as p24                           # noqa: E402
import sandbox_r8_etf as etfmod                        # noqa: E402

g, m = c.g, c.m

FEE = p24.FEE_RATE              # 0.1425% per side, the rate the research return pays
ETF_TAX = 0.001                 # transaction tax on an ETF sale
ETF_SLIP = 0.001                # stress: adverse price on every ETF trade
BAND_ITERS = int(os.environ.get("R8_BAND_ITERS", "200"))
SLOTS3 = (3, 5, 8)
SEED = c.SEED
OUT_DIR = os.environ.get("R8_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round8", "results")


def _say(*a):
    print(*a)
    sys.stdout.flush()


jsonable = p24.jsonable


# ============================================================== environment
class Env(object):
    """Universe + calendar + market gate, one per process/cache."""

    def __init__(self, kind="research"):
        self.kind = kind
        self.U = p24.Universe(kind)
        self.cal = self.U.cal
        self.sidx = self.U.sidx
        self.n = len(self.cal)
        self.ordinal = np.array([pd.Timestamp(d).toordinal() for d in self.cal], float)
        ro, _ = c._risk_maps(self.cal)
        self.gate = np.array([bool(ro.get(d, False)) for d in self.cal], bool)
        self.gate_prev = np.concatenate([[False], self.gate[:-1]])

    def etf_arrays(self, ticker="0050.TW"):
        e = etfmod.load(ticker)
        o = e["open"].reindex(self.cal).to_numpy(float)
        cl = e["close"].reindex(self.cal).to_numpy(float)
        return o, cl


class Etf(object):
    """ETF price arrays aligned to the session calendar + the cost model."""

    def __init__(self, o, cl, gate_prev, slip=0.0, fee=FEE, tax=ETF_TAX, park=1.0):
        self.o, self.c, self.gp = o, cl, gate_prev
        self.buy = (1.0 + slip) * (1.0 + fee)
        self.sell = (1.0 - slip) * (1.0 - fee - tax)
        self.park = float(park)


class Sleeve(object):
    """A basket bought at the open of session s_e and sold at the close of
    s_x. ratio[j] = net value of one unit invested, at the close of session
    s_e + j (so ratio[-1] is the exit proceeds per unit); f = share of
    equity to invest (capped by idle cash at that open)."""

    def __init__(self, s_e, s_x, f, ratio, tag=None):
        self.s_e, self.s_x, self.f = int(s_e), int(s_x), float(f)
        self.ratio = np.asarray(ratio, float)
        assert len(self.ratio) == self.s_x - self.s_e + 1
        self.tag = tag


# ============================================================== trade table
def trade_table(U, df, mtm=None):
    """Arrays the daily loop reads, from a frame sorted (entry, rank) the way
    sandbox_r4_p24 sorts it. mtm = (mtm_s, mtm_u) overrides the per-trade
    mark-to-market paths of U (paths are keyed by the frame index label)."""
    for col in ("entry", "exit"):
        for d in set(df[col]):
            if d not in U.ordinal:
                U.ordinal[d] = pd.Timestamp(d).toordinal()
    A = p24.arrays(df, U)
    sidx = U.sidx
    es = np.array([sidx[x] for x in A["entry"]], int)
    xs = np.array([sidx[x] for x in A["exit"]], int)
    order = {}
    for i, s in enumerate(es):
        order.setdefault(int(s), []).append(i)
    ms, mu = mtm if mtm is not None else (U.mtm_s, U.mtm_u)
    return dict(es=es, xs=xs, ret=A["ret"], sid=A["sid"], lab=A["lab"], order=order,
                mtm_s=ms, mtm_u=mu, win=A["win"], raw=A["raw"],
                span=(int(A["day_s"][0]), int(A["day_s"][-1])))


def _dd(x):
    return 100.0 * float((x / np.maximum.accumulate(x) - 1.0).min())


# ================================================================== engine
def run_daily(T, slots, ordinal, per_name=True, etf=None, sleeves=(), span=None,
              evict=None, same_open_reuse=False, floor=None):
    """One daily run. T = trade_table(...). Returns a dict (see bottom).

    Round 9 hooks (BACKTEST_LOG section S); every default leaves the numbers of
    rounds 1-8 bit-identical (command `parity`, tests/test_round9_*.py):
      T["order_close"]  {session: [row, ...]} entries decided at the CLOSE of
                        that session, after the day's open entries and before
                        the day's close exits (sized by the equity at that
                        session's open); a close entry that finds no free slot
                        or a held name is silently dropped;
      T["fallback"]     {open row: close row}: the open row is skipped silently
                        when its close row was taken, otherwise it is an
                        ordinary open entry;
      evict             object with .choose(open_, s, T) -> (index into open_,
                        sell return %) or None; used only when every slot is
                        full and the name is not held (round 9, R9-2);
      same_open_reuse   every exit due on session s is settled BEFORE that
                        session's open entries (S-base diagnostic);
      floor             dict(capital, rate, min_fee): a minimum brokerage fee
                        per order, the sandbox_r4_p24.run_book formula.
    """
    es, xs, ret, sid = T["es"], T["xs"], T["ret"], T["sid"]
    order = T["order"]
    order_close = T.get("order_close")
    fallback = T.get("fallback")
    taken_set = set()
    evicted = {}
    ev_log = []
    n_events = 0
    rets_eff = []
    s0, s1 = span if span is not None else T["span"]
    L = s1 - s0 + 1
    cash, units, reserve, osum, slcost = 1.0, 0.0, 0.0, 0.0, 0.0
    open_ = []
    sl_open = []
    taken, sizes = [], []
    skip_slot = skip_name = skip_fund = 0
    bought = sold = 0.0
    cash_a = np.empty(L)
    units_a = np.empty(L)
    commit_a = np.empty(L)
    sl_unreal = np.zeros(L)
    sl_by_s = {sv.s_e: sv for sv in sleeves}
    sleeve_log = []
    if etf is not None:
        e_o, e_c, e_gp, e_buy, e_sell, e_park = etf.o, etf.c, etf.gp, etf.buy, etf.sell, etf.park
    for s in range(s0, s1 + 1):
        # ------------------------------------------------------------ open
        if same_open_reuse and open_:
            still = []
            for po in open_:
                if po[0] <= s:
                    cash += po[2] * (1.0 + po[1] / 100.0)
                    osum -= po[2]
                else:
                    still.append(po)
            open_ = still
            if not open_:
                osum = 0.0
        if etf is not None and units > 0.0:
            eq0 = cash + osum + slcost + units * e_c[s - 1] * e_sell
        else:
            eq0 = cash + osum + slcost
        sv = sl_by_s.get(s)
        if sv is not None:
            notional = min(sv.f * eq0, max(cash, 0.0))
            if notional > 1e-12:
                cash -= notional
                slcost += notional
                sl_open.append([sv.s_x, notional, sv.ratio[-1]])
                hi = min(sv.s_x, s1 + 1)
                sl_unreal[s - s0:hi - s0] += notional * (sv.ratio[:hi - s] - 1.0)
            sleeve_log.append(dict(tag=sv.tag, s_e=sv.s_e, s_x=sv.s_x, f=sv.f,
                                   notional=notional, eq0=eq0,
                                   pct_equity=100.0 * notional / eq0 if eq0 else 0.0))
        lst = order.get(s)
        if lst:
            size = eq0 / slots
            for i in lst:
                if fallback is not None:
                    ci = fallback.get(i)
                    if ci is not None and ci in taken_set:
                        continue
                if len(open_) >= slots:
                    held_full = per_name and any(po[3] == sid[i] for po in open_)
                    if not held_full:
                        n_events += 1
                    pick = None
                    if evict is not None and not held_full:
                        pick = evict.choose(open_, s, T)
                    if pick is None:
                        skip_slot += 1
                        continue
                    k_out, ret_out = pick
                    po = open_.pop(k_out)
                    cash += po[2] * (1.0 + ret_out / 100.0)
                    osum -= po[2]
                    if not open_:
                        osum = 0.0
                    evicted[po[4]] = s
                    ev_log.append(dict(out=po[4], inn=i, s=s, size=po[2], ret_out=ret_out))
                if per_name:
                    held = False
                    for po in open_:
                        if po[3] == sid[i]:
                            held = True
                            break
                    if held:
                        skip_name += 1
                        continue
                if sl_open and cash < size * (1.0 - 1e-9):
                    skip_fund += 1
                    continue
                if etf is not None and units > 0.0 and cash < size:
                    need = size - cash
                    u_need = need / (e_o[s] * e_sell)
                    if u_need >= units:
                        cash += units * e_o[s] * e_sell
                        sold += units * e_o[s] * e_sell
                        units = 0.0
                    else:
                        cash += need
                        sold += need
                        units -= u_need
                cash -= size
                osum += size
                r_i = ret[i]
                if floor is not None:
                    notional = floor["capital"] * size
                    xb = max(0.0, floor["min_fee"] - floor["rate"] * notional)
                    xq = max(0.0, floor["min_fee"] - floor["rate"] * notional * (1.0 + r_i / 100.0))
                    r_i = r_i - 100.0 * (xb + xq) / notional
                open_.append([xs[i], r_i, size, sid[i], i])
                taken.append(i)
                taken_set.add(i)
                rets_eff.append(r_i)
                sizes.append(size)
        if etf is not None:
            if e_gp[s]:
                if cash < -1e-12 and units > 0.0:
                    # the book is over-committed (run_book convention): cover
                    # the overdraft from the ETF first
                    u_need = -cash / (e_o[s] * e_sell)
                    if u_need >= units:
                        cash += units * e_o[s] * e_sell
                        sold += units * e_o[s] * e_sell
                        units = 0.0
                    else:
                        sold += -cash
                        cash = 0.0
                        units -= u_need
                if cash > 1e-12:
                    reserve = min(reserve, cash)
                    free = cash - reserve
                    if free > 1e-12:
                        amt = e_park * free
                        reserve += free - amt
                        cash -= amt
                        bought += amt
                        units += amt / (e_o[s] * e_buy)
                else:
                    reserve = 0.0
            else:
                if units > 0.0:
                    cash += units * e_o[s] * e_sell
                    sold += units * e_o[s] * e_sell
                    units = 0.0
                reserve = 0.0
        # ------------------------------------------- close entries (round 9)
        if order_close:
            lc = order_close.get(s)
            if lc:
                size = eq0 / slots
                for i in lc:
                    if len(open_) >= slots:
                        continue
                    if per_name and any(po[3] == sid[i] for po in open_):
                        continue
                    cash -= size
                    osum += size
                    r_i = ret[i]
                    if floor is not None:
                        notional = floor["capital"] * size
                        xb = max(0.0, floor["min_fee"] - floor["rate"] * notional)
                        xq = max(0.0, floor["min_fee"] - floor["rate"] * notional * (1.0 + r_i / 100.0))
                        r_i = r_i - 100.0 * (xb + xq) / notional
                    open_.append([xs[i], r_i, size, sid[i], i])
                    taken.append(i)
                    taken_set.add(i)
                    rets_eff.append(r_i)
                    sizes.append(size)
        # ----------------------------------------------------------- close
        if open_:
            still = []
            for po in open_:
                if po[0] <= s:
                    cash += po[2] * (1.0 + po[1] / 100.0)
                    osum -= po[2]
                else:
                    still.append(po)
            open_ = still
            if not open_:
                osum = 0.0
        if sl_open:
            still = []
            for so in sl_open:
                if so[0] <= s:
                    cash += so[1] * so[2]
                    slcost -= so[1]
                else:
                    still.append(so)
            sl_open = still
            if not sl_open:
                slcost = 0.0
        k = s - s0
        cash_a[k], units_a[k], commit_a[k] = cash, units, osum + slcost
    # ---------------------------------------------------------- post-loop
    ks = np.arange(s0, s1 + 1)
    if etf is not None:
        etf_val = np.where(units_a > 0.0, units_a * np.nan_to_num(etf.c[s0:s1 + 1]) * etf.sell, 0.0)
    else:
        etf_val = np.zeros(L)
    tk = np.array(taken, int)
    unreal = np.zeros(L)
    if len(tk):
        labs = T["lab"][tk]
        if evicted:
            # an evicted position is marked only up to the close before the sale
            parts_s, parts_w = [], []
            for i_row, l, sz in zip(tk, labs, sizes):
                ms_l, mu_l = T["mtm_s"][l], T["mtm_u"][l]
                cut = evicted.get(int(i_row))
                if cut is not None:
                    keep = ms_l < cut
                    ms_l, mu_l = ms_l[keep], mu_l[keep]
                parts_s.append(ms_l)
                parts_w.append(mu_l * (sz / 100.0))
            ss = np.concatenate(parts_s) - s0
            ww = np.concatenate(parts_w)
        else:
            ss = np.concatenate([T["mtm_s"][l] for l in labs]) - s0
            ww = np.concatenate([T["mtm_u"][l] * (sz / 100.0) for l, sz in zip(labs, sizes)])
        ok = (ss >= 0) & (ss < L)
        unreal = np.bincount(ss[ok], weights=ww[ok], minlength=L)[:L]
    real = cash_a + etf_val + commit_a
    eq = real + unreal + sl_unreal
    yrs = (ordinal[s1] - ordinal[s0]) / 365.25
    final = float(eq[-1])
    cagr = 100.0 * (final ** (1.0 / yrs) - 1.0) if final > 0 else -100.0
    mdd_mtm = _dd(eq)
    return dict(final=final, cagr=cagr, mdd=_dd(real), mdd_mtm=mdd_mtm,
                calmar=cagr / abs(mdd_mtm) if mdd_mtm else np.nan,
                taken=tk, sizes=np.array(sizes), skip_slot=skip_slot, skip_name=skip_name,
                skip_fund=skip_fund, eq=eq, real=real, s0=s0, s1=s1, sleeves=sleeve_log,
                units_end=float(units_a[-1]), yrs=yrs, etf_val=etf_val, cash=cash_a,
                etf_bought=bought, etf_sold=sold, n_events=n_events, ev_log=ev_log,
                evicted=evicted, rets=np.array(rets_eff))


def empty_table(span):
    """A trade table with no trades (an ETF-only or sleeve-only run)."""
    return dict(es=np.zeros(0, int), xs=np.zeros(0, int), ret=np.zeros(0), sid=np.zeros(0, str),
                lab=np.zeros(0, int), order={}, mtm_s={}, mtm_u={}, win=np.zeros(0, str),
                raw=np.zeros(0), span=span)


def yearly_mtm(env, run):
    """Calendar-year returns (%) of the MtM equity curve of a run; the first
    year is measured from 1.0 at the first open."""
    dates = pd.to_datetime([env.cal[s] for s in range(run["s0"], run["s1"] + 1)])
    ser = pd.Series(run["eq"], index=dates)
    ye = ser.resample("YE").last()
    out, prev = {}, 1.0
    for k, v in ye.items():
        out[str(k.year)] = 100.0 * (v / prev - 1.0)
        prev = v
    return out


# ================================================================== parity
def _frame_table(env, slip, scope, order=None):
    df = env.U.frame(slip, scope)
    if order is None:
        df = df.sort_values(["entry", "rank"])
    else:
        df = df.loc[order]
    return df


def cmd_parity(env, slots=(1, 2, 3, 4, 5, 6, 8, 10, 20), n_shuffles=3):
    """The daily engine with every feature off == p24.run_book + mtm_and_use
    (final, cagr, mdd, mdd_mtm, taken); and with an ETF whose return is zero
    and whose costs are zero == the base book. Max abs diff must be <= 1e-9."""
    U = env.U
    worst = 0.0
    worst_etf = 0.0
    n = 0
    z = np.ones(env.n)
    zero_etf = Etf(z, z, env.gate_prev, slip=0.0, fee=0.0, tax=0.0, park=1.0)
    always = Etf(z, z, np.ones(env.n, bool), slip=0.0, fee=0.0, tax=0.0, park=1.0)
    rng = np.random.default_rng(SEED)
    for scope in ("ALL",) + tuple(c.WINDOWS):
        base0 = U.frame(0.0, scope)
        orders = [None] + [base0.assign(rank=pd.Series(rng.random(len(base0)), index=base0.index))
                           .sort_values(["entry", "rank"]).index for _ in range(n_shuffles)]
        for order in orders:
            for slip in p24.SLIPS:
                df = _frame_table(env, slip, scope, order)
                A = p24.arrays(df, U)
                T = trade_table(U, df)
                for per_name in (False, True):
                    for k in slots:
                        ref = p24.run_book(A, k, "strict", per_name=per_name)
                        mu = p24.mtm_and_use(U, A, ref, k)
                        mine = run_daily(T, k, env.ordinal, per_name=per_name)
                        assert list(ref["taken"]) == list(mine["taken"]), (scope, slip, k, per_name)
                        for a, b in ((ref["final"], mine["final"]), (ref["cagr"], mine["cagr"]),
                                     (ref["mdd"], mine["mdd"]), (mu["mdd_mtm"], mine["mdd_mtm"])):
                            worst = max(worst, abs(float(a) - float(b)))
                        for e_cfg in (zero_etf, always):
                            r2 = run_daily(T, k, env.ordinal, per_name=per_name, etf=e_cfg)
                            assert list(ref["taken"]) == list(r2["taken"]), ("etf", scope, slip, k)
                            for a, b in ((ref["final"], r2["final"]), (ref["cagr"], r2["cagr"]),
                                         (mu["mdd_mtm"], r2["mdd_mtm"])):
                                worst_etf = max(worst_etf, abs(float(a) - float(b)))
                        n += 1
    assert worst <= 1e-9, worst
    assert worst_etf <= 1e-9, worst_etf
    _say("parity: daily engine == p24.run_book + mtm_and_use on %d runs (max |diff| %.2e); "
         "zero-return zero-cost ETF overlay == base book (max |diff| %.2e)"
         % (n, worst, worst_etf))
    return dict(runs=n, max_abs_diff=worst, etf_zero_max_abs_diff=worst_etf,
                scopes=["ALL", "REC", "OLD"], slips=list(p24.SLIPS), slots=list(slots),
                shuffles=n_shuffles, variants=["base", "name"])


# =========================================================== band helpers
def shuffled_orders(env, scope, iters, seed=SEED):
    """The same-day-order shuffles of sandbox_r4_p24.bands (same seed, same
    key construction), as index orders over the scope's frame."""
    base0 = env.U.frame(0.0, scope)
    rng = np.random.default_rng(seed)
    for _ in range(iters):
        key = pd.Series(rng.random(len(base0)), index=base0.index)
        yield base0.assign(rank=key).sort_values(["entry", "rank"]).index


def pct3(a):
    q = np.percentile(np.asarray(a, float), [10, 50, 90])
    return dict(p10=float(q[0]), p50=float(q[1]), p90=float(q[2]))


def describe_pair(a, b):
    """a, b: per-draw arrays (candidate, base) of one metric. Paired stats."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    d = a - b
    return dict(cand=pct3(a), base=pct3(b), d=pct3(d),
                share_pos=100.0 * float((d > 1e-12).mean()),
                share_neg=100.0 * float((d < -1e-12).mean()))


# ============================================================ gate report
def report_variant(base0, cand0, base_s, cand_s):
    """The seven win-rate gates (no plateau, no removed bucket: gate 7 is
    'not applicable' = pass) and the K.2 money gates for a PLAN VARIANT: same
    trades, different returns, as sandbox_money.report / r4_common.
    report_filter score them. base0/cand0 slip-0 frames, base_s/cand_s the
    SLIP-stress frames, all row-aligned. Returns dict per window + flags."""
    if len(base0) != len(cand0) or (base0["sig"].to_numpy() != cand0["sig"].to_numpy()).any():
        raise ValueError("base and candidate must be the same trades in order")
    out = dict(windows={})
    seven, money_ok = True, True
    for w in c.WINDOWS:
        wm = c.wmask(base0, w)
        bw, kw = base0[wm], cand0[wm]
        sb, sk = c.stats(bw), c.stats(kw)
        blw, bkw = c.boot_lo(bw, "win"), c.boot_lo(kw, "win")
        blm, bkm = c.boot_lo(bw, "mean"), c.boot_lo(kw, "mean")
        order = np.argsort(bw["sig"].to_numpy(), kind="mergesort")
        h = len(bw) // 2
        hb = [c.stats(bw.iloc[order[:h]]), c.stats(bw.iloc[order[h:]])]
        hk = [c.stats(kw.iloc[order[:h]]), c.stats(kw.iloc[order[h:]])]
        qs = c.quarters(kw, bw)
        lo, hi = m.paired_dmean(bw, kw)
        sbs, sks = c.stats(base_s[wm]), c.stats(cand_s[wm])
        g1 = sk["win"] >= sb["win"]
        g2 = bkw >= blw
        g3 = all(hk[i]["win"] >= hb[i]["win"] for i in (0, 1))
        g4 = qs["win"][0] >= qs["win"][1] - 1
        g6 = sks["win"] >= sbs["win"]
        k_mean = sk["mean"] > sb["mean"]
        k_win = sk["win"] >= sb["win"] - 1.0
        k_boot = bkm >= blm
        k_halves = all(hk[i]["mean"] >= hb[i]["mean"] for i in (0, 1))
        k_q = qs["mean"][0] >= 0.8 * qs["mean"][1]
        k_ci = lo > 0
        k_slip = sks["mean"] > sbs["mean"]
        gates = dict(win=bool(g1), bootlo=bool(g2), halves=bool(g3), quarters=bool(g4),
                     slip=bool(g6), bucket=True)
        mg = dict(mean=bool(k_mean), win1pp=bool(k_win), bootmean=bool(k_boot),
                  halves=bool(k_halves), quarters80=bool(k_q), ci=bool(k_ci), slip=bool(k_slip))
        out["windows"][w] = dict(
            base=sb, cand=sk, boot_win=(bkw, blw), boot_mean=(bkm, blm), halves_base=hb,
            halves_cand=hk, quarters=qs, diff_ci=(lo, hi), slip_base=sbs, slip_cand=sks,
            dmean=sk["mean"] - sb["mean"], dmean_stress=sks["mean"] - sbs["mean"],
            gates=gates, money_gates=mg)
        seven = seven and all(gates.values())
        money_ok = money_ok and all(mg.values())
    out["seven_ok"] = bool(seven)
    out["money_ok"] = bool(money_ok)
    out["gates_ok"] = bool(seven and money_ok)
    return out


def write_json(name, obj):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(jsonable(obj), f, indent=1)
    _say("wrote %s" % path)
    return path


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "parity"
    if cmd == "parity":
        t0 = time.time()
        env = Env("research")
        res = cmd_parity(env)
        res["runtime_s"] = round(time.time() - t0, 1)
        write_json("R8-parity.json", res)
    else:
        raise SystemExit("usage: parity")
