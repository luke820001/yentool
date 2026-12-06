"""Round-5 (2026-10-15, BACKTEST_LOG N.0 / N.5): replay the LIVE candidates
(ledger first-day OTC top-20 since 2026-06-25) with the shipped rule and
compare with the published meta.live_record; then show exit-rule and gate
variants on the same 13 tradable signals. ASCII only.

  python -X utf8 archive/research/sandbox_r5_live_replay.py \
      [--ledger data/signal_ledger.db] [--price data/price_volume.db] \
      [--taiex data/taiex.db] [--since 2026-06-25]

The cloud's committed data/*.db stop at 2026-07-09 (the runner uses its
actions/cache copies), so a store that reaches the current date is needed
for a full comparison: on 2026-10-15 it was built from the local
price_volume.db + ingestion.price_volume_multi.fetch_tpex for the 25 names
with signals after 08-20 + TAIEX closes from live_record.bench.series + the
TPEX index from ingestion.otc_index.

Trap found while writing this: replay_exit(hold_bars=None) means NO hold
cap, not 'use the rule default' -- always pass DEFAULT_RULE['hold_bars'] and
DEFAULT_RULE['ride_cap'] explicitly.

The variant table is illustration only: with 13 trades one +-20 trade moves
the mean by 1.5 points. The research verdicts live in BACKTEST_LOG I/K/N.
"""
import argparse
import os
from pathlib import Path
import sqlite3
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from scanner.exit_rules import DEFAULT_RULE, replay_exit          # noqa: E402
from scanner.live_record import classify_signals, net_pct         # noqa: E402
from scanner.market_leg import make_disturbed_fn                  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument('--ledger', default=os.path.join('data', 'signal_ledger.db'))
ap.add_argument('--price', default=os.path.join('data', 'price_volume.db'))
ap.add_argument('--taiex', default=os.path.join('data', 'taiex.db'))
ap.add_argument('--tpex-csv', default=os.path.join('data', 'research_tpex.csv'))
ap.add_argument('--since', default='2026-06-25')
args = ap.parse_args()

LEDGER, PRICE, TAIEX = Path(args.ledger), Path(args.price), Path(args.taiex)
signals, counters = classify_signals(args.since, LEDGER, PRICE, TAIEX)
disturbed = make_disturbed_fn(TAIEX)
print('counters', {k: v for k, v in counters.items() if k != 'restrictions'})

# OTC index regime (TPEX close > MA20 and > MA60) per date
tp = pd.read_csv(args.tpex_csv)[['date', 'close']]
tp['date'] = tp['date'].astype(str).str[:10]
try:
    con = sqlite3.connect(str(TAIEX))
    recent = pd.read_sql_query('select date, close from TPEX', con)
    con.close()
    tp = pd.concat([tp, recent]).drop_duplicates('date')
except Exception:
    pass
tp = tp.sort_values('date').reset_index(drop=True)
tp['close'] = pd.to_numeric(tp['close'], errors='coerce')
tp['ma20'] = tp.close.rolling(20).mean()
tp['ma60'] = tp.close.rolling(60).mean()
tp['on'] = (tp.close > tp.ma20) & (tp.close > tp.ma60)
tp['above60'] = tp.close > tp.ma60
otc_on = dict(zip(tp.date, tp.on))
otc_a60 = dict(zip(tp.date, tp.above60))


def fwd_of(sg, n=21):
    s, i = sg['series'], sg['bar_index']
    return s.iloc[i + 1:i + 1 + n]


def rep(sg, **kw):
    """Replay one signal; kw overrides the rule (extend_if=None drops the
    market leg, next_open_time=True fills time exits at the next open)."""
    fwd = fwd_of(sg)
    if fwd.empty:
        return None
    s, i = sg['series'], sg['bar_index']
    o = pd.to_numeric(fwd.open).tolist()
    h = pd.to_numeric(fwd.high).tolist()
    l = pd.to_numeric(fwd.low).tolist()
    c = pd.to_numeric(fwd.close).tolist()
    d = fwd.date.astype(str).str[:10].tolist()
    ext = kw.pop('extend_if', disturbed)
    next_open_time = kw.pop('next_open_time', False)
    kw.setdefault('hold_bars', DEFAULT_RULE['hold_bars'])
    kw.setdefault('ride_cap', DEFAULT_RULE['ride_cap'])
    p = replay_exit(o, h, l, c, dates=d, extend_if=ext, **kw)
    if p['entry'] is None:
        return None
    out = dict(sid=sg['sid'], sig=sg['sig'], bucket=sg['bucket'], rank=sg['rank'],
               entry=float(p['entry']),
               gap=(float(p['entry']) / float(s.close.iloc[i]) - 1) * 100,
               exited=bool(p['exited']), why=p['reason'] if p['exited'] else '',
               bars=(int(p['bar']) + 1) if p['exited'] else len(fwd), ret=None,
               exit_date=p.get('date') if p['exited'] else None)
    if p['exited']:
        gross = float(p['ret_pct'])
        if next_open_time and p['reason'] == 'time':
            nxt = s.iloc[i + 1 + int(p['bar']) + 1:i + 1 + int(p['bar']) + 2]
            if len(nxt):
                gross = (float(nxt.open.iloc[0]) / float(p['entry']) - 1) * 100
                out['why'] = 'time_nextopen'
        out['ret'] = net_pct(gross)
    return out


