"""
Crash-entry sleeve readout (meta.crash). DISPLAY ONLY. ASCII only.

The owner validated a second, capital-separated strategy on 2026-07-18
(docs/STRATEGY.md section 4, archive/research/sandbox_crash_entry.py): after a
DEEP TAIEX drop, buy a mega-cap basket on the day after the first TAIEX up-day
and hold 40 sessions (60 also reported) with no stop. A phone badge was
proposed then and never built, so in November 2026 all three deep triggers
fired and the tool showed nothing. This module only reports what the TAIEX
series says; it never touches Buy_Ready, enter_ok, the regime or any gate, and
it never raises into the scan (a failure is state "unknown").

Definitions (same as the sandbox):
  triggers  TAIEX close-to-close return  1 day <= -5%, 5 days <= -7%,
            20 days <= -10% (the three DEEP triggers of STRATEGY 4.1)
  episode   consecutive trigger days belong to one crash: a trigger starts a
            NEW episode only when no trigger fired in the previous EPISODE_GAP
            (10) sessions (the sandbox's `episodes` grouping, applied to the
            union of the three deep triggers)
  entry     the first TAIEX up-day (close > previous close) within
            UP_WINDOW (14) sessions after the episode's first trigger
            (sandbox `first_up_day`); the basket is bought at the NEXT open,
            and that up-day's close is the reference shown here
  hold      HOLD_SESSIONS (40) sessions counted from the up-day; no stop

States:
  unknown    TAIEX unreadable, too short, or not current (same staleness rule
             as scanner.market_regime: the last bar must not be older than the
             stock data being scanned) -- nothing is lit
  idle       no episode in progress
  triggered  a trigger fired, waiting for the first up-day
  active     up-day seen; session N of 40 since it
  done       the 40-session hold ended within the last DONE_SHOW sessions (or
             no up-day came within UP_WINDOW sessions)

Chinese texts live in config/crash_text.json; the ASCII fallbacks below are
used when it is missing or unreadable.
"""
import json
import math
from pathlib import Path

VERSION = 1
TRIGGERS = (                      # (key, window in sessions, threshold)
    ("r1", 1, -0.05),
    ("r5", 5, -0.07),
    ("r20", 20, -0.10),
)
EPISODE_GAP = 10
UP_WINDOW = 14
HOLD_SESSIONS = 40
DONE_SHOW = 10

STATE_UNKNOWN = "unknown"
STATE_IDLE = "idle"
STATE_TRIGGERED = "triggered"
STATE_ACTIVE = "active"
STATE_DONE = "done"
STATES = (STATE_UNKNOWN, STATE_IDLE, STATE_TRIGGERED, STATE_ACTIVE, STATE_DONE)

# Historical reference, copied from docs/STRATEGY.md section 4 (2026-07-18,
# sandbox_crash_entry.py; 9-name mega-cap basket 2330 2454 2308 2317 2382 3231
# 6669 3661 3443, entry at the open, no stop, about 6 years of data). win is
# percent of basket trades up, mean is the mean return in percent; None where
# STRATEGY does not report that cell. Pinned by tests/test_crash_signal.py.
REFERENCE = {
    "source": "docs/STRATEGY.md section 4.1 / 4.2 (2026-07-18)",
    "basket": ["2330", "2454", "2308", "2317", "2382", "3231", "6669",
               "3661", "3443"],
    "rows": [
        {"trigger": "r1", "episodes": 4,
         "hold20": {"win": 94, "mean": 12.9}, "hold40": None,
         "hold60": {"win": 100, "mean": 34.0}},
        {"trigger": "r5", "episodes": 7,
         "hold20": {"win": 81, "mean": 9.2}, "hold40": {"win": 94, "mean": 22.3},
         "hold60": {"win": 89, "mean": 27.0}},
        {"trigger": "r20", "episodes": 6,
         "hold20": {"win": 83, "mean": 9.2}, "hold40": {"win": 94, "mean": 17.8},
         "hold60": {"win": 93, "mean": 21.4}},
    ],
    # STRATEGY 4.3: entry timing measured on the shallow (1-day <= -3%)
    # episodes, basket hold 20
    "timing_hold20": [
        {"entry": "next_day", "win": 64.4, "mean": 3.64},
        {"entry": "wait_2_days", "win": 68.1, "mean": 4.52},
        {"entry": "first_up_day", "win": 67.4, "mean": 4.92},
    ],
    # STRATEGY 4.3: a -15% stop on the deep triggers (hold 40)
    "stop15": {"win_from": 94, "win_to": 81, "mean_from": 22.3, "mean_to": 15.2},
    # STRATEGY 4.4: worst single name over a 40-session hold
    "worst_single_name_hold40": -45,
}

