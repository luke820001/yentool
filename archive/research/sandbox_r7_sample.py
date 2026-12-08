"""
Round 7 (BACKTEST_LOG section Q) discovery sample. ASCII only.

The 556 baseline trades (CORE+, OTC, first day, risk-on) are the CONFIRMATION
sample and are never used to discover anything. The DISCOVERY sample is built
from the same pinned research cache, with the same selection engine
(Launch-score ranking with the N_ENTER/N_HOLD hysteresis, first day of a
streak, TAIEX risk-on gate, same-day pool) on events the shipped rule does not
trade:
  OTC_NC   OTC first-day risk-on events that fail the CORE+ quality legs
           (universe.pkl rows that are not in the 556);
  TSE_CORE TSE first-day risk-on events that pass the CORE+ legs;
  TSE_NC   TSE first-day risk-on events that fail them.
Zero overlap in (stock_id, signal_date) with the 556 is asserted.

  python -X utf8 archive/research/sandbox_r7_sample.py counts   # no outcomes
  python -X utf8 archive/research/sandbox_r7_sample.py build    # + replay
Output: $R7_DIR (default %TEMP%/yentool_round7)/discovery_trades.pkl
"""
import os
import pickle
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np
import pandas as pd

import r4_common as r4                                   # noqa: E402  (chdir ROOT)
import sandbox_entry_gate as g                           # noqa: E402

OUT = os.environ.get("R7_DIR") or os.path.join(os.environ.get("TEMP", "."), "yentool_round7")
os.makedirs(OUT, exist_ok=True)
TRADES_PKL = os.path.join(OUT, "discovery_trades.pkl")


def tse_universe():
    """r4.build_universe with the board filter switched to TSE (the function
    body is r4_common.build_universe; only mkt == 'TSE' differs)."""
    import json
    import eval_realtrade as er
    feats = r4.load_features()
    cal = feats["cal"]
    P = pd.read_pickle(os.path.join(r4.CACHE, "sel_P_research_n%d.pkl" % er.N_ENTER))
    risk_on, str20 = r4._risk_maps(cal)
    names = json.load(open(er.NAMES, encoding="utf-8"))
    market = {k: (v[1] if isinstance(v, list) and len(v) > 1 else "?") for k, v in names.items()}
    P = P[P["date"] >= g.EVAL_FROM].copy()
    P["mkt"] = P["sid"].map(market).fillna("?")
    S = feats["S"][["date", "sid", "c", "ret5", "dist52", "rt", "bias", "ret60",
                    "atr", "ma20d", "ma60d", "turn20m"]]
    P = P.merge(S, on=["date", "sid"], how="left")
    P["ro"] = P["date"].map(lambda x: bool(risk_on.get(x, False)))
    P["str20"] = P["date"].map(lambda x: str20.get(x, np.nan))
    keep = ((P["mkt"] == "TSE") & P["ro"] & (P["streak"] == 1) & (P["rank"] < g.RANK_POOL))
    G = P[keep]
    raw = r4.load_bars(sorted(set(G["sid"])))
    cs = set(cal)
    raw = raw[raw["date"].isin(cs) & (raw["Volume_Lot"] > 0)]
    bars = {sid: b.reset_index(drop=True) for sid, b in raw.groupby("stock_id")}
    out = []
    for r in G.itertuples(index=False):
        b = bars.get(str(r.sid))
        if b is None:
            continue
        idx = b.index[b["date"] == r.date]
        if len(idx) == 0:
            continue
        i = int(idx[0])
        fb = b.iloc[i + 1: i + 1 + g.FWD_BARS]
        if len(fb) < g.HOLD:
            continue
        out.append({
            "sig": r.date, "sid": str(r.sid), "rank": int(r.rank),
            "dist52": r.dist52, "ret5": r.ret5, "atr": r.atr, "ls": r.ls,
            "rt": r.rt, "bias": r.bias, "ret60": r.ret60,
            "ma20d": r.ma20d, "ma60d": r.ma60d, "turn20": r.turn20m,
            "str20": r.str20,
            "dates": fb["date"].tolist(),
            "o": fb["open"].to_numpy(float), "h": fb["high"].to_numpy(float),
            "l": fb["low"].to_numpy(float), "c": fb["close"].to_numpy(float),
        })
    return out


def discovery_trades():
    """List of trade dicts with an added 'src' in OTC_NC / TSE_CORE / TSE_NC."""
    conf = r4.trades("research", "core")
    conf_keys = {(t["sid"], t["sig"]) for t in conf}
    assert len(conf) == 556, len(conf)
    otc_all = r4.load_universe("research")
    out = []
    for t in otc_all:
        if (t["sid"], t["sig"]) in conf_keys:
            continue
        out.append(dict(t, src="OTC_NC"))
    for t in tse_universe():
        src = "TSE_CORE" if g.passes(t, g.BASE_GATE) else "TSE_NC"
        out.append(dict(t, src=src))
    keys = {(t["sid"], t["sig"]) for t in out}
    assert len(keys) == len(out), "duplicate (sid, sig) inside the discovery sample"
    assert not (keys & conf_keys), "discovery overlaps the confirmation sample"
    return out, conf


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "counts"
    D, conf = discovery_trades()
    df = pd.DataFrame([dict(sig=t["sig"], sid=t["sid"], src=t["src"]) for t in D])
    df["year"] = df["sig"].str.slice(0, 4)
    print("discovery events: %d (confirmation sample: %d; overlap asserted zero)" % (len(D), len(conf)))
    print(pd.crosstab(df["year"], df["src"], margins=True).to_string())
    if cmd == "build":
        pickle.dump(D, open(TRADES_PKL, "wb"), protocol=pickle.HIGHEST_PROTOCOL)
        print("wrote", TRADES_PKL)


if __name__ == "__main__":
    main()
