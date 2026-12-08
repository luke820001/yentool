"""
research_monthly_lib.py -- the pure, testable half of tools/research_monthly.py.
ASCII only. No network, no research DB, no r4_common import: everything here
takes plain dicts / DataFrames so tests/test_research_monthly.py can run in CI.

What lives here
  * config + candidate-queue loading and STRICT validation;
  * the window split (OLD / REC / NEW), provisional-trade detection, drift
    verdict (pre-registered thresholds), gate context for the zero-trade case;
  * parity comparison of two trade sets (frozen-window reproduction);
  * candidate status logic -- which can NEVER produce an adopted status
    (adopted_auto / adopted_by_owner are written only by `adopt_candidate`,
    reached only through the explicit `adopt` subcommand);
  * refresh helpers: basis alignment of top-up bars, session sanity check,
    backup helper, inst-day check;
  * report rendering (all Chinese comes from config/research_report_text.json),
    month overwrite, history.json de-duplication, exit-code logic.

The tool is REPORT-ONLY. Nothing in this file edits scanner/ or any rule;
`adopt_candidate` only records, in the queue file and history.json, that the
monthly session (auto_adopt) or the owner put a candidate live.
"""
import json
import math
import os
import re
import shutil
import sqlite3
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

STATUSES = ("watching", "rejected", "awaiting_owner", "adopted_by_owner", "adopted_auto")
ADOPTED_STATUSES = ("adopted_by_owner", "adopted_auto")
ADOPT_BY = {"auto": "adopted_auto", "owner": "adopted_by_owner"}
DIRECTIONS = ("up", "down")
VERDICTS = ("no_new_trades", "sample_too_small", "ok", "alert")

EXIT_OK, EXIT_ERROR, EXIT_DATA_ALARM, EXIT_OWNER_ATTENTION = 0, 1, 2, 3

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_CAND_DIR = "archive/research/candidates/"


class ConfigError(ValueError):
    """A config / candidate file that must not be run on."""


class AdoptRefused(ConfigError):
    """`adopt` was asked for something the queue / guard rails do not allow.
    Nothing has been written when this is raised."""


# ================================================================== json io
def jsonable(x):
    """numpy / pandas scalars -> python, NaN / inf -> None, recursively."""
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, np.ndarray):
        return [jsonable(v) for v in x.tolist()]
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        x = float(x)
        return None if (math.isnan(x) or math.isinf(x)) else x
    if isinstance(x, (pd.Timestamp, datetime, date)):
        return x.strftime("%Y-%m-%d")
    return x


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj, ascii_only=True):
    """Atomic-ish write (temp file + replace); ASCII by default."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(jsonable(obj), fh, indent=2, ensure_ascii=ascii_only)
        fh.write("\n")
    os.replace(tmp, path)


# ============================================================ config checks
def is_iso_date(s):
    if not isinstance(s, str) or not _DATE_RE.match(s):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def validate_config(cfg):
    """Strict check of config/research_monthly.json. Returns cfg or raises."""
    errs = []

    def need(path, cond, msg):
        if not cond:
            errs.append("%s: %s" % (path, msg))

    need("freeze_date", is_iso_date(cfg.get("freeze_date")), "must be YYYY-MM-DD")
    pb = cfg.get("pinned_baseline") or {}
    for w in ("REC", "OLD"):
        e = pb.get(w) or {}
        need("pinned_baseline.%s" % w,
             all(isinstance(e.get(k), (int, float)) for k in ("n", "win", "mean")),
             "needs numeric n / win / mean")
    d = cfg.get("drift") or {}
    need("drift.min_new_trades", isinstance(d.get("min_new_trades"), int)
         and d["min_new_trades"] >= 1, "must be an int >= 1")
    need("drift.boot_iters", isinstance(d.get("boot_iters"), int)
         and d["boot_iters"] >= 100, "must be an int >= 100")
    need("drift.seed", isinstance(d.get("seed"), int), "must be an int")
    need("drift.alert_mean_below", isinstance(d.get("alert_mean_below"), (int, float)),
         "must be a number")
    need("drift.boot_upper_pct", isinstance(d.get("boot_upper_pct"), (int, float))
         and 50 < d["boot_upper_pct"] < 100, "must be in (50, 100)")
    c = cfg.get("candidates") or {}
    need("candidates.min_post_trades", isinstance(c.get("min_post_trades"), int)
         and c["min_post_trades"] >= 1, "must be an int >= 1")
    need("auto_adopt", "auto_adopt" not in cfg or isinstance(cfg["auto_adopt"], bool),
         "must be true or false (absent = false)")
    url = cfg.get("live_record_url")
    need("live_record_url", url is None or (isinstance(url, str) and url.startswith("https://")),
         "must be an https:// URL (or absent)")
    r = cfg.get("refresh") or {}
    for k in ("min_session_ratio", "backup_free_factor", "basis_tolerance"):
        need("refresh.%s" % k, isinstance(r.get(k), (int, float)) and r[k] > 0,
             "must be a positive number")
    if errs:
        raise ConfigError("research_monthly.json invalid: " + "; ".join(errs))
    return cfg


def is_auto_adopt(cfg):
    """True only when config auto_adopt is literally true (absent = false)."""
    return (cfg or {}).get("auto_adopt") is True


def display_path(path, root=ROOT):
    """What a report may print for a file: the path relative to the repo
    root (forward slashes) when it is inside it, else only the file name.
    Never an absolute local path (the repo is public)."""
    if not path:
        return "-"
    ap = os.path.abspath(str(path))
    ar = os.path.abspath(str(root))
    try:
        inside = os.path.commonpath([os.path.normcase(ap), os.path.normcase(ar)]) == os.path.normcase(ar)
    except ValueError:                      # different drives
        inside = False
    if inside and os.path.normcase(ap) != os.path.normcase(ar):
        return os.path.relpath(ap, ar).replace("\\", "/")
    return os.path.basename(ap.rstrip("\\/")) or "-"


def safe_rel(text):
    """Render-time guard: forward slashes, and an absolute path (drive letter
    or leading slash) collapses to its file name."""
    s = str(text).replace("\\", "/")
    if re.match(r"^[A-Za-z]:|^/", s):
        s = s.rstrip("/").rsplit("/", 1)[-1]
    return s


def scrub(text):
    """Free text (an exception message) for the report: any absolute Windows
    path inside it collapses to its file name."""
    return re.sub(r"[A-Za-z]:[\\/][^\s;)'\"]*",
                  lambda m: m.group(0).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1],
                  str(text))


def parse_live_record(doc, data_end, source):
    """meta.live_record of a scan_result.json document -> the dict the report
    prints, or None when the document carries no live record."""
    if not isinstance(doc, dict):
        return None
    lr = (doc.get("meta") or {}).get("live_record") or {}
    tr = lr.get("tradable") or {}
    if not lr:
        return None
    through = lr.get("through")
    stale = bool(through and data_end and through < (
        datetime.strptime(data_end, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d"))
    return dict(since=lr.get("since"), through=through, closed=tr.get("closed"),
                open=tr.get("open"), win_pct=tr.get("win_pct"),
                mean_pct=tr.get("mean_pct"), sum_pct=tr.get("sum_pct"),
                source=source, stale=stale)


def load_live_record(url, local_path, data_end, fetch, save_to=None, root=ROOT):
    """Live record, cloud copy first.
    url:        published scan_result.json (None = local file only);
    fetch:      callable(url) -> bytes (injected; tests never hit the network);
    save_to:    where to keep the downloaded copy (inside the run cache dir).
    Falls back to local_path when the download or parse fails; the dict then
    carries fallback=<code> (download_failed | parse_failed | offline) so the
    report says so. Returns None when there is no usable record at all."""
    why = None
    if url and fetch is not None:
        try:
            raw = fetch(url)
            doc = json.loads(raw.decode("utf-8"))
            lr = parse_live_record(doc, data_end, url)
            if lr is None:
                why = "parse_failed"
            else:
                if save_to:
                    try:
                        os.makedirs(os.path.dirname(save_to), exist_ok=True)
                        with open(save_to, "wb") as fh:
                            fh.write(raw)
                    except OSError:
                        pass                # keeping a copy is a convenience
                return lr
        except (ValueError, UnicodeDecodeError):
            why = "parse_failed"
        except Exception:                   # urllib / socket / timeout
            why = "download_failed"
    elif url:
        why = "offline"
    if local_path and os.path.exists(local_path):
        try:
            lr = parse_live_record(read_json(local_path), data_end,
                                   display_path(local_path, root))
        except ValueError:
            lr = None
        if lr is not None and why:
            lr["fallback"] = why
        return lr
    return None


def validate_candidates(doc, today, root=ROOT):
    """Strict validation of config/research_candidates.json.
    today: 'YYYY-MM-DD' (the run date). Returns the list of entries or raises
    ConfigError listing EVERY problem found."""
    errs = []
    if not isinstance(doc, dict) or not isinstance(doc.get("candidates"), list):
        raise ConfigError("research_candidates.json: needs a top-level "
                          "'candidates' list")
    seen = set()
    for i, e in enumerate(doc["candidates"]):
        tag = "candidates[%d]" % i
        if not isinstance(e, dict):
            errs.append("%s: must be an object" % tag)
            continue
        cid = e.get("id")
        if not isinstance(cid, str) or not _ID_RE.match(cid):
            errs.append("%s: id must match [a-z0-9][a-z0-9_-]*" % tag)
        else:
            tag = "candidate %s" % cid
            if cid in seen:
                errs.append("%s: duplicate id" % tag)
            seen.add(cid)
        reg = e.get("registered")
        if not is_iso_date(reg):
            errs.append("%s: registered must be YYYY-MM-DD" % tag)
        elif reg > today:
            errs.append("%s: registered date %s is in the future (today %s)"
                        % (tag, reg, today))
        if not isinstance(e.get("hypothesis"), str) or not e["hypothesis"].strip():
            errs.append("%s: hypothesis (one line) is required" % tag)
        elif "\n" in e["hypothesis"]:
            errs.append("%s: hypothesis must be ONE line" % tag)
        mod = e.get("module")
        if not isinstance(mod, str) or not mod.endswith(".py"):
            errs.append("%s: module must be a .py path" % tag)
        else:
            norm = mod.replace("\\", "/")
            if not norm.startswith(_CAND_DIR) or ".." in norm.split("/"):
                errs.append("%s: module must live under %s" % (tag, _CAND_DIR))
            elif not os.path.isfile(os.path.join(root, norm)):
                errs.append("%s: module file %s does not exist" % (tag, mod))
        if not isinstance(e.get("function"), str) or not e["function"].isidentifier():
            errs.append("%s: function must be a python identifier" % tag)
        if e.get("expected_direction") not in DIRECTIONS:
            errs.append("%s: expected_direction must be one of %s"
                        % (tag, "/".join(DIRECTIONS)))
        if e.get("status") not in STATUSES:
            errs.append("%s: unknown status %r (allowed: %s)"
                        % (tag, e.get("status"), ", ".join(STATUSES)))
        if not isinstance(e.get("source"), str) or not e["source"].strip():
            errs.append("%s: source (the BACKTEST_LOG section) is required" % tag)
        if "enabled" in e and not isinstance(e["enabled"], bool):
            errs.append("%s: enabled must be true/false" % tag)
        if e.get("status") in ADOPTED_STATUSES:
            if "adopted_date" in e and not is_iso_date(e["adopted_date"]):
                errs.append("%s: adopted_date must be YYYY-MM-DD" % tag)
            if "adopted_commit" in e and not (isinstance(e["adopted_commit"], str)
                                              and _SHA_RE.match(e["adopted_commit"])):
                errs.append("%s: adopted_commit must be 7-40 hex characters" % tag)
    if errs:
        raise ConfigError("research_candidates.json invalid: " + "; ".join(errs))
    return doc["candidates"]


# ============================================================ trade windows
def window_of(sig, recent_from, freeze):
    """OLD: before recent_from; REC: recent_from .. freeze (inclusive);
    NEW: after the freeze. A partition: every signal day is in exactly one."""
    if sig < recent_from:
        return "OLD"
    if sig <= freeze:
        return "REC"
    return "NEW"


def add_windows(df, recent_from, freeze):
    out = df.copy()
    out["window"] = [window_of(s, recent_from, freeze) for s in out["sig"]]
    return out


def is_provisional(n_bars, why, exit_bar, cap):
    """True when the replay of this trade was cut off by the END OF DATA.

    The shipped rule never reads past bar `cap` (the ride cap, 20). A trade
    with fewer than `cap` forward bars whose replay had to close with the
    TIME exit on its last available bar did not get to run its life: with
    more bars the ride rule might have kept it. Every other trade is final:
    a stop / lock / tp / late fill, or a time exit before the last bar, does
    not depend on bars that do not exist yet; and with >= cap bars the engine
    never needed more."""
    if n_bars >= cap:
        return False
    return why == "time" and exit_bar >= n_bars - 1


def window_stats(rets):
    r = np.asarray(list(rets), float)
    if not len(r):
        return dict(n=0, win=None, mean=None, sum=0.0)
    return dict(n=int(len(r)), win=float(100.0 * (r > 0).mean()),
                mean=float(r.mean()), sum=float(r.sum()))


def boot_percentile(rets, sigs, what, q, iters, seed):
    """q-th percentile of win% (what='win') or mean (what='mean') under a
    by-signal-day bootstrap (trades on one day count as one draw), the
    harness's convention. NaN when there are no trades."""
    r = np.asarray(list(rets), float)
    s = np.asarray(list(sigs))
    if not len(r):
        return float("nan")
    keys = np.unique(s)
    groups = [r[s == k] for k in keys]
    rng = np.random.default_rng(seed)
    vals = np.empty(iters)
    for i in range(iters):
        pick = rng.integers(0, len(groups), len(groups))
        x = np.concatenate([groups[j] for j in pick])
        vals[i] = 100.0 * (x > 0).mean() if what == "win" else x.mean()
    return float(np.percentile(vals, q))


