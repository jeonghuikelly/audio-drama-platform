"""AI 대본 변환 작업(ConversionJob) 테이블."""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

JOB_QUEUED = "queued"
JOB_RUNNING = "running"
JOB_COMPLETED = "completed"
JOB_FAILED = "failed"
JOB_CANCELLING = "cancelling"  # 중단 요청됨 → 진행 중인 구간이 끝나면 중단
JOB_CANCELLED = "cancelled"

# 진행 중 (백그라운드 작업이 폴더·DB 에 쓰는 중): 변환·인물표 생성 공통, 잠금 판단은 모두 이것 (ai_job.blocking)
ACTIVE_STATUSES = (JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING)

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
    # 작품별 순번: 화면의 '변환 #1, #2 …' (id 는 모든 작품이 함께 쓰는 DB 번호라 화면에 쓰지 않음)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 결과를 넣는 작업본 번호 (이어서 변환: 고른 작업본 / 새로 변환: 새 번호)
    work: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 더 쓰지 않음 (열은 지울 수 없어 남겨 둠). 변환 ↔ 작업본 버전 연결은 work_bindings (app/services/work_binding.py)
    script_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 변환 기록에서 삭제함 (목록에서 빼고 결과 파일도 지움, 속도 계산용으로 행은 남김. 번호는 남은 마지막 번호 + 1 로 다시 씀)
    deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=JOB_QUEUED)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    effort: Mapped[str] = mapped_column(String(10), nullable=False)
    # 변환 범위 (1부터 시작하는 화 번호, 양 끝 포함)
    episode_from: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    episode_to: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    total_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    done_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # 진행률·남은 시간 계산용 (행 단위)
    total_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 이번 변환에서 보낼 행 수
    done_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 끝난 구간의 행 수
    chunk_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 지금 진행 중인 구간의 행 수
    chunk_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # 지금 구간 시작 시각
    ai_lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # AI 가 실제로 처리한 행 수 (캐시 제외)
    ai_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)  # 그 처리에 걸린 시간 (초)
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
        return self.status in ACTIVE_STATUSES

    @property
    def can_cancel(self) -> bool:
        return self.status in (JOB_QUEUED, JOB_RUNNING)
