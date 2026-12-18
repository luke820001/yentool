"""
sandbox_r10_diag.py -- round 10: the bug hunt and post-hoc diagnostics of
section T.2.4 of docs/BACKTEST_LOG.md. ASCII only.

NOT a pre-registered item: written after the registered stand-alone numbers
were seen, to check whether they could be an artefact (revenue look-ahead,
restated figures, survivorship, adjusted prices, illiquid or limit-locked
names, outliers) and to say where the cost goes. Nothing here changes a gate.

  python archive/research/sandbox_r10_rev.py diag     # R10-diag.json
"""
import numpy as np

import sandbox_r10_rev as rv


def lookahead_invariance(st):
    """For every rebalance: blank every revenue month AFTER the known month
    and recompute the signal; the picks must not move."""
    rev = st.rev
    bad = []
    for k in range(st.K):
        j = rev.index(st.known[k])
        REV, RLY = rev.REV.copy(), rev.RLY.copy()
        REV[j + 1:] = np.nan
        RLY[j + 1:] = np.nan
        r2 = rv.Revenue(rev.months, rev.sids, REV, RLY)
        s2 = r2.signal(st.known[k], rv.THR_DEFAULT)
        p2 = rv.rank_picks(s2, st.elig[k], rv.N_DEFAULT)
        p1 = rv.rank_picks(st.sigs[rv.THR_DEFAULT][k], st.elig[k], rv.N_DEFAULT)
        if p1 != p2:
            bad.append(st.yms_all[k])
    return dict(months_checked=st.K, months_changed=len(bad), changed=bad)


def pick_stats(st):
    mkt = st.mkt
    picks = st.picks_for()
    rows = []
    gap_p, gap_u = [], []
    for k in range(st.K):
        r = st.rebs_all[k]
        tv, _n = mkt.avg_tv(r)
        elig = np.flatnonzero(st.elig[k])
        for i in picks[k]:
            prev = mkt.CLOSEF[r - 1, i]
            gap = mkt.OPEN[r, i] / prev - 1.0
            rows.append(dict(k=k, i=i, tv=tv[i], close=prev, gap=gap, otc=bool(mkt.board[i] == "OTC"),
                             vanished=bool(mkt.LAST[i] < st.rebs_all[-1])))
            gap_p.append(gap)
        g_all = mkt.OPEN[r, elig] / mkt.CLOSEF[r - 1, elig] - 1.0
        gap_u.append(float(np.nanmean(g_all)))
    tvs = np.array([x["tv"] for x in rows])
    gaps = np.array([x["gap"] for x in rows])
    return dict(
        pick_months=len(rows), distinct_names=len({x["i"] for x in rows}),
        avg_tv_musd_median=float(np.median(tvs) / 1e6), avg_tv_min=float(tvs.min() / 1e6),
        avg_tv_p10=float(np.percentile(tvs, 10) / 1e6),
        close_median=float(np.median([x["close"] for x in rows])),
        open_gap_mean_pct=100.0 * float(gaps.mean()), open_gap_median_pct=100.0 * float(np.median(gaps)),
        open_gap_universe_mean_pct=100.0 * float(np.mean(gap_u)),
        open_ge_9_5pct_above_prev_close=int((gaps >= 0.095).sum()),
        open_ge_5pct_above_prev_close=int((gaps >= 0.05).sum()),
        share_otc=float(np.mean([x["otc"] for x in rows])),
        picks_of_names_that_vanish_before_the_end=int(sum(x["vanished"] for x in rows)))


