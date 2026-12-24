"""
sandbox_r12_live.py -- round 12 (section V of docs/BACKTEST_LOG.md), V12-2: are
the validated signals reaching the owner? ASCII only. Measurement only.

Research list: first-day CORE+ OTC risk-on signals of the baseline rule
(r4_common.base("research"), the 563+ list) with signal date >= FREEZE.
Live lists (two notions, keyed by (stock id, signal date)):
  A  the ledger flag: data/signal_ledger.db picks of mode_prelaunch with
     buy_ready = 1 (what the owner saw as buyable), latest scan of the day;
  B  scanner/live_record.classify_signals bucket 'tradable' (the same function
     the phone's live record uses), fed with the research price store and a
     TAIEX file built from data/research_taiex.csv, because the local live
     price store and taiex.db stop at 2026-09-23 on this checkout (the cloud
     is ahead). Scratch files only, under the output directory.

Every research-only signal gets a reason (why it was not published as
buyable); every live-only signal gets the reason it is not in the research
list; each group is replayed with the shipped rule on the same engine
(r4_common.replay, research bars). Facts first, then a fixed code:
  OUTSIDE_TURNOVER_POOL  no ledger row that day and the name's same-day
                         turnover rank is beyond the live pool cap (300) or
                         below the floor (section L gap 2: same-day turnover
                         pool vs the research 20-day-average pool);
  NOT_FIRST_DAY_LIVE     ledger row with buy_block 'held': the name was
                         already on the live list the session before (the
                         research selection had it new);
  LEDGER_BLOCK_<x>       ledger row with buy_block x (rank / quality /
                         market / regime / integrity);
  NO_LEDGER_ROW          no ledger row and the turnover test does not explain
                         it;
  RESEARCH_*             (live-only side) the research selection's own state.
Commands:  python -X utf8 archive/research/sandbox_r12_live.py run
Run with PYTHONDONTWRITEBYTECODE=1. Nothing is written to data/.
"""
import json
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import r4_common as c                                   # noqa: E402  (chdir ROOT)

ROOT = c.ROOT
FREEZE = "2026-09-09"
LIVE_POOL_CAP = 300
LIVE_MIN_TURNOVER = 50_000_000
LEDGER = os.path.join(ROOT, "data", "signal_ledger.db")
RESEARCH_TAIEX = os.path.join(ROOT, "data", "research_taiex.csv")
OUT_DIR = os.environ.get("R12_OUT_DIR") or os.path.join(
    os.environ.get("TEMP", "."), "yentool_round12", "results")
SCRATCH = os.path.join(os.path.dirname(OUT_DIR), "live_tmp")


def _say(*a):
    print(*a)
    sys.stdout.flush()


# ------------------------------------------------------------------ helpers
def month_of(d):
    return str(d)[:7]


def names():
    import eval_realtrade as er
    nm = json.load(open(er.NAMES, encoding="utf-8"))
    return {k: (v[0] if isinstance(v, list) else v) for k, v in nm.items()}


def ledger_rows(since=FREEZE):
    """All prelaunch ledger rows since `since`, as stored (every scan)."""
    conn = sqlite3.connect("file:%s?mode=ro" % LEDGER.replace("\\", "/"), uri=True)
    try:
        p = pd.read_sql_query(
            "SELECT scan_session, scan_ts, stock_id, stock_name, rank, bar_date, market, "
            "core_plus, buy_ready, buy_block, gate_detail FROM picks "
            "WHERE scan_mode = 'mode_prelaunch' AND bar_date >= ?", conn, params=(since,))
    finally:
        conn.close()
    p["stock_id"] = p["stock_id"].astype(str)
    return p


def ledger_span():
    conn = sqlite3.connect("file:%s?mode=ro" % LEDGER.replace("\\", "/"), uri=True)
    try:
        r = conn.execute("SELECT min(bar_date), max(bar_date) FROM picks "
                         "WHERE scan_mode = 'mode_prelaunch'").fetchone()
    finally:
        conn.close()
    return r


