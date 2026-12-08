"""
research_monthly.py -- monthly re-validation of the shipped rule (the tool
itself only REPORTS; it never edits the rule). ASCII only. See docs/ (the
research-automation guide) for the owner-facing text.

    python tools/research_monthly.py all                 # everything, in order
    python tools/research_monthly.py all --no-refresh    # no network
    python tools/research_monthly.py refresh [--dry-run]
    python tools/research_monthly.py build | parity | baseline | candidates | report
    python tools/research_monthly.py adopt <candidate_id> --commit <sha>
           [--date YYYY-MM-DD] [--strategy-version TEXT] [--by auto|owner]

HARD RULE: this tool never changes the live rule. It does not edit scanner/,
DEFAULT_RULE, STRATEGY_VERSION, the phone app or the GUI. Going live is a code
change made by the owner or, under config auto_adopt (owner decision
2026-12-08), by the monthly scheduled Claude session through a coding
subagent. The tool only keeps the books: `all` / `candidates` can move a
candidate to `awaiting_owner` ("every go-live condition met") and nothing
further; only the explicit `adopt` subcommand writes adopted_auto /
adopted_by_owner (+ date, commit) into the queue and an adoption record into
history.json, and only for a candidate that is awaiting_owner. It reads the
live databases not at all; it writes only: the three research DBs +
data/research_taiex.csv (refresh, after a one-time backup), a dated cache
directory outside git, docs/research_reports/<YYYY-MM>.md + history.json, the
candidate queue (awaiting_owner / adopt), data/research_revenue.db (refresh:
months not yet stored + the latest stored month again) and nothing else.

Steps
  refresh     top the research DBs up to the latest completed session. APPEND
              ONLY: stored bars are never rewritten (that would change the
              frozen window); new bars are brought onto the stored price basis
              (a dividend/split after the last fetch re-bases yfinance's whole
              history). One-time backup first. Hole / phantom-session check.
              Also the MOPS monthly-revenue store (needed by the revenue
              candidate); a failure there is a report warning, not an error.
  build       r4_common.py build into a NEW dated cache dir.
  parity      frozen-window reproduction against the pinned cache.
  baseline    shipped rule on OLD / REC / NEW, drift verdict, live record.
              Adopted candidates' filters are applied on top of the pinned
              base sample (parity is NOT: it keeps checking the pre-adoption
              base, because it checks that the data was not touched).
  candidates  pre-registered queue through the harness gates (against the
              live rule = base + adopted filters). Adopted ones are not re-run.
  report      docs/research_reports/<month>.md + history.json.
  adopt       record that a candidate went live (see above); no data needed.

Exit codes: 0 ok | 1 tool error (also: adopt refused) | 2 parity / data alarm |
3 drift alert or a candidate that has met every go-live condition.

Paths: --cache-dir / RESEARCH_CACHE_DIR (exact dir) or RESEARCH_CACHE_ROOT
(parent; the dir is <root>/<data_end>); --pinned-cache / RESEARCH_PINNED_CACHE
(the old r4 cache: gate/universe.pkl, calendar.pkl); --report-dir; --config;
--candidates; --text; --live-record; --offline. The research DBs are read from the
repo's data/ (mount or symlink it elsewhere, e.g. on Colab).
"""
import os as _os
import sys as _sys

_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, _ROOT)

import argparse  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import pickle  # noqa: E402
import sqlite3  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from tools import research_monthly_lib as lib  # noqa: E402

ROOT = _ROOT
DATA = os.path.join(ROOT, "data")
PRICES_DB = os.path.join(DATA, "research_prices.db")
INST_DB = {"OTC": os.path.join(DATA, "research_inst_otc.db"),
           "TSE": os.path.join(DATA, "research_inst_tse.db")}
REVENUE_DB = os.path.join(DATA, "research_revenue.db")
TAIEX_CSV = os.path.join(DATA, "research_taiex.csv")
NAMES_JSON = os.path.join(DATA, "stock_names.json")
RESEARCH_DIR = os.path.join(ROOT, "archive", "research")
LOOKBACK_FULL = 1500           # same as tools/build_research_db.LOOKBACK_DAYS
OVERLAP_DAYS = 25              # calendar days of already-stored bars re-fetched

DEFAULTS = dict(
    config=os.path.join(ROOT, "config", "research_monthly.json"),
    candidates=os.path.join(ROOT, "config", "research_candidates.json"),
    text=os.path.join(ROOT, "config", "research_report_text.json"),
    report_dir=os.path.join(ROOT, "docs", "research_reports"),
    live_record=os.path.join(ROOT, "mobile", "scan_result.json"),
)


def say(*a):
    print(*a)
    sys.stdout.flush()


# ================================================================== context
class Ctx(object):
    """Resolved paths, config and clock for one run."""

    def __init__(self, args):
        self.args = args
        self.now = (datetime.strptime(args.today, "%Y-%m-%d").replace(hour=16)
                    if args.today else datetime.now())
        self.today = self.now.strftime("%Y-%m-%d")
        self.month = args.month or self.today[:7]
        self.config_path = args.config or DEFAULTS["config"]
        self.cand_path = args.candidates or DEFAULTS["candidates"]
        self.text_path = args.text or DEFAULTS["text"]
        self.report_dir = args.report_dir or DEFAULTS["report_dir"]
        self.cfg = lib.validate_config(lib.read_json(self.config_path))
        self.pinned = (args.pinned_cache or os.environ.get("RESEARCH_PINNED_CACHE")
                       or os.path.join(tempfile.gettempdir(), "yentool_round4"))
        self._cache = None

    def data_end(self):
        return db_data_end(PRICES_DB)

    @property
    def cache_dir(self):
        if self._cache is None:
            d = self.args.cache_dir or os.environ.get("RESEARCH_CACHE_DIR")
            if not d:
                root = (os.environ.get("RESEARCH_CACHE_ROOT") or
                        os.path.join(tempfile.gettempdir(), "yentool_research"))
                d = os.path.join(root, self.data_end())
            self._cache = os.path.abspath(d)
        return self._cache

    def reset_cache(self):
        self._cache = None


def db_data_end(db, min_sids=300):
    """Latest session in the research prices DB: a date with >= min_sids
    stocks having volume (the harness's own session rule)."""
    con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    try:
        rows = con.execute(
            "SELECT SUBSTR(date,1,10), SUM(Volume_Lot > 0) FROM data "
            "GROUP BY SUBSTR(date,1,10)").fetchall()
    finally:
        con.close()
    days = sorted(d for d, n in rows if n and n >= min_sids)
    if not days:
        raise RuntimeError("no session with >= %d stocks in %s" % (min_sids, db))
    return days[-1]


# ================================================================== state
def state_path(ctx):
    return os.path.join(ctx.cache_dir, "run_state.json")


