#!/usr/bin/env python3
"""Joint fit of Plackett-Luce temperature x frame bonus on cached 90d history.
Score = strength + c*(FRAME_SCORE[frame]-50)/100. Fit on first half of eval
period, report second-half logloss + calibration for the chosen params.
Lean: no player stats. Uses only cached LZH (fetch_one cache)."""
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U
from validate_v3 import pl_logloss, calibration, HIST_START, HIST_DAYS, WARMUP


def build_rows():
    hist_days = [HIST_START + dt.timedelta(days=i) for i in range(HIST_DAYS)]
    venue_stats = defaultdict(lambda: [0, 0])
    rows = []
    for i, d in enumerate(hist_days):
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
            race["date"] = str(d)
            res = results.get((race["venue_code"], race["race_no"]))
            if res and len(race["boats"]) == 6 and i >= WARMUP:
                race["result"] = res
                rows.append(race)
        for (code, rn), res in results.items():
            venue_stats[code][1] += 1
            if res["combo"][0] == 1:
                venue_stats[code][0] += 1
    return rows


def main():
    rows = build_rows()
    dates = sorted({r["date"] for r in rows})
    mid = dates[len(dates) // 2]
    first = [r for r in rows if r["date"] < mid]
    second = [r for r in rows if r["date"] >= mid]
    print(f"rows={len(rows)} {dates[0]}..{dates[-1]} split {mid} "
          f"first={len(first)} second={len(second)}")
    grid = []
    for temp in [3, 4, 5, 6, 7, 8, 10, 12, 14, 18]:
        for c in [0, 10, 20, 30, 40, 55, 70]:
            f = lambda b, c=c: b["strength"] + c * (U.FRAME_SCORE[b["frame"]] - 50) / 100
            ll1 = pl_logloss(first, f, temp)
            grid.append((ll1, temp, c))
            print(f"temp={temp} frame_c={c} logloss_first={ll1:.4f}", flush=True)
    grid.sort()
    best_ll, best_t, best_c = grid[0]
    f = lambda b: b["strength"] + best_c * (U.FRAME_SCORE[b["frame"]] - 50) / 100
    out = {"best_temp": best_t, "best_frame_c": best_c,
           "logloss_first": round(best_ll, 4),
           "logloss_second": round(pl_logloss(second, f, best_t), 4),
           "calibration_second": calibration(second, f, best_t),
           "grid_top5": [{"temp": t, "frame_c": c, "logloss_first": round(ll, 4)}
                         for ll, t, c in grid[:5]]}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    (Path(__file__).resolve().parent.parent / "output" / "pl_fit.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
