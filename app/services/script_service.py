"""작품 원고 분석을 화면(router)과 연결하는 서비스.

(규칙 기반 대본 초안은 AI 변환의 입력으로만 내부에서 사용한다 → draft_builder)
"""
import logging
from pathlib import Path

from app.models.project import Project
from app.services import file_service
from app.services.docx_parser import ManuscriptParseError, ParsedManuscript, parse_docx

logger = logging.getLogger(__name__)


def manuscript_path(project: Project) -> Path | None:
    if not project.stored_filename:
        return None
    path = file_service.project_upload_dir(project.id) / project.stored_filename
    return path if path.exists() else None


def analyze(project: Project) -> ParsedManuscript:
    path = manuscript_path(project)
    if path is None:
        raise ManuscriptParseError("원고 파일이 없습니다.")
    return parse_docx(path)
