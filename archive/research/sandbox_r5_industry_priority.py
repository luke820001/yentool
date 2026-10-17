"""
sandbox_r5_industry_priority.py -- round 5 follow-up (2026-10-17),
BACKTEST_LOG section O.9. ASCII only.

Question (the one lead section O left): a signal that enters while another
name of its industry is already held averaged more than one entering an
industry the book does not hold (pair statistic +3.19 vs +1.91). A cap on
such entries was rejected (O.7). The mirror is a PRIORITY, not a block: on
a day with more candidates than free slots, offer the candidates whose
industry is already held FIRST (rank order kept inside each part), the
rest after. Reference: rank priority = M.4's strict book with one position
per name (sandbox_r5_industry_cap.run_book(kmax=None) == p24 name book).
'held_last' (the same candidates moved BEHIND the rest) is run as the
mirror image: a real effect should flip sign, noise should not.

The held set is the morning book (strict: a position exiting today is
still held, the same convention as the name rule), fixed for the day, so
the order is known at the open and the rule is executable. Only the offer
order changes; sizes, exits, slot reuse and the name rule are the same
code path, asserted equal to the reference on every scope x slip x slot
count before anything is scored.

Also measured (the number section O did not print): in the UNLIMITED
book, the signals that enter with >= 1 other name of their industry open
versus the signals that do not -- n, win, mean, exit mix, per window --
with the labels permuted across names as the control for the difference.

Scored as in O: CAGR / MTM max drawdown / Calmar, the CAGR truncated at
2025-12-31, BAND_ITERS same-day shuffles paired with the reference on the
same draw, CTRL_PERMS label permutations (the I.4 control). The priority
matters only when a day offers more candidates than free slots; `bind`
counts those days, `swapped` the trades the priority book took that the
reference did not.

Pre-registered reading (written before the run): adopt 'held_first' only
if, at the SLIP stress, at slots 3 / 4 / 5, in BOTH REC and OLD on their
own, dCAGR p50 > 0 AND CAGR higher in >= 80% of draws AND the MTM MDD p50
not more than 1 pp deeper AND dCAGR<=2025 p50 > 0 AND the real labels'
CAGR at or above the 90th percentile of the permuted-label books. Anything
less is information.

    PYTHONDONTWRITEBYTECODE=1 python -X utf8 archive/research/sandbox_r5_industry_priority.py
Needs the r4_common cache and data/stock_industry.json. $R5_BAND_ITERS
(default 120), $R5_CTRL_PERMS (default 30); output JSON at
$R4_OUT_DIR/R5-industry-priority.json (default CACHE/results). ~1 min.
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
import sandbox_r5_industry_cap as r5                         # noqa: E402  (section O harness)

_say = p24._say
jsonable = p24.jsonable

SLOTS_MAIN = (3, 4, 5)
SLOTS = (3, 4, 5, 8)                 # 8 almost never queues: shown as the control row
MODES = (None, "first", "last")      # None = rank priority (the name book), the reference
SCOPES = r5.SCOPES
SLIPS = r5.SLIPS
BAND_ITERS = int(os.environ.get("R5_BAND_ITERS", "120"))
CTRL_PERMS = int(os.environ.get("R5_CTRL_PERMS", "30"))
CUTOFF = r5.CUTOFF
EXITS = r5.EXITS
MIN_SHARE_BETTER = 80.0
MAX_MDD_LOSS = 1.0
MIN_CTRL_PCT = 90.0

OUT_DIR = r5.OUT_DIR
OUT_JSON = os.path.join(OUT_DIR, "R5-industry-priority.json")


def mlabel(mode):
    return "rank" if mode is None else "held_" + mode


# =================================================================== book
def run_book(A, slots, mode=None):
    """r5.run_book(kmax=None) -- the same arithmetic in the same order --
    except that a day's candidates are re-ordered before they are offered
    (mode 'first': industry-already-held candidates ahead of the rest,
    'last': behind; rank order kept inside each part). mode None is the
    reference and must equal r5.run_book(A, slots, None) bit for bit."""
    exit_, ret, ato, sid, ind = A["exit"], A["ret"], A["ato"], A["sid"], A["ind"]
    eq, open_, curve, peak = 1.0, [], [], 0
    taken, sizes, skip_slot, skip_name = [], [], [], []
    moved_days, bind_days = 0, 0
    for day in A["days"]:
        still = []
        for pos in open_:
            if pos[0] < day:
                eq += pos[2] * pos[1] / 100
            else:
                still.append(pos)
        open_ = still
        cands = A["by_day"].get(day, ())
        if mode is not None and len(cands) > 1:
            held = set(p[5] for p in open_)
            a = [i for i in cands if ind[i] in held]
            b = [i for i in cands if ind[i] not in held]
            new = a + b if mode == "first" else b + a
            if new != list(cands):
                moved_days += 1
                if len(cands) > max(0, slots - len(open_)):
                    bind_days += 1
            cands = new
        for i in cands:
            if len(open_) >= slots:
                skip_slot.append(i)
                continue
            if any(p[4] == sid[i] for p in open_):
                skip_name.append(i)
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
                skip_ind=np.array([], int), dup=0, peak=peak, offered=len(A["entry"]),
                moved_days=moved_days, bind_days=bind_days)


def summarize(U, A, run, slots, detail=False, ref=None):
    s = r5.summarize(U, A, run, slots, detail=detail, ref=ref)
    s["bind"] = run["bind_days"]
    s["moved"] = run["moved_days"]
    s["swapped"] = int(len(set(run["taken"].tolist()) - set(ref["taken"].tolist()))) if ref is not None else 0
    return s


# ================================================================ parity
def cmd_parity(U, ind):
    worst, n = 0.0, 0
    for slip in SLIPS:
        for scope in SCOPES:
            A = r5.arrays(U.frame(slip, scope).sort_values(["entry", "rank"]), U, ind)
            for k in SLOTS:
                mine = run_book(A, k, None)
                theirs = r5.run_book(A, k, None)
                p = p24.run_book(A, k, mode="strict", per_name=True)
                worst = max(worst, float(np.abs(mine["eqs"] - theirs["eqs"]).max()),
                            float(np.abs(mine["eqs"] - p["eqs"]).max()))
                assert (mine["taken"] == theirs["taken"]).all() and (mine["taken"] == p["taken"]).all()
                n += 1
    assert worst < 1e-12, worst
    _say("parity: rank book == r5 name book == p24 name book on %d runs (max |diff| %.1e)" % (n, worst))
    return dict(runs=n, max_abs_diff=worst)


# ============================================================= follower
def same_open_counts(A, U, ind_of):
    """Per signal: other names of its industry still held at its entry open
    in the UNLIMITED book (strict), for the frame behind A (entry order)."""
    s = np.array([U.sidx[x] for x in A["entry"]])
    e = np.array([U.sidx[x] for x in A["exit"]])
    code = np.array([ind_of[x] for x in A["sid"]], object)
    sid = A["sid"]
    n = len(s)
    out = np.zeros(n, int)
    for j in range(n):
        m = (e[:j] >= s[j]) & (code[:j] == code[j]) & (sid[:j] != sid[j])
        out[j] = int(m.sum())
    return out


def follower(U, ind, perms, seed=c.SEED):
    rows = []
    rng = np.random.default_rng(seed)
    sids = sorted(ind)
    labels = [ind[x] for x in sids]
    for slip in SLIPS:
        for scope in SCOPES:
            df = U.frame(slip, scope).sort_values(["entry", "rank"])
            A = r5.arrays(df, U, ind)
            so = same_open_counts(A, U, ind)
            groups = dict(none=np.where(so == 0)[0], ge1=np.where(so >= 1)[0], ge2=np.where(so >= 2)[0])
            cell = dict(slip=slip, scope=scope)
            for g_, idx in groups.items():
                cell[g_] = r5.mix(A, idx)
            raw = A["raw"]
            a, b = raw[groups["ge1"]], raw[groups["none"]]
            diff = float(a.mean() - b.mean()) if len(a) and len(b) else np.nan
            se = float(np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))) if len(a) > 1 and len(b) > 1 else np.nan
            cell["diff"], cell["z"] = diff, (diff / se if se else np.nan)
            sims = []
            for _ in range(perms):
                perm = dict(zip(sids, rng.permutation(labels)))
                so_p = same_open_counts(A, U, perm)
                ap, bp = raw[so_p >= 1], raw[so_p == 0]
                sims.append(float(ap.mean() - bp.mean()) if len(ap) and len(bp) else np.nan)
            sims = np.array(sims, float)
            if len(sims):
                cell["diff_rnd_p5"], cell["diff_rnd_p50"], cell["diff_rnd_p95"] = np.nanpercentile(sims, [5, 50, 95])
                cell["diff_pct"] = 100 * float(np.nanmean(sims < diff - 1e-12))
            rows.append(cell)
    return rows


# =============================================================== studies
def singles(U, ind):
    rows = []
    for slip in SLIPS:
        for scope in SCOPES:
            A = r5.arrays(U.frame(slip, scope).sort_values(["entry", "rank"]), U, ind)
            for k in SLOTS:
                ref = run_book(A, k, None)
                for mode in MODES:
                    run = ref if mode is None else run_book(A, k, mode)
                    s = summarize(U, A, run, k, detail=True, ref=None if mode is None else ref)
                    s.update(slip=slip, scope=scope, slots=k, mode=mlabel(mode))
                    rows.append(s)
    return rows


BAND_KEYS = ("cagr", "mdd", "mdd_mtm", "calmar_mtm", "cagr_cut", "final", "taken", "bind", "swapped")


def bands(U, ind, iters):
    """Same-day priority shuffled `iters` times per scope (the reference's
    tie-break); the same draw feeds both slips, every slot count and every
    mode, so cells pair. Inside a draw the priority modes re-order that
    draw's queue, so the reference is the shuffled rank book."""
    out = []
    for scope in SCOPES:
        t0 = time.time()
        base0 = U.frame(0.0, scope)
        rng = np.random.default_rng(c.SEED)
        acc = {}
        for _ in range(iters):
            key = pd.Series(rng.random(len(base0)), index=base0.index)
            order = base0.assign(rank=key).sort_values(["entry", "rank"]).index
            for slip in SLIPS:
                A = r5.arrays(U.frame(slip, scope).loc[order], U, ind)
                for k in SLOTS:
                    ref = run_book(A, k, None)
                    for mode in MODES:
                        run = ref if mode is None else run_book(A, k, mode)
                        s = summarize(U, A, run, k, ref=None if mode is None else ref)
                        acc.setdefault((slip, k, mode), []).append([s[x] for x in BAND_KEYS])
        for (slip, k, mode), vals in acc.items():
            a = np.array(vals, float)
            q = np.nanpercentile(a, [10, 50, 90], axis=0)
            row = dict(scope=scope, slip=slip, slots=k, mode=mlabel(mode), iters=iters)
            for j, x in enumerate(BAND_KEYS):
                row[x + "_p10"], row[x + "_p50"], row[x + "_p90"] = q[0, j], q[1, j], q[2, j]
            if mode is not None:
                b = np.array(acc[(slip, k, None)], float)
                for x in ("cagr", "mdd_mtm", "calmar_mtm", "cagr_cut"):
                    j = BAND_KEYS.index(x)
                    dd = a[:, j] - b[:, j]
                    qd = np.nanpercentile(dd, [10, 50, 90])
                    row["d_" + x + "_p10"], row["d_" + x + "_p50"], row["d_" + x + "_p90"] = qd
                    row["d_" + x + "_share_pos"] = 100 * float((dd > 1e-12).mean())
                    row["d_" + x + "_share_neg"] = 100 * float((dd < -1e-12).mean())
                    row["d_" + x + "_mean"] = float(dd.mean())
            out.append(row)
        _say("  band %s: %d draws, %.0fs" % (scope, iters, time.time() - t0))
    return out


