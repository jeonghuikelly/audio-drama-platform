"""작품(Project) 생성 및 조회 로직."""
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
import re

from app.models.project import STATUS_REGISTERED, STATUS_UPLOADED, TYPE_LABELS, TYPE_DRAMA, Project
from app.services import file_service

logger = logging.getLogger(__name__)


class ProjectValidationError(Exception):
    """사용자에게 보여줄 입력값 오류."""


def validate_project_input(title: str | None, description: str | None) -> tuple[str, str]:
    title = (title or "").strip()
    description = (description or "").strip()

    if not title:
        raise ProjectValidationError("작품명을 입력해 주세요.")
    if len(title) > config.TITLE_MAX_LENGTH:
        raise ProjectValidationError(f"작품명은 {config.TITLE_MAX_LENGTH}자 이하여야 합니다.")
    if len(description) > config.DESCRIPTION_MAX_LENGTH:
        raise ProjectValidationError(
            f"작품 설명은 {config.DESCRIPTION_MAX_LENGTH}자 이하여야 합니다."
        )
    return title, description


# 파일명에 들어가므로 경로·특수문자는 받지 않는다
_META_PATTERN = re.compile(r"^[0-9A-Za-z가-힣ㄱ-ㅎ ._\-]*$")
_BOOK_NUMBER_PATTERN = re.compile(r"^[0-9A-Za-z\-]{0,20}$")


def validate_type(project_type: str | None) -> str:
    project_type = (project_type or TYPE_DRAMA).strip()
    if project_type not in TYPE_LABELS:
        raise ProjectValidationError("작품 유형을 선택해 주세요.")
    return project_type


def validate_audiobook_meta(book_number: str | None, narrator: str | None, worker: str | None) -> tuple[str, str, str]:
    """오디오북 파일명에 쓰는 도서번호·성우·작업자 검증. (비워 둘 수 있음)"""
    book_number = (book_number or "").strip()
    narrator = (narrator or "").strip()
    worker = (worker or "").strip()
    if not _BOOK_NUMBER_PATTERN.match(book_number):
        raise ProjectValidationError("도서번호는 영문·숫자·하이픈(-)으로 20자 이하여야 합니다. (예: 07)")
    for label, value in (("성우 이름", narrator), ("작업자 이름", worker)):
        if len(value) > 30:
            raise ProjectValidationError(f"{label}은 30자 이하여야 합니다.")
        if not _META_PATTERN.match(value):
            raise ProjectValidationError(f"{label}에는 한글·영문·숫자만 쓸 수 있습니다. (파일명에 들어감)")
    return book_number, narrator, worker


def list_projects(db: Session) -> list[Project]:
    return list(db.scalars(select(Project).order_by(Project.created_at.desc(), Project.id.desc())))


def get_project(db: Session, project_id: int) -> Project | None:
    return db.get(Project, project_id)


def create_project(
    db: Session,
    title: str | None,
    description: str | None,
    file_obj=None,
    original_filename: str | None = None,
    project_type: str | None = None,
    book_number: str | None = None,
    narrator: str | None = None,
    worker: str | None = None,
) -> Project:
    """작품을 등록한다. 원고 파일이 있으면 함께 저장한다.

    검증 또는 저장에 실패하면 DB와 파일 모두 원래대로 되돌린다.
    """
    title, description = validate_project_input(title, description)
    project_type = validate_type(project_type)
    book_number, narrator, worker = validate_audiobook_meta(book_number, narrator, worker)
    has_file = bool(original_filename and original_filename.strip())

    # 파일 검증을 먼저 해서, 확장자가 틀린 경우 DB에 아무것도 남기지 않는다.
    if has_file:
        file_service.sanitize_filename(original_filename)

    project = Project(title=title, description=description, status=STATUS_REGISTERED, project_type=project_type,
                      book_number=book_number, narrator=narrator, worker=worker)
    db.add(project)
    db.flush()  # project.id를 얻기 위해 (아직 commit 전)

    try:
        if has_file:
            safe_name, stored_name = file_service.save_docx(project.id, file_obj, original_filename)
            project.original_filename = safe_name
            project.stored_filename = stored_name
            project.status = STATUS_UPLOADED
        db.commit()
    except Exception:
        db.rollback()
        file_service.remove_project_dir(project.id)
        raise

    db.refresh(project)
    logger.info("작품 등록: id=%s, title=%s, type=%s, status=%s", project.id, project.title,
                project.project_type, project.status)
    return project


def update_project(db: Session, project: Project, title: str | None, description: str | None,
                   project_type: str | None = None, book_number: str | None = None,
                   narrator: str | None = None, worker: str | None = None,
                   type_locked: bool = False) -> Project:
    """작품명/작품 설명(+ 유형, 오디오북 정보) 수정. (원고 파일은 수정 대상 아님)

    type_locked: 이미 대본 작업을 시작한 작품이면 유형을 바꿀 수 없다.
    """
    title, description = validate_project_input(title, description)
    if project_type is not None:
        project_type = validate_type(project_type)
        if project_type != project.project_type and type_locked:
            raise ProjectValidationError("이미 대본 작업을 시작한 작품은 유형을 바꿀 수 없습니다.")
    if book_number is not None or narrator is not None or worker is not None:
        book_number, narrator, worker = validate_audiobook_meta(
            project.book_number if book_number is None else book_number,
            project.narrator if narrator is None else narrator,
            project.worker if worker is None else worker)
        project.book_number, project.narrator, project.worker = book_number, narrator, worker
    old_title = project.title
    project.title = title
    project.description = description
    if project_type is not None:
        project.project_type = project_type
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(project)
    logger.info("작품 정보 수정: id=%s, title=%r → %r", project.id, old_title, project.title)
    return project


def attach_manuscript(db: Session, project: Project, file_obj, original_filename: str | None) -> Project:
    """원고 없이 등록된 작품에 원고를 추가한다.

    기존 원고를 덮어쓰지 않도록, 이미 원고가 있으면 거부한다.
    """
    if project.stored_filename:
        raise file_service.FileValidationError("이미 원고가 등록된 작품입니다.")

    safe_name, stored_name = file_service.save_docx(project.id, file_obj, original_filename)
    try:
        project.original_filename = safe_name
        project.stored_filename = stored_name
        project.status = STATUS_UPLOADED
        db.commit()
    except Exception:
        db.rollback()
        (file_service.project_upload_dir(project.id) / stored_name).unlink(missing_ok=True)
        raise

    db.refresh(project)
    logger.info("원고 추가: id=%s, file=%s", project.id, safe_name)
    return project