def load_state(ctx):
    base = dict(month=ctx.month, run_date=ctx.today, freeze_date=ctx.cfg["freeze_date"],
                recent_from=ctx.cfg.get("recent_from", "2023-09-18"), errors=[])
    p = state_path(ctx)
    if os.path.exists(p):
        try:
            old = lib.read_json(p)
            if old.get("month") == ctx.month:
                base.update(old)
        except ValueError:
            pass
    base["month"], base["run_date"] = ctx.month, ctx.today
    return base


def save_state(ctx, state):
    state["data_end"] = ctx.data_end()
    lib.write_json(state_path(ctx), state)


# ================================================================ refresh
def _taiex_dates():
    if not os.path.exists(TAIEX_CSV):
        return set()
    t = pd.read_csv(TAIEX_CSV)
    return set(t["date"].astype(str).str[:10])


def update_taiex_csv(path, today_session):
    """Append TAIEX closes after the CSV's last date (append only; the old
    bytes stay). The re-fetched overlap must agree with what is stored."""
    import yfinance as yf
    t = pd.read_csv(path)
    t["date"] = t["date"].astype(str).str[:10]
    last = t["date"].max()
    start = (datetime.strptime(last, "%Y-%m-%d") - timedelta(days=40)).strftime("%Y-%m-%d")
    raw = yf.download("^TWII", start=start, auto_adjust=True, progress=False,
                      threads=False, timeout=30)
    if raw is None or raw.empty:
        raise RuntimeError("yfinance returned no ^TWII data")
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    g = raw[["Close"]].dropna().reset_index()
    g.columns = ["date", "close"]
    g["date"] = pd.to_datetime(g["date"]).dt.strftime("%Y-%m-%d")
    both = t.merge(g, on="date", suffixes=("_old", "_new"))
    if len(both) >= 5:
        diff = float((both["close_old"] - both["close_new"]).abs().max())
        if diff > 1.0:
            raise RuntimeError("^TWII overlap disagrees with the stored CSV by %.2f "
                               "points -- not appending" % diff)
    new = g[(g["date"] > last) & (g["date"] <= today_session)]
    if len(new):
        with open(path, "rb") as fh:
            body = fh.read()
        lines = "".join("%s,%r\n" % (r.date, float(r.close)) for r in new.itertuples())
        with open(path, "ab") as fh:
            if not body.endswith(b"\n"):
                fh.write(b"\n")
            fh.write(lines.encode("ascii"))
    return dict(rows=len(new), end=(new["date"].max() if len(new) else last))


def _plan_topup(con, mkt, cfg, old_end, target):
    from scanner import market_filter as mf
    last = dict(con.execute("SELECT stock_id, MAX(date) FROM data GROUP BY stock_id"))
    cut = (datetime.strptime(old_end, "%Y-%m-%d")
           - timedelta(days=cfg["active_grace_days"])).strftime("%Y-%m-%d")
    active = sorted(s for s, d in last.items() if d >= cut and d < target and s in mkt)
    dormant = [s for s, d in last.items() if d < cut]
    no_market = [s for s, d in last.items() if d >= cut and s not in mkt]
    new_ids = sorted(s for s in mkt if s not in last and mf._is_valid_stock_id(s)
                     and s not in mf._GOVT_STOCKS)
    return dict(last=last, active=active, dormant=dormant, no_market=no_market,
                new_ids=new_ids)


def _fetch_with_backoff(tmap, lookback, tries=3):
    from ingestion.price_volume_multi import fetch_yfinance_batch
    for k in range(tries):
        res = fetch_yfinance_batch(tmap, lookback_days=lookback)
        if res:
            return res
        if k == tries - 1:
            break
        wait = (20, 60, 120)[min(k, 2)]
        say("    empty batch (rate limit?) -- backing off %ds" % wait)
        time.sleep(wait)
    return {}


_DB_COLS = ["date", "stock_id", "open", "high", "low", "close", "volume_share",
            "Volume_Lot", "MA5_Volume", "Min_Volume_20", "Max_Price_20", "Min_Price_20"]


def _insert_rows(con, df):
    """INSERT without pandas.to_sql (which commits): the whole top-up is ONE
    transaction, so a crash leaves the DB exactly as it was."""
    recs = []
    for r in df[_DB_COLS].itertuples(index=False):
        row = []
        for k, x in zip(_DB_COLS, r):
            if x is None or (not isinstance(x, str) and pd.isna(x)):
                row.append(None)
            elif k in ("volume_share", "Volume_Lot"):
                row.append(int(x))
            elif k in ("date", "stock_id"):
                row.append(str(x))
            else:
                row.append(float(x))
        recs.append(tuple(row))
    con.executemany("INSERT INTO data (%s) VALUES (%s)"
                    % (", ".join(_DB_COLS), ",".join("?" * len(_DB_COLS))), recs)
    return len(recs)


def _append_stock(con, sid, res_df, tol):
    """Append the aligned new bars of ONE stock (no commit). Returns info."""
    from ingestion.price_volume_multi import _add_derived
    base_cols = ["date", "stock_id", "open", "high", "low", "close", "volume_share"]
    tail = pd.read_sql_query(
        "SELECT date, open, high, low, close, volume_share FROM data "
        "WHERE stock_id = ? ORDER BY date DESC LIMIT 40", con, params=(sid,))
    tail = tail.sort_values("date").reset_index(drop=True)
    last = tail["date"].max() if len(tail) else ""
    rows, info = lib.align_new_rows(tail, res_df, last, tol=tol)
    if len(rows) == 0:
        return info
    rows = rows[base_cols].copy()
    ctxdf = tail.tail(19).copy()
    ctxdf["stock_id"] = sid
    merged = pd.concat([ctxdf[base_cols], rows], ignore_index=True)
    out = _add_derived(merged)
    out = out[out["date"] > last]
    info["rows"] = _insert_rows(con, out)
    return info


