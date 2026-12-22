#!/usr/bin/env python3
"""Compare softer ana ticket rules on the same backtest period (2026-11-30..12-19)."""
import datetime as dt
import itertools
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import update as U


def build_rows():
    hist_days = [dt.date(2026, 11, 20) + dt.timedelta(days=i) for i in range(30)]
    programs, results = {}, {}
    for d in hist_days:
        p, _ = U.fetch_one("B", d)
        programs[d] = U.parse_program(U.read_lzh_text(p), d)[0]
        p, _ = U.fetch_one("K", d)
        results[d] = U.parse_results(U.read_lzh_text(p), d)
    venue_stats = defaultdict(lambda: [0, 0])

    def venue_rate(code):
        w, n = venue_stats[code]
        if n < 30:
            return (w + 0.55 * 30) / (n + 30), n
        return w / n, n

    rows = []
    for i, d in enumerate(hist_days):
        for race in programs[d]:
            rate, n = venue_rate(race["venue_code"])
            U.race_indices(race, rate, n)
            res = results[d].get((race["venue_code"], race["race_no"]))
            if res and len(race["boats"]) == 6:
                race["result"] = res
                race["date"] = str(d)
                if i >= 10:
                    rows.append(race)
        for (code, rn), res in results[d].items():
            venue_stats[code][1] += 1
            if res["combo"][0] == 1:
                venue_stats[code][0] += 1
    return rows


def others(race, h, n=3):
    return [f for f in U.ranked_frames(race) if f not in (h, 1)][:n]


def v_current(race):
    return [tuple(t) for t in U.tickets_ana(race)]


def v_soft1(race):
    """Heads top3 outer; 1 kept in 2nd/3rd with top2 others + outer pair."""
    out = []
    for h in U.ranked_frames(race, frames=(2, 3, 4, 5, 6))[:3]:
        a, b = others(race, h, 2)
        out += [(h, 1, a), (h, 1, b), (h, a, 1), (h, b, 1), (h, a, b), (h, b, a)]
    return list(dict.fromkeys(out))


def v_soft2(race):
    """Heads top2 outer (soft1 style, 12) + 1-head permutations of top3 outer (6)."""
    out = []
    heads = U.ranked_frames(race, frames=(2, 3, 4, 5, 6))
    for h in heads[:2]:
        a, b = others(race, h, 2)
        out += [(h, 1, a), (h, 1, b), (h, a, 1), (h, b, 1), (h, a, b), (h, b, a)]
    for a, b in itertools.permutations(heads[:3], 2):
        out.append((1, a, b))
    return list(dict.fromkeys(out))


def v_soft3(race):
    """Heads top3 outer; 1 in 2nd/3rd once each + outer permutations with top other."""
    out = []
    for h in U.ranked_frames(race, frames=(2, 3, 4, 5, 6))[:3]:
        a, b, c = others(race, h, 3)
        out += [(h, 1, a), (h, a, 1), (h, a, b), (h, b, a), (h, a, c), (h, c, a)]
    return list(dict.fromkeys(out))


def v_chu(race):
    return [tuple(t) for t in U.tickets_chu(race)]


def v_soft4(race):
    """Soft1 but heads limited to 2-4 frames (less outer long-shot)."""
    out = []
    for h in U.ranked_frames(race, frames=(2, 3, 4))[:3]:
        a, b = others(race, h, 2)
        out += [(h, 1, a), (h, 1, b), (h, a, 1), (h, b, 1), (h, a, b), (h, b, a)]
    return list(dict.fromkeys(out))


VARIANTS = {
    "現行18点(1頭なし)": v_current,
    "緩め1: 1を2・3着に厚く18点": v_soft1,
    "緩め2: 緩め1の頭2艇+1頭6点=18点": v_soft2,
    "緩め3: 1残し+外上位絡み18点": v_soft3,
    "緩め4: 頭を2-4号艇に限定18点": v_soft4,
    "参考: 中穴12点": v_chu,
}


def stats(rows, fn):
    stake = ret = hits = manshu_hits = 0
    for r in rows:
        t = fn(r)
        stake += len(t) * 100
        if tuple(r["result"]["combo"]) in t:
            hits += 1
            ret += r["result"]["payout3"]
            if r["result"]["payout3"] >= 10000:
                manshu_hits += 1
    return {
        "n": len(rows), "hits": hits, "hit_rate": round(hits / len(rows) * 100, 1),
        "roi": round(ret / stake * 100, 1), "manshu_hits": manshu_hits,
        "avg_hit_payout": round(ret / hits) if hits else 0,
    }


def main():
    rows = build_rows()
    print(f"rows={len(rows)} period={rows[0]['date']}..{rows[-1]['date']}")
    srt = sorted(rows, key=lambda r: -r["indices"]["ana"])
    subsets = {
        "穴指数上位20%": srt[: len(rows) // 5],
        "穴指数上位10%": srt[: len(rows) // 10],
        "全レース": rows,
        "前半(上位20%)": sorted(rows[: len(rows) // 2], key=lambda r: -r["indices"]["ana"])[: len(rows) // 10],
        "後半(上位20%)": sorted(rows[len(rows) // 2:], key=lambda r: -r["indices"]["ana"])[: len(rows) // 10],
    }
    for name, fn in VARIANTS.items():
        print(f"\n{name}  points={len(fn(rows[0]))}")
        for label, sub in subsets.items():
            print(f"  {label}: {stats(sub, fn)}")


if __name__ == "__main__":
    main()
