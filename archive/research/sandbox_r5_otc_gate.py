"""Round-5 (2026-10-15, BACKTEST_LOG N.1 / N.4): the OTC-index dual gate and
the time-exit next-open fill, on the research 556 with the shipped rule (E3)
and the round-4 gates. ASCII only.

  python -X utf8 archive/research/sandbox_r5_otc_gate.py

Needs the r4_common cache (ROUND4_CACHE, built on first use, ~75 s) and
data/research_tpex.csv."""
import os, sys, sqlite3
import numpy as np, pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'archive', 'research'))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
import r4_common as r4
# OTC index closes: data/research_tpex.csv (2019-10 .. 2026-10-15, built from the
# TPEX legacy monthly endpoint via ingestion.otc_index) plus any newer rows in
# the TPEX table of data/taiex.db.
tp = pd.read_csv(os.path.join('data', 'research_tpex.csv'))[['date', 'close']]
tp['date'] = tp['date'].astype(str).str[:10]
try:
    con = sqlite3.connect(os.path.join('data', 'taiex.db'))
    recent = pd.read_sql_query('select date, close from TPEX', con); con.close()
    tp = pd.concat([tp, recent]).drop_duplicates('date')
except Exception:
    pass
tp = tp.sort_values('date').reset_index(drop=True)
tp['close'] = pd.to_numeric(tp['close'])
tp['ma20'] = tp.close.rolling(20).mean(); tp['ma60'] = tp.close.rolling(60).mean()
tp['on'] = (tp.close > tp.ma20) & (tp.close > tp.ma60)
tp['a60'] = tp.close > tp.ma60
tp['a20'] = tp.close > tp.ma20
otc_on = dict(zip(tp.date, tp.on)); otc_a60 = dict(zip(tp.date, tp.a60)); otc_a20 = dict(zip(tp.date, tp.a20))
print('TPEX index', tp.date.min(), tp.date.max(), len(tp))

ts, df0, dfs = r4.base('research', 'core')
print('research base trades', len(ts), 'sig range', df0.sig.min(), df0.sig.max())
sig = [t['sig'] for t in ts]
missing = sum(1 for s in sig if s not in otc_on)
print('signal days without an OTC index bar:', missing)

def exit_mix(df):
    g = df.groupby('why')['ret'].agg(['size', 'mean', 'sum'])
    return ' | '.join('%s %d @%+.2f (sum %+.0f)' % (k, r['size'], r['mean'], r['sum']) for k, r in g.iterrows())

for label, keep in [
    ('dual gate: TAIEX on AND OTC index > MA20 & MA60', np.array([bool(otc_on.get(s, False)) for s in sig])),
    ('softer dual: TAIEX on AND OTC index > MA60', np.array([bool(otc_a60.get(s, False)) for s in sig])),
    ('softer dual: TAIEX on AND OTC index > MA20', np.array([bool(otc_a20.get(s, False)) for s in sig])),
]:
    out = r4.report_filter(label, df0, keep, base_slip=dfs, slots=(3, 5, 8))
    for w in ('REC', 'OLD'):
        wm = r4.wmask(df0, w)
        print('   %s kept exits:    %s' % (w, exit_mix(df0[wm & keep])))
        print('   %s removed exits: %s' % (w, exit_mix(df0[wm & ~keep])))

# time exits: engine books the day-N close; a real order fills at the next open
print('\n== time exits: booked close vs next-open fill')
rows = []
for t, (_, r) in zip(ts, df0.iterrows()):
    if r['why'] != 'time':
        continue
    bar = int(r['exit_bar'])
    if bar + 1 >= len(t['o']):
        continue
    E = float(t['o'][0]); nxt = float(t['o'][bar + 1])
    rows.append(dict(sig=r['sig'], booked=r['ret'], nextopen=r4.g.net(E, nxt), window=r['window']))
d = pd.DataFrame(rows)
for w in ('REC', 'OLD', 'ALL'):
    x = d if w == 'ALL' else d[d.window == w]
    diff = x.nextopen - x.booked
    print('  %s n=%d booked mean %+.2f next-open mean %+.2f diff mean %+.2f median %+.2f sd %.2f  win booked %.1f%% next-open %.1f%%' % (
        w, len(x), x.booked.mean(), x.nextopen.mean(), diff.mean(), diff.median(), diff.std(), 100 * (x.booked > 0).mean(), 100 * (x.nextopen > 0).mean()))
