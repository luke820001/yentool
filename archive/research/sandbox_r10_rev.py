"""
sandbox_r10_rev.py -- round 10 (section T of docs/BACKTEST_LOG.md): a monthly-
revenue momentum sleeve as a stand-alone portfolio, against 0050 (B0) and
against random picks from the same eligible universe (B1). ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section T.0 (committed before any
return statistic of this file existed); definitions are frozen there.

What this file is:
  * Revenue    whole-market monthly revenue (data/research_revenue.db) as
               month x stock arrays; the three-leg signal and the rank key;
  * Market     daily bars (research_prices.db, ADJUSTED prices) as session x
               stock arrays; eligibility (bar, liquidity, price, revenue rows);
  * rebalance_session   the information-timing rule: month m revenue is known
               after the 10th calendar day of month m+1, rebalance = open of
               the first session strictly after the 10th;
  * simulate   the equal-weight sleeve: costs only on changes of holdings,
               survivors neither sold nor re-weighted, missing-bar exits,
               a gate (M2) that turns the sleeve into cash;
  * benchmarks B0 (0050 open to open) and B1 (random picks, same simulator);
  * the gates T1-T6 and the per-year / neighbour tables.

Nothing under scanner/, mobile/, config/ or tools/ is read or changed. The
combined book (T7, T8) lives in sandbox_r10_book.py.

Commands (run with PYTHONDONTWRITEBYTECODE=1):
  python archive/research/sandbox_r10_rev.py run      # R10-rev.json, R10-picks.json
  python archive/research/sandbox_r10_rev.py diag     # R10-diag.json (bug hunt)
  python archive/research/sandbox_r10_rev.py names 2023-05   # one month's picks
"""
import json
import os
import sqlite3
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)

PRICES_DB = os.path.join(ROOT, "data", "research_prices.db")
REVENUE_DB = os.path.join(ROOT, "data", "research_revenue.db")
TAIEX_CSV = os.path.join(ROOT, "data", "research_taiex.csv")
ETF_CSV = os.path.join(ROOT, "data", "research_etf.csv")

OUT_DIR = os.environ.get("R10_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round10", "results")

SEED = 7
FEE = 0.001425            # broker fee per side
TAX = 0.003               # stock transaction tax on a sale
SLIP = 0.005              # stress: adverse price on every fill
ETF_TAX = 0.001
ETF_SLIP = 0.001

CAL_MIN_SIDS = 300        # a session = at least this many sids traded
MIN_TV = 30.0e6           # 20-session average traded value, NT$
MIN_TV_BARS = 15          # bars needed inside the 20-session window
MIN_CLOSE = 10.0
OTC_FROM = "2020-03-25"   # first session on which OTC prices are whole-market
FIRST_YM = "2019-02"      # first rebalance month
H1_LAST_YM = "2022-12"    # H1 = rebalance months <= this
N_DEFAULT = 10
THR_DEFAULT = 0.20
B1_DRAWS = 200
B1_SEED = SEED + 1010
BOOT_ITERS = 5000


def say(*a):
    print(*a)
    sys.stdout.flush()


def jsonable(o):
    if isinstance(o, dict):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return jsonable(o.tolist())
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return o


def write_json(name, obj):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(jsonable(obj), f, indent=1)
    say("wrote %s" % path)
    return path


# =================================================================== months
def ym_int(ym):
    """'YYYY-MM' -> y*12 + (m-1)."""
    return int(ym[:4]) * 12 + int(ym[5:7]) - 1


