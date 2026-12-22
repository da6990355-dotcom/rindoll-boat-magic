#!/usr/bin/env python3
"""Build a single-file HTML (inline CSS/JS/data) for chat attachment viewing."""
import json, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
pub = root / "public"
html = (pub / "index.html").read_text(encoding="utf-8")
css = (pub / "style.css").read_text(encoding="utf-8")
js = (pub / "app.js").read_text(encoding="utf-8")
data = (pub / "data.json").read_text(encoding="utf-8")
# app.js: use embedded data when present instead of fetch
js = js.replace('fetch("data.json").then(r => r.json())',
                '(window.__BOAT_DATA__ ? Promise.resolve(window.__BOAT_DATA__) : fetch("data.json").then(r => r.json()))')
html = html.replace('<link rel="stylesheet" href="style.css">', f"<style>\n{css}\n</style>")
html = html.replace('<script src="app.js"></script>',
                    f"<script>window.__BOAT_DATA__={data};</script>\n<script>\n{js}\n</script>")
out = root / "Rindoll-Boat-Magic.html"
out.write_text(html, encoding="utf-8")
print(out, len(html))