CTRL_KEYS = ("cagr", "mdd_mtm", "calmar_mtm", "bind", "swapped")


def label_control(U, ind, perms, seed=c.SEED):
    """Labels permuted across names (group sizes kept) `perms` times; the
    single path (rank tie-break, SLIP stress) re-run with the priority.
    pct = share of permutations whose value is below the real one (for the
    MDD that means deeper than the real one)."""
    rng = np.random.default_rng(seed)
    sids = sorted(ind)
    labels = [ind[x] for x in sids]
    frames = {scope: U.frame(c.SLIP, scope).sort_values(["entry", "rank"]) for scope in SCOPES}

    def cells(lab):
        out = {}
        for scope in SCOPES:
            A = r5.arrays(frames[scope], U, lab)
            for k in SLOTS_MAIN:
                ref = run_book(A, k, None)
                for mode in MODES[1:]:
                    s = summarize(U, A, run_book(A, k, mode), k, ref=ref)
                    out[(scope, k, mode)] = [s[x] for x in CTRL_KEYS]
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
        row = dict(scope=key[0], slots=key[1], mode=mlabel(key[2]), perms=perms)
        for j, x in enumerate(CTRL_KEYS):
            r = real[key][j]
            q = np.percentile(a[:, j], [5, 50, 95])
            row[x] = r
            row[x + "_rnd_p5"], row[x + "_rnd_p50"], row[x + "_rnd_p95"] = q
            row[x + "_pct"] = 100 * float(((a[:, j] < r - 1e-12).sum()
                                           + 0.5 * (np.abs(a[:, j] - r) <= 1e-12).sum()) / len(a))
        rows.append(row)
    return rows