def ym_str(i):
    return "%04d-%02d" % (i // 12, i % 12 + 1)


def prev_ym(ym):
    return ym_str(ym_int(ym) - 1)


def rebalance_session(cal, ym):
    """Information timing. The revenue of month m is treated as known after the
    10th calendar day of month m+1; the rebalance of calendar month ym (= m+1)
    is the first session strictly after the 10th of ym. cal = sorted list of
    'YYYY-MM-DD'. Returns the session index, or None if the calendar ends."""
    cutoff = "%s-10" % ym
    lo, hi = 0, len(cal)
    while lo < hi:
        mid = (lo + hi) // 2
        if cal[mid] > cutoff:
            hi = mid
        else:
            lo = mid + 1
    return lo if lo < len(cal) else None


def rebalance_plan(cal, first_ym=FIRST_YM, last_data_session=None):
    """[(ym, session)] of every rebalance from first_ym on whose holding month
    completes inside the data: the last entry is the END boundary (the next
    rebalance open), so n rebalances need n+1 entries. Returns
    (list of (ym, session))."""
    out = []
    i = ym_int(first_ym)
    last = len(cal) - 1 if last_data_session is None else last_data_session
    while True:
        s = rebalance_session(cal, ym_str(i))
        if s is None or s > last:
            break
        out.append((ym_str(i), s))
        i += 1
    return out


# ================================================================== revenue
class Revenue(object):
    """Monthly revenue as arrays. months = sorted list of 'YYYY-MM', sids =
    list of ids, REV / RLY = (months x stocks) of the month's own page: `rev`
    and `rev_ly` (same month a year earlier). NaN = no row. The extended
    series X (months - 12 .. months) fills only the 12 months before the first
    row, from the first year's rev_ly (those pages were published before any
    rebalance; a missing row inside the store is never back-filled)."""

    def __init__(self, months, sids, REV, RLY):
        self.months = list(months)
        self.sids = list(sids)
        self.REV = np.asarray(REV, float)
        self.RLY = np.asarray(RLY, float)
        self.mi0 = ym_int(self.months[0])
        for k, m in enumerate(self.months):
            assert ym_int(m) == self.mi0 + k, "months must be consecutive"
        M, N = self.REV.shape
        X = np.full((M + 12, N), np.nan)
        X[12:] = self.REV
        X[:12] = self.RLY[:12]
        # a missing row inside the store stays missing: filling it from a
        # LATER page's rev_ly would read a figure published after the
        # rebalance (look-ahead), so the legs that need it simply fail
        self.X = X
        with np.errstate(divide="ignore", invalid="ignore"):
            ok = np.isfinite(self.REV) & np.isfinite(self.RLY) & (self.RLY > 0)
            self.YOY = np.where(ok, self.REV / self.RLY - 1.0, np.nan)
        S3 = np.full((M + 12, N), np.nan)
        S3[2:] = X[2:] + X[1:-1] + X[:-2]
        self.S3 = S3
        SLY = np.full((M, N), np.nan)
        SLY[2:] = self.RLY[2:] + self.RLY[1:-1] + self.RLY[:-2]
        okly = np.zeros((M, N), bool)
        okly[2:] = (self.RLY[2:] > 0) & (self.RLY[1:-1] > 0) & (self.RLY[:-2] > 0)
        self.SLY3 = np.where(okly, SLY, np.nan)

    @classmethod
    def from_frame(cls, df, months=None, sids=None):
        """df columns: ym, stock_id, rev, rev_ly."""
        if months is None:
            lo, hi = ym_int(df["ym"].min()), ym_int(df["ym"].max())
            months = [ym_str(i) for i in range(lo, hi + 1)]
        if sids is None:
            sids = sorted(df["stock_id"].unique())
        mi = {m: k for k, m in enumerate(months)}
        si = {s: k for k, s in enumerate(sids)}
        REV = np.full((len(months), len(sids)), np.nan)
        RLY = np.full((len(months), len(sids)), np.nan)
        j = df["ym"].map(mi).to_numpy()
        i = df["stock_id"].map(si).to_numpy()
        ok = ~(pd.isna(j) | pd.isna(i))
        REV[j[ok].astype(int), i[ok].astype(int)] = df["rev"].to_numpy(float)[ok]
        RLY[j[ok].astype(int), i[ok].astype(int)] = df["rev_ly"].to_numpy(float)[ok]
        return cls(months, sids, REV, RLY)

    def index(self, ym):
        return ym_int(ym) - self.mi0

    def signal(self, ym_known, thr=THR_DEFAULT):
        """The three legs for revenue month `ym_known` (the latest month known
        at the rebalance). Only months <= ym_known are read. Returns dict of
        per-stock arrays: yoy, yoy_prev, s3, yoy3, leg1, leg2, leg3, qual, rows_ok
        (rows_ok: the month, the month before and both year-earlier months are
        present, the eligibility requirement)."""
        j = self.index(ym_known)
        if j < 1 or j >= len(self.months):
            raise ValueError("revenue month %s outside the store" % ym_known)
        e = j + 12
        yoy, yoy_prev = self.YOY[j], self.YOY[j - 1]
        s3 = self.S3[e]
        with np.errstate(invalid="ignore", divide="ignore"):
            leg1 = yoy > thr
            win = self.S3[e - 11:e + 1]
            full = np.isfinite(win).all(axis=0)
            leg2 = full & (s3 >= np.where(full, win.max(axis=0), np.inf))
            leg3 = np.isfinite(yoy_prev) & (yoy > yoy_prev)
            yoy3 = s3 / self.SLY3[j] - 1.0
        rows_ok = (np.isfinite(self.REV[j]) & np.isfinite(self.REV[j - 1])
                   & (self.RLY[j] > 0) & (self.RLY[j - 1] > 0))
        qual = leg1 & leg2 & leg3 & np.isfinite(yoy3) & rows_ok
        return dict(yoy=yoy, yoy_prev=yoy_prev, s3=s3, yoy3=yoy3, leg1=leg1, leg2=leg2,
                    leg3=leg3, qual=qual, rows_ok=rows_ok)


def rank_picks(sig, eligible, n, thr=None):
    """Qualifiers that are eligible, best first: rank key yoy3 descending,
    ties by smaller stock id (column order = sorted ids, so lower index first),
    top n. `eligible` = bool array over stocks."""
    ok = np.flatnonzero(sig["qual"] & eligible)
    if not len(ok):
        return []
    key = sig["yoy3"][ok]
    order = np.lexsort((ok, -key))
    return [int(x) for x in ok[order][:n]]


# =================================================================== market
class Market(object):
    """Session x stock arrays. OPEN / CLOSE / VOL (shares) are NaN where the
    stock has no bar (no row, or Volume_Lot = 0). CLOSEF = last close carried
    forward (marks halted names). LAST[i] = last session with a bar (-1 never).
    board[i] in {'TSE', 'OTC'}."""

    def __init__(self, cal, sids, OPEN, CLOSE, VOL, board):
        self.cal = list(cal)
        self.sids = list(sids)
        self.OPEN = np.asarray(OPEN, float)
        self.CLOSE = np.asarray(CLOSE, float)
        self.VOL = np.asarray(VOL, float)
        self.board = np.asarray(board)
        T, N = self.OPEN.shape
        self.T, self.N = T, N
        self.HAS = (np.isfinite(self.OPEN) & np.isfinite(self.CLOSE) & (self.OPEN > 0)
                    & (self.CLOSE > 0) & np.isfinite(self.VOL) & (self.VOL > 0))
        self.OPEN = np.where(self.HAS, self.OPEN, np.nan)
        self.CLOSE = np.where(self.HAS, self.CLOSE, np.nan)
        cf = pd.DataFrame(self.CLOSE).ffill().to_numpy()
        self.CLOSEF = cf
        last = np.full(N, -1, int)
        for i in range(N):
            nz = np.flatnonzero(self.HAS[:, i])
            if len(nz):
                last[i] = nz[-1]
        self.LAST = last
        tv = np.where(self.HAS, self.CLOSE * self.VOL, 0.0)
        self._cs = np.vstack([np.zeros((1, N)), np.cumsum(tv, axis=0)])
        self._cc = np.vstack([np.zeros((1, N), int), np.cumsum(self.HAS.astype(int), axis=0)])
        self.ordinal = np.array([pd.Timestamp(d).toordinal() for d in self.cal], float)
        self.sidx = {d: k for k, d in enumerate(self.cal)}

    def avg_tv(self, r):
        """20-session average traded value over sessions r-20 .. r-1 and the
        number of bars in that window."""
        lo = max(r - 20, 0)
        s = self._cs[r] - self._cs[lo]
        n = self._cc[r] - self._cc[lo]
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(n > 0, s / np.maximum(n, 1), 0.0), n

    def eligible_price(self, r, otc_from=OTC_FROM):
        """Price-side eligibility at the open of session r: a bar on r, the
        20-session average traded value (sessions before r) >= MIN_TV from at
        least MIN_TV_BARS bars, the previous session's close >= MIN_CLOSE;
        OTC names only from OTC_FROM."""
        if r < 1:
            return np.zeros(self.N, bool)
        tv, n = self.avg_tv(r)
        ok = self.HAS[r] & (tv >= MIN_TV) & (n >= MIN_TV_BARS)
        prev = self.CLOSEF[r - 1]
        ok &= np.isfinite(prev) & (prev >= MIN_CLOSE)
        if otc_from is not None and self.cal[r] < otc_from:
            ok &= (self.board != "OTC")
        return ok

    def next_bar(self, i, r):
        """First session > r on which stock i has a bar, or None."""
        t = r + 1
        while t < self.T:
            if self.HAS[t, i]:
                return t
            t += 1
        return None


def risk_on_from_closes(cal, tw_dates, tw_close):
    """The scanner's own market gate as r4_common._risk_maps builds it: TAIEX
    close > 20-session mean and > 60-session mean, computed over the TAIEX
    rows that are research sessions. Returns (risk_on, defined) as bool arrays
    over cal; `defined` is False before the 60th row (the gate is then False
    in r4_common, which M2 must not read as 'closed')."""
    calset = {d: k for k, d in enumerate(cal)}
    rows = [(d, c) for d, c in zip(tw_dates, tw_close) if d in calset]
    s = pd.Series([c for _d, c in rows], dtype=float)
    ma20 = s.rolling(20).mean()
    ma60 = s.rolling(60).mean()
    ro = ((s > ma20) & (s > ma60)).to_numpy()
    df = np.isfinite(ma60.to_numpy())
    risk = np.zeros(len(cal), bool)
    defined = np.zeros(len(cal), bool)
    for (d, _c), a, b in zip(rows, ro, df):
        k = calset[d]
        risk[k] = bool(a)
        defined[k] = bool(b)
    return risk, defined


# ============================================================== simulation
def simulate(mkt, rebs, picks, slip=SLIP, n_slots=N_DEFAULT, daily=True, dead_loss=0.0,
             fee=FEE, tax=TAX, log=False):
    """Equal-weight sleeve over consecutive months.

    rebs  = K+1 session indices (rebalance opens; the last is the END
            boundary: nothing is traded there, only the equity is read);
    picks = K lists of stock columns to hold during month k (empty = cash).

    Per rebalance r (open): equity P = cash + holdings at the open (a name with
    no bar is marked at its last close); names not in the new list are sold at
    the open (no bar: at the next open that has one; no bar ever again: at the
    last close, times (1 - dead_loss)); names already held and still wanted are
    left alone (not re-weighted); new names get min(P / n_slots, cash / n_new).
    Costs apply only to the fills that happen: buy price x (1 + slip) x
    (1 + fee), sell price x (1 - slip) x (1 - fee - tax).

    Returns dict(P (K+1 pre-trade equities, P[0] = 1), ret (K), eq (daily
    close equity over sessions rebs[0]..rebs[K]-1, NaN outside; None when
    daily=False), turnover/counts per month, events (if log)).
    """
    K = len(rebs) - 1
    assert len(picks) == K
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
    traded = np.zeros(K)
    eq = np.full(mkt.T, np.nan) if daily else None
    events = [] if log else None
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
        target = list(picks[k])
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
                turnover=traded / P[:-1], events=events, rebs=list(rebs), picks=[list(p) for p in picks])


