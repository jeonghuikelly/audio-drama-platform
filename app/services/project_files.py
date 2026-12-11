"""작품 폴더 배치: 작품 하나의 파일이 디스크 어디에 있는지는 이 module 만 안다.

  data/uploads/{작품 id}/
  ├── {무작위}.docx                원고 (PDF 로 올렸으면 변환한 Word)
  ├── source/{무작위}.pdf           올린 PDF 원본 (나눴어도 나누기 전 원본 하나)
  ├── parts/{무작위}.pdf·.docx      원고 조각 (큰 원고를 나눈 것, 원고 자리에는 조각 Word 를 합친 것)
  ├── manuscript_backups/          원고 교체 전 원고
  │
  │   ── 오디오드라마 ──
  ├── conversion/job{id}.json      변환 결과   (+ cache/  구간별 AI 응답)
  ├── script/                      작업본 1    (working.json, versions/v{n}.json, pending_upload.json)
  ├── script-2/, script-3/ …       작업본 2, 3 … (같은 구조)
  ├── bible/stage-{차수}/bible.json 차수별 인물표 (+ backups/ 다시 생성·되돌리기 전 백업), bible/cache/ 공용
│                                (예전 bible/bible.json 은 서버 시작 때 stage-1 로 옮김)
  │
  │   ── 오디오북 ──
  ├── audiobook/book.json          오디오북 대본 (+ backup/, pending_upload.json)
  │
  └── .deleting-script-2-{8자}/    지우는 중인 작업본 폴더 (재실행 때는 .deleting-conversion-…, .deleting-bible-… 도)
  data/uploads/.deleting-{작품 id}-{8자}/   지우는 중인 작품 폴더

새 영역(예: 목소리 배정)이 생기면 여기에 함수를 더한다. 다른 곳에서 경로를 직접 이어 붙이지 않는다.

지우기는 '삭제 대기' 이름으로 한 번에 옮긴 뒤(detach) → DB 정리 → 지운다(purge).
DB 가 실패하면 되돌린다(restore). 지우다 남은 폴더는 서버를 다시 시작할 때 purge_leftovers 가 지운다.
옮겨 둔 폴더는 이름이 점으로 시작하므로 작업본 목록(works)에 나오지 않는다.
"""
import logging
import shutil
import uuid
from pathlib import Path

from app import config

logger = logging.getLogger(__name__)

_DELETING = ".deleting-"


# ---------------------------------------------------------------- 공통: 작품 폴더·원고

def root(project_id: int) -> Path:
    """작품 폴더."""
    return config.UPLOAD_DIR / str(project_id)


def stored(project_id: int, stored_name: str) -> Path:
    """DB 에 적어 둔 저장 이름(원고 'abc.docx', PDF 'source/abc.pdf')의 실제 위치."""
    return root(project_id) / stored_name


def new_manuscript_name() -> str:
    return f"{uuid.uuid4().hex}.docx"


def new_pdf_name() -> str:
    return f"source/{uuid.uuid4().hex}.pdf"


def new_upload_name() -> str:
    """나누기 전 큰 Word 를 잠시 두는 곳 (그림을 뺀 뒤 지움)."""
    return f"source/{uuid.uuid4().hex}.docx"


def new_part_name(ext: str) -> str:
    """원고 조각 파일 ('.pdf' 조각 PDF, '.docx' 조각 Word)."""
    return f"parts/{uuid.uuid4().hex}{ext}"


def manuscript_backup_dir(project_id: int) -> Path:
    return root(project_id) / "manuscript_backups"


def remove(project_id: int) -> None:
    """작품 등록이 실패했을 때 방금 만든 폴더를 정리한다."""
    shutil.rmtree(root(project_id), ignore_errors=True)


# ---------------------------------------------------------------- 오디오드라마: 작업본
# 작업본 1 은 예전부터 쓰던 script/, 2 부터는 script-2/, script-3/ …

