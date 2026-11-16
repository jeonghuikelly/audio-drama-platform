"""원고 DOCX 파일 검증 및 저장."""
import logging
import re
import shutil
import uuid
from pathlib import Path

from docx import Document

from app import config

logger = logging.getLogger(__name__)

# 파일명에 허용하지 않는 문자 (경로 구분자, 제어문자, Windows 금지 문자)
_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class FileValidationError(Exception):
    """사용자에게 보여줄 업로드 오류."""


def sanitize_filename(filename: str | None) -> str:
    """원본 파일명을 검증하고 안전한 형태로 정리한다."""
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
    if ext not in config.ALLOWED_EXTENSIONS:
        raise FileValidationError("DOCX 파일(.docx)만 업로드할 수 있습니다.")

    return name


def project_upload_dir(project_id: int) -> Path:
    return config.UPLOAD_DIR / str(project_id)


def save_docx(project_id: int, file_obj, original_filename: str | None) -> tuple[str, str]:
    """DOCX 파일을 검증한 뒤 프로젝트 폴더에 저장한다.

    반환값: (정리된 원본 파일명, 저장된 파일명)
    """
    safe_name = sanitize_filename(original_filename)

    target_dir = project_upload_dir(project_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.docx"
    target_path = target_dir / stored_name

    # 용량 제한을 지키며 조금씩 나눠서 저장
    written = 0
    try:
        with target_path.open("wb") as out:
            while chunk := file_obj.read(1024 * 1024):
                written += len(chunk)
                if written > config.MAX_UPLOAD_SIZE_BYTES:
                    raise FileValidationError(
                        f"파일 크기는 {config.MAX_UPLOAD_SIZE_MB}MB 이하여야 합니다."
                    )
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


def get_file_size(project_id: int, stored_filename: str | None) -> int | None:
    if not stored_filename:
        return None
    path = project_upload_dir(project_id) / stored_filename
    return path.stat().st_size if path.exists() else None


def file_exists(project_id: int, stored_filename: str | None) -> bool:
    if not stored_filename:
        return False
    return (project_upload_dir(project_id) / stored_filename).exists()


def remove_project_dir(project_id: int) -> None:
    """작품 등록이 실패했을 때 방금 만든 폴더를 정리한다."""
    shutil.rmtree(project_upload_dir(project_id), ignore_errors=True)


def _remove_dir_if_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass
