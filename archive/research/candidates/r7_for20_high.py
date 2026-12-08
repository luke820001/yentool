"""Candidate r7-for20-high (registered 2026-12-08). ASCII only.

TAKE the baseline trade only when the foreign-investor 20-day net buy is in
the top tercile of the round-7 discovery sample.

  for20 = sum(Foreign_Net over sessions t-20..t-1) / sum(Volume_Lot over the
          same sessions that have institutional data), clipped to [-1, 1];
          at least 15 data days; t = signal day; nothing from day t or later.
          Computed by archive/research/sandbox_r7_features.py (the section Q.0
          definition; imported, not re-implemented).
  keep  = for20 > CUT. A missing for20 is NOT taken (a missing value is not in
          the "high" cell).

STATUS OF THE EVIDENCE: this is a POST-HOC lead. It was read off the round-7
discovery table (BACKTEST_LOG Q.2 / Q.4: cell `for20 high`, +1.09 pp, adjusted
p 0.154 in the pre-registered family of 533 cells; 0.060 only in the
after-the-fact family of 55 main effects). It was never tested on the 556
baseline trades. The monthly tool now evaluates the mask on those 556 trades
(that is what a gate run is); the only NEW evidence is trades whose signal day
is after the registration date. Nothing in the live rule changed.

keep_mask(ts, df) -> bool array (True = take); coverage(ts, df) -> bool array
(True = for20 is available for that trade).
"""
import os
import sys
import tempfile

import numpy as np

# 66.7th percentile of for20 on the FIRST time half of the round-7 discovery
# sample (DISC rows of features.pkl with signal date <= 2023-12-12; 1,879
# values), np.percentile(v, 200 / 3). Source: R7-discovery.json
# ("cuts" -> "for20" -> second value; BACKTEST_LOG Q.2 prints it rounded as
# +1.61%) and recomputed from features.pkl exactly as
# archive/research/sandbox_r7_discover.py tercile_cuts() does: identical.
CUT = 0.016098309358528406


def take_mask(for20):
    """Pure rule: take when for20 > CUT; a missing value is not taken."""
    x = np.asarray(for20, dtype=float)
    out = np.zeros(len(x), bool)
    ok = ~np.isnan(x)
    out[ok] = x[ok] > CUT
    return out


def available_mask(for20):
    return ~np.isnan(np.asarray(for20, dtype=float))


def _for20(ts):
    """for20 of every trade in ts (same order), via the round-7 feature code."""
    research = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if research not in sys.path:
        sys.path.insert(0, research)
    os.environ.setdefault("R7_DIR", os.path.join(tempfile.gettempdir(), "yentool_round7"))
    import sandbox_r7_features as ft
    F = ft.features_for_pairs([(t["sid"], t["sig"]) for t in ts])
    return F["for20"].to_numpy(float)


def keep_mask(ts, df):
    return take_mask(_for20(ts))


def coverage(ts, df):
    return available_mask(_for20(ts))
