#!/usr/bin/env python3
"""BOAT RACE official before-race info (直前情報) fetch + parse.

Source: https://www.boatrace.jp/owpc/pc/race/beforeinfo?rno=<R>&jcd=<venue>&hd=<YYYYMMDD>
Verified 2026-12-20 on 下関6R / 大村7R / 蒲郡7R:
  - Per boat: 体重, 展示タイム (blank until ~20min before deadline), チルト,
    プロペラ (「新」when changed), 部品交換 labels, 調整重量, 前走成績.
  - スタート展示: course order rows (boat number + ST, F.02 = flying -0.02).
  - 水面気象情報: 気温/天候/風速/水温/波高 (as of a previous race).
  - オリジナル展示タイム (直線/まわり足/一周) is NOT on this page.
Fetches are sequential with an interval and cached under data/beforeinfo/.
"""
import datetime as dt, html, json, math, re, time
import urllib.request, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "beforeinfo"
JST = dt.timezone(dt.timedelta(hours=9))
UA = "RindollBoatMagic/0.2 (personal prototype; sequential, cached)"


def _text(fragment):
    t = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


# Wind direction icons (verified 2026-12-20 by inspecting official CSS/PNG):
# is-windN (N=1..16) is an arrow in the 水面気象 diagram (stand at bottom,
# marks horizontal, boats travel left->right toward 1マーク on the home
# straight): 1=up, 5=right, 9=down, 13=left, clockwise in 22.5deg steps.
# is-wind17 = no wind. is-directionN is the compass: north lies at diagram
# angle (N-1)*22.5deg clockwise from up. Cross-checked against venue facts
# (平和島 1M north/summer tailwind, 多摩川 east tailwind/west headwind,
# 芦屋・浜名湖 NW tailwind): arrow rightward component = 追い風 (tailwind,
# pushes boats toward 1M), leftward = 向かい風 (headwind), vertical = 横風.
WIND_COMPASS = ["北", "北北東", "北東", "東北東", "東", "東南東", "南東", "南南東",
                "南", "南南西", "南西", "西南西", "西", "西北西", "北西", "北北西"]

