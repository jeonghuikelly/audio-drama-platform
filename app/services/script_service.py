"""작품 원고 분석 / 대본 초안 생성을 화면(router)과 연결하는 서비스."""
import logging
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

from app.models.project import Project
from app.services import draft_builder, file_service, xlsx_writer
from app.services.docx_parser import ManuscriptParseError, ParsedManuscript, parse_docx

logger = logging.getLogger(__name__)

_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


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


def draft_filename(project: Project, today: datetime | None = None) -> str:
    """템플릿 이름 규칙: '{작품명} SCver1_{YYMMDD}_초안.xlsx'"""
    today = today or datetime.now()
    title = _UNSAFE_FILENAME.sub("_", project.title).strip() or f"작품{project.id}"
    return f"{title} SCver1_{today:%y%m%d}_초안.xlsx"


def build_draft_xlsx(project: Project) -> tuple[BytesIO, str]:
    manuscript = analyze(project)
    script = draft_builder.build_script(manuscript, title=project.title)
    data = xlsx_writer.write_script(script)
    logger.info(
        "대본 초안 생성: project=%s, 화=%d, 행=%d",
        project.id, len(script.episodes), sum(len(e.lines) for e in script.episodes),
    )
    return data, draft_filename(project)
