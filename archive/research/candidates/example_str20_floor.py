"""FORMAT EXAMPLE ONLY -- not a live candidate. ASCII only.

A candidate module exposes ONE function

    keep_mask(ts, df) -> bool array, len(df)

  ts : the research trade dicts (r4_common universe format) of the baseline
       trades, in the same order as the rows of df;
  df : the baseline replay frame (columns sig, sid, ret, why, ...), one row
       per trade (provisional trades already removed).

True = the filter would TAKE that trade. The runner scores the mask with the
harness gate machinery (r4_common.report_filter); the module itself never
decides anything and never touches the live rule.

This example is the BACKTEST_LOG N.2 filter (regime-strength floor: take the
signal only when the TAIEX closed >= 4% above its own 20-day mean). It was
tested and REJECTED on the 556 trades (N.2), so its queue entry is disabled;
it exists to show the file format. Logic copied from
archive/research/sandbox_r5_str20.py (floor 0.04): a missing str20 is NOT kept.
"""
import numpy as np

FLOOR = 0.04


def keep_mask(ts, df):
    out = np.zeros(len(ts), bool)
    for i, t in enumerate(ts):
        v = t.get("str20")
        out[i] = v is not None and v == v and v >= FLOOR
    return out
