"""Round-5 (2026-10-15, BACKTEST_LOG N.2): regime STRENGTH floor -- TAIEX
distance above its own 20MA on the signal day ('str20', the same number
scanner/market_regime publishes) -- scored as a FILTER under the full
round-4 gate set (seven gates + K.2 money + I.4 random-deletion control +
strict-slot account), plus the str20 of the live-window signal days.
ASCII only.

  python -X utf8 archive/research/sandbox_r5_str20.py [--taiex data/taiex.db]

Needs the r4_common cache (ROUND4_CACHE) and data/research_taiex.csv.
The tier table itself is `sandbox_stability.py regime`; this script adds the
gates that decide adoption.
"""
import argparse
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'archive', 'research'))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import r4_common as r4  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument('--taiex', default=os.path.join('data', 'taiex.db'),
                help='TAIEX table used for the live-window str20 (needs 20 bars before 2026-06-25)')
args = ap.parse_args()

ts, df0, dfs = r4.base('research', 'core')
tw = pd.read_csv(os.path.join('data', 'research_taiex.csv'))
tw['date'] = tw['date'].astype(str).str[:10]
c = pd.to_numeric(tw['close'], errors='coerce')
tw['str20'] = c / c.rolling(20).mean() - 1
m = dict(zip(tw['date'], tw['str20']))
s = df0['sig'].astype(str).str[:10].map(m)
print('str20 known for %d / %d trades; quantiles:' % (s.notna().sum(), len(s)),
      s.quantile([.1, .25, .5, .75, .9]).round(4).to_dict())
for floor in (0.01, 0.022, 0.03, 0.04):
    keep = (s >= floor).fillna(False).to_numpy()
    r4.report_filter('str20 floor %.3f (take only when TAIEX >= %.1f%% above 20MA)'
                     % (floor, 100 * floor), df0, keep, base_slip=dfs, slots=(3, 5, 8))
    print()

# live window: str20 on each tradable signal day of the 2026-06-25.. record
try:
    con = sqlite3.connect(args.taiex)
    t = pd.read_sql_query('select date, close from TAIEX order by date', con)
    con.close()
except Exception as e:  # no table / no file: skip the live part
    print('live window skipped:', e)
    sys.exit(0)
t['date'] = t['date'].astype(str).str[:10]
cc = pd.to_numeric(t['close'], errors='coerce')
t['str20'] = cc / cc.rolling(20).mean() - 1
lm = dict(zip(t['date'], t['str20']))
live = [('8096', '2026-06-25', 1.4), ('5483', '2026-06-25', 19.3), ('8071', '2026-06-25', 1.4),
        ('3362', '2026-06-25', -20.47), ('7777', '2026-06-25', -20.47), ('3374', '2026-07-01', 1.4),
        ('3234', '2026-08-20', 19.3), ('3498', '2026-09-01', -9.64), ('1815', '2026-09-09', -7.74),
        ('3498', '2026-10-06', 1.4), ('8227', '2026-10-07', -20.47), ('1815', '2026-10-13', -2.49),
        ('3693', '2026-10-13', 1.4)]
print('live tradable signals (meta.live_record 2026-10-15): sid sig str20 ret')
for sid, d, r in live:
    v = lm.get(d)
    print('  %s %s str20 %s ret %+.2f' % (sid, d, 'n/a' if v is None or np.isnan(v) else '%+.4f' % v, r))
