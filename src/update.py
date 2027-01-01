#!/usr/bin/env python3
"""Rindoll Boat Magic v4: fetch official BOAT RACE program/result LZH,
parse, compute transparent rule-based indices, backtest, emit public/data.json.

One command:
  .venv/bin/python src/update.py --date 2026-12-21 --history-days 30
Data source: www1.mbrace.or.jp/od2/{B,K}/YYYYMM/{b,k}YYMMDD.lzh
(BOAT RACE official download-derived program/result files.)
v2 adds: player features from K detail lines, motor/boat scores, and
before-race info (展示タイム/スタート展示/チルト/部品交換/水面気象) from
boatrace.jp 直前情報 for post-exhibition indices.
v3 adds: official 3連単 odds (boatrace.jp odds3t) for races near deadline,
Plackett-Luce model probabilities from boat strength, per-ticket 妙味
(model prob x odds; 100 = break-even), and a post-exhibition snapshot log
(data/post_log.jsonl) so 展示後 indices / EV can be validated later.
v4: indices are L2-logistic models fitted on 90d/12,064R cached history
(src/analyze_v4*.py, output/validation_v4*.json; split-half confirmed:
chu top20% band 47.6->55.1%, are 71.3->75.1%, ana 19.6->20.0% in second
half), PL model gains per-frame bonus + first-place power alpha=1.4
(logloss 3.997->3.920 second half, win-bin MAE 3.9->~1.1pt), chu tickets
use 3 heads x 4 forms (top20 ROI 70.9->78.4% second half). Ana tickets
unchanged per user decision. 展示後/風/妙味 remain unvalidated.
"""
import argparse, concurrent.futures, datetime as dt, itertools, json, math, re, statistics, sys, time, unicodedata
import urllib.request, urllib.error
from pathlib import Path
from collections import defaultdict, Counter

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
VENUES = {1:"桐生",2:"戸田",3:"江戸川",4:"平和島",5:"多摩川",6:"浜名湖",7:"蒲郡",8:"常滑",
9:"津",10:"三国",11:"びわこ",12:"住之江",13:"尼崎",14:"鳴門",15:"丸亀",16:"児島",
17:"宮島",18:"徳山",19:"下関",20:"若松",21:"芦屋",22:"福岡",23:"唐津",24:"大村"}
ZEN = str.maketrans("０１２３４５６７８９Ｒ：　", "0123456789R: ")

def clamp(x, lo=0.0, hi=100.0): return max(lo, min(hi, x))
def norm(x, lo, hi): return clamp((x - lo) / (hi - lo) * 100)

# ---------- fetch ----------
def fetch_one(kind, date, force=False):
    """kind: 'B' program / 'K' result. Returns (path|None, note). Cached."""
    RAW.mkdir(parents=True, exist_ok=True)
    name = f"{kind.lower()}{date:%y%m%d}.lzh"
    path = RAW / name
    if path.exists() and path.stat().st_size > 1000 and not force:
        return path, "cache"
    url = f"https://www1.mbrace.or.jp/od2/{kind}/{date:%Y%m}/{name}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "RindollBoatMagic/0.1 (personal prototype)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        if len(data) < 1000:
            return None, f"too small ({len(data)}B) {url}"
        path.write_bytes(data)
        return path, f"downloaded {len(data)}B"
    except Exception as e:
        time.sleep(4)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "RindollBoatMagic/0.1 (personal prototype)"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            if len(data) >= 1000:
                path.write_bytes(data)
                return path, f"downloaded(retry) {len(data)}B"
        except Exception as e2:
            return None, f"FAILED {url}: {e} / retry: {e2}"
        return None, f"FAILED {url}: {e}"

def fetch_many(jobs, workers=3):
    """jobs: list[(kind,date)]. Modest concurrency; results dict."""
    out = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_one, k, d): (k, d) for k, d in jobs}
        for fut in concurrent.futures.as_completed(futs):
            k, d = futs[fut]
            path, note = fut.result()
            out[(k, d)] = (path, note)
            print(f"  {k} {d} {note}", flush=True)
    return out

def read_lzh_text(path):
    import lhafile
    arc = lhafile.Lhafile(str(path))
    names = arc.namelist()
    if not names:
        raise ValueError(f"empty archive {path}")
    return arc.read(names[0]).decode("cp932", errors="replace")

# ---------- parse program (B) ----------
BOAT_RE = re.compile(
    r"^([1-6])\s+(\d{4})(.+?)(\d{2})([^\d]{2})(\d{2})(A1|A2|B1|B2)\s+"
    r"(\d\.\d{2})\s*(100\.00|[1-9]?\d\.\d{2})\s*(\d\.\d{2})\s*(100\.00|[1-9]?\d\.\d{2})\s*(\d{1,3})\s*(100\.00|[1-9]?\d\.\d{2})\s*(\d{1,3})\s*(100\.00|[1-9]?\d\.\d{2})\s?(.*)$")
RACE_RE = re.compile(r"^\s*(\d{1,2})R\s+(.+?)\s+H(\d+)m\s+電話投票締切予定\s*(\d{1,2}):(\d{2})")

def parse_program(text, date):
    races, venue, cur, unparsed = [], None, None, []
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw)
        m = re.match(r"^(\d{2})BBGN", line)
        if m:
            venue = int(m.group(1)); continue
        if re.match(r"^\d{2}BEND", line):
            venue = None; cur = None; continue
        m = RACE_RE.match(line)
        if m and venue:
            cur = {"date": str(date), "venue_code": venue, "venue": VENUES.get(venue, str(venue)),
                   "race_no": int(m.group(1)), "race_name": m.group(2).strip(),
                   "distance": int(m.group(3)),
                   "deadline": f"{int(m.group(4)):02d}:{m.group(5)}", "boats": []}
            races.append(cur); continue
        m = BOAT_RE.match(raw)
        if m and cur is not None:
            g = m.groups()
            # fixed-width tail: chars 59:71 = 今節成績, char 72 = 早見 (verified on 2026-12-20 file, all lines 73 chars)
            tail = raw[59:71] if len(raw) >= 71 else g[15]
            hayami = raw[71:].strip() if len(raw) > 71 else ""
            cur["boats"].append({
                "frame": int(g[0]), "reg_no": g[1], "name": g[2].replace("　", "").strip(),
                "age": int(g[3]), "branch": g[4].strip(), "weight": int(g[5]), "class": g[6],
                "nat_win": float(g[7]), "nat_2rate": float(g[8]),
                "loc_win": float(g[9]), "loc_2rate": float(g[10]),
                "motor_no": int(g[11]), "motor_2rate": float(g[12]),
                "boat_no": int(g[13]), "boat_2rate": float(g[14]),
                "series_raw": tail.strip(), "hayami": hayami})
        elif re.match(r"^[1-6]\s+\d{4}", raw):
            unparsed.append(raw)
    return races, unparsed

# ---------- parse results (K) ----------
def parse_results(text, date):
    """Returns dict (venue,race_no) -> {combo, payout3, finish:[frames in order]}.
    Payout summary block per venue + detail finish lines. Cancelled races simply absent."""
    results, venue = {}, None
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw)
        m = re.match(r"^(\d{2})KBGN", line)
        if m: venue = int(m.group(1)); continue
        if re.match(r"^\d{2}KEND", line): venue = None; continue
        # summary: "           1R  1-2-3     540    1-2-3     290 ..."
        m = re.match(r"^\s+(\d{1,2})R\s+([1-6])-([1-6])-([1-6])\s+([\d,]+)\s", line)
        if m and venue:
            rn = int(m.group(1))
            results[(venue, rn)] = {"date": str(date), "venue_code": venue, "race_no": rn,
                "combo": [int(m.group(2)), int(m.group(3)), int(m.group(4))],
                "payout3": int(m.group(5).replace(",", "")), "finish": []}
            continue
        # detail finish: "  01  1 4397 ..." ; race context from "   1R       ..." header
        m = re.match(r"^\s+(\d{1,2})R\s+\S", line)
        if m and venue and "H1" in line:
            cur_rn = int(m.group(1))
            parse_results.cur = (venue, cur_rn); continue
        m = re.match(r"^\s+(0[1-6])\s+([1-6])\s+(\d{4})\s", line)
        if m and getattr(parse_results, "cur", None):
            key = parse_results.cur
            if key in results:
                results[key]["finish"].append(int(m.group(2)))
    parse_results.cur = None
    return results

# ---------- player features from K detail lines ----------
FINISH_OK = {"01","02","03","04","05","06","F","L0","L1","K0","K1","S0","S1","S2"}
KIMARITE = ["逃げ","差し","まくり差し","まくり","抜き","恵まれ"]