# ============================================================= statistics
def years_between(mkt, a_sess, b_sess):
    return (mkt.ordinal[b_sess] - mkt.ordinal[a_sess]) / 365.25


def cagr_pct(rets, yrs):
    g = float(np.prod(1.0 + np.asarray(rets, float)))
    if g <= 0 or yrs <= 0:
        return -100.0
    return 100.0 * (g ** (1.0 / yrs) - 1.0)


def mdd_pct(x):
    x = np.asarray(x, float)
    return 100.0 * float((x / np.maximum.accumulate(x) - 1.0).min())


def half_slices(yms, h1_last=H1_LAST_YM):
    """Month index ranges of H1 / H2 (by rebalance month)."""
    k1 = sum(1 for y in yms if y <= h1_last)
    return {"H1": (0, k1), "H2": (k1, len(yms)), "ALL": (0, len(yms))}


def period_stats(mkt, rebs, yms, a, b, ret, eq):
    """CAGR / MtM MDD of months a..b-1 of a run. eq = daily close equity of
    the run (None -> no MDD); the curve of the slice is rescaled to start at
    the pre-trade equity of month a."""
    if b <= a:
        return dict(n=0, cagr=None, mdd=None, total=None)
    yrs = years_between(mkt, rebs[a], rebs[b])
    out = dict(n=b - a, cagr=cagr_pct(ret[a:b], yrs), years=yrs,
               total=float(np.prod(1.0 + ret[a:b])), first=yms[a], last=yms[b - 1])
    if eq is not None:
        seg = eq[rebs[a]:rebs[b]]
        P0 = 1.0 if a == 0 else float(np.prod(1.0 + ret[:a]))
        curve = np.concatenate([[P0], seg]) / P0
        out["mdd"] = mdd_pct(curve)
    else:
        out["mdd"] = None
    return out


