"""작업본 묶임 (work_bindings): 변환 결과가 어느 작업본의 어느 버전에 반영됐는지.

한 버전에 여러 변환을 반영할 수 있으므로 (버전, 변환) 한 쌍이 한 행이다.
읽고 쓰는 곳은 app/services/work_binding.py 한 곳뿐이다.
"""
from sqlalchemy import ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class WorkBinding(Base):
    __tablename__ = "work_bindings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    work: Mapped[int] = mapped_column(Integer, nullable=False)  # 작업본 번호
    version: Mapped[int] = mapped_column(Integer, nullable=False)  # 그 작업본의 버전 번호 (vM)
    conversion_job_id: Mapped[int] = mapped_column(ForeignKey("conversion_jobs.id"), nullable=False)  # DB 작업 id (화면 순번 아님)
