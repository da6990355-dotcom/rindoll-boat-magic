#!/usr/bin/env python3
"""Joint PL fit (temp x frame bonus x player weight) + index weight variants,
on cached 90d history. Fit/select on first half, confirm on second."""
import datetime as dt
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U
from validate_v3 import (HIST_START, HIST_DAYS, WARMUP, player_adj,
                         indices_from_abilities, index_eval, calibration)


def build_rows():
    hist_days = [HIST_START + dt.timedelta(days=i) for i in range(HIST_DAYS)]
    player_days = [HIST_START - dt.timedelta(days=60 - i) for i in range(60)]
    details = {}
    for d in player_days + hist_days:
        p, _ = U.fetch_one("K", d)
        if p:
            details[d] = U.parse_result_details(U.read_lzh_text(p))
    venue_stats = defaultdict(lambda: [0, 0])
    rows = []
    for i, d in enumerate(hist_days):
        prior = []
        for k in range(1, 61):
            prior.extend(details.get(d - dt.timedelta(days=k), []))
        pstats = U.build_player_stats(prior)
        pb, _ = U.fetch_one("B", d)
        pk, _ = U.fetch_one("K", d)
        if not pb or not pk:
            continue
        programs = U.parse_program(U.read_lzh_text(pb), d)[0]
        results = U.parse_results(U.read_lzh_text(pk), d)
        for race in programs:
            if sorted(b["frame"] for b in race["boats"]) != [1, 2, 3, 4, 5, 6]:
                continue
            w, n = venue_stats[race["venue_code"]]
            rate = (w + 0.55 * 30) / (n + 30) if n < 30 else w / n
            U.race_indices(race, rate, n)
            race["tickets_chu"] = U.tickets_chu(race)
            race["tickets_ana"] = U.tickets_ana(race)
            race["date"] = str(d)
            for b in race["boats"]:
                b["_player_adj"] = player_adj(b, pstats)
            res = results.get((race["venue_code"], race["race_no"]))
            if res and i >= WARMUP:
                race["result"] = res
                rows.append(race)
        for (code, rn), res in results.items():
            venue_stats[code][1] += 1
            if res["combo"][0] == 1:
                venue_stats[code][0] += 1
    return rows


def logloss_fast(rows, temp, frame_c, player_w):
    ll = 0.0
    for r in rows:
        w = {}
        for b in r["boats"]:
            score = (1 - player_w) * b["strength"] + player_w * b["_player_adj"] \
                + frame_c * (U.FRAME_SCORE[b["frame"]] - 50) / 100
            w[b["frame"]] = math.exp((score - 50) / temp)
        a, b_, c = r["result"]["combo"]
        total = sum(w.values())
        p = (w[a] / total) * (w[b_] / (total - w[a])) * (w[c] / (total - w[a] - w[b_]))
        ll += math.log(max(p, 1e-12))
    return -ll / len(rows)


def main():
    rows = build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    print(f"rows={len(rows)} split={mid} first={len(first)} second={len(second)}", flush=True)

    grid = []
    for temp in [8, 10, 12, 14, 16, 18, 20, 24]:
        for frame_c in [20, 30, 40, 50, 60, 75, 90]:
            for pw in [0.0, 0.10, 0.15, 0.20]:
                ll = logloss_fast(first, temp, frame_c, pw)
                grid.append((ll, temp, frame_c, pw))
    grid.sort()
    out = {"grid_top8": [{"temp": t, "frame_c": c, "player_w": pw,
                          "logloss_first": round(ll, 4),
                          "logloss_second": round(logloss_fast(second, t, c, pw), 4)}
                         for ll, t, c, pw in grid[:8]]}
    ll, t, c, pw = grid[0]
    out["best"] = {"temp": t, "frame_c": c, "player_w": pw,
                   "logloss_first": round(ll, 4),
                   "logloss_second": round(logloss_fast(second, t, c, pw), 4)}
    # reference points
    out["reference"] = {
        "strength_only_temp24": {
            "first": round(logloss_fast(first, 24, 0, 0.0), 4),
            "second": round(logloss_fast(second, 24, 0, 0.0), 4)},
        "no_player_best_frame": None,
    }
    sub = [g for g in grid if g[3] == 0.0]
    sub.sort()
    out["reference"]["no_player_best_frame"] = {
        "temp": sub[0][1], "frame_c": sub[0][2],
        "first": round(sub[0][0], 4),
        "second": round(logloss_fast(second, sub[0][1], sub[0][2], 0.0), 4)}

    def score_of(b, t=t, c=c, pw=pw):
        return (1 - pw) * b["strength"] + pw * b["_player_adj"] \
            + c * (U.FRAME_SCORE[b["frame"]] - 50) / 100
    out["calibration_second_best"] = calibration(second, score_of, t)

    # index weight variants incl. combinations
    variants = {
        "base": None,
        "in_weak_strong": {"chu": {"in_weak": .35}, "ana": {"in_weak": .45},
                           "are": {"in_weak": .40}},
        "in_weak_mid": {"chu": {"in_weak": .30}, "ana": {"in_weak": .40},
                        "are": {"in_weak": .35}},
        "in_weak+venue": {"chu": {"in_weak": .35, "venue_low": .30},
                          "ana": {"in_weak": .45, "venue_low": .30},
                          "are": {"in_weak": .40, "venue_low": .30}},
        "venue_strong": {"chu": {"venue_low": .30}, "ana": {"venue_low": .30},
                         "are": {"venue_low": .30}},
    }
    wv = {}
    for name, wts in variants.items():
        entry = {}
        for label, sub_rows in [("first", first), ("second", second)]:
            for r in sub_rows:
                r["_idx_w"] = indices_from_abilities(r, lambda b: b["ability"], wts)
            chu = index_eval(sub_rows, "chu", "tickets_chu", "_idx_w")
            ana = index_eval(sub_rows, "ana", "tickets_ana", "_idx_w")
            are = index_eval(sub_rows, "are", "tickets_ana", "_idx_w")
            entry[label] = {
                "chu_top20_rate": chu["top20"]["chu_rate"], "chu_roi": chu["top20"]["roi"],
                "ana_top20_rate": ana["top20"]["manshu_rate"], "ana_roi": ana["top20"]["roi"],
                "are_top20_rate": are["top20"]["are_rate"],
                "lift_sum": round(chu["top20"]["chu_rate"] - chu["all"]["chu_rate"] +
                                  ana["top20"]["manshu_rate"] - ana["all"]["manshu_rate"], 1)}
        wv[name] = entry
    out["weight_variants"] = wv
    print(json.dumps(out, ensure_ascii=False, indent=1))
    (Path(__file__).resolve().parent.parent / "output" / "pl_fit.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
