#!/usr/bin/env python3
"""v3 validation: 90-day backtest, split-half reproducibility, Plackett-Luce
probability calibration, player-feature strength variant, index weight variants.

History: 2026-09-21..2026-12-19 (90d), venue warmup 10d -> eval 80d.
Player stats: rolling prior-60d K detail (fetches K from 2026-07-23).
All scoring uses only prior data (venue rate expanding, player stats prior).
Writes output/validation_v3.json. Does NOT touch public/data.json.
"""
import datetime as dt
import itertools
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U

ROOT = Path(__file__).resolve().parent.parent
HIST_START = dt.date(2026, 9, 21)
HIST_DAYS = 90
WARMUP = 10


def build_rows():
    hist_days = [HIST_START + dt.timedelta(days=i) for i in range(HIST_DAYS)]
    player_days = [HIST_START - dt.timedelta(days=60 - i) for i in range(60)]
    jobs = [("B", d) for d in hist_days] + [("K", d) for d in player_days + hist_days]
    fetched = U.fetch_many(jobs)
    failures = [f"{k} {d}: {note}" for (k, d), (p, note) in fetched.items() if p is None]
    print("fetch failures:", failures, flush=True)

    programs, results, details_by_day = {}, {}, {}
    for d in hist_days:
        p, _ = fetched[("B", d)]
        if p:
            programs[d] = U.parse_program(U.read_lzh_text(p), d)[0]
    for d in player_days + hist_days:
        p, _ = fetched[("K", d)]
        if p:
            if d in hist_days:
                results[d] = U.parse_results(U.read_lzh_text(p), d)
            details_by_day[d] = U.parse_result_details(U.read_lzh_text(p))

    venue_stats = defaultdict(lambda: [0, 0])

    def venue_rate(code):
        w, n = venue_stats[code]
        if n < 30:
            return (w + 0.55 * 30) / (n + 30), n
        return w / n, n

    rows = []
    for i, d in enumerate(hist_days):
        # player stats: prior 60 days only
        prior = []
        for k in range(1, 61):
            prior.extend(details_by_day.get(d - dt.timedelta(days=k), []))
        pstats = U.build_player_stats(prior)
        day_results = results.get(d, {})
        for race in programs.get(d, []):
            if sorted(b["frame"] for b in race["boats"]) != [1, 2, 3, 4, 5, 6]:
                continue  # 5艇立て等は指数計算対象外
            rate, n = venue_rate(race["venue_code"])
            U.race_indices(race, rate, n)
            race["tickets_chu"] = U.tickets_chu(race)
            race["tickets_ana"] = U.tickets_ana(race)
            race["date"] = str(d)
            # player-feature adjusted strength (variants computed later)
            for b in race["boats"]:
                b["_player_adj"] = player_adj(b, pstats)
            res = day_results.get((race["venue_code"], race["race_no"]))
            if res and len(race["boats"]) == 6 and i >= WARMUP:
                race["result"] = res
                rows.append(race)
        for (code, rn), res in day_results.items():
            venue_stats[code][1] += 1
            if res["combo"][0] == 1:
                venue_stats[code][0] += 1
        print(f"  {d} rows={len(rows)}", flush=True)
    return rows, failures


def player_adj(b, pstats):
    """0-100 score from course record (shrunk top3 rate) + avg ST. Neutral 50
    when no/insufficient data."""
    s = pstats.get(b["reg_no"])
    if not s or s["starts"] < 5:
        return 50.0
    c = s["course"].get(b["frame"], {"n": 0, "top3": 0})
    shrunk_top3 = (c["top3"] + 0.35 * 10) / (c["n"] + 10) * 100
    course_score = U.norm(shrunk_top3, 15, 75)
    if s["st_n"] >= 5:
        avg_st = s["st_sum"] / s["st_n"]
        st_score = U.clamp((0.20 - avg_st) * 1000)
    else:
        st_score = 50.0
    return round(0.6 * course_score + 0.4 * st_score, 1)


# ---------- index evaluation ----------
def band_stats(sub, ticket_key):
    n = len(sub)
    if not n:
        return {"n": 0}
    chu = sum(1 for r in sub if 2000 <= r["result"]["payout3"] <= 9990)
    man = sum(1 for r in sub if r["result"]["payout3"] >= 10000)
    are = sum(1 for r in sub if r["result"]["payout3"] >= 2000)
    stake = sum(len(r[ticket_key]) * 100 for r in sub)
    ret = sum(r["result"]["payout3"] for r in sub
              if r["result"]["combo"] in r[ticket_key])
    return {"n": n, "chu_rate": round(chu / n * 100, 1),
            "manshu_rate": round(man / n * 100, 1),
            "are_rate": round(are / n * 100, 1),
            "roi": round(ret / stake * 100, 1)}


