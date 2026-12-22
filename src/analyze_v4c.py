#!/usr/bin/env python3
"""v4 stage-3: pruned-plus feature set, PL temp extension + bonus refit,
final full-90d coefficient fits for production, index 0-100 mapping stats.
Cache-only. Writes output/validation_v4c.json + output/v4_model.json."""
import json
import math
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U
import analyze_v4 as A
from analyze_v4b import PRUNED, SELECTED

ROOT = Path(__file__).resolve().parent.parent
PRUNED_PLUS = PRUNED + ["std_small", "frame2_strong", "frame3_strong",
                        "chall_ge_a1m10", "v_man_exp", "outer234_mean"]


def main():
    rows, missing = A.build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    for r in rows:
        r["_feat"] = A.features(r)
    out = {"split_date": mid}
    print(f"rows={len(rows)} split={mid}", flush=True)

    for tgt in ("chu", "ana", "are"):
        entry = {}
        for label, names in (("pruned", PRUNED), ("pruned_plus", PRUNED_PLUS)):
            m = A.fit_logistic(first, names, tgt, l2=10.0)
            entry[label] = {
                lab: A.top20_rate(sub, lambda r, m=m: A.logistic_score(m, r),
                                  tgt)
                for lab, sub in (("first", first), ("second", second))}
        out.setdefault("logistic_final_check", {})[tgt] = entry
        print(tgt, entry)

    # PL: temp extension with bonus refit at each temp, alpha scan
    def make_score(pw, bonus):
        return lambda b: (1 - pw) * b["strength"] + pw * b["_player_adj"] \
            + bonus[b["frame"]]

    out["pl_temp_extend"] = {}
    best = None
    for temp in (26, 28, 30, 32, 36):
        bonus = A.fit_frame_bonus(first, temp, 0.25)
        for alpha in (1.3, 1.4, 1.5):
            ll1 = A.pl_logloss_alpha(first, make_score(0.25, bonus), temp, alpha)
            ll2 = A.pl_logloss_alpha(second, make_score(0.25, bonus), temp, alpha)
            out["pl_temp_extend"][f"t{temp}_a{alpha}"] = {
                "first": round(ll1, 4), "second": round(ll2, 4),
                "bonus": {str(k): round(v, 1) for k, v in bonus.items()}}
            print(f"PL t{temp} a{alpha}: {ll1:.4f} -> {ll2:.4f} bonus={bonus}")
            if best is None or ll1 < best[0]:
                best = (ll1, temp, alpha, bonus)
    _, bt, ba, _ = best
    print("best by first-half ll:", bt, ba)

    # final production fits on full 90d (same hyperparams)
    model = {"logistic": {}, "pl": {}}
    for tgt in ("chu", "ana", "are"):
        m = A.fit_logistic(rows, PRUNED_PLUS, tgt, l2=10.0)
        scores = [A.logistic_score(m, r) for r in rows]
        srt = sorted(scores)
        pct = {f"p{p}": round(srt[int(len(srt) * p / 100)], 3)
               for p in (5, 10, 25, 50, 75, 90, 95)}
        model["logistic"][tgt] = {
            "names": m["names"], "w": [round(x, 4) for x in m["w"]],
            "b0": round(m["b0"], 4),
            "mu": [round(x, 4) for x in m["mu"]],
            "sd": [round(x, 4) for x in m["sd"]],
            "score_mean": round(statistics.mean(scores), 4),
            "score_sd": round(statistics.pstdev(scores), 4),
            "score_pct": pct}
        print(tgt, "full-fit pct", pct,
              "coef", {k: round(m["w"][j], 2)
                       for j, k in enumerate(m["names"])})
    bonus_full = A.fit_frame_bonus(rows, bt, 0.25)
    model["pl"] = {"temp": bt, "alpha": ba, "player_w": 0.25,
                   "frame_bonus": {str(k): round(v, 2)
                                   for k, v in bonus_full.items()}}
    print("PL full bonus", model["pl"])
    out["model"] = model
    (ROOT / "output" / "validation_v4c.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "output" / "v4_model.json").write_text(
        json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote output/validation_v4c.json, output/v4_model.json")


if __name__ == "__main__":
    main()