def build_scratch(sids):
    """price_volume.db (stock-keyed stem, table data) with the research bars of
    `sids`, and taiex.db with table TAIEX from research_taiex.csv."""
    os.makedirs(SCRATCH, exist_ok=True)
    pv = os.path.join(SCRATCH, "price_volume.db")
    tx = os.path.join(SCRATCH, "taiex.db")
    for p in (pv, tx):
        if os.path.exists(p):
            os.remove(p)
    src = sqlite3.connect("file:%s?mode=ro" % c.RESEARCH_DB.replace("\\", "/"), uri=True)
    ph = ",".join("?" * len(sids))
    df = pd.read_sql_query("SELECT * FROM data WHERE stock_id IN (%s)" % ph, src, params=list(sids))
    src.close()
    with sqlite3.connect(pv) as conn:
        df.to_sql("data", conn, index=False)
    t = pd.read_csv(RESEARCH_TAIEX, dtype={"date": str})
    t["date"] = t["date"].str.slice(0, 10)
    with sqlite3.connect(tx) as conn:
        t[["date", "close"]].to_sql("TAIEX", conn, index=False)
    return pv, tx


def turnover_rank(sid, day):
    """(same-day turnover value, rank among all names that day, n names) from the
    research store; turnover = close x shares traded."""
    src = sqlite3.connect("file:%s?mode=ro" % c.RESEARCH_DB.replace("\\", "/"), uri=True)
    try:
        d = pd.read_sql_query("SELECT stock_id, close, volume_share FROM data WHERE date = ?",
                              src, params=(day,))
    finally:
        src.close()
    if d.empty:
        return None, None, 0
    d["turn"] = pd.to_numeric(d["close"], errors="coerce") * pd.to_numeric(d["volume_share"], errors="coerce")
    d = d.sort_values("turn", ascending=False).reset_index(drop=True)
    hit = d.index[d["stock_id"].astype(str) == str(sid)]
    if not len(hit):
        return None, None, len(d)
    return float(d.loc[hit[0], "turn"]), int(hit[0]) + 1, len(d)


def replay_pair(t):
    """Shipped rule on a trade dict at slip 0 and the SLIP stress."""
    r0, r1 = c.replay(t, 0.0), c.replay(t, c.SLIP)
    return r0, r1


def group_stats(rows):
    done = [r for r in rows if r.get("ret") is not None]
    out = dict(n=len(rows), closed=len(done), open=len(rows) - len(done))
    if done:
        a = np.array([r["ret"] for r in done], float)
        s = np.array([r["ret_stress"] for r in done], float)
        out.update(win=float(100.0 * (a > 0).mean()), mean=float(a.mean()),
                   win_stress=float(100.0 * (s > 0).mean()), mean_stress=float(s.mean()))
    return out


# --------------------------------------------------------------------- main
def research_list():
    ts, b0, b1 = c.base("research")
    keep = (b0["sig"] >= FREEZE).to_numpy()
    nm = names()
    rows = []
    for i in np.flatnonzero(keep):
        r0, r1 = b0.iloc[i], b1.iloc[i]
        rows.append(dict(sid=str(r0["sid"]), sig=r0["sig"], name=nm.get(str(r0["sid"]), ""),
                         rank=int(r0["rank"]), entry=r0["entry"], exit=r0["exit"],
                         bars=int(r0["bars"]), why=r0["why"], ret=float(r0["ret"]),
                         ret_stress=float(r1["ret"]), trade=ts[i]))
    return rows, ts, b0


def gate_facts(cal, last_sig):
    ro, _ = c._risk_maps(cal)
    days = [d for d in cal if d >= FREEZE]
    open_days = [d for d in days if ro.get(d, False)]
    after = [d for d in days if d > last_sig]
    return dict(first_day=days[0], last_day=days[-1], open_days=len(open_days), days=len(days),
                after_last_signal=len(after),
                open_after_last_signal=[d for d in after if ro.get(d, False)],
                last_open_day=open_days[-1] if open_days else None)