def verdict(band, ctrl):
    out = {}
    for mode in MODES[1:]:
        ml = mlabel(mode)
        cells, ok_all = [], True
        for scope in c.WINDOWS:
            for k in SLOTS_MAIN:
                r = p24._pick(band, scope=scope, slip=c.SLIP, slots=k, mode=ml)
                cc = p24._pick(ctrl, scope=scope, slots=k, mode=ml)
                if r is None:
                    continue
                pct = cc["cagr_pct"] if cc else np.nan
                ok = (r["d_cagr_p50"] > 0 and r["d_cagr_share_pos"] >= MIN_SHARE_BETTER
                      and r["d_mdd_mtm_p50"] >= -MAX_MDD_LOSS and r["d_cagr_cut_p50"] > 0
                      and (pct >= MIN_CTRL_PCT if cc else False))
                cells.append(dict(scope=scope, slots=k, ok=bool(ok), d_cagr=r["d_cagr_p50"],
                                  d_cagr_share=r["d_cagr_share_pos"], d_mdd=r["d_mdd_mtm_p50"],
                                  d_cagr_cut=r["d_cagr_cut_p50"], d_calmar=r["d_calmar_mtm_p50"], ctrl_pct=pct))
                ok_all = ok_all and ok
        out[ml] = dict(adopt=bool(ok_all and cells), cells=cells)
    return out


