"""원고 조각 (manuscript_parts): 나눠서 올린 큰 원고의 조각 하나.

작품의 원고(projects.stored_filename)는 조각들의 Word 를 순서대로 이어 붙인 '합친 원고'다.
조각이 없는 작품은 원고 파일 하나 그대로. 읽고 쓰는 곳은 app/services/project_service.py 의 원고 부분.
"""
from sqlalchemy import ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ManuscriptPart(Base):
    __tablename__ = "manuscript_parts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # 조각 순서 (1부터)
    docx_name: Mapped[str] = mapped_column(String(255), nullable=False)  # 내려받을 때 이름
    docx_stored: Mapped[str] = mapped_column(String(255), nullable=False)  # 지금 조각 Word (parts/{무작위}.docx)
    converted_stored: Mapped[str] = mapped_column(String(255), nullable=False, default="")  # 처음 만든 조각 Word
    pdf_stored: Mapped[str] = mapped_column(String(255), nullable=False, default="")  # 조각 PDF (parts/{무작위}.pdf)
    unit: Mapped[str] = mapped_column(String(10), nullable=False, default="page")  # page(PDF 쪽) / para(Word 문단)
    first: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 시작 쪽·문단 (1부터)
    last: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 끝 쪽·문단 (포함)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 조각 원본 크기 (PDF 조각이면 PDF, 아니면 Word)

    @property
    def replaced(self) -> bool:
        """처음 만든 조각을 수정본으로 교체했는지."""
        return bool(self.converted_stored) and self.converted_stored != self.docx_stored

    @property
    def range_label(self) -> str:
        unit = "쪽" if self.unit == "page" else "문단"
        return f"{self.first}~{self.last}{unit}"
