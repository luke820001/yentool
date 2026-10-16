"""
sandbox_r5_industry_cap.py -- round 5 (2026-10-16), BACKTEST_LOG section O.
ASCII only.

Question: on top of M.4's executable book (strict slots, ONE POSITION PER
NAME), does a cap of k positions per official industry held at the same
time (k = 1, 2, 3) buy a shallower drawdown or a better Calmar? The value
of this question is risk, not return (the 2026-10-15 holding review: the
live book tracks the OTC index at about one signal a week), so the score
is CAGR / max drawdown / Calmar and the path band -- never the per-trade
win rate (M.4: a slot rule cannot move it).

Measured on the research 556 (r4_common.base('research', 'core'); the
shipped rule E3 = sandbox_money.BASE built from scanner.exit_rules
.DEFAULT_RULE, no exit threshold written here), slip 0 and the SLIP
stress, scopes ALL / REC / OLD each simulated from equity 1.0, slots
3 / 5 / 8 (M.4's neighbours 4 / 6 added as a plateau check). Industry =
data/stock_industry.json (ingestion/stock_industry: the TWSE / TPEX
openapi classification as of its fetch date). A name in no official list
is its own singleton group and can never be blocked; it is counted.

Book: sandbox_r4_p24.run_book(mode='strict', per_name=True) -- the M.4
name book -- plus the cap: a signal is skipped when the book already holds
k positions of its industry at the entry open (strict: a position exiting
that day is still held that morning, the same convention as the name
rule). The full-book and name checks run first, so skip_ind counts only
the signals the cap itself cost. `parity` asserts cap=None equals
p24.run_book(per_name=True) on every scope x slip x slot count, and that
p24's base book equals sandbox_money.portfolio on this universe, before
anything is scored.

Reported per k: CAGR, realized MDD (harness convention), mark-to-market
MDD (M.4's), Calmar on the MTM MDD, taken / offered, blocked by the cap,
the blocked signals' exit mix and mean return AND the substitutes' (trades
the capped book took that the name book did not) and the lost trades'
(the reverse), the BAND_ITERS-draw band (same-day priority shuffled, paired
with the name book on the same draw: dCAGR, dMDDmtm, dCalmar, share of
draws better / worse), the CAGR truncated at 2025-12-31 (the M.4 lesson:
2026 is an incomplete outlier year) and yearly returns.
Premise checks: the industry mix of the 556, how often a signal's industry
already has >= 1 / 2 / 3 other names open in the unlimited book, and
whether same-industry concurrent pairs co-move more than mixed pairs.
Control: the industry labels permuted across names CTRL_PERMS times (group
sizes kept) and the capped book re-run -- the I.4 control for a portfolio
rule. A cap whose CAGR / MDD / Calmar sit inside that band is doing what
dropping the same number of signals does, not what diversification does.

Pre-registered reading (written before the run): adopt k only if, at the
SLIP stress, at slots 3 / 5 / 8, in BOTH REC and OLD on their own, the
paired band shows MTM MDD shallower in >= 80% of draws AND Calmar p50
higher AND CAGR p50 not more than 1 pp lower, with the same holding for
the CAGR truncated at 2025-12-31. Anything less is information.

    PYTHONDONTWRITEBYTECODE=1 python -X utf8 archive/research/sandbox_r5_industry_cap.py
Needs the r4_common cache (built on first use, ~45 s) and
data/stock_industry.json. $R5_BAND_ITERS (default 120) sets the draws,
$R5_CTRL_PERMS (default 30) the label permutations; output JSON at
$R4_OUT_DIR/R5-industry.json (default CACHE/results). ~4 min.
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import r4_common as c                                        # noqa: E402  (chdir ROOT)
import sandbox_r4_p24 as p24                                 # noqa: E402  (the M.4 book)
from ingestion.stock_industry import code_map, load_cache    # noqa: E402

g, m = c.g, c.m

SLOTS_MAIN = (3, 5, 8)
SLOTS = (3, 4, 5, 6, 8)
KS = (None, 1, 2, 3)                 # None = the name book (M.4), the reference
SCOPES = ("ALL",) + tuple(c.WINDOWS)
SLIPS = (0.0, c.SLIP)
BAND_ITERS = int(os.environ.get("R5_BAND_ITERS", "120"))
CTRL_PERMS = int(os.environ.get("R5_CTRL_PERMS", "30"))
CUTOFF = "2025-12-31"
EXITS = ("tp", "lock", "stop", "late", "time")
MIN_SHARE_BETTER = 80.0
MAX_CAGR_LOSS = 1.0

OUT_DIR = os.environ.get("R4_OUT_DIR") or os.path.join(c.CACHE, "results")
OUT_JSON = os.path.join(OUT_DIR, "R5-industry.json")

_say = p24._say
jsonable = p24.jsonable


def klabel(k):
    return "name" if k is None else "k%d" % k


# ============================================================== industry
def industry_map(sids):
    """{sid: group key}. Known names -> the official 2-char code; names in no
    official list -> 'U:<sid>' (a singleton that can never be blocked)."""
    cache = load_cache()
    cm = code_map(cache)
    boards = {s: v[1] for s, v in (cache.get("stocks") or {}).items()}
    ind, unknown = {}, []
    for s in sorted(set(sids)):
        code = cm.get(s)
        if code is None:
            ind[s] = "U:" + s
            unknown.append(s)
        else:
            ind[s] = code
    return dict(ind=ind, unknown=unknown, names=cache.get("industries") or {},
                boards=boards, updated_at=cache.get("updated_at"),
                sources={k: dict(ok=v.get("ok"), rows=v.get("rows"), as_of=v.get("as_of"))
                         for k, v in (cache.get("sources") or {}).items()})


# =================================================================== book
def arrays(d, U, ind):
    """p24.arrays (d ALREADY sorted by entry, rank) plus the group key and
    the exit reason per row."""
    A = p24.arrays(d, U)
    A["ind"] = np.array([ind[s] for s in A["sid"]], object)
    A["why"] = d["why"].astype(str).to_numpy()
    return A


def run_book(A, slots, kmax=None):
    """p24.run_book(mode='strict', per_name=True, capital=None), the same
    arithmetic in the same order, plus the industry cap (checked after the
    full-book and name checks). kmax=None is the name book itself."""
    exit_, ret, ato, sid, ind = A["exit"], A["ret"], A["ato"], A["sid"], A["ind"]
    eq, open_, curve, peak = 1.0, [], [], 0
    taken, sizes, skip_slot, skip_name, skip_ind = [], [], [], [], []
    for day in A["days"]:
        still = []
        for pos in open_:
            if pos[0] < day:
                eq += pos[2] * pos[1] / 100
            else:
                still.append(pos)
        open_ = still
        for i in A["by_day"].get(day, ()):
            if len(open_) >= slots:
                skip_slot.append(i)
                continue
            if any(p[4] == sid[i] for p in open_):
                skip_name.append(i)
                continue
            if kmax is not None and sum(1 for p in open_ if p[5] == ind[i]) >= kmax:
                skip_ind.append(i)
                continue
            size = eq / slots
            open_.append((exit_[i], ret[i], size, ato[i], sid[i], ind[i]))
            taken.append(i)
            sizes.append(size)
        peak = max(peak, len(open_))
        still = []
        for pos in open_:
            if pos[0] <= day:
                eq += pos[2] * pos[1] / 100
            else:
                still.append(pos)
        open_ = still
        curve.append(eq)
    eqs = np.array(curve)
    yrs = (A["day_ord"][-1] - A["day_ord"][0]) / 365.25
    final = eqs[-1]
    tk = np.array(taken, int)
    return dict(eqs=eqs, final=final, cagr=100 * (final ** (1 / yrs) - 1),
                mdd=100 * (eqs / np.maximum.accumulate(eqs) - 1).min(),
                taken=tk, sizes=np.array(sizes), rets=ret[tk] if len(tk) else np.array([]),
                skip_slot=np.array(skip_slot, int), skip_name=np.array(skip_name, int),
                skip_ind=np.array(skip_ind, int), dup=0, peak=peak, offered=len(A["entry"]))


def cagr_to(A, run, cutoff=CUTOFF):
    """CAGR of the equity curve up to the last book day <= cutoff."""
    days = A["days"]
    j = max((k for k, d in enumerate(days) if d <= cutoff), default=-1)
    if j < 1:
        return np.nan
    yrs = (A["day_ord"][j] - A["day_ord"][0]) / 365.25
    return 100 * (run["eqs"][j] ** (1 / yrs) - 1) if yrs > 0 else np.nan


def mix(A, idx):
    """n, win, mean raw return and the exit mix of a set of row indices."""
    idx = np.asarray(idx, int)
    out = dict(n=int(len(idx)))
    if not len(idx):
        out.update(win=np.nan, mean=np.nan, sum=0.0, why={w: 0 for w in EXITS})
        return out
    r = A["raw"][idx]
    why = pd.Series(A["why"][idx]).value_counts()
    out.update(win=100 * float((r > 0).mean()), mean=float(r.mean()), sum=float(r.sum()),
               why={w: int(why.get(w, 0)) for w in EXITS})
    return out


def summarize(U, A, run, slots, detail=False, ref=None):
    tk = run["taken"]
    mu = p24.mtm_and_use(U, A, run, slots)
    raw = A["raw"][tk]
    out = dict(final=run["final"], cagr=run["cagr"], mdd=run["mdd"], mdd_mtm=mu["mdd_mtm"],
               calmar=run["cagr"] / abs(run["mdd"]) if run["mdd"] else np.nan,
               calmar_mtm=run["cagr"] / abs(mu["mdd_mtm"]) if mu["mdd_mtm"] else np.nan,
               cagr_cut=cagr_to(A, run), offered=run["offered"], taken=int(len(tk)),
               skip_slot=int(len(run["skip_slot"])), skip_name=int(len(run["skip_name"])),
               skip_ind=int(len(run["skip_ind"])), peak=run["peak"], util=mu["util"],
               idle=mu["idle"], taken_win=100 * float((raw > 0).mean()) if len(raw) else np.nan,
               taken_mean=float(raw.mean()) if len(raw) else np.nan)
    if detail:
        out["yearly"] = p24.yearly(A, run)
        out["blocked"] = mix(A, run["skip_ind"])
        if ref is not None:
            a, b = set(tk.tolist()), set(ref["taken"].tolist())
            out["lost"] = mix(A, sorted(b - a))            # name book had them, cap book not
            out["substitutes"] = mix(A, sorted(a - b))     # cap book took them instead
            out["common"] = int(len(a & b))
    return out


# ================================================================ parity
def cmd_parity(U, ind):
    worst, n = 0.0, 0
    for slip in SLIPS:
        for scope in SCOPES:
            df = U.frame(slip, scope).sort_values(["entry", "rank"])
            A = arrays(df, U, ind)
            for k in SLOTS:
                ref = p24.run_book(A, k, "strict", per_name=True)
                mine = run_book(A, k, None)
                assert np.array_equal(ref["taken"], mine["taken"]), (slip, scope, k)
                assert np.array_equal(ref["skip_slot"], mine["skip_slot"]), (slip, scope, k)
                assert np.array_equal(ref["skip_name"], mine["skip_name"]), (slip, scope, k)
                assert ref["peak"] == mine["peak"], (slip, scope, k)
                worst = max(worst, float(np.abs(ref["eqs"] - mine["eqs"]).max()))
                for key in ("final", "cagr", "mdd"):
                    worst = max(worst, abs(float(ref[key]) - float(mine[key])))
                n += 1
    assert worst < 1e-9, worst
    # the chain below p24: its base book == sandbox_money.portfolio here
    bworst, bn = 0.0, 0
    for slip in SLIPS:
        df = U.frame(slip, "ALL")
        A = arrays(df.sort_values(["entry", "rank"]), U, ind)
        for k in SLOTS_MAIN:
            ref = m.portfolio(df, k)
            mine = p24.run_book(A, k, "strict")
            assert ref["taken"] == len(mine["taken"]) and ref["peak"] == mine["peak"]
            for key in ("final", "cagr", "mdd"):
                bworst = max(bworst, abs(float(ref[key]) - float(mine[key])))
            bn += 1
    assert bworst < 1e-9, bworst
    _say("parity: cap=None book == p24 name book on %d runs (max |diff| %.1e); "
         "p24 base book == sandbox_money.portfolio on %d runs (max |diff| %.1e)"
         % (n, worst, bn, bworst))
    return dict(runs=n, max_abs_diff=worst, base_runs=bn, base_max_abs_diff=bworst)


# =============================================================== premise
def premise(U, df, ind, names):
    """Industry mix, the unlimited-book exposure of each signal to its own
    industry, same-day clusters and the co-movement of concurrent pairs."""
    d = df.sort_values(["entry", "rank"]).reset_index(drop=True)
    code = d["sid"].astype(str).map(ind).to_numpy()
    sid = d["sid"].astype(str).to_numpy()
    s = np.array([U.sidx[x] for x in d["entry"]])
    e = np.array([U.sidx[x] for x in d["exit"]])
    raw = d["ret"].to_numpy(float)
    win = d["window"].to_numpy()
    n = len(d)
    same_open = np.zeros(n, int)       # other names of the same industry held at the entry open
    same_name = np.zeros(n, int)
    pairs = []                         # (same_industry, same_name, ret_i, ret_j, window_j)
    for j in range(n):
        for i in range(j):
            if e[i] >= s[j]:           # i still held at j's entry open (strict)
                si = code[i] == code[j]
                sn = sid[i] == sid[j]
                if si and not sn:
                    same_open[j] += 1
                if sn:
                    same_name[j] += 1
                pairs.append((bool(si and not sn), bool(sn), raw[i], raw[j], win[j]))
    P = pd.DataFrame(pairs, columns=["same_ind", "same_name", "ri", "rj", "window"])

    def pair_stats(x):
        if not len(x):
            return dict(n=0)
        a, b = x["ri"].to_numpy(), x["rj"].to_numpy()
        return dict(n=int(len(x)), agree=100 * float(((a > 0) == (b > 0)).mean()),
                    both_neg=100 * float(((a <= 0) & (b <= 0)).mean()),
                    corr=float(np.corrcoef(a, b)[0, 1]) if len(x) > 2 else np.nan,
                    mean_i=float(a.mean()), mean_j=float(b.mean()))

    def exposure(mask):
        so = same_open[mask]
        return dict(n=int(mask.sum()),
                    ge1=100 * float((so >= 1).mean()), ge2=100 * float((so >= 2).mean()),
                    ge3=100 * float((so >= 3).mean()), mean=float(so.mean()),
                    same_name_open=100 * float((same_name[mask] >= 1).mean()))

    out = dict(pairs={}, exposure={}, mix={}, clusters={})
    for w in ("ALL",) + tuple(c.WINDOWS):
        wm = np.ones(n, bool) if w == "ALL" else (win == w)
        pm = np.ones(len(P), bool) if w == "ALL" else (P["window"] == w).to_numpy()
        out["exposure"][w] = exposure(wm)
        out["pairs"][w] = dict(same=pair_stats(P[pm & P["same_ind"].to_numpy()]),
                               diff=pair_stats(P[pm & ~P["same_ind"].to_numpy()
                                                 & ~P["same_name"].to_numpy()]),
                               name=pair_stats(P[pm & P["same_name"].to_numpy()]))
        vc = pd.Series(code[wm]).value_counts()
        out["mix"][w] = dict(n_groups=int(len(vc)), top=[(k, int(v), names.get(k)) for k, v in vc.head(8).items()],
                             top3_share=100 * float(vc.head(3).sum() / max(1, wm.sum())),
                             unknown=int(sum(1 for k in code[wm] if str(k).startswith("U:"))))
        dd = d[wm]
        grp = dd.groupby(["sig", dd["sid"].astype(str).map(ind)]).size()
        out["clusters"][w] = dict(days_with_2plus=int((grp >= 2).sum()),
                                  signals_in_clusters=int(grp[grp >= 2].sum()))
    return out


# =============================================================== studies
def singles(U, ind):
    rows = []
    for slip in SLIPS:
        for scope in SCOPES:
            df = U.frame(slip, scope).sort_values(["entry", "rank"])
            A = arrays(df, U, ind)
            for k in SLOTS:
                ref = run_book(A, k, None)
                for kmax in KS:
                    run = ref if kmax is None else run_book(A, k, kmax)
                    s = summarize(U, A, run, k, detail=True, ref=None if kmax is None else ref)
                    s.update(slip=slip, scope=scope, slots=k, k=klabel(kmax))
                    rows.append(s)
    return rows


BAND_KEYS = ("cagr", "mdd", "mdd_mtm", "calmar_mtm", "cagr_cut", "final", "taken", "skip_ind")


def bands(U, ind, iters):
    """Same-day priority shuffled `iters` times per scope; the same draw is
    reused for both slips, every slot count and every k, so cells pair."""
    out = []
    for scope in SCOPES:
        t0 = time.time()
        base0 = U.frame(0.0, scope)
        rng = np.random.default_rng(c.SEED)
        acc, why_acc = {}, {}
        for _ in range(iters):
            key = pd.Series(rng.random(len(base0)), index=base0.index)
            order = base0.assign(rank=key).sort_values(["entry", "rank"]).index
            for slip in SLIPS:
                A = arrays(U.frame(slip, scope).loc[order], U, ind)
                for k in SLOTS:
                    for kmax in KS:
                        run = run_book(A, k, kmax)
                        s = summarize(U, A, run, k)
                        acc.setdefault((slip, k, kmax), []).append([s[x] for x in BAND_KEYS])
                        if kmax is not None:
                            bm = mix(A, run["skip_ind"])
                            why_acc.setdefault((slip, k, kmax), []).append(
                                [bm["why"][w] for w in EXITS] + [bm["n"], bm["mean"] if bm["n"] else 0.0])
        for (slip, k, kmax), vals in acc.items():
            a = np.array(vals, float)
            q = np.nanpercentile(a, [10, 50, 90], axis=0)
            row = dict(scope=scope, slip=slip, slots=k, k=klabel(kmax), iters=iters)
            for j, x in enumerate(BAND_KEYS):
                row[x + "_p10"], row[x + "_p50"], row[x + "_p90"] = q[0, j], q[1, j], q[2, j]
            if kmax is not None:
                b = np.array(acc[(slip, k, None)], float)
                for x in ("cagr", "mdd_mtm", "calmar_mtm", "cagr_cut"):
                    j = BAND_KEYS.index(x)
                    dd = a[:, j] - b[:, j]
                    qd = np.nanpercentile(dd, [10, 50, 90])
                    row["d_" + x + "_p10"], row["d_" + x + "_p50"], row["d_" + x + "_p90"] = qd
                    row["d_" + x + "_share_pos"] = 100 * float((dd > 1e-12).mean())
                    row["d_" + x + "_share_neg"] = 100 * float((dd < -1e-12).mean())
                w = np.array(why_acc[(slip, k, kmax)], float).mean(axis=0)
                row["blocked_why_mean"] = {x: float(w[i]) for i, x in enumerate(EXITS)}
                row["blocked_n_mean"] = float(w[len(EXITS)])
                row["blocked_mean_ret_mean"] = float(w[len(EXITS) + 1])
            out.append(row)
        _say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    return out


CTRL_KEYS = ("cagr", "mdd_mtm", "calmar_mtm", "skip_ind")


def label_control(U, ind, perms, seed=c.SEED):
    """The I.4 control for a portfolio rule: the industry labels are
    permuted across NAMES (group sizes kept, unknown singletons included)
    `perms` times and the single path (rank priority, SLIP stress) is
    re-run with the same cap. If the real labels' CAGR / MTM MDD / Calmar
    sit inside the permuted band, the cap's effect is the effect of
    dropping that many signals, not of industry diversification."""
    rng = np.random.default_rng(seed)
    sids = sorted(ind)
    labels = [ind[s] for s in sids]
    frames = {scope: U.frame(c.SLIP, scope).sort_values(["entry", "rank"]) for scope in SCOPES}

    def cells(lab):
        out = {}
        for scope in SCOPES:
            A = arrays(frames[scope], U, lab)
            for k in SLOTS_MAIN:
                for kmax in KS[1:]:
                    s = summarize(U, A, run_book(A, k, kmax), k)
                    out[(scope, k, kmax)] = [s[x] for x in CTRL_KEYS]
        return out

    real = cells(ind)
    sims = {key: [] for key in real}
    for _ in range(perms):
        perm = dict(zip(sids, rng.permutation(labels)))
        for key, v in cells(perm).items():
            sims[key].append(v)
    rows = []
    for key, vals in sims.items():
        a = np.array(vals, float)
        row = dict(scope=key[0], slots=key[1], k=klabel(key[2]), perms=perms)
        for j, x in enumerate(CTRL_KEYS):
            r = real[key][j]
            q = np.percentile(a[:, j], [5, 50, 95])
            row[x] = r
            row[x + "_rnd_p5"], row[x + "_rnd_p50"], row[x + "_rnd_p95"] = q
            row[x + "_pct"] = 100 * float(((a[:, j] < r - 1e-12).sum()
                                           + 0.5 * (np.abs(a[:, j] - r) <= 1e-12).sum()) / len(a))
        rows.append(row)
    return rows


def verdict(band):
    """The pre-registered reading, per k, at the SLIP stress."""
    out = {}
    for kmax in KS[1:]:
        kl = klabel(kmax)
        cells, ok_all = [], True
        for scope in c.WINDOWS:
            for k in SLOTS_MAIN:
                r = p24._pick(band, scope=scope, slip=c.SLIP, slots=k, k=kl)
                if r is None:
                    continue
                ok = (r["d_mdd_mtm_share_pos"] >= MIN_SHARE_BETTER
                      and r["d_calmar_mtm_p50"] > 0
                      and r["d_cagr_p50"] >= -MAX_CAGR_LOSS
                      and r["d_cagr_cut_p50"] >= -MAX_CAGR_LOSS)
                cells.append(dict(scope=scope, slots=k, ok=bool(ok),
                                  d_mdd_share=r["d_mdd_mtm_share_pos"], d_calmar=r["d_calmar_mtm_p50"],
                                  d_cagr=r["d_cagr_p50"], d_cagr_cut=r["d_cagr_cut_p50"]))
                ok_all = ok_all and ok
        out[kl] = dict(adopt=bool(ok_all and cells), cells=cells)
    return out


# ============================================================== printing
def print_premise(pr, info):
    _say("\n==== industry data: %s, %d groups among the universe, %d names in no official list %s"
         % (info["updated_at"], len(set(info["ind"].values())), len(info["unknown"]),
            info["unknown"] if info["unknown"] else ""))
    for w in ("ALL",) + tuple(c.WINDOWS):
        mx, ex, pq, cl = pr["mix"][w], pr["exposure"][w], pr["pairs"][w], pr["clusters"][w]
        _say("  %s: %d signals in %d groups, top-3 share %.1f%%, unknown %d; top: %s"
             % (w, ex["n"], mx["n_groups"], mx["top3_share"], mx["unknown"],
                ", ".join("%s %d" % (k, v) for k, v, _n in mx["top"])))
        _say("      same-industry OTHER names already open at the entry (unlimited book): "
             ">=1 %.1f%%  >=2 %.1f%%  >=3 %.1f%%  (mean %.2f); same NAME open %.1f%%; "
             "same-day same-industry clusters: %d days, %d signals"
             % (ex["ge1"], ex["ge2"], ex["ge3"], ex["mean"], ex["same_name_open"],
                cl["days_with_2plus"], cl["signals_in_clusters"]))
        for lab in ("same", "diff", "name"):
            s = pq[lab]
            if s.get("n"):
                _say("      concurrent pairs %-4s n=%4d sign-agree %.1f%% both<=0 %.1f%% corr %+.2f "
                     "mean %+.2f / %+.2f" % (lab, s["n"], s["agree"], s["both_neg"], s["corr"],
                                             s["mean_i"], s["mean_j"]))


def print_singles(single):
    for slip in SLIPS:
        for scope in SCOPES:
            _say("\n  -- single path (rank priority), slip %.3f, scope %s" % (slip, scope))
            _say("     slots k     taken/off skip_slot name  ind idle% | CAGR  CAGR<=25 MDDreal MDDmtm Calmar | "
                 "blocked: n win mean  exits tp/lock/stop/late/time | lost n mean | subs n mean")
            for k in SLOTS:
                for kl in [klabel(x) for x in KS]:
                    r = p24._pick(single, slip=slip, scope=scope, slots=k, k=kl)
                    b = r["blocked"]
                    ex = "/".join(str(b["why"][w]) for w in EXITS)
                    tail = ""
                    if kl != "name":
                        tail = "| %3d %+5.2f | %3d %+5.2f" % (r["lost"]["n"], r["lost"]["mean"] if r["lost"]["n"] else 0,
                                                             r["substitutes"]["n"],
                                                             r["substitutes"]["mean"] if r["substitutes"]["n"] else 0)
                    _say("     %3d  %-5s %3d/%3d   %3d    %3d  %3d  %4.1f | %5.1f %6.1f  %6.1f %6.1f %5.2f | "
                         "%3d %5.1f %+5.2f  %-16s %s"
                         % (k, kl, r["taken"], r["offered"], r["skip_slot"], r["skip_name"], r["skip_ind"],
                            r["idle"], r["cagr"], r["cagr_cut"], r["mdd"], r["mdd_mtm"], r["calmar_mtm"],
                            b["n"], b["win"] if b["n"] else 0, b["mean"] if b["n"] else 0, ex, tail))


def print_control(ctrl):
    _say("\n==== label control: %d permutations of the industry labels across names (slip %.3f, rank "
         "priority); real value vs permuted p5 / p50 / p95, pct = share of permutations below the real value"
         % (ctrl[0]["perms"] if ctrl else 0, c.SLIP))
    for scope in SCOPES:
        for k in SLOTS_MAIN:
            for kl in [klabel(x) for x in KS[1:]]:
                r = p24._pick(ctrl, scope=scope, slots=k, k=kl)
                if r is None:
                    continue
                _say("  %-3s slots %d %-3s | CAGR %5.1f vs %5.1f/%5.1f/%5.1f (pct %3.0f) | MDDmtm %6.1f vs "
                     "%6.1f/%6.1f/%6.1f (pct %3.0f) | Calmar %4.2f vs %4.2f/%4.2f/%4.2f (pct %3.0f) | "
                     "blocked %3.0f vs %3.0f/%3.0f/%3.0f"
                     % (scope, k, kl, r["cagr"], r["cagr_rnd_p5"], r["cagr_rnd_p50"], r["cagr_rnd_p95"],
                        r["cagr_pct"], r["mdd_mtm"], r["mdd_mtm_rnd_p5"], r["mdd_mtm_rnd_p50"],
                        r["mdd_mtm_rnd_p95"], r["mdd_mtm_pct"], r["calmar_mtm"], r["calmar_mtm_rnd_p5"],
                        r["calmar_mtm_rnd_p50"], r["calmar_mtm_rnd_p95"], r["calmar_mtm_pct"],
                        r["skip_ind"], r["skip_ind_rnd_p5"], r["skip_ind_rnd_p50"], r["skip_ind_rnd_p95"]))


def print_bands(band):
    for slip in SLIPS:
        for scope in SCOPES:
            _say("\n  -- band (%d shuffles), slip %.3f, scope %s   p50 [p10..p90]; d = cap book - name book "
                 "on the same draw, (+/-) = share of draws better / worse" % (BAND_ITERS, slip, scope))
            _say("     slots k     CAGR                 CAGR<=2025         MDDmtm p50 [p10]  Calmar | "
                 "dCAGR p50 (+/-)    dMDDmtm p50 (+/-)   dCalmar p50 (+/-)  blocked p50")
            for k in SLOTS:
                for kl in [klabel(x) for x in KS]:
                    r = p24._pick(band, slip=slip, scope=scope, slots=k, k=kl)
                    if r is None:
                        continue
                    tail = ""
                    if kl != "name":
                        tail = ("%+5.2f (%3.0f/%3.0f)   %+5.2f (%3.0f/%3.0f)   %+5.2f (%3.0f/%3.0f)   %4.0f"
                                % (r["d_cagr_p50"], r["d_cagr_share_pos"], r["d_cagr_share_neg"],
                                   r["d_mdd_mtm_p50"], r["d_mdd_mtm_share_pos"], r["d_mdd_mtm_share_neg"],
                                   r["d_calmar_mtm_p50"], r["d_calmar_mtm_share_pos"],
                                   r["d_calmar_mtm_share_neg"], r["skip_ind_p50"]))
                    _say("     %3d  %-5s %5.1f [%5.1f..%5.1f]  %5.1f [%5.1f..%5.1f]  %6.1f [%6.1f]  %5.2f | %s"
                         % (k, kl, r["cagr_p50"], r["cagr_p10"], r["cagr_p90"],
                            r["cagr_cut_p50"], r["cagr_cut_p10"], r["cagr_cut_p90"],
                            r["mdd_mtm_p50"], r["mdd_mtm_p10"], r["calmar_mtm_p50"], tail))


def print_verdict(v):
    _say("\n==== pre-registered reading (slip %.3f, slots %s, REC and OLD each on their own):" % (c.SLIP, SLOTS_MAIN))
    for kl, r in v.items():
        _say("  %s: %s" % (kl, "ADOPT candidate" if r["adopt"] else "information only"))
        for cell in r["cells"]:
            _say("     %s slots %d: MDDmtm better in %3.0f%% of draws, dCalmar %+5.2f, dCAGR %+5.2f, "
                 "dCAGR<=2025 %+5.2f -> %s" % (cell["scope"], cell["slots"], cell["d_mdd_share"],
                                               cell["d_calmar"], cell["d_cagr"], cell["d_cagr_cut"],
                                               "ok" if cell["ok"] else "fail"))


# ================================================================== main
def main():
    t0 = time.time()
    assert c.BASE is m.BASE
    U = p24.Universe("research")
    b0, b1 = U.frames[0.0], U.frames[c.SLIP]
    _say(c._window_line(b0, "research slip 0    "))
    _say(c._window_line(b1, "research slip %.3f" % c.SLIP))
    info = industry_map(b0["sid"].astype(str))
    ind = info["ind"]
    par = cmd_parity(U, ind)
    pr = premise(U, b0, ind, info["names"])
    print_premise(pr, info)
    single = singles(U, ind)
    _say("singles: %d runs (%.0fs)" % (len(single), time.time() - t0))
    band = bands(U, ind, BAND_ITERS) if BAND_ITERS > 0 else []
    ctrl = label_control(U, ind, CTRL_PERMS) if CTRL_PERMS > 0 else []
    _say("label control: %d permutations (%.0fs)" % (CTRL_PERMS, time.time() - t0))
    print_singles(single)
    if band:
        print_bands(band)
    if ctrl:
        print_control(ctrl)
    v = verdict(band) if band else {}
    if v:
        print_verdict(v)
    out = dict(item="R5-industry", built=time.strftime("%Y-%m-%d %H:%M"),
               rule="sandbox_money.BASE (scanner.exit_rules.DEFAULT_RULE)",
               rule_legs={k: (list(x) if isinstance(x, tuple) else x) for k, x in m.BASE.items()},
               slip=c.SLIP, windows=dict(REC=">= %s" % c.RECENT_FROM, OLD="< %s" % c.RECENT_FROM),
               slots=list(SLOTS), ks=[klabel(k) for k in KS], band_iters=BAND_ITERS,
               ctrl_perms=CTRL_PERMS, seed=c.SEED,
               cutoff=CUTOFF, criteria=dict(min_share_better=MIN_SHARE_BETTER, max_cagr_loss=MAX_CAGR_LOSS),
               industry=dict(updated_at=info["updated_at"], sources=info["sources"],
                             unknown=info["unknown"], groups={s: ind[s] for s in sorted(ind)},
                             names=info["names"]),
               universe=dict(n=len(b0), n_rec=int((b0["window"] == "REC").sum()),
                             n_old=int((b0["window"] == "OLD").sum())),
               parity=par, premise=pr, single=single, band=band, control=ctrl, verdict=v,
               runtime_s=round(time.time() - t0, 1))
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(jsonable(out), f, indent=1)
    _say("wrote %s (%.0fs)" % (OUT_JSON, time.time() - t0))


if __name__ == "__main__":
    main()
