"""오디오북 대본: 만들기·저장·파일 분할·XLSX/ZIP 내려받기를 화면(router)과 연결한다.

저장 위치: 작품 폴더의 audiobook/book.json  (다시 만들 때 이전 파일은 backup/ 에 보관, 경로는 project_files)
AI 를 쓰지 않으므로 비용이 없다.
"""
import io
import json
import logging
import re
import shutil
import zipfile
from datetime import date, datetime
from pathlib import Path

from app.models.project import Project
from app.services import audiobook_parser, audiobook_script, audiobook_xlsx, project_files, script_service
from app.services.audiobook_parser import FLAG_LABELS, HEADING
from app.services.docx_parser import ManuscriptParseError

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
MAX_LINES = audiobook_script.MAX_LINES_PER_SHEET  # 시트당


class AudiobookError(Exception):
    """사용자에게 보여줄 오류."""


book_path = project_files.book_file


def load_book(project_id: int) -> dict | None:
    path = book_path(project_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("오디오북 대본 파일을 읽지 못함: %s", path)
        raise AudiobookError("저장된 오디오북 대본을 읽지 못했습니다. (logs/app.log 참고)")


def _save(project_id: int, book: dict) -> None:
    book["updated_at"] = datetime.now().isoformat(timespec="seconds")
    book["revision"] = book.get("revision", 0) + 1  # 저장할 때마다 증가 (업로드 미리보기 후 변경 감지용)
    path = book_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


BACKUP_REASONS = {"regenerate": "다시 만들기 전", "upload": "수정본 적용 전", "restore": "되돌리기 전"}
_BACKUP_NAME = re.compile(r"^book_\d{8}_\d{6}(?:_\d+)?(?:_(regenerate|upload|restore))?\.json$")


def _backup(project_id: int, reason: str = "regenerate") -> Path | None:
    path = book_path(project_id)
    if not path.exists():
        return None
    backup = project_files.book_backup_dir(project_id)
    backup.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = backup / f"book_{stamp}_{reason}.json"
    n = 1
    while target.exists():  # 같은 초에 두 번 백업해도 덮어쓰지 않는다
        target = backup / f"book_{stamp}_{n}_{reason}.json"
        n += 1
    shutil.copy2(path, target)
    logger.info("오디오북 대본 백업: %s", target)
    return target


def list_backups(project_id: int, limit: int = 10) -> list[dict]:
    folder = project_files.book_backup_dir(project_id)
    if not folder.exists():
        return []
    items = []
    for f in sorted(folder.glob("book_*.json"), reverse=True)[:limit]:
        m = _BACKUP_NAME.match(f.name)
        if not m:
            continue
        stamp = datetime.strptime(f.name[5:20], "%Y%m%d_%H%M%S")
        items.append({"name": f.name, "time": stamp.strftime("%m-%d %H:%M:%S"),
                      "reason": BACKUP_REASONS.get(m.group(1) or "regenerate", "")})
    return items


def restore_backup(project_id: int, name: str) -> dict:
    """백업으로 되돌린다. 지금 상태도 먼저 백업하므로 되돌리기를 다시 되돌릴 수 있다."""
    if not _BACKUP_NAME.match(name or ""):
        raise AudiobookError("백업 파일 이름이 올바르지 않습니다.")
    source = project_files.book_backup_dir(project_id) / name
    if not source.exists():
        raise AudiobookError("백업 파일을 찾을 수 없습니다.")
    try:
        book = json.loads(source.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AudiobookError("백업 파일을 읽지 못했습니다.") from exc
    _backup(project_id, "restore")
    _save(project_id, book)
    logger.info("오디오북 대본 되돌리기: project=%s, %s", project_id, name)
    return book


def has_uploaded_parts(book: dict | None) -> bool:
    return bool(book) and any(p.get("uploaded_at") for p in book["parts"])


# ---------------------------------------------------------------- 만들기


def generate(project: Project, confirm_discard_uploads: bool = True) -> dict:
    """원고 DOCX 로 오디오북 대본을 만든다. (이미 있으면 백업 후 새로 만듦)

    수정본(XLSX 업로드)을 반영한 파일이 있으면 confirm_discard_uploads=True 일 때만 다시 만든다.
    """
    if not confirm_discard_uploads and has_uploaded_parts(load_book(project.id)):
        raise AudiobookError("수정본을 반영한 파일이 있습니다. 다시 만들면 수정 내용이 사라집니다"
                             " (백업은 남음). 확인란에 체크한 뒤 다시 눌러 주세요.")
    path = script_service.manuscript_path(project)
    if path is None:
        raise AudiobookError("원고 파일이 없습니다.")
    try:
        parsed = audiobook_parser.parse_book(path)
    except ManuscriptParseError as exc:
        raise AudiobookError(str(exc)) from exc
    lines = audiobook_script.build_lines(parsed)
    if not any(ln.kind != audiobook_script.KIND_BLANK for ln in lines):
        raise AudiobookError("원고에서 본문을 찾지 못했습니다.")
    pages = audiobook_script.estimate_pages(parsed, lines)
    starts = audiobook_script.propose_parts(parsed, lines)

    blocks = []
    for i, b in enumerate(parsed.blocks):
        page, exact = pages.get(i, (None, False))
        blocks.append({"kind": b.kind, "text": b.text if b.kind == HEADING else b.text[:60],
                       "level": b.level, "toc_page": b.toc_page, "page": page, "page_exact": exact,
                       "source": b.source})
    book = {
        "version": FORMAT_VERSION,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "source_file": project.stored_filename,
        "title": parsed.title,
        "line_width": parsed.line_width,
        "excluded": parsed.excluded,
        "toc": [{"title": t.title, "page": t.page, "block": t.block} for t in parsed.toc],
        "end_page": pages.get(-1, (None, False))[0],
        "blocks": blocks,
        "lines": [ln.to_dict() for ln in lines],
        "parts": [],
    }
    book["parts"] = _default_parts(book, starts)
    _backup(project.id, "regenerate")
    _save(project.id, book)
    logger.info("오디오북 대본 생성: project=%s, 행 %s, 파일 %s개", project.id, len(lines), len(starts))
    return book


def ensure_book(project: Project) -> dict | None:
    """대본이 없으면 만든다. 원고가 바뀌었으면(다른 파일) 다시 만든다."""
    book = load_book(project.id)
    if book is not None and book.get("source_file") == project.stored_filename:
        return book
    if script_service.manuscript_path(project) is None:
        return None
    return generate(project)


# ---------------------------------------------------------------- 분할


def _lines_objects(book: dict) -> list[audiobook_script.BookLine]:
    return [audiobook_script.BookLine(**ln) for ln in book["lines"]]


def _starts(book: dict) -> list[int]:
    return [p["start_block"] for p in book["parts"]]


def _block_page(book: dict, block: int) -> tuple[int | None, bool]:
    b = book["blocks"][block]
    return b.get("page"), bool(b.get("page_exact"))


def _default_parts(book: dict, starts: list[int], keep: dict | None = None) -> list[dict]:
    """시작 블록 목록 → 파일 목록. 끝 쪽은 다음 파일 시작 쪽 - 1 (마지막은 추정 끝 쪽)."""
    keep = keep or {}
    parts = []
    for k, s in enumerate(starts):
        page_from, exact_from = _block_page(book, s)
        if k + 1 < len(starts):
            nxt, _ = _block_page(book, starts[k + 1])
            page_to = (nxt - 1) if nxt is not None else None
        else:
            page_to = book.get("end_page")
        if page_from is not None and page_to is not None and page_to < page_from:
            page_to = page_from
        part = {"start_block": s, "page_from": page_from, "page_to": page_to,
                "page_exact": exact_from, "include": True}
        if s in keep:  # 같은 위치에서 시작하는 파일: 포함 여부와 사람이 고친 쪽 번호는 유지
            old = keep[s]
            part["include"] = old.get("include", True)
            if old.get("uploaded_at") and k + 1 < len(starts) and old.get("next_start") == starts[k + 1] \
                    or old.get("uploaded_at") and k + 1 == len(starts) and old.get("next_start") is None:
                part["uploaded_at"] = old["uploaded_at"]  # 경계가 그대로면 '수정본 반영' 표시 유지
                part["uploaded_filename"] = old.get("uploaded_filename", "")
            if old.get("page_edited"):
                part.update({"page_from": old.get("page_from"), "page_to": old.get("page_to"), "page_edited": True})
        part["next_start"] = starts[k + 1] if k + 1 < len(starts) else None
        parts.append(part)
    return parts


def set_split(project_id: int, starts: list[int]) -> dict:
    """파일 나누는 위치(제목 블록 번호 목록)를 저장한다."""
    book = load_book(project_id)
    if book is None:
        raise AudiobookError("오디오북 대본이 아직 없습니다.")
    n = len(book["blocks"])
    starts = sorted(set(starts) | {0})
    for s in starts:
        if not 0 <= s < n:
            raise AudiobookError("나누는 위치가 올바르지 않습니다.")
        if s != 0 and book["blocks"][s]["kind"] != HEADING:
            raise AudiobookError("파일은 제목에서만 나눌 수 있습니다.")
    keep = {p["start_block"]: p for p in book["parts"]}
    book["parts"] = _default_parts(book, starts, keep)
    _save(project_id, book)
    logger.info("오디오북 분할 저장: project=%s, 파일 %s개", project_id, len(starts))
    return book


def auto_split(project_id: int) -> dict:
    """자동 분할안으로 되돌린다. (쪽·포함 여부 입력값은 같은 위치면 유지)"""
    book = load_book(project_id)
    if book is None:
        raise AudiobookError("오디오북 대본이 아직 없습니다.")
    starts = _propose_from_book(book)
    keep = {p["start_block"]: p for p in book["parts"]}
    book["parts"] = _default_parts(book, starts, keep)
    _save(project_id, book)
    return book


def _propose_from_book(book: dict) -> list[int]:
    blocks = [audiobook_parser.Block(b["kind"], b["text"], b["source"], b["level"], b["toc_page"])
              for b in book["blocks"]]
    parsed = audiobook_parser.ParsedBook(book["title"], blocks, [], [], book["line_width"])
    return audiobook_script.propose_parts(parsed, _lines_objects(book))


def _parse_page(value: str | None, label: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    if not value.isdigit() or not 1 <= int(value) <= 9999:
        raise AudiobookError(f"{label}은 1~9999 사이의 숫자로 입력해 주세요.")
    return int(value)


def set_parts(project_id: int, values: list[dict]) -> dict:
    """파일별 쪽 범위·포함 여부 저장. values: [{"page_from": "11", "page_to": "57", "include": True}, …]"""
    book = load_book(project_id)
    if book is None:
        raise AudiobookError("오디오북 대본이 아직 없습니다.")
    if len(values) != len(book["parts"]):
        raise AudiobookError("파일 목록이 바뀌었습니다. 화면을 새로고침해 주세요.")
    for k, (part, v) in enumerate(zip(book["parts"], values)):
        page_from = _parse_page(v.get("page_from"), f"{k + 1}번 파일의 시작 쪽")
        page_to = _parse_page(v.get("page_to"), f"{k + 1}번 파일의 끝 쪽")
        if page_from is not None and page_to is not None and page_to < page_from:
            raise AudiobookError(f"{k + 1}번 파일: 끝 쪽이 시작 쪽보다 앞입니다.")
        if (page_from, page_to) != (part.get("page_from"), part.get("page_to")):
            part["page_edited"] = True
        part["page_from"], part["page_to"] = page_from, page_to
        part["include"] = bool(v.get("include"))
    _save(project_id, book)
    return book


# ---------------------------------------------------------------- 화면용 정보


def summary(book: dict | None) -> dict | None:
    if not book:
        return None
    lines = book["lines"]
    content = [ln for ln in lines if ln["kind"] != "blank"]
    return {
        "lines": len(lines),
        "sentences": sum(1 for ln in lines if ln["kind"] == "sentence"),
        "headings": sum(1 for ln in lines if ln["kind"] == "heading"),
        "review": sum(1 for ln in content if ln["flags"]),
        "edits": sum(len(ln["edits"]) for ln in content),
        "parts": len(book["parts"]),
        "parts_included": sum(1 for p in book["parts"] if p["include"]),
        "toc_matched": sum(1 for t in book["toc"] if t["block"] is not None),
        "toc_total": len(book["toc"]),
        "updated_at": book.get("updated_at", ""),
    }


def parts_view(book: dict, project: Project, day: date | None = None) -> list[dict]:
    lines = _lines_objects(book)
    starts = _starts(book)
    seq = 0
    out = []
    for k, part in enumerate(book["parts"]):
        part_lines = audiobook_script.part_lines(lines, starts, k)
        start_block = book["blocks"][part["start_block"]]
        end_block_idx = (starts[k + 1] - 1) if k + 1 < len(starts) else len(book["blocks"]) - 1
        last_heading = next((book["blocks"][b]["text"] for b in range(end_block_idx, part["start_block"] - 1, -1)
                             if book["blocks"][b]["kind"] == HEADING), start_block["text"])
        filename = None
        problems = []
        if part["include"]:
            seq += 1
            problems = _filename_problems(project, part)
            if not problems:
                filename = audiobook_xlsx.build_filename(project.title, part["page_from"], part["page_to"],
                                                         project.book_number, seq, project.narrator,
                                                         project.worker, day)
        out.append({
            "index": k, "seq": seq if part["include"] else None, "lines": len(part_lines),
            "sheets": len(audiobook_script.split_sheets(part_lines)),
            "chars": audiobook_xlsx.char_count([ln.to_dict() for ln in part_lines]), "start_title": start_block["text"], "last_heading": last_heading,
            "page_from": part["page_from"], "page_to": part["page_to"],
            "page_exact": part.get("page_exact") and not part.get("page_edited"),
            "page_edited": part.get("page_edited", False),
            "include": part["include"], "filename": filename, "problems": problems,
            "uploaded_at": part.get("uploaded_at", ""), "uploaded_filename": part.get("uploaded_filename", ""),
            "review": sum(1 for ln in part_lines if ln.flags),
        })
    return out


def _filename_problems(project: Project, part: dict) -> list[str]:
    problems = []
    if not project.book_number:
        problems.append("도서번호")
    if not project.narrator:
        problems.append("성우 이름")
    if part.get("page_from") is None or part.get("page_to") is None:
        problems.append("쪽 범위")
    return problems


def headings_view(book: dict) -> list[dict]:
    """나누는 위치 고르기용 제목 목록 (제목마다 그 제목부터 다음 제목 전까지의 행 수)."""
    lines = _lines_objects(book)
    ranges = audiobook_script.block_line_ranges(lines)
    heading_idx = [i for i, b in enumerate(book["blocks"]) if b["kind"] == HEADING]
    if 0 not in heading_idx:
        heading_idx.insert(0, 0)
    starts = set(_starts(book))
    out = []
    for k, i in enumerate(heading_idx):
        end = heading_idx[k + 1] - 1 if k + 1 < len(heading_idx) else len(book["blocks"]) - 1
        blocks = [b for b in range(i, end + 1) if b in ranges]
        count = (ranges[blocks[-1]][1] - ranges[blocks[0]][0] + 1) if blocks else 0
        b = book["blocks"][i]
        out.append({"block": i, "text": b["text"], "level": b["level"], "page": b.get("page"),
                    "page_exact": b.get("page_exact"), "lines": count + (1 if k else 0),  # 앞 빈 행 포함
                    "is_start": i in starts})
    return out


def review_lines(book: dict, limit: int = 500) -> list[dict]:
    """검토 표시가 있는 행 (파일 번호와 파일 안 라인 번호 포함)."""
    lines = _lines_objects(book)
    starts = _starts(book)
    out = []
    for k in range(len(starts)):
        for no, ln in enumerate(audiobook_script.part_lines(lines, starts, k), start=1):
            if ln.flags and len(out) < limit:
                out.append({"part": k + 1, "no": no, "text": ln.text,
                            "labels": sorted({FLAG_LABELS.get(f, f) for f in ln.flags}),
                            "notes": [n for n in ln.notes if n][:3]})
    return out


def flag_counts(book: dict) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for ln in book["lines"]:
        for f in set(ln["flags"]):
            counts[f] = counts.get(f, 0) + 1
    return sorted(((FLAG_LABELS.get(k, k), v) for k, v in counts.items()), key=lambda x: -x[1])


# ---------------------------------------------------------------- 내려받기


def part_xlsx(project: Project, book: dict, index: int, marks: bool = True) -> tuple[io.BytesIO, str]:
    views = parts_view(book, project)
    if not 0 <= index < len(views):
        raise AudiobookError("파일 번호가 올바르지 않습니다.")
    view = views[index]
    if not view["include"]:
        raise AudiobookError("제외한 파일입니다. '포함'에 체크한 뒤 저장해 주세요.")
    if view["problems"]:
        raise AudiobookError("파일명을 만들 수 없습니다. 먼저 입력해 주세요: " + ", ".join(view["problems"]))
    lines = audiobook_script.part_lines(_lines_objects(book), _starts(book), index)
    sheets = audiobook_script.split_sheets(lines)
    data = audiobook_xlsx.write_part([ln.to_dict() for ln in lines], project.narrator, marks=marks, sheets=sheets)
    logger.info("오디오북 XLSX: project=%s, %s (%s행, 시트 %s장)", project.id, view["filename"], len(lines), len(sheets))
    return data, view["filename"]


def all_parts_zip(project: Project, book: dict, marks: bool = True) -> tuple[io.BytesIO, str]:
    views = [v for v in parts_view(book, project) if v["include"]]
    if not views:
        raise AudiobookError("포함된 파일이 없습니다.")
    problems = sorted({p for v in views for p in v["problems"]})
    if problems:
        raise AudiobookError("파일명을 만들 수 없습니다. 먼저 입력해 주세요: " + ", ".join(problems))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for v in views:
            data, name = part_xlsx(project, book, v["index"], marks=marks)
            zf.writestr(name, data.getvalue())
    buf.seek(0)
    safe = audiobook_xlsx._UNSAFE.sub("_", project.title)
    return buf, f"book_{safe}_{project.book_number}_{date.today().strftime('%y%m%d')}.zip"