def stats(rows):
    r = [x['ret'] for x in rows if x and x['ret'] is not None]
    op = sum(1 for x in rows if x and x['ret'] is None)
    if not r:
        return 'n=0'
    a = np.array(r)
    return 'closed %2d open %d win %5.1f%% mean %+6.2f sum %+7.1f' % (
        len(a), op, 100 * (a > 0).mean(), a.mean(), a.sum())


def mix(rows):
    d = {}
    for x in rows:
        if x and x['ret'] is not None:
            d.setdefault(x['why'], []).append(x['ret'])
    return ' | '.join('%s %d @%+.1f' % (k, len(v), np.mean(v)) for k, v in sorted(d.items()))


base = {b: [rep(sg) for sg in signals if sg['bucket'] == b]
        for b in ('tradable', 'regime_closed', 'not_core')}
print('\n== BASE (shipped rule) -- compare with the published meta.live_record')
for b in base:
    print('  %-14s %s   [%s]' % (b, stats(base[b]), mix(base[b])))
trad = [sg for sg in signals if sg['bucket'] == 'tradable']
print('\n== the tradable signals: sid sig rank entry gap | base why ret bars | otc_on(sig) otc_above60')
for sg, x in zip(trad, base['tradable']):
    if x is None:
        print('  %s %s r%-2d (no forward bars yet)' % (sg['sid'], sg['sig'], sg['rank']))
        continue
    print('  %s %s r%-2d e%8.2f gap%+6.2f | %-5s %7s bars %2d | %s %s' % (
        sg['sid'], sg['sig'], sg['rank'], x['entry'], x['gap'], x['why'],
        ('%+.2f' % x['ret']) if x['ret'] is not None else 'open', x['bars'],
        otc_on.get(sg['sig']), otc_a60.get(sg['sig'])))

print('\n== VARIANTS on the tradable set (same signals, exit rule changed)')
V = {
    'base': {},
    'no market leg': dict(extend_if=None),
    'no ride at all (hold 10 hard)': dict(ride_cap=None, extend_if=None),
    'no late take': dict(late_from=None),
    'tp none': dict(tp_pct=None),
    'tp 25': dict(tp_pct=0.25),
    'stop 15': dict(stop_pct=0.15),
    'stop 25': dict(stop_pct=0.25),
    'arm 6 lock 2 (old)': dict(arm_pct=0.06),
    'Q5 tp26 hold20 arm10 (no ride, no late)': dict(tp_pct=0.26, hold_bars=20, arm_pct=0.10,
                                                    ride_cap=None, late_from=None, extend_if=None),
    'time exit filled next open': dict(next_open_time=True),
}
for name, kw in V.items():
    rows = [rep(sg, **dict(kw)) for sg in trad]
    print('  %-40s %s   [%s]' % (name, stats(rows), mix(rows)))

print('\n== GATE variants (membership changes)')
core = [sg for sg in signals if sg['core'] is True]


def show(name, sel):
    rows = [rep(sg) for sg in sel]
    print('  %-52s %s   [%s]' % (name, stats(rows), mix(rows)))


pairs = [(sg, x) for sg, x in zip(trad, base['tradable']) if x]
show('tradable (TAIEX gate) = base', trad)
show('exclude the 06-25 ledger-start batch', [sg for sg in trad if sg['sig'] > '2026-06-25'])
show('dual gate: TAIEX on AND OTC index on', [sg for sg in trad if otc_on.get(sg['sig'])])
show('dual gate, softer: TAIEX on AND OTC index above 60MA', [sg for sg in trad if otc_a60.get(sg['sig'])])
show('OTC-index gate instead of TAIEX (all CORE+ signals)', [sg for sg in core if otc_on.get(sg['sig'])])
show('CORE+ signals with TAIEX off but OTC on', [sg for sg in core if otc_on.get(sg['sig']) and not sg['regime']])
show('CORE+ signals with TAIEX on but OTC off', [sg for sg in core if sg['regime'] and not otc_on.get(sg['sig'])])
show('skip entry gap-up >= +3%', [sg for sg, x in pairs if x['gap'] < 3])
show('skip entry gap-up >= +5%', [sg for sg, x in pairs if x['gap'] < 5])
show('rank < 10 only', [sg for sg in trad if sg['rank'] < 10])
show('not_core bucket (list showed, badge refused)', [sg for sg in signals if sg['bucket'] == 'not_core'])
show('regime_closed bucket', [sg for sg in signals if sg['bucket'] == 'regime_closed'])
print('\nOTC index regime on the signal days of all candidates:')
c = pd.Series([bool(otc_on.get(sg['sig'])) for sg in signals]).value_counts().to_dict()
print('  otc_on', c)
c2 = pd.Series([(bool(sg['regime']), bool(otc_on.get(sg['sig']))) for sg in signals]).value_counts().to_dict()
print('  (taiex_on, otc_on)', c2)