def explain_research_only(sig_row, led, picks_latest):
    """Facts + reason code of one research signal that is not on live list A."""
    sid, day = sig_row["sid"], sig_row["sig"]
    rows = led[(led["stock_id"] == sid) & (led["bar_date"] == day)].sort_values("scan_ts")
    out = dict(sid=sid, sig=day, name=sig_row["name"], research_rank=sig_row["rank"])
    prev = led[(led["stock_id"] == sid) & (led["bar_date"] < day)].sort_values("bar_date")
    out["ledger_prior_rows"] = [dict(bar_date=r.bar_date, rank=int(r.rank), buy_block=r.buy_block)
                                for r in prev.tail(4).itertuples()]
    if rows.empty:
        tv, rk, n = turnover_rank(sid, day)
        out.update(ledger_row=None, same_day_turnover=tv, same_day_turnover_rank=rk, names_that_day=n)
        if tv is not None and (rk > LIVE_POOL_CAP or tv < LIVE_MIN_TURNOVER):
            out["reason"] = "OUTSIDE_TURNOVER_POOL"
        else:
            out["reason"] = "NO_LEDGER_ROW"
        return out
    r = rows.iloc[-1]
    gd = {}
    try:
        gd = json.loads(r["gate_detail"]) if r["gate_detail"] else {}
    except (TypeError, ValueError):
        gd = {}
    out.update(ledger_row=dict(rank=int(r["rank"]), market=r["market"],
                               core_plus=None if pd.isna(r["core_plus"]) else int(r["core_plus"]),
                               buy_ready=int(r["buy_ready"]), buy_block=r["buy_block"],
                               hold_status=gd.get("hold_status"),
                               restriction=gd.get("restriction"),
                               scans_that_day=int(len(rows))))
    bb = r["buy_block"]
    if r["buy_ready"] == 1:
        out["reason"] = "LEDGER_BUY_READY"
    elif bb == "held":
        out["reason"] = "NOT_FIRST_DAY_LIVE"
    elif isinstance(bb, str) and bb:
        out["reason"] = "LEDGER_BLOCK_" + bb.upper()
    else:
        out["reason"] = "LEDGER_NO_BLOCK_NOT_READY"
    return out


def explain_live_only(key, sig_name, rank, P):
    """Facts for a live signal with no research counterpart: the research
    selection table's view of (sid, day)."""
    sid, day = key
    out = dict(sid=sid, sig=day, name=sig_name, live_rank=rank)
    if P is None:
        out["reason"] = "RESEARCH_TABLE_MISSING"
        return out
    x = P[(P["sid"].astype(str) == sid) & (P["date"] == day)]
    if x.empty:
        out["reason"] = "RESEARCH_NOT_SELECTED"
        return out
    r = x.iloc[0]
    out.update(research_rank=int(r["rank"]), research_streak=int(r["streak"]))
    if int(r["streak"]) != 1:
        out["reason"] = "RESEARCH_NOT_FIRST_DAY"
    elif int(r["rank"]) >= 20:
        out["reason"] = "RESEARCH_RANK"
    else:
        out["reason"] = "RESEARCH_OTHER_FILTER"
    return out


def build_trade(sid, day, rank):
    """A trade dict (universe format) for a live signal from the research bars,
    or None when the forward window is too short."""
    import sandbox_entry_gate as g
    raw = c.load_bars([sid])
    cal = set(c.trade_calendar())
    raw = raw[raw["date"].isin(cal) & (raw["Volume_Lot"] > 0)]
    b = raw.reset_index(drop=True)
    idx = b.index[b["date"] == day]
    if not len(idx):
        return None
    i = int(idx[0])
    fb = b.iloc[i + 1: i + 1 + g.FWD_BARS]
    if len(fb) < g.HOLD:
        return None
    return {"sig": day, "sid": sid, "rank": int(rank), "atr": None,
            "dates": fb["date"].tolist(), "o": fb["open"].to_numpy(float),
            "h": fb["high"].to_numpy(float), "l": fb["low"].to_numpy(float),
            "c": fb["close"].to_numpy(float)}


def row_out(sid, sig, name, trade, extra=None):
    d = dict(sid=sid, sig=sig, name=name)
    if extra:
        d.update(extra)
    if trade is None:
        d.update(ret=None, ret_stress=None, status="open_or_no_bars")
        return d
    r0, r1 = replay_pair(trade)
    d.update(entry=r0["entry"], exit=r0["exit"], bars=int(r0["bars"]), why=r0["why"],
             ret=float(r0["ret"]), ret_stress=float(r1["ret"]), status="closed")
    return d


