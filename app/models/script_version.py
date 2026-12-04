"""작업본 대본의 버전 기록(ScriptVersion) 테이블.

작업본 내용 자체는 JSON 파일(data/uploads/{작품ID}/script/)로 저장하고,
DB에는 버전 목록(언제, 무엇 때문에 바뀌었는지)만 기록한다.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

SOURCE_AI = "ai"  # AI 변환 결과 반영
SOURCE_WEB = "web"  # 웹 편집 화면에서 저장한 시점을 사용자가 버전으로 보관
SOURCE_UPLOAD = "upload"  # 수정한 XLSX 재업로드
SOURCE_RESTORE = "restore"  # 이전 버전으로 되돌리기
SOURCE_BACKUP = "backup"  # 덮어쓰기 직전 자동 백업
SOURCE_CONFIRM = "confirm"  # 차수 확정 (작품의 모든 작업본을 한 번에)

SOURCE_LABELS = {
    SOURCE_AI: "AI 변환 반영",
    SOURCE_WEB: "웹 편집 저장",
    SOURCE_UPLOAD: "XLSX 업로드",
    SOURCE_RESTORE: "되돌리기",
    SOURCE_BACKUP: "자동 백업",
    SOURCE_CONFIRM: "차수 확정",
}

# 차수 (오디오드라마): 저장 값 → 화면 이름. 순서대로만 확정한다. (stage_service)
STAGES = ("1", "2", "3", "4", "M")
STAGE_LABELS = {"1": "1차", "2": "2차", "3": "3차", "4": "4차", "M": "Master"}


def _now() -> datetime:
    return datetime.now()


class ScriptVersion(Base):
    __tablename__ = "script_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    work: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # 작업본 번호 (작업본 1, 2 …)
    version: Mapped[int] = mapped_column(Integer, nullable=False)  # 작업본 안에서 1부터 증가 (v1, v2 …)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    episodes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lines: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    review_needed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stage: Mapped[str] = mapped_column(String(10), nullable=False, default="")  # 확정한 차수 (STAGES), 아니면 ""
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_now)

    @property
    def source_label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)

    @property
    def stage_label(self) -> str:
        return STAGE_LABELS.get(self.stage, "")