def b0_run(mkt, etf_open, etf_close, rebs):
    """0050 held over the same calendar, open to open, no costs. Returns
    (ret (K), eq (daily close equity over rebs[0]..rebs[K]-1, 1.0 at the first
    open))."""
    o = np.array([etf_open[r] for r in rebs])
    ret = o[1:] / o[:-1] - 1.0
    eq = np.full(mkt.T, np.nan)
    base = o[0]
    for k in range(len(rebs) - 1):
        eq[rebs[k]:rebs[k + 1]] = etf_close[rebs[k]:rebs[k + 1]] / base
    return dict(ret=ret, eq=eq, P=o / o[0])


def paired_boot_mean(x, iters=BOOT_ITERS, seed=SEED):
    x = np.asarray(x, float)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(x), (iters, len(x)))
    m = x[idx].mean(axis=1)
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def per_year_excess(yms, ret, ret_b0):
    """Sum of ln(1+sleeve) - ln(1+B0) by the calendar year of the rebalance."""
    d = np.log1p(np.asarray(ret, float)) - np.log1p(np.asarray(ret_b0, float))
    out = {}
    for y, v in zip(yms, d):
        out[y[:4]] = out.get(y[:4], 0.0) + float(v)
    return out


def year_returns(yms, ret):
    out = {}
    for y, v in zip(yms, ret):
        out[y[:4]] = out.get(y[:4], 1.0) * (1.0 + float(v))
    return {y: 100.0 * (v - 1.0) for y, v in out.items()}