def wind_info(wind_code, direction_code):
    """Classify wind from icon codes. Returns dict or None."""
    if wind_code is None:
        return None
    if wind_code == 17:
        return {"wind_code": 17, "wind_kind": "無風", "wind_compass": None,
                "tailwind_factor": 0.0, "headwind_factor": 0.0,
                "crosswind_factor": 0.0, "crosswind_toward_stand": False}
    if not (1 <= wind_code <= 16):
        return None
    angle = math.radians((wind_code - 1) * 22.5)  # clockwise from up
    horiz = math.sin(angle)   # +right (tailwind) / -left (headwind)
    vert = -math.cos(angle)   # +down (toward stand) / -up (away from stand)
    if horiz >= 0.38:
        kind = "追い風"
    elif horiz <= -0.38:
        kind = "向かい風"
    else:
        kind = "横風"
    compass = None
    if direction_code and 1 <= direction_code <= 16:
        north_angle = (direction_code - 1) * 22.5
        bearing_to = ((wind_code - 1) * 22.5 - north_angle) % 360
        bearing_from = (bearing_to + 180) % 360
        compass = WIND_COMPASS[int((bearing_from + 11.25) // 22.5) % 16]
    return {"wind_code": wind_code, "direction_code": direction_code,
            "wind_kind": kind, "wind_compass": compass,
            "tailwind_factor": round(max(horiz, 0.0), 2),
            "headwind_factor": round(max(-horiz, 0.0), 2),
            "crosswind_factor": round(abs(vert), 2),
            "crosswind_toward_stand": vert > 0}

def parse_beforeinfo(page):
    """Parse one beforeinfo HTML page. Returns dict or None if no boat table."""
    boats = {}
    # Each boat is a <tbody class="is-fs12 ..."> block in the is-w748 table.
    for block in re.findall(r'<tbody class="is-fs12[^"]*">(.*?)</tbody>', page, re.S):
        m = re.search(r'is-boatColor([1-6]) is-fs14" rowspan="4">\s*([1-6])', block)
        if not m:
            continue
        frame = int(m.group(2))
        toban = re.search(r'toban=(\d{4})', block)
        weight = re.search(r'rowspan="2">([\d.]+)kg</td>', block)
        # plain rowspan=4 cells: 写真 / 展示タイム / チルト / プロペラ
        cells = re.findall(r'<td rowspan="4">(.*?)</td>', block, re.S)
        exhibit = tilt = propeller = None
        if len(cells) >= 4:
            ex = _text(cells[1])
            exhibit = float(ex) if re.fullmatch(r"\d\.\d{2}", ex) else None
            ti = _text(cells[2])
            tilt = float(ti) if re.fullmatch(r"-?\d\.\d", ti) else None
            propeller = _text(cells[3]) or None
        parts = [_text(x) for x in re.findall(r'<li[^>]*>(.*?)</li>', block, re.S)]
        parts = [p for p in parts if p]
        adjust = re.search(r'<td rowspan="2">(-?[\d.]+)</td>\s*<td>ST</td>', block)
        boats[frame] = {
            "frame": frame,
            "reg_no": toban.group(1) if toban else None,
            "weight_kg": float(weight.group(1)) if weight else None,
            "exhibit_time": exhibit,
            "tilt": tilt,
            "propeller_new": propeller == "新",
            "parts_exchange": parts,
            "adjust_weight": float(adjust.group(1)) if adjust else None,
            "course": None, "start_st": None, "start_st_raw": None,
        }
    if len(boats) != 6:
        return None
    # Start exhibition: rows in course order 1..6.
    start = re.findall(
        r'table1_boatImage1Number is-type([1-6])">([1-6])</span>.*?'
        r'table1_boatImage1Time[^"]*">([^<]+)</span>', page, re.S)
    for course_i, (typ, boat_no, st_raw) in enumerate(start[:6], start=1):
        b = boats.get(int(boat_no))
        if not b:
            continue
        st_raw = st_raw.strip()
        b["course"] = course_i
        b["start_st_raw"] = st_raw
        if st_raw.startswith("F"):
            b["start_st"] = -float("0" + st_raw[1:]) if re.fullmatch(r"F\.\d{2}", st_raw) else None
        elif re.fullmatch(r"\.\d{2}", st_raw):
            b["start_st"] = float("0" + st_raw)
    # Weather
    weather = {}
    wm = re.search(r'水面気象情報\s*([^<]+)</p>', page)
    if wm:
        weather["as_of"] = _text(wm.group(1))
    for label, key in [("気温", "temp_c"), ("風速", "wind_ms"),
                       ("水温", "water_temp_c"), ("波高", "wave_cm")]:
        m = re.search(label + r'</span>\s*<span class="weather1_bodyUnitLabelData">([^<]+)</span>', page)
        if m:
            num = re.search(r"[\d.]+", m.group(1))
            weather[key] = float(num.group(0)) if num else None
    m = re.search(r'is-weather">\s*<p class="weather1_bodyUnitImage[^"]*"></p>\s*'
                  r'<div class="weather1_bodyUnitLabel">\s*'
                  r'<span class="weather1_bodyUnitLabelTitle">([^<]+)</span>', page)
    if m:
        weather["condition"] = _text(m.group(1))
    wm2 = re.search(r'is-windDirection">\s*<p class="weather1_bodyUnitImage is-wind(\d+)"></p>', page)
    dm = re.search(r'is-direction">\s*<p class="weather1_bodyUnitImage is-direction(\d+)"></p>', page)
    wi = wind_info(int(wm2.group(1)) if wm2 else None,
                   int(dm.group(1)) if dm else None)
    if wi:
        weather.update(wi)
    has_exhibit = any(b["exhibit_time"] is not None for b in boats.values())
    has_start = any(b["course"] is not None for b in boats.values())
    return {"boats": boats, "weather": weather or None,
            "has_exhibit": has_exhibit, "has_start_exhibition": has_start}


def fetch_beforeinfo(date, venue_code, race_no, force=False, interval=6.0,
                     cache_ttl_min=10):
    """Fetch (or reuse cache) one race. Returns (parsed|None, meta dict).
    Cache reuse: fresh cache (<cache_ttl_min) always; older cache with exhibit
    data is reused only when the deadline is long past (handled by caller
    passing force=False and deadline_passed=True via meta check outside)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    hd = f"{date:%Y%m%d}"
    stem = f"{hd}_{venue_code:02d}_{race_no:02d}"
    html_path, meta_path = CACHE / f"{stem}.html", CACHE / f"{stem}.json"
    now = dt.datetime.now(JST)
    if html_path.exists() and meta_path.exists() and not force:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            fetched = dt.datetime.fromisoformat(meta["fetched_at_iso"])
            age_min = (now - fetched).total_seconds() / 60
            ttl = cache_ttl_min if meta.get("has_exhibit") else 5
            if age_min < ttl or meta.get("final"):
                parsed = parse_beforeinfo(html_path.read_text(encoding="utf-8", errors="replace"))
                if parsed:
                    meta["from_cache"] = True
                    return parsed, meta
        except Exception:
            pass
    url = (f"https://www.boatrace.jp/owpc/pc/race/beforeinfo"
           f"?rno={race_no}&jcd={venue_code:02d}&hd={hd}")
    last_err = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                page = r.read().decode("utf-8", errors="replace")
            parsed = parse_beforeinfo(page)
            if not parsed:
                return None, {"url": url, "error": "parse failed (no 6-boat table)"}
            html_path.write_text(page, encoding="utf-8")
            meta = {"url": url, "fetched_at_iso": now.isoformat(),
                    "fetched_at_jst": now.strftime("%Y-%m-%d %H:%M JST"),
                    "has_exhibit": parsed["has_exhibit"],
                    "has_start_exhibition": parsed["has_start_exhibition"],
                    "from_cache": False}
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            if interval:
                time.sleep(interval)
            return parsed, meta
        except Exception as e:  # network / HTTP (403 seen 2026-12-20: back off)
            last_err = e
            if attempt == 0:
                time.sleep(20 if "403" in str(e) else 4)
    return None, {"url": url, "error": f"fetch failed: {last_err}"}


def mark_final(date, venue_code, race_no):
    """Mark cached page final (deadline long past + exhibit present) so it is
    never refetched."""
    meta_path = CACHE / f"{date:%Y%m%d}_{venue_code:02d}_{race_no:02d}.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("has_exhibit"):
                meta["final"] = True
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass
