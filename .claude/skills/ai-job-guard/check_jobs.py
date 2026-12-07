"""진행 중인 AI 작업(변환·인물표 생성)이 있는지 DB 에서 확인한다. 있으면 종료 코드 1.

사용: .venv/bin/python .claude/skills/ai-job-guard/check_jobs.py
DB 위치는 .env 의 DATABASE_PATH (없으면 data/app.db). 읽기만 한다.
"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ACTIVE = ("queued", "running", "cancelling")  # app/models/conversion.py ACTIVE_STATUSES


def db_path() -> Path:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("DATABASE_PATH="):
                value = line.split("=", 1)[1].split("#")[0].strip()
                path = Path(value)
                return path if path.is_absolute() else ROOT / path
    return ROOT / "data" / "app.db"


def main() -> int:
    path = db_path()
    if not path.exists():
        print(f"DB 없음: {path} (진행 중인 작업 없음)")
        return 0
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    marks = ",".join("?" * len(ACTIVE))
    found = []
    for table, name in (("conversion_jobs", "변환"), ("bible_jobs", "인물표 생성")):
        rows = con.execute(f"SELECT id, project_id, status FROM {table} WHERE status IN ({marks})", ACTIVE).fetchall()
        found += [f"{name} job={r[0]} 작품={r[1]} 상태={r[2]}" for r in rows]
    con.close()
    if found:
        print("진행 중인 AI 작업이 있습니다 — .py 를 고치면 --reload 서버가 다시 시작하며 끊깁니다:")
        print("\n".join("  " + f for f in found))
        return 1
    print("진행 중인 AI 작업 없음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
