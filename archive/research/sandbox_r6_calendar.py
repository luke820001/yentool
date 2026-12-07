"""Round-6 P6-3 (2026-12-06): statutory disclosure calendar windows. ASCII only.
EXPLORATORY-grade family, low prior.

  cd D:/YenTool; PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 python -X utf8 archive/research/sandbox_r6_calendar.py

Signal day is "within 5 sessions before a deadline" when the first research
session on or after the deadline date D is 0..5 sessions after the signal day
(a deadline on a non-session day rolls forward to the next session, as the
rules do). Two fixed variants only:
  V1 quarterly/annual report deadlines: 03-31, 05-15, 08-14, 11-14
  V2 monthly revenue deadline: the 10th of every month
Descriptive split, then "skip those days" as a filter through report_filter.
Results -> $R4_OUT_DIR/R6-calendar.json (default CACHE/results); redirect stdout to R6-calendar.log.
"""
import os, sys, json, bisect
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "archive", "research"))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import numpy as np, pandas as pd
import r4_common as r4
OUT = os.environ.get("R4_OUT_DIR") or os.path.join(r4.CACHE, "results")
os.makedirs(OUT, exist_ok=True)

P = print
QUARTERLY = ((3, 31), (5, 15), (8, 14), (11, 14))


def deadline_sessions(cal, kind):
    """index (in cal) of the session each deadline falls on (rolled forward)."""
    y0, y1 = int(cal[0][:4]), int(cal[-1][:4])
    out = []
    for y in range(y0, y1 + 1):
        if kind == "quarterly":
            ds = ["%d-%02d-%02d" % (y, m, d) for m, d in QUARTERLY]
        else:
            ds = ["%d-%02d-10" % (y, m) for m in range(1, 13)]
        for d in ds:
            j = bisect.bisect_left(cal, d)
            if j < len(cal):
                out.append(j)
    return sorted(set(out))


def in_window(cal, sig, kind, k=5):
    idx = {d: i for i, d in enumerate(cal)}
    dl = deadline_sessions(cal, kind)
    m = []
    for s in sig:
        i = idx[s]
        j = bisect.bisect_left(dl, i)          # first deadline session >= i
        m.append(j < len(dl) and dl[j] - i <= k)
    return np.array(m, bool)


def st(df):
    s = r4.stats(df)
    return "n=%3d win %5.1f%% mean %+6.2f sum %+7.1f" % (s["n"], s["win"] if s["n"] else float("nan"),
                                                           s["mean"] if s["n"] else float("nan"), s["sum"])


def exit_mix(df):
    if not len(df):
        return "-"
    g = df.groupby("why")["ret"].agg(["size", "mean"])
    return " ".join("%s %d@%+.1f" % (k, r["size"], r["mean"]) for k, r in g.iterrows())


def main():
    ts, b0, bs = r4.base("research", "core")
    b0 = b0.reset_index(drop=True); bs = bs.reset_index(drop=True)
    cal = r4.trade_calendar()
    sig = list(b0["sig"])
    out = {}
    P("== sessions in the calendar: %d (%s .. %s)" % (len(cal), cal[0], cal[-1]))
    for kind in ("quarterly", "monthly"):
        inw = in_window(cal, sig, kind)
        share_days = in_window(cal, cal[100:], kind).mean()
        P("\n== variant %s: window = deadline session 0..5 sessions ahead; share of all sessions in window %.1f%%; "
          "share of baseline trades %.1f%%" % (kind, 100 * share_days, 100 * inw.mean()))
        for w in r4.WINDOWS:
            wm = r4.wmask(b0, w)
            P("  %s in-window : %s | %s" % (w, st(b0[wm & inw]), exit_mix(b0[wm & inw])))
            P("  %s outside   : %s | %s" % (w, st(b0[wm & ~inw]), exit_mix(b0[wm & ~inw])))
        r = b0["ret"].to_numpy(float)
        rng = np.random.default_rng(7)
        k = int(inw.sum()); sw = []; sm = []
        for _ in range(2000):
            idx = rng.choice(len(r), k, replace=False)
            sw.append(100 * (r[idx] > 0).mean()); sm.append(r[idx].mean())
        P("  in-window ALL: win %.1f%% (random same-size pct %.1f) mean %+.2f (pct %.1f)"
          % (100 * (r[inw] > 0).mean(), 100 * np.mean(np.array(sw) < 100 * (r[inw] > 0).mean()),
             r[inw].mean(), 100 * np.mean(np.array(sm) < r[inw].mean())))
        # per year, to see whether any difference is one year
        yrs = b0["sig"].str.slice(0, 4)
        rows = []
        for y in sorted(yrs.unique()):
            a = b0[(yrs == y) & inw]; o = b0[(yrs == y) & ~inw]
            rows.append("%s in %d/%.0f%% out %d/%.0f%%" % (y, len(a), 100 * (a.ret > 0).mean() if len(a) else float("nan"),
                                                           len(o), 100 * (o.ret > 0).mean() if len(o) else float("nan")))
        P("  per year (n/win): " + " | ".join(rows))
        keep = ~inw
        rep = r4.report_filter("skip signal days within 5 sessions before the %s deadlines" % kind, b0, keep,
                               base_slip=bs, slots=(3, 5, 8))
        P("   money band (100 draws, p50 CAGR / MDD) base vs kept:")
        bb = r4.money_band(b0, (3, 5, 8), iters=100); bk = r4.money_band(b0[keep], (3, 5, 8), iters=100)
        for (_, a_), (_, b_) in zip(bb.iterrows(), bk.iterrows()):
            P("     slots %d base %.1f / %.1f | kept %.1f / %.1f" % (a_.slots, a_.cagr_p50, a_.mdd_p50, b_.cagr_p50, b_.mdd_p50))
        out[kind] = dict(n_in=int(inw.sum()), seven_ok=rep["seven_ok"], money_ok=rep["money_ok"], control_ok=rep["control_ok"],
                         windows={w: dict(kept=rep["windows"][w]["kept"], base=rep["windows"][w]["base"],
                                          removed=rep["windows"][w]["removed"], gates=rep["windows"][w]["gates"],
                                          money_gates=rep["windows"][w]["money_gates"], diff_ci=rep["windows"][w]["diff_ci"])
                                  for w in r4.WINDOWS})
    json.dump(out, open(os.path.join(OUT, "R6-calendar.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
