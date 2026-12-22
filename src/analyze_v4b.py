#!/usr/bin/env python3
"""v4 stage-2: confirm stage-1 candidates, tune regularization, combine
PL improvements (alpha x frame bonus x temp/player_w), constrained parts
refit, chu tickets on new-index top20, reverse-split stability.
Cache-only (via analyze_v4 guard). Writes output/validation_v4b.json."""
import itertools
import json
import math
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U
import analyze_v4 as A
from validate_v3 import calibration, band_stats

ROOT = Path(__file__).resolve().parent.parent
SELECTED = ["cur_in_weak", "v_low_30d", "v_man_exp", "a1_vs_outer_top",
            "std_small", "chall_ge_a1m3", "outer234_mean", "frame2_strong",
            "in_place2", "outer_a1_count", "motor_gap", "outer_good_motor",
            "a1_series_weak", "padj_gap", "race_no_late"]
# pruned: drop weak/unstable single-lift features, keep interpretable core
PRUNED = ["cur_in_weak", "cur_venue_low", "a1_vs_outer_mean",
          "chall_ge_a1m3", "a1_class_weak", "a1_series_weak",
          "padj_a1_weak", "padj_gap", "v_are_exp", "in_place2",
          "motor_gap", "outer_a1_count"]


def quintiles(rows, score_of, tgt):
    srt = sorted(rows, key=lambda r: -score_of(r))
    n = len(rows)
    return [round(sum(1 for r in srt[i * n // 5:(i + 1) * n // 5]
                      if A.TARGETS[tgt](r)) / (n // 5) * 100, 1)
            for i in range(5)]


def main():
    rows, missing = A.build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    for r in rows:
        r["_feat"] = A.features(r)
        r["_chu_var"] = A.chu_variants(r)
    print(f"rows={len(rows)} split={mid}", flush=True)
    out = {"split_date": mid, "first_n": len(first), "second_n": len(second)}

    # --- logistic tuning ---
    feat_names = sorted(rows[0]["_feat"].keys())
    out["logistic_tuning"] = {}
    models = {}
    for tgt in ("chu", "ana", "are"):
        entry = {"current": {
            lab: A.top20_rate(sub, lambda r, k=tgt: r["indices"][k], tgt)
            for lab, sub in (("first", first), ("second", second))}}
        for label, names in (("selected", SELECTED), ("pruned", PRUNED),
                             ("all", feat_names)):
            for l2 in (0.5, 2.0, 10.0, 50.0):
                m = A.fit_logistic(first, names, tgt, l2=l2)
                entry[f"{label}_l2_{l2}"] = {
                    lab: A.top20_rate(
                        sub, lambda r, m=m: A.logistic_score(m, r), tgt)
                    for lab, sub in (("first", first), ("second", second))}
                if l2 == 10.0:
                    models[(tgt, label)] = m
        # reverse split stability for pruned l2=10
        m_rev = A.fit_logistic(second, PRUNED, tgt, l2=10.0)
        entry["pruned_reverse"] = {
            "second_fit": A.top20_rate(
                second, lambda r: A.logistic_score(m_rev, r), tgt),
            "first_eval": A.top20_rate(
                first, lambda r: A.logistic_score(m_rev, r), tgt)}
        out["logistic_tuning"][tgt] = entry
        print(tgt, "current", entry["current"],
              {k: (v["first"], v["second"]) for k, v in entry.items()
               if k != "current" and "reverse" not in k},
              "reverse", entry["pruned_reverse"])

    for tgt in ("chu", "ana", "are"):
        for label in ("selected", "pruned", "all"):
            m = models[(tgt, label)]
            print(f"coef {tgt}/{label}:",
                  {k: round(m["w"][j], 2) for j, k in enumerate(m["names"])})
            out.setdefault("coef", {})[f"{tgt}_{label}"] = {
                k: round(m["w"][j], 4) for j, k in enumerate(m["names"])}
            out["coef"][f"{tgt}_{label}_meta"] = {
                "b0": round(m["b0"], 4),
                "mu": [round(x, 4) for x in m["mu"]],
                "sd": [round(x, 4) for x in m["sd"]],
                "names": m["names"]}
        m = models[(tgt, "pruned")]
        out.setdefault("quintiles_second", {})[tgt] = {
            "current": quintiles(second, lambda r, k=tgt: r["indices"][k], tgt),
            "pruned_logistic": quintiles(
                second, lambda r, m=m: A.logistic_score(m, r), tgt)}
        print("quintiles2nd", tgt, out["quintiles_second"][tgt])

    # chu tickets on logistic-pruned top20 vs current top20
    m_chu = models[("chu", "pruned")]
    out["chu_tickets_newindex"] = {}
    for lab, sub in (("first", first), ("second", second)):
        for idx_label, key in (("current_idx", None), ("logistic_idx", m_chu)):
            if key is None:
                srt = sorted(sub, key=lambda r: -r["indices"]["chu"])
            else:
                srt = sorted(sub, key=lambda r: -A.logistic_score(key, r))
            top = srt[:len(sub) // 5]
            out["chu_tickets_newindex"].setdefault(lab, {})[idx_label] = {
                v: A.ticket_eval(top, v)
                for v in ("cur12", "heads3_12", "pl_top12", "hx1_1_10",
                           "h1x4_14")}
    print("chu tickets newindex:",
          json.dumps(out["chu_tickets_newindex"], ensure_ascii=False))

    # --- PL combined improvements ---
    def make_score(pw, bonus=None):
        def f(b):
            s = (1 - pw) * b["strength"] + pw * b["_player_adj"]
            if bonus is not None:
                s += bonus[b["frame"]]
            else:
                s += U.PL_FRAME_C * (U.FRAME_SCORE[b["frame"]] - 50) / 100
            return s
        return f

    out["pl_combined"] = {}
    # coordinate: alpha grid with frame bonus refit at temp24 pw.25
    bonus = A.fit_frame_bonus(first, 24, 0.25)
    for alpha in (1.0, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8):
        out["pl_combined"][f"bonus_alpha{alpha}"] = {
            "first": round(A.pl_logloss_alpha(
                first, make_score(0.25, bonus), 24, alpha), 4),
            "second": round(A.pl_logloss_alpha(
                second, make_score(0.25, bonus), 24, alpha), 4)}
    # temp/pw refit with bonus+alpha1.4 (bonus refit per temp is costly;
    # reuse bonus, note approximation)
    for temp in (20, 22, 24, 26, 28):
        for pw in (0.15, 0.25, 0.35):
            out["pl_combined"][f"bonus_a1.4_t{temp}_pw{pw}"] = {
                "first": round(A.pl_logloss_alpha(
                    first, make_score(pw, bonus), temp, 1.4), 4),
                "second": round(A.pl_logloss_alpha(
                    second, make_score(pw, bonus), temp, 1.4), 4)}
    out["pl_combined"]["bonus"] = {str(k): round(v, 1)
                                   for k, v in bonus.items()}
    # reverse: fit bonus on second, eval first (alpha 1.4)
    bonus_rev = A.fit_frame_bonus(second, 24, 0.25)
    out["pl_combined"]["bonus_reverse"] = {
        "bonus": {str(k): round(v, 1) for k, v in bonus_rev.items()},
        "second_fit": round(A.pl_logloss_alpha(
            second, make_score(0.25, bonus_rev), 24, 1.4), 4),
        "first_eval": round(A.pl_logloss_alpha(
            first, make_score(0.25, bonus_rev), 24, 1.4), 4)}
    print("pl combined:", json.dumps(out["pl_combined"], ensure_ascii=False))

    # calibration with alpha: custom win/combo bins
    def calibration_alpha(rows_, score_of, temp, alpha):
        from collections import defaultdict
        win_bins = defaultdict(lambda: [0, 0, 0.0])
        combo_bins = defaultdict(lambda: [0, 0, 0.0])
        brier = 0.0
        for r in rows_:
            w = {b["frame"]: math.exp((score_of(b) - 50) / temp)
                 for b in r["boats"]}
            wa = {f: v ** alpha for f, v in w.items()}
            tot_a = sum(wa.values())
            tot = sum(w.values())
            win_p = {f: wa[f] / tot_a for f in w}
            winner = r["result"]["combo"][0]
            for f in range(1, 7):
                p = win_p[f]
                bn = min(int(p * 10), 9)
                win_bins[bn][0] += 1
                win_bins[bn][1] += 1 if f == winner else 0
                win_bins[bn][2] += p
                brier += (p - (1 if f == winner else 0)) ** 2
            actual = tuple(r["result"]["combo"])
            for a, bb, c in itertools.permutations(range(1, 7), 3):
                p = win_p[a] * (w[bb] / (tot - w[a])) * \
                    (w[c] / (tot - w[a] - w[bb]))
                bn = 0 if p < 0.005 else 1 if p < 0.01 else 2 if p < 0.02 \
                    else 3 if p < 0.04 else 4 if p < 0.08 else 5
                combo_bins[bn][0] += 1
                combo_bins[bn][1] += 1 if (a, bb, c) == actual else 0
                combo_bins[bn][2] += p
        wb = [{"bin": f"{k*10}-{(k+1)*10}%", "n": v[0],
               "pred_pct": round(v[2] / v[0] * 100, 1),
               "actual_pct": round(v[1] / v[0] * 100, 1)}
              for k, v in sorted(win_bins.items()) if v[0] >= 50]
        cb = [{"bin": ["<0.5%", "0.5-1%", "1-2%", "2-4%", "4-8%", "8%+"][k],
               "n": v[0], "pred_pct": round(v[2] / v[0] * 100, 2),
               "actual_pct": round(v[1] / v[0] * 100, 2)}
              for k, v in sorted(combo_bins.items())]
        mae = round(sum(abs(b["pred_pct"] - b["actual_pct"]) * b["n"]
                        for b in wb) / sum(b["n"] for b in wb), 2)
        return {"brier_win": round(brier / (len(rows_) * 6), 4),
                "win_bin_mae_pct": mae, "win_bins": wb, "combo_bins": cb}

    out["calibration_alpha_second"] = {}
    for label, score_of, alpha in (
            ("current", make_score(0.15), 1.0),
            ("bonus_pw25", make_score(0.25, bonus), 1.0),
            ("bonus_pw25_a1.4", make_score(0.25, bonus), 1.4),
            ("linear_pw25_a1.4", make_score(0.25), 1.4)):
        cal = calibration_alpha(second, score_of, 24, alpha)
        out["calibration_alpha_second"][label] = cal
        print(f"cal {label}: brier={cal['brier_win']} mae={cal['win_bin_mae_pct']} "
              "win " + " ".join(f"{b['pred_pct']}->{b['actual_pct']}"
                                for b in cal["win_bins"]) +
              " combo " + " ".join(f"{b['pred_pct']}->{b['actual_pct']}"
                                   for b in cal["combo_bins"]))

    (ROOT / "output" / "validation_v4b.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote output/validation_v4b.json")


if __name__ == "__main__":
    main()
