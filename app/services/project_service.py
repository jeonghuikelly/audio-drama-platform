"""작품(Project) 생성·조회·수정·삭제 로직."""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from docx import Document

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import config
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_FAILED, ConversionJob
from app.models.manuscript_part import ManuscriptPart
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
from app.services import (ai_job, file_service, manuscript_split, project_files, script_store, stage_service,
                          work_binding)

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
    SPLIT_SIZE_MB 보다 크면 원고 조각으로 나눠 담는다 (_attach_docx·_attach_pdf).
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
            _attach_docx(db, project, file_obj, original_filename)
        if has_pdf:
            _attach_pdf(db, project, pdf_obj, pdf_filename)
        db.commit()
    except Exception:
        db.rollback()
        project_files.remove(project.id)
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


# ---------------------------------------------------------------- 원고 넣기 (큰 원고는 원고 조각으로)
# 원고 조각: 큰 원고를 SPLIT_SIZE_MB 이하로 나눈 것 (manuscript_parts). 작품의 원고 자리(stored_filename)에는
# 조각 Word 를 순서대로 이어 붙인 '합친 원고'를 둔다. 원고를 읽는 곳(분석·변환·인물표·오디오북)은 합친 원고만 읽는다.


def parts(db: Session, project_id: int) -> list[ManuscriptPart]:
    """원고 조각 (순서대로). 나누지 않은 작품은 빈 목록."""
    return list(db.scalars(select(ManuscriptPart).where(ManuscriptPart.project_id == project_id)
                           .order_by(ManuscriptPart.seq)))


def part(db: Session, project_id: int, seq: int) -> ManuscriptPart | None:
    return db.scalar(select(ManuscriptPart).where(ManuscriptPart.project_id == project_id, ManuscriptPart.seq == seq))


