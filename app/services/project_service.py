"""작품(Project) 생성·조회·수정·삭제 로직."""
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_FAILED, ConversionJob
from app.models.project import (
    STATUS_CONVERT_FAILED,
    STATUS_CONVERTED,
    STATUS_CONVERTING,
    STATUS_LABELS,
    STATUS_REGISTERED,
    STATUS_UPLOADED,
    TYPE_DRAMA,
    TYPE_LABELS,
    Project,
)
from app.models.script_version import ScriptVersion
from app.services import ai_job, audiobook_service, file_service, script_store, work_binding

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
    pdf_obj=None,
    pdf_filename: str | None = None,
) -> Project:
    """작품을 등록한다. 원고 파일이 있으면 함께 저장한다.

    원고는 DOCX 또는 PDF 중 하나. PDF 면 Word(DOCX)로 변환해 원고로 쓰고, 원본 PDF 도 보관한다.
    검증 또는 저장에 실패하면 DB와 파일 모두 원래대로 되돌린다.
    """
    title, description = validate_project_input(title, description)
    project_type = validate_type(project_type)
    book_number, narrator, worker = validate_audiobook_meta(book_number, narrator, worker)
    has_file = bool(original_filename and original_filename.strip())
    has_pdf = bool(pdf_filename and pdf_filename.strip())
    if has_file and has_pdf:
        raise ProjectValidationError("원고는 DOCX 또는 PDF 중 하나만 올려 주세요.")

    # 파일 검증을 먼저 해서, 확장자가 틀린 경우 DB에 아무것도 남기지 않는다.
    if has_file:
        file_service.sanitize_filename(original_filename)
    if has_pdf:
        file_service.sanitize_filename(pdf_filename, {".pdf"})

    project = Project(title=title, description=description, project_type=project_type,
                      book_number=book_number, narrator=narrator, worker=worker)
    db.add(project)
    db.flush()  # project.id를 얻기 위해 (아직 commit 전)

    try:
        if has_file:
            safe_name, stored_name = file_service.save_docx(project.id, file_obj, original_filename)
            project.original_filename = safe_name
            project.stored_filename = stored_name
        if has_pdf:
            _attach_pdf(project, pdf_obj, pdf_filename)
        db.commit()
    except Exception:
        db.rollback()
        file_service.remove_project_dir(project.id)
        raise

    db.refresh(project)
    logger.info("작품 등록: id=%s, title=%s, type=%s, 원고=%s", project.id, project.title,
                project.project_type, project.original_filename or "-")
    return project


def update_project(db: Session, project: Project, title: str | None, description: str | None,
                   project_type: str | None = None, book_number: str | None = None,
                   narrator: str | None = None, worker: str | None = None) -> Project:
    """작품명/작품 설명(+ 유형, 오디오북 정보) 수정. (원고 파일은 수정 대상 아님)

    이미 대본 작업을 시작한 작품(type_locked)이면 유형을 바꿀 수 없다.
    """
    title, description = validate_project_input(title, description)
    if project_type is not None:
        project_type = validate_type(project_type)
        if project_type != project.project_type and type_locked(db, project):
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


def _attach_pdf(project: Project, pdf_obj, pdf_filename: str | None) -> None:
    """PDF 를 저장하고 Word 로 변환해 원고로 쓴다. (commit 은 부르는 쪽에서)"""
    pdf_name, pdf_stored = file_service.save_pdf(project.id, pdf_obj, pdf_filename)
    docx_stored, result = file_service.convert_pdf(project.id, pdf_stored)
    project.source_pdf_filename = pdf_name
    project.source_pdf_stored = pdf_stored
    project.source_pdf_pages = result.pages
    project.converted_filename = docx_stored
    project.original_filename = f"{Path(pdf_name).stem}.docx"  # 변환한 Word 를 내려받을 때 쓰는 이름
    project.stored_filename = docx_stored
    logger.info("PDF 원고 변환: project=%s, %s → %s (%s쪽, 문단 %s개)", project.id, pdf_name,
                project.original_filename, result.pages, result.paragraphs)


