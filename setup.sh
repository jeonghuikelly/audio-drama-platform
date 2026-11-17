#!/usr/bin/env bash
# AI Audio Drama Studio - 설치 (Ubuntu / WSL / macOS)
set -euo pipefail
cd "$(dirname "$0")"

echo "================================================"
echo "  AI Audio Drama Studio - 설치"
echo "================================================"

PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$cand"; break
  fi
done
if [ -z "$PY" ]; then
  echo "[오류] Python 3.10 이상이 필요합니다. (Ubuntu: sudo apt install python3 python3-venv)"
  exit 1
fi
echo "[1/4] Python $($PY -c 'import sys; print(sys.version.split()[0])') 확인"

if [ ! -x ".venv/bin/python" ]; then
  echo "[2/4] 가상환경 만드는 중 (.venv) ..."
  "$PY" -m venv .venv || { echo "[오류] 가상환경 생성 실패 (Ubuntu: sudo apt install python3-venv)"; exit 1; }
else
  echo "[2/4] 가상환경 있음 (.venv)"
fi

echo "[3/4] 라이브러리 설치 중 ..."
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt --quiet

mkdir -p data/uploads logs
if [ ! -f .env ]; then
  cp .env.example .env
  echo "[4/4] 설정 파일 .env 를 만들었습니다 (.env.example 복사) — AI 기능을 쓰려면 키를 입력하세요."
else
  echo "[4/4] 설정 파일 .env 있음 (그대로 사용)"
fi
echo
echo "설치 완료 → 서버 실행: ./run.sh"
