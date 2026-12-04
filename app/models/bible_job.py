"""인물표·장소표·줄거리 생성 작업(BibleJob) 테이블.

상태값은 AI 대본 변환 작업(conversion_jobs)과 같은 것을 쓴다.
"""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversion import ACTIVE_STATUSES, JOB_QUEUED, JOB_RUNNING, JOB_STATUS_LABELS


def _now() -> datetime:
    return datetime.now()


class BibleJob(Base):
    __tablename__ = "bible_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 작품별 순번: 화면의 '생성 #1, #2 …'
    work: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 0 = 작품 전체 대본 기준 (예전 기록은 고른 작업본 번호)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JOB_QUEUED)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    effort: Mapped[str] = mapped_column(String(10), nullable=False)
    total_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # 진행률·남은 시간 계산용. 화별 수집은 원고 글자 수, 작품 전체 정리는 화 수 단위
    collect_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 수집할 원고 글자 수 (전체)
    collect_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 끝난 화의 글자 수
    stage: Mapped[str] = mapped_column(String(10), nullable=False, default="")  # 기준 차수 (예전 기록은 "")
    merge_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 정리할 화 수
    step_kind: Mapped[str] = mapped_column(String(10), nullable=False, default="")  # 진행 중인 단계: collect / merge
    step_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    step_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ai_collect_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # AI 가 실제 처리 (캐시 제외)
    ai_collect_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ai_merge_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ai_merge_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def status_label(self) -> str:
        return JOB_STATUS_LABELS.get(self.status, self.status)

    @property
    def progress_percent(self) -> int:
        return int(self.done_steps * 100 / self.total_steps) if self.total_steps else 0

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def can_cancel(self) -> bool:
        return self.status in (JOB_QUEUED, JOB_RUNNING)
