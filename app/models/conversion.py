"""AI 대본 변환 작업(ConversionJob) 테이블."""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_COMPLETED = "completed"
JOB_FAILED = "failed"
JOB_CANCELLING = "cancelling"  # 중단 요청됨 → 진행 중인 구간이 끝나면 중단
JOB_CANCELLED = "cancelled"

JOB_STATUS_LABELS = {
    JOB_QUEUED: "대기 중",
    JOB_RUNNING: "변환 중",
    JOB_COMPLETED: "완료",
    JOB_FAILED: "실패",
    JOB_CANCELLING: "중단 요청됨",
    JOB_CANCELLED: "중단됨",
}


def _now() -> datetime:
    return datetime.now()


class ConversionJob(Base):
    __tablename__ = "conversion_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JOB_QUEUED)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    effort: Mapped[str] = mapped_column(String(10), nullable=False)
    # 변환 범위 (1부터 시작하는 화 번호, 양 끝 포함)
    episode_from: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    episode_to: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    result_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")  # 결과 통계 (JSON 문자열)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def status_label(self) -> str:
        return JOB_STATUS_LABELS.get(self.status, self.status)

    @property
    def progress_percent(self) -> int:
        if not self.total_chunks:
            return 0
        return int(self.done_chunks * 100 / self.total_chunks)

    @property
    def is_active(self) -> bool:
        return self.status in (JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING)

    @property
    def can_cancel(self) -> bool:
        return self.status in (JOB_QUEUED, JOB_RUNNING)