def cmd_run():
    from scanner import live_record as lr
    spans = ledger_span()
    rlist, ts, b0 = research_list()
    nm = names()
    cal = c.trade_calendar()
    last_sig = max(t["sig"] for t in ts)
    facts = dict(ledger_first=spans[0], ledger_last=spans[1], research_calendar_last=cal[-1],
                 research_last_signal=last_sig, research_n_signals=len(ts),
                 gate=gate_facts(cal, last_sig), freeze=FREEZE)
    _say("research list since freeze:", len(rlist), "last signal", last_sig)

    # ---- live list A: ledger flag
    led = ledger_rows()
    pk = lr._picks(LEDGER, FREEZE)
    pk["stock_id"] = pk["stock_id"].astype(str)
    A_pk = pk[pk["buy_ready"] == 1]
    A = {(r.stock_id, r.bar_date): r for r in A_pk.itertuples()}
    any_ready = led[led["buy_ready"] == 1][["stock_id", "bar_date"]].drop_duplicates()
    facts["ledger_buy_ready_any_scan"] = int(len(any_ready))
    facts["ledger_buy_ready_latest_scan"] = int(len(A))

    # ---- live list B: classify_signals on research price + TAIEX files
    cand = pk[pk["first_day"] & (pk["market"] == "OTC")]["stock_id"].astype(str).unique().tolist()
    pv, tx = build_scratch(sorted(set(cand) | {r["sid"] for r in rlist}))
    from pathlib import Path
    rows, counters = lr.classify_signals(since=FREEZE, ledger_file=LEDGER,
                                         price_file=Path(pv), taiex_file=Path(tx))
    cls = pd.DataFrame([{k: v for k, v in r.items() if k != "series"} for r in rows])
    facts["classify_counters"] = counters
    facts["classify_buckets"] = (cls.groupby("bucket").size().to_dict() if len(cls) else {})
    ts_B = cls[cls["bucket"] == "tradable"] if len(cls) else cls
    B = {(str(r.sid), r.sig): r for r in ts_B.itertuples()}
    facts["classify_last_sig_covered"] = max(cls["sig"]) if len(cls) else None
    _say("A (ledger flag):", sorted(A), " B (classify):", sorted(B))

    R = {(r["sid"], r["sig"]): r for r in rlist}
    out = dict(facts=facts, research=[{k: v for k, v in r.items() if k != "trade"} for r in rlist])
    P = None
    pth = os.path.join(c.CACHE, "sel_P_research_n20.pkl")
    if os.path.exists(pth):
        P = pd.read_pickle(pth)
    for tag, L in (("A_ledger_flag", A), ("B_classify", B)):
        common = sorted(set(R) & set(L))
        r_only = sorted(set(R) - set(L))
        l_only = sorted(set(L) - set(R))
        by_month = {}
        for grp, keys in (("common", common), ("research_only", r_only), ("live_only", l_only)):
            for k in keys:
                m = month_of(k[1])
                by_month.setdefault(m, dict(common=0, research_only=0, live_only=0))[grp] += 1
        sec = dict(counts=dict(research=len(R), live=len(L), common=len(common),
                               research_only=len(r_only), live_only=len(l_only)),
                   by_month=dict(sorted(by_month.items())))
        sec["research_only"] = []
        for k in r_only:
            e = explain_research_only(R[k], led, pk)
            e.update(row_out(k[0], k[1], R[k]["name"], R[k]["trade"]))
            sec["research_only"].append(e)
        sec["live_only"] = []
        for k in l_only:
            nme = getattr(L[k], "stock_name", None) or getattr(L[k], "name", "") or ""
            rank = int(getattr(L[k], "rank"))
            e = explain_live_only(k, nme, rank, P)
            e.update(row_out(k[0], k[1], nme, build_trade(k[0], k[1], rank)))
            sec["live_only"].append(e)
        sec["common"] = [row_out(k[0], k[1], R[k]["name"], R[k]["trade"]) for k in common]
        sec["group_stats"] = dict(common=group_stats(sec["common"]),
                                  research_only=group_stats(sec["research_only"]),
                                  live_only=group_stats(sec["live_only"]),
                                  research_all=group_stats([dict(ret=r["ret"], ret_stress=r["ret_stress"])
                                                            for r in rlist]))
        out[tag] = sec
        _say(tag, sec["counts"], sec["group_stats"])
    # ---- the ledger's view of every OTC CORE+ first-day top-N pick (context)
    bb = (led.sort_values("scan_ts").drop_duplicates(["stock_id", "bar_date"], keep="last")
          .set_index(["stock_id", "bar_date"])["buy_block"])
    ctx = pk[pk["first_day"] & (pk["market"] == "OTC") & (pd.to_numeric(pk["rank"]) < 20)].copy()
    ctx["buy_block"] = [bb.get((s_, d_)) for s_, d_ in zip(ctx["stock_id"], ctx["bar_date"])]
    out["ledger_context"] = dict(
        otc_first_day_topn=int(len(ctx)),
        by_block=ctx["buy_block"].fillna("buy_ready_or_none").value_counts().to_dict(),
        core_plus_true=int((ctx["core_plus"] == 1).sum()))
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, "R12-live.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=lambda x: x.item() if hasattr(x, "item") else str(x))
    _say("wrote", path)
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        cmd_run()
    else:
        raise SystemExit("usage: run")
