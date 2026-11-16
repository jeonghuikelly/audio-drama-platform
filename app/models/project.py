"""Project(작품) 테이블 정의."""
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# 작업 상태값. 다음 개발 단계에서 converting, script_ready 등을 추가한다.
STATUS_REGISTERED = "registered"  # 작품 등록됨 (원고 없음)
STATUS_UPLOADED = "uploaded"  # 원고 업로드 완료

STATUS_CONVERTING = "converting"  # AI 대본 변환 중
STATUS_CONVERTED = "converted"  # AI 대본 변환 완료
STATUS_CONVERT_FAILED = "convert_failed"  # AI 대본 변환 실패

STATUS_LABELS = {
    STATUS_REGISTERED: "등록됨",
    STATUS_UPLOADED: "원고 업로드 완료",
    STATUS_CONVERTING: "AI 변환 중",
    STATUS_CONVERTED: "AI 대본 완료",
    STATUS_CONVERT_FAILED: "AI 변환 실패",
}


def _now() -> datetime:
    return datetime.now()


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stored_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_REGISTERED)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_now, onupdate=_now
    )

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)
