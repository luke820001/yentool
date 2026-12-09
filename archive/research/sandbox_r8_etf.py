"""
sandbox_r8_etf.py -- round 8 (section R of docs/BACKTEST_LOG.md): ETF prices.
ASCII only.

The research price DB holds no ETFs. This file fetches the daily history of two
Taiwan index ETFs with yfinance and writes data/research_etf.csv (ignored by
git, like everything under data/):

    date, ticker, open, high, low, close, close_raw, volume

open/high/low/close are auto_adjust=True (dividends and the 2025 0050 split
folded in, so open and close sit on ONE total-return basis); close_raw is the
unadjusted close, kept for the record only.

Commands:
    python archive/research/sandbox_r8_etf.py fetch    # download + write csv
    python archive/research/sandbox_r8_etf.py check    # the data check (data only)
Run with PYTHONDONTWRITEBYTECODE=1. Never reads or writes any secret.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

ETF_CSV = os.path.join(ROOT, "data", "research_etf.csv")
TAIEX_CSV = os.path.join(ROOT, "data", "research_taiex.csv")
TICKERS = ("0050.TW", "006208.TW")
START = "2019-01-01"
CHECK_FROM = "2020-01-01"
MAX_MOVE = 0.11            # no adjusted one-day move beyond +/- 11%


def _say(*a):
    print(*a)
    sys.stdout.flush()


def fetch(start=START, end=None):
    import yfinance as yf
    frames = []
    for tk in TICKERS:
        adj = yf.download(tk, start=start, end=end, interval="1d", auto_adjust=True,
                          progress=False, threads=False)
        raw = yf.download(tk, start=start, end=end, interval="1d", auto_adjust=False,
                          progress=False, threads=False)
        for d in (adj, raw):
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
        if adj is None or not len(adj):
            raise RuntimeError("yfinance returned no rows for %s" % tk)
        df = pd.DataFrame({
            "date": pd.to_datetime(adj.index).strftime("%Y-%m-%d"),
            "ticker": tk,
            "open": adj["Open"].to_numpy(float),
            "high": adj["High"].to_numpy(float),
            "low": adj["Low"].to_numpy(float),
            "close": adj["Close"].to_numpy(float),
            "volume": adj["Volume"].to_numpy(float),
        })
        rawc = pd.Series(raw["Close"].to_numpy(float),
                         index=pd.to_datetime(raw.index).strftime("%Y-%m-%d"))
        df["close_raw"] = df["date"].map(rawc)
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    out = out.dropna(subset=["open", "close"])
    out = out[["date", "ticker", "open", "high", "low", "close", "close_raw", "volume"]]
    out.to_csv(ETF_CSV, index=False)
    _say("wrote %s: %s" % (ETF_CSV, {tk: int((out["ticker"] == tk).sum()) for tk in TICKERS}))
    return out


def load(ticker="0050.TW"):
    """Adjusted daily bars of one ticker, indexed by date string."""
    df = pd.read_csv(ETF_CSV, dtype={"date": str})
    df = df[df["ticker"] == ticker].sort_values("date").set_index("date")
    return df


def check():
    tw = pd.read_csv(TAIEX_CSV, dtype={"date": str})
    tw["date"] = tw["date"].str.slice(0, 10)
    tw = tw[tw["date"] >= CHECK_FROM].reset_index(drop=True)
    res = dict(sessions=len(tw), first=tw["date"].iloc[0], last=tw["date"].iloc[-1], tickers={})
    for tk in TICKERS:
        e = load(tk)
        have = set(e.index)
        gaps = [d for d in tw["date"] if d not in have]
        adj_ret = e["close"].pct_change().dropna()
        big = adj_ret[adj_ret.abs() > MAX_MOVE]
        r = dict(rows=len(e), first=e.index[0], last=e.index[-1], gaps=gaps, n_gaps=len(gaps),
                 big_moves={k: round(float(v), 4) for k, v in big.items()},
                 max_abs_move=float(adj_ret.abs().max()),
                 open_vs_close_max_gap=float(((e["open"] / e["close"].shift(1) - 1).abs()).max()))
        # raw close one-day moves beyond the limit show where the split sits
        raw_ret = e["close_raw"].pct_change().dropna()
        rbig = raw_ret[raw_ret.abs() > MAX_MOVE]
        r["raw_big_moves"] = {k: round(float(v), 4) for k, v in rbig.items()}
        res["tickers"][tk] = r
    # adjusted total return of 0050 vs the TAIEX price index over the same span
    e = load("0050.TW")
    t0 = tw["date"].iloc[0]
    t1 = min(tw["date"].iloc[-1], e.index[-1])
    e_ = e.loc[(e.index >= t0) & (e.index <= t1)]
    t_ = tw[(tw["date"] >= t0) & (tw["date"] <= t1)].set_index("date")["close"]
    yrs = (pd.Timestamp(t1) - pd.Timestamp(e_.index[0])).days / 365.25
    etf_tr = float(e_["close"].iloc[-1] / e_["close"].iloc[0])
    tx = float(t_.iloc[-1] / t_.loc[e_.index[0]])
    res["span"] = dict(first=e_.index[0], last=t1, years=round(yrs, 3),
                       etf_0050_adj_total=etf_tr, taiex_price_total=tx,
                       etf_0050_cagr=100 * (etf_tr ** (1 / yrs) - 1),
                       taiex_cagr=100 * (tx ** (1 / yrs) - 1),
                       etf_minus_taiex_cagr_pp=100 * (etf_tr ** (1 / yrs) - tx ** (1 / yrs)))
    # correlation of daily returns
    a = load("0050.TW")["close"].pct_change()
    b = load("006208.TW")["close"].pct_change()
    j = pd.concat([a, b], axis=1, keys=["a", "b"]).dropna()
    j = j[j.index >= CHECK_FROM]
    res["corr_006208_0050"] = float(j["a"].corr(j["b"]))
    res["corr_n"] = int(len(j))
    tcorr = pd.concat([a, tw.set_index("date")["close"].pct_change()], axis=1,
                      keys=["a", "t"]).dropna()
    res["corr_0050_taiex"] = float(tcorr["a"].corr(tcorr["t"]))
    return res


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "fetch":
        fetch()
    elif cmd == "check":
        res = check()
        _say(json.dumps(res, indent=1))
        out = os.path.join(os.environ.get("TEMP", "."), "yentool_round8")
        os.makedirs(os.path.join(out, "results"), exist_ok=True)
        with open(os.path.join(out, "results", "R8-etf-check.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    else:
        raise SystemExit("usage: fetch | check")


if __name__ == "__main__":
    main()