# ============================================================== data load
def trade_calendar_from_db():
    con = sqlite3.connect("file:%s?mode=ro" % PRICES_DB, uri=True)
    try:
        d = pd.read_sql("SELECT date, SUM(Volume_Lot > 0) AS nv FROM data GROUP BY date", con)
    finally:
        con.close()
    d["date"] = d["date"].astype(str).str.slice(0, 10)
    return sorted(d.loc[d["nv"] >= CAL_MIN_SIDS, "date"].unique())


def load_revenue():
    con = sqlite3.connect("file:%s?mode=ro" % REVENUE_DB, uri=True)
    try:
        df = pd.read_sql("SELECT board, ym, stock_id, rev, rev_ly FROM revenue", con)
    finally:
        con.close()
    df = df[df["stock_id"].str.fullmatch(r"\d{4}") & ~df["stock_id"].str.startswith("91")
            & ~df["stock_id"].str.startswith("00")]
    board = df.drop_duplicates("stock_id").set_index("stock_id")["board"]
    sids = sorted(board.index)
    rev = Revenue.from_frame(df, sids=sids)
    return rev, board.reindex(sids).to_numpy()


def load_market(cal, sids, board):
    con = sqlite3.connect("file:%s?mode=ro" % PRICES_DB, uri=True)
    try:
        df = pd.read_sql("SELECT date, stock_id, open, close, volume_share, Volume_Lot FROM data "
                         "WHERE Volume_Lot > 0", con)
    finally:
        con.close()
    df["date"] = df["date"].astype(str).str.slice(0, 10)
    sidx = {d: k for k, d in enumerate(cal)}
    cix = {s: k for k, s in enumerate(sids)}
    t = df["date"].map(sidx)
    i = df["stock_id"].astype(str).map(cix)
    ok = t.notna() & i.notna()
    df, t, i = df[ok], t[ok].to_numpy(int), i[ok].to_numpy(int)
    T, N = len(cal), len(sids)
    O = np.full((T, N), np.nan)
    C = np.full((T, N), np.nan)
    V = np.full((T, N), np.nan)
    O[t, i] = pd.to_numeric(df["open"], errors="coerce").to_numpy(float)
    C[t, i] = pd.to_numeric(df["close"], errors="coerce").to_numpy(float)
    vs = pd.to_numeric(df["volume_share"], errors="coerce").to_numpy(float)
    vl = pd.to_numeric(df["Volume_Lot"], errors="coerce").to_numpy(float)
    V[t, i] = np.where(np.isfinite(vs) & (vs > 0), vs, vl * 1000.0)
    return Market(cal, sids, O, C, V, board)


def load_etf(cal, ticker="0050.TW"):
    e = pd.read_csv(ETF_CSV, dtype={"date": str})
    e = e[e["ticker"] == ticker].sort_values("date").set_index("date")
    o = e["open"].reindex(cal).to_numpy(float)
    c = e["close"].reindex(cal).to_numpy(float)
    return o, c


def load_taiex():
    tw = pd.read_csv(TAIEX_CSV, dtype={"date": str})
    tw["date"] = tw["date"].str.slice(0, 10)
    return list(tw["date"]), pd.to_numeric(tw["close"], errors="coerce").to_numpy(float)


# ================================================================== study
class Study(object):
    """Everything one run needs: market, revenue, calendar of rebalances,
    eligible universe and signals per rebalance, the gate."""

    def __init__(self, mkt, rev, etf_open, etf_close, risk, defined, first_ym=FIRST_YM,
                 last_session=None):
        self.mkt, self.rev = mkt, rev
        self.eo, self.ec = etf_open, etf_close
        self.risk, self.defined = risk, defined
        plan = rebalance_plan(mkt.cal, first_ym, last_session)
        self.plan_all = plan
        self.yms_all = [p[0] for p in plan]
        self.rebs_all = [p[1] for p in plan]
        K = len(plan) - 1
        self.K = K
        self.elig = []          # per month k < K: eligible bool array (price side + revenue rows)
        self.sigs = {}          # thr -> list per month
        known = [prev_ym(self.yms_all[k]) for k in range(K)]
        self.known = known
        for k in range(K):
            r = self.rebs_all[k]
            ep = mkt.eligible_price(r)
            s = rev.signal(known[k], THR_DEFAULT)
            self.elig.append(ep & s["rows_ok"])
        for thr in (0.10, 0.20, 0.30):
            self.sigs[thr] = [rev.signal(known[k], thr) for k in range(K)]
        # gate known at the close before each rebalance
        self.gate_open = np.array([bool(risk[self.rebs_all[k] - 1] and defined[self.rebs_all[k] - 1])
                                   for k in range(K)])
        self.gate_def = np.array([bool(defined[self.rebs_all[k] - 1]) for k in range(K)])

    def picks_for(self, thr=THR_DEFAULT, n=N_DEFAULT):
        return [rank_picks(self.sigs[thr][k], self.elig[k], n) for k in range(self.K)]

    def first_k(self, gated):
        """First month of a variant: M1 from the first rebalance, M2 from the
        first month whose gate is defined."""
        if not gated:
            return 0
        return int(np.flatnonzero(self.gate_def)[0])

    def variant_picks(self, picks, gated):
        if not gated:
            return picks
        return [p if self.gate_open[k] else [] for k, p in enumerate(picks)]

    def run_variant(self, gated, thr=THR_DEFAULT, n=N_DEFAULT, slip=SLIP, daily=True,
                    dead_loss=0.0, log=False, picks=None):
        k0 = self.first_k(gated)
        pk = self.picks_for(thr, n) if picks is None else picks
        pk = self.variant_picks(pk, gated)[k0:]
        rebs = self.rebs_all[k0:]
        res = simulate(self.mkt, rebs, pk, slip=slip, daily=daily, dead_loss=dead_loss, log=log)
        res["k0"] = k0
        res["yms"] = self.yms_all[k0:self.K]
        return res

    def b1_picks(self, draws=B1_DRAWS, n=N_DEFAULT, seed=B1_SEED):
        """draws x K random picks from each month's eligible set (no signal)."""
        rng = np.random.default_rng(seed)
        out = []
        for _ in range(draws):
            row = []
            for k in range(self.K):
                pool = np.flatnonzero(self.elig[k])
                if len(pool) <= n:
                    row.append([int(x) for x in pool])
                else:
                    row.append([int(x) for x in rng.choice(pool, n, replace=False)])
            out.append(row)
        return out


# ============================================================ evaluation
def evaluate_variant(st, gated, label, b1_rows=None, neighbours=True):
    """Full T1-T6 table for one variant (M1 = ungated, M2 = gated)."""
    mkt = st.mkt
    main = st.run_variant(gated)
    k0 = main["k0"]
    yms = main["yms"]
    rebs = main["rebs"]
    K = len(yms)
    b0 = b0_run(mkt, st.eo, st.ec, rebs)
    halves = half_slices(yms)
    out = dict(label=label, first=yms[0], last=yms[-1], months=K, k0=k0)
    out["months_in_cash"] = int(sum(1 for p in main["picks"] if not p))
    stats = {}
    for hn, (a, b) in halves.items():
        s = period_stats(mkt, rebs, yms, a, b, main["ret"], main["eq"])
        z = period_stats(mkt, rebs, yms, a, b, b0["ret"], b0["eq"])
        stats[hn] = dict(sleeve=s, b0=z)
    out["stats"] = stats
    # slip 0 line (secondary)
    m0 = st.run_variant(gated, slip=0.0)
    out["stats_slip0"] = {hn: period_stats(mkt, rebs, yms, a, b, m0["ret"], m0["eq"])
                          for hn, (a, b) in halves.items()}
    # dead names as worthless
    md = st.run_variant(gated, dead_loss=1.0, daily=False)
    out["stats_dead100"] = {hn: period_stats(mkt, rebs, yms, a, b, md["ret"], None)
                            for hn, (a, b) in halves.items()}
    # monthly comparison
    ex = main["ret"] - b0["ret"]
    out["months_beating"] = {hn: 100.0 * float((ex[a:b] > 0).mean()) if b > a else None
                             for hn, (a, b) in halves.items()}
    out["months_beating"]["ALL"] = 100.0 * float((ex > 0).mean())
    lo, hi = paired_boot_mean(ex)
    out["excess_mean_pct"] = 100.0 * float(ex.mean())
    out["excess_ci_pct"] = [100.0 * lo, 100.0 * hi]
    out["per_year_excess_log"] = per_year_excess(yms, main["ret"], b0["ret"])
    tot = sum(out["per_year_excess_log"].values())
    out["total_excess_log"] = tot
    out["per_year_share"] = {y: (v / tot if tot != 0 else None)
                             for y, v in out["per_year_excess_log"].items()}
    out["per_year_sleeve_pct"] = year_returns(yms, main["ret"])
    out["per_year_b0_pct"] = year_returns(yms, b0["ret"])
    out["turnover_mean_pct_of_equity"] = 100.0 * float(main["turnover"].mean())
    out["names_held_mean"] = float(np.mean(main["n_hold"]))
    out["names_kept_mean"] = float(np.mean(main["n_keep"]))
    # B1
    if b1_rows is not None:
        c_half = {hn: [] for hn in halves}
        for row in b1_rows:
            pk = st.variant_picks(row, gated)[k0:]
            r = simulate(mkt, rebs, pk, slip=SLIP, daily=False)
            for hn, (a, b) in halves.items():
                c_half[hn].append(period_stats(mkt, rebs, yms, a, b, r["ret"], None)["cagr"])
        out["b1"] = {hn: dict(p50=float(np.percentile(v, 50)), p95=float(np.percentile(v, 95)),
                              p5=float(np.percentile(v, 5)), draws=len(v)) for hn, v in c_half.items()}
    # neighbours
    if neighbours:
        nb = {}
        yrs = years_between(mkt, rebs[0], rebs[-1])
        for name, thr, n in (("N5", THR_DEFAULT, 5), ("N20", THR_DEFAULT, 20),
                             ("YOY10", 0.10, N_DEFAULT), ("YOY30", 0.30, N_DEFAULT)):
            r = st.run_variant(gated, thr=thr, n=n, daily=False)
            nb[name] = dict(cagr=cagr_pct(r["ret"], yrs), names_held_mean=float(np.mean(r["n_hold"])),
                            months_in_cash=int(sum(1 for p in r["picks"] if not p)))
        out["neighbours"] = nb
    out["gates"] = gates_standalone(out)
    return out, main, b0


def gates_standalone(o):
    g = {}
    s = o["stats"]
    g["T1"] = bool(all(s[h]["sleeve"]["cagr"] > s[h]["b0"]["cagr"] for h in ("H1", "H2")))
    g["T2"] = bool(all(s[h]["sleeve"]["mdd"] >= s[h]["b0"]["mdd"] - 5.0 for h in ("H1", "H2")))
    if "b1" in o:
        g["T3"] = bool(all(s[h]["sleeve"]["cagr"] > o["b1"][h]["p95"] for h in ("H1", "H2")))
    else:
        g["T3"] = None
    g["T4"] = bool(all(o["months_beating"][h] >= 50.0 for h in ("H1", "H2"))
                   and o["excess_ci_pct"][0] > 0)
    if "neighbours" in o:
        b0all = s["ALL"]["b0"]["cagr"]
        g["T5"] = bool(all(v["cagr"] > b0all for v in o["neighbours"].values()))
    else:
        g["T5"] = None
    tot = o["total_excess_log"]
    sh = [v for v in o["per_year_share"].values() if v is not None]
    g["T6"] = bool(tot > 0 and all(v <= 0.5 for v in sh))
    return g


# =============================================================== commands
def build_study(first_ym=FIRST_YM):
    t0 = time.time()
    cal = trade_calendar_from_db()
    rev, board = load_revenue()
    mkt = load_market(cal, rev.sids, board)
    eo, ec = load_etf(cal)
    dates, closes = load_taiex()
    risk, defined = risk_on_from_closes(cal, dates, closes)
    st = Study(mkt, rev, eo, ec, risk, defined, first_ym=first_ym)
    say("study built: %d sessions, %d stocks, %d rebalances, %.0fs"
        % (mkt.T, mkt.N, st.K, time.time() - t0))
    return st


def picks_dump(st, picks, label):
    """Per-month picks with the numbers a human needs to spot-check one month."""
    rows = []
    mkt = st.mkt
    for k in range(st.K):
        sig = st.sigs[THR_DEFAULT][k]
        r = st.rebs_all[k]
        names = []
        for i in picks[k]:
            names.append(dict(sid=mkt.sids[i], board=str(mkt.board[i]),
                              yoy_pct=100.0 * float(sig["yoy"][i]),
                              yoy_prev_pct=100.0 * float(sig["yoy_prev"][i]),
                              yoy3_pct=100.0 * float(sig["yoy3"][i]),
                              s3=float(sig["s3"][i]), open=float(mkt.OPEN[r, i]),
                              next_open=float(mkt.OPEN[st.rebs_all[k + 1], i])
                              if mkt.HAS[st.rebs_all[k + 1], i] else None))
        rows.append(dict(rebalance_month=st.yms_all[k], rebalance_date=mkt.cal[r],
                         revenue_month=st.known[k], next_rebalance_date=mkt.cal[st.rebs_all[k + 1]],
                         eligible=int(st.elig[k].sum()), qualifiers=int((sig["qual"] & st.elig[k]).sum()),
                         gate_open=bool(st.gate_open[k]), picks=names))
    return dict(label=label, months=rows)


def cmd_run():
    t0 = time.time()
    st = build_study()
    b1_rows = st.b1_picks()
    res = dict(item="T-standalone", built=time.strftime("%Y-%m-%d %H:%M"), seed=SEED,
               b1_draws=B1_DRAWS, boot_iters=BOOT_ITERS)
    for label, gated in (("M1", False), ("M2", True)):
        o, main, b0 = evaluate_variant(st, gated, label, b1_rows=b1_rows)
        res[label] = o
        say("%s: months %d (cash %d)  first %s last %s" % (label, o["months"], o["months_in_cash"],
                                                       o["first"], o["last"]))
        for hn in ("H1", "H2", "ALL"):
            s = o["stats"][hn]
            say("  %s sleeve CAGR %.1f MDD %.1f | B0 CAGR %.1f MDD %.1f" % (
                hn, s["sleeve"]["cagr"], s["sleeve"]["mdd"], s["b0"]["cagr"], s["b0"]["mdd"]))
        say("  gates %s" % o["gates"])
    res["universe"] = universe_counts(st)
    res["runtime_s"] = round(time.time() - t0, 1)
    write_json("R10-rev.json", res)
    picks = st.picks_for()
    write_json("R10-picks.json", picks_dump(st, picks, "M1 N=10 thr=20 (M2 holds the same names in gate-open months)"))


def universe_counts(st):
    """Eligible and qualifying names per rebalance year (counts only)."""
    rows = {}
    for k in range(st.K):
        y = st.yms_all[k][:4]
        sig = st.sigs[THR_DEFAULT][k]
        rows.setdefault(y, []).append((int(st.elig[k].sum()), int((sig["qual"] & st.elig[k]).sum())))
    return {y: dict(months=len(v), eligible_mean=float(np.mean([a for a, _ in v])),
                    eligible_min=min(a for a, _ in v), qualifiers_mean=float(np.mean([b for _, b in v])),
                    qualifiers_min=min(b for _, b in v)) for y, v in rows.items()}


def cmd_names(ym):
    st = build_study()
    k = st.yms_all.index(ym)
    picks = st.picks_for()
    d = picks_dump(st, picks, "M1")
    print(json.dumps(jsonable(d["months"][k]), indent=1))


def cmd_diag():
    """Bug hunt (written after the first results; not a registered item). See
    docs/BACKTEST_LOG.md T.2.4 for what each line checks."""
    from sandbox_r10_diag import run_diag
    run_diag(build_study())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    elif cmd == "names":
        cmd_names(sys.argv[2])
    elif cmd == "diag":
        cmd_diag()
    else:
        raise SystemExit("usage: run | names YYYY-MM | diag")