def topup_prices(ctx, rec, old_end, target, dry_run):
    from ingestion.price_volume_multi import _add_derived
    cfg = ctx.cfg["refresh"]
    names = lib.read_json(NAMES_JSON)
    mkt = {str(s): (v[1] if isinstance(v, list) and len(v) > 1 else "TSE")
           for s, v in names.items()}
    con = sqlite3.connect(PRICES_DB, timeout=120)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        plan = _plan_topup(con, mkt, cfg, old_end, target)
        rec["plan"] = dict(active=len(plan["active"]), new_stocks=len(plan["new_ids"]),
                           dormant=len(plan["dormant"]), no_market=len(plan["no_market"]))
        say("refresh plan: %d active stocks to top up, %d new, %d dormant, %d without market"
            % (len(plan["active"]), len(plan["new_ids"]), len(plan["dormant"]),
               len(plan["no_market"])))
        if dry_run:
            return plan
        days = (datetime.strptime(ctx.today, "%Y-%m-%d")
                - datetime.strptime(old_end, "%Y-%m-%d")).days + OVERLAP_DAYS
        say("  fetching last %d calendar days for %d stocks (overlap %d days)"
            % (days, len(plan["active"]), OVERLAP_DAYS))

        # phase A: network only, nothing is written yet
        fetched, newfetched = {}, {}

        def fetch_group(ids, lookback, size, sink, label):
            for i in range(0, len(ids), size):
                chunk = ids[i:i + size]
                sink.update(_fetch_with_backoff({s: mkt.get(s, "TSE") for s in chunk}, lookback))
                say("  [%s] %d/%d asked, %d returned"
                    % (label, min(i + size, len(ids)), len(ids), len(sink)))

        fetch_group(plan["active"], days, 50, fetched, "incr")
        missing = [s for s in plan["active"] if s not in fetched]
        if missing:
            say("  retrying %d stocks the first pass did not return" % len(missing))
            fetch_group(missing, days, 10, fetched, "retry")
        if plan["new_ids"]:
            fetch_group(plan["new_ids"], LOOKBACK_FULL, 50, newfetched, "new")

        # phase B: one transaction
        stats = dict(touched=0, rows=0, rebased=[], no_overlap=[], inconsistent=[],
                     new_stocks=0)
        for sid in sorted(fetched):
            info = _append_stock(con, sid, fetched[sid], cfg["basis_tolerance"])
            if info.get("rows"):
                stats["touched"] += 1
                stats["rows"] += info["rows"]
            if info["status"] == "rebased":
                stats["rebased"].append((sid, round(info["price_ratio"], 4),
                                         round(info["volume_ratio"], 4)))
            if info["status"] == "no_overlap":
                stats["no_overlap"].append(sid)
            if info.get("spread", 0) > 0.01:
                stats["inconsistent"].append(sid)
        for sid in sorted(newfetched):
            d = lib.new_stock_rows(newfetched[sid], old_end, target)
            if len(d):
                stats["rows"] += _insert_rows(con, _add_derived(d))
                stats["new_stocks"] += 1
        con.commit()
        con.execute("CREATE INDEX IF NOT EXISTS idx_research ON data(stock_id, date)")
        con.commit()
        unfetched = [s for s in plan["active"] if s not in fetched]
        rec.update(rows_added=stats["rows"], stocks_touched=stats["touched"],
                   n_rebased=len(stats["rebased"]), rebased=stats["rebased"][:40],
                   no_overlap=stats["no_overlap"][:40],
                   n_inconsistent=len(stats["inconsistent"]),
                   unfetched=unfetched[:40], n_unfetched=len(unfetched),
                   n_new_stocks=stats["new_stocks"])
        say("  committed +%d rows (%d stocks, %d rebased, %d new, %d unfetched)"
            % (stats["rows"], stats["touched"], len(stats["rebased"]),
               stats["new_stocks"], len(unfetched)))
        return plan
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def check_and_trim(ctx, rec, old_end, plan):
    """Session sanity after the append: delete phantom / trailing partial
    sessions, flag interior holes and stocks left behind."""
    cfg = ctx.cfg["refresh"]
    con = sqlite3.connect(PRICES_DB, timeout=120)
    try:
        counts = dict(con.execute(
            "SELECT SUBSTR(date,1,10), SUM(Volume_Lot > 0) FROM data "
            "GROUP BY SUBSTR(date,1,10)").fetchall())
        before = sorted(d for d in counts if d <= old_end)[-cfg["reference_sessions"]:]
        ref = float(np.median([counts[d] for d in before]))
        chk = lib.check_sessions(counts, _taiex_dates(), old_end, ref,
                                 cfg["min_session_ratio"])
        drop = sorted(set(chk["phantom"]) | set(chk["trailing_bad"]))
        for d in drop:
            con.execute("DELETE FROM data WHERE SUBSTR(date,1,10) = ?", (d,))
        if drop:
            con.commit()
            say("  removed %d phantom / partial trailing session(s): %s" % (len(drop), drop))
        new_end = db_data_end(PRICES_DB)
        last_now = dict(con.execute("SELECT stock_id, MAX(date) FROM data GROUP BY stock_id"))
    finally:
        con.close()
    active_old = [s for s in last_now if s in plan["last"]
                  and plan["last"][s] >= (datetime.strptime(old_end, "%Y-%m-%d")
                                          - timedelta(days=cfg["active_grace_days"])
                                          ).strftime("%Y-%m-%d")]
    behind = [s for s in active_old if last_now[s] < new_end]
    pct = 100.0 * len(behind) / max(len(active_old), 1)
    rec.update(new_end=new_end, sessions=chk["sessions"], reference_count=ref,
               phantom=chk["phantom"], trailing_removed=chk["trailing_bad"],
               interior_bad=chk["interior_bad"], stocks_behind=len(behind),
               stocks_behind_pct=round(pct, 2), behind_sample=sorted(behind)[:30])
    bad = []
    if chk["interior_bad"]:
        bad.append("sessions with too few stocks inside the gap: %s" % chk["interior_bad"])
    if pct > cfg["max_stocks_behind_pct"]:
        bad.append("%.1f%% of the stocks active at %s have no bar at %s"
                   % (pct, old_end, new_end))
    return bad


def topup_inst(ctx, rec, old_end, new_end):
    from ingestion import inst_history as ih
    from tools.backfill_inst_history import trading_days
    cfgr = ctx.cfg["refresh"]
    for board, db in INST_DB.items():
        key = "inst_" + board.lower()
        have = ih.fetched_dates(db, board, include_failed=False)
        start_from = max(have) if have else old_end
        start = min(start_from, old_end)
        days = trading_days(start, new_end)
        say("inst %s: %d session day(s) %s..%s" % (board, len(days), start, new_end))
        ih.backfill(db, board, days, sleep=(0.5 if board == "OTC" else 1.0),
                    retry_failed=True, log=say)
        con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
        try:
            rows = dict(con.execute(
                "SELECT date, rows FROM fetched WHERE board = ?", (board,)).fetchall())
        finally:
            con.close()
        good = {d: n for d, n in rows.items() if n >= 0}
        failed = {d for d, n in rows.items() if n < 0}
        before = sorted(d for d in good if d <= old_end and good[d] > 0)[-20:]
        ref = float(np.median([good[d] for d in before])) if before else 0
        new_days = [d for d in days if d > old_end]
        chk = lib.check_inst_days(good, failed, new_days, cfgr["min_session_ratio"], ref)
        rec[key] = dict(end=max(good) if good else None, ok=chk["ok"],
                        problems=chk["problems"][:20])


def topup_revenue(ctx, state):
    """Bring data/research_revenue.db (MOPS monthly revenue, used by the
    round-7 revenue candidate) up to the latest published month: only months
    not yet stored plus the latest stored month again (~4 requests a month).
    Skipped under --no-refresh / --offline / --dry-run. A failure never stops
    the run and is never silent: it becomes a warning in the state (and so in
    the report), not an error. Returns the record kept in state['refresh']."""
    a = ctx.args
    if getattr(a, "no_refresh", False) or getattr(a, "offline", False):
        return dict(status="skipped")
    if getattr(a, "dry_run", False):
        say("revenue: dry run, not fetched")
        return dict(status="skipped")
    from ingestion import revenue_history as rh
    try:
        rec = rh.refresh(REVENUE_DB, rh.previous_month(ctx.today), sleep=3.0, log=say)
    except Exception as exc:
        rec = dict(status="failed", why="%s: %s" % (type(exc).__name__, str(exc)[:200]))
        traceback.print_exc()
    warns = [w for w in state.get("warnings", []) if not w.startswith("revenue:")]
    if rec["status"] == "missing":
        warns.append("revenue: no research revenue store (tools/backfill_revenue_history.py)")
    elif rec["status"] == "failed":
        warns.append("revenue: refresh failed (%s)" % rec["why"])
    elif rec["status"] == "partial":
        bad = rec.get("failed", []) + rec.get("kept", [])
        warns.append("revenue: %d page(s) not refreshed: %s" % (len(bad), "; ".join(bad[:6])))
    if warns:
        state["warnings"] = warns
    else:
        state.pop("warnings", None)
    say("revenue: %s" % rec["status"])
    return rec


def step_refresh(ctx, state):
    cfg = ctx.cfg["refresh"]
    old_end = db_data_end(PRICES_DB)
    target = lib.latest_completed_session(ctx.now)
    rec = dict(status="ok", old_end=old_end, target=target, new_end=old_end)
    prev = state.get("refresh") or {}
    keep_prev = (prev.get("new_end") == old_end
                 and prev.get("status") in ("ok", "hole") and not ctx.args.dry_run)
    if ctx.args.no_refresh:
        if keep_prev:
            say("refresh: skipped; keeping the record of the earlier refresh (data ends %s)" % old_end)
            return
        rec["status"] = "skipped"
        state["refresh"] = rec
        say("refresh: skipped (--no-refresh); research data ends %s" % old_end)
        return
    if keep_prev and target <= old_end:
        say("refresh: data already at %s; keeping the earlier refresh record" % old_end)
        prev["revenue"] = topup_revenue(ctx, state)
        return
    state["refresh"] = rec
    files = [PRICES_DB, INST_DB["OTC"], INST_DB["TSE"], TAIEX_CSV]
    dest = os.path.join(DATA, "backup_research_%s" % old_end)
    if not ctx.args.dry_run and target > old_end:
        bk = lib.make_backup(files, dest, cfg["backup_free_factor"])
        rec["backup"] = dict(status=bk["status"], dest=lib.display_path(dest, ROOT),
                             mb=round(bk["bytes"] / 1e6))
        say("backup: %s -> %s" % (bk["status"], dest))
    try:
        if target > old_end:
            plan = topup_prices(ctx, rec, old_end, target, ctx.args.dry_run)
            if ctx.args.dry_run:
                rec["status"] = "dry_run"
                return
            tx = update_taiex_csv(TAIEX_CSV, target)
            rec["taiex_end"] = tx["end"]
            say("taiex csv: +%d rows, ends %s" % (tx["rows"], tx["end"]))
            bad = check_and_trim(ctx, rec, old_end, plan)
            bk_db = os.path.join(dest, os.path.basename(PRICES_DB))
            if os.path.exists(bk_db):
                same = (lib.frozen_fingerprint(PRICES_DB, old_end)
                        == lib.frozen_fingerprint(bk_db, old_end))
                rec["frozen_unchanged"] = same
                if not same:
                    bad.append("bars dated <= %s differ from the pre-refresh backup" % old_end)
        else:
            say("refresh: price DB already at %s (target %s)" % (old_end, target))
            rec["new_end"] = old_end
            bad = []
            rec["taiex_end"] = update_taiex_csv(TAIEX_CSV, target)["end"]
        topup_inst(ctx, rec, old_end, rec["new_end"])
        for k in ("inst_otc", "inst_tse"):
            if not rec[k]["ok"]:
                bad.append("%s: %s" % (k, "; ".join(rec[k]["problems"][:3])))
        if bad:
            rec["status"] = "hole"
            rec["why"] = " | ".join(bad)
            say("refresh: DATA ALARM -- %s" % rec["why"])
        else:
            say("refresh: ok, %s -> %s, +%d rows"
                % (old_end, rec["new_end"], rec.get("rows_added", 0)))
    except Exception as exc:       # keep the partial result visible in the report
        rec["status"] = "failed"
        rec["why"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
        state["errors"].append("refresh: " + rec["why"])
        say("refresh FAILED: " + rec["why"])
        traceback.print_exc()
    rec["revenue"] = topup_revenue(ctx, state)
    ctx.reset_cache()


# ================================================================== build
def _stamp():
    st = os.stat(PRICES_DB)
    return dict(data_end=db_data_end(PRICES_DB), size=st.st_size)


def step_build(ctx, state):
    cache = ctx.cache_dir
    os.makedirs(cache, exist_ok=True)
    stamp_file = os.path.join(cache, "build_stamp.json")
    uni = os.path.join(cache, "gate", "universe.pkl")
    cur = _stamp()
    if (not ctx.args.force_build and os.path.exists(uni) and os.path.exists(stamp_file)
            and lib.read_json(stamp_file).get("data_end") == cur["data_end"]
            and lib.read_json(stamp_file).get("size") == cur["size"]):
        state["build"] = dict(status="reused", cache_dir=cache, seconds=0)
        say("build: reusing %s (built for data end %s)" % (cache, cur["data_end"]))
        return
    # r4_common writes gate/universe.pkl only when it is ABSENT, so a rebuild
    # into an existing dated cache would keep serving the previous universe
    # (seen 2026-12-07: stale universe.pkl next to a fresh universe_*.pkl).
    # This directory is the tool's own; the pinned cache is never passed here.
    if os.path.exists(uni):
        os.remove(uni)
    env = dict(os.environ, ROUND4_CACHE=cache, GATE_CACHE=os.path.join(cache, "gate"),
               PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    cmd = [sys.executable, "-X", "utf8", os.path.join(RESEARCH_DIR, "r4_common.py"), "build"]
    log = os.path.join(cache, "build.log")
    say("build: %s (log %s)" % (" ".join(cmd[1:]), log))
    t0 = time.time()
    with open(log, "w", encoding="utf-8") as fh:
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="replace")
        for line in p.stdout:
            fh.write(line)
            fh.flush()
            say("  | " + line.rstrip())
        rc = p.wait()
    secs = round(time.time() - t0)
    if rc != 0 or not os.path.exists(uni):
        state["build"] = dict(status="failed", cache_dir=cache, seconds=secs, returncode=rc)
        state["errors"].append("build failed (rc=%s), see %s" % (rc, log))
        say("build FAILED rc=%s" % rc)
        return
    lib.write_json(stamp_file, dict(cur, built=ctx.today))
    state["build"] = dict(status="ok", cache_dir=cache, seconds=secs)
    say("build: done in %ds" % secs)


# ================================================================ harness
_R4 = None


def get_r4(cache_dir):
    """Import the research harness bound to `cache_dir` (the harness reads its
    cache location from the environment at import time, once per process)."""
    global _R4
    if _R4 is not None:
        if os.path.abspath(_R4.CACHE) != os.path.abspath(cache_dir):
            raise RuntimeError("r4_common is already loaded for %s" % _R4.CACHE)
        return _R4
    os.environ["ROUND4_CACHE"] = cache_dir
    os.environ["GATE_CACHE"] = os.path.join(cache_dir, "gate")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.dont_write_bytecode = True
    sys.path.insert(0, RESEARCH_DIR)
    import r4_common as r4
    _R4 = r4
    return r4


def _feat(t):
    return {k: (None if v is None else float(v)) for k, v in t.items()
            if k not in lib._ARRAY_KEYS and k not in ("sig", "sid")}


def _records(r4, ts, b0, b1):
    out = {}
    for i, t in enumerate(ts):
        r0, r1 = b0.iloc[i], b1.iloc[i]
        out[(t["sig"], t["sid"])] = dict(
            feat=_feat(t),
            bars=dict(dates=list(t["dates"]), o=t["o"], h=t["h"], l=t["l"], c=t["c"]),
            res=dict(exit=r0["exit"], why=r0["why"], ret=float(r0["ret"]),
                     ret_slip=float(r1["ret"]), bars=int(r0["bars"])),
            n_bars=len(t["dates"]), exit_bar=int(r0["exit_bar"]))
    return out


def _provisional_mask(r4, ts, b0):
    cap = r4.R["ride_cap"]
    return np.array([lib.is_provisional(len(t["dates"]), b0.iloc[i]["why"],
                                        int(b0.iloc[i]["exit_bar"]), cap)
                     for i, t in enumerate(ts)], bool)


def _stats_by_window(df, recent_from, freeze):
    w = lib.add_windows(df, recent_from, freeze)
    return {k: lib.window_stats(w.loc[w["window"] == k, "ret"]) for k in ("OLD", "REC", "NEW")}


# ================================================================== parity
def step_parity(ctx, state):
    rec = dict(status="skipped", why="")
    state["parity"] = rec
    pin = os.path.join(ctx.pinned, "gate", "universe.pkl")
    if not os.path.exists(pin):
        rec["why"] = "pinned cache not found: %s" % pin
        state["errors"].append("parity: " + rec["why"])
        say("parity: " + rec["why"])
        return
    r4 = get_r4(ctx.cache_dir)
    cfg = ctx.cfg
    freeze = cfg["freeze_date"]
    old_all = pickle.load(open(pin, "rb"))
    old_core = [t for t in old_all if r4.g.passes(t, r4.g.BASE_GATE)]
    say("parity: pinned cache %s (%d trades, %d CORE+)" % (ctx.pinned, len(old_all), len(old_core)))
    df0 = r4.evaluate(old_core)
    df1 = r4.evaluate(old_core, r4.SLIP)
    old_recs = _records(r4, old_core, df0, df1)
    prov = _provisional_mask(r4, old_core, df0)
    truncated = [k for k, p in zip(old_recs, prov) if p]
    # reference sanity: the pinned cache itself must reproduce the pinned numbers
    rf = cfg["recent_from"]
    pin_stats = _stats_by_window(df0, rf, "9999-12-31")
    ref_ok, ref_bad = lib.headline_matches(pin_stats, cfg["pinned_baseline"])
    complete = {k: v for k, v in old_recs.items() if k not in set(truncated)}
    ts, b0, b1 = r4.base("research", "core")
    new_recs = _records(r4, ts, b0, b1)
    new_cmp = {k: v for k, v in new_recs.items() if k not in set(truncated)}
    try:
        cal = pickle.load(open(os.path.join(ctx.pinned, "calendar.pkl"), "rb"))
        cutoff_sig = cal[-(r4.g.HOLD + 1)]
    except Exception:
        cutoff_sig = max(k[0] for k in old_recs)
    cmp_ = lib.parity_compare(complete, new_cmp, cutoff_sig)
    # headline: the new cache's replay of exactly the frozen-complete set
    keys = set(complete)
    sel = [i for i, t in enumerate(ts) if (t["sig"], t["sid"]) in keys]
    head_stats = _stats_by_window(b0.iloc[sel], rf, "9999-12-31")
    if truncated:
        pin_sub = pd.DataFrame([dict(sig=k[0], ret=v["res"]["ret"]) for k, v in complete.items()])
        pb = _stats_by_window(pin_sub, rf, "9999-12-31")
        head_ok, head_bad = lib.headline_matches(head_stats, pb)
    else:
        head_ok, head_bad = lib.headline_matches(head_stats, cfg["pinned_baseline"])
    headline = {}
    for w in ("REC", "OLD"):
        headline[w] = dict(n=head_stats[w]["n"], win=head_stats[w]["win"],
                           mean=head_stats[w]["mean"], pinned_n=cfg["pinned_baseline"][w]["n"],
                           pinned_win=cfg["pinned_baseline"][w]["win"],
                           pinned_mean=cfg["pinned_baseline"][w]["mean"])
    listing = []
    for k in truncated:
        n = new_recs.get(k)
        listing.append("%s %s: old %s %+.2f%% -> new %s %+.2f%%" % (
            k[0], k[1], old_recs[k]["res"]["why"], old_recs[k]["res"]["ret"],
            n["res"]["why"] if n else "-", n["res"]["ret"] if n else float("nan")))
    ok = cmp_["ok"] and head_ok and ref_ok
    rec.update(cmp_)
    rec.update(status="ok" if ok else "failed", cap=r4.R["ride_cap"], cutoff_sig=cutoff_sig,
               n_truncated=len(truncated), truncated_listing=listing, headline=headline,
               headline_ok=head_ok, headline_bad=head_bad, reference_ok=ref_ok,
               reference_bad=ref_bad, pinned_cache=ctx.pinned)
    if ref_bad:
        rec["differing"] = ["pinned cache does not reproduce the pinned numbers: %s"
                            % "; ".join(ref_bad)] + rec.get("differing", [])
        rec["n_differing"] = rec.get("n_differing", 0) + 1
    if head_bad:
        rec["differing"] = ["headline mismatch: %s" % "; ".join(head_bad)] + rec.get("differing", [])
        rec["n_differing"] = rec.get("n_differing", 0) + 1
    say("parity: %s -- %d/%d identical, missing %d, extra %d, differing %d, truncated %d, "
        "newly eligible %d (cutoff signal day %s)"
        % (rec["status"].upper(), cmp_["n_identical"], cmp_["n_old"], cmp_["n_missing"],
           cmp_["n_extra"], cmp_["n_differing"], len(truncated), cmp_["n_newly_eligible"],
           cutoff_sig))
    for w in ("REC", "OLD"):
        h = headline[w]
        say("  headline %s n=%d win %.2f mean %+.2f (pinned %d / %.2f / %+.2f)"
            % (w, h["n"], h["win"], h["mean"], h["pinned_n"], h["pinned_win"], h["pinned_mean"]))
    if ok:
        pass
    else:
        for item in (rec.get("differing") or [])[:10]:
            say("  DIFF " + item)


# ============================================================== baseline
def _http_fetch(url, timeout=20):
    """Download a small public file (stdlib only). Raises on any failure."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "yentool-research-monthly"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def read_live_record(ctx, data_end, fetch=None):
    """--live-record PATH wins (no download). Otherwise the cloud copy named
    by config live_record_url (kept in the run cache dir), falling back to
    the local mobile/scan_result.json. --offline skips the download;
    --no-refresh does not (it is one small file)."""
    if ctx.args.live_record:
        return lib.load_live_record(None, ctx.args.live_record, data_end, None, root=ROOT)
    url = ctx.cfg.get("live_record_url")
    if getattr(ctx.args, "offline", False) and url:
        fetch = None
    elif fetch is None:
        fetch = _http_fetch
    save_to = os.path.join(ctx.cache_dir, "live_record_download.json") if url else None
    return lib.load_live_record(url, DEFAULTS["live_record"], data_end, fetch,
                                save_to=save_to, root=ROOT)


def _adopted_queue(ctx):
    """Adopted entries of the candidate queue (validated), [] if no queue."""
    if not os.path.exists(ctx.cand_path):
        return []
    entries = lib.validate_candidates(lib.read_json(ctx.cand_path), ctx.today, ROOT)
    return lib.adopted_entries(entries)


def apply_adopted_filters(adopted, ts_ok, d0, d1):
    """The research version of the LIVE rule: the pinned base sample (already
    without provisional trades) AND every adopted candidate's keep_mask.
    Returns (ts, d0, d1, info). With no adopted entry nothing changes."""
    if not adopted:
        return ts_ok, d0, d1, []
    masks, info = [], []
    for e in adopted:
        m = np.asarray(_load_candidate_fn(e)(ts_ok, d0), bool)
        if len(m) != len(d0):
            raise lib.ConfigError("%s: mask length %d != %d trades"
                                  % (e["id"], len(m), len(d0)))
        masks.append(m)
    keep = lib.combine_masks(masks, len(d0))
    idx = np.flatnonzero(keep)
    for e, m in zip(adopted, masks):
        info.append(dict(id=e["id"], adopted_date=e.get("adopted_date"),
                         adopted_commit=e.get("adopted_commit"),
                         strategy_version=e.get("strategy_version"),
                         own_kept=int(m.sum()), kept=int(keep.sum()), of=int(len(d0))))
    return ([ts_ok[i] for i in idx], d0.iloc[idx].reset_index(drop=True),
            d1.iloc[idx].reset_index(drop=True), info)


def _money_rows(r4, df, mcfg):
    if len(df) < mcfg["min_trades"]:
        return []
    span = (pd.to_datetime(df["exit"]).max() - pd.to_datetime(df["entry"]).min()).days
    if span < mcfg["min_span_days"]:
        return []
    try:
        t = r4.money(df, slots=tuple(mcfg["slots"]))
    except Exception:
        return []
    return [dict(slots=int(r["slots"]), taken=int(r["taken"]), offered=int(r["offered"]),
                 cagr=float(r["cagr"]), mdd=float(r["mdd"])) for _, r in t.iterrows()]


def step_baseline(ctx, state):
    r4 = get_r4(ctx.cache_dir)
    cfg = ctx.cfg
    freeze, rf = cfg["freeze_date"], cfg["recent_from"]
    if rf != r4.RECENT_FROM:
        raise lib.ConfigError("config recent_from %s != harness RECENT_FROM %s" % (rf, r4.RECENT_FROM))
    ts, b0, b1 = r4.base("research", "core")
    prov = _provisional_mask(r4, ts, b0)
    ok = ~prov
    ts_ok = [t for t, k in zip(ts, ok) if k]
    d0, d1 = b0[ok].reset_index(drop=True), b1[ok].reset_index(drop=True)
    adopted = _adopted_queue(ctx)
    pre_n = {}
    if adopted:
        pre = lib.add_windows(d0, rf, freeze)
        pre_n = {w: int((pre["window"] == w).sum()) for w in ("OLD", "REC", "NEW")}
        say("baseline: applying %d adopted filter(s) on top of the pinned base sample: %s"
            % (len(adopted), [e["id"] for e in adopted]))
    ts_ok, d0, d1, adopted_info = apply_adopted_filters(adopted, ts_ok, d0, d1)
    w0 = lib.add_windows(d0, rf, freeze)
    w1 = lib.add_windows(d1, rf, freeze)
    windows, money = {}, {}
    for w in ("OLD", "REC", "NEW"):
        a, b = w0[w0["window"] == w], w1[w1["window"] == w]
        s, sb = lib.window_stats(a["ret"]), lib.window_stats(b["ret"])
        windows[w] = dict(n=s["n"], win=s["win"], mean=s["mean"], sum=s["sum"],
                          slip_win=sb["win"], slip_mean=sb["mean"])
        money[w] = _money_rows(r4, a.reset_index(drop=True), cfg["money"])
    new = w0[w0["window"] == "NEW"]
    drift = lib.drift_verdict(new["ret"].to_numpy(float), new["sig"].to_numpy(),
                              cfg["pinned_baseline"]["REC"]["win"], cfg["drift"])
    drift["frozen_win"] = cfg["pinned_baseline"]["REC"]["win"]
    tx = pd.read_csv(TAIEX_CSV)
    gate = lib.gate_context(tx["date"].astype(str).str[:10], tx["close"], freeze)
    # trades the pinned universe did not have but that are final now
    pin = os.path.join(ctx.pinned, "gate", "universe.pkl")
    pinned_keys = set()
    if os.path.exists(pin):
        pinned_keys = {(t["sig"], t["sid"]) for t in pickle.load(open(pin, "rb"))}
    newly = []
    for i, t in enumerate(ts):
        k = (t["sig"], t["sid"])
        if (not prov[i]) and k not in pinned_keys and t["sig"] <= freeze:
            newly.append("%s %s: %s %+.2f%%" % (t["sig"], t["sid"], b0.iloc[i]["why"],
                                              b0.iloc[i]["ret"]))
    prov_new = int(sum(1 for i, t in enumerate(ts) if prov[i] and t["sig"] > freeze))
    de = ctx.data_end()
    state["baseline"] = dict(
        windows=windows, money=money, drift=drift, gate=gate,
        adopted=adopted_info, pre_adoption_n=pre_n,
        provisional_total=int(prov.sum()), provisional_new=prov_new,
        provisional_list=["%s %s" % (t["sig"], t["sid"]) for i, t in enumerate(ts) if prov[i]][:30],
        newly_complete=newly, live_record=read_live_record(ctx, de),
        exits=w0.groupby("window")["why"].value_counts().unstack(fill_value=0).to_dict("index"))
    for w in ("OLD", "REC", "NEW"):
        s = windows[w]
        say("baseline %s: n=%d win %s mean %s | slip win %s mean %s"
            % (w, s["n"], "-" if s["win"] is None else "%.2f" % s["win"],
               "-" if s["mean"] is None else "%+.2f" % s["mean"],
               "-" if s["slip_win"] is None else "%.2f" % s["slip_win"],
               "-" if s["slip_mean"] is None else "%+.2f" % s["slip_mean"]))
    say("drift: %s (n=%d, min %d)" % (drift["verdict"], drift["n"], drift["min_new_trades"]))
    say("gate since freeze: %d sessions, closed %d, longest closed %d, max drawdown %s%%"
        % (gate["sessions"], gate["closed"], gate["longest_closed"], gate["max_drawdown_pct"]))
    say("provisional (still open at data end): %d (NEW %d)" % (int(prov.sum()), prov_new))


# ============================================================ candidates
def _load_candidate_module(entry):
    path = os.path.join(ROOT, entry["module"])
    spec = importlib.util.spec_from_file_location("cand_" + entry["id"].replace("-", "_"), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_candidate_fn(entry):
    fn = getattr(_load_candidate_module(entry), entry["function"], None)
    if not callable(fn):
        raise lib.ConfigError("%s: %s has no callable %s" % (entry["id"], entry["module"],
                                                            entry["function"]))
    return fn


def _candidate_coverage(entry, ts, d0):
    """Optional module function coverage(ts, df) -> bool array (True = the
    feature the candidate needs exists for that trade). Returns None when the
    module has none (the report then shows nothing extra); a failure is
    recorded, not raised, so the gate run still completes."""
    fn = getattr(_load_candidate_module(entry), "coverage", None)
    if not callable(fn):
        return None
    try:
        cv = np.asarray(fn(ts, d0), bool)
        if len(cv) != len(d0):
            raise ValueError("coverage length %d != %d trades" % (len(cv), len(d0)))
    except Exception as exc:
        return dict(error="%s: %s" % (type(exc).__name__, str(exc)[:160]))
    post = np.asarray([s > entry["registered"] for s in d0["sig"]], bool)
    return dict(total=int(len(cv)), missing=int((~cv).sum()),
                post_n=int(post.sum()), post_missing=int((post & ~cv).sum()))


def _gates_text(res):
    c = res["windows"]
    seven = "ok" if res["seven_ok"] else "FAIL"
    money = "ok" if res["money_ok"] else "FAIL"
    ctl = "-" if res["control_ok"] is None else ("PASS" if res["control_ok"] else "FAIL")
    return "7:%s K2:%s I4:%s" % (seven, money, ctl)


def step_candidates(ctx, state):
    doc = lib.read_json(ctx.cand_path)
    entries = lib.validate_candidates(doc, ctx.today, ROOT)
    min_post = ctx.cfg["candidates"]["min_post_trades"]
    out = dict(min_post_trades=min_post, items=[], manual=[])
    state["candidates"] = out
    only = ctx.args.only
    if state.get("parity", {}).get("status") == "failed":
        for e in entries:
            out["items"].append(dict(id=e["id"], status=e["status"], registered=e["registered"],
                                     post_n="-", gates="-", reason="skipped_parity"))
        say("candidates: skipped, parity failed")
        return
    todo = [e for e in entries if (e["id"] == only if only else
                                   (e["status"] == "watching" and e.get("enabled", True)))]
    if only and not todo:
        raise lib.ConfigError("no candidate with id %r" % only)
    if only and todo[0]["status"] in lib.ADOPTED_STATUSES:
        raise lib.ConfigError("candidate %r is already adopted (part of the live rule)" % only)
    r4 = get_r4(ctx.cache_dir) if todo else None
    if todo:
        ts, b0, b1 = r4.base("research", "core")
        prov = _provisional_mask(r4, ts, b0)
        keepi = [i for i in range(len(ts)) if not prov[i]]
        ts_ok = [ts[i] for i in keepi]
        d0 = b0.iloc[keepi].reset_index(drop=True)
        d1 = b1.iloc[keepi].reset_index(drop=True)
        # a new candidate is judged against the rule that is LIVE: the pinned
        # base sample with the adopted filters already applied
        ts_ok, d0, d1, _ = apply_adopted_filters(lib.adopted_entries(entries), ts_ok, d0, d1)
    results = {}
    for e in todo:
        say("candidate %s ..." % e["id"])
        fn = _load_candidate_fn(e)
        keep = np.asarray(fn(ts_ok, d0), bool)
        if len(keep) != len(d0):
            raise lib.ConfigError("%s: mask length %d != %d trades" % (e["id"], len(keep), len(d0)))
        res = r4.report_filter(e["id"], d0, keep, base_slip=d1, slots=(3, 5, 8), quiet=True)
        view = lib.post_window_view(d0, keep, e["registered"])
        status, reason, post_n = lib.decide_status(e, bool(res["candidate"]), view, min_post)
        results[e["id"]] = dict(status=status, reason=reason, post_n=post_n,
                                gates=_gates_text(res), view=view, kept=int(keep.sum()))
        cov = _candidate_coverage(e, ts_ok, d0)
        if cov is not None:
            results[e["id"]]["coverage"] = cov
            say("  feature coverage: %s" % cov)
        say("  -> %s (%s); gates %s; post-registration baseline n=%d, kept n=%d"
            % (status, reason, results[e["id"]]["gates"], post_n, view["kept"]["n"]))
    transitions = []
    for e in entries:
        r = results.get(e["id"])
        if e["status"] in lib.ADOPTED_STATUSES:
            out["items"].append(dict(id=e["id"], status=e["status"], registered=e["registered"],
                                     post_n="-", gates="-", reason="adopted",
                                     adopted_date=e.get("adopted_date"),
                                     adopted_commit=e.get("adopted_commit"),
                                     strategy_version=e.get("strategy_version")))
            continue
        if only:
            if r:
                out["manual"].append(dict(id=e["id"], **r))
            out["items"].append(dict(id=e["id"], status=e["status"], registered=e["registered"],
                                     post_n="-", gates="-",
                                     reason="disabled" if not e.get("enabled", True) else "not_watching"))
            continue
        if r is None:
            reason = "disabled" if not e.get("enabled", True) else "not_watching"
            if e["status"] == "awaiting_owner":
                reason = "awaiting_adoption"
            out["items"].append(dict(id=e["id"], status=e["status"], registered=e["registered"],
                                     post_n="-", gates="-", reason=reason))
            continue
        item = dict(id=e["id"], status=r["status"], registered=e["registered"],
                    post_n=r["post_n"], gates=r["gates"], reason=r["reason"],
                    post=r["view"])
        if r.get("coverage") is not None:
            item["coverage"] = r["coverage"]
        out["items"].append(item)
        if r["status"] != e["status"]:
            transitions.append((e["id"], r["status"]))
    if transitions:
        for e in doc["candidates"]:
            for cid, st in transitions:
                if e["id"] == cid and st == "awaiting_owner":   # the only move the tool makes
                    e["status"] = "awaiting_owner"
                    e["awaiting_since"] = ctx.today
        lib.write_json(ctx.cand_path, doc)
        say("candidates: %s -> awaiting_owner = every go-live condition met (written to %s)"
            % ([t[0] for t in transitions], ctx.cand_path))


# ================================================================ report
def step_report(ctx, state):
    text = lib.read_json(ctx.text_path)
    state["freeze_date"] = ctx.cfg["freeze_date"]
    state["recent_from"] = ctx.cfg.get("recent_from")
    state["auto_adopt"] = lib.is_auto_adopt(ctx.cfg)
    save_state(ctx, state)
    body = lib.render_report(state, text)
    os.makedirs(ctx.report_dir, exist_ok=True)
    path = os.path.join(ctx.report_dir, "%s.md" % ctx.month)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
        if not body.endswith("\n"):
            fh.write("\n")
    code = lib.final_exit_code(state)
    lib.update_history(os.path.join(ctx.report_dir, "history.json"),
                       lib.history_record(state, code))
    state["report_path"] = path
    say("report: %s (exit code %d)" % (path, code))


# ================================================================== adopt
def cmd_adopt(ctx):
    """`adopt <id> --commit <sha>`: bookkeeping only. Nothing is written
    unless every check passes; no git call, no rule change."""
    a = ctx.args
    if not a.candidate_id:
        raise lib.AdoptRefused("adopt needs a candidate id")
    if not a.commit:
        raise lib.AdoptRefused("adopt needs --commit <sha> (the commit that put it live)")
    by = a.by or "auto"
    date = a.date or ctx.today
    doc = lib.read_json(ctx.cand_path)
    lib.validate_candidates(doc, ctx.today, ROOT)
    hist_path = os.path.join(ctx.report_dir, "history.json")
    if by == "auto":
        why = lib.auto_adopt_guard(lib.read_history(hist_path), date[:7])
        if why:
            raise lib.AdoptRefused("automatic adoption refused: " + "; ".join(why))
    rec = lib.adopt_candidate(doc, a.candidate_id, by, a.commit, date, ctx.today,
                              lib.is_auto_adopt(ctx.cfg), a.strategy_version)
    lib.write_json(ctx.cand_path, doc)
    try:
        lib.append_adoption(hist_path, rec)
    except Exception as exc:
        say("WARNING: the queue was updated but history.json was not (%s); add this "
            "record to history.json by hand: %s" % (exc, json.dumps(rec)))
        raise
    say("adopted %s (%s) at commit %s on %s" % (rec["candidate"], rec["by"], rec["commit"],
                                                  rec["date"]))
    say("undo: git revert %s, then set the candidate's status back by hand" % rec["commit"])
    return lib.EXIT_OK


# ================================================================== main
STEPS = ("refresh", "build", "parity", "baseline", "candidates", "report")


def _guard(name, fn, ctx, state):
    try:
        fn(ctx, state)
    except lib.ConfigError:
        raise
    except Exception as exc:
        state["errors"].append("%s: %s: %s" % (name, type(exc).__name__, str(exc)[:200]))
        say("STEP %s FAILED: %s" % (name, exc))
        traceback.print_exc()


def run_all(ctx, state):
    _guard("refresh", step_refresh, ctx, state)
    ctx.reset_cache()
    ref_bad = state.get("refresh", {}).get("status") in ("hole", "failed")
    if not ref_bad:
        _guard("build", step_build, ctx, state)
        if state.get("build", {}).get("status") in ("ok", "reused"):
            _guard("parity", step_parity, ctx, state)
            _guard("baseline", step_baseline, ctx, state)
            if state.get("parity", {}).get("status") == "ok":
                _guard("candidates", step_candidates, ctx, state)
    else:
        say("refresh alarm: build / parity / baseline / candidates skipped")
    save_state(ctx, state)
    step_report(ctx, state)


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], prog="research_monthly.py")
    p.add_argument("command", choices=STEPS + ("all", "adopt"))
    p.add_argument("candidate_id", nargs="?", help="adopt: the candidate id")
    p.add_argument("--commit", help="adopt: the commit (7-40 hex) that put it live")
    p.add_argument("--date", help="adopt: YYYY-MM-DD (default: today)")
    p.add_argument("--strategy-version", help="adopt: the new STRATEGY_VERSION text")
    p.add_argument("--by", choices=("auto", "owner"), help="adopt: who (default auto)")
    p.add_argument("--no-refresh", action="store_true", help="skip the network refresh")
    p.add_argument("--dry-run", action="store_true", help="refresh: print the plan only")
    p.add_argument("--force-build", action="store_true", help="rebuild even if the cache matches")
    p.add_argument("--cache-dir"), p.add_argument("--pinned-cache")
    p.add_argument("--report-dir"), p.add_argument("--config")
    p.add_argument("--candidates"), p.add_argument("--text")
    p.add_argument("--live-record", help="local scan_result.json (skips the download)")
    p.add_argument("--offline", action="store_true", help="do not download the live record")
    p.add_argument("--month", help="YYYY-MM report month (default: this month)")
    p.add_argument("--today", help="YYYY-MM-DD, override the clock (tests)")
    p.add_argument("--only", help="candidates: run this id once, whatever its status; "
                                  "nothing is recorded or written")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    os.chdir(ROOT)
    try:
        ctx = Ctx(args)
        cmd = args.command
        if cmd == "adopt":
            return cmd_adopt(ctx)
        state = load_state(ctx)
        if cmd == "all":
            run_all(ctx, state)
        else:
            fn = {"refresh": step_refresh, "build": step_build, "parity": step_parity,
                  "baseline": step_baseline, "candidates": step_candidates,
                  "report": step_report}[cmd]
            if cmd == "refresh":
                fn(ctx, state)
                ctx.reset_cache()
            else:
                _guard(cmd, fn, ctx, state)
            if cmd != "report" and not args.dry_run:
                save_state(ctx, state)
        code = lib.final_exit_code(state)
        say("exit code %d" % code)
        return code
    except lib.AdoptRefused as exc:
        say("ADOPT REFUSED: %s" % exc)
        return lib.EXIT_ERROR
    except lib.ConfigError as exc:
        say("CONFIG ERROR: %s" % exc)
        return lib.EXIT_ERROR
    except Exception:
        traceback.print_exc()
        return lib.EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
