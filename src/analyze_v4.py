#!/usr/bin/env python3
"""v4 index strengthening analysis on cached 90d history ONLY (no network).

Cache-only fetch guard: monkeypatches update.fetch_one to return cache or
None, never downloads. Evaluates, with first-half fit / second-half confirm:
 1) candidate race features (venue-rate windows, class/motor composition,
    spread definitions, challenger thresholds, player-adj aggregates, ...)
    by top20% band-rate lift in each half;
 2) L2 logistic regression per target (chu band / manshu / are>=2000)
    vs current indices, and blends;
 3) Plackett-Luce calibration: finer grid, per-frame bonus fit,
    first-place power (nested) variant, strength-parts refit;
 4) chu ticket variants (ana tickets untouched per user decision).
Writes output/validation_v4.json. Does not touch public/data.json.
"""
import datetime as dt
import itertools
import json
import math
import statistics
import sys
from collections import defaultdict, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U
from validate_v3 import player_adj, index_eval, band_stats, calibration

ROOT = Path(__file__).resolve().parent.parent
HIST_START = dt.date(2026, 9, 21)
HIST_DAYS = 90
WARMUP = 10

# ---- cache-only guard ----
_orig_fetch_one = U.fetch_one


def cache_only(kind, date, force=False):
    name = f"{kind.lower()}{date:%y%m%d}.lzh"
    path = U.RAW / name
    if path.exists() and path.stat().st_size > 1000:
        return path, "cache"
    return None, "not cached (network disabled in analyze_v4)"


U.fetch_one = cache_only


def build_rows():
    hist_days = [HIST_START + dt.timedelta(days=i) for i in range(HIST_DAYS)]
    player_days = [HIST_START - dt.timedelta(days=60 - i) for i in range(60)]
    details, programs, results = {}, {}, {}
    missing = []
    for d in player_days + hist_days:
        p, _ = U.fetch_one("K", d)
        if p:
            details[d] = U.parse_result_details(U.read_lzh_text(p))
        else:
            missing.append(f"K {d}")
    for d in hist_days:
        p, _ = U.fetch_one("B", d)
        pk, _ = U.fetch_one("K", d)
        if p:
            programs[d] = U.parse_program(U.read_lzh_text(p), d)[0]
        else:
            missing.append(f"B {d}")
        if pk:
            results[d] = U.parse_results(U.read_lzh_text(pk), d)

    # venue history: expanding + rolling windows (prior days only)
    venue_hist = defaultdict(deque)   # code -> deque[(date, in_win, payout)]
    venue_tot = defaultdict(lambda: [0, 0, 0, 0])  # n, in_win, manshu, are

    def venue_feats(code, today):
        hist = venue_hist[code]
        n, inw, man, are = venue_tot[code]
        out = {}
        out["v_in_exp"] = (inw + 0.55 * 30) / (n + 30) if n < 30 else inw / n
        out["v_in_shrunk100"] = (inw + 0.55 * 100) / (n + 100)
        out["v_man_exp"] = (man + 0.16 * 100) / (n + 100)
        out["v_are_exp"] = (are + 0.56 * 100) / (n + 100)
        for win in (14, 30):
            sub = [h for h in hist if (today - h[0]).days <= win]
            m = len(sub)
            out[f"v_in_{win}d"] = (sum(h[1] for h in sub) + 0.55 * 30) / (m + 30)
            out[f"v_man_{win}d"] = (sum(1 for h in sub if h[2] >= 10000)
                                    + 0.16 * 30) / (m + 30)
        return out, n

    rows = []
    for i, d in enumerate(hist_days):
        prior = []
        for k in range(1, 61):
            prior.extend(details.get(d - dt.timedelta(days=k), []))
        pstats = U.build_player_stats(prior)
        day_results = results.get(d, {})
        for race in programs.get(d, []):
            if sorted(b["frame"] for b in race["boats"]) != [1, 2, 3, 4, 5, 6]:
                continue
            vf, vn = venue_feats(race["venue_code"], d)
            U.race_indices(race, vf["v_in_exp"], vn)
            race["tickets_chu"] = U.tickets_chu(race)
            race["tickets_ana"] = U.tickets_ana(race)
            race["date"] = str(d)
            race["_vf"] = vf
            for b in race["boats"]:
                b["_player_adj"] = player_adj(b, pstats)
                _, _, _, parts = U.boat_strength(b)
                b["_parts"] = parts
            res = day_results.get((race["venue_code"], race["race_no"]))
            if res and i >= WARMUP:
                race["result"] = res
                rows.append(race)
        for (code, rn), res in day_results.items():
            inw = 1 if res["combo"][0] == 1 else 0
            venue_hist[code].append((d, inw, res["payout3"]))
            t = venue_tot[code]
            t[0] += 1
            t[1] += inw
            t[2] += 1 if res["payout3"] >= 10000 else 0
            t[3] += 1 if res["payout3"] >= 2000 else 0
    return rows, missing