def position_outliers(st):
    """Per pick-month open-to-open return (names that exit at the next
    rebalance open; vanished names at their last close). Gross, equal weight:
    only to see whether a handful of positions carry the result."""
    mkt = st.mkt
    picks = st.picks_for()
    out = []
    for k in range(st.K):
        r, r2 = st.rebs_all[k], st.rebs_all[k + 1]
        for i in picks[k]:
            if mkt.HAS[r2, i]:
                x = mkt.OPEN[r2, i]
            else:
                x = mkt.CLOSEF[r2 - 1, i]
            out.append((st.yms_all[k], mkt.sids[i], float(x / mkt.OPEN[r, i] - 1.0)))
    r = np.array([o[2] for o in out])
    order = np.argsort(r)
    tot = np.log1p(r).sum()
    top = [out[j] for j in order[::-1][:10]]
    bot = [out[j] for j in order[:10]]
    srt = np.sort(np.log1p(r))[::-1]
    return dict(n=len(r), mean_pct=100.0 * float(r.mean()), median_pct=100.0 * float(np.median(r)),
                share_up=float((r > 0).mean()), best10=top, worst10=bot,
                over_100pct=int((r > 1.0).sum()), under_minus_50pct=int((r < -0.5).sum()),
                top10_share_of_sum_log=float(srt[:10].sum() / tot) if tot > 0 else None,
                top1pct_share_of_sum_log=float(srt[:max(1, len(r) // 100)].sum() / tot) if tot > 0 else None)


def gross_vs_universe(st):
    """Equal-weight gross (no cost) monthly open-to-open: the picks vs all
    eligible names (the market of this universe) vs B0."""
    mkt = st.mkt
    picks = st.picks_for()
    sel, uni = [], []
    for k in range(st.K):
        r, r2 = st.rebs_all[k], st.rebs_all[k + 1]

        def month_ret(idx):
            idx = np.asarray(idx, int)
            x = np.where(mkt.HAS[r2, idx], mkt.OPEN[r2, idx], mkt.CLOSEF[r2 - 1, idx])
            return float(np.mean(x / mkt.OPEN[r, idx] - 1.0))
        sel.append(month_ret(picks[k]) if picks[k] else 0.0)
        uni.append(month_ret(np.flatnonzero(st.elig[k])))
    sel, uni = np.array(sel), np.array(uni)
    yrs = rv.years_between(mkt, st.rebs_all[0], st.rebs_all[-1])
    b0 = rv.b0_run(mkt, st.eo, st.ec, st.rebs_all)
    return dict(picks_gross_cagr=rv.cagr_pct(sel, yrs), universe_gross_cagr=rv.cagr_pct(uni, yrs),
                b0_cagr=rv.cagr_pct(b0["ret"], yrs),
                picks_minus_universe_mean_monthly_pct=100.0 * float((sel - uni).mean()),
                picks_beat_universe_months_pct=100.0 * float((sel > uni).mean()),
                years=yrs)


def slippage_sweep(st):
    out = {}
    for label, gated in (("M1", False), ("M2", True)):
        rows = {}
        for slip, fee, tax in ((0.0, 0.0, 0.0), (0.0, rv.FEE, rv.TAX), (0.001, rv.FEE, rv.TAX),
                               (0.0025, rv.FEE, rv.TAX), (0.005, rv.FEE, rv.TAX)):
            k0 = st.first_k(gated)
            pk = st.variant_picks(st.picks_for(), gated)[k0:]
            rebs = st.rebs_all[k0:]
            r = rv.simulate(st.mkt, rebs, pk, slip=slip, fee=fee, tax=tax, daily=False)
            yms = st.yms_all[k0:st.K]
            b0 = rv.b0_run(st.mkt, st.eo, st.ec, rebs)
            hs = rv.half_slices(yms)
            row = {}
            for hn, (a, b) in hs.items():
                s = rv.period_stats(st.mkt, rebs, yms, a, b, r["ret"], None)["cagr"]
                z = rv.period_stats(st.mkt, rebs, yms, a, b, b0["ret"], None)["cagr"]
                row[hn] = dict(sleeve=s, b0=z)
            rows["slip%.4f_fee%.4f" % (slip, fee)] = row
        out[label] = rows
    return out


def b1_gross(st, draws=40):
    """Random picks with no cost at all: where B1 sits before costs."""
    rows = st.b1_picks(draws=draws)
    yrs = rv.years_between(st.mkt, st.rebs_all[0], st.rebs_all[-1])
    c0, c1 = [], []
    for row in rows:
        a = rv.simulate(st.mkt, st.rebs_all, row, slip=0.0, fee=0.0, tax=0.0, daily=False)
        c0.append(rv.cagr_pct(a["ret"], yrs))
        b = rv.simulate(st.mkt, st.rebs_all, row, slip=rv.SLIP, daily=False)
        c1.append(rv.cagr_pct(b["ret"], yrs))
    return dict(draws=draws, zero_cost_p50=float(np.median(c0)), zero_cost_p5=float(np.percentile(c0, 5)),
                zero_cost_p95=float(np.percentile(c0, 95)), stress_p50=float(np.median(c1)))


def data_checks(st):
    """Adjusted-price artefacts among the names that were eligible at some
    rebalance: one-day moves beyond +/- 11% (limit is 10%) on bars the sleeve
    actually holds through, and bars with a close outside the day's range
    cannot be tested (the DB has no high/low here)."""
    mkt = st.mkt
    held = set()
    picks = st.picks_for()
    for k in range(st.K):
        for i in picks[k]:
            held.add((i, k))
    big = []
    for i, k in held:
        a, b = st.rebs_all[k], st.rebs_all[k + 1]
        c = mkt.CLOSE[a:b, i]
        c = c[np.isfinite(c)]
        if len(c) > 1:
            m = np.abs(c[1:] / c[:-1] - 1.0)
            if (m > 0.11).any():
                big.append((st.yms_all[k], mkt.sids[i], float(m.max())))
    sessions = np.array([int(mkt.HAS[:, i].sum()) for i in range(mkt.N)])
    return dict(held_pick_months=len(held), pick_months_with_a_daily_move_over_11pct=len(big),
                examples=sorted(big, key=lambda x: -x[2])[:10])


def run_diag(st):
    out = dict(item="T-diag", note="post-hoc bug hunt; not a registered item")
    out["lookahead"] = lookahead_invariance(st)
    rv.say("look-ahead invariance: %s" % out["lookahead"])
    out["picks"] = pick_stats(st)
    rv.say("picks: %s" % out["picks"])
    out["outliers"] = position_outliers(st)
    rv.say("outliers: n=%d mean %.2f%% median %.2f%% >100%%: %d top10 share %s"
           % (out["outliers"]["n"], out["outliers"]["mean_pct"], out["outliers"]["median_pct"],
              out["outliers"]["over_100pct"], out["outliers"]["top10_share_of_sum_log"]))
    out["gross"] = gross_vs_universe(st)
    rv.say("gross: %s" % out["gross"])
    out["slippage_sweep"] = slippage_sweep(st)
    out["b1_gross"] = b1_gross(st)
    rv.say("b1 gross: %s" % out["b1_gross"])
    out["data"] = data_checks(st)
    rv.say("data: %s" % out["data"])
    rv.write_json("R10-diag.json", out)
