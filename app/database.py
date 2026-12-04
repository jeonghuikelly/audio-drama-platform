"""SQLite 데이터베이스 연결 설정."""
import logging

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app import config

config.DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    f"sqlite:///{config.DATABASE_PATH}",
    # FastAPI는 여러 스레드에서 요청을 처리하므로 SQLite 스레드 검사를 끈다.
    connect_args={"check_same_thread": False},
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """모든 테이블 모델의 부모 클래스."""


def init_db() -> None:
    """테이블이 없으면 생성한다. (기존 데이터는 유지됨)"""
    from app.models import bible_job, conversion, manuscript_part, project, script_version, work_binding  # noqa: F401  모델을 등록하기 위해 import

    Base.metadata.create_all(bind=engine)
    _add_missing_columns()


# 나중에 추가된 열: 기존 DB 에는 없으므로 시작할 때 추가한다. (기존 데이터는 그대로, 기본값으로 채움)
_ADDED_COLUMNS = {
    "projects": {
        "project_type": "VARCHAR(20) NOT NULL DEFAULT 'drama'",
        "book_number": "VARCHAR(20) NOT NULL DEFAULT ''",
        "narrator": "VARCHAR(30) NOT NULL DEFAULT ''",
        "worker": "VARCHAR(30) NOT NULL DEFAULT ''",
        # PDF 원고 → Word 변환
        "source_pdf_filename": "VARCHAR(255) NOT NULL DEFAULT ''",
        "source_pdf_stored": "VARCHAR(255) NOT NULL DEFAULT ''",
        "source_pdf_pages": "INTEGER NOT NULL DEFAULT 0",
        "converted_filename": "VARCHAR(255) NOT NULL DEFAULT ''",
    },
    # 작품별 작업 순번 (예전 기록은 서버 시작 시 job_numbering.number_existing_jobs 가 채움)
    # 작업본 번호 work: 작업본을 여러 개 둘 수 있게 되기 전의 기록은 모두 작업본 1
    "conversion_jobs": {
        "seq": "INTEGER NOT NULL DEFAULT 0",
        "script_version": "INTEGER",
        "work": "INTEGER NOT NULL DEFAULT 1",
        "deleted": "BOOLEAN NOT NULL DEFAULT 0",  # 변환 기록에서 삭제함
        # 진행률·남은 시간 (예전 기록은 0 → 남은 시간 계산에서 빠짐)
        "total_lines": "INTEGER NOT NULL DEFAULT 0",
        "done_lines": "INTEGER NOT NULL DEFAULT 0",
        "chunk_lines": "INTEGER NOT NULL DEFAULT 0",
        "chunk_started_at": "DATETIME",
        "ai_lines": "INTEGER NOT NULL DEFAULT 0",
        "ai_seconds": "FLOAT NOT NULL DEFAULT 0",
    },
    "bible_jobs": {
        "seq": "INTEGER NOT NULL DEFAULT 0",
        "work": "INTEGER NOT NULL DEFAULT 1",
        # 진행률·남은 시간 (예전 기록은 0 → 남은 시간 계산에서 빠짐)
        "collect_total": "INTEGER NOT NULL DEFAULT 0",
        "collect_done": "INTEGER NOT NULL DEFAULT 0",
        "merge_units": "INTEGER NOT NULL DEFAULT 0",
        "step_kind": "VARCHAR(10) NOT NULL DEFAULT ''",
        "step_units": "INTEGER NOT NULL DEFAULT 0",
        "step_started_at": "DATETIME",
        "ai_collect_units": "INTEGER NOT NULL DEFAULT 0",
        "ai_collect_seconds": "FLOAT NOT NULL DEFAULT 0",
        "ai_merge_units": "INTEGER NOT NULL DEFAULT 0",
        "ai_merge_seconds": "FLOAT NOT NULL DEFAULT 0",
        "stage": "VARCHAR(10) NOT NULL DEFAULT ''",  # 기준 차수 (예전 기록은 작업 중 대본 기준)
    },
    "script_versions": {
        "work": "INTEGER NOT NULL DEFAULT 1",
        "stage": "VARCHAR(10) NOT NULL DEFAULT ''",  # 차수 확정 (예전 버전은 확정 아님)
    },
}


def _add_missing_columns() -> None:
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if not insp.has_table(table):
                continue
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    logging.getLogger(__name__).info("DB 열 추가: %s.%s", table, name)


def get_db():
    """요청마다 DB 세션을 열고, 끝나면 닫는다. (FastAPI 의존성)"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