def _work_name(work: int) -> str:
    return "script" if work == 1 else f"script-{work}"


def _work_number(name: str) -> int | None:
    """폴더 이름 → 작업본 번호. 작업본 폴더가 아니면 None."""
    if name == "script":
        return 1
    number = name.removeprefix("script-")
    if name.startswith("script-") and number.isdigit() and int(number) > 1:
        return int(number)
    return None


def work_dir(project_id: int, work: int = 1) -> Path:
    return root(project_id) / _work_name(work)


def working_file(project_id: int, work: int = 1) -> Path:
    return work_dir(project_id, work) / "working.json"


def versions_dir(project_id: int, work: int = 1) -> Path:
    return work_dir(project_id, work) / "versions"


def version_file(project_id: int, work: int, filename: str) -> Path:
    return versions_dir(project_id, work) / filename


def script_pending_upload(project_id: int, work: int = 1) -> Path:
    """XLSX 를 올려 미리보기 중인 작업본 (적용 전)."""
    return work_dir(project_id, work) / "pending_upload.json"


def works(project_id: int) -> list[int]:
    """작업본 파일이 있는 작업본 번호 (작은 번호부터)."""
    base = root(project_id)
    if not base.exists():
        return []
    found = []
    for path in base.iterdir():
        number = _work_number(path.name)
        if number is not None and (path / "working.json").exists():
            found.append(number)
    return sorted(found)


# ---------------------------------------------------------------- 오디오드라마: 변환·인물표

def conversion_dir(project_id: int) -> Path:
    return root(project_id) / "conversion"


def conversion_result_name(job_id: int) -> str:
    return f"job{job_id}.json"


def conversion_result(project_id: int, filename: str) -> Path:
    return conversion_dir(project_id) / filename


def conversion_cache(project_id: int) -> Path:
    return conversion_dir(project_id) / "cache"


def bible_dir(project_id: int) -> Path:
    return root(project_id) / "bible"


def bible_stage_dir(project_id: int, stage: str) -> Path:
    return bible_dir(project_id) / f"stage-{stage}"


def bible_file(project_id: int, stage: str) -> Path:
    """차수별 인물표 (stage: 차수 저장 값 1·2·3·4·M)."""
    return bible_stage_dir(project_id, stage) / "bible.json"


def bible_backups(project_id: int, stage: str) -> Path:
    return bible_stage_dir(project_id, stage) / "backups"


def bible_legacy_file(project_id: int) -> Path:
    """차수 구분 전의 인물표 (서버 시작 때 1차로 옮김)."""
    return bible_dir(project_id) / "bible.json"


def bible_cache(project_id: int) -> Path:
    return bible_dir(project_id) / "cache"


def bible_old_backups(project_id: int) -> Path:
    """예전 버전이 남긴 인물표 백업 폴더 (지금은 만들지 않고, 옮길 때 정리만 함)."""
    return bible_dir(project_id) / "backups"


# ---------------------------------------------------------------- 오디오북

def audiobook_dir(project_id: int) -> Path:
    return root(project_id) / "audiobook"


def book_file(project_id: int) -> Path:
    return audiobook_dir(project_id) / "book.json"


def book_backup_dir(project_id: int) -> Path:
    return audiobook_dir(project_id) / "backup"


def audiobook_pending_upload(project_id: int) -> Path:
    return audiobook_dir(project_id) / "pending_upload.json"


# ---------------------------------------------------------------- 지우기: 옮기기 → (DB) → 지우기 / 되돌리기
# DB 가 지운 작품·작업본 번호를 새것에 다시 쓰므로, 일부 파일만 남으면 새것에 섞인다. 그래서 한 번에 옮긴다.
# 파일이 다른 프로그램에서 열려 있으면 (Windows) 옮길 때 OSError 가 나고, 이때는 아무것도 바뀌지 않는다.

def _detach(source: Path, target_name: str) -> Path | None:
    if not source.exists():
        return None
    target = source.parent / f"{_DELETING}{target_name}-{uuid.uuid4().hex[:8]}"
    source.rename(target)
    return target