def parse_result_details(text):
    """Per-boat detail rows from K file: finish, frame, reg_no, motor/boat no,
    exhibit time, entry course, ST, and the race kimarite (winner's move).
    Verified format 2026-12-20: header line ends with kimarite after
    'スタートタイミンク レースタイム'; detail tokens after reg_no contain
    name (variable), motor, boat, exhibit(6.82), course, ST(0.12/F0.01/.)."""
    rows, kimarite = [], None
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw)
        if "スタートタイミンク" in line:
            tail = line.split("レースタイム")[-1].strip()
            kimarite = next((k for k in KIMARITE if tail.startswith(k)), None)
            continue
        m = re.match(r"^\s+(\S+)\s+([1-6])\s+(\d{4})\s", line)
        if not m or m.group(1) not in FINISH_OK:
            continue
        parts = line.split()
        # find exhibit token (d.dd) after reg_no; course/ST follow it
        ex_i = next((i for i in range(3, len(parts))
                     if re.fullmatch(r"\d\.\d{2}", parts[i])), None)
        exhibit = course = st = None
        if ex_i is not None:
            exhibit = float(parts[ex_i])
            if ex_i + 1 < len(parts) and parts[ex_i+1] in "123456":
                course = int(parts[ex_i+1])
            if ex_i + 2 < len(parts):
                tok = parts[ex_i+2]
                if re.fullmatch(r"\d\.\d{2}", tok):
                    st = float(tok)
                elif re.fullmatch(r"F\d\.\d{2}", tok):
                    st = -float(tok[1:])
                elif re.fullmatch(r"L\d\.\d{2}", tok):
                    st = float(tok[1:])
        finish = int(m.group(1)) if m.group(1).isdigit() else None
        rows.append({"finish": finish, "finish_raw": m.group(1),
                     "frame": int(m.group(2)), "reg_no": m.group(3),
                     "exhibit_time": exhibit, "course": course, "st": st,
                     "kimarite": kimarite if finish == 1 else None})
    return rows

def build_player_stats(detail_rows, today=None):
    """Aggregate per reg_no: starts, avg ST, course record, kimarite wins."""
    stats = {}
    for r in detail_rows:
        if r["finish_raw"] in ("K0", "K1"):  # 欠場は出走に数えない
            continue
        s = stats.setdefault(r["reg_no"], {
            "starts": 0, "wins": 0, "top3": 0, "st_sum": 0.0, "st_n": 0,
            "flying": 0, "f_recent30": 0, "course": {}, "kimarite_wins": Counter()})
        s["starts"] += 1
        if r["finish"] == 1: s["wins"] += 1
        if r["finish"] and r["finish"] <= 3: s["top3"] += 1
        if r["st"] is not None:
            if r["st"] < 0:
                s["flying"] += 1
                if today is not None and r.get("_date") is not None \
                        and (today - r["_date"]).days <= 30:
                    s["f_recent30"] += 1
            else:
                s["st_sum"] += r["st"]; s["st_n"] += 1
        if r["course"]:
            c = s["course"].setdefault(r["course"], {"n": 0, "wins": 0, "top3": 0})
            c["n"] += 1
            if r["finish"] == 1: c["wins"] += 1
            if r["finish"] and r["finish"] <= 3: c["top3"] += 1
        if r["kimarite"]:
            s["kimarite_wins"][r["kimarite"]] += 1
    return stats

def player_view(reg_no, stats, frame):
    """JSON-ready player features + evidence-backed tags (facts only)."""
    s = stats.get(reg_no)
    if not s or s["starts"] == 0:
        return {"starts": 0, "tags": []}
    avg_st = round(s["st_sum"] / s["st_n"], 3) if s["st_n"] else None
    course_view = {}
    for c, v in sorted(s["course"].items()):
        if c not in (1, frame):
            continue  # keep data.json lean: 1コースと当該枠コースのみ
        course_view[str(c)] = {"n": v["n"],
            "win_rate": round(v["wins"] / v["n"] * 100, 1),
            "top3_rate": round(v["top3"] / v["n"] * 100, 1)}
    view = {"starts": s["starts"], "wins": s["wins"],
            "win_rate": round(s["wins"] / s["starts"] * 100, 1),
            "top3_rate": round(s["top3"] / s["starts"] * 100, 1),
            "avg_st": avg_st, "st_n": s["st_n"], "flying": s["flying"],
            "f_recent30": s.get("f_recent30", 0),
            "course": course_view,
            "kimarite_wins": dict(s["kimarite_wins"]), "tags": []}
    tags = view["tags"]
    if avg_st is not None and s["st_n"] >= 10:
        if avg_st <= 0.13:
            tags.append(f"ST速い（平均{avg_st:.2f}・{s['st_n']}走）")
        elif avg_st >= 0.19:
            tags.append(f"ST遅め（平均{avg_st:.2f}・{s['st_n']}走）")
    c1 = s["course"].get(1)
    if c1 and c1["n"] >= 5:
        wr = c1["wins"] / c1["n"] * 100
        if wr >= 60:
            tags.append(f"イン逃げ型（1コース1着率{wr:.0f}%・{c1['n']}走）")
        elif wr <= 35:
            tags.append(f"イン苦戦（1コース1着率{wr:.0f}%・{c1['n']}走）")
    cf = s["course"].get(frame)
    if cf and cf["n"] >= 5 and frame != 1:
        wr = cf["wins"] / cf["n"] * 100
        if wr >= 25:
            tags.append(f"{frame}コース得意（1着率{wr:.0f}%・{cf['n']}走）")
    makuri = s["kimarite_wins"].get("まくり", 0) + s["kimarite_wins"].get("まくり差し", 0)
    if makuri >= 2 and s["wins"] and makuri / s["wins"] >= 0.3:
        tags.append(f"まくり実績あり（まくり系{makuri}勝/全{s['wins']}勝）")
    sashi = s["kimarite_wins"].get("差し", 0)
    if sashi >= 2 and s["wins"] and sashi / s["wins"] >= 0.3:
        tags.append(f"差し実績あり（差し{sashi}勝/全{s['wins']}勝）")
    if s["starts"] >= 15 and view["top3_rate"] >= 60:
        tags.append(f"3着内安定（{view['top3_rate']:.0f}%・{s['starts']}走）")
    if s["flying"] >= 1:
        tags.append(f"直近F{s['flying']}回（{s['starts']}走中）")
    view["tags"] = tags[:4]
    return view

# ---------- indices ----------
CLASS_SCORE = {"A1": 100, "A2": 70, "B1": 45, "B2": 20}
FRAME_SCORE = {1: 100, 2: 75, 3: 60, 4: 45, 5: 30, 6: 15}
SERIES_PTS = {"1": 100, "2": 80, "3": 60, "4": 40, "5": 25, "6": 10}

def series_score(raw):
    pts = [SERIES_PTS.get(c, 0) for c in raw if c in SERIES_PTS or c in "SFLK"]
    if not pts:
        return 50.0, 0  # 初日等: neutral, not missing-display
    return sum(pts) / len(pts), len(pts)

def boat_strength(b):
    loc_win = b["loc_win"] if b["loc_win"] > 0 else b["nat_win"]      # 当地実績なし→全国で代用
    loc_2 = b["loc_2rate"] if b["loc_2rate"] > 0 else b["nat_2rate"]
    s_score, s_n = series_score(b["series_raw"])
    parts = {
        "nat_win": norm(b["nat_win"], 3.5, 8.0), "nat_2": norm(b["nat_2rate"], 10, 65),
        "loc_win": norm(loc_win, 3.5, 8.0), "loc_2": norm(loc_2, 10, 65),
        "class": CLASS_SCORE[b["class"]], "motor": norm(b["motor_2rate"], 15, 55),
        "boat": norm(b["boat_2rate"], 15, 55), "series": s_score,
        "frame": FRAME_SCORE[b["frame"]]}
    w = {"nat_win": .28, "nat_2": .14, "loc_win": .14, "loc_2": .08, "class": .10,
         "motor": .10, "boat": .04, "series": .07, "frame": .05}
    strength = sum(parts[k] * w[k] for k in w)
    ability = (strength - .05 * parts["frame"]) / .95  # 枠を除いた実力
    return round(strength, 1), round(ability, 1), s_n, parts

