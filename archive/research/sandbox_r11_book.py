"""
sandbox_r11_book.py -- round 11 (section U of docs/BACKTEST_LOG.md): the
combined book for the low-turnover revenue sleeve (L1 / L2). The scanner's
556-trade strict-slot book (3 / 5 / 8 slots, REC and OLD ledger periods, 200
same-day shuffles, stress line), the sleeve funded from idle cash exactly as in
round 10 (sandbox_r10_book: one Sleeve per month, 30% of equity or the idle
cash, re-sizing from month to month costs nothing), and the same slot filled
with 0050 instead (U8). ASCII only.

Pre-registered in docs/BACKTEST_LOG.md section U.0; definitions frozen there.

The only differences from round 10: the stand-alone run is the quarterly
hysteresis run of sandbox_r11_rev (a month in which nothing is traded has a
plain valuation ratio, no cost), and the 0050 slot is "on" in every month in
which the revenue sleeve holds at least one name.

Commands (run with PYTHONDONTWRITEBYTECODE=1):
  python archive/research/sandbox_r11_book.py base   # R11-base.json (556 trades, parity, round-9 cells)
  python archive/research/sandbox_r11_book.py run    # R11-book.json (U7, U8)
"""
import os
import shutil
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import sandbox_r11_rev as r11                              # noqa: E402  (sets the round-10 output dir)
import sandbox_r10_rev as rv                               # noqa: E402
import sandbox_r10_book as bk10                            # noqa: E402

k9, b, c = bk10.k9, bk10.b, bk10.c
SLOTS = bk10.SLOTS
FUND = bk10.FUND
BAND_ITERS = int(os.environ.get("R11_BAND_ITERS", "200"))
say = r11.say


def cmd_base():
    """Reproduce 556 @ 70.81 / 69.52 and the baseline book cells (round 10's
    own `base`), then keep the file under a round-11 name."""
    bk10.BAND_ITERS = BAND_ITERS
    bk10.cmd_base()
    src = os.path.join(r11.OUT_DIR, "R10-base.json")
    dst = os.path.join(r11.OUT_DIR, "R11-base.json")
    shutil.copyfile(src, dst)
    say("copied %s -> %s" % (src, dst))


def variant_sleeves(st, spec, phase):
    """(revenue sleeves, 0050 sleeves, stand-alone run) for one variant and
    phase on the stress line. The 0050 slot is on wherever the sleeve holds
    at least one name."""
    run = r11.run_sched(st, spec, phase, daily=True)
    rev_sl = bk10.revenue_sleeves(run)
    on = [bool(x > 0) for x in run["n_hold"]]
    etf_sl = bk10.etf_sleeves(st, run["rebs"], on)
    return rev_sl, etf_sl, run


def cmd_run():
    t0 = time.time()
    env = k9.frozen_env()
    assert list(env.cal) == rv.trade_calendar_from_db(), "calendar differs from the research calendar"
    st = rv.build_study()
    assert list(st.mkt.cal) == list(env.cal)
    sets, runs = {}, {}
    names = []
    for label, gated in (("L1", False), ("L2", True)):
        spec = r11.Spec(gated=gated)
        for ph in r11.PHASES:
            var = label + r11.PHASE_NAME[ph]
            rev_sl, etf_sl, run = variant_sleeves(st, spec, ph)
            sets[var + "_rev"], sets[var + "_etf"] = rev_sl, etf_sl
            runs[var] = run
            names.append(var)
            say("%s: %d revenue sleeve-months, %d 0050 sleeve-months, first %s last %s"
                % (var, len(rev_sl), len(etf_sl), run["yms"][0], run["yms"][-1]))
    res, spans, canon = {}, {}, {}
    for scope in c.WINDOWS:
        acc, span = bk10.band_scope(env, sets, scope, BAND_ITERS)
        res[scope] = {k: bk10.summarize(acc, k, list(sets)) for k in SLOTS}
        spans[scope] = [env.cal[span[0]], env.cal[span[1]]]
    for scope in ("ALL",) + tuple(c.WINDOWS):
        canon[scope], sp = bk10.single_path(env, sets, scope)
        spans.setdefault(scope, [env.cal[sp[0]], env.cal[sp[1]]])
    verdict = bk10.judge(res, names)
    out = dict(item="U-book", built=time.strftime("%Y-%m-%d %H:%M"), iters=BAND_ITERS, fund=FUND,
               spans=spans, sleeve_months={n: len(v) for n, v in sets.items()},
               bands=res, single_path=canon, judge=verdict, runtime_s=round(time.time() - t0, 1))
    rv.write_json("R11-book.json", out)
    for var in names:
        say("%s: U7 %s U8 %s" % (var, verdict[var]["T7"], verdict[var]["T8"]))
        for key, row in verdict[var]["cells"].items():
            say("  %s dCAGR rev %+.2f etf %+.2f dMDD %+.2f share %.0f%% U7 %s U8 %s"
                % (key, row["dcagr_rev"], row["dcagr_etf"], row["dmdd_rev"], row["share_pos"],
                   row["T7"], row["T8"]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "base":
        cmd_base()
    elif cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: base | run")