def _write(project_id: int, stored_name: str, data: bytes) -> None:
    path = project_files.stored(project_id, stored_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _attach_docx(db: Session, project: Project, file_obj, filename: str | None) -> None:
    """Word 원고를 저장한다. (commit 은 부르는 쪽에서, 실패하면 부르는 쪽이 작품 폴더를 정리)

    SPLIT_SIZE_MB 보다 크면 그림·개체를 뺀다 (앱은 글자만 씀). 그래도 크면 문단 경계에서 원고 조각으로 나눈다.
    """
    pid = project.id
    upload_name = project_files.new_upload_name()
    safe_name, upload_name = file_service.save_docx(pid, file_obj, filename, config.MAX_SOURCE_SIZE_MB, upload_name)
    upload = project_files.stored(pid, upload_name)
    project.original_filename = safe_name
    stored_name = project_files.new_manuscript_name()
    if upload.stat().st_size <= config.SPLIT_SIZE_BYTES:
        upload.rename(project_files.stored(pid, stored_name))
        _remove_if_empty(upload.parent)
        project.stored_filename = stored_name
        return
    data, removed = manuscript_split.strip_media(upload)
    upload.unlink()
    _remove_if_empty(upload.parent)
    _write(pid, stored_name, data)  # 합친 원고 = 그림을 뺀 Word 그대로 (조각을 이어 붙인 것과 같음)
    project.stored_filename = stored_name
    logger.info("큰 Word 원고: project=%s, 그림·개체 %s개를 빼서 %d bytes", pid, removed, len(data))
    if len(data) <= config.SPLIT_SIZE_BYTES:
        return
    stem = Path(safe_name).stem
    pieces = manuscript_split.split_docx(data, config.SPLIT_SIZE_BYTES)
    for seq, piece in enumerate(pieces, 1):
        name = project_files.new_part_name(".docx")
        _write(pid, name, piece.data)
        db.add(ManuscriptPart(project_id=pid, seq=seq, docx_name=f"{stem}_조각{seq}.docx", docx_stored=name,
                              converted_stored=name, unit="para", first=piece.start + 1, last=piece.end,
                              size=piece.size))
    logger.info("Word 원고를 조각 %s개로 나눔: project=%s %s", len(pieces), pid,
                [(p.start + 1, p.end, p.size) for p in pieces])


def _attach_pdf(db: Session, project: Project, pdf_obj, pdf_filename: str | None) -> None:
    """PDF 를 저장하고 Word 로 변환해 원고로 쓴다. (commit 은 부르는 쪽에서)

    SPLIT_SIZE_MB 보다 크면 쪽 경계에서 원고 조각으로 나눠 조각마다 변환하고, 조각 Word 를 이어 붙여 원고로 쓴다.
    나누기 전 원본 PDF 도 보관한다. 글자가 없는 조각(그림만 있는 쪽들)은 빈 조각으로 둔다.
    """
    pid = project.id
    pdf_name, pdf_stored = file_service.save_pdf(pid, pdf_obj, pdf_filename)
    project.source_pdf_filename = pdf_name
    project.source_pdf_stored = pdf_stored
    project.original_filename = f"{Path(pdf_name).stem}.docx"  # 변환한 Word 를 내려받을 때 쓰는 이름
    source = project_files.stored(pid, pdf_stored)
    if source.stat().st_size <= config.SPLIT_SIZE_BYTES:
        docx_stored, result = file_service.convert_pdf(pid, pdf_stored)
        project.source_pdf_pages = result.pages
        project.converted_filename = project.stored_filename = docx_stored
        logger.info("PDF 원고 변환: project=%s, %s → %s (%s쪽, 문단 %s개)", pid, pdf_name,
                    project.original_filename, result.pages, result.paragraphs)
        return
    try:
        pieces = manuscript_split.split_pdf(source, config.SPLIT_SIZE_BYTES)
    except Exception as exc:
        logger.warning("PDF 나누기 실패 (project=%s): %s", pid, exc)
        raise file_service.FileValidationError(
            "PDF 를 나누지 못했습니다. 암호가 걸렸거나 손상된 PDF 일 수 있습니다.") from exc
    stem = Path(pdf_name).stem
    docx_paths, empty = [], []
    for seq, piece in enumerate(pieces, 1):
        part_pdf = project_files.new_part_name(".pdf")
        _write(pid, part_pdf, piece.data)
        part_docx = project_files.new_part_name(".docx")
        try:
            file_service.convert_pdf(pid, part_pdf, part_docx)
        except file_service.FileValidationError as exc:
            if not isinstance(exc.__cause__, _no_text_error()):
                raise file_service.FileValidationError(f"조각 {seq} ({piece.start + 1}~{piece.end}쪽): {exc}") from exc
            empty.append(seq)
            Document().save(str(project_files.stored(pid, part_docx)))
        docx_paths.append(project_files.stored(pid, part_docx))
        db.add(ManuscriptPart(project_id=pid, seq=seq, docx_name=f"{stem}_조각{seq}_{piece.start + 1}-{piece.end}쪽.docx",
                              docx_stored=part_docx, converted_stored=part_docx, pdf_stored=part_pdf, unit="page",
                              first=piece.start + 1, last=piece.end, size=piece.size))
    if len(empty) == len(pieces):
        raise file_service.FileValidationError("PDF에서 글자를 찾지 못했습니다. 스캔한 이미지로 된 PDF는 변환할 수 없습니다.")
    merged = project_files.new_manuscript_name()
    manuscript_split.merge_docx(docx_paths, project_files.stored(pid, merged), page_breaks=True)
    project.source_pdf_pages = pieces[-1].end
    project.converted_filename = project.stored_filename = merged
    logger.info("PDF 원고를 조각 %s개로 나눠 변환: project=%s, %s (%s쪽) %s, 글자 없는 조각 %s", len(pieces), pid,
                pdf_name, pieces[-1].end, [(p.start + 1, p.end, p.size) for p in pieces], empty)


def _remove_if_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        pass


def _files(project_id: int) -> set[Path]:
    root = project_files.root(project_id)
    return {p for p in root.rglob("*") if p.is_file()} if root.exists() else set()


def _no_text_error():
    from app.services import pdf_converter  # 변환할 때만 불러옴
    return pdf_converter.NoTextError


def replace_part(db: Session, project: Project, seq: int, file_obj, original_filename: str | None) -> Project:
    """원고 조각 하나를 수정한 Word 로 교체하고 합친 원고를 다시 만든다.

    바꾸기 전 조각 Word 와 합친 원고는 manuscript_backups/ 에 보관한다. AI 작업 중에는 하지 않는다.
    """
    target = part(db, project.id, seq)
    if target is None:
        raise file_service.FileValidationError("원고 조각을 찾을 수 없습니다.")
    if reason := ai_job.blocking(db, project.id, "manuscript_replace"):
        raise file_service.FileValidationError(reason)
    pid = project.id
    new_part = project_files.new_part_name(".docx")
    safe_name, new_part = file_service.save_docx(pid, file_obj, original_filename, stored_name=new_part)
    all_parts = parts(db, pid)
    paths = [project_files.stored(pid, new_part if p.seq == seq else p.docx_stored) for p in all_parts]
    merged = project_files.new_manuscript_name()
    try:
        manuscript_split.merge_docx(paths, project_files.stored(pid, merged),
                                    page_breaks=any(p.unit == "page" for p in all_parts))
    except Exception:
        file_service.discard(pid, new_part)
        file_service.discard(pid, merged)
        raise
    old_part, old_merged = target.docx_stored, project.stored_filename
    part_backup = None
    try:
        part_backup = _backup_part(pid, old_part)
        merged_backup = file_service.backup_manuscript(pid, old_merged)
    except OSError as exc:
        if part_backup is not None:
            part_backup.rename(project_files.stored(pid, old_part))
        file_service.discard(pid, new_part)
        file_service.discard(pid, merged)
        raise file_service.FileValidationError(
            "지금 원고 파일이 다른 프로그램에서 열려 있어 교체하지 못했습니다. 닫은 뒤 다시 시도해 주세요.") from exc
    try:
        target.docx_stored = new_part
        target.docx_name = safe_name
        project.stored_filename = merged
        db.commit()
    except Exception:
        db.rollback()
        file_service.discard(pid, new_part)
        file_service.discard(pid, merged)
        if part_backup is not None:
            part_backup.rename(project_files.stored(pid, old_part))
        file_service.restore_manuscript(pid, merged_backup, old_merged)
        raise
    db.refresh(project)
    logger.info("원고 조각 교체: id=%s, 조각 %s → %s (이전 조각·합친 원고 백업)", pid, seq, safe_name)
    return project


def _backup_part(project_id: int, stored_name: str) -> Path | None:
    """조각 Word 를 manuscript_backups/ 로 옮긴다. 반환: 옮긴 위치 (없으면 None)"""
    source = project_files.stored(project_id, stored_name)
    if not source.exists():
        return None
    backup_dir = project_files.manuscript_backup_dir(project_id)
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{datetime.now():%Y%m%d-%H%M%S}-part-{Path(stored_name).name}"
    source.rename(target)
    return target


def replace_manuscript(db: Session, project: Project, file_obj, original_filename: str | None) -> Project:
    """원고를 수정한 DOCX 로 교체한다. (예: PDF 에서 변환한 Word 를 내려받아 고친 뒤 다시 올림)

    - 지금 원고는 manuscript_backups/ 로 옮겨 보관한다.
    - AI 변환·인물표 생성이 진행 중이면 교체하지 않는다. (그 작업이 지금 원고를 읽는 중)
    - 오디오북은 다음에 상세 화면을 열 때 새 원고로 대본을 다시 만든다. (이전 대본은 백업)
    """
    if not project.stored_filename:
        raise file_service.FileValidationError("교체할 원고가 없습니다. 원고 업로드를 이용해 주세요.")
    if parts(db, project.id):
        raise file_service.FileValidationError("나눠서 올린 원고는 조각마다 교체해 주세요.")
    if reason := ai_job.blocking(db, project.id, "manuscript_replace"):
        raise file_service.FileValidationError(reason)
    safe_name, stored_name = file_service.save_docx(project.id, file_obj, original_filename)
    old_name = project.stored_filename
    try:
        backup = file_service.backup_manuscript(project.id, old_name)
    except OSError as exc:
        file_service.discard(project.id, stored_name)
        raise file_service.FileValidationError(
            "지금 원고 파일이 다른 프로그램에서 열려 있어 교체하지 못했습니다. 닫은 뒤 다시 시도해 주세요.") from exc
    try:
        project.original_filename = safe_name
        project.stored_filename = stored_name
        db.commit()
    except Exception:
        db.rollback()
        file_service.discard(project.id, stored_name)
        file_service.restore_manuscript(project.id, backup, old_name)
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

    before = _files(project.id)
    try:
        _attach_docx(db, project, file_obj, original_filename)
        db.commit()
    except Exception:
        db.rollback()
        for path in _files(project.id) - before:  # 이번에 만든 파일 (원고·조각)
            path.unlink(missing_ok=True)
        raise

    db.refresh(project)
    logger.info("원고 추가: id=%s, file=%s", project.id, project.original_filename)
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
    if project_files.book_file(project.id).exists() or script_store.list_works(project.id):
        return True
    return ai_job.latest(db, ai_job.kind("convert"), project.id) is not None


# ---------------------------------------------------------------- 작품 삭제



@dataclass
class DeleteResult:
    deleted: list[str] = field(default_factory=list)  # 삭제한 작품명
    busy: list[str] = field(default_factory=list)  # AI 작업 중이라 남긴 작품명
    failed: list[str] = field(default_factory=list)  # 파일을 옮기지 못해 남긴 작품명
    confirmed: list[str] = field(default_factory=list)  # 차수 확정 버전이 있어 남긴 작품명 (확인란 없이)
    missing: int = 0  # 이미 없는 작품 수


def delete_projects(db: Session, project_ids: list[int], allow_confirmed: bool = False) -> DeleteResult:
    """선택한 작품과 관련 정보를 모두 완전히 삭제한다. (되돌릴 수 없음)

    - DB: 작품, AI 변환 기록, 인물표 생성 기록, 대본 버전 목록, 작업본 묶임
    - 파일: data/uploads/{작품ID}/ 전체 (원고, 작업본·버전, 변환 결과·캐시, 인물표, 오디오북 파일, 백업)
    작품마다 따로 처리하고, 삭제하지 못한 작품은 그대로 남는다.
    차수 확정 버전이 있는 작품은 allow_confirmed 일 때만 지운다.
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
        if not allow_confirmed and stage_service.works_with_confirmed(db, project_id):
            result.confirmed.append(title)
            continue
        # 1) 폴더를 한 번에 옮긴다. 실패하면 아무것도 바뀌지 않는다.
        try:
            moved = project_files.detach_project(project_id)
        except OSError:
            logger.exception("작품 삭제 실패 (폴더를 옮기지 못함): id=%s, title=%r", project_id, title)
            result.failed.append(title)
            continue
        # 2) DB 기록 삭제. 실패하면 폴더를 되돌려 작품을 원래대로 둔다.
        try:
            work_binding.forget_project(db, project_id)
            for model in (ConversionJob, BibleJob, ScriptVersion, ManuscriptPart):
                db.execute(delete(model).where(model.project_id == project_id))
            db.delete(project)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("작품 삭제 실패 (DB): id=%s, title=%r", project_id, title)
            try:
                project_files.restore_project(project_id, moved)
            except OSError:
                logger.exception("작품 폴더를 되돌리지 못했습니다: %s → id=%s", moved, project_id)
            result.failed.append(title)
            continue
        # 3) 옮겨 둔 폴더를 지운다.
        project_files.purge(moved)
        logger.info("작품 삭제: id=%s, title=%r", project_id, title)
        result.deleted.append(title)
    return result


# ---------------------------------------------------------------- 재실행 (오디오드라마)


class RerunError(Exception):
    """재실행하지 않은 이유 (화면에 그대로 보여 줌)."""


@dataclass
class RerunResult:
    title: str
    works: int = 0  # 지운 작업본 수
    jobs: int = 0  # 지운 변환 기록 수
    confirmed: list[str] = field(default_factory=list)  # 지운 확정 차수 이름 (1차, 2차 …)


def rerun(db: Session, project: Project, allow_confirmed: bool = False) -> RerunResult:
    """원고 분석부터 다시: 원고는 그대로 두고, 분석 뒤에 생긴 작업 결과를 모두 지워 '원고 업로드 완료'로 되돌린다.

    - 지우는 것 — DB: AI 변환 기록, 인물표 생성 기록, 대본 버전(차수 확정 포함), 작업본 묶임
                  파일: 작업본 전부(버전·올린 XLSX 미리보기), 변환 결과·캐시, 차수별 인물표·백업
    - 남기는 것 — 작품 정보, 원고, 원고 조각, PDF 원본, 원고 교체 백업
    원고 분석은 화면을 열 때마다 새로 하므로 지운 뒤 바로 새 분석이 보인다. AI 변환은 사람이 다시 시작한다.
    차수 확정 버전이 있으면 allow_confirmed 일 때만 지운다. (되돌릴 수 없음)
    """
    if project.is_audiobook:
        raise RerunError("재실행은 오디오드라마 작품에만 있습니다.")
    if not project.stored_filename:
        raise RerunError("원고가 없어 재실행할 수 없습니다. 먼저 원고를 올려 주세요.")
    if reason := ai_job.blocking(db, project.id, "project_rerun"):
        raise RerunError(reason)
    confirmed = stage_service.confirmed_stages(db, project.id)
    if confirmed and not allow_confirmed:
        raise RerunError("차수 확정 버전이 있어 재실행하지 않았습니다. 확정 버전 삭제에 동의한 뒤 다시 해 주세요.")
    result = RerunResult(project.title, works=len(script_store.list_works(project.id)),
                         confirmed=[stage_service.label(s) for s in confirmed])
    result.jobs = len(list(db.scalars(select(ConversionJob.id).where(ConversionJob.project_id == project.id))))
    # 1) 파일을 한 번에 옮긴다. 실패하면 아무것도 바뀌지 않는다.
    try:
        moved = project_files.detach_results(project.id)
    except OSError as exc:
        logger.exception("재실행 실패 (폴더를 옮기지 못함): id=%s", project.id)
        raise RerunError("작업본·인물표 파일이 다른 프로그램에서 열려 있어 재실행하지 못했습니다. 닫은 뒤 다시 해 주세요.") from exc
    # 2) DB 기록 삭제. 실패하면 파일을 되돌린다.
    try:
        work_binding.forget_project(db, project.id)
        for model in (ConversionJob, BibleJob, ScriptVersion):
            db.execute(delete(model).where(model.project_id == project.id))
        project.updated_at = datetime.now()
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("재실행 실패 (DB): id=%s", project.id)
        try:
            project_files.restore_results(moved)
        except OSError:
            logger.exception("재실행: 옮긴 폴더를 되돌리지 못했습니다: id=%s %s", project.id, moved)
        raise
    # 3) 옮겨 둔 폴더를 지운다.
    project_files.purge_results(moved)
    logger.info("재실행: id=%s, title=%r, 작업본 %s개, 변환 기록 %s개, 확정 차수 %s",
                project.id, project.title, result.works, result.jobs, result.confirmed)
    return result
