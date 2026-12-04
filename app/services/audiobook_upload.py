"""오디오북 수정본 XLSX 업로드: 파일 하나를 읽기 → 미리보기(변경 요약) → 그 파일 구간만 교체.

- 시트가 여러 장이면 본문 시트(C2 '책내용 원본')를 순서대로 이어 읽는다. '시트목록'은 건너뛴다.
  시트 사이는 문단 경계로 본다.

- 읽는 열: C 원본, E 읽을 내용, G:H … V:W 처리 전/후, Y 변형규칙. B·D 라인 번호는 다시 매기므로 무시.
- 빈 행(C·E 모두 비어 있음)은 문단 구분.
- 행 추가·삭제 허용: 이전 행과 글자를 비교해 짝을 맞추고, 제목 행은 제목으로 유지한다.
- 검토 표시: 내용을 고친 행, 또는 노란 칠을 지운 행은 '확인 완료'로 보고 표시를 지운다.
  표시가 없던 행에 사람이 노란 칠을 하면 '사람이 표시한 확인 필요'로 남긴다.
"""
import difflib
import io
import json
import logging
import re
from datetime import datetime

import openpyxl

from app import config
from app.services import audiobook_script, audiobook_service, audiobook_xlsx, project_files
from app.services.audiobook_script import KIND_BLANK, KIND_HEADING, KIND_SENTENCE, BookLine
from app.services.audiobook_service import AudiobookError

logger = logging.getLogger(__name__)

MAX_ROWS = 20000  # 파일 하나(모든 시트)의 행 수 상한 — 장 하나가 길 수 있음
MAX_CELL_CHARS = 3000
MAX_EXAMPLES = 80
FLAG_USER = "marked_by_user"
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


_pending_path = project_files.audiobook_pending_upload


def _cell_text(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_CELL_CHARS:
        raise AudiobookError(f"한 칸의 글자 수가 너무 많습니다 ({MAX_CELL_CHARS}자 초과).")
    return text


def _is_yellow(cell) -> bool:
    fill = cell.fill
    if fill is None or fill.fill_type != "solid":
        return False
    rgb = getattr(fill.fgColor, "rgb", None)
    return isinstance(rgb, str) and rgb.upper().endswith("FFFF00")


def read_rows(data: bytes) -> list[dict]:
    """업로드 XLSX → 행 목록 [{kind, text, read, edits, rule, yellow}] (앞뒤 빈 행 제외)."""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception as exc:
        raise AudiobookError("XLSX 파일을 열 수 없습니다. 엑셀에서 .xlsx 형식으로 저장했는지 확인해 주세요.") from exc
    body = [ws for ws in wb.worksheets
            if _cell_text(ws.cell(2, audiobook_xlsx.COL_TEXT).value).startswith("책내용 원본")]
    if not body:
        raise AudiobookError("오디오북 대본 양식이 아닙니다. (C2 칸에 '책내용 원본' 제목이 있어야 합니다)"
                             " 이 화면에서 내려받은 파일을 수정해서 올려 주세요.")
    if sum(ws.max_row - audiobook_xlsx.FIRST_ROW + 1 for ws in body) > MAX_ROWS:
        raise AudiobookError(f"행이 너무 많습니다. 파일 하나는 {MAX_ROWS}행 이하여야 합니다.")
    rows: list[dict] = []
    for ws in body:
        rows.append(_blank_row())  # 시트 사이 = 문단 경계 (겹친 빈 행은 아래에서 하나로)
        rows.extend(_sheet_rows(ws))
    while rows and rows[-1]["kind"] == KIND_BLANK:
        rows.pop()
    while rows and rows[0]["kind"] == KIND_BLANK:
        rows.pop(0)
    if not rows:
        raise AudiobookError("업로드한 파일에 내용이 없습니다.")
    # 빈 행이 여러 개 이어지면 하나로 (문단 구분은 빈 행 1개)
    out = []
    for row in rows:
        if row["kind"] == KIND_BLANK and out and out[-1]["kind"] == KIND_BLANK:
            continue
        out.append(row)
    return out


def _blank_row() -> dict:
    return {"kind": KIND_BLANK, "text": "", "read": "", "edits": [], "rule": "", "yellow": False}


def _sheet_rows(ws) -> list[dict]:
    rows: list[dict] = []
    for r in range(audiobook_xlsx.FIRST_ROW, ws.max_row + 1):
        text = _cell_text(ws.cell(r, audiobook_xlsx.COL_TEXT).value)
        read = _cell_text(ws.cell(r, audiobook_xlsx.COL_READ).value)
        edits = []
        for before_col, after_col in audiobook_xlsx.EDIT_COLUMNS:
            before = _cell_text(ws.cell(r, before_col).value)
            after = _cell_text(ws.cell(r, after_col).value)
            if before or after:
                edits.append([before, after])
        rule = _cell_text(ws.cell(r, audiobook_xlsx.COL_RULE).value)
        if not text and not read:
            rows.append(_blank_row())
            continue
        rows.append({"kind": KIND_SENTENCE, "text": text, "read": read, "edits": edits, "rule": rule,
                     "yellow": _is_yellow(ws.cell(r, audiobook_xlsx.COL_TEXT))})
    return rows


def _norm(s: str) -> str:
    return re.sub(r"\s", "", s)


def _rule_edits(old: BookLine) -> tuple[list, str]:
    """BookLine 의 처리 전/후 중 6쌍까지와 Y열 나머지 문자열 (비교용)."""
    pairs = [list(e) for e in old.edits[:len(audiobook_xlsx.EDIT_COLUMNS)]]
    extra = "; ".join(f"{b} → {a or '(삭제)'}" for b, a in old.edits[len(audiobook_xlsx.EDIT_COLUMNS):])
    return pairs, extra


def merge_rows(old_lines: list[BookLine], rows: list[dict], start_block: int) -> tuple[list[BookLine], dict]:
    """이전 행과 업로드 행의 짝을 맞춰 새 BookLine 목록과 변경 통계를 만든다."""
    sm = difflib.SequenceMatcher(a=[_norm(l.text) for l in old_lines], b=[_norm(r["text"]) for r in rows],
                                 autojunk=False)
    pairs: list[tuple[BookLine | None, dict | None]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            pairs.extend(zip(old_lines[i1:i2], rows[j1:j2]))
        elif tag == "replace":
            olds, news = old_lines[i1:i2], rows[j1:j2]
            for k in range(max(len(olds), len(news))):
                pairs.append((olds[k] if k < len(olds) else None, news[k] if k < len(news) else None))
        elif tag == "delete":
            pairs.extend((o, None) for o in old_lines[i1:i2])
        else:
            pairs.extend((None, r) for r in rows[j1:j2])

    stats = {"changed": 0, "added": 0, "removed": 0, "read_changed": 0, "resolved": 0, "user_marked": 0,
             "headings_changed": [], "headings_removed": []}
    examples: list[dict] = []
    new_lines: list[BookLine] = []
    current_block = start_block
    for old, row in pairs:
        if row is None:  # 삭제된 행
            if old.kind != KIND_BLANK:
                stats["removed"] += 1
                if old.kind == KIND_HEADING:
                    stats["headings_removed"].append(old.text)
                if len(examples) < MAX_EXAMPLES:
                    examples.append({"no": None, "old": old.text, "new": None, "old_read": old.read, "new_read": None})
            continue
        if row["kind"] == KIND_BLANK:
            new_lines.append(BookLine(KIND_BLANK, block=current_block))
            continue
        edits = row["edits"]
        if row["rule"]:  # Y열(6쌍을 넘는 나머지)은 '처리 전 → 처리 후; …' 형식이면 다시 쌍으로
            for chunk in row["rule"].split(";"):
                if "→" in chunk:
                    before, after = (x.strip() for x in chunk.split("→", 1))
                    edits = edits + [[before, "" if after == "(삭제)" else after]]
        no = len(new_lines) + 1
        if old is None or old.kind == KIND_BLANK:  # 추가된 행
            line = BookLine(KIND_SENTENCE, row["text"], row["read"], edits, block=current_block)
            if row["yellow"]:
                line.flags, line.notes = [FLAG_USER], []
                stats["user_marked"] += 1
            stats["added"] += 1
            if len(examples) < MAX_EXAMPLES:
                examples.append({"no": no, "old": None, "new": row["text"], "old_read": None, "new_read": row["read"]})
            new_lines.append(line)
            continue
        current_block = old.block
        changed = row["text"] != old.text or row["read"] != old.read or edits != old.edits
        line = BookLine(old.kind, row["text"], row["read"], edits, list(old.flags), list(old.notes),
                        old.block, old.level)
        if changed:
            stats["changed"] += 1
            if row["read"] != old.read:
                stats["read_changed"] += 1
            if old.kind == KIND_HEADING and row["text"] != old.text:
                stats["headings_changed"].append(f"{old.text} → {row['text']}")
            if len(examples) < MAX_EXAMPLES:
                examples.append({"no": no, "old": old.text, "new": row["text"],
                                 "old_read": old.read, "new_read": row["read"]})
        if line.flags and (changed or not row["yellow"]):
            line.flags, line.notes = [], []  # 고쳤거나 노란 칠을 지움 → 확인 완료
            stats["resolved"] += 1
        elif not line.flags and row["yellow"]:
            line.flags = [FLAG_USER]
            stats["user_marked"] += 1
        new_lines.append(line)

    # 파일 첫 행은 반드시 파일 시작 블록에 속해야 분할 위치가 유지된다
    first_content = next((l for l in new_lines if l.kind != KIND_BLANK), None)
    if first_content is not None and not any(l.block == start_block for l in new_lines if l.kind != KIND_BLANK):
        first_content.block = start_block
    stats["remaining_flags"] = sum(1 for l in new_lines if l.flags)
    stats["lines"] = len(new_lines)
    stats["examples"] = examples
    return new_lines, stats


def read_upload(project, index: int, filename: str | None, data: bytes) -> dict:
    """업로드 파일을 읽고 미리보기 정보를 만든다. (아직 적용하지 않음 → pending_upload.json)"""
    name = _UNSAFE.sub("_", (filename or "").replace("\\", "/").split("/")[-1]).strip()
    if not name:
        raise AudiobookError("파일을 선택해 주세요.")
    if not name.lower().endswith(".xlsx"):
        raise AudiobookError("XLSX 파일(.xlsx)만 올릴 수 있습니다.")
    if len(data) > config.MAX_UPLOAD_SIZE_BYTES:
        raise AudiobookError(f"파일 크기는 {config.MAX_UPLOAD_SIZE_MB}MB 이하여야 합니다.")
    if not data:
        raise AudiobookError("빈 파일입니다.")
    book = audiobook_service.load_book(project.id)
    if book is None:
        raise AudiobookError("오디오북 대본이 아직 없습니다.")
    views = audiobook_service.parts_view(book, project)
    if not 0 <= index < len(views):
        raise AudiobookError("파일 번호가 올바르지 않습니다.")
    rows = read_rows(data)
    starts = [p["start_block"] for p in book["parts"]]
    all_lines = [BookLine(**ln) for ln in book["lines"]]
    old_lines = audiobook_script.part_lines(all_lines, starts, index)
    new_lines, stats = merge_rows(old_lines, rows, starts[index])

    warnings = []
    view = views[index]
    m = re.search(r"_([0-9A-Za-z\-]+)-(\d+)_", name)
    if m and view["seq"] is not None and (m.group(1) != project.book_number or int(m.group(2)) != view["seq"]):
        warnings.append(f"파일명의 번호({m.group(1)}-{m.group(2)})가 고른 파일({project.book_number}-{view['seq']})과 다릅니다."
                        " 맞는 파일인지 확인해 주세요.")
    if stats["headings_removed"]:
        warnings.append("제목 행이 없어졌습니다: " + ", ".join(stats["headings_removed"][:5]))
    if stats["headings_changed"]:
        warnings.append("제목이 바뀌었습니다: " + ", ".join(stats["headings_changed"][:5]))
    if stats["removed"] > max(20, len(old_lines) // 5):
        warnings.append(f"삭제된 행이 많습니다({stats['removed']}행). 다른 파일을 올린 것이 아닌지 확인해 주세요.")

    pending = {
        "index": index, "start_block": starts[index], "base_revision": book.get("revision", 0),
        "filename": name, "created_at": datetime.now().isoformat(timespec="seconds"),
        "lines": [l.to_dict() for l in new_lines],
    }
    path = _pending_path(project.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    logger.info("오디오북 수정본 업로드(미리보기): project=%s, 파일 %s, %s, 수정 %s·추가 %s·삭제 %s",
                project.id, index + 1, name, stats["changed"], stats["added"], stats["removed"])
    has_changes = bool(stats["changed"] or stats["added"] or stats["removed"] or stats["resolved"]
                       or stats["user_marked"])
    return {"index": index, "seq": view["seq"], "filename": name, "part_title": view["start_title"],
            "old_lines": len(old_lines), "warnings": warnings, "has_changes": has_changes, **stats}


def apply_pending(project_id: int) -> dict:
    path = _pending_path(project_id)
    if not path.exists():
        raise AudiobookError("적용할 업로드가 없습니다. 파일을 다시 올려 주세요.")
    pending = json.loads(path.read_text(encoding="utf-8"))
    book = audiobook_service.load_book(project_id)
    if book is None:
        raise AudiobookError("오디오북 대본이 아직 없습니다.")
    if book.get("revision", 0) != pending.get("base_revision"):
        path.unlink(missing_ok=True)
        raise AudiobookError("미리보기 이후 대본이 바뀌었습니다. 파일을 다시 올려 주세요.")
    index = pending["index"]
    starts = [p["start_block"] for p in book["parts"]]
    if index >= len(starts) or starts[index] != pending["start_block"]:
        path.unlink(missing_ok=True)
        raise AudiobookError("파일 나누는 위치가 바뀌었습니다. 파일을 다시 올려 주세요.")

    all_lines = [BookLine(**ln) for ln in book["lines"]]
    first, last = part_slice(all_lines, starts, index)
    new_lines = [BookLine(**ln) for ln in pending["lines"]]
    merged = all_lines[:first] + new_lines + all_lines[last + 1:]
    # 제목 글자가 바뀌었으면 제목 목록(나누는 위치 화면)에도 반영
    for ln in new_lines:
        if ln.kind == KIND_HEADING and 0 <= ln.block < len(book["blocks"]):
            book["blocks"][ln.block]["text"] = ln.text
    audiobook_service._backup(project_id, "upload")
    book["lines"] = [ln.to_dict() for ln in merged]
    part = book["parts"][index]
    part["uploaded_at"] = datetime.now().isoformat(timespec="seconds")
    part["uploaded_filename"] = pending["filename"]
    audiobook_service._save(project_id, book)
    path.unlink(missing_ok=True)
    logger.info("오디오북 수정본 적용: project=%s, 파일 %s, %s행", project_id, index + 1, len(new_lines))
    return book


def discard_pending(project_id: int) -> None:
    _pending_path(project_id).unlink(missing_ok=True)


def part_slice(lines: list[BookLine], starts: list[int], index: int) -> tuple[int, int]:
    """파일 index 의 행이 전체 행 목록에서 차지하는 위치 (첫 행, 마지막 행)."""
    ranges = audiobook_script.block_line_ranges(lines)
    last_block = max(ranges) if ranges else 0
    s = starts[index]
    end_block = starts[index + 1] - 1 if index + 1 < len(starts) else last_block
    blocks = [b for b in range(s, end_block + 1) if b in ranges]
    if not blocks:
        raise AudiobookError("이 파일에 해당하는 행을 찾지 못했습니다.")
    first = min(ranges[b][0] for b in blocks)
    last = max(ranges[b][1] for b in blocks)
    return first, last