def replace_manuscript(db: Session, project: Project, file_obj, original_filename: str | None) -> Project:
    """원고를 수정한 DOCX 로 교체한다. (예: PDF 에서 변환한 Word 를 내려받아 고친 뒤 다시 올림)

    - 지금 원고는 manuscript_backups/ 로 옮겨 보관한다.
    - AI 변환·인물표 생성이 진행 중이면 교체하지 않는다. (그 작업이 지금 원고를 읽는 중)
    - 오디오북은 다음에 상세 화면을 열 때 새 원고로 대본을 다시 만든다. (이전 대본은 백업)
    """
    if not project.stored_filename:
        raise file_service.FileValidationError("교체할 원고가 없습니다. 원고 업로드를 이용해 주세요.")
    if reason := ai_job.blocking(db, project.id, "manuscript_replace"):
        raise file_service.FileValidationError(reason)
    safe_name, stored_name = file_service.save_docx(project.id, file_obj, original_filename)
    old_name = project.stored_filename
    try:
        backup = file_service.backup_manuscript(project.id, old_name)
    except OSError as exc:
        (file_service.project_upload_dir(project.id) / stored_name).unlink(missing_ok=True)
        raise file_service.FileValidationError(
            "지금 원고 파일이 다른 프로그램에서 열려 있어 교체하지 못했습니다. 닫은 뒤 다시 시도해 주세요.") from exc
    try:
        project.original_filename = safe_name
        project.stored_filename = stored_name
        db.commit()
    except Exception:
        db.rollback()
        (file_service.project_upload_dir(project.id) / stored_name).unlink(missing_ok=True)
        if backup is not None:
            backup.rename(file_service.project_upload_dir(project.id) / old_name)
        raise
    db.refresh(project)
    logger.info("원고 교체: id=%s, %s → %s (이전 원고 백업: %s)", project.id, old_name, safe_name, backup)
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
        db.commit()
    except Exception:
        db.rollback()
        (file_service.project_upload_dir(project.id) / stored_name).unlink(missing_ok=True)
        raise

    db.refresh(project)
    logger.info("원고 추가: id=%s, file=%s", project.id, safe_name)
    return project


# ---------------------------------------------------------------- 작품 상태 (저장하지 않고 계산)


def status(db: Session, project: Project) -> str:
    """작품 상태: 원고·진행 중인 변환·작업본·마지막 변환에서 계산한다. (projects.status 열은 더 쓰지 않음)

    원고 없음 → 등록됨 / 변환 진행 중 → AI 변환 중 / 작업본 있음 → AI 대본 완료
    / 작업본 없고 마지막 변환이 실패 → AI 변환 실패 / 그 밖 → 원고 업로드 완료
    """
    if not project.stored_filename:
        return STATUS_REGISTERED
    if any(kind.thread == "convert" for kind, _ in ai_job.active_jobs(db, project.id)):
        return STATUS_CONVERTING
    if script_store.list_works(project.id):
        return STATUS_CONVERTED
    last = ai_job.latest(db, ai_job.kind("convert"), project.id)
    if last is not None and last.status == JOB_FAILED:
        return STATUS_CONVERT_FAILED
    return STATUS_UPLOADED


def status_label(code: str) -> str:
    return STATUS_LABELS.get(code, code)


def type_locked(db: Session, project: Project) -> bool:
    """대본 작업을 이미 시작했으면 작품 유형(오디오드라마/오디오북)을 바꿀 수 없다."""
    if audiobook_service.book_path(project.id).exists() or script_store.list_works(project.id):
        return True
    return ai_job.latest(db, ai_job.kind("convert"), project.id) is not None


# ---------------------------------------------------------------- 작품 삭제



@dataclass
class DeleteResult:
    deleted: list[str] = field(default_factory=list)  # 삭제한 작품명
    busy: list[str] = field(default_factory=list)  # AI 작업 중이라 남긴 작품명
    failed: list[str] = field(default_factory=list)  # 파일을 옮기지 못해 남긴 작품명
    missing: int = 0  # 이미 없는 작품 수


def delete_projects(db: Session, project_ids: list[int]) -> DeleteResult:
    """선택한 작품과 관련 정보를 모두 완전히 삭제한다. (되돌릴 수 없음)

    - DB: 작품, AI 변환 기록, 인물표 생성 기록, 대본 버전 목록, 작업본 묶임
    - 파일: data/uploads/{작품ID}/ 전체 (원고, 작업본·버전, 변환 결과·캐시, 인물표, 오디오북 파일, 백업)
    작품마다 따로 처리하고, 삭제하지 못한 작품은 그대로 남는다.
    """
    result = DeleteResult()
    for project_id in dict.fromkeys(project_ids):  # 중복 제거 (순서 유지)
        project = db.get(Project, project_id)
        if project is None:
            result.missing += 1
            continue
        title = project.title
        if ai_job.blocking(db, project_id, "project_delete"):
            result.busy.append(title)
            continue
        # 1) 폴더를 한 번에 옮긴다. 실패하면 아무것도 바뀌지 않는다.
        try:
            moved = file_service.detach_project_dir(project_id)
        except OSError:
            logger.exception("작품 삭제 실패 (폴더를 옮기지 못함): id=%s, title=%r", project_id, title)
            result.failed.append(title)
            continue
        # 2) DB 기록 삭제. 실패하면 폴더를 되돌려 작품을 원래대로 둔다.
        try:
            work_binding.forget_project(db, project_id)
            for model in (ConversionJob, BibleJob, ScriptVersion):
                db.execute(delete(model).where(model.project_id == project_id))
            db.delete(project)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("작품 삭제 실패 (DB): id=%s, title=%r", project_id, title)
            try:
                file_service.restore_project_dir(project_id, moved)
            except OSError:
                logger.exception("작품 폴더를 되돌리지 못했습니다: %s → id=%s", moved, project_id)
            result.failed.append(title)
            continue
        # 3) 옮겨 둔 폴더를 지운다.
        file_service.purge_dir(moved)
        logger.info("작품 삭제: id=%s, title=%r", project_id, title)
        result.deleted.append(title)
    return result