def index_eval(rows, key, ticket_key, indices_key="indices"):
    srt = sorted(rows, key=lambda r: -r[indices_key][key])
    n = len(rows)
    quint = [band_stats(srt[i * n // 5:(i + 1) * n // 5], ticket_key) for i in range(5)]
    return {"all": band_stats(rows, ticket_key),
            "top20": band_stats(srt[:n // 5], ticket_key),
            "top10": band_stats(srt[:n // 10], ticket_key),
            "bottom20": band_stats(srt[-n // 5:], ticket_key),
            "quintile_band_rates": [
                q["chu_rate"] if key == "chu" else
                q["manshu_rate"] if key == "ana" else q["are_rate"] for q in quint]}


def indices_from_abilities(race, ability_of, weights=None):
    """Replica of update.race_indices formulas with optional weight overrides.
    weights: dict like {'chu': {'outer234':.3,...}} partial overrides, renormalized."""
    by = {b["frame"]: ability_of(b) for b in race["boats"]}
    a1 = by[1]
    outer = [by[i] for i in range(2, 7)]
    comp = {
        "in_weak": U.norm(65 - a1, 0, 30),
        "outer_strong": U.norm(sum(sorted(outer, reverse=True)[:2]) / 2, 40, 75),
        "outer234": U.norm(sum(sorted([by[i] for i in (2, 3, 4)], reverse=True)[:2]) / 2, 40, 75),
        "outer456": U.norm(max(by[i] for i in (4, 5, 6)), 35, 70),
        "venue_low": U.norm(65 - race["venue_in_rate"], 0, 30),
        "gap_small": U.norm(35 - (max(by.values()) - min(by.values())), 0, 25),
        "challengers": sum(1 for x in outer if x >= a1 - 5) / 5 * 100,
        "in_place": U.norm(a1, 30, 60),
    }
    base = {
        "are": {"in_weak": .30, "outer_strong": .25, "venue_low": .20,
                "gap_small": .15, "challengers": .10},
        "chu": {"outer234": .30, "in_weak": .25, "venue_low": .20,
                "gap_small": .15, "in_place": .10},
        "ana": {"in_weak": .35, "outer_strong": .25, "venue_low": .20,
                "gap_small": .10, "outer456": .10},
    }
    out = {}
    for k, w in base.items():
        w = dict(w)
        if weights and k in weights:
            w.update(weights[k])
        tot = sum(w.values())
        out[k] = round(U.clamp(sum(comp[c] * v for c, v in w.items()) / tot), 1)
    return out


# ---------- Plackett-Luce ----------
def pl_probs(scores, temp):
    """scores: {frame: strength-like}. Returns {combo tuple: prob} for top3."""
    w = {f: math.exp((s - 50) / temp) for f, s in scores.items()}
    total = sum(w.values())
    probs = {}
    for a, b, c in itertools.permutations(sorted(w), 3):
        probs[(a, b, c)] = (w[a] / total) * (w[b] / (total - w[a])) * \
                           (w[c] / (total - w[a] - w[b]))
    return probs


def pl_logloss(rows, score_of, temp):
    ll = 0.0
    for r in rows:
        probs = pl_probs({b["frame"]: score_of(b) for b in r["boats"]}, temp)
        ll += math.log(max(probs[tuple(r["result"]["combo"])], 1e-12))
    return -ll / len(rows)


def calibration(rows, score_of, temp):
    """Predicted win prob (per boat) bins vs actual; combo prob bins vs hit."""
    win_bins = defaultdict(lambda: [0, 0, 0.0])   # bin -> n, wins, pred sum
    combo_bins = defaultdict(lambda: [0, 0, 0.0])
    brier = 0.0
    for r in rows:
        probs = pl_probs({b["frame"]: score_of(b) for b in r["boats"]}, temp)
        win_p = defaultdict(float)
        for (a, b, c), p in probs.items():
            win_p[a] += p
        winner = r["result"]["combo"][0]
        for f in range(1, 7):
            p = win_p[f]
            bn = min(int(p * 10), 9)
            win_bins[bn][0] += 1
            win_bins[bn][1] += 1 if f == winner else 0
            win_bins[bn][2] += p
            brier += (p - (1 if f == winner else 0)) ** 2
        # combo calibration: predicted prob of each of top-10 combos? Use all
        # combos binned by predicted prob; hit = actual combo.
        actual = tuple(r["result"]["combo"])
        for combo, p in probs.items():
            bn = 0 if p < 0.005 else 1 if p < 0.01 else 2 if p < 0.02 else \
                 3 if p < 0.04 else 4 if p < 0.08 else 5
            combo_bins[bn][0] += 1
            combo_bins[bn][1] += 1 if combo == actual else 0
            combo_bins[bn][2] += p
    return {
        "brier_win": round(brier / (len(rows) * 6), 4),
        "win_bins": [{"bin": f"{k*10}-{(k+1)*10}%", "n": v[0],
                      "pred_pct": round(v[2] / v[0] * 100, 1),
                      "actual_pct": round(v[1] / v[0] * 100, 1)}
                     for k, v in sorted(win_bins.items()) if v[0] >= 50],
        "combo_bins": [{"bin": ["<0.5%", "0.5-1%", "1-2%", "2-4%", "4-8%", "8%+"][k],
                        "n": v[0], "pred_pct": round(v[2] / v[0] * 100, 2),
                        "actual_pct": round(v[1] / v[0] * 100, 2)}
                       for k, v in sorted(combo_bins.items())],
    }


def main():
    rows, failures = build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    print(f"eval rows={len(rows)} {dates[0]}..{dates[-1]} split at {mid} "
          f"first={len(first)} second={len(second)}", flush=True)
    out = {"period": f"{dates[0]}..{dates[-1]}", "races": len(rows),
           "split_date": mid, "first_n": len(first), "second_n": len(second),
           "fetch_failures": failures}

    # 1) index reproducibility
    for label, sub in [("all", rows), ("first", first), ("second", second)]:
        out[f"indices_{label}"] = {
            "chu": index_eval(sub, "chu", "tickets_chu"),
            "ana": index_eval(sub, "ana", "tickets_ana"),
            "are": index_eval(sub, "are", "tickets_ana"),
        }

    # 2) PL temperature fit on first half, evaluate second
    temps = [6, 8, 10, 12, 14, 16, 18, 20, 24, 28, 34, 40]
    fit = {t: round(pl_logloss(first, lambda b: b["strength"], t), 4) for t in temps}
    best_t = min(fit, key=fit.get)
    out["pl"] = {"temp_fit_first": fit, "best_temp": best_t,
                 "logloss_first": fit[best_t],
                 "logloss_second": round(pl_logloss(second, lambda b: b["strength"], best_t), 4),
                 "logloss_uniform": round(math.log(120), 4),
                 "calibration_second": calibration(second, lambda b: b["strength"], best_t)}
    # frame bonus variant: strength + c*(FRAME_SCORE-50)/100
    frame_variants = {}
    for c in [0, 5, 10, 15, 20]:
        f = lambda b, c=c: b["strength"] + c * (U.FRAME_SCORE[b["frame"]] - 50) / 100
        frame_variants[str(c)] = {
            "first": round(pl_logloss(first, f, best_t), 4),
            "second": round(pl_logloss(second, f, best_t), 4)}
    out["pl"]["frame_bonus_variants"] = frame_variants

    # 3) player-feature strength variants
    player_variants = {}
    for w in [0.0, 0.05, 0.10, 0.15, 0.20]:
        def score_of(b, w=w):
            return (1 - w) * b["strength"] + w * b["_player_adj"]
        entry = {"logloss_first": round(pl_logloss(first, score_of, best_t), 4),
                 "logloss_second": round(pl_logloss(second, score_of, best_t), 4)}
        # index/ticket effect on second half
        for r in second:
            for b in r["boats"]:
                b["_s_var"] = score_of(b)
                b["_a_var"] = (b["_s_var"] - .05 * U.FRAME_SCORE[b["frame"]]) / .95
            r["_idx_var"] = indices_from_abilities(r, lambda b: b["_a_var"])
            r["_tix_chu_var"] = U.tickets_chu(r, key="_s_var")
            r["_tix_ana_var"] = U.tickets_ana(r, key="_s_var")
        entry["chu_second"] = index_eval(second, "chu", "_tix_chu_var", "_idx_var")["top20"]
        entry["ana_second"] = index_eval(second, "ana", "_tix_ana_var", "_idx_var")["top20"]
        player_variants[str(w)] = entry
    out["player_variants"] = player_variants

    # 4) index weight variants (select on first, confirm on second)
    weight_variants = {
        "base": None,
        "venue_low_half": {"chu": {"venue_low": .10}, "ana": {"venue_low": .10},
                           "are": {"venue_low": .10}},
        "venue_low_strong": {"chu": {"venue_low": .30}, "ana": {"venue_low": .30},
                             "are": {"venue_low": .30}},
        "in_weak_strong": {"chu": {"in_weak": .35}, "ana": {"in_weak": .45},
                           "are": {"in_weak": .40}},
        "gap_small_strong": {"chu": {"gap_small": .25}, "ana": {"gap_small": .20},
                             "are": {"gap_small": .25}},
        "outer_strong": {"chu": {"outer234": .40}, "ana": {"outer_strong": .35},
                         "are": {"outer_strong": .35}},
    }
    wv_out = {}
    for name, wts in weight_variants.items():
        entry = {}
        for label, sub in [("first", first), ("second", second)]:
            for r in sub:
                r["_idx_w"] = indices_from_abilities(r, lambda b: b["ability"], wts)
            chu = index_eval(sub, "chu", "tickets_chu", "_idx_w")
            ana = index_eval(sub, "ana", "tickets_ana", "_idx_w")
            entry[label] = {
                "chu_top20_rate": chu["top20"]["chu_rate"],
                "chu_top20_roi": chu["top20"]["roi"],
                "ana_top20_rate": ana["top20"]["manshu_rate"],
                "ana_top20_roi": ana["top20"]["roi"],
                "lift_sum": round(chu["top20"]["chu_rate"] - chu["all"]["chu_rate"] +
                                  ana["top20"]["manshu_rate"] - ana["all"]["manshu_rate"], 1)}
        wv_out[name] = entry
    out["weight_variants"] = wv_out

    (ROOT / "output").mkdir(exist_ok=True)
    (ROOT / "output" / "validation_v3.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