# ============================================================== printing
def print_follower(rows):
    _say("\n==== unlimited book: signals entering with >= 1 other name of their industry open vs none "
         "(diff = mean ge1 - mean none; rnd = labels permuted across names, pct = share of permutations below real)")
    for r in rows:
        g0, g1, g2 = r["none"], r["ge1"], r["ge2"]

        def f(g):
            return "n %3d %5.1f%% %+5.2f  %s" % (g["n"], g["win"], g["mean"],
                                               "/".join(str(g["why"][w]) for w in EXITS))
        _say("  slip %.3f %s | none: %s | ge1: %s | ge2: %s | diff %+5.2f z %+4.2f rnd %+5.2f/%+5.2f/%+5.2f pct %3.0f"
             % (r["slip"], r["scope"], f(g0), f(g1), f(g2), r["diff"], r["z"],
                r.get("diff_rnd_p5", np.nan), r.get("diff_rnd_p50", np.nan), r.get("diff_rnd_p95", np.nan),
                r.get("diff_pct", np.nan)))


def print_singles(single):
    for slip in SLIPS:
        for scope in SCOPES:
            _say("\n  -- single path (rank tie-break), slip %.3f, scope %s" % (slip, scope))
            _say("     slots mode        taken/off skip_slot name bind moved swap idle% | CAGR  CAGR<=25 MDDreal MDDmtm Calmar"
                 " | lost n mean  exits | subs n mean  exits")
            for k in SLOTS:
                for mode in MODES:
                    r = p24._pick(single, slip=slip, scope=scope, slots=k, mode=mlabel(mode))
                    if r is None:
                        continue
                    tail = ""
                    if mode is not None:
                        lo, su = r["lost"], r["substitutes"]
                        tail = "| %3d %+5.2f  %s | %3d %+5.2f  %s" % (
                            lo["n"], lo["mean"] if lo["n"] else 0.0, "/".join(str(lo["why"][w]) for w in EXITS),
                            su["n"], su["mean"] if su["n"] else 0.0, "/".join(str(su["why"][w]) for w in EXITS))
                    _say("     %3d  %-10s %3d/%3d   %3d     %3d  %3d  %3d  %3d  %4.1f | %5.1f  %5.1f   %6.1f  %6.1f  %4.2f %s"
                         % (k, r["mode"], r["taken"], r["offered"], r["skip_slot"], r["skip_name"], r["bind"],
                            r["moved"], r["swapped"], r["idle"], r["cagr"], r["cagr_cut"], r["mdd"], r["mdd_mtm"],
                            r["calmar_mtm"], tail))


