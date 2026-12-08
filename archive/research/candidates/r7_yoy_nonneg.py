"""Candidate r7-yoy-nonneg (registered 2026-12-08). ASCII only.

DROP the baseline trade when the latest monthly revenue that is public at the
signal day has a year-on-year change below zero; take everything else.

  yoy   = rev(M) / rev(same month last year) - 1, M = the latest month public
          on signal day t (month M is visible only on signal days AFTER the
          10th of month M+1, rolled to the next session: sandbox_r4_p26
          .visible_month). Class "neg" means yoy < 0. Computed by
          archive/research/sandbox_r7_features.py revenue_features() (the
          section Q.0 definition; imported, not re-implemented).
  keep  = class is not "neg". Missing revenue (no row, no last-year figure) is
          TAKEN: the discovery comparison was "neg" versus the rest.

STATUS OF THE EVIDENCE: this is a POST-HOC lead. It was read off the round-7
discovery table (BACKTEST_LOG Q.2 / Q.4: cell `YoY < 0`, -1.23 pp, adjusted p
0.122 in the after-the-fact family of 55 main effects; in the pre-registered
family of 533 cells no cell passed, smallest adjusted p 0.154). It was never
tested on the 556 baseline trades. The monthly tool now evaluates the mask on those 556 trades
(that is what a gate run is); the only NEW evidence is trades whose signal day
is after the registration date. Revenue figures are the latest-revised pages
on MOPS, not first-published numbers. Nothing in the live rule changed.

keep_mask(ts, df) -> bool array (True = take); coverage(ts, df) -> bool array
(True = a YoY figure is available for that trade).
"""
import os
import sys
import tempfile

import numpy as np

NEG = "neg"


def take_mask(yoy_cls):
    """Pure rule: drop class "neg"; everything else (incl. missing) is taken."""
    return np.array([c != NEG for c in yoy_cls], bool)


def available_mask(yoy_cls):
    return np.array([isinstance(c, str) for c in yoy_cls], bool)


def _yoy_cls(ts):
    """Revenue YoY class of every trade in ts (same order), via the round-7
    feature code."""
    research = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if research not in sys.path:
        sys.path.insert(0, research)
    os.environ.setdefault("R7_DIR", os.path.join(tempfile.gettempdir(), "yentool_round7"))
    import sandbox_r7_features as ft
    F = ft.features_for_pairs([(t["sid"], t["sig"]) for t in ts])
    return list(F["yoy_cls"].astype(object))


def keep_mask(ts, df):
    return take_mask(_yoy_cls(ts))


def coverage(ts, df):
    return available_mask(_yoy_cls(ts))