def drift_verdict(new_rets, new_sigs, frozen_win, drift_cfg):
    """The pre-registered drift read of the NEW window.

    verdict:
      no_new_trades     zero completed NEW trades -> no judgment
      sample_too_small  fewer than drift_cfg['min_new_trades'] -> no judgment
      alert             n >= min AND (win bootstrap upper bound < frozen win%
                        OR mean < alert_mean_below)
      ok                n >= min and neither alert fired. NOT a proof the edge
                        is intact, only that nothing crossed a line.
    Returns dict(verdict, n, min_new_trades, win, mean, win_upper, reasons).
    """
    n = len(list(new_rets))
    st = window_stats(new_rets)
    out = dict(verdict="ok", n=n, min_new_trades=drift_cfg["min_new_trades"],
               win=st["win"], mean=st["mean"], win_upper=None,
               frozen_win=frozen_win, reasons=[])
    if n == 0:
        out["verdict"] = "no_new_trades"
        return out
    if n < drift_cfg["min_new_trades"]:
        out["verdict"] = "sample_too_small"
        return out
    upper = boot_percentile(new_rets, new_sigs, "win",
                            drift_cfg["boot_upper_pct"], drift_cfg["boot_iters"],
                            drift_cfg["seed"])
    out["win_upper"] = upper
    if upper < frozen_win:
        out["reasons"].append("win_upper_below_frozen")
    if st["mean"] < drift_cfg["alert_mean_below"]:
        out["reasons"].append("mean_below_threshold")
    if out["reasons"]:
        out["verdict"] = "alert"
    return out


def gate_context(dates, closes, freeze):
    """Why there may be no NEW trades: how often was the market gate (TAIEX
    above its own 20- and 60-session mean, the shipped risk_on test) shut
    after the freeze? dates/closes: the research TAIEX series, ascending."""
    c = pd.Series(pd.to_numeric(pd.Series(list(closes)), errors="coerce").to_numpy(),
                  index=list(dates))
    ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
    risk_on = (c > ma20) & (c > ma60)
    after = [d for d in c.index if d > freeze]
    out = dict(sessions=len(after), closed=0, open=0, longest_closed=0,
               first=None, last=None, change_pct=None, max_drawdown_pct=None)
    if not after:
        return out
    flags = [bool(risk_on[d]) for d in after]
    out["open"] = int(sum(flags))
    out["closed"] = len(flags) - out["open"]
    run = best = 0
    for f in flags:
        run = 0 if f else run + 1
        best = max(best, run)
    out["longest_closed"] = best
    out["first"], out["last"] = after[0], after[-1]
    before = [d for d in c.index if d <= freeze]
    base_close = float(c[before[-1]]) if before else float(c[after[0]])
    seg = c[after].reset_index(drop=True)
    path = pd.concat([pd.Series([base_close]), seg], ignore_index=True)
    out["change_pct"] = float(100 * (seg.iloc[-1] / base_close - 1))
    out["max_drawdown_pct"] = float(100 * (path / path.cummax() - 1).min())
    return out


# ================================================================== parity
_ARRAY_KEYS = ("dates", "o", "h", "l", "c")


def _eq(u, v, tol=1e-12):
    if u is None and v is None:
        return True
    if isinstance(u, str) or isinstance(v, str):
        return u == v
    try:
        fu, fv = float(u), float(v)
    except (TypeError, ValueError):
        return u == v
    if fu != fu and fv != fv:
        return True
    return math.isclose(fu, fv, rel_tol=tol, abs_tol=tol)


def compare_trade(old, new, ret_tol=1e-9):
    """Differences between two trade records of the same (sig, sid).
    Record = dict(feat={name: number}, bars={dates,o,h,l,c}, res={exit, why,
    ret, ret_slip, bars}). Bars are compared over the SHARED PREFIX: the new
    universe may know more forward bars than the old one did. Returns a list
    of 'field: old -> new' strings (empty = identical)."""
    diffs = []
    keys = set(old["feat"]) | set(new["feat"])
    for k in sorted(keys):
        if k not in old["feat"] or k not in new["feat"]:
            diffs.append("%s: present in only one side" % k)
        elif not _eq(old["feat"][k], new["feat"][k]):
            diffs.append("%s: %r -> %r" % (k, old["feat"][k], new["feat"][k]))
    nb = min(len(old["bars"]["dates"]), len(new["bars"]["dates"]))
    if list(old["bars"]["dates"][:nb]) != list(new["bars"]["dates"][:nb]):
        diffs.append("bar dates differ")
    for k in ("o", "h", "l", "c"):
        a = np.asarray(old["bars"][k][:nb], float)
        b = np.asarray(new["bars"][k][:nb], float)
        if not np.array_equal(a, b, equal_nan=True):
            diffs.append("bar %s differs (first at bar %d)"
                         % (k, int(np.argmax(~((a == b) | (np.isnan(a) & np.isnan(b)))))))
    for k in ("exit", "why", "bars"):
        if old["res"][k] != new["res"][k]:
            diffs.append("%s: %r -> %r" % (k, old["res"][k], new["res"][k]))
    for k in ("ret", "ret_slip"):
        if not _eq(old["res"][k], new["res"][k], ret_tol):
            diffs.append("%s: %.9f -> %.9f" % (k, old["res"][k], new["res"][k]))
    return diffs


def parity_compare(old_recs, new_recs, cutoff_sig, max_listed=50):
    """Frozen-window reproduction.

    old_recs / new_recs: {(sig, sid): record} (see compare_trade); the OLD
    side is the pinned cache, restricted by the caller to trades whose whole
    life was complete in the old data. new_recs is the rebuilt universe.
    cutoff_sig: the last signal day for which the old data held >= the
    universe's minimum forward bars -- every new trade up to it MUST exist in
    old (extra = alarm); newer signal days are `newly_eligible`, not an alarm.
    Returns dict(ok, n_old, n_identical, missing, extra, differing,
    newly_eligible). Each list entry is a printable string."""
    missing, differing, identical = [], [], 0
    for key in sorted(old_recs):
        if key not in new_recs:
            missing.append("%s %s" % key)
            continue
        d = compare_trade(old_recs[key], new_recs[key])
        if d:
            differing.append("%s %s: %s" % (key[0], key[1], "; ".join(d[:4])))
        else:
            identical += 1
    extra = ["%s %s" % k for k in sorted(new_recs)
             if k not in old_recs and k[0] <= cutoff_sig]
    newly = ["%s %s" % k for k in sorted(new_recs)
             if k not in old_recs and k[0] > cutoff_sig]
    ok = not (missing or extra or differing)
    return dict(ok=ok, n_old=len(old_recs), n_identical=identical,
                missing=missing[:max_listed], n_missing=len(missing),
                extra=extra[:max_listed], n_extra=len(extra),
                differing=differing[:max_listed], n_differing=len(differing),
                newly_eligible=newly[:max_listed], n_newly_eligible=len(newly))


