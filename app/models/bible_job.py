"""인물표·장소표·줄거리 생성 작업(BibleJob) 테이블.

상태값은 AI 대본 변환 작업(conversion_jobs)과 같은 것을 쓴다.
"""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.conversion import (
    JOB_CANCELLING,
    JOB_QUEUED,
    JOB_RUNNING,
    JOB_STATUS_LABELS,
)


def _now() -> datetime:
    return datetime.now()


class BibleJob(Base):
    __tablename__ = "bible_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 작품별 순번: 화면의 '생성 #1, #2 …'
    work: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 생성 기준 작업본 번호
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JOB_QUEUED)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    effort: Mapped[str] = mapped_column(String(10), nullable=False)
    total_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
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
        return self.status in (JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING)

    @property
    def can_cancel(self) -> bool:
        return self.status in (JOB_QUEUED, JOB_RUNNING)