_TEXT_FILE = Path(__file__).resolve().parent.parent / "config" / "crash_text.json"
_TEXT_FALLBACK = {
    "title": "Crash-entry sleeve (separate strategy)",
    "unknown": "Crash signal: TAIEX data unavailable or not current; nothing is lit",
    "idle": "Crash signal: no deep trigger",
    "triggered": "Crash signal: deep trigger fired, waiting for the first TAIEX up-day",
    "active": "Crash signal: entry reference day {entry_date}, session {session} of {hold}",
    "done": "Crash signal: the {hold}-session hold of the last episode has ended",
    "trigger_r1": "1-day <= -5%",
    "trigger_r5": "5-day <= -7%",
    "trigger_r20": "20-day <= -10%",
    "not_a_buy": "NOT a scanner buy signal. Different strategy, different capital.",
    "limits": [
        "Only 6-7 deep episodes in 6 years: a small sample.",
        "The 9 basket names move together: one episode is one bet, not nine.",
        "No stop: position size is the only risk control.",
        "Use capital separate from the scanner; size it so losing all of it would not hurt.",
        "History has no structural semiconductor/AI bust; a single name once fell 45% over a 40-session hold.",
    ],
}


def _texts():
    """Merged texts (JSON over fallback). Never raises."""
    out = dict(_TEXT_FALLBACK)
    try:
        data = json.loads(_TEXT_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if k in _TEXT_FALLBACK and isinstance(v, type(_TEXT_FALLBACK[k])) and v:
                    out[k] = v
    except Exception:
        pass
    return out


def _fmt(tpl, fallback, **kw):
    try:
        return tpl.format(**kw)
    except Exception:
        try:
            return fallback.format(**kw)
        except Exception:
            return fallback


def _pct(x):
    return None if x is None else round(x * 100.0, 2)


def _returns(closes, window):
    out = [None] * len(closes)
    for i in range(window, len(closes)):
        a, b = closes[i - window], closes[i]
        if a and a > 0 and b and b > 0:
            out[i] = b / a - 1.0
    return out


def _fired(rets, i):
    """{key: return} of the deep triggers that fired on bar i."""
    hit = {}
    for key, _w, thr in TRIGGERS:
        r = rets[key][i]
        if r is not None and r <= thr:
            hit[key] = r
    return hit


def evaluate(dates, closes, hold=HOLD_SESSIONS, gap=EPISODE_GAP,
             up_window=UP_WINDOW, done_show=DONE_SHOW):
    """The episode state machine on a clean, ascending close series.

    Pure; returns {state, readouts, lit, episode, last_episode}. `state` here
    is never "unknown" -- staleness is the caller's (build()) business.
    """
    dates = [str(d)[:10] for d in dates]
    closes = [float(c) for c in closes]
    n = len(closes)
    rets = {key: _returns(closes, w) for key, w, _thr in TRIGGERS}
    last = n - 1
    readouts = {key: _pct(rets[key][last]) if n else None for key, _w, _t in TRIGGERS}
    lit = {key: bool(rets[key][last] is not None and rets[key][last] <= thr)
           for key, _w, thr in TRIGGERS} if n else {k: False for k, _w, _t in TRIGGERS}

    trig = [i for i in range(n) if _fired(rets, i)]
    starts, prev = [], -10 ** 9
    for i in trig:
        if i - prev > gap:
            starts.append(i)
        prev = i
    out = {"state": STATE_IDLE, "readouts": readouts, "lit": lit,
           "episode": None, "last_episode": None}
    if not starts:
        return out

    s = starts[-1]
    days = [i for i in trig if i >= s]
    triggers = []
    for key, _w, thr in TRIGGERS:
        kd = [i for i in days if key in _fired(rets, i)]
        if not kd:
            continue
        worst = min(kd, key=lambda i: rets[key][i])
        triggers.append({
            "kind": key, "threshold_pct": _pct(thr),
            "first_date": dates[kd[0]], "first_pct": _pct(rets[key][kd[0]]),
            "last_date": dates[kd[-1]], "days": len(kd),
            "worst_date": dates[worst], "worst_pct": _pct(rets[key][worst]),
        })
    ep = {
        "start_date": dates[s], "last_trigger_date": dates[days[-1]],
        "trigger_days": len(days), "sessions_since_start": last - s,
        "triggers": triggers, "fired_dates": [dates[i] for i in days][-30:],
        "entry_date": None, "entry_close": None, "session": None,
        "hold_sessions": hold, "since_entry_pct": None, "low_close": None,
        "low_date": None, "hold_end_date": None, "end_reason": None,
    }
    j = None
    for k in range(s + 1, min(s + up_window + 1, n)):
        r = rets["r1"][k]
        if r is not None and r > 0:
            j = k
            break
    if j is None:
        if last < s + up_window:
            out.update(state=STATE_TRIGGERED, episode=ep)
            return out
        ep["end_reason"] = "no_up_day"
        end = s + up_window
        state = STATE_DONE if last - end <= done_show else STATE_IDLE
    else:
        sess = last - j
        ep.update(entry_date=dates[j], entry_close=round(closes[j], 2),
                  session=min(sess, hold))
        upto = min(last, j + hold)
        lo = min(range(j, upto + 1), key=lambda i: closes[i])
        ep.update(since_entry_pct=_pct(closes[upto] / closes[j] - 1.0),
                  low_close=round(closes[lo], 2), low_date=dates[lo])
        if sess < hold:
            out.update(state=STATE_ACTIVE, episode=ep)
            return out
        ep.update(end_reason="hold_complete", hold_end_date=dates[j + hold])
        end = j + hold
        state = STATE_DONE if last - end <= done_show else STATE_IDLE
    if state == STATE_DONE:
        out.update(state=STATE_DONE, episode=ep)
    else:
        out.update(state=STATE_IDLE, last_episode=ep)
    return out


def _base(texts):
    return {
        "version": VERSION, "ok": False, "state": STATE_UNKNOWN,
        "as_of_date": None, "ref_date": None, "is_current": False,
        "readouts": {k: None for k, _w, _t in TRIGGERS},
        "thresholds": {k: _pct(t) for k, _w, t in TRIGGERS},
        "lit": {k: False for k, _w, _t in TRIGGERS},
        "rules": {"episode_gap": EPISODE_GAP, "up_window": UP_WINDOW,
                  "hold": HOLD_SESSIONS, "alt_hold": 60, "stop": None},
        "episode": None, "last_episode": None,
        "reference": REFERENCE,
        "display_only": True,
        "text": {
            "title": texts["title"],
            "headline": texts["unknown"],
            "triggers": {k: texts["trigger_" + k] for k, _w, _t in TRIGGERS},
            "not_a_buy": texts["not_a_buy"],
            "limits": list(texts["limits"]),
        },
    }


def build(dates, closes, ref_date):
    """meta.crash from a clean close series and the session being scanned.
    Never raises."""
    texts = _texts()
    out = _base(texts)
    try:
        ref = str(ref_date or "")[:10] or None
        out["ref_date"] = ref
        pairs = [(str(d)[:10], float(c)) for d, c in zip(dates, closes)
                 if c is not None and math.isfinite(float(c)) and float(c) > 0]
        if ref:
            pairs = [p for p in pairs if p[0] <= ref]
        pairs.sort()
        if len(pairs) < 21:
            return out
        as_of = pairs[-1][0]
        out["as_of_date"] = as_of
        out["is_current"] = bool(ref and as_of >= ref)
        if not out["is_current"]:
            # stale or unknown reference: say what we have, light nothing
            return out
        ev = evaluate([p[0] for p in pairs], [p[1] for p in pairs])
        out.update(ok=True, state=ev["state"], readouts=ev["readouts"],
                   lit=ev["lit"], episode=ev["episode"],
                   last_episode=ev["last_episode"])
        ep = ev["episode"] or {}
        out["text"]["headline"] = _fmt(
            texts[ev["state"]], _TEXT_FALLBACK[ev["state"]],
            entry_date=ep.get("entry_date") or "-",
            session=ep.get("session") if ep.get("session") is not None else "-",
            hold=HOLD_SESSIONS)
    except Exception:
        fresh = _base(texts)
        fresh["ref_date"] = out.get("ref_date")
        return fresh
    return out


def get_crash_signal(data_date=None):
    """meta.crash for the session being scanned, from the same cleaned TAIEX
    series market_regime reads. Never raises; any failure is state unknown."""
    try:
        from config.settings import TAIEX_FILE, PRICE_VOLUME_FILE
        from scanner.index_clean import clean_closes
        from storage.data_store import load_sheet, max_stored_date
        ref = str(data_date or "")[:10] or max_stored_date(PRICE_VOLUME_FILE)
        t = load_sheet(TAIEX_FILE, "TAIEX")
        t, _dropped = clean_closes(t)
        return build(list(t["date"]), list(t["close"]), ref)
    except Exception:
        try:
            return build([], [], data_date)
        except Exception:
            return {"version": VERSION, "ok": False, "state": STATE_UNKNOWN,
                    "display_only": True}
