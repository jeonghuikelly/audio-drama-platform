"""오디오북 대본 XLSX 쓰기 — 샘플 'book_…_(11~57)_07-1_홍길동_YYMMDD.xlsx' 와 같은 서식.

열: B 라인 · C 책내용 원본 · D 라인 · E 읽을 내용 · G:H J:K M:N P:Q S:T V:W 처리 전/후 · Y 변형규칙 · Z 정규표현식
템플릿(app/resources/audiobook_template.xlsx)은 샘플의 제목 행(1~3행)과 본문 서식 행(4~5행)만 남긴 것이다.
"""
import io
import re
from copy import copy
from datetime import date

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Border, PatternFill, Side

from app import config
from app.services.audiobook_parser import FLAG_LABELS

TEMPLATE_PATH = config.BASE_DIR / "app" / "resources" / "audiobook_template.xlsx"
FIRST_ROW = 4
COL_NO, COL_TEXT, COL_NO2, COL_READ = 2, 3, 4, 5
EDIT_COLUMNS = [(7, 8), (10, 11), (13, 14), (16, 17), (19, 20), (22, 23)]  # (처리 전, 처리 후)
COL_RULE = 25  # Y 변형규칙
LAST_COL = 26  # Z
FILL_REVIEW = PatternFill("solid", fgColor="FFFF00")
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sheet_name(narrator: str) -> str:
    name = _UNSAFE.sub("", f"{narrator}성우님" if narrator else "성우님").replace("[", "").replace("]", "")
    return name[:31]


def build_filename(title: str, page_from: int, page_to: int, book_number: str, seq: int,
                   narrator: str, worker: str, day: date | None = None) -> str:
    """book_{작품명}_({시작쪽}~{끝쪽})_{도서번호}-{순번}_{성우}_{YYMMDD}{작업자명}.xlsx"""
    day = day or date.today()
    safe_title = _UNSAFE.sub("_", title).strip() or "작품"
    name = (f"book_{safe_title}_({page_from}~{page_to})_{book_number}-{seq}_{narrator}_"
            f"{day.strftime('%y%m%d')}{worker}.xlsx")
    return _UNSAFE.sub("_", name)


def write_part(lines: list[dict], narrator: str, marks: bool = True) -> io.BytesIO:
    """대본 행(dict 목록)을 XLSX 로 만든다. marks=True 면 검토 표시 행을 노란색 + 메모로 표시."""
    wb = openpyxl.load_workbook(TEMPLATE_PATH)
    ws = wb.worksheets[0]
    ws.title = sheet_name(narrator)
    proto_first = {c: copy(ws.cell(FIRST_ROW, c)._style) for c in range(1, LAST_COL + 1)}
    proto_body = {c: copy(ws.cell(FIRST_ROW + 1, c)._style) for c in range(1, LAST_COL + 1)}
    if ws.max_row > FIRST_ROW:
        ws.delete_rows(FIRST_ROW + 1, ws.max_row - FIRST_ROW)

    for i, line in enumerate(lines):
        r = FIRST_ROW + i
        styles = proto_first if i == 0 else proto_body
        for c in range(1, LAST_COL + 1):
            ws.cell(r, c)._style = copy(styles[c])
        no = i + 1
        ws.cell(r, COL_NO, no)
        ws.cell(r, COL_NO2, no)
        if line.get("kind") != "blank":
            ws.cell(r, COL_TEXT, line.get("text", ""))
            ws.cell(r, COL_READ, line.get("read", ""))
        edits = line.get("edits") or []
        for (before_col, after_col), (before, after) in zip(EDIT_COLUMNS, edits):
            ws.cell(r, before_col, before)
            if after:
                ws.cell(r, after_col, after)
        if len(edits) > len(EDIT_COLUMNS):  # 6쌍을 넘는 나머지는 Y열에 이어 적는다
            extra = "; ".join(f"{b} → {a or '(삭제)'}" for b, a in edits[len(EDIT_COLUMNS):])
            ws.cell(r, COL_RULE, extra)
        if marks and line.get("flags"):
            ws.cell(r, COL_TEXT).fill = copy(FILL_REVIEW)
            labels = sorted({FLAG_LABELS.get(f, f) for f in line["flags"]})
            notes = [n for n in line.get("notes", []) if n][:5]
            text = "검토: " + " / ".join(labels) + ("\n" + "\n".join(notes) if notes else "")
            ws.cell(r, COL_TEXT).comment = Comment(text, "AI Audio Drama Studio", width=320, height=120)

    if lines:  # 마지막 행 아래 굵은 테두리 (샘플과 같게)
        last = FIRST_ROW + len(lines) - 1
        for c in (COL_NO, COL_TEXT, COL_NO2, COL_READ):
            cell = ws.cell(last, c)
            b = cell.border
            cell.border = Border(left=b.left, right=b.right, top=b.top, bottom=Side(style="medium"))

    wb.properties.creator = config.APP_NAME
    wb.properties.lastModifiedBy = None
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