def print_bands(band):
    for slip in SLIPS:
        for scope in SCOPES:
            _say("\n  -- band (%d shuffles), slip %.3f, scope %s   p50 [p10..p90]; d = priority book - rank book "
                 "on the same draw, (+/-) = share of draws better / worse" % (BAND_ITERS, slip, scope))
            _say("     slots mode        CAGR                 CAGR<=2025         MDDmtm p50 [p10]  Calmar | "
                 "dCAGR p50 (+/-)    dMDDmtm p50 (+/-)   dCalmar p50 (+/-)  dCAGR<=25  bind  swap")
            for k in SLOTS:
                for mode in MODES:
                    r = p24._pick(band, slip=slip, scope=scope, slots=k, mode=mlabel(mode))
                    if r is None:
                        continue
                    tail = ""
                    if mode is not None:
                        tail = ("%+5.2f (%3.0f/%3.0f)   %+5.2f (%3.0f/%3.0f)   %+5.2f (%3.0f/%3.0f)   %+5.2f   %4.0f  %4.0f"
                                % (r["d_cagr_p50"], r["d_cagr_share_pos"], r["d_cagr_share_neg"],
                                   r["d_mdd_mtm_p50"], r["d_mdd_mtm_share_pos"], r["d_mdd_mtm_share_neg"],
                                   r["d_calmar_mtm_p50"], r["d_calmar_mtm_share_pos"],
                                   r["d_calmar_mtm_share_neg"], r["d_cagr_cut_p50"], r["bind_p50"], r["swapped_p50"]))
                    _say("     %3d  %-10s %5.1f [%5.1f..%5.1f]  %5.1f [%5.1f..%5.1f]  %6.1f [%6.1f]  %5.2f | %s"
                         % (k, r["mode"], r["cagr_p50"], r["cagr_p10"], r["cagr_p90"],
                            r["cagr_cut_p50"], r["cagr_cut_p10"], r["cagr_cut_p90"],
                            r["mdd_mtm_p50"], r["mdd_mtm_p10"], r["calmar_mtm_p50"], tail))


def print_control(ctrl):
    _say("\n==== label control: %d permutations of the industry labels across names (slip %.3f, rank tie-break); "
         "real value vs permuted p5 / p50 / p95, pct = share of permutations below the real value" % (CTRL_PERMS, c.SLIP))
    for r in ctrl:
        _say("  %s slots %d %-10s | CAGR %5.1f vs %5.1f/%5.1f/%5.1f (pct %3.0f) | MDDmtm %6.1f vs %6.1f/%6.1f/%6.1f (pct %3.0f)"
             " | Calmar %4.2f vs %4.2f/%4.2f/%4.2f (pct %3.0f) | bind %3.0f vs %3.0f/%3.0f/%3.0f | swap %3.0f vs %3.0f/%3.0f/%3.0f"
             % (r["scope"], r["slots"], r["mode"],
                r["cagr"], r["cagr_rnd_p5"], r["cagr_rnd_p50"], r["cagr_rnd_p95"], r["cagr_pct"],
                r["mdd_mtm"], r["mdd_mtm_rnd_p5"], r["mdd_mtm_rnd_p50"], r["mdd_mtm_rnd_p95"], r["mdd_mtm_pct"],
                r["calmar_mtm"], r["calmar_mtm_rnd_p5"], r["calmar_mtm_rnd_p50"], r["calmar_mtm_rnd_p95"],
                r["calmar_mtm_pct"], r["bind"], r["bind_rnd_p5"], r["bind_rnd_p50"], r["bind_rnd_p95"],
                r["swapped"], r["swapped_rnd_p5"], r["swapped_rnd_p50"], r["swapped_rnd_p95"]))