# v4 logistic index model: coefficients fitted on 2026-09-21..12-19 cached
# history (eval 12,064R), L2=10, feature sets selected by split-half +
# reverse-split stability (src/analyze_v4.py, analyze_v4b.py, analyze_v4c.py;
# output/validation_v4*.json, output/v4_model.json). Index display maps the
# logistic score linearly: 50 + scale*(score-center), clamped 0-100
# (center = training median, so 50 = median race; not a probability).
LOGISTIC_V4 = {"chu": {"names": ["cur_in_weak", "cur_venue_low", "a1_vs_outer_mean", "chall_ge_a1m3", "a1_class_weak", "a1_series_weak", "padj_a1_weak", "padj_gap", "v_are_exp", "in_place2", "motor_gap", "outer_a1_count", "std_small", "frame2_strong", "frame3_strong", "chall_ge_a1m10", "v_man_exp", "outer234_mean"], "w": [-0.0108, 0.0577, 0.118, 0.0658, 0.0316, 0.02, 0.0164, 0.0739, 0.1196, 0.0113, 0.01, 0.066, 0.0187, -0.1778, -0.0949, 0.1475, -0.0185, 0.0754], "b0": -0.3994, "mu": [0.494, 0.3071, 0.4062, 0.4441, 0.3143, 0.4634, 0.4349, 0.5071, 0.5662, 0.506, 0.6462, 0.2305, 0.2095, 0.3453, 0.3373, 0.5632, 0.1559, 0.3187], "sd": [0.4085, 0.2132, 0.3092, 0.3329, 0.2451, 0.1738, 0.1639, 0.2183, 0.0478, 0.4085, 0.1685, 0.2747, 0.2793, 0.3524, 0.3489, 0.3372, 0.0209, 0.3109], "center": -0.4179, "scale": 30}, "ana": {"names": ["cur_in_weak", "cur_venue_low", "a1_vs_outer_mean", "chall_ge_a1m3", "a1_class_weak", "a1_series_weak", "padj_a1_weak", "padj_gap", "v_are_exp", "in_place2", "motor_gap", "outer_a1_count"], "w": [0.0157, 0.0393, 0.1316, 0.0364, -0.0995, 0.079, 0.0154, 0.0165, 0.0571, -0.0158, 0.0059, 0.0154], "b0": -1.6661, "mu": [0.494, 0.3071, 0.4062, 0.4441, 0.3143, 0.4634, 0.4349, 0.5071, 0.5662, 0.506, 0.6462, 0.2305], "sd": [0.4085, 0.2132, 0.3092, 0.3329, 0.2451, 0.1738, 0.1639, 0.2183, 0.0478, 0.4085, 0.1685, 0.2747], "center": -1.6782, "scale": 60}, "are": {"names": ["cur_in_weak", "cur_venue_low", "a1_vs_outer_mean", "chall_ge_a1m3", "a1_class_weak", "a1_series_weak", "padj_a1_weak", "padj_gap", "v_are_exp", "in_place2", "motor_gap", "outer_a1_count", "std_small", "frame2_strong", "frame3_strong", "chall_ge_a1m10", "v_man_exp", "outer234_mean"], "w": [-0.0295, 0.0838, 0.2767, 0.0974, -0.019, 0.0627, 0.0196, 0.0996, 0.1624, 0.0299, 0.0127, 0.0596, 0.0744, -0.1712, -0.1201, 0.1013, -0.0254, 0.0377], "b0": 0.2921, "mu": [0.494, 0.3071, 0.4062, 0.4441, 0.3143, 0.4634, 0.4349, 0.5071, 0.5662, 0.506, 0.6462, 0.2305, 0.2095, 0.3453, 0.3373, 0.5632, 0.1559, 0.3187], "sd": [0.4085, 0.2132, 0.3092, 0.3329, 0.2451, 0.1738, 0.1639, 0.2183, 0.0478, 0.4085, 0.1685, 0.2747, 0.2793, 0.3524, 0.3489, 0.3372, 0.0209, 0.3109], "center": 0.2581, "scale": 25}}


def race_features(race, ability_key, venue_feats):
    """Feature dict (0-100 scale) for the v4 logistic indices. Same
    definitions as src/analyze_v4.features for the adopted feature sets."""
    by = {b["frame"]: b for b in race["boats"]}
    ab = {f: by[f][ability_key] for f in range(1, 7)}
    a1 = ab[1]
    outer = [ab[i] for i in range(2, 7)]
    cls = {f: CLASS_SCORE[by[f]["class"]] for f in range(1, 7)}
    mot = {f: by[f]["motor_2rate"] for f in range(1, 7)}
    ser = {f: series_score(by[f]["series_raw"])[0] for f in range(1, 7)}
    padj = {}
    for f in range(1, 7):
        b = by[f]
        padj[f] = b["_player_adj"] if "_player_adj" in b else player_score(b)
    vf = venue_feats or {}
    return {
        "cur_in_weak": norm(65 - a1, 0, 30),
        "cur_venue_low": norm(65 - race["venue_in_rate"], 0, 30),
        "a1_vs_outer_mean": norm(statistics.mean(outer) - a1, -25, 25),
        "chall_ge_a1m3": sum(1 for x in outer if x >= a1 - 3) / 5 * 100,
        "chall_ge_a1m10": sum(1 for x in outer if x >= a1 - 10) / 5 * 100,
        "a1_class_weak": 100 - cls[1],
        "a1_series_weak": 100 - ser[1],
        "padj_a1_weak": 100 - padj[1],
        "padj_gap": norm(max(padj[i] for i in range(2, 7)) - padj[1], -40, 40),
        "v_are_exp": vf.get("v_are_exp", 0.56) * 100,
        "v_man_exp": vf.get("v_man_exp", 0.16) * 100,
        "in_place2": norm(a1, 35, 65),
        "motor_gap": norm(max(mot[i] for i in range(2, 7)) - mot[1], -30, 30),
        "outer_a1_count": sum(1 for i in range(2, 7)
                              if by[i]["class"] == "A1") / 5 * 100,
        "std_small": norm(16 - statistics.pstdev(ab.values()), 0, 12),
        "frame2_strong": norm(ab[2], 35, 75),
        "frame3_strong": norm(ab[3], 35, 75),
        "outer234_mean": norm(statistics.mean([ab[2], ab[3], ab[4]]), 35, 70),
    }


def logistic_index(feat, target):
    m = LOGISTIC_V4[target]
    z = m["b0"] + sum(w * (feat[k] / 100.0 - mu) / sd
                      for k, w, mu, sd in zip(m["names"], m["w"],
                                              m["mu"], m["sd"]))
    return clamp(50 + m["scale"] * (z - m["center"]))


def race_indices(race, venue_in_rate, venue_n, ability_key="ability",
                 indices_key="indices", weather_adj=0.0, venue_feats=None):
    """v4 logistic indices (展示前 ability / 展示後 ability_post, same model).
    weather_adj: wind/wave points added post-exhibition (unvalidated).
    The v3 rule-based indices are kept in race['indices_v3'] (pre) /
    race['indices_v3_post'] for later comparison in the snapshot log."""
    boats = race["boats"]
    if ability_key == "ability":
        for b in boats:
            b["strength"], b["ability"], b["series_n"], parts = boat_strength(b)
            b["motor_score"] = round(parts["motor"], 1)
            b["boat_score"] = round(parts["boat"], 1)
    by_frame = {b["frame"]: b for b in boats}
    a1 = by_frame[1][ability_key]
    outer = [by_frame[i][ability_key] for i in range(2, 7)]
    top2_outer = sum(sorted(outer, reverse=True)[:2]) / 2
    top_234 = sum(sorted([by_frame[i][ability_key] for i in (2, 3, 4)],
                         reverse=True)[:2]) / 2
    top_456 = max(by_frame[i][ability_key] for i in (4, 5, 6))
    spread = max(b[ability_key] for b in boats) - min(b[ability_key] for b in boats)
    in_weak = norm(65 - a1, 0, 30)
    outer_strong = norm(top2_outer, 40, 75)
    outer234_strong = norm(top_234, 40, 75)
    outer456_strong = norm(top_456, 35, 70)
    venue_low = norm(65 - venue_in_rate * 100, 0, 30)
    gap_small = norm(35 - spread, 0, 25)
    challengers = sum(1 for x in outer if x >= a1 - 5) / 5 * 100
    in_place = norm(a1, 30, 60)
    # v3 rule-based (kept for comparison only)
    v3 = {"are": (.40*in_weak + .25*outer_strong + .30*venue_low
                  + .15*gap_small + .10*challengers) / 1.20,
          "chu": (.30*outer234_strong + .35*in_weak + .30*venue_low
                  + .15*gap_small + .10*in_place) / 1.20,
          "ana": .35*in_weak + .25*outer_strong + .20*venue_low
                 + .10*gap_small + .10*outer456_strong}
    race["venue_in_rate"] = round(venue_in_rate * 100, 1)
    race["venue_sample"] = venue_n
    if venue_feats is not None:
        race["venue_feats"] = {k: round(v, 4) for k, v in venue_feats.items()}
    feat = race_features(race, ability_key,
                         venue_feats if venue_feats is not None
                         else race.get("venue_feats"))
    idx = {k: logistic_index(feat, k) for k in ("are", "chu", "ana")}
    if isinstance(weather_adj, dict):
        race[indices_key] = {k: round(clamp(v + weather_adj.get(k, 0.0)), 1)
                             for k, v in idx.items()}
        race[indices_key.replace("indices", "indices_v3")] = {
            k: round(clamp(v + weather_adj.get(k, 0.0)), 1)
            for k, v in v3.items()}
    else:
        race[indices_key] = {k: round(clamp(v + weather_adj), 1)
                             for k, v in idx.items()}
        race[indices_key.replace("indices", "indices_v3")] = {
            k: round(clamp(v + weather_adj), 1) for k, v in v3.items()}
    race["_comp"] = {"in_weak": round(in_weak, 1),
                     "outer_strong": round(outer_strong, 1),
                     "venue_low": round(venue_low, 1),
                     "gap_small": round(gap_small, 1),
                     "challengers": round(challengers, 1),
                     "spread": round(spread, 1)}
    return race

def ranked_frames(race, frames=None, key="strength"):
    bs = [b for b in race["boats"] if frames is None or b["frame"] in frames]
    return [b["frame"] for b in sorted(bs, key=lambda x: -x[key])]