# ---------- candidate features ----------
def features(r):
    by = {b["frame"]: b for b in r["boats"]}
    ab = {f: by[f]["ability"] for f in range(1, 7)}
    a1 = ab[1]
    outer = [ab[i] for i in range(2, 7)]
    vf = r["_vf"]
    cls = {f: U.CLASS_SCORE[by[f]["class"]] for f in range(1, 7)}
    mot = {f: by[f]["motor_2rate"] for f in range(1, 7)}
    ser = {f: U.series_score(by[f]["series_raw"])[0] for f in range(1, 7)}
    padj = {f: by[f]["_player_adj"] for f in range(1, 7)}
    comp = r["_comp"]
    f = {}
    # current components (reference)
    f["cur_in_weak"] = comp["in_weak"]
    f["cur_venue_low"] = comp["venue_low"]
    f["cur_gap_small"] = comp["gap_small"]
    f["cur_challengers"] = comp["challengers"]
    # venue variants (higher = more upset-prone)
    f["v_low_shrunk100"] = U.norm(65 - vf["v_in_shrunk100"] * 100, 0, 30)
    f["v_low_14d"] = U.norm(65 - vf["v_in_14d"] * 100, 0, 30)
    f["v_low_30d"] = U.norm(65 - vf["v_in_30d"] * 100, 0, 30)
    f["v_man_exp"] = vf["v_man_exp"] * 100
    f["v_man_30d"] = vf["v_man_30d"] * 100
    f["v_are_exp"] = vf["v_are_exp"] * 100
    # ability structure variants
    f["a1_vs_outer_top"] = U.norm(max(outer) - a1, -25, 25)   # outer stronger
    f["a1_vs_outer_mean"] = U.norm(statistics.mean(outer) - a1, -25, 25)
    f["std_small"] = U.norm(16 - statistics.pstdev(ab.values()), 0, 12)
    srt = sorted(ab.values(), reverse=True)
    f["top_gap_small"] = U.norm(20 - (srt[0] - srt[1]), 0, 20)
    f["chall_ge_a1"] = sum(1 for x in outer if x >= a1) / 5 * 100
    f["chall_ge_a1m3"] = sum(1 for x in outer if x >= a1 - 3) / 5 * 100
    f["chall_ge_a1m10"] = sum(1 for x in outer if x >= a1 - 10) / 5 * 100
    f["outer234_mean"] = U.norm(statistics.mean([ab[2], ab[3], ab[4]]), 35, 70)
    f["outer_top1"] = U.norm(max(outer), 40, 80)
    f["frame2_strong"] = U.norm(ab[2], 35, 75)
    f["frame3_strong"] = U.norm(ab[3], 35, 75)
    f["frame4_strong"] = U.norm(ab[4], 35, 75)
    f["in_place2"] = U.norm(a1, 35, 65)
    # class composition
    f["a1_class_weak"] = 100 - cls[1]
    f["outer_a1_count"] = sum(1 for i in range(2, 7)
                              if by[i]["class"] == "A1") / 5 * 100
    f["class_gap"] = U.norm(max(cls[i] for i in range(2, 7)) - cls[1],
                            -80, 80)
    f["all_a1"] = 100.0 if all(by[i]["class"] == "A1" for i in range(1, 7)) else 0.0
    # motor distribution
    f["motor_gap"] = U.norm(max(mot[i] for i in range(2, 7)) - mot[1], -30, 30)
    f["outer_good_motor"] = sum(1 for i in range(2, 7)
                                if mot[i] >= 45) / 5 * 100
    f["a1_motor_weak"] = U.norm(45 - mot[1], 0, 30)
    f["motor_std"] = U.norm(statistics.pstdev(mot.values()), 0, 15)
    # series form
    f["a1_series_weak"] = 100 - ser[1]
    f["outer_series_top"] = max(ser[i] for i in range(2, 7))
    # player-feature aggregates
    f["padj_gap"] = U.norm(max(padj[i] for i in range(2, 7)) - padj[1],
                           -40, 40)
    f["padj_a1_weak"] = 100 - padj[1]
    f["padj_outer234"] = statistics.mean([padj[2], padj[3], padj[4]])
    # race context
    f["race_no_late"] = r["race_no"] / 12 * 100
    f["deadline_hour"] = int(r["deadline"].split(":")[0]) / 24 * 100
    return f


TARGETS = {
    "chu": lambda r: 2000 <= r["result"]["payout3"] <= 9990,
    "ana": lambda r: r["result"]["payout3"] >= 10000,
    "are": lambda r: r["result"]["payout3"] >= 2000,
}


def top20_rate(rows, score_of, target):
    srt = sorted(rows, key=lambda r: -score_of(r))
    sub = srt[:len(rows) // 5]
    base = sum(1 for r in rows if TARGETS[target](r)) / len(rows) * 100
    rate = sum(1 for r in sub if TARGETS[target](r)) / len(sub) * 100
    return round(rate, 1), round(rate - base, 1)


# ---------- logistic regression (pure python, L2) ----------
def fit_logistic(rows, feat_names, target, l2=1.0, iters=300, lr=0.5):
    X = [[r["_feat"][k] / 100.0 for k in feat_names] for r in rows]
    y = [1.0 if TARGETS[target](r) else 0.0 for r in rows]
    mu = [statistics.mean(c) for c in zip(*X)]
    sd = [statistics.pstdev(c) or 1.0 for c in zip(*X)]
    Xs = [[(x[j] - mu[j]) / sd[j] for j in range(len(feat_names))] for x in X]
    w = [0.0] * len(feat_names)
    b0 = math.log(max(statistics.mean(y), 1e-6) /
                  max(1 - statistics.mean(y), 1e-6))
    n = len(rows)
    for _ in range(iters):
        gw = [0.0] * len(w)
        gb = 0.0
        for x, yi in zip(Xs, y):
            z = b0 + sum(wj * xj for wj, xj in zip(w, x))
            p = 1 / (1 + math.exp(-max(-30, min(30, z))))
            e = p - yi
            gb += e
            for j in range(len(w)):
                gw[j] += e * x[j]
        b0 -= lr * gb / n
        for j in range(len(w)):
            w[j] -= lr * (gw[j] / n + l2 * w[j] / n)
    return {"w": w, "b0": b0, "mu": mu, "sd": sd, "names": feat_names}


def logistic_score(model, r):
    z = model["b0"]
    for j, k in enumerate(model["names"]):
        z += model["w"][j] * (r["_feat"][k] / 100.0 - model["mu"][j]) / model["sd"][j]
    return z


# ---------- PL variants ----------
def pl_logloss_alpha(rows, score_of, temp, alpha=1.0, frame_bonus=None):
    """alpha: first-place power (nested). frame_bonus: {frame: pts} override."""
    ll = 0.0
    for r in rows:
        w = {}
        for b in r["boats"]:
            s = score_of(b)
            if frame_bonus is not None:
                s += frame_bonus[b["frame"]]
            w[b["frame"]] = math.exp((s - 50) / temp)
        a, bb, c = r["result"]["combo"]
        tot = sum(w.values())
        wa = {f: v ** alpha for f, v in w.items()}
        p = (wa[a] / sum(wa.values())) * (w[bb] / (tot - w[a])) * \
            (w[c] / (tot - w[a] - w[bb]))
        ll += math.log(max(p, 1e-12))
    return -ll / len(rows)


def fit_frame_bonus(rows, temp, pw, iters=200, lr=2.0):
    """Gradient fit of per-frame bonus (frame1 fixed 0 identifiability via
    centering each step)."""
    bonus = {f: U.PL_FRAME_C * (U.FRAME_SCORE[f] - 50) / 100 for f in range(1, 7)}

    def scores(r):
        return {b["frame"]: (1 - pw) * b["strength"] + pw * b["_player_adj"]
                + bonus[b["frame"]] for b in r["boats"]}

    for _ in range(iters):
        grad = {f: 0.0 for f in range(1, 7)}
        for r in rows:
            sc = scores(r)
            w = {f: math.exp((s - 50) / temp) for f, s in sc.items()}
            a, bb, c = r["result"]["combo"]
            # d loglik / d score_f via PL sequential softmax
            remaining = [1, 2, 3, 4, 5, 6]
            for pick in (a, bb, c):
                tot = sum(w[f] for f in remaining)
                for f in remaining:
                    grad[f] += ((1.0 if f == pick else 0.0) - w[f] / tot) / temp
                remaining.remove(pick)
        for f in range(1, 7):
            bonus[f] += lr * grad[f] / len(rows) * 10
        m = statistics.mean(bonus.values())
        for f in bonus:
            bonus[f] -= m
    return bonus


def fit_parts_pl(rows, temp, iters=150, lr=0.3, l2=0.5):
    """Refit boat_strength part weights (+player, +frame bonus scale) by PL
    log-likelihood. Parts are 0-100; score = sum(w_k*part_k)+..."""
    keys = ["nat_win", "nat_2", "loc_win", "loc_2", "class", "motor",
            "boat", "series"]
    w0 = {"nat_win": .28, "nat_2": .14, "loc_win": .14, "loc_2": .08,
          "class": .10, "motor": .10, "boat": .04, "series": .07}
    # current: strength=.95*ability-ish mix incl frame .05; PL adds frame_c
    w = {k: w0[k] / 0.95 * 0.85 for k in keys}
    w["player"] = 0.15
    frame_c = [40.0]

    def boat_score(b):
        s = sum(w[k] * b["_parts"][k] for k in keys)
        s += w["player"] * b["_player_adj"]
        s += frame_c[0] * (U.FRAME_SCORE[b["frame"]] - 50) / 100
        return s

    for _ in range(iters):
        gw = {k: 0.0 for k in list(keys) + ["player"]}
        gfc = 0.0
        for r in rows:
            sc = {b["frame"]: boat_score(b) for b in r["boats"]}
            wt = {f: math.exp((s - 50) / temp) for f, s in sc.items()}
            by = {b["frame"]: b for b in r["boats"]}
            remaining = [1, 2, 3, 4, 5, 6]
            for pick in r["result"]["combo"]:
                tot = sum(wt[f] for f in remaining)
                for f in remaining:
                    e = ((1.0 if f == pick else 0.0) - wt[f] / tot) / temp
                    for k in keys:
                        gw[k] += e * by[f]["_parts"][k]
                    gw["player"] += e * by[f]["_player_adj"]
                    gfc += e * (U.FRAME_SCORE[f] - 50) / 100
                remaining.remove(pick)
        n = len(rows)
        for k in gw:
            w[k] += lr * (gw[k] / n - l2 * (w[k] - (w0.get(k, 0.15))) / 10)
        frame_c[0] += lr * gfc / n * 5
    return w, frame_c[0], boat_score


# ---------- chu ticket variants ----------
def ranked(r, frames=None, key="strength"):
    bs = [b for b in r["boats"] if frames is None or b["frame"] in frames]
    return [b["frame"] for b in sorted(bs, key=lambda x: -x[key])]


def chu_variants(r):
    out = {}
    heads234 = ranked(r, (2, 3, 4))[:2]
    heads25 = ranked(r, (2, 3, 4, 5))[:2]
    heads26 = ranked(r, (2, 3, 4, 5, 6))[:2]
    heads3 = ranked(r, (2, 3, 4))[:3]

    def build(heads, n_h1x=3, n_hx1=2, n_1hx=1):
        t = []
        for h in heads:
            others = [f for f in ranked(r) if f not in (h, 1)]
            for x in others[:n_h1x]:
                t.append((h, 1, x))
            for x in others[:n_hx1]:
                t.append((h, x, 1))
            for x in others[:n_1hx]:
                t.append((1, h, x))
        return [list(x) for x in dict.fromkeys(t)]

    out["cur12"] = build(heads234)
    out["heads25_12"] = build(heads25)
    out["heads26_12"] = build(heads26)
    out["h1x4_14"] = build(heads234, n_h1x=4, n_hx1=2, n_1hx=1)
    out["hx1_1_10"] = build(heads234, n_h1x=3, n_hx1=1, n_1hx=1)
    out["in1head2_14"] = build(heads234, n_h1x=3, n_hx1=2, n_1hx=2)
    out["no1head_10"] = build(heads234, n_h1x=3, n_hx1=2, n_1hx=0)
    out["h1x2_hx1_2_10"] = build(heads234, n_h1x=2, n_hx1=2, n_1hx=1)
    # 3 heads, thinner: per head h-1-x(2)+h-x-1(1)+1-h-x(1)=4 -> 12
    out["heads3_12"] = build(heads3, n_h1x=2, n_hx1=1, n_1hx=1)
    # PL-probability top12 (current PL params)
    probs = U.pl_combo_probs({**r, "boats": [
        {**b, "player": {"starts": 99, "course": {}, "avg_st": None}}
        for b in r["boats"]]})
    # NOTE: player stub -> player_score 50 for all; ranking by strength+frame
    srt = sorted(probs.items(), key=lambda kv: -kv[1])
    out["pl_top12"] = [list(c) for c, _ in srt[:12]]
    out["pl_top12_no1head"] = [list(c) for c, _ in srt if c[0] != 1][:12]
    out["pl_top16"] = [list(c) for c, _ in srt[:16]]
    # strength-rank form: top3 strength box-ish permutations subset
    top3 = ranked(r)[:3]
    out["top3box6"] = [list(p) for p in itertools.permutations(top3)]
    return out


def ticket_eval(rows, variant):
    stake = ret = hits = 0
    for r in rows:
        tix = r["_chu_var"][variant]
        stake += len(tix) * 100
        if r["result"]["combo"] in tix:
            hits += 1
            ret += r["result"]["payout3"]
    return {"points": round(stake / 100 / len(rows), 1),
            "hit_rate": round(hits / len(rows) * 100, 1),
            "roi": round(ret / stake * 100, 1)}


def main():
    rows, missing = build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    print(f"rows={len(rows)} {dates[0]}..{dates[-1]} split={mid} "
          f"first={len(first)} second={len(second)} missing={missing}",
          flush=True)
    for r in rows:
        r["_feat"] = features(r)
    out = {"period": f"{dates[0]}..{dates[-1]}", "races": len(rows),
           "split_date": mid, "first_n": len(first), "second_n": len(second),
           "missing_cache": missing}

    # baseline current indices
    out["baseline"] = {}
    for key, tix in (("chu", "tickets_chu"), ("ana", "tickets_ana"),
                     ("are", "tickets_ana")):
        out["baseline"][key] = {
            lab: index_eval(sub, key, tix)["top20"]
            for lab, sub in (("first", first), ("second", second))}

    # 1) single-feature lifts
    feat_names = sorted(rows[0]["_feat"].keys())
    lifts = {}
    for name in feat_names:
        lifts[name] = {}
        for tgt in TARGETS:
            lifts[name][tgt] = {
                lab: top20_rate(sub, lambda r, n=name: r["_feat"][n], tgt)
                for lab, sub in (("first", first), ("second", second))}
    out["feature_lifts"] = lifts
    print("== feature lifts (top20 rate / lift) chu|ana|are, first->second ==")
    for name in feat_names:
        cells = []
        for tgt in ("chu", "ana", "are"):
            a = lifts[name][tgt]["first"]
            b = lifts[name][tgt]["second"]
            cells.append(f"{tgt}:{a[0]}({a[1]:+})->{b[0]}({b[1]:+})")
        print(f"{name:22s} " + "  ".join(cells))

    # 2) logistic per target: all features + selected subset
    selected = ["cur_in_weak", "v_low_30d", "v_man_exp", "a1_vs_outer_top",
                "std_small", "chall_ge_a1m3", "outer234_mean", "frame2_strong",
                "in_place2", "outer_a1_count", "motor_gap", "outer_good_motor",
                "a1_series_weak", "padj_gap", "race_no_late"]
    out["logistic"] = {}
    for tgt, cur_key in (("chu", "chu"), ("ana", "ana"), ("are", "are")):
        entry = {}
        for label, names in (("all", feat_names), ("selected", selected)):
            model = fit_logistic(first, names, tgt, l2=2.0)
            entry[label] = {
                lab: top20_rate(sub, lambda r, m=model: logistic_score(m, r),
                                tgt)
                for lab, sub in (("first", first), ("second", second))}
            entry[label]["coef"] = {k: round(model["w"][j], 3)
                                    for j, k in enumerate(names)}
            # blend with current index (z-scored on first)
            cur_first = [r["indices"][cur_key] for r in first]
            log_first = [logistic_score(model, r) for r in first]
            cm, cs = statistics.mean(cur_first), statistics.pstdev(cur_first)
            lm, ls = statistics.mean(log_first), statistics.pstdev(log_first)
            for wlog in (0.3, 0.5, 0.7):
                def blend(r, wlog=wlog, m=model):
                    return (wlog * (logistic_score(m, r) - lm) / ls
                            + (1 - wlog) * (r["indices"][cur_key] - cm) / cs)
                entry[f"{label}_blend{int(wlog*100)}"] = {
                    lab: top20_rate(sub, blend, tgt)
                    for lab, sub in (("first", first), ("second", second))}
        entry["current"] = {
            lab: top20_rate(sub, lambda r, k=cur_key: r["indices"][k], tgt)
            for lab, sub in (("first", first), ("second", second))}
        out["logistic"][tgt] = entry
        print(f"logistic {tgt}: current {entry['current']} "
              f"selected {entry['selected']['first']}->{entry['selected']['second']} "
              f"blend50 {entry['selected_blend50']['first']}->{entry['selected_blend50']['second']} "
              f"all {entry['all']['first']}->{entry['all']['second']}")

    # venue-rate window swap inside current formula (chu/are/ana)
    def indices_with_venue(r, venue_low):
        comp = dict(r["_comp"])
        # recompute components needing outer etc from features approx:
        by = {b["frame"]: b for b in r["boats"]}
        ab = {f: by[f]["ability"] for f in range(1, 7)}
        outer = [ab[i] for i in range(2, 7)]
        outer_strong = U.norm(sum(sorted(outer, reverse=True)[:2]) / 2, 40, 75)
        outer234 = U.norm(sum(sorted([ab[2], ab[3], ab[4]], reverse=True)[:2]) / 2, 40, 75)
        outer456 = U.norm(max(ab[4], ab[5], ab[6]), 35, 70)
        in_place = U.norm(ab[1], 30, 60)
        are = (.40 * comp["in_weak"] + .25 * outer_strong + .30 * venue_low
               + .15 * comp["gap_small"] + .10 * comp["challengers"]) / 1.20
        chu = (.30 * outer234 + .35 * comp["in_weak"] + .30 * venue_low
               + .15 * comp["gap_small"] + .10 * in_place) / 1.20
        ana = (.35 * comp["in_weak"] + .25 * outer_strong + .20 * venue_low
               + .10 * comp["gap_small"] + .10 * outer456)
        return {"are": are, "chu": chu, "ana": ana}

    out["venue_swap"] = {}
    for vname in ("cur_venue_low", "v_low_shrunk100", "v_low_14d", "v_low_30d"):
        entry = {}
        for tgt in ("chu", "ana", "are"):
            entry[tgt] = {
                lab: top20_rate(
                    sub,
                    lambda r, v=vname, t=tgt: indices_with_venue(
                        r, r["_feat"][v])[t], tgt)
                for lab, sub in (("first", first), ("second", second))}
        out["venue_swap"][vname] = entry
        print(f"venue_swap {vname}: " +
              " ".join(f"{t}:{entry[t]['first']}->{entry[t]['second']}"
                       for t in entry))

    # 3) PL calibration improvements
    def cur_score(pw):
        return lambda b: (1 - pw) * b["strength"] + pw * b["_player_adj"] \
            + U.PL_FRAME_C * (U.FRAME_SCORE[b["frame"]] - 50) / 100

    grid = []
    for temp in (16, 18, 20, 22, 24, 26, 28, 32):
        for pw in (0.10, 0.15, 0.20, 0.25, 0.30):
            ll1 = pl_logloss_alpha(first, cur_score(pw), temp)
            grid.append((ll1, temp, pw))
    grid.sort()
    out["pl_grid_top"] = [
        {"temp": t, "player_w": pw, "ll_first": round(ll, 4),
         "ll_second": round(pl_logloss_alpha(second, cur_score(pw), t), 4)}
        for ll, t, pw in grid[:6]]
    print("pl grid top:", out["pl_grid_top"])
    _, bt, bpw = grid[0]
    # alpha (first-place power) at best and at current params
    out["pl_alpha"] = {}
    for label, temp, pw in (("current_t24_pw15", 24, 0.15),
                            ("best_grid", bt, bpw)):
        entry = {}
        for alpha in (0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.5):
            entry[str(alpha)] = {
                "first": round(pl_logloss_alpha(first, cur_score(pw), temp,
                                                alpha), 4),
                "second": round(pl_logloss_alpha(second, cur_score(pw), temp,
                                                 alpha), 4)}
        out["pl_alpha"][label] = entry
        print(f"pl alpha {label}: {entry}")
    # per-frame bonus fit
    bonus = fit_frame_bonus(first, bt, bpw)

    def bonus_score(b):
        return (1 - bpw) * b["strength"] + bpw * b["_player_adj"] \
            + bonus[b["frame"]]

    out["pl_frame_bonus"] = {
        "bonus": {str(k): round(v, 1) for k, v in bonus.items()},
        "ll_first": round(pl_logloss_alpha(first, bonus_score, bt), 4),
        "ll_second": round(pl_logloss_alpha(second, bonus_score, bt), 4),
        "ll_first_base": round(pl_logloss_alpha(first, cur_score(bpw), bt), 4),
        "ll_second_base": round(pl_logloss_alpha(second, cur_score(bpw), bt), 4),
    }
    print("pl frame bonus:", out["pl_frame_bonus"])
    # strength parts refit
    pwts, pfc, part_score = fit_parts_pl(first, bt)
    out["pl_parts_refit"] = {
        "weights": {k: round(v, 3) for k, v in pwts.items()},
        "frame_c": round(pfc, 1),
        "ll_first": round(pl_logloss_alpha(first, part_score, bt), 4),
        "ll_second": round(pl_logloss_alpha(second, part_score, bt), 4),
    }
    print("pl parts refit:", out["pl_parts_refit"])
    # calibration: current vs best-grid vs alpha-best vs frame-bonus
    # calibration() takes score_of+temp with plain PL; alpha not supported,
    # so report win-bin MAE for plain variants.
    def win_mae(cal):
        bins = cal["win_bins"]
        return round(sum(abs(b["pred_pct"] - b["actual_pct"]) * b["n"]
                         for b in bins) / sum(b["n"] for b in bins), 2)

    out["calibration_second"] = {}
    for label, score_of, temp in (
            ("current_t24_pw15", cur_score(0.15), 24),
            ("best_grid", cur_score(bpw), bt),
            ("frame_bonus", bonus_score, bt),
            ("parts_refit", part_score, bt)):
        cal = calibration(second, score_of, temp)
        cal["win_bin_mae_pct"] = win_mae(cal)
        out["calibration_second"][label] = cal
        print(f"calibration {label}: brier={cal['brier_win']} "
              f"winMAE={cal['win_bin_mae_pct']} bins=" +
              " ".join(f"{b['pred_pct']}->{b['actual_pct']}"
                       for b in cal["win_bins"]))

    # 4) chu ticket variants on chu-index top20 and all races
    for r in rows:
        r["_chu_var"] = chu_variants(r)
    out["chu_tickets"] = {}
    for label, sub_all in (("first", first), ("second", second)):
        srt = sorted(sub_all, key=lambda r: -r["indices"]["chu"])
        top = srt[:len(sub_all) // 5]
        out["chu_tickets"][label] = {}
        for vname in rows[0]["_chu_var"]:
            out["chu_tickets"][label][vname] = {
                "top20": ticket_eval(top, vname),
                "all": ticket_eval(sub_all, vname)}
    print("== chu tickets (top20 ROI/hit, all ROI) first -> second ==")
    for vname in rows[0]["_chu_var"]:
        a = out["chu_tickets"]["first"][vname]
        b = out["chu_tickets"]["second"][vname]
        print(f"{vname:18s} pts={a['top20']['points']} "
              f"top20 roi {a['top20']['roi']}->{b['top20']['roi']} "
              f"hit {a['top20']['hit_rate']}->{b['top20']['hit_rate']} "
              f"all roi {a['all']['roi']}->{b['all']['roi']}")

    # 5) post_log summary
    log_path = ROOT / "data" / "post_log.jsonl"
    entries = [json.loads(l) for l in log_path.read_text().splitlines() if l]
    from collections import Counter
    out["post_log"] = {
        "total": len(entries),
        "by_kind": dict(Counter(e.get("kind") for e in entries)),
        "dates": sorted({e.get("date") for e in entries}),
        "venues": sorted({e.get("venue") for e in entries}),
        "wind_kinds": dict(Counter((e.get("weather") or {}).get("wind_kind")
                                   for e in entries)),
        "odds_entries_with_myomi": sum(
            1 for e in entries if e.get("kind") == "odds"),
    }
    print("post_log:", out["post_log"])

    (ROOT / "output" / "validation_v4.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote output/validation_v4.json")


if __name__ == "__main__":
    main()
