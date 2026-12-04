"""원고 파일(DOCX·PDF) 검증 및 저장, PDF → DOCX 변환, 원고 교체 백업. (경로는 project_files)"""
import logging
import re
from datetime import datetime
from pathlib import Path

from docx import Document

from app import config
from app.services import project_files

logger = logging.getLogger(__name__)

# 파일명에 허용하지 않는 문자 (경로 구분자, 제어문자, Windows 금지 문자)
_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class FileValidationError(Exception):
    """사용자에게 보여줄 업로드 오류."""


_KIND_MESSAGES = {".docx": "DOCX 파일(.docx)만 업로드할 수 있습니다.", ".pdf": "PDF 파일(.pdf)만 업로드할 수 있습니다."}


def sanitize_filename(filename: str | None, extensions: set[str] | None = None) -> str:
    """원본 파일명을 검증하고 안전한 형태로 정리한다. extensions: 허용 확장자 (기본: DOCX)"""
    extensions = extensions or config.ALLOWED_EXTENSIONS
    if not filename or not filename.strip():
        raise FileValidationError("파일을 선택해 주세요.")

    # 브라우저에 따라 전체 경로가 올 수 있으므로 마지막 부분만 사용
    name = filename.replace("\\", "/").split("/")[-1]
    name = _UNSAFE_CHARS.sub("_", name).strip().strip(".")

    if not name or Path(name).stem.strip() == "":
        raise FileValidationError("올바르지 않은 파일명입니다.")
    if len(name) > config.FILENAME_MAX_LENGTH:
        raise FileValidationError(
            f"파일명은 {config.FILENAME_MAX_LENGTH}자 이하여야 합니다."
        )

    ext = Path(name).suffix.lower()
    if ext not in extensions:
        raise FileValidationError(_KIND_MESSAGES.get(next(iter(extensions)), "지원하지 않는 파일 형식입니다."))

    return name


def save_docx(project_id: int, file_obj, original_filename: str | None, max_mb: int | None = None,
              stored_name: str | None = None) -> tuple[str, str]:
    """DOCX 파일을 검증한 뒤 프로젝트 폴더에 저장한다.

    반환값: (정리된 원본 파일명, 저장된 파일명)
    """
    safe_name = sanitize_filename(original_filename)

    max_mb = max_mb or config.SPLIT_SIZE_MB
    stored_name = stored_name or project_files.new_manuscript_name()
    target_path = project_files.stored(project_id, stored_name)
    target_dir = target_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    # 용량 제한을 지키며 조금씩 나눠서 저장
    written = 0
    try:
        with target_path.open("wb") as out:
            while chunk := file_obj.read(1024 * 1024):
                written += len(chunk)
                if written > max_mb * 1024 * 1024:
                    raise FileValidationError(f"파일 크기는 {max_mb}MB 이하여야 합니다.")
                out.write(chunk)

        if written == 0:
            raise FileValidationError("빈 파일은 업로드할 수 없습니다.")

        # 확장자만 바꾼 가짜 파일을 막기 위해 실제로 열어본다.
        try:
            Document(str(target_path))
        except Exception as exc:  # BadZipFile, KeyError 등 python-docx가 내는 모든 오류
            logger.warning("DOCX 열기 실패 (project=%s, file=%s): %s", project_id, safe_name, exc)
            raise FileValidationError(
                "올바른 DOCX 파일이 아닙니다. Word에서 .docx 형식으로 저장한 파일을 올려 주세요."
            ) from exc
    except Exception:
        target_path.unlink(missing_ok=True)
        _remove_dir_if_empty(target_dir)
        raise

    logger.info(
        "원고 저장 완료: project=%s, original=%s, stored=%s, size=%d bytes",
        project_id, safe_name, stored_name, written,
    )
    return safe_name, stored_name


def save_pdf(project_id: int, file_obj, original_filename: str | None) -> tuple[str, str]:
    """PDF 원본을 검증한 뒤 작품 폴더의 source/ 에 저장한다. 반환: (정리된 원본 파일명, 'source/{무작위}.pdf')"""
    safe_name = sanitize_filename(original_filename, {".pdf"})
    stored_name = project_files.new_pdf_name()
    target_path = project_files.stored(project_id, stored_name)
    target_dir = target_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    try:
        with target_path.open("wb") as out:
            while chunk := file_obj.read(1024 * 1024):
                if written == 0 and not chunk.lstrip()[:5].startswith(b"%PDF-"):
                    raise FileValidationError("올바른 PDF 파일이 아닙니다.")
                written += len(chunk)
                if written > config.MAX_SOURCE_SIZE_BYTES:
                    raise FileValidationError(f"PDF 파일 크기는 {config.MAX_SOURCE_SIZE_MB}MB 이하여야 합니다.")
                out.write(chunk)
        if written == 0:
            raise FileValidationError("빈 파일은 업로드할 수 없습니다.")
    except Exception:
        target_path.unlink(missing_ok=True)
        _remove_dir_if_empty(target_dir)
        raise
    logger.info("PDF 원고 저장: project=%s, original=%s, stored=%s, size=%d bytes",
                project_id, safe_name, stored_name, written)
    return safe_name, stored_name


def convert_pdf(project_id: int, pdf_stored: str, stored_name: str | None = None):
    """저장한 PDF 를 Word 로 변환해 원고 자리에 저장한다. 반환: (저장된 DOCX 파일명, 변환 결과)

    변환할 수 없으면 FileValidationError (사용자에게 이유 표시).
    """
    from app.services import pdf_converter  # 변환할 때만 불러옴

    stored_name = stored_name or project_files.new_manuscript_name()
    target = project_files.stored(project_id, stored_name)
    try:
        result = pdf_converter.convert(project_files.stored(project_id, pdf_stored), target)
    except pdf_converter.PdfConvertError as exc:
        target.unlink(missing_ok=True)
        raise FileValidationError(str(exc)) from exc
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return stored_name, result


def backup_manuscript(project_id: int, stored_filename: str | None) -> Path | None:
    """원고를 교체하기 전에 지금 원고를 manuscript_backups/ 로 옮긴다. 반환: 옮긴 위치 (없으면 None)"""
    if not stored_filename:
        return None
    source = project_files.stored(project_id, stored_filename)
    if not source.exists():
        return None
    backup_dir = project_files.manuscript_backup_dir(project_id)
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{stored_filename}"
    source.rename(target)
    return target


def restore_manuscript(project_id: int, backup: Path | None, stored_filename: str) -> None:
    """원고 교체를 끝내지 못했을 때 백업해 둔 원고를 원래 이름으로 되돌린다."""
    if backup is not None:
        backup.rename(project_files.stored(project_id, stored_filename))


def discard(project_id: int, stored_name: str) -> None:
    """방금 저장했지만 쓰지 않게 된 원고 파일을 지운다. (DB 저장 실패 등)"""
    project_files.stored(project_id, stored_name).unlink(missing_ok=True)


def manuscript_file(project_id: int, stored_filename: str | None) -> Path | None:
    """저장한 원고(또는 PDF) 파일. 없으면 None."""
    if not stored_filename:
        return None
    path = project_files.stored(project_id, stored_filename)
    return path if path.exists() else None


def get_file_size(project_id: int, stored_filename: str | None) -> int | None:
    if not stored_filename:
        return None
    path = project_files.stored(project_id, stored_filename)
    return path.stat().st_size if path.exists() else None


def file_exists(project_id: int, stored_filename: str | None) -> bool:
    if not stored_filename:
        return False
    return project_files.stored(project_id, stored_filename).exists()


def _remove_dir_if_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass
