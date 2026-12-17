"""
sandbox_r9_common.py -- shared pieces of round 9 (section S of
docs/BACKTEST_LOG.md). ASCII only.

  * frozen_env()      the round-8 environment restricted to the 556 frozen
                      baseline trades (research DB now runs past the freeze);
  * Facts             per-trade signal-day / entry-day bars the research frames
                      do not carry (close of the signal day, limit-up flags);
  * Prep              per-trade exit price, bar arrays, the replay of a trade
                      with another first fill (entry at the signal-day close),
                      the "all fills adverse" return line, forward returns;
  * book helpers      trade tables with close-phase entries, paired bands;
  * bootstrap helpers (by signal day, seed 7).

Nothing here changes a number of rounds 1-8: the engine hooks it uses live in
sandbox_r8_book.run_daily and default to off.
"""
import os
import sys
import json

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r8_book as b                            # noqa: E402

c, p24, g, m = b.c, b.p24, b.g, b.m

R = c.R
SLIP = c.SLIP                       # 0.005 stress on stop / lock fills
SEED = c.SEED
SLOTS = b.SLOTS3
FROZEN_LAST_SIG = "2026-08-31"      # signals after it are not in the frozen 556
N_FROZEN = 556
BUY, SELL = g.BUY_COST, g.SELL_COST
BAND_ITERS = int(os.environ.get("R9_BAND_ITERS", "200"))
OUT_DIR = os.environ.get("R9_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round9", "results")
CLOSE_LABEL = 100000                # label offset of a close-fill row
LIMIT = 0.10


def say(*a):
    print(*a)
    sys.stdout.flush()


def write_json(name, obj):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(b.jsonable(obj), f, indent=1)
    say("wrote %s" % path)
    return path


# ============================================================== environment
def frozen_env():
    """Env('research') over the frozen 556 trades. The research DB now runs to
    2026-12-07, so a fresh build yields 563 trades (signals after 2026-09-08
    are new); the frozen set is the signals up to FROZEN_LAST_SIG, which must
    be the first 556 rows and reproduce 70.81 / 69.52."""
    ts, b0, b1 = c.base("research")
    keep = (b0["sig"] <= FROZEN_LAST_SIG).to_numpy()
    n = int(keep.sum())
    if n != N_FROZEN or not keep[:n].all():
        raise RuntimeError("frozen set is %d trades (expected %d, a prefix)" % (n, N_FROZEN))
    key = ("research", "core", None)
    c._BASE_MEMO[key] = (ts[:n], b0.iloc[:n].copy(), b1.iloc[:n].copy())
    return b.Env("research")


# ================================================================ bootstrap
def cluster_ci(values, keys, iters=1500, seed=SEED):
    """By-key (signal day) bootstrap 95% CI of the mean of `values`."""
    values = np.asarray(values, float)
    keys = np.asarray(keys)
    uk = np.unique(keys)
    groups = [values[keys == k] for k in uk]
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(iters):
        pick = rng.integers(0, len(groups), len(groups))
        out.append(np.concatenate([groups[i] for i in pick]).mean())
    return float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))


# ================================================================== limits
def near_limit_up(px, prev, sid=None):
    """px is within one tick of the 10% limit-up of `prev`. The research DB
    holds ADJUSTED prices only, so the exact ladder-rounded limit cannot be
    computed; a ratio test with a one-tick tolerance stands in for it."""
    from scanner.tick import tick_size
    if not (prev and prev > 0 and px == px):
        return False
    tick = tick_size(prev * (1.0 + LIMIT), sid)
    if tick is None:
        return False
    return px / prev - 1.0 >= LIMIT - tick / prev - 1e-9


class Facts(object):
    """Signal-day and entry-day bars of every baseline trade, read from the
    research DB the same way r4_common.build_universe reads them."""

    def __init__(self, env):
        U = env.U
        ts = U.ts
        b0 = U.frames[0.0]
        cal = set(env.cal)
        raw = c.load_bars(sorted(set(t["sid"] for t in ts)))
        raw = raw[raw["date"].isin(cal) & (raw["Volume_Lot"] > 0)]
        bars = {sid: x.reset_index(drop=True) for sid, x in raw.groupby("stock_id")}
        rows = []
        for t, lab in zip(ts, b0.index):
            bs = bars[t["sid"]]
            idx = bs.index[bs["date"] == t["sig"]]
            i = int(idx[0])
            sig_bar = bs.iloc[i]
            nxt = bs.iloc[i + 1]
            prv = bs.iloc[i - 1] if i > 0 else None
            if nxt["date"] != t["dates"][0] or abs(float(nxt["open"]) - float(t["o"][0])) > 1e-9:
                raise RuntimeError("entry bar mismatch for %s %s" % (t["sig"], t["sid"]))
            close_t = float(sig_bar["close"])
            prev_t = float(prv["close"]) if prv is not None else np.nan
            open_d, high_d, low_d = float(nxt["open"]), float(nxt["high"]), float(nxt["low"])
            rows.append(dict(label=lab, sig=t["sig"], sid=t["sid"], date_d=nxt["date"],
                             close_t=close_t, prev_t=prev_t, open_d=open_d, high_d=high_d,
                             low_d=low_d, window=b0.loc[lab, "window"]))
        f = pd.DataFrame(rows).set_index("label")
        f["g"] = f["open_d"] / f["close_t"] - 1.0
        f["sig_limit_up"] = [near_limit_up(a, p, s) for a, p, s in
                             zip(f["close_t"], f["prev_t"], f["sid"])]
        f["open_limit_up"] = [near_limit_up(a, p, s) for a, p, s in
                              zip(f["open_d"], f["close_t"], f["sid"])]
        f["open_locked"] = (f["open_limit_up"] & ((f["high_d"] - f["low_d"]) <= 1e-6 * f["high_d"]))
        self.f = f

    @property
    def closable(self):
        """Fillable at the signal-day close: the signal day did not close at limit-up."""
        return ~self.f["sig_limit_up"].to_numpy(bool)


def replay_with_first_fill(t, E_new, slip):
    """The shipped rule (c.replay -> sandbox_money.BASE -> DEFAULT_RULE) on a
    copy of trade `t` whose first fill is E_new: the bar-0 open is replaced by
    E_new, so every level (stop, take-profit, arm / lock, late profit) is
    anchored to it. Other bars are untouched. A +-10% daily limit is far inside
    the 20% stop / take-profit, so the replaced bar-0 open cannot change which
    bar-0 level checks fire (tests/test_round9_fill.py locks this)."""
    t2 = dict(t)
    o = np.array(t["o"], float).copy()
    o[0] = E_new
    t2["o"] = o
    return c.replay(t2, slip)


# ==================================================================== prep
class Prep(object):
    """Per-trade facts for the replays: first fill, exit bar, exit price,
    bar arrays; the replay of the SAME trade with another first fill."""

    def __init__(self, env):
        from sandbox_daily_plan import run_plan
        self.env = env
        U = env.U
        self.ts = U.ts
        self.d0 = U.frames[0.0]
        self.d1 = U.frames[SLIP]
        self.labels = list(self.d0.index)
        self.n = len(self.ts)
        self.E = np.array([float(t["o"][0]) for t in self.ts])
        self.eb = self.d0["exit_bar"].to_numpy(int)
        self.why = self.d0["why"].to_numpy()
        self.stoplock = np.array([w in ("stop", "lock") for w in self.why])
        self.px = np.zeros(self.n)
        for i, t in enumerate(self.ts):
            pnl, cap, ev = run_plan(t, m.BASE, hold=R["hold_bars"])
            assert ev[-1][0] == self.eb[i], (i, ev[-1], self.eb[i])
            self.px[i] = float(ev[-1][2])
        self.sessions = []        # session index of bars 0..eb
        for i, t in enumerate(self.ts):
            self.sessions.append(np.array([env.sidx[t["dates"][j]] for j in range(self.eb[i] + 1)], int))

    # ---- return lines -----------------------------------------------------
    def px_eff(self, slip):
        return self.px * np.where(self.stoplock, 1.0 - slip, 1.0)

    def ret_line(self, line):
        """Per-trade net return % on a price line: 'slip0', 'stress', or
        'all' (stress + 0.5% adverse on every entry and every exit)."""
        if line == "slip0":
            return self.d0["ret"].to_numpy(float).copy()
        if line == "stress":
            return self.d1["ret"].to_numpy(float).copy()
        if line == "all":
            pe = self.px_eff(SLIP) * (1.0 - SLIP * np.where(self.stoplock, 0.0, 1.0))
            e = self.E * (1.0 + SLIP)
            return (pe * (1.0 - SELL) / (e * (1.0 + BUY)) - 1.0) * 100.0
        raise ValueError(line)

    def frame(self, line):
        """The baseline frame with `ret` of that line."""
        base = self.d1 if line in ("stress", "all") else self.d0
        out = base.copy()
        out["ret"] = self.ret_line(line)
        return out

    def mtm_paths(self, line):
        """Per-trade marks (net of the sell cost) for a line, keyed by label."""
        ms, mu = {}, {}
        slip_in = SLIP if line == "all" else 0.0
        slip_out = SLIP if line == "all" else 0.0
        for i, lab in enumerate(self.labels):
            t, eb = self.ts[i], self.eb[i]
            E = self.E[i] * (1.0 + slip_in)
            ms[lab] = self.env.U.mtm_s[lab]
            cl = np.array([float(t["c"][j]) for j in range(eb)]) * (1.0 - slip_out)
            mu[lab] = (cl * (1.0 - SELL) / (E * (1.0 + BUY)) - 1.0) * 100.0
        return ms, mu

    # ---- eviction support -------------------------------------------------
    def bars_done(self, i, s):
        """(completed bars at the close of session s-1, index of the last such
        bar), or (0, -1) when none."""
        ss = self.sessions[i]
        k = int(np.searchsorted(ss, s - 1, side="right")) - 1
        return k + 1, k

    def raw_return(self, i, s):
        n, k = self.bars_done(i, s)
        if k < 0:
            return None
        return float(self.ts[i]["c"][k]) / self.E[i] - 1.0

    def open_px(self, i, s):
        ss = self.sessions[i]
        k = int(np.searchsorted(ss, s, side="left"))
        if k >= len(ss) or ss[k] != s:
            return None
        return float(self.ts[i]["o"][k])

    def forward_return(self, i, s, line="stress"):
        """What the position would still earn from the open of session s to
        its own baseline exit, counted as a fresh buy at that open (so it is
        comparable with a newly admitted trade): exit proceeds / (open cost)."""
        o = self.open_px(i, s)
        if o is None:
            return None
        if line == "all":
            pe = self.px_eff(SLIP)[i] * (1.0 - SLIP * (0.0 if self.stoplock[i] else 1.0))
            return pe * (1.0 - SELL) / (o * (1.0 + SLIP) * (1.0 + BUY)) - 1.0
        pe = self.px_eff(SLIP if line == "stress" else 0.0)[i]
        return pe * (1.0 - SELL) / (o * (1.0 + BUY)) - 1.0

    def sell_ret(self, i, s, line="stress"):
        """Net return % of position i sold at the open of session s."""
        o = self.open_px(i, s)
        if o is None:
            return None
        if line == "all":
            return (o * (1.0 - SLIP) * (1.0 - SELL) / (self.E[i] * (1.0 + SLIP) * (1.0 + BUY)) - 1.0) * 100.0
        return (o * (1.0 - SELL) / (self.E[i] * (1.0 + BUY)) - 1.0) * 100.0

    # ---- a different first fill ------------------------------------------
    def replay_close_fill(self, i, E_new, slip):
        """The same trade replayed with first fill E_new."""
        return replay_with_first_fill(self.ts[i], E_new, slip)

    def parity(self):
        """px reproduces every baseline return; a fill at the baseline open
        through replay_close_fill reproduces the baseline replay."""
        worst = 0.0
        for slip, d in ((0.0, self.d0), (SLIP, self.d1)):
            pe = self.px_eff(slip)
            for i in range(self.n):
                worst = max(worst, abs(g.net(self.E[i], pe[i]) - float(d["ret"].iloc[i])))
        assert worst < 1e-9, worst
        diffs = 0
        for slip, d in ((0.0, self.d0), (SLIP, self.d1)):
            for i in range(self.n):
                r = self.replay_close_fill(i, self.E[i], slip)
                row = d.iloc[i]
                if (abs(r["ret"] - row["ret"]) > 1e-12 or r["exit"] != row["exit"]
                        or r["bars"] != row["bars"]):
                    diffs += 1
        assert diffs == 0, diffs
        return dict(max_abs_px_return_diff=worst, replay_diffs=diffs)


# ============================================================= book helpers
def close_fill_frames(env, prep, facts, slip):
    """For every closable trade, the replay with first fill = close(t): a
    frame of close rows (label CLOSE_LABEL + baseline label, entry = the
    signal date), plus the marks of each (session of the signal close first)."""
    rows, ms, mu = [], {}, {}
    f = facts.f
    cl = facts.closable
    for i, lab in enumerate(prep.labels):
        if not cl[i]:
            continue
        E1 = float(f["close_t"].iloc[i])
        r = prep.replay_close_fill(i, E1, slip)
        r["entry"] = f["sig"].iloc[i]
        r["rank"] = prep.d0["rank"].iloc[i]
        r["window"] = prep.d0["window"].iloc[i]
        r["blabel"] = lab
        rows.append((CLOSE_LABEL + lab, r))
        t, eb = prep.ts[i], int(r["exit_bar"])
        ms[CLOSE_LABEL + lab] = np.array([env.sidx[f["sig"].iloc[i]]] +
                                         [env.sidx[t["dates"][j]] for j in range(eb)], int)
        vals = [g.net(E1, E1)] + [g.net(E1, float(t["c"][j])) for j in range(eb)]
        mu[CLOSE_LABEL + lab] = np.array(vals, float)
    df = pd.DataFrame([r for _, r in rows], index=[k for k, _ in rows])
    return df, ms, mu


def build_full_table(env, base_df, close_df, ms_close, mu_close, base_mtm, order, span=None):
    """Union table of open rows (baseline rows) and close rows, sorted by
    (entry, priority) where the priority of a close row is its baseline row's
    place in `order` (the same-day shuffle). Returns (T, rowinfo)."""
    U = env.U
    pos = {lab: k for k, lab in enumerate(order)}
    open_rows = base_df.loc[order].copy()
    open_rows["blabel"] = open_rows.index
    open_rows["is_close"] = False
    cl = close_df.copy()
    cl["is_close"] = True
    full = pd.concat([open_rows, cl[open_rows.columns]], axis=0)
    full["_pos"] = [pos[x] for x in full["blabel"]]
    full = full.sort_values(["entry", "_pos", "is_close"])
    ms = dict(base_mtm[0])
    mu = dict(base_mtm[1])
    ms.update(ms_close)
    mu.update(mu_close)
    T = b.trade_table(U, full, mtm=(ms, mu))
    T["is_close"] = full["is_close"].to_numpy(bool)
    T["blabel"] = full["blabel"].to_numpy()
    T["_rows"] = len(full)
    return T


def arm_view(T, selected):
    """T restricted to an arm: `selected` = set of baseline labels filled at
    the signal-day close. Close rows of unselected labels are dropped, the open
    rows of selected labels become fallbacks of their close rows."""
    es = T["es"]
    is_close = T["is_close"]
    bl = T["blabel"]
    close_row = {}
    for r in range(T["_rows"]):
        if is_close[r] and bl[r] in selected:
            close_row[bl[r]] = r
    order_open, order_close, fallback = {}, {}, {}
    full_order = T["order"]            # session -> rows (all rows)
    for s, rows in full_order.items():
        for r in rows:
            if is_close[r]:
                if bl[r] in selected:
                    order_close.setdefault(int(es[r]), []).append(r)
            else:
                order_open.setdefault(int(s), []).append(r)
                if bl[r] in close_row:
                    fallback[r] = close_row[bl[r]]
    V = dict(T)
    V["order"] = order_open
    V["order_close"] = order_close
    V["fallback"] = fallback
    return V


def common_span(env, T_rows_es, T_rows_xs):
    return int(min(T_rows_es)), int(max(T_rows_xs))
