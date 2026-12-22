#!/usr/bin/env python3
"""BOAT RACE official 3連単 odds fetch + parse (v3).

Source: https://www.boatrace.jp/owpc/pc/race/odds3t?rno=<R>&jcd=<venue>&hd=<YYYYMMDD>
Verified 2026-12-20 19:06 JST on 大村11R (HTTP 200, オッズ更新時間 19:02):
  - Grid: columns are 1着=1..6; each column repeats (2着 rowspan=4, 3着, odds).
  - Odds like 6.6 / 1109 (no decimal for >=1000). 欠場等で発売なしの組み合わせは
    空欄になり得るため、数値でないセルはスキップする。
Fetches are sequential with an interval and cached under data/odds/ (TTL 5min,
odds move until deadline). Same access pattern as beforeinfo.py.
"""
import datetime as dt
import html
import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "odds"
JST = dt.timezone(dt.timedelta(hours=9))
UA = "RindollBoatMagic/0.3 (personal prototype; sequential, cached)"


def _text(fragment):
    t = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


def parse_odds3t(page):
    """Parse one odds3t page. Returns {"combos": {"1-2-3": odds, ...},
    "updated_text": "19:02"} or None if the grid is absent."""
    m = re.search(r"オッズ更新時間\s*([0-9]{1,2}:[0-9]{2})", _text(page))
    updated_text = m.group(1) if m else None
    start = page.find("3連単オッズ")
    if start < 0:
        return None
    tbody = re.search(r'<tbody class="is-p3-0">(.*?)</tbody>', page[start:], re.S)
    if not tbody:
        return None
    combos = {}
    # carry[col] = 2着 boat carried by rowspan for that 1着 column (0..5)
    carry = [None] * 6
    for row in re.findall(r"<tr>(.*?)</tr>", tbody.group(1), re.S):
        cells = re.findall(r'<td([^>]*)>(.*?)</td>', row, re.S)
        col = 0
        i = 0
        while i < len(cells) and col < 6:
            attrs, body = cells[i]
            if 'rowspan="4"' in attrs:
                # 2着 cell for this column, followed by 3着 + odds
                second = _text(body)
                if not re.fullmatch(r"[1-6]", second):
                    return None
                carry[col] = int(second)
                i += 1
                if i + 1 >= len(cells):
                    return None
                third, odds = _text(cells[i][1]), _text(cells[i + 1][1])
                i += 2
            else:
                # 3着 + odds, 2着 carried from rowspan
                if i + 1 >= len(cells):
                    return None
                third, odds = _text(body), _text(cells[i + 1][1])
                i += 2
            if carry[col] is not None and re.fullmatch(r"[1-6]", third):
                try:
                    value = float(odds.replace(",", ""))
                except ValueError:
                    value = None
                if value and value > 0:
                    combos[f"{col + 1}-{carry[col]}-{third}"] = value
            col += 1
    if len(combos) < 100:  # normally 120; allow a few 欠場 blanks
        return None
    return {"combos": combos, "updated_text": updated_text}


def fetch_odds(date, venue_code, race_no, force=False, interval=6.0,
               cache_ttl_min=5):
    """Fetch (or reuse cache) one race's 3連単 odds.
    Returns (parsed|None, meta dict)."""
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
            if age_min < cache_ttl_min or meta.get("final"):
                parsed = parse_odds3t(html_path.read_text(encoding="utf-8", errors="replace"))
                if parsed:
                    meta["from_cache"] = True
                    return parsed, meta
        except Exception:
            pass
    url = (f"https://www.boatrace.jp/owpc/pc/race/odds3t"
           f"?rno={race_no}&jcd={venue_code:02d}&hd={hd}")
    last_err = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=25) as r:
                page = r.read().decode("utf-8", errors="replace")
            parsed = parse_odds3t(page)
            if not parsed:
                return None, {"url": url, "error": "parse failed (no odds grid)"}
            html_path.write_text(page, encoding="utf-8")
            meta = {"url": url, "fetched_at_iso": now.isoformat(),
                    "fetched_at_jst": now.strftime("%Y-%m-%d %H:%M JST"),
                    "updated_text": parsed["updated_text"],
                    "combos": len(parsed["combos"]), "from_cache": False}
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
            if interval:
                time.sleep(interval)
            return parsed, meta
        except Exception as e:  # 403 seen on boatrace.jp before: back off once
            last_err = e
            if attempt == 0:
                time.sleep(20 if "403" in str(e) else 4)
    return None, {"url": url, "error": f"fetch failed: {last_err}"}


def mark_final(date, venue_code, race_no):
    """Mark cached odds final (deadline passed) so they are never refetched;
    the last pre-deadline snapshot stays for later EV validation."""
    meta_path = CACHE / f"{date:%Y%m%d}_{venue_code:02d}_{race_no:02d}.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["final"] = True
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
        except Exception:
            pass