def headline_matches(stats_by_window, pinned, places=2):
    """Pinned REC / OLD headline (n, win, mean rounded to `places`) vs the
    measured stats. Returns (ok, list of mismatch strings)."""
    bad = []
    for w in ("REC", "OLD"):
        got, want = stats_by_window[w], pinned[w]
        if got["n"] != want["n"]:
            bad.append("%s n %s != %s" % (w, got["n"], want["n"]))
        for k in ("win", "mean"):
            if got[k] is None or round(got[k], places) != round(want[k], places):
                bad.append("%s %s %s != %s" % (w, k, None if got[k] is None
                                               else round(got[k], places), want[k]))
    return (not bad), bad


# ============================================================== candidates
def post_window_view(df, keep, registered):
    """Trades with signal day AFTER the registration date: baseline vs kept.
    df: base frame (sig, ret); keep: bool mask aligned to df."""
    keep = np.asarray(keep, bool)
    sel = np.asarray([s > registered for s in df["sig"]], bool)
    r = df["ret"].to_numpy(float)
    base = window_stats(r[sel])
    kept = window_stats(r[sel & keep])
    return dict(base=base, kept=kept)


def direction_agrees(view, expected):
    """Kept subset vs baseline in the post-registration window. 'up': kept
    mean > base mean AND kept win >= base win. 'down': the mirror."""
    b, k = view["base"], view["kept"]
    if not b["n"] or not k["n"]:
        return False
    if expected == "up":
        return k["mean"] > b["mean"] and k["win"] >= b["win"]
    return k["mean"] < b["mean"] and k["win"] <= b["win"]


def decide_status(entry, gates_pass, view, min_post):
    """Status logic. Only a `watching` candidate is ever moved, and only to
    `awaiting_owner` (internal name for "every go-live condition is met", also
    under auto_adopt); adopted_auto / adopted_by_owner are NEVER produced here
    -- only `adopt_candidate` (the `adopt` subcommand) writes them.
    awaiting_owner needs ALL of:
      1. every harness gate passes on the full data,
      2. the post-registration window holds >= min_post BASELINE trades,
      3. that window agrees in direction with the registered hypothesis.
    Returns (status, reason_code, post_n)."""
    cur = entry["status"]
    post_n = view["base"]["n"]
    if cur != "watching":
        return cur, "not_watching", post_n
    if not gates_pass:
        return "watching", "gates_failed", post_n
    if post_n < min_post:
        return "watching", "post_sample_small", post_n
    if not direction_agrees(view, entry["expected_direction"]):
        return "watching", "post_direction_disagrees", post_n
    return "awaiting_owner", "all_conditions_met", post_n


# ================================================================ adoption
def adopted_entries(entries):
    """Queue entries that are already part of the live rule."""
    return [e for e in entries if e.get("status") in ADOPTED_STATUSES]


def combine_masks(masks, n):
    """AND of equally long boolean masks over n trades (no masks -> keep all).
    The adopted filters are per-trade tests, so their order does not matter."""
    out = np.ones(n, bool)
    for m in masks:
        m = np.asarray(m, bool)
        if len(m) != n:
            raise ConfigError("filter mask length %d != %d trades" % (len(m), n))
        out &= m
    return out


def adopt_candidate(doc, cid, by, commit, date, today, auto_adopt,
                    strategy_version=None):
    """Record that candidate `cid` is now part of the live rule.

    doc: the parsed candidate queue (modified in place ONLY on success);
    by: 'auto' (monthly session, needs auto_adopt) or 'owner'.
    Refuses (AdoptRefused, nothing changed) unless the entry's CURRENT status
    in the queue is `awaiting_owner`. Returns the adoption record that goes
    into history.json."""
    if by not in ADOPT_BY:
        raise AdoptRefused("--by must be auto or owner, not %r" % (by,))
    if by == "auto" and not auto_adopt:
        raise AdoptRefused("auto_adopt is false in the config: --by auto is not allowed "
                           "(use --by owner, or set auto_adopt to true)")
    if not isinstance(commit, str) or not _SHA_RE.match(commit):
        raise AdoptRefused("--commit must be 7-40 hex characters (a git sha)")
    if not is_iso_date(date):
        raise AdoptRefused("--date must be YYYY-MM-DD")
    if date > today:
        raise AdoptRefused("--date %s is in the future (today %s)" % (date, today))
    if strategy_version is not None and not str(strategy_version).strip():
        raise AdoptRefused("--strategy-version must not be empty when given")
    hits = [e for e in doc.get("candidates", []) if e.get("id") == cid]
    if not hits:
        raise AdoptRefused("no candidate with id %r in the queue" % (cid,))
    e = hits[0]
    if e.get("status") != "awaiting_owner":
        raise AdoptRefused("candidate %s has status %r; only awaiting_owner (every "
                           "go-live condition met, recorded by the monthly run) can be "
                           "adopted" % (cid, e.get("status")))
    e["status"] = ADOPT_BY[by]
    e["adopted_date"] = date
    e["adopted_commit"] = commit.lower()
    if strategy_version is not None:
        e["strategy_version"] = str(strategy_version).strip()
    rec = dict(kind="adoption", month=date[:7], date=date, candidate=cid,
               commit=commit.lower(), by=by)
    if strategy_version is not None:
        rec["strategy_version"] = str(strategy_version).strip()
    return rec


def auto_adopt_guard(history, month):
    """Cheap checks of the guard rails for an AUTOMATIC adoption in `month`
    (YYYY-MM); returns a list of refusal reasons (empty = allowed):
    the month must have a recorded monthly run that did not end in the
    parity / data alarm (exit 2), and no other automatic adoption may already
    be recorded for that month (at most one per run)."""
    runs = [h for h in history if h.get("kind") != "adoption" and h.get("month") == month]
    why = []
    if not runs:
        why.append("no monthly run is recorded for %s in history.json (run "
                   "`research_monthly.py all` first)" % month)
    elif runs[-1].get("exit_code") == EXIT_DATA_ALARM or runs[-1].get("parity_ok") is False:
        why.append("the %s run ended with the parity / data alarm (exit 2)" % month)
    prior = [h for h in history if h.get("kind") == "adoption" and h.get("by") == "auto"
             and h.get("month") == month]
    if prior:
        why.append("an automatic adoption (%s) is already recorded for %s: at most one "
                   "per monthly run" % (prior[-1].get("candidate"), month))
    return why


def read_history(path):
    if not os.path.exists(path):
        return []
    try:
        hist = read_json(path)
    except ValueError:
        return []
    return hist if isinstance(hist, list) else []


def append_adoption(path, record):
    """Add an adoption record to history.json (same candidate + commit
    replaces itself, so a retry does not duplicate). Monthly run records are
    untouched; adoption records are never removed by a monthly report."""
    hist = [h for h in read_history(path)
            if not (h.get("kind") == "adoption" and h.get("candidate") == record["candidate"]
                    and h.get("commit") == record["commit"])]
    hist.append(record)
    hist.sort(key=_hist_key)
    write_json(path, hist)
    return hist


def _hist_key(h):
    return (h.get("month") or "", 1 if h.get("kind") == "adoption" else 0,
            h.get("date") or "")


# ================================================================= refresh
def latest_completed_session(now, eod_hour=15):
    """Most recent weekday whose session should be complete at `now`
    (a datetime): before eod_hour the current day does not count; weekends
    roll back to Friday. Holidays self-correct (a fetch finds nothing)."""
    d = now.date()
    if now.hour < eod_hour:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


_PRICE_COLS = ("open", "high", "low", "close")


def align_new_rows(old_tail, new_df, last_date, tol=0.003, vol_tol=0.02,
                   max_overlap=30):
    """Append-only top-up with basis alignment.

    yfinance (auto_adjust) re-bases a stock's WHOLE history when a dividend
    or split happens after the stored bars were fetched, so overwriting the
    overlap would leave a price seam inside the stored series, and leaving it
    alone would put the new bars on a different basis. This keeps every
    stored bar untouched and brings only the NEW bars onto the stored basis:
    ratio = median(new / stored) over the overlapping sessions, new bars are
    divided by it (price ratio; volume gets its own ratio for splits).

    old_tail: stored rows (date, open, high, low, close, volume_share) of one
    stock, ascending. new_df: freshly fetched frame, same columns (+stock_id).
    last_date: the stock's last stored date. Returns (rows, info); rows is
    empty when the new bars cannot be aligned (info['status'] says why).
    """
    info = dict(status="ok", price_ratio=1.0, volume_ratio=1.0, overlap=0,
                spread=0.0, new_rows=0)
    fresh = new_df[new_df["date"] > last_date].copy()
    if fresh.empty:
        info["status"] = "nothing_new"
        return fresh, info
    if old_tail is None or len(old_tail) == 0:
        info["status"] = "new_stock"
        info["new_rows"] = len(fresh)
        return fresh, info
    m = old_tail.merge(new_df, on="date", suffixes=("_o", "_n")).tail(max_overlap)
    pm = m[(m["close_o"] > 0) & (m["close_n"] > 0)]
    info["overlap"] = len(pm)
    if len(pm) == 0:
        info["status"] = "no_overlap"
        return fresh.iloc[0:0], info
    ratios = (pm["close_n"] / pm["close_o"]).to_numpy(float)
    r = float(np.median(ratios))
    info["spread"] = float((ratios.max() - ratios.min()) / r) if r else 0.0
    if abs(r - 1.0) <= tol:
        r = 1.0
    vm = m[(m["volume_share_o"] > 0) & (m["volume_share_n"] > 0)]
    v = float(np.median((vm["volume_share_n"] / vm["volume_share_o"]).to_numpy(float))) \
        if len(vm) else 1.0
    if abs(v - 1.0) <= vol_tol:
        v = 1.0
    if r != 1.0 or v != 1.0:
        info["status"] = "rebased"
        for c in _PRICE_COLS:
            fresh[c] = fresh[c].astype(float) / r
        fresh["volume_share"] = (fresh["volume_share"].astype(float) / v).round()
    info["price_ratio"], info["volume_ratio"] = r, v
    info["new_rows"] = len(fresh)
    return fresh, info


def new_stock_rows(df, old_end, target):
    """Rows of a stock that was NOT in the research DB at the freeze. Only
    bars AFTER the old end are taken: a full 1500-day backfill would drop
    never-stored stocks into the ranking pool of old signal days and shift
    ranks inside the frozen window (seen 2026-12-07: two ranks and one extra
    trade changed). New stocks therefore enter the research data from the
    freeze on."""
    return df[(df["date"] > old_end) & (df["date"] <= target)]


def frozen_fingerprint(db_path, upto):
    """Aggregates over every stored bar dated <= upto: equal fingerprints
    (rows, per-column sums) of the live research DB and its pre-refresh
    backup show the frozen part was not touched."""
    con = sqlite3.connect("file:%s?mode=ro" % db_path.replace("\\", "/"), uri=True)
    try:
        return tuple(con.execute(
            "SELECT COUNT(*), SUM(open), SUM(high), SUM(low), SUM(close), "
            "SUM(volume_share), COUNT(DISTINCT stock_id) FROM data "
            "WHERE SUBSTR(date,1,10) <= ?", (upto,)).fetchone())
    finally:
        con.close()


def check_sessions(counts, taiex_dates, old_end, ref, min_ratio):
    """Are the sessions after `old_end` real, and is there a hole?

    counts: {date: number of stocks with Volume_Lot > 0}; taiex_dates: set of
    index session dates (the independent calendar); ref: typical count before
    the gap (median of the last sessions up to old_end).
    Per date after old_end:
      ok          in the index calendar and count >= min_ratio * ref
      partial     in the calendar but too few stocks (trailing = data still
                  arriving; interior = a HOLE)
      missing     in the calendar, no stock rows at all
      phantom     rows exist but the index has no such session (a placeholder
                  bar on a closed day): to be deleted
      unconfirmed rows ok but newer than the index series (kept, reported)
    Returns dict(sessions=[...], interior_bad, trailing_bad, phantom,
    unconfirmed, ok, last_ok)."""
    tx = set(taiex_dates)
    tmax = max(tx) if tx else None
    dates = sorted({d for d in counts if d > old_end} | {d for d in tx if d > old_end})
    sess = []
    for d in dates:
        n = int(counts.get(d, 0))
        ratio = n / ref if ref else 0.0
        if tx and d not in tx and d <= tmax:
            st = "phantom"
        elif tx and d > tmax:
            st = "unconfirmed" if ratio >= min_ratio else "partial"
        elif n == 0:
            st = "missing"
        elif ratio < min_ratio:
            st = "partial"
        else:
            st = "ok"
        sess.append(dict(date=d, n=n, ratio=round(ratio, 3), status=st))
    good = [s["date"] for s in sess if s["status"] in ("ok", "unconfirmed")]
    last_ok = max(good) if good else None
    bad = [s for s in sess if s["status"] in ("partial", "missing")]
    interior = [s["date"] for s in bad if last_ok is not None and s["date"] < last_ok]
    trailing = [s["date"] for s in bad if last_ok is None or s["date"] > last_ok]
    return dict(sessions=sess, interior_bad=interior, trailing_bad=trailing,
                phantom=[s["date"] for s in sess if s["status"] == "phantom"],
                unconfirmed=[s["date"] for s in sess if s["status"] == "unconfirmed"],
                ok=not interior, last_ok=last_ok)


def check_inst_days(rows_by_date, failed, sessions, min_ratio, ref):
    """Institutional-flow table: every price session after the old end must
    have a fetched day with a plausible row count. rows_by_date: {date: rows
    fetched (>=0)}; failed: dates recorded as rows = -1; ref: typical rows."""
    problems = []
    for d in sessions:
        if d in failed:
            problems.append("%s fetch failed" % d)
        elif d not in rows_by_date:
            problems.append("%s not fetched" % d)
        elif ref and rows_by_date[d] < min_ratio * ref:
            problems.append("%s only %d rows (typical %d)" % (d, rows_by_date[d], ref))
    return dict(ok=not problems, problems=problems)


def free_bytes(path):
    p = path if os.path.exists(path) else os.path.dirname(os.path.abspath(path))
    return shutil.disk_usage(p).free


def backup_sqlite(src, dst):
    """Consistent copy of one SQLite file (works with WAL; never writes src)."""
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    s = sqlite3.connect("file:%s?mode=ro" % src.replace("\\", "/"), uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def make_backup(files, dest_dir, free_factor):
    """Back `files` up into dest_dir ONCE: skip when dest_dir exists. Checks
    free space first (needs free_factor x the total size). SQLite files are
    copied with the backup API, others with copy2. Returns dict(status,
    dest, bytes)."""
    if os.path.isdir(dest_dir):
        return dict(status="exists", dest=dest_dir, bytes=0)
    need = sum(os.path.getsize(f) for f in files if os.path.exists(f))
    avail = free_bytes(os.path.dirname(os.path.abspath(dest_dir)))
    if avail < free_factor * need:
        raise OSError("not enough free disk for the backup: need %.0f MB x %.1f, "
                      "free %.0f MB" % (need / 1e6, free_factor, avail / 1e6))
    tmp = dest_dir + ".partial"
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    for f in files:
        if not os.path.exists(f):
            continue
        target = os.path.join(tmp, os.path.basename(f))
        if f.endswith(".db"):
            backup_sqlite(f, target)
        else:
            shutil.copy2(f, target)
    os.replace(tmp, dest_dir)
    return dict(status="made", dest=dest_dir, bytes=need)


# ================================================================== report
def month_of(date_str):
    return date_str[:7]


def _fmt(x, nd=2, signed=False):
    if x is None:
        return "-"
    return ("%+." + str(nd) + "f") % x if signed else ("%." + str(nd) + "f") % x


def exit_code(state):
    """0 ok; 2 parity / data alarm; 3 drift alert or a candidate awaiting the
    owner; (1, tool error, is decided by the caller that caught the exception)."""
    ref, par = state.get("refresh") or {}, state.get("parity") or {}
    if par.get("status") == "failed" or ref.get("status") in ("hole", "failed"):
        return EXIT_DATA_ALARM
    bl = state.get("baseline") or {}
    drift = (bl.get("drift") or {}).get("verdict")
    cands = (state.get("candidates") or {}).get("items") or []
    if drift == "alert" or any(c.get("status") == "awaiting_owner" for c in cands):
        return EXIT_OWNER_ATTENTION
    return EXIT_OK


def final_exit_code(state):
    """exit_code() plus tool errors: a data alarm (2) outranks an error (1),
    an error outranks 'owner should read' (3)."""
    code = exit_code(state)
    if code == EXIT_DATA_ALARM:
        return code
    if state.get("errors"):
        return EXIT_ERROR
    return code


def needs_text_keys(text, keys):
    missing = [k for k in keys if k not in text]
    if missing:
        raise ConfigError("research_report_text.json lacks keys: " + ", ".join(missing))


def _row(cells):
    return "| " + " | ".join(str(c) for c in cells) + " |"


def render_report(state, text):
    """The monthly report in plain Traditional Chinese. Every sentence and
    label is looked up in `text` (config/research_report_text.json) -- this
    function only chooses and fills them. Conclusion first."""
    T = text
    L = []
    ref = state.get("refresh") or {}
    par = state.get("parity") or {}
    bl = state.get("baseline") or {}
    cd = state.get("candidates") or {}
    drift = bl.get("drift") or {}
    gate = bl.get("gate") or {}
    fm = dict(month=state["month"], run_date=state["run_date"],
              data_end=state.get("data_end") or "-",
              freeze=state["freeze_date"])

    auto = bool(state.get("auto_adopt"))
    sfx = "_auto" if auto else ""
    L.append(T["title"].format(**fm))
    L.append("")
    L.append(T["subtitle" + sfx].format(**fm))
    L.append("")

    # ---------------------------------------------------------- conclusion
    L.append(T["h_conclusion"])
    L.append("")
    # 1. data health
    if par.get("status") == "failed":
        L.append("- " + T["concl_data_parity_failed"].format(
            n=par.get("n_differing", 0) + par.get("n_missing", 0) + par.get("n_extra", 0)))
    elif ref.get("status") in ("hole", "failed"):
        L.append("- " + T["concl_data_refresh_bad"].format(
            why=ref.get("why", "-")))
    elif ref.get("status") == "skipped":
        L.append("- " + T["concl_data_refresh_skipped"].format(**fm)
                 + (T["concl_data_skipped_ok"].format(n=par.get("n_identical", 0))
                    if par.get("status") == "ok" else ""))
    elif par.get("status") == "ok":
        L.append("- " + T["concl_data_ok"].format(
            n=par.get("n_identical", 0), data_end=fm["data_end"]))
    else:
        L.append("- " + T["concl_data_unknown"])
    # 2. rule
    v = drift.get("verdict")
    n_new = drift.get("n", 0)
    if par.get("status") == "failed":
        L.append("- " + T["concl_rule_blocked"])
    elif v == "no_new_trades" and not gate.get("sessions"):
        L.append("- " + T["concl_rule_no_sessions"].format(freeze=fm["freeze"]))
    elif v == "no_new_trades":
        L.append("- " + T["concl_rule_no_new"].format(
            freeze=fm["freeze"], sessions=gate.get("sessions", 0),
            closed=gate.get("closed", 0), longest=gate.get("longest_closed", 0),
            drawdown=_fmt(gate.get("max_drawdown_pct"), 1),
            prov=bl.get("provisional_new", 0)))
    elif v == "sample_too_small":
        L.append("- " + T["concl_rule_small"].format(
            n=n_new, min=drift.get("min_new_trades")))
    elif v == "alert":
        L.append("- " + T["concl_rule_alert"].format(
            n=n_new, win=_fmt(drift.get("win")), mean=_fmt(drift.get("mean"), 2, True),
            reasons=T["list_sep"].join(T["reason_" + r] for r in drift.get("reasons", []))))
    elif v == "ok":
        L.append("- " + T["concl_rule_ok"].format(
            n=n_new, win=_fmt(drift.get("win")), mean=_fmt(drift.get("mean"), 2, True)))
    else:
        L.append("- " + T["concl_rule_unknown"])
    for w in state.get("warnings") or []:
        L.append("- " + T["concl_warning"].format(what=scrub(w)))
    # 3. owner action
    aw = [c for c in (cd.get("items") or []) if c.get("status") == "awaiting_owner"]
    if aw:
        L.append("- " + T["concl_owner_waiting" + sfx].format(
            ids=T["list_sep"].join(c["id"] for c in aw)))
    else:
        L.append("- " + T["concl_owner_none" + sfx])
    done = [c for c in (cd.get("items") or []) if c.get("status") in ADOPTED_STATUSES]
    if done:
        L.append("- " + T["concl_adopted"].format(
            items=T["list_sep"].join(_adopted_label(c, T) for c in done)))
    L.append("- " + T["concl_never_adopts" + sfx])
    L.append("")

    # ------------------------------------------------------------- refresh
    L.append(T["h_data"])
    L.append("")
    if ref.get("status") == "skipped":
        L.append(T["data_skipped"].format(data_end=fm["data_end"]))
    elif ref:
        L.append(T["data_summary"].format(
            old_end=ref.get("old_end", "-"), new_end=ref.get("new_end", "-"),
            sessions=len(ref.get("sessions", [])),
            added=ref.get("rows_added", 0), stocks=ref.get("stocks_touched", 0),
            rebased=ref.get("n_rebased", 0), phantom=len(ref.get("phantom", [])),
            behind=ref.get("stocks_behind", 0)))
        if ref.get("frozen_unchanged") is not None:
            L.append("")
            L.append(T["data_frozen_ok" if ref["frozen_unchanged"] else "data_frozen_bad"])
        if ref.get("repaired_prefreeze_rows"):
            L.append("")
            L.append(T["data_repair"].format(n=ref["repaired_prefreeze_rows"],
                                             stocks=ref.get("n_new_stocks", 0)))
        L.append("")
        L.append(_row(T["data_cols"]))
        L.append(_row(["---"] * len(T["data_cols"])))
        for s in ref.get("sessions", []):
            L.append(_row([s["date"], s["n"], _fmt(100 * s["ratio"], 0) + "%",
                           T["session_" + s["status"]]]))
        L.append("")
        for k, label in (("inst_otc", "inst_label_otc"), ("inst_tse", "inst_label_tse")):
            it = ref.get(k)
            if it:
                L.append("- " + T[label].format(
                    end=it.get("end", "-"),
                    status=T["inst_ok"] if it.get("ok") else
                    T["inst_bad"].format(problems="; ".join(it.get("problems", [])[:5]))))
        if ref.get("taiex_end"):
            L.append("- " + T["taiex_line"].format(end=ref["taiex_end"]))
        if ref.get("backup"):
            L.append("- " + T["backup_" + ref["backup"]["status"]].format(
                dest=safe_rel(ref["backup"].get("dest", "-")), mb=ref["backup"].get("mb", 0)))
        rv = ref.get("revenue")
        if rv and rv.get("status") != "skipped":
            L.append("- " + T["revenue_" + rv["status"]].format(
                latest=rv.get("latest_before") or "-", target=rv.get("target") or "-",
                pages=rv.get("fetched", 0), failed=len(rv.get("failed", [])),
                kept=len(rv.get("kept", [])), why=scrub(rv.get("why", "-"))))
            if rv.get("empty"):
                L.append("  - " + T["revenue_empty"].format(pages=len(rv["empty"]),
                                                            target=rv.get("target") or "-"))
    else:
        L.append(T["data_none"])
    L.append("")

    # -------------------------------------------------------------- parity
    L.append(T["h_parity"])
    L.append("")
    if not par or par.get("status") == "skipped":
        L.append(T["parity_skipped"].format(why=(par or {}).get("why", "-")))
    else:
        L.append(T["parity_explain"].format(
            cap=par.get("cap", "-"), cutoff_sig=par.get("cutoff_sig", "-")))
        L.append("")
        L.append(T["parity_result_" + par["status"]].format(
            n_old=par.get("n_old", 0), n_identical=par.get("n_identical", 0),
            n_trunc=par.get("n_truncated", 0)))
        hl = par.get("headline") or {}
        if hl:
            L.append("")
            L.append(_row(T["parity_cols"]))
            L.append(_row(["---"] * len(T["parity_cols"])))
            for w in ("REC", "OLD"):
                h = hl[w]
                L.append(_row([w, h["n"], _fmt(h["win"]), _fmt(h["mean"], 2, True),
                               h["pinned_n"], _fmt(h["pinned_win"]),
                               _fmt(h["pinned_mean"], 2, True)]))
        for key, label in (("differing", "parity_list_differing"),
                           ("missing", "parity_list_missing"),
                           ("extra", "parity_list_extra")):
            if par.get(key):
                L.append("")
                L.append(T[label].format(n=par.get("n_" + key, len(par[key]))))
                for item in par[key][:20]:
                    L.append("  - " + item)
        for item in par.get("truncated_listing", []):
            L.append("  - " + item)
        if par.get("n_newly_eligible"):
            L.append("")
            L.append(T["parity_newly"].format(n=par["n_newly_eligible"]))
    L.append("")

    # ------------------------------------------------------------ baseline
    L.append(T["h_baseline"])
    L.append("")
    if not bl:
        L.append(T["baseline_none"])
    else:
        L.append(T["baseline_explain"].format(
            recent_from=state["recent_from"], freeze=fm["freeze"]))
        L.append("")
        if bl.get("adopted"):
            pre = bl.get("pre_adoption_n") or {}
            L.append(T["baseline_adopted_note"].format(
                ids=T["list_sep"].join(a["id"] for a in bl["adopted"]),
                of=bl["adopted"][0].get("of", "-"), kept=bl["adopted"][0].get("kept", "-"),
                old=pre.get("OLD", "-"), rec=pre.get("REC", "-"), new=pre.get("NEW", "-"),
                frozen=_fmt(drift.get("frozen_win"))))
            L.append("")
        L.append(_row(T["baseline_cols"]))
        L.append(_row(["---"] * len(T["baseline_cols"])))
        for w in ("OLD", "REC", "NEW"):
            s = (bl.get("windows") or {}).get(w) or {}
            L.append(_row([T["window_" + w], s.get("n", 0), _fmt(s.get("win")),
                           _fmt(s.get("mean"), 2, True), _fmt(s.get("slip_win")),
                           _fmt(s.get("slip_mean"), 2, True)]))
        L.append("")
        if bl.get("provisional_total"):
            L.append(T["baseline_provisional"].format(
                n=bl["provisional_total"], new=bl.get("provisional_new", 0)))
            L.append("")
        mon = bl.get("money") or {}
        if mon:
            L.append(T["money_explain"])
            L.append("")
            L.append(_row(T["money_cols"]))
            L.append(_row(["---"] * len(T["money_cols"])))
            for w in ("OLD", "REC", "NEW"):
                for r in mon.get(w) or []:
                    L.append(_row([T["window_" + w], r["slots"],
                                   "%d/%d" % (r["taken"], r["offered"]),
                                   _fmt(r["cagr"], 1), _fmt(r["mdd"], 1)]))
                if w not in mon or not mon[w]:
                    L.append(_row([T["window_" + w], "-", "-", "-", "-"]))
            L.append("")
        L.append("**" + T["h_drift"] + "**")
        L.append("")
        L.append(T["drift_rule"].format(
            minn=drift.get("min_new_trades"), frozen=_fmt(drift.get("frozen_win"))))
        L.append("")
        L.append(T["drift_verdict_" + (v or "no_new_trades")].format(
            n=n_new, win=_fmt(drift.get("win")), mean=_fmt(drift.get("mean"), 2, True),
            upper=_fmt(drift.get("win_upper")), minn=drift.get("min_new_trades")))
        if gate and gate.get("sessions"):
            L.append("")
            L.append(T["gate_line"].format(
                sessions=gate["sessions"], closed=gate["closed"],
                open=gate["open"], longest=gate["longest_closed"],
                change=_fmt(gate.get("change_pct"), 1, True),
                drawdown=_fmt(gate.get("max_drawdown_pct"), 1),
                first=gate.get("first"), last=gate.get("last")))
        if bl.get("newly_complete"):
            L.append("")
            L.append(T["newly_complete"].format(n=len(bl["newly_complete"])))
            for item in bl["newly_complete"][:20]:
                L.append("  - " + item)
        lr = bl.get("live_record")
        L.append("")
        L.append("**" + T["h_live"] + "**")
        L.append("")
        if lr:
            L.append(T["live_line"].format(
                since=lr.get("since"), through=lr.get("through"),
                closed=lr.get("closed"), win=_fmt(lr.get("win_pct")),
                mean=_fmt(lr.get("mean_pct"), 2, True),
                src=safe_rel(lr.get("source", "-"))))
            if lr.get("fallback"):
                L.append("")
                L.append(T["live_fallback"].format(
                    why=T["live_why_" + lr["fallback"]], src=safe_rel(lr.get("source", "-"))))
            if lr.get("stale"):
                L.append("")
                L.append(T["live_stale"].format(through=lr.get("through"),
                                                data_end=fm["data_end"]))
        else:
            L.append(T["live_none"])
    L.append("")

    # ---------------------------------------------------------- candidates
    L.append(T["h_candidates"])
    L.append("")
    items = cd.get("items") or []
    if not items:
        L.append(T["cand_empty"])
    else:
        L.append(T["cand_explain" + sfx].format(minpost=cd.get("min_post_trades")))
        L.append("")
        L.append(_row(T["cand_cols"]))
        L.append(_row(["---"] * len(T["cand_cols"])))
        for c in items:
            stkey = "status_" + c["status"]
            if auto and c["status"] == "awaiting_owner":
                stkey += "_auto"
            L.append(_row([c["id"], T[stkey],
                           c.get("registered", "-"), c.get("post_n", "-"),
                           c.get("gates", "-"), T.get("why_" + str(c.get("reason")),
                                                      str(c.get("reason", "-")))]))
    cov_items = [c for c in items if c.get("coverage")]
    if cov_items:
        L.append("")
        L.append("**" + T["h_coverage"] + "**")
        L.append("")
        L.append(T["coverage_explain"])
        L.append("")
        L.append(_row(T["coverage_cols"]))
        L.append(_row(["---"] * len(T["coverage_cols"])))
        for c in cov_items:
            cv = c["coverage"]
            if cv.get("error"):
                L.append(_row([c["id"], T["coverage_error"].format(why=scrub(cv["error"])),
                               "-", "-", "-"]))
            else:
                L.append(_row([c["id"], cv.get("total", "-"), cv.get("missing", "-"),
                               cv.get("post_n", "-"), cv.get("post_missing", "-")]))
    done_items = [c for c in items if c.get("status") in ADOPTED_STATUSES]
    if done_items:
        L.append("")
        L.append(T["h_adopted"])
        L.append("")
        for c in done_items:
            L.append("- " + T["adopted_line"].format(
                label=_adopted_label(c, T),
                how=T["adopted_by_" + ("auto" if c["status"] == "adopted_auto" else "owner")]))
    L.append("")

    # ------------------------------------------------------------- not done
    L.append(T["h_notdone"])
    L.append("")
    for k in T["notdone_items" + sfx]:
        L.append("- " + k)
    L.append("")
    return "\n".join(L)


def _adopted_label(c, T):
    """'id (date, commit sha[, version])' for an adopted candidate item."""
    out = T["adopted_label"].format(id=c["id"], date=c.get("adopted_date") or "-",
                                    commit=(c.get("adopted_commit") or "-")[:12])
    if c.get("strategy_version"):
        out += T["adopted_label_version"].format(version=c["strategy_version"])
    return out


def update_history(path, record):
    """history.json: replace the monthly run record of the same month, never
    duplicate; keep ascending month order. Adoption records (kind=adoption)
    are kept as they are. Returns the list written."""
    hist = read_history(path)
    hist = [h for h in hist
            if h.get("kind") == "adoption" or h.get("month") != record["month"]]
    hist.append(record)
    hist.sort(key=_hist_key)
    write_json(path, hist)
    return hist


def history_record(state, code):
    """The small machine-readable record kept per month."""
    bl = state.get("baseline") or {}
    cd = state.get("candidates") or {}
    par = state.get("parity") or {}
    ref = state.get("refresh") or {}
    alerts = []
    if (bl.get("drift") or {}).get("verdict") == "alert":
        alerts.extend(bl["drift"].get("reasons", []))
    if par.get("status") == "failed":
        alerts.append("parity_failed")
    if ref.get("status") in ("hole", "failed"):
        alerts.append("refresh_" + ref["status"])
    wins = {}
    for w, s in (bl.get("windows") or {}).items():
        wins[w] = {k: s.get(k) for k in ("n", "win", "mean", "slip_win", "slip_mean")}
    extra = {}
    if bl.get("adopted"):
        extra["adopted_filters"] = [a["id"] for a in bl["adopted"]]
    return dict(
        month=state["month"], run_date=state["run_date"],
        data_end=state.get("data_end"),
        parity_ok={"ok": True, "failed": False}.get(par.get("status")),
        refresh=ref.get("status"),
        windows=wins,
        drift=(bl.get("drift") or {}).get("verdict"),
        alerts=alerts,
        candidates={c["id"]: dict(status=c["status"], post_n=c.get("post_n"),
                                  reason=c.get("reason"),
                                  **({"post_missing": c["coverage"].get("post_missing")}
                                     if c.get("coverage") and "post_missing" in c["coverage"]
                                     else {}))
                    for c in (cd.get("items") or [])},
        exit_code=code, **extra)
