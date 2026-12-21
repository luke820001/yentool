"""
sandbox_r11_diag.py -- round 11: the bug hunt of section U of
docs/BACKTEST_LOG.md. ASCII only. NOT a pre-registered item: written after the
registered stand-alone numbers were seen, to check that the numbers are not an
artefact of the new code (stale prices of kept names, equity double count,
look-ahead in the keep decision, phase mix-up, a keep rule that does not do
what U.0 says). Nothing here changes a gate.

  python archive/research/sandbox_r11_rev.py diag      # R11-diag.json
"""
import numpy as np

import sandbox_r10_rev as r10
import sandbox_r11_rev as r11


def replay_from_dump(st, dump, n_slots):
    """Re-chain a run by hand from its holdings dump alone (names sold and
    bought at each rebalance) and the price arrays: equity at every month open
    and the final equity. Independent of simulate_sched (own cash and share
    bookkeeping). Returns (equities at the K+1 marks, number of sells that had
    no bar on the day -- the replay refuses those)."""
    mkt = st.mkt
    buy_f = (1.0 + r10.SLIP) * (1.0 + r10.FEE)
    sell_f = (1.0 - r10.SLIP) * (1.0 - r10.FEE - r10.TAX)
    first = dump["rebalances"][0]
    k_first = st.yms_all.index(first["rebalance_month"])
    rebs = st.rebs_all[k_first:]
    date_to_j = {mkt.cal[rebs[j]]: j for j in range(len(rebs) - 1)}
    sid_ix = {s: i for i, s in enumerate(mkt.sids)}
    cash, shares = 1.0, {}
    eq = []
    trades = {date_to_j[r["date"]]: r for r in dump["rebalances"]}
    no_bar_sells = 0
    for j in range(len(rebs)):
        r = rebs[j]
        v = cash
        for i, sh in shares.items():
            px = mkt.OPEN[r, i] if mkt.HAS[r, i] else mkt.CLOSEF[r - 1, i]
            v += sh * px
        eq.append(v)
        if j in trades and j < len(rebs) - 1:
            t = trades[j]
            for nm in t["sold"]:
                i = sid_ix[nm["sid"]]
                if not mkt.HAS[r, i]:
                    no_bar_sells += 1
                    raise RuntimeError("replay does not handle a sale without a bar")
                cash += shares.pop(i) * mkt.OPEN[r, i] * sell_f
            new = [sid_ix[nm["sid"]] for nm in t["bought"]]
            if new:
                amt = min(v / n_slots, max(cash, 0.0) / len(new))
                for i in new:
                    shares[i] = amt / (mkt.OPEN[r, i] * buy_f)
                    cash -= amt
    return np.array(eq), no_bar_sells


def audit_keep_rule(st, spec, run, dump):
    """Every rebalance of a run: each kept name must be eligible, qualify and
    rank <= keep_rank; each held name that was sold must fail that; the seats
    after the trade must be min(n, qualifiers) when the gate allows buying."""
    bad = []
    for sn, row in zip(run["snaps"], dump["rebalances"]):
        j = sn["k"]
        k = run["k0"] + j
        sig = st.sigs[spec.thr][k]
        elig = st.elig[k]
        # independent ranking: stable sort by (-yoy3, index)
        ok = [i for i in range(st.mkt.N) if sig["qual"][i] and elig[i]]
        ok.sort(key=lambda i: (-sig["yoy3"][i], i))
        rank = {i: x + 1 for x, i in enumerate(ok)}
        gate_ok = (not spec.gated) or bool(st.gate_open[k])
        kept = set(sn["kept"])
        for i in sn["held_before"]:
            should = i in rank and rank[i] <= spec.keep_rank
            if (i in kept) != should:
                bad.append(("keep_mismatch", st.yms_all[k], st.mkt.sids[i]))
        for i in kept:
            if not st.mkt.HAS[run["rebs"][j], i]:
                bad.append(("kept_without_bar", st.yms_all[k], st.mkt.sids[i]))
        after = len(sn["target"])
        want = min(spec.n, len(ok)) if gate_ok else len(kept)
        if gate_ok and after < min(spec.n, len(ok)):
            bad.append(("seats_not_filled", st.yms_all[k], after, want))
        if after > spec.n:
            bad.append(("over_seats", st.yms_all[k], after))
        # new buys must be the top of the ranking skipping the kept ones
        new = [i for i in sn["target"] if i not in set(sn["held_before"])]
        if gate_ok and new:
            exp = [i for i in ok if i not in kept][:len(new)]
            if sorted(new) != sorted(exp):
                bad.append(("fill_not_from_top", st.yms_all[k]))
    return bad


def lookahead_full_ranking(st, spec):
    """Blank every revenue month after the known one and recompute the whole
    ranking (not only the top 10): the keep decision reads the same list."""
    rev = st.rev
    changed = []
    for k in range(st.K):
        j = rev.index(st.known[k])
        REV, RLY = rev.REV.copy(), rev.RLY.copy()
        REV[j + 1:] = np.nan
        RLY[j + 1:] = np.nan
        r2 = r10.Revenue(rev.months, rev.sids, REV, RLY)
        s2 = r2.signal(st.known[k], spec.thr)
        a = r10.rank_picks(s2, st.elig[k], 10 ** 9)
        b = r10.rank_picks(st.sigs[spec.thr][k], st.elig[k], 10 ** 9)
        if a != b:
            changed.append(st.yms_all[k])
    return dict(months_checked=st.K, months_changed=len(changed), changed=changed)