def tickets_chu(race, key="strength"):
    """中穴12点 (v4): 2-4号艇の上位3艇を頭に各4点
    (頭-1-相手上位2 / 頭-相手1位-1 / 1-頭-相手1位)。
    90日検証: 指数上位20%で回収率 前半81.3->83.2% / 後半65.8->78.4%
    (旧2頭12点比, src/analyze_v4b.py)。"""
    heads = ranked_frames(race, frames=(2, 3, 4), key=key)[:3]
    out = []
    for h in heads:
        others = [f for f in ranked_frames(race, key=key) if f not in (h, 1)]
        for x in others[:2]:
            out.append((h, 1, x))
        out.append((h, others[0], 1))
        out.append((1, h, others[0]))
    return [list(t) for t in dict.fromkeys(out)]

def tickets_ana(race, key="strength"):
    """穴18点: 2-6号艇の上位3艇を頭、1号艇は各頭2着1点のみ。"""
    heads = ranked_frames(race, frames=(2, 3, 4, 5, 6), key=key)[:3]
    out = []
    for h in heads:
        o = [f for f in ranked_frames(race, key=key) if f not in (h, 1)][:3]
        a, b, c = o
        out += [(h, a, b), (h, a, c), (h, b, a), (h, b, c), (h, c, a), (h, 1, a)]
    return [list(t) for t in dict.fromkeys(out)]

def reasons(race):
    """データ由来の根拠文のみ。捏造コメント禁止。"""
    by = {b["frame"]: b for b in race["boats"]}
    r = []
    r.append(f"1号艇 {by[1]['name']}（{by[1]['class']}・全国勝率{by[1]['nat_win']:.2f}）強さ{by[1]['strength']:.0f}/100")
    best_outer = max((by[i] for i in range(2, 7)), key=lambda x: x["strength"])
    r.append(f"外の最上位は{best_outer['frame']}号艇 {best_outer['name']}（{best_outer['class']}・全国勝率{best_outer['nat_win']:.2f}）強さ{best_outer['strength']:.0f}/100")
    r.append(f"{race['venue']}のイン1着率は直近集計{race['venue_in_rate']:.1f}%（{race['venue_sample']}R）")
    r.append(f"実力差（最大-最小）は{race['_comp']['spread']:.0f}ポイント")
    strong_motor = max(race["boats"], key=lambda x: x["motor_2rate"])
    r.append(f"モーター2連率最高は{strong_motor['frame']}号艇 {strong_motor['motor_2rate']:.1f}%")
    return r

# ---------- 展示後 (post-exhibition) ----------
def enrich_boats(race, player_stats):
    """Motor/boat scores are set in race_indices; here player features/tags."""
    for b in race["boats"]:
        b["player"] = player_view(b["reg_no"], player_stats, b["frame"])
        b["series_f"] = "F" in b.get("series_raw", "")
        tags = list(b["player"].get("tags", []))
        if b["series_f"]:
            tags.append("今節Fあり")
        if b["motor_2rate"] >= 45:
            tags.append(f"モーター好調（2連率{b['motor_2rate']:.1f}%）")
        elif b["motor_2rate"] <= 25:
            tags.append(f"モーター低調（2連率{b['motor_2rate']:.1f}%）")
        b["tags"] = tags[:5]

def apply_beforeinfo(race, parsed, meta):
    """Attach 直前情報 and compute 展示後 indices. Returns True if post indices
    were computed (exhibit times present for all 6 boats).
    伸び指数/100 (推定): 展示タイムのレース内相対（中央値基準、0.01秒速い=+6）
    75% + モーター評価25%。展示タイムは主に伸び（直線）を反映するという
    一般知見に基づく推定であり、実測の足評価ではない。
    出足指数/100 (推定): スタート展示ST（.14=50、.01速い=+2.5）70% +
    選手の平均ST評価30%。回り足/行き足はオリジナル展示タイムが公式
    直前情報に無いため算出しない。"""
    boats = {b["frame"]: b for b in race["boats"]}
    times = [parsed["boats"][f]["exhibit_time"] for f in range(1, 7)]
    has_all_times = all(t is not None for t in times)
    median_t = statistics.median(times) if has_all_times else None
    rank_of = {}
    if has_all_times:
        for rank, f in enumerate(sorted(range(1, 7),
                                 key=lambda f: parsed["boats"][f]["exhibit_time"]), 1):
            rank_of[f] = rank
    for f in range(1, 7):
        b, pb = boats[f], parsed["boats"][f]
        post = {k: pb[k] for k in ("weight_kg", "exhibit_time", "tilt",
                "propeller_new", "parts_exchange", "adjust_weight",
                "course", "start_st", "start_st_raw")}
        post["exhibit_rank"] = rank_of.get(f)
        if has_all_times:
            ex_score = clamp(50 + (median_t - pb["exhibit_time"]) / 0.01 * 6, 5, 95)
            post["nobi"] = round(0.75 * ex_score + 0.25 * b["motor_score"], 1)
            post["_ex_score"] = ex_score
        if pb["start_st"] is not None:
            st_score = clamp(50 + (0.14 - pb["start_st"]) * 250, 5, 95)
            avg_st = b.get("player", {}).get("avg_st")
            if avg_st is not None:
                avg_score = clamp(50 + (0.14 - avg_st) * 250, 5, 95)
                post["deashi"] = round(0.7 * st_score + 0.3 * avg_score, 1)
            else:
                post["deashi"] = round(st_score, 1)
            post["_st_score"] = st_score
        b["post"] = post
    race["beforeinfo"] = {"fetched_at_jst": meta.get("fetched_at_jst"),
                          "weather": parsed.get("weather"),
                          "has_exhibit": parsed["has_exhibit"],
                          "has_start_exhibition": parsed["has_start_exhibition"]}
    if not has_all_times:
        race["phase"] = "pre"
        return False
    # ability_post: bounded adjustments so post indices cannot run away
    for f in range(1, 7):
        b, post = boats[f], boats[f]["post"]
        adj = (post["_ex_score"] - 50) * 0.12                      # ±5.4 max
        if post.get("course"):
            adj += clamp((FRAME_SCORE[post["course"]] - FRAME_SCORE[f]) * 0.10, -8, 8)
        if "_st_score" in post:
            adj += (post["_st_score"] - 50) * 0.04                 # ±1.8 max
        # wind by entry course (未検証, bounded ±2.5): headwind helps 3-4
        # course makuri / hurts 1 course; tailwind helps 2 course sashi.
        _w = parsed.get("weather") or {}
        _wind = _w.get("wind_ms") or 0
        _head = _wind * (_w.get("headwind_factor") or 0)
        _tail = _wind * (_w.get("tailwind_factor") or 0)
        _course = post.get("course") or f
        _head_coef = {1: -0.35, 2: -0.10, 3: 0.25, 4: 0.35, 5: 0.20, 6: 0.10}
        _tail_coef = {1: 0.10, 2: 0.30, 3: -0.15, 4: -0.25, 5: -0.20, 6: -0.15}
        wind_adj = clamp(_head * _head_coef[_course]
                         + _tail * _tail_coef[_course], -2.5, 2.5)
        post["wind_adj"] = round(wind_adj, 1)
        adj += wind_adj
        # X voices (足評価コメント, 未検証, bounded ±2): data/x_voices.json
        x_adj = clamp(b.get("x_adj") or 0, -2, 2)
        post["x_adj_applied"] = x_adj
        adj += x_adj
        adj = clamp(adj, -10, 10)
        b["ability_post"] = round(clamp(b["ability"] + adj), 1)
        b["strength_post"] = round(clamp(b["strength"] + adj), 1)
        post["ability_delta"] = round(adj, 1)
        post.pop("_ex_score", None); post.pop("_st_score", None)
    weather = parsed.get("weather") or {}
    wind, wave = weather.get("wind_ms") or 0, weather.get("wave_cm") or 0
    # v3 wind-direction correction (未検証; direction from official diagram
    # icons, see beforeinfo.wind_info). Official guidance: 向かい風 (headwind)
    # -> イン加速つかず・まくり艇が回りやすい (荒れ寄り); 追い風 (tailwind)
    # -> まくり流れやすくイン・差し寄り (内側決着寄り). Course-level ability
    # adjustment was applied above via _wind_adj; here index-level shift.
    head_ms = wind * (weather.get("headwind_factor") or 0)
    tail_ms = wind * (weather.get("tailwind_factor") or 0)
    cross_ms = wind * (weather.get("crosswind_factor") or 0)
    wave_adj = 3 if wave >= 10 else 1.5 if wave >= 5 else 0
    weather_adj = {
        "are": clamp(head_ms * 0.8, 0, 5) - clamp(tail_ms * 0.6, 0, 4)
               + clamp(cross_ms * 0.25, 0, 2) + wave_adj,
        "chu": clamp(head_ms * 0.7, 0, 4.5) - clamp(tail_ms * 0.3, 0, 2)
               + clamp(cross_ms * 0.25, 0, 2) + wave_adj,
        "ana": clamp(head_ms * 0.9, 0, 5.5) - clamp(tail_ms * 0.7, 0, 4.5)
               + clamp(cross_ms * 0.25, 0, 2) + wave_adj,
    }
    race["weather_adj"] = weather_adj
    race_indices(race, race["venue_in_rate"] / 100, race["venue_sample"],
                 ability_key="ability_post", indices_key="indices_post",
                 weather_adj=weather_adj)
    race["indices_delta"] = {k: round(race["indices_post"][k] - race["indices"][k], 1)
                             for k in ("are", "chu", "ana")}
    rp = []
    best_ex = min(race["boats"], key=lambda b: b["post"]["exhibit_time"])
    rp.append(f"展示タイム最速は{best_ex['frame']}号艇 {best_ex['name']} "
              f"{best_ex['post']['exhibit_time']:.2f}（伸び推定{best_ex['post']['nobi']:.0f}/100）")
    moved = [b for b in race["boats"]
             if b["post"].get("course") and b["post"]["course"] != b["frame"]]
    if moved:
        rp.append("スタート展示の進入変更: " + "、".join(
            f"{b['frame']}号艇→{b['post']['course']}コース" for b in moved))
    else:
        rp.append("スタート展示は枠なり進入")
    parts_boats = [b for b in race["boats"] if b["post"]["parts_exchange"]
                   or b["post"]["propeller_new"]]
    for b in parts_boats:
        items = list(b["post"]["parts_exchange"]) + \
            (["プロペラ新"] if b["post"]["propeller_new"] else [])
        rp.append(f"{b['frame']}号艇 部品交換等: {'・'.join(items)}")
    if weather:
        wind_label = weather.get("wind_kind") or ""
        if weather.get("wind_compass"):
            wind_label = f"{weather['wind_compass']}の風・{wind_label}"
        rp.append(f"水面気象（{weather.get('as_of','')}）: {weather.get('condition','')} "
                  f"{wind_label} 風速{weather.get('wind_ms', 0):g}m "
                  f"波高{weather.get('wave_cm', 0):g}cm"
                  + ("（風向き補正は未検証）" if wind_label else ""))
    race["reasons_post"] = rp
    race["tickets_chu_post"] = tickets_chu(race, key="strength_post")
    race["tickets_ana_post"] = tickets_ana(race, key="strength_post")
    race["phase"] = "post"
    race.pop("_comp", None)
    return True