def detach_project(project_id: int) -> Path | None:
    """작품 폴더를 삭제 대기 이름으로 옮긴다. 폴더가 없으면 None."""
    return _detach(root(project_id), str(project_id))


def restore_project(project_id: int, moved: Path | None) -> None:
    """옮겨 둔 작품 폴더를 원래 이름으로 되돌린다."""
    if moved is not None:
        moved.rename(root(project_id))


def detach_work(project_id: int, work: int) -> Path | None:
    """작업본 폴더를 삭제 대기 이름으로 옮긴다. (작업본 목록에서 바로 빠짐) 폴더가 없으면 None."""
    return _detach(work_dir(project_id, work), _work_name(work))


def restore_work(project_id: int, work: int, moved: Path | None) -> None:
    """옮겨 둔 작업본 폴더를 원래 이름으로 되돌린다."""
    if moved is not None:
        moved.rename(work_dir(project_id, work))


def detach_results(project_id: int) -> list[tuple[Path, Path]]:
    """재실행: 원고 분석 뒤에 생긴 것(작업본 전부, 변환 결과·캐시, 인물표)을 삭제 대기 이름으로 옮긴다.

    원고·원고 조각·PDF 원본·원고 교체 백업은 그대로. 하나라도 옮기지 못하면 옮긴 것을 되돌리고 OSError.
    반환: [(원래 위치, 옮긴 위치)] — restore_results / purge_results 에 넘긴다.
    """
    sources = [work_dir(project_id, w) for w in works(project_id)]
    base = root(project_id)
    if base.exists():  # working.json 이 없는 작업본 폴더(만들다 만 것)도 함께
        sources += [p for p in base.iterdir() if _work_number(p.name) is not None and p not in sources]
    sources += [conversion_dir(project_id), bible_dir(project_id)]
    moved: list[tuple[Path, Path]] = []
    try:
        for source in sources:
            target = _detach(source, source.name)
            if target is not None:
                moved.append((source, target))
    except OSError:
        restore_results(moved)
        raise
    return moved


def restore_results(moved: list[tuple[Path, Path]]) -> None:
    for source, target in reversed(moved):
        target.rename(source)


def purge_results(moved: list[tuple[Path, Path]]) -> None:
    for _, target in moved:
        purge(target)


def detach_bible_stage(project_id: int, stage: str) -> Path | None:
    """차수 확정 삭제: 그 차수의 인물표 폴더(인물표·백업)를 삭제 대기 이름으로 옮긴다. 없으면 None."""
    return _detach(bible_stage_dir(project_id, stage), f"bible-stage-{stage}")


def restore_bible_stage(project_id: int, stage: str, moved: Path | None) -> None:
    if moved is not None:
        moved.rename(bible_stage_dir(project_id, stage))


def purge(moved: Path | None) -> None:
    """옮겨 둔 폴더를 지운다. 다 지우지 못한 것은 서버를 다시 시작할 때 다시 지운다."""
    if moved is None:
        return
    shutil.rmtree(moved, ignore_errors=True)
    if moved.exists():
        logger.warning("폴더를 다 지우지 못했습니다: %s (서버를 다시 시작하면 다시 지웁니다)", moved)


def purge_leftovers() -> None:
    """지우다 남은 삭제 대기 폴더(작품·작업본)를 지운다. (서버 시작 시)"""
    if not config.UPLOAD_DIR.exists():
        return
    for path in config.UPLOAD_DIR.glob(f"{_DELETING}*"):  # 작품 폴더
        purge(path)
    for path in config.UPLOAD_DIR.glob(f"*/{_DELETING}*"):  # 작품 안의 작업본 폴더
        purge(path)
    for path in config.UPLOAD_DIR.glob(f"*/bible/{_DELETING}*"):  # 확정 삭제한 차수의 인물표 폴더
        purge(path)
