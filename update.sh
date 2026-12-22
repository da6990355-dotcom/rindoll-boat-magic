#!/usr/bin/env bash
# Rindoll Boat Magic v3: fetch -> indices -> public/data.json (+ docs/ copy)
# Usage:
#   ./update.sh                    # 翌日分（JST）展示前を生成
#   ./update.sh 2026-12-20         # 日付指定
#   ./update.sh 2026-12-20 --beforeinfo   # 当日分＋直前情報で展示後も更新
#   ./update.sh --beforeinfo-only  # 軽い更新: 既存data.jsonに展示後だけ反映
#   ./update.sh --beforeinfo-only --odds  # 展示後＋締切近接レースのオッズ妙味も反映
#   ./update.sh 2026-12-20 --beforeinfo --odds  # 当日分＋展示後＋オッズ
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt
fi
if [ "${1:-}" = "--beforeinfo-only" ]; then
  shift
  .venv/bin/python src/update.py --beforeinfo-only "$@"
  echo "Done: 展示後を更新しました。Preview: python3 -m http.server -d public 8000"
  exit 0
fi
DATE="${1:-$(TZ=Asia/Tokyo date -d tomorrow +%F)}"
shift || true
.venv/bin/python src/update.py --date "$DATE" --history-days 90 --warmup-days 10 "$@"
echo "Done: public/data.json + docs/ ($DATE). Preview: python3 -m http.server -d public 8000"