def stale_marks(st, run):
    """Valuation marks where a held name had no bar that session (marked at a
    carried close): count of (session, name) pairs and the longest run."""
    mkt = st.mkt
    held_by_month = {}
    cur = set()
    for sn in run["snaps"]:
        pass
    # rebuild the held set after every trade from the log
    ev = {}
    for e in run["events"]:
        ev.setdefault(e[0], []).append(e)
    pairs, longest = 0, 0
    K = len(run["ret"])
    for j in range(K):
        for e in ev.get(j, []):
            if e[2] == "buy":
                cur.add(e[1])
            else:
                cur.discard(e[1])
        lo, hi = run["rebs"][j], run["rebs"][j + 1]
        for i in cur:
            miss = ~mkt.HAS[lo:hi, i]
            pairs += int(miss.sum())
            run_len = 0
            for m in miss:
                run_len = run_len + 1 if m else 0
                longest = max(longest, run_len)
    return dict(session_name_pairs_without_bar=pairs, longest_gap_sessions=longest)


def keep_decomposition(st, spec, phase):
    """Why the keep rate is low: of the names held before a rebalance, how
    many are still eligible, pass each leg, pass all three, and rank in the
    top keep_rank / top n (post-hoc, descriptive)."""
    run = r11.run_sched(st, spec, phase, log=True, daily=False)
    tot = dict(held=0, eligible=0, leg1=0, leg2=0, leg3=0, all_three=0, top_keep_rank=0, top_n=0)
    qual_n = []
    for sn in run["snaps"]:
        k = run["k0"] + sn["k"]
        sig = st.sigs[spec.thr][k]
        rank = {i: x + 1 for x, i in enumerate(r10.rank_picks(sig, st.elig[k], 10 ** 9))}
        qual_n.append(len(rank))
        for i in sn["held_before"]:
            tot["held"] += 1
            tot["eligible"] += bool(st.elig[k][i])
            tot["leg1"] += bool(sig["leg1"][i])
            tot["leg2"] += bool(sig["leg2"][i])
            tot["leg3"] += bool(sig["leg3"][i])
            tot["all_three"] += bool(sig["qual"][i] and st.elig[k][i])
            tot["top_keep_rank"] += bool(i in rank and rank[i] <= spec.keep_rank)
            tot["top_n"] += bool(i in rank and rank[i] <= spec.n)
    out = {k: v for k, v in tot.items()}
    out["share"] = {k: (v / tot["held"] if tot["held"] else None) for k, v in tot.items()}
    out["qualifiers_mean"] = float(np.mean(qual_n))
    out["qualifiers_min"] = int(min(qual_n))
    return out


def phase_months(st, spec):
    out = {}
    for ph in r11.PHASES:
        k0 = r11.start_index(st, spec, ph)
        out[r11.PHASE_NAME[ph]] = [st.yms_all[k] for k in range(k0, st.K, spec.every)][:5]
    return out


def run_diag(st):
    out = dict(item="U-diag", note="post-hoc bug hunt; not a registered item")
    for label, gated in (("L1", False), ("L2", True)):
        spec = r11.Spec(gated=gated)
        sub = dict(phase_first_months=phase_months(st, spec))
        sub["lookahead_full_ranking"] = lookahead_full_ranking(st, spec)
        sub["keep_decomposition"] = {r11.PHASE_NAME[ph]: keep_decomposition(st, spec, ph) for ph in r11.PHASES}
        for ph in r11.PHASES:
            name = r11.PHASE_NAME[ph]
            run = r11.run_sched(st, spec, ph, log=True)
            dump = r11.holdings_dump(st, run, "%s_%s" % (label, name))
            bad = audit_keep_rule(st, spec, run, dump)
            eq, nb = replay_from_dump(st, dump, spec.n)
            diff = float(np.max(np.abs(eq - run["P"])))
            late = sum(1 for e in run["events"] if e[2] in ("sell_late", "sell_dead"))
            sub[name] = dict(keep_rule_violations=len(bad), violations=bad[:5],
                             replay_max_abs_diff_equity=diff, replay_final=float(eq[-1]),
                             run_final=float(run["P"][-1]), sells_without_bar=late,
                             stale=stale_marks(st, run), trades=len(dump["rebalances"]),
                             gate_check=bool(all(st.gate_open[run["k0"] + sn["k"]]
                                                 == bool(st.risk[run["rebs"][sn["k"]] - 1] and st.defined[run["rebs"][sn["k"]] - 1])
                                                 for sn in run["snaps"])))
            r10.say("diag %s %s: keep-rule violations %d, replay diff %.2e, sells without bar %d, %s"
                    % (label, name, len(bad), diff, late, sub[name]["stale"]))
        out[label] = sub
    r11.write_json("R11-diag.json", out)
    return out