def refresh_beforeinfo(races, target, window_min=30, force=False, now=None):
    """Fetch 直前情報 sequentially for races near deadline (today only by
    default window). Returns summary dict. Races without exhibit data stay
    展示前 (phase=pre) with whatever tilt/parts/weather was available."""
    import beforeinfo as bi
    now = now or dt.datetime.now(bi.JST)
    summary = {"attempted": 0, "post": 0, "pre_only": 0, "errors": []}
    # Fetch upcoming races first, nearest deadline first: exhibit data only
    # appears ~20min before deadline, so venue order would leave the most
    # urgent race until last. Past races (for the record) go after.
    def _mins_to(race):
        hh, mm = map(int, race["deadline"].split(":"))
        deadline = dt.datetime.combine(target, dt.time(hh, mm), tzinfo=bi.JST)
        return (deadline - now).total_seconds() / 60
    ordered = sorted(races, key=lambda r: (_mins_to(r) < 0, _mins_to(r)))
    targets = []
    for race in ordered:
        race.setdefault("phase", "pre")
        if target != now.date() and not force:
            continue
        mins_to = _mins_to(race)
        if not force and race.get("phase") == "post" and (race.get("beforeinfo") or {}).get("has_exhibit"):
            continue  # 展示後は確定情報。再取得せず反映を速くする
        if not force and not (-20 <= mins_to <= window_min):
            continue
        targets.append((race, mins_to))
    # 公式ページの応答が遅いため4並列で取得し、展示後の反映を速くする
    from concurrent.futures import ThreadPoolExecutor
    def _fetch(t):
        race, _ = t
        return bi.fetch_beforeinfo(target, race["venue_code"],
                                   race["race_no"], force=False, interval=0.5)
    with ThreadPoolExecutor(max_workers=4) as ex:
        fetched = list(ex.map(_fetch, targets))
    for (race, mins_to), (parsed, meta) in zip(targets, fetched):
        summary["attempted"] += 1
        if parsed is None:
            summary["errors"].append(
                f"{race['venue']}{race['race_no']}R: {meta.get('error')}")
            continue
        if mins_to < -30:
            bi.mark_final(target, race["venue_code"], race["race_no"])
        if apply_beforeinfo(race, parsed, meta):
            summary["post"] += 1
            append_snapshot_log(race, target, kind="post")
        else:
            summary["pre_only"] += 1
        print(f"  beforeinfo {race['venue']}{race['race_no']}R "
              f"締切{race['deadline']} phase={race['phase']} "
              f"cache={meta.get('from_cache')}", flush=True)
    return summary

# ---------- probability model + odds (v3) ----------
# Plackett-Luce: weight = exp((strength-50)/PL_TEMP). PL_TEMP is fitted on
# 2026-10-01..2026-11-09 (first half of the 90d validation, see
# src/validate_v3.py / output/validation_v3.json) by max log-likelihood of
# the actual 3連単 combo; calibration checked on the second half.
# v4 (src/analyze_v4b.py): per-frame bonus fitted by PL log-likelihood
# (frame2/3 bonus is much smaller than the old linear FRAME_SCORE rule),
# player weight 0.25, temp 28, and first-place power alpha=1.4 (nested:
# 1着確率は w^alpha に比例、2-3着は通常PL). Second-half logloss
# 3.997 (v3) -> 3.920, win-prob bin MAE 3.9pt -> ~1.1pt.
PL_TEMP = 28.0
PL_FRAME_C = 40.0    # legacy linear frame bonus scale (kept for reference)
PL_FRAME_BONUS = {1: 27.08, 2: 3.58, 3: 2.0, 4: -3.79, 5: -9.95, 6: -18.93}
PL_ALPHA = 1.4       # first-place power
PL_PLAYER_W = 0.25   # player-feature score weight in probability model only

def player_score(b):
    """0-100 from player_view: shrunk course top3 rate 60% + avg ST 40%.
    Same formula as validate_v3.player_adj. Neutral 50 if <5 starts.
    Used only in the probability model (display strength/tickets unchanged;
    incorporating it into strength hurt ana ticket ROI in validation)."""
    p = b.get("player") or {}
    if not p.get("starts") or p["starts"] < 5:
        return 50.0
    cs = (p.get("course") or {}).get(str(b["frame"])) or {}
    n = cs.get("n", 0)
    top3 = cs.get("top3_rate", 0) / 100 * n
    shrunk_top3 = (top3 + 0.35 * 10) / (n + 10) * 100
    course_score = norm(shrunk_top3, 15, 75)
    if p.get("avg_st") is not None and p.get("st_n", 0) >= 5:
        st_score = clamp((0.20 - p["avg_st"]) * 1000)
    else:
        st_score = 50.0
    return round(0.6 * course_score + 0.4 * st_score, 1)

def pl_score(b, key="strength"):
    return ((1 - PL_PLAYER_W) * b[key] + PL_PLAYER_W * player_score(b)
            + PL_FRAME_BONUS[b["frame"]])

def pl_combo_probs(race, key="strength"):
    """{combo tuple: probability} for all 120 3連単 combos."""
    w = {b["frame"]: math.exp((pl_score(b, key) - 50) / PL_TEMP)
         for b in race["boats"]}
    total = sum(w.values())
    wa = {f: v ** PL_ALPHA for f, v in w.items()}
    total_a = sum(wa.values())
    probs = {}
    for a, b, c in itertools.permutations(sorted(w), 3):
        probs[(a, b, c)] = (wa[a] / total_a) * (w[b] / (total - w[a])) * \
                           (w[c] / (total - w[a] - w[b]))
    return probs

def ticket_ev_summary(tickets, probs, odds_combos):
    """Per-ticket odds / model prob / 妙味 (prob x odds x 100; 100 = break-even
    in expectation under the model) plus set-level summary. Tickets without
    odds (欠場等) are listed with odds=None and excluded from EV."""
    rows = []
    for t in tickets:
        combo = tuple(t)
        o = odds_combos.get("-".join(map(str, t)))
        prob = probs.get(combo, 0.0)
        rows.append({"combo": list(t), "odds": o,
                     "payout_yen": round(o * 100) if o else None,
                     "model_prob_pct": round(prob * 100, 2),
                     "myomi": round(prob * o * 100) if o else None})
    priced = [r for r in rows if r["odds"]]
    ev_per_point = (sum(r["model_prob_pct"] / 100 * r["odds"] for r in priced)
                    / len(tickets)) if priced else 0.0
    prob_sum = sum(r["model_prob_pct"] for r in rows)
    best = max(priced, key=lambda r: r["myomi"]) if priced else None
    # Conservative tiers: in the first live sample (2026-12-20, 9 races)
    # model prob sums ran above market-implied for most ticket sets, so
    # EV>=100 alone is not treated as a recommendation.
    if ev_per_point >= 1.30:
        verdict = "妙味あり（推奨目安・未検証）"
    elif ev_per_point >= 1.0:
        verdict = "様子見（モデル寄り）"
    else:
        verdict = "見送り目安"
    return {"points": len(tickets), "priced": len(priced),
            "model_prob_sum_pct": round(prob_sum, 1),
            "ev_per_100yen": round(ev_per_point * 100),
            "verdict": verdict,
            "best": best,
            "tickets": sorted(rows, key=lambda r: -(r["myomi"] or 0))}

