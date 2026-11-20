"""작업 번호: 작품마다 1부터 세는 순번 (AI 대본 변환 #1, #2 … / 인물표 생성 #1, #2 …).

DB 의 작업 id 는 모든 작품이 함께 쓰는 번호라 (예: 작품의 첫 변환인데 #12) 화면에는 이 순번을 쓴다.
변환 작업은 결과로 만든 작업본 버전 번호(script_version)도 기록해 '변환 #3 → 작업본 v5' 처럼 연결한다.
작업본 버전 메모도 같은 번호를 쓴다: "AI 변환 #3 (1. E급 헌터)"
"""
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import config
from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import ConversionJob
from app.models.script_version import SOURCE_AI, ScriptVersion

logger = logging.getLogger(__name__)

# 바꾸기 전 버전 메모 형식: "AI 변환 작업 #{DB 작업 id} (1. E급 헌터)"
_OLD_NOTE = re.compile(r"^AI 변환 작업 #(\d+)")


def next_seq(db: Session, model, project_id: int) -> int:
    """이 작품의 다음 작업 순번. model: ConversionJob 또는 BibleJob

    남아 있는 기록의 마지막 번호 + 1. 기록을 모두 삭제했으면 1 부터 다시 센다.
    (변환 기록을 지우면 결과가 들어간 작업본·버전 메모도 함께 지워지므로, 번호를 다시 써도 엉뚱한 기록을 가리키지 않는다)
    """
    query = select(func.max(model.seq)).where(model.project_id == project_id)
    if hasattr(model, "deleted"):
        query = query.where(model.deleted.is_(False))
    return (db.scalar(query) or 0) + 1


def number_existing_jobs() -> None:
    """순번이 없는 예전 작업 기록에 순번을 붙인다. (서버 시작 시 — 붙일 기록이 없으면 아무것도 하지 않음)

    1) 변환·인물표 생성 기록: 작품마다 만든 순서대로 #1, #2 …
    2) 변환 ↔ 작업본 버전 연결: 버전 메모 'AI 변환 작업 #{DB 작업 id}' 로 찾는다
    3) 그 메모의 앞부분만 'AI 변환 #{작품별 순번}' 으로 바꾼다 (나머지 글자는 그대로)
    바꾸기 전에 DB 파일을 같은 폴더에 복사해 둔다. (예: data/app-backup-20261119-183000.db)
    """
    db = SessionLocal()
    try:
        pending = {model: list(db.scalars(select(model).where(model.seq == 0).order_by(model.id)))
                   for model in (ConversionJob, BibleJob)}
        if not any(pending.values()):
            return
        backup = backup_database()

        for model, jobs in pending.items():
            last: dict[int, int] = {}  # 작품 id → 마지막으로 붙인 순번
            for job in jobs:  # id 순서 = 만든 순서
                if job.project_id not in last:
                    last[job.project_id] = next_seq(db, model, job.project_id) - 1
                last[job.project_id] += 1
                job.seq = last[job.project_id]

        by_id = {job.id: job for job in pending[ConversionJob]}
        notes = 0
        for version in db.scalars(select(ScriptVersion).where(ScriptVersion.note.like("AI 변환 작업 #%"))):
            match = _OLD_NOTE.match(version.note)
            job = by_id.get(int(match.group(1))) if match else None
            if job is None or job.project_id != version.project_id:
                continue
            if version.source == SOURCE_AI and job.script_version is None:
                job.script_version = version.version
            version.note = f"AI 변환 #{job.seq}{version.note[match.end():]}"
            notes += 1

        db.commit()
        logger.info("작업 번호를 작품별 순번으로 정리: 변환 %d건, 인물표 생성 %d건, 버전 메모 %d건 (바꾸기 전 DB 백업: %s)",
                    len(pending[ConversionJob]), len(pending[BibleJob]), notes, backup)
    except Exception:
        db.rollback()
        logger.exception("작업 번호 정리 중 오류 (기존 기록은 바뀌지 않음)")
    finally:
        db.close()


def backup_database() -> Path | None:
    """DB 파일을 같은 폴더에 '{이름}-backup-{날짜시각}.db' 로 복사한다. (SQLite 백업 기능 — 사용 중이어도 안전)"""
    source = config.DATABASE_PATH
    if not source.exists():
        return None
    target = source.with_name(f"{source.stem}-backup-{datetime.now():%Y%m%d-%H%M%S}.db")
    src, dst = sqlite3.connect(source), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target
