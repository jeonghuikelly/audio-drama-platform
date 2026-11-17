#!/usr/bin/env bash
# AI Audio Drama Studio - 서버 실행 (Ubuntu / WSL / macOS)
#   포트 바꾸기: PORT=8001 ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

[ -x ".venv/bin/python" ] || ./setup.sh
if [ ! -f .env ]; then
  cp .env.example .env
  echo "[알림] 설정 파일 .env 를 만들었습니다. AI 기능을 쓰려면 API 키를 입력하세요."
fi

PORT="${PORT:-8000}"
echo "================================================"
echo "  AI Audio Drama Studio"
echo "  주소: http://127.0.0.1:${PORT}   (종료: Ctrl+C)"
echo "================================================"
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "${PORT}"
