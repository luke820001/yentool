"""
Round 7 (BACKTEST_LOG section Q) CONFIRMATION stage. ASCII only.

Runs ONLY the patterns that passed every discovery gate (at most 3, listed in
R7-discovery.json "selected"), each exactly once, on the 556 baseline trades.
Direction and cell definition are the discovery stage's; the tercile cut points
are the discovery first-half cut points. Nothing is tuned.

  Form A (every pattern): skip filter via r4_common.report_filter (seven gates
          without plateau, slippage, I.4 control, K.2 money gates, strict
          3/5/8 slots). Bad-side pattern: drop the cell's trades. Good-side
          pattern: keep only the cell's trades. Trades whose feature is
          missing count as 'not in the cell'.
  Form B (good-side only): same-day priority, cell first. Strict 3/5/8 slots,
          REC and OLD each on their own, 100 same-day random-key draws paired
          with the reference (random key without the cell priority). Pass: in
          every (window, slots) dCAGR p50 > 0, share of draws with higher CAGR
          >= 80%, MDD p50 not more than 1 point deeper. Also shown at the
          0.5% slippage stress (information).

Verdict per pattern: Form A candidate OR Form B pass -> 'confirmed, for the
owner to decide' (never adopted automatically); else rejected.

  python -X utf8 archive/research/sandbox_r7_confirm.py > R7-confirm.log
"""
import json
import os
import pickle
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np
import pandas as pd

import r4_common as r4                                   # noqa: E402  (chdir ROOT)
import sandbox_money as m                                # noqa: E402
import sandbox_r7_features as ft                         # noqa: E402
import sandbox_r7_discover as ds                         # noqa: E402

BAND = 100
SLOTS = (3, 5, 8)
OUT_JSON = os.path.join(ds.OUT_DIR, "R7-confirm.json")
P = ds.P


def pattern_mask(C, cells, name):
    parts = [x.strip() for x in name.split("&")]
    mask = np.ones(len(C), bool)
    for p_ in parts:
        mask &= cells[p_]["mask"]
    return mask


def band_priority(df, cellmask, slots, iters=BAND, seed=r4.SEED):
    """Per slot count: paired draws of (reference CAGR/MDD, priority CAGR/MDD)."""
    rng = np.random.default_rng(seed)
    res = {k: [] for k in slots}
    for _ in range(iters):
        key = rng.random(len(df))
        ref = df.assign(rank=key)
        pri = df.assign(rank=key - 10.0 * cellmask.astype(float))
        for k in slots:
            a = m.portfolio(ref, k)
            b = m.portfolio(pri, k)
            res[k].append((a["cagr"], a["mdd"], b["cagr"], b["mdd"]))
    out = {}
    for k in slots:
        x = np.array(res[k], float)
        dc = x[:, 2] - x[:, 0]
        dm = x[:, 3] - x[:, 1]
        out[k] = dict(ref_cagr_p50=float(np.median(x[:, 0])), pri_cagr_p50=float(np.median(x[:, 2])),
                      dcagr_p50=float(np.median(dc)), share_better=float(100 * (dc > 0).mean()),
                      ref_mdd_p50=float(np.median(x[:, 1])), pri_mdd_p50=float(np.median(x[:, 3])),
                      dmdd_p50=float(np.median(dm)))
    return out


def form_b(b, cellmask, label):
    res = {}
    ok = True
    for w in ("REC", "OLD"):
        wm = r4.wmask(b, w)
        for k, v in band_priority(b[wm].reset_index(drop=True), cellmask[wm], SLOTS).items():
            passed = v["dcagr_p50"] > 0 and v["share_better"] >= 80 and v["dmdd_p50"] >= -1.0
            ok = ok and passed
            res["%s/%d" % (w, k)] = dict(v, passed=bool(passed))
            P("  [B %s] %s slots %d: ref CAGR p50 %5.1f -> priority %5.1f (d %+5.2f, better in %3.0f%% of draws) "
              "MDD p50 %6.1f -> %6.1f (d %+5.2f) %s"
              % (label, w, k, v["ref_cagr_p50"], v["pri_cagr_p50"], v["dcagr_p50"], v["share_better"],
                 v["ref_mdd_p50"], v["pri_mdd_p50"], v["dmdd_p50"], "PASS" if passed else "fail"))
    return ok, res


def main():
    disc = json.load(open(ds.OUT_JSON))
    sel = disc.get("selected") or []
    P("selected patterns from discovery: %d" % len(sel))
    if not sel:
        P("nothing to confirm: verdict = no pattern")
        json.dump(dict(selected=[], results=[]), open(OUT_JSON, "w"))
        return
    F = pickle.load(open(ft.FEAT_PKL, "rb"))
    D = F[F["grp"] == "DISC"].reset_index(drop=True)
    C = F[F["grp"] == "CONF"].reset_index(drop=True)
    ts, b0, b1 = r4.base("research", "core")
    assert len(C) == len(b0) == 556
    assert (C["sig"].to_numpy() == b0["sig"].to_numpy()).all() and (C["sid"].to_numpy() == b0["sid"].astype(str).to_numpy()).all()
    cuts, _ = ds.tercile_cuts(D)
    cells = ds.cells_for(C, cuts)
    out = []
    for s in sel:
        name, good = s["name"], s["direction"] == "good"
        cm = pattern_mask(C, cells, name)
        P("")
        P("=== pattern %s (%s side, discovery diff %+.2f): cell has %d of 556 trades (REC %d, OLD %d)"
          % (name, "good" if good else "bad", s["diff"], cm.sum(),
             int((cm & r4.wmask(b0, "REC")).sum()), int((cm & r4.wmask(b0, "OLD")).sum())))
        keep = cm if good else ~cm
        ra = r4.report_filter("R7 %s [%s]" % (name, "keep cell" if good else "skip cell"), b0, keep,
                              base_slip=b1)
        rec = dict(name=name, direction=s["direction"], n_cell=int(cm.sum()),
                   form_a_candidate=bool(ra["candidate"]), seven_ok=bool(ra["seven_ok"]),
                   money_ok=bool(ra["money_ok"]), control_ok=ra["control_ok"],
                   windows={w: dict(kept=ra["windows"][w]["kept"], base=ra["windows"][w]["base"],
                                    removed=ra["windows"][w]["removed"]) for w in r4.WINDOWS})
        pb = False
        if good:
            pb, rb = form_b(b0, cm, name)
            rec["form_b"] = rb
            rec["form_b_passed"] = bool(pb)
            P("  [B at 0.5%% slippage frame: information only]")
            form_b(b1.assign(rank=b0["rank"].to_numpy()), cm, name + " slip")
        rec["confirmed"] = bool(ra["candidate"] or pb)
        P("  VERDICT %s: %s" % (name, "CONFIRMED (for the owner to decide, not adopted)"
                              if rec["confirmed"] else "rejected"))
        out.append(rec)
    json.dump(dict(selected=sel, results=out), open(OUT_JSON, "w"),
              default=lambda o: None if o != o else str(o), indent=1)
    P("wrote %s" % OUT_JSON)


if __name__ == "__main__":
    main()
