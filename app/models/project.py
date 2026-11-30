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


# 작품 유형 (작업을 시작할 때 고름)
TYPE_DRAMA = "drama"  # 오디오드라마: AI 대본 변환(화자·장소) → 인물표 → 배역별 TTS
TYPE_AUDIOBOOK = "audiobook"  # 오디오북: 원본 검수(문장 분리) → 읽을 내용 → 성우 1명

TYPE_LABELS = {
    TYPE_DRAMA: "오디오드라마",
    TYPE_AUDIOBOOK: "오디오북",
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
    # PDF 로 올린 원고: 원본 PDF 와, 그것을 변환한 DOCX (지금 원고가 변환본인지 = stored_filename 과 같은지)
    source_pdf_filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")  # 원본 PDF 이름
    source_pdf_stored: Mapped[str] = mapped_column(String(255), nullable=False, default="")  # source/{무작위}.pdf
    source_pdf_pages: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    converted_filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")  # 변환한 DOCX 저장 이름
    status: Mapped[str] = mapped_column(String(30), nullable=False, default=STATUS_REGISTERED)
    project_type: Mapped[str] = mapped_column(String(20), nullable=False, default=TYPE_DRAMA)
    # 오디오북 파일명용: book_{작품명}_({쪽})_{도서번호}-{순번}_{성우}_{YYMMDD}{작업자}.xlsx
    book_number: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    narrator: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    worker: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_now, onupdate=_now
    )

    @property
    def from_pdf(self) -> bool:
        """지금 원고가 PDF 에서 변환한 Word 그대로인지. (수정본으로 교체했으면 False)"""
        return bool(self.converted_filename) and self.converted_filename == self.stored_filename

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def is_audiobook(self) -> bool:
        return self.project_type == TYPE_AUDIOBOOK

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.project_type, self.project_type)