def attach_odds(race, parsed, meta):
    """Attach odds + model EV for the current phase's ticket sets."""
    post = race.get("phase") == "post"
    key = "strength_post" if post and all(
        "strength_post" in b for b in race["boats"]) else "strength"
    probs = pl_combo_probs(race, key=key)
    chu_t = race.get("tickets_chu_post") if post else race["tickets_chu"]
    ana_t = race.get("tickets_ana_post") if post else race["tickets_ana"]
    race["odds"] = {
        "fetched_at_jst": meta.get("fetched_at_jst"),
        "updated_text": meta.get("updated_text"),
        "phase_at_fetch": "post" if post else "pre",
        "combos": parsed["combos"],
        "chu": ticket_ev_summary(chu_t or race["tickets_chu"], probs, parsed["combos"]),
        "ana": ticket_ev_summary(ana_t or race["tickets_ana"], probs, parsed["combos"]),
        "note": "妙味=モデル確率×オッズ×100（100が損益分岐）。モデル確率は過去検証で較正確認済みだが、オッズに対する妙味の有効性は過去オッズが無く未検証。",
    }
    return race

def refresh_odds(races, target, window_min=35, force=False, now=None):
    """Fetch 3連単 odds sequentially for races near deadline (today only)."""
    import odds as odds_mod
    now = now or dt.datetime.now(odds_mod.JST)
    summary = {"attempted": 0, "ok": 0, "errors": []}
    def _mins_to(race):
        hh, mm = map(int, race["deadline"].split(":"))
        deadline = dt.datetime.combine(target, dt.time(hh, mm), tzinfo=odds_mod.JST)
        return (deadline - now).total_seconds() / 60
    ordered = sorted(races, key=lambda r: (_mins_to(r) < 0, _mins_to(r)))
    targets = []
    for race in ordered:
        if target != now.date() and not force:
            continue
        mins_to = _mins_to(race)
        if not force and not (-5 <= mins_to <= window_min):
            continue
        targets.append((race, mins_to))
    from concurrent.futures import ThreadPoolExecutor
    def _fetch(t):
        race, _ = t
        return odds_mod.fetch_odds(target, race["venue_code"],
                                   race["race_no"], force=False, interval=0.5)
    with ThreadPoolExecutor(max_workers=4) as ex:
        fetched = list(ex.map(_fetch, targets))
    for (race, mins_to), (parsed, meta) in zip(targets, fetched):
        summary["attempted"] += 1
        if parsed is None:
            summary["errors"].append(
                f"{race['venue']}{race['race_no']}R: {meta.get('error')}")
            continue
        if mins_to < -5:
            odds_mod.mark_final(target, race["venue_code"], race["race_no"])
        attach_odds(race, parsed, meta)
        append_snapshot_log(race, target, kind="odds")
        summary["ok"] += 1
        print(f"  odds {race['venue']}{race['race_no']}R 締切{race['deadline']} "
              f"更新{parsed['updated_text']} 中穴妙味{race['odds']['chu']['ev_per_100yen']} "
              f"穴妙味{race['odds']['ana']['ev_per_100yen']} "
              f"cache={meta.get('from_cache')}", flush=True)
    return summary

# ---------- 展示後/オッズ snapshot log (for later validation) ----------
POST_LOG = ROOT / "docs" / "post_log.jsonl"  # docs/は自動更新でcommitされる。data/はresetで消える
_logged_keys = None

def append_snapshot_log(race, target, kind):
    """Append one JSON line per (date, venue, race, kind, fetch time) with
    pre/post indices, exhibit data and odds EV summary. Join later with K
    results to validate 展示後 indices and 妙味. Deduped within the file."""
    global _logged_keys
    if _logged_keys is None:
        _logged_keys = set()
        if POST_LOG.exists():
            for line in POST_LOG.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                    _logged_keys.add(rec.get("_key"))
                except Exception:
                    pass
    fetched = (race.get("beforeinfo") or {}).get("fetched_at_jst") if kind == "post" \
        else (race.get("odds") or {}).get("fetched_at_jst")
    key = f"{target}_{race['venue_code']:02d}_{race['race_no']:02d}_{kind}_{fetched}"
    if key in _logged_keys:
        return
    _logged_keys.add(key)
    rec = {"_key": key, "kind": kind, "date": str(target),
           "venue_code": race["venue_code"], "venue": race["venue"],
           "race_no": race["race_no"], "deadline": race["deadline"],
           "phase": race.get("phase"), "fetched_at_jst": fetched,
           "indices_pre": race.get("indices"),
           "indices_post": race.get("indices_post"),
           "indices_v3_pre": race.get("indices_v3"),
           "indices_v3_post": race.get("indices_v3_post"),
           "tickets_chu": race.get("tickets_chu"),
           "tickets_ana": race.get("tickets_ana"),
           "tickets_chu_post": race.get("tickets_chu_post"),
           "tickets_ana_post": race.get("tickets_ana_post"),
           "boats": [{"frame": b["frame"], "reg_no": b["reg_no"],
                      "strength": b.get("strength"),
                      "strength_post": b.get("strength_post"),
                      "post": {k: v for k, v in (b.get("post") or {}).items()}}
                     for b in race["boats"]],
           "weather": (race.get("beforeinfo") or {}).get("weather")}
    if race.get("odds"):
        rec["odds"] = {"updated_text": race["odds"].get("updated_text"),
                       "combos": race["odds"].get("combos"),
                       "chu_ev": race["odds"]["chu"]["ev_per_100yen"],
                       "ana_ev": race["odds"]["ana"]["ev_per_100yen"],
                       "chu_verdict": race["odds"]["chu"]["verdict"],
                       "ana_verdict": race["odds"]["ana"]["verdict"]}
    POST_LOG.parent.mkdir(parents=True, exist_ok=True)
    with POST_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")

# ---------- backtest ----------
def evaluate(rows, key, ticket_key, band):
    """rows: races with result. Compare top-quintile by index vs all."""
    n = len(rows)
    def stats(sub):
        if not sub: return {"n": 0}
        hits = sum(1 for r in sub if band[0] <= r["result"]["payout3"] <= band[1])
        man = sum(1 for r in sub if r["result"]["payout3"] >= 10000)
        chu_band = sum(1 for r in sub if 2000 <= r["result"]["payout3"] <= 9990)
        stake = sum(len(r[ticket_key]) * 100 for r in sub)
        ret = sum(r["result"]["payout3"] for r in sub if r["result"]["combo"] in r[ticket_key])
        ticket_hits = sum(1 for r in sub if r["result"]["combo"] in r[ticket_key])
        return {"n": len(sub), "band_hits": hits, "band_rate": round(hits/len(sub)*100,1),
                "chu_band": chu_band, "chu_rate": round(chu_band/len(sub)*100,1),
                "manshu": man, "manshu_rate": round(man/len(sub)*100,1),
                "ticket_hits": ticket_hits, "stake": stake, "return": ret,
                "roi": round(ret/stake*100,1) if stake else None,
                "avg_payout": round(sum(r["result"]["payout3"] for r in sub)/len(sub))}
    srt = sorted(rows, key=lambda r: -r["indices"][key])
    top20 = srt[:max(1, n // 5)]; top10 = srt[:max(1, n // 10)]; bottom20 = srt[-max(1, n // 5):]
    # index decile-ish: quintiles band rate
    quint = []
    for i in range(5):
        sub = srt[i*n//5:(i+1)*n//5]
        quint.append(stats(sub))
    return {"all": stats(rows), "top20": stats(top20), "top10": stats(top10),
            "bottom20": stats(bottom20), "quintiles_top_to_bottom": quint}


X_VOICES = ROOT / "data" / "x_voices.json"
def attach_x_voices(races, date_str):
    """Merge X 足評価コメント (data/x_voices.json, manually curated from X
    search near deadline; 未検証) into races. Per-boat x_adj = clamp(sum of
    sentiment, -2, +2). Already-post races get strength/indices recomputed
    by the delta vs the previously applied x_adj."""
    try:
        all_voices = json.loads(X_VOICES.read_text(encoding="utf-8"))
    except Exception:
        return 0
    day = all_voices.get(date_str) or {}
    attached = 0
    for race in races:
        entry = day.get(f"{race['venue']}-{race['race_no']}")
        if not entry or not entry.get("voices"):
            continue
        race["x_voices"] = entry
        attached += 1
        changed = False
        for b in race["boats"]:
            sentiment = sum(v.get("sentiment", 0) for v in entry["voices"]
                            if v.get("frame") == b["frame"])
            new_adj = clamp(sentiment, -2, 2)
            b["x_adj"] = new_adj
            post = b.get("post") or {}
            if race.get("phase") == "post" and "strength_post" in b:
                delta = new_adj - (post.get("x_adj_applied") or 0)
                if delta:
                    b["strength_post"] = round(clamp(b["strength_post"] + delta), 1)
                    if "ability_post" in b:
                        b["ability_post"] = round(clamp(b["ability_post"] + delta), 1)
                    post["x_adj_applied"] = new_adj
                    changed = True
        if changed:
            race_indices(race, race["venue_in_rate"] / 100, race["venue_sample"],
                         ability_key="ability_post", indices_key="indices_post",
                         weather_adj=race.get("weather_adj") or {})
            race["indices_delta"] = {k: round(race["indices_post"][k] - race["indices"][k], 1)
                                     for k in ("are", "chu", "ana")}
            race["tickets_chu_post"] = tickets_chu(race, key="strength_post")
            race["tickets_ana_post"] = tickets_ana(race, key="strength_post")
    return attached


def refresh_deadlines(races, target):
    """Official 締切予定時刻 can change during the day (順延等). The morning
    program file (B) keeps the original times, so re-fetch each venue's
    racelist page and overwrite deadlines with the current official ones.
    The same page's day tabs show e.g. 「1月1日順延」 when the whole day is
    cancelled/postponed; detect that for the target date so cancelled
    venues can be dropped (their program-file races and tickets are void).
    Returns summary dict including cancelled venue codes/names."""
    hd = target.strftime("%Y%m%d")
    codes = sorted({r["venue_code"] for r in races})
    cancel_re = re.compile(rf"{target.month}月{target.day}日\s*(順延|中止)")
    def fetch(code):
        url = (f"https://www.boatrace.jp/owpc/pc/race/racelist"
               f"?rno=1&jcd={code:02d}&hd={hd}")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            html = resp.read().decode("utf-8", "replace")
        # Day tab markup is 「1月1日<span>順延</span>」: a tag sits between
        # the date and 順延/中止, so strip tags before matching.
        text = unicodedata.normalize(
            "NFKC", re.sub(r"<[^>]+>", " ", html))
        cancelled = bool(cancel_re.search(text))
        m = re.search(r"締切予定時刻</td>(.*?)</tr>", html, re.S)
        if not m:
            return code, None, cancelled
        times = re.findall(r">(\d{1,2}:\d{2})<", m.group(1))
        return code, times if len(times) == 12 else None, cancelled
    def safe(code):
        try:
            return fetch(code)
        except Exception:
            return code, None, False
    results, errors, cancelled_codes = {}, 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for code, times, cancelled in ex.map(safe, codes):
            if cancelled:
                cancelled_codes.append(code)
            if times:
                results[code] = times
            else:
                errors += 1
    changed = 0
    for race in races:
        times = results.get(race["venue_code"])
        if not times:
            continue
        new = times[race["race_no"] - 1]
        new = f"{int(new.split(':')[0]):02d}:{new.split(':')[1]}"
        if new != race["deadline"]:
            race["deadline_original"] = race.get("deadline_original", race["deadline"])
            race["deadline"] = new
            race["deadline_changed"] = True
            changed += 1
    return {"venues": len(results), "errors": errors, "changed": changed,
            "cancelled": sorted(cancelled_codes),
            "cancelled_names": [VENUES.get(c, str(c)) for c in sorted(cancelled_codes)]}

def drop_cancelled(races, deadline_summary):
    """Remove not-yet-finished races of venues cancelled/postponed today.
    Finished races (result attached) stay: they really happened."""
    codes = set((deadline_summary or {}).get("cancelled") or [])
    if not codes:
        return races
    kept = [r for r in races
            if r["venue_code"] not in codes or r.get("result")]
    print(f"cancelled venues {sorted(codes)}: dropped "
          f"{len(races) - len(kept)} races", flush=True)
    return kept



def refresh_results(races, target):
    """Same-day results from official resultlist per venue: 3連単 combo +
    payout for finished races."""
    hd = target.strftime("%Y%m%d")
    codes = sorted({r["venue_code"] for r in races})
    def fetch(code):
        url = (f"https://www.boatrace.jp/owpc/pc/race/resultlist"
               f"?jcd={code:02d}&hd={hd}")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            html = resp.read().decode("utf-8", "replace")
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        out = {}
        for m in re.finditer(r"(\d{1,2})R\s+(\d)\s*-\s*(\d)\s*-\s*(\d)\s*&yen;([\d,]+)", text):
            out[int(m.group(1))] = {"combo": [int(m.group(2)), int(m.group(3)), int(m.group(4))],
                                    "payout3": int(m.group(5).replace(",", ""))}
        return code, out
    def safe(code):
        try:
            return fetch(code)
        except Exception:
            return code, {}
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for code, out in ex.map(safe, codes):
            results[code] = out
    n = 0
    for race in races:
        res = results.get(race["venue_code"], {}).get(race["race_no"])
        if res:
            race["result"] = res
            n += 1
    return {"finished": n}

def sync_docs():
    """GitHub Pages (branch /docs) copy of the public site."""
    import shutil
    docs = ROOT / "docs"
    docs.mkdir(exist_ok=True)
    for name in ("index.html", "style.css", "app.js", "data.json"):
        src = ROOT / "public" / name
        if src.exists():
            shutil.copyfile(src, docs / name)

def beforeinfo_only(args):
    """Light refresh: existing public/data.json + 直前情報 -> 展示後 indices."""
    data_path = ROOT / "public" / "data.json"
    data = json.loads(data_path.read_text(encoding="utf-8"))
    target = dt.date.fromisoformat(data["date"])
    attach_x_voices(data["races"], data["date"])
    data["deadline_summary"] = refresh_deadlines(data["races"], target)
    data["result_summary"] = refresh_results(data["races"], target)
    data["races"] = drop_cancelled(data["races"], data["deadline_summary"])
    cancelled_names = data["deadline_summary"].get("cancelled_names") or []
    # Once dropped, the venue no longer appears in races, so later cycles
    # cannot re-detect it; keep the notice for the rest of the day.
    data["cancelled_venues"] = sorted(
        set(cancelled_names) | set(data.get("cancelled_venues") or []))
    data["race_count"] = len(data["races"])
    data["venues"] = sorted({r["venue"] for r in data["races"]})
    summary = refresh_beforeinfo(data["races"], target,
                                 window_min=args.beforeinfo_window)
    if getattr(args, "odds", False):
        data["odds_summary"] = refresh_odds(
            data["races"], target, window_min=args.odds_window)
        data["odds_count"] = sum(1 for r in data["races"] if r.get("odds"))
    now_jst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    data["generated_at_jst"] = now_jst.strftime("%Y-%m-%d %H:%M JST")
    data["post_count"] = sum(1 for r in data["races"] if r.get("phase") == "post")
    data["beforeinfo_summary"] = summary
    data_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    sync_docs()
    print("beforeinfo-only:", summary, "post_count:", data["post_count"])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=str(dt.date.today()), help="target program date YYYY-MM-DD")
    ap.add_argument("--history-days", type=int, default=90, help="backtest history days before target")
    ap.add_argument("--warmup-days", type=int, default=10, help="days used only for venue stats")
    ap.add_argument("--history-end", default=None, help="last history date YYYY-MM-DD (default: day before target)")
    ap.add_argument("--player-days", type=int, default=60,
                    help="days of K detail used for player features (before target)")
    ap.add_argument("--beforeinfo", action="store_true",
                    help="also fetch 直前情報 for races near deadline (today)")
    ap.add_argument("--beforeinfo-window", type=int, default=30,
                    help="fetch races with deadline within this many minutes ahead")
    ap.add_argument("--beforeinfo-only", action="store_true",
                    help="light mode: load public/data.json, refresh 展示後 only")
    ap.add_argument("--odds", action="store_true",
                    help="also fetch 3連単 odds for races near deadline (today)")
    ap.add_argument("--odds-window", type=int, default=35,
                    help="fetch odds for races with deadline within this many minutes ahead")
    ap.add_argument("--out", default=None, help="data.json output path (default public/data.json)")
    args = ap.parse_args()
    if args.beforeinfo_only:
        return beforeinfo_only(args)
    target = dt.date.fromisoformat(args.date)
    hist_end = dt.date.fromisoformat(args.history_end) if args.history_end else target - dt.timedelta(days=1)
    hist_start = hist_end - dt.timedelta(days=args.history_days - 1)
    hist_days = [hist_start + dt.timedelta(days=i) for i in range(args.history_days)]
    print(f"target={target} history={hist_days[0]}..{hist_days[-1]}")
    player_start = target - dt.timedelta(days=args.player_days)
    player_days = [player_start + dt.timedelta(days=i)
                   for i in range(args.player_days)
                   if player_start + dt.timedelta(days=i) < hist_start]
    jobs = [("B", d) for d in hist_days] + [("K", d) for d in hist_days] + \
           [("K", d) for d in player_days] + [("B", target)]
    fetched = fetch_many(jobs)
    failures = [f"{k} {d}: {note}" for (k, d), (p, note) in fetched.items() if p is None]
    for f in failures: print("FAIL", f)

    # parse history
    programs, results_by_day, parse_report = {}, {}, []
    for d in hist_days + [target]:
        p, _ = fetched[("B", d)]
        if p:
            races, unparsed = parse_program(read_lzh_text(p), d)
            programs[d] = races
            parse_report.append({"date": str(d), "kind": "B", "races": len(races),
                "boats": sum(len(r["boats"]) for r in races),
                "races_not_6boats": sum(1 for r in races if len(r["boats"]) != 6),
                "unparsed_boat_lines": len(unparsed)})
    for d in hist_days:
        p, _ = fetched[("K", d)]
        if p:
            results_by_day[d] = parse_results(read_lzh_text(p), d)
            parse_report.append({"date": str(d), "kind": "K", "results": len(results_by_day[d])})

    # player features: K detail rows strictly before target date, grouped
    # by day so hist races get prior-60d stats (no leakage) and the target
    # day uses exactly the prior 60 days (v4 training definition).
    details_by_day = {}
    for d in player_days + hist_days:
        if d >= target:
            continue
        pth, _ = fetched.get(("K", d), (None, None))
        if pth:
            details_by_day[d] = parse_result_details(read_lzh_text(pth))
            for _r in details_by_day[d]:
                _r["_date"] = d

    def player_stats_prior(day, days=60):
        rows = []
        for k in range(1, days + 1):
            rows.extend(details_by_day.get(day - dt.timedelta(days=k), []))
        return build_player_stats(rows, today=day)

    player_stats = player_stats_prior(target)
    print(f"player stats: {len(player_stats)} racers (prior 60d before {target})")

    # venue stats: expanding window from prior days only (no leakage).
    # [in_wins, races, manshu, payout>=2000] for v4 venue features.
    venue_stats = defaultdict(lambda: [0, 0, 0, 0])
    def venue_rate(code):
        w, n = venue_stats[code][0], venue_stats[code][1]
        if n < 30:  # shrink to 55% prior
            return (w + 0.55 * 30) / (n + 30), n
        return w / n, n
    def venue_feats(code):
        w, n, man, are = venue_stats[code]
        return {"v_man_exp": (man + 0.16 * 100) / (n + 100),
                "v_are_exp": (are + 0.56 * 100) / (n + 100)}

    backtest_rows, all_hist_rows = [], []
    for i, d in enumerate(hist_days):
        day_races = programs.get(d, [])
        day_results = results_by_day.get(d, {})
        day_pstats = player_stats_prior(d)
        for race in day_races:
            if sorted(b["frame"] for b in race["boats"]) != [1, 2, 3, 4, 5, 6]:
                continue  # 5艇立て等は指数・検証対象外
            rate, n = venue_rate(race["venue_code"])
            for b in race["boats"]:
                b["player"] = player_view(b["reg_no"], day_pstats, b["frame"])
            race_indices(race, rate, n,
                         venue_feats=venue_feats(race["venue_code"]))
            race["tickets_chu"] = tickets_chu(race)
            race["tickets_ana"] = tickets_ana(race)
            res = day_results.get((race["venue_code"], race["race_no"]))
            if res and len(race["boats"]) == 6:
                race["result"] = res
                all_hist_rows.append(race)
                if i >= args.warmup_days:
                    backtest_rows.append(race)
        # update venue stats AFTER scoring the day
        for (code, rn), res in day_results.items():
            venue_stats[code][1] += 1
            if res["combo"][0] == 1:
                venue_stats[code][0] += 1
            if res["payout3"] >= 10000:
                venue_stats[code][2] += 1
            if res["payout3"] >= 2000:
                venue_stats[code][3] += 1

    bt = {
        "period": f"{hist_days[args.warmup_days]}..{hist_days[-1]}",
        "warmup_period": f"{hist_days[0]}..{hist_days[args.warmup_days-1]}",
        "races": len(backtest_rows),
        "chu_index_vs_chu_band_2000_9990": evaluate(backtest_rows, "chu", "tickets_chu", (2000, 9990)),
        "ana_index_vs_manshu_10000plus": evaluate(backtest_rows, "ana", "tickets_ana", (10000, 10**9)),
        "are_index_vs_2000plus": evaluate(backtest_rows, "are", "tickets_ana", (2000, 10**9)),
        "venue_in_rates": {VENUES[c]: {"rate": round(v[0]/v[1]*100,1) if v[1] else None, "n": v[1]}
                           for c, v in sorted(venue_stats.items())},
        "payout_distribution": {
            "under_2000": sum(1 for r in backtest_rows if r["result"]["payout3"] < 2000),
            "2000_9990": sum(1 for r in backtest_rows if 2000 <= r["result"]["payout3"] <= 9990),
            "10000plus": sum(1 for r in backtest_rows if r["result"]["payout3"] >= 10000)},
        "in_win_rate_all": round(sum(1 for r in backtest_rows if r["result"]["combo"][0]==1)/len(backtest_rows)*100,1) if backtest_rows else None,
    }

    # target day
    target_races = [r for r in programs.get(target, [])
                    if sorted(b["frame"] for b in r["boats"]) == [1, 2, 3, 4, 5, 6]]
    for race in target_races:
        rate, n = venue_rate(race["venue_code"])
        enrich_boats(race, player_stats)
        race_indices(race, rate, n,
                     venue_feats=venue_feats(race["venue_code"]))
        race["indices_pre"] = race["indices"]
        race["tickets_chu"] = tickets_chu(race)
        race["tickets_ana"] = tickets_ana(race)
        race["reasons"] = reasons(race)
        race["phase"] = "pre"
        race.pop("_comp", None)
        for b in race["boats"]:
            b.pop("series_n", None)
    attach_x_voices(target_races, str(target))
    deadline_summary = refresh_deadlines(target_races, target)
    refresh_results(target_races, target)
    target_races = drop_cancelled(target_races, deadline_summary)
    beforeinfo_summary = None
    if args.beforeinfo:
        beforeinfo_summary = refresh_beforeinfo(
            target_races, target, window_min=args.beforeinfo_window)
        print("beforeinfo:", beforeinfo_summary)
    odds_summary = None
    if args.odds:
        odds_summary = refresh_odds(target_races, target,
                                    window_min=args.odds_window)
        print("odds:", odds_summary)
    target_races.sort(key=lambda r: (r["deadline"], r["venue_code"], r["race_no"]))

    now_jst = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
    data = {
        "site": "Rindoll Boat Magic", "version": "v4",
        "date": str(target), "generated_at_jst": now_jst.strftime("%Y-%m-%d %H:%M JST"),
        "source": "BOAT RACE公式ダウンロード由来 番組表・競走成績 (www1.mbrace.or.jp) + 公式直前情報 (boatrace.jp)",
        "note": "統計モデル指数（90日12,064Rで学習・前後半検証済み、AI指数とは名乗りません）。展示前=番組表ベース、展示後=直前情報で補正（未検証）。オッズ連携あり（締切近接レースのみ、妙味は未検証）。数値はすべて○/100（50=中央値レース）。",
        "venues": sorted({r["venue"] for r in target_races}),
        "cancelled_venues": deadline_summary.get("cancelled_names") or [],
        "deadline_summary": deadline_summary,
        "race_count": len(target_races),
        "post_count": sum(1 for r in target_races if r.get("phase") == "post"),
        "beforeinfo_summary": beforeinfo_summary,
        "odds_summary": odds_summary,
        "odds_count": sum(1 for r in target_races if r.get("odds")),
        "backtest_summary": {"period": bt["period"], "races": bt["races"],
            "chu_top20": bt["chu_index_vs_chu_band_2000_9990"]["top20"],
            "chu_all": bt["chu_index_vs_chu_band_2000_9990"]["all"],
            "ana_top20": bt["ana_index_vs_manshu_10000plus"]["top20"],
            "ana_all": bt["ana_index_vs_manshu_10000plus"]["all"]},
        "races": target_races,
    }
    (ROOT / "public").mkdir(exist_ok=True)
    out_path = Path(args.out) if args.out else ROOT / "public" / "data.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if not args.out:
        sync_docs()
    (ROOT / "output").mkdir(exist_ok=True)
    (ROOT / "output" / "backtest.json").write_text(json.dumps(
        {"backtest": bt, "parse_report": parse_report, "fetch_failures": failures,
         "history_races_with_result": len(all_hist_rows)}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"target_races": len(target_races), "venues": data["venues"],
                      "backtest_races": bt["races"], "failures": failures}, ensure_ascii=False))
    print("chu top20", bt["chu_index_vs_chu_band_2000_9990"]["top20"])
    print("chu all  ", bt["chu_index_vs_chu_band_2000_9990"]["all"])
    print("ana top20", bt["ana_index_vs_manshu_10000plus"]["top20"])
    print("ana all  ", bt["ana_index_vs_manshu_10000plus"]["all"])
    print("are top20", bt["are_index_vs_2000plus"]["top20"])

if __name__ == "__main__":
    main()
