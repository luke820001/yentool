"""Round-5 (2026-10-15, BACKTEST_LOG N.3): position SIZE scaled by the stock's
ATR at the signal (levels unchanged), scored in money only -- strict slots
and the 120-draw path band. Also prints the stop rate by ATR bucket and by
window. ASCII only.

  python -X utf8 archive/research/sandbox_r5_sizing.py

Needs the r4_common cache (ROUND4_CACHE). Runs ~10 min (the band).
"""
import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'archive', 'research'))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import r4_common as r4  # noqa: E402

ts, df0, dfs = r4.base('research', 'core')
df = df0.copy()
df['atr'] = pd.to_numeric(df['atr'], errors='coerce')
print('ATR at signal: ', df.atr.describe().round(2).to_dict())
print('stop rate by ATR bucket (all 556):')
df['atrb'] = pd.cut(df.atr, [0, 5, 6, 7, 7.5, 9, 99])
g = df.groupby('atrb', observed=True)
print(pd.DataFrame(dict(n=g.size(),
                        win=g['ret'].apply(lambda r: 100 * (r > 0).mean()).round(1),
                        mean=g['ret'].mean().round(2),
                        stop_pct=g['why'].apply(lambda w: 100 * (w == 'stop').mean()).round(1),
                        tp_pct=g['why'].apply(lambda w: 100 * (w == 'tp').mean()).round(1))).to_string())
print('\nstop rate by window: REC %.1f%% (n=%d)  OLD %.1f%% (n=%d)' % (
    100 * (df[df.window == 'REC'].why == 'stop').mean(), (df.window == 'REC').sum(),
    100 * (df[df.window == 'OLD'].why == 'stop').mean(), (df.window == 'OLD').sum()))
print('exit mix all: ', df.why.value_counts().to_dict())


def sized(df, ref, lo=0.4, hi=1.0):
    """size = clip(ref / ATR, lo, hi); the trade's return is scaled by size
    and the rest of the slot sits idle."""
    w = (ref / df.atr).clip(lo, hi).fillna(hi)
    d = df.copy()
    d['ret'] = d['ret'] * w
    d['size'] = w
    return d


print('\n== money view, strict slots (size = clip(ref/ATR, lo, 1.0); return scaled by size, rest idle)')
for label, d in [('base (size 1.0)', df.assign(size=1.0)),
                 ('ref 5.0 lo 0.4', sized(df, 5.0)), ('ref 6.0 lo 0.4', sized(df, 6.0)),
                 ('ref 6.0 lo 0.6', sized(df, 6.0, 0.6)), ('ref 7.0 lo 0.5', sized(df, 7.0, 0.5))]:
    for w in ('REC', 'OLD'):
        x = d[d.window == w]
        print('  %-18s %s n=%d mean size %.2f mean ret %+.2f win %.1f%%  per-trade ret/size %+.2f' % (
            label, w, len(x), x['size'].mean(), x.ret.mean(), 100 * (x.ret > 0).mean(),
            (x.ret / x['size']).mean()))
    m = r4.money(d, slots=(3, 5, 8))
    for _, r in m.iterrows():
        print('    ' + r4.money_line(r))
    b = r4.money_band(d, slots=(3, 5, 8), iters=120)
    for _, r in b.iterrows():
        print('    band slots %d: CAGR p10 %5.1f p50 %5.1f p90 %5.1f | MDD p10 %6.1f p50 %6.1f p90 %6.1f' % (
            r.slots, r.cagr_p10, r.cagr_p50, r.cagr_p90, r.mdd_p10, r.mdd_p50, r.mdd_p90))