def print_verdict(v):
    _say("\n==== pre-registered reading (slip %.3f, slots %s, REC and OLD each on their own):" % (c.SLIP, SLOTS_MAIN))
    for ml, r in v.items():
        _say("  %s: %s" % (ml, "ADOPT candidate" if r["adopt"] else "information only"))
        for cell in r["cells"]:
            _say("     %s slots %d: dCAGR %+5.2f better in %3.0f%% of draws, dMDDmtm %+5.2f, dCAGR<=2025 %+5.2f, "
                 "dCalmar %+5.2f, label pct %3.0f -> %s"
                 % (cell["scope"], cell["slots"], cell["d_cagr"], cell["d_cagr_share"], cell["d_mdd"],
                    cell["d_cagr_cut"], cell["d_calmar"], cell["ctrl_pct"], "ok" if cell["ok"] else "fail"))


# ================================================================== main
def main():
    t0 = time.time()
    U = p24.Universe("research")
    b0, b1 = U.frames[0.0], U.frames[c.SLIP]
    _say(c._window_line(b0, "research slip 0    "))
    _say(c._window_line(b1, "research slip %.3f" % c.SLIP))
    info = r5.industry_map(b0["sid"].astype(str))
    ind = info["ind"]
    par = cmd_parity(U, ind)
    fol = follower(U, ind, CTRL_PERMS)
    _say("follower split: %d cells (%.0fs)" % (len(fol), time.time() - t0))
    single = singles(U, ind)
    _say("singles: %d runs (%.0fs)" % (len(single), time.time() - t0))
    band = bands(U, ind, BAND_ITERS) if BAND_ITERS > 0 else []
    ctrl = label_control(U, ind, CTRL_PERMS) if CTRL_PERMS > 0 else []
    _say("label control: %d permutations (%.0fs)" % (CTRL_PERMS, time.time() - t0))
    print_follower(fol)
    print_singles(single)
    if band:
        print_bands(band)
    if ctrl:
        print_control(ctrl)
    v = verdict(band, ctrl) if band else {}
    if v:
        print_verdict(v)
    out = dict(item="R5-industry-priority", built=time.strftime("%Y-%m-%d %H:%M"),
               rule="sandbox_money.BASE (scanner.exit_rules.DEFAULT_RULE)",
               slip=c.SLIP, windows=dict(REC=">= %s" % c.RECENT_FROM, OLD="< %s" % c.RECENT_FROM),
               slots=list(SLOTS), modes=[mlabel(x) for x in MODES], band_iters=BAND_ITERS,
               ctrl_perms=CTRL_PERMS, seed=c.SEED, cutoff=CUTOFF,
               criteria=dict(min_share_better=MIN_SHARE_BETTER, max_mdd_loss=MAX_MDD_LOSS, min_ctrl_pct=MIN_CTRL_PCT),
               industry=dict(updated_at=info["updated_at"], unknown=info["unknown"]),
               universe=dict(n=len(b0), n_rec=int((b0["window"] == "REC").sum()),
                             n_old=int((b0["window"] == "OLD").sum())),
               parity=par, follower=fol, single=single, band=band, control=ctrl, verdict=v,
               runtime_s=round(time.time() - t0, 1))
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(jsonable(out), f, indent=1)
    _say("wrote %s (%.0fs)" % (OUT_JSON, time.time() - t0))


if __name__ == "__main__":
    main()
