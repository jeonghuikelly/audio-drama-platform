"""오디오북 대본 XLSX 쓰기 — 샘플 'book_…_(11~57)_07-1_홍길동_YYMMDD.xlsx' 와 같은 서식.

열: B 라인 · C 책내용 원본 · D 라인 · E 읽을 내용 · G:H J:K M:N P:Q S:T V:W 처리 전/후 · Y 변형규칙 · Z 정규표현식
템플릿(app/resources/audiobook_template.xlsx)은 샘플의 제목 행(1~3행)과 본문 서식 행(4~5행)만 남긴 것이다.

시트: 시트당 최대 900행 (나누는 위치는 audiobook_script.split_sheets). 라인 번호는 파일 안에서 이어진다.
시트가 2장 이상이면 시트 이름에 라인 범위를 붙이고 `홍길동성우님(1_812)`, 맨 앞에 '시트목록'을 넣는다.
"""
import io
import re
from copy import copy
from datetime import date

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.hyperlink import Hyperlink

from app import config
from app.services.audiobook_parser import FLAG_LABELS

TEMPLATE_PATH = config.BASE_DIR / "app" / "resources" / "audiobook_template.xlsx"
FIRST_ROW = 4
COL_NO, COL_TEXT, COL_NO2, COL_READ = 2, 3, 4, 5
EDIT_COLUMNS = [(7, 8), (10, 11), (13, 14), (16, 17), (19, 20), (22, 23)]  # (처리 전, 처리 후)
COL_RULE = 25  # Y 변형규칙
LAST_COL = 26  # Z
FILL_REVIEW = PatternFill("solid", fgColor="FFFF00")
INDEX_SHEET = "시트목록"
SHEET_NAME_MAX = 31  # 엑셀 시트 이름 최대 글자 수
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sheet_name(narrator: str, first: int | None = None, last: int | None = None) -> str:
    """'홍길동성우님', 라인 범위가 있으면 '홍길동성우님(1_812)'. 31자를 넘으면 이름 뒤쪽을 자른다."""
    name = _UNSAFE.sub("", f"{narrator}성우님" if narrator else "성우님").replace("[", "").replace("]", "")
    suffix = f"({first}_{last})" if first is not None and last is not None else ""
    return name[:SHEET_NAME_MAX - len(suffix)] + suffix


def char_count(lines: list[dict]) -> int:
    """읽을 내용(E열)의 공백을 뺀 글자 수."""
    return sum(len(re.sub(r"\s", "", ln.get("read") or "")) for ln in lines if ln.get("kind") != "blank")


def build_filename(title: str, page_from: int | None, page_to: int | None, book_number: str, seq: int,
                   worker: str, day: date | None = None) -> str:
    """book_{작품명}_({시작쪽}~{끝쪽})_{도서번호}-{순번}_{YYMMDD}{작업자명}.xlsx (성우 이름은 넣지 않음, 시트 이름에만)

    쪽 범위는 선택: 시작·끝 쪽이 둘 다 있을 때만 넣고, 하나라도 비면 `({시작쪽}~{끝쪽})_` 부분을 뺀다.
    """
    day = day or date.today()
    safe_title = _UNSAFE.sub("_", title).strip() or "작품"
    pages = f"({page_from}~{page_to})_" if page_from is not None and page_to is not None else ""
    name = (f"book_{safe_title}_{pages}{book_number}-{seq}_"
            f"{day.strftime('%y%m%d')}{worker}.xlsx")
    return _UNSAFE.sub("_", name)


def write_part(lines: list[dict], narrator: str, marks: bool = True,
               sheets: list[tuple[int, int]] | None = None) -> io.BytesIO:
    """대본 행(dict 목록)을 XLSX 로 만든다. marks=True 면 검토 표시 행을 노란색 + 메모로 표시.

    sheets: 시트마다 (시작 위치, 끝 위치 + 1). 없으면 시트 하나.
    """
    sheets = sheets or [(0, len(lines))]
    wb = openpyxl.load_workbook(TEMPLATE_PATH)
    template = wb.worksheets[0]
    targets = [template] + [_copy_sheet(wb, template) for _ in sheets[1:]]
    for ws, (start, end) in zip(targets, sheets):
        if len(sheets) == 1:
            ws.title = sheet_name(narrator)
        else:
            ws.title = sheet_name(narrator, start + 1, end)
        _fill_sheet(ws, lines[start:end], start + 1, marks)
    if len(sheets) > 1:
        _write_index(wb, targets, [lines[a:b] for a, b in sheets], sheets)
    for ws in wb.worksheets:  # 여러 시트가 함께 선택된 채 열리지 않게
        ws.sheet_view.tabSelected = ws is wb.worksheets[0]
    wb.active = 0

    wb.properties.creator = config.APP_NAME
    wb.properties.lastModifiedBy = None
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _copy_sheet(wb, template):
    """본문 시트 양식 복사 (값·서식·병합·열 너비 + 틀 고정·인쇄 설정)."""
    ws = wb.copy_worksheet(template)
    ws.freeze_panes = template.freeze_panes
    ws.sheet_view.zoomScale = template.sheet_view.zoomScale
    ws.sheet_properties.pageSetUpPr = copy(template.sheet_properties.pageSetUpPr)
    return ws


def _fill_sheet(ws, lines: list[dict], first_no: int, marks: bool) -> None:
    proto_first = {c: copy(ws.cell(FIRST_ROW, c)._style) for c in range(1, LAST_COL + 1)}
    proto_body = {c: copy(ws.cell(FIRST_ROW + 1, c)._style) for c in range(1, LAST_COL + 1)}
    if ws.max_row > FIRST_ROW:
        ws.delete_rows(FIRST_ROW + 1, ws.max_row - FIRST_ROW)

    for i, line in enumerate(lines):
        r = FIRST_ROW + i
        styles = proto_first if i == 0 else proto_body
        for c in range(1, LAST_COL + 1):
            ws.cell(r, c)._style = copy(styles[c])
        no = first_no + i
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


def _write_index(wb, targets, parts: list[list[dict]], sheets: list[tuple[int, int]]) -> None:
    """맨 앞 '시트목록': 시트마다 이름(바로가기)·라인 범위·행 수·글자 수."""
    ws = wb.create_sheet(INDEX_SHEET, 0)
    head = Font(bold=True)
    for c, title in enumerate(["시트 (누르면 이동)", "시작 라인", "끝 라인", "행 수", "글자 수 (읽을 내용, 공백 제외)"], 1):
        ws.cell(1, c, title).font = head
    for k, (target, part, (start, end)) in enumerate(zip(targets, parts, sheets), 2):
        link = ws.cell(k, 1, target.title)
        link.hyperlink = Hyperlink(ref=link.coordinate, location=f"'{target.title}'!A1")  # 같은 파일 안 이동
        link.style = "Hyperlink"
        ws.cell(k, 2, start + 1)
        ws.cell(k, 3, end)
        ws.cell(k, 4, end - start)
        ws.cell(k, 5, char_count(part))
    total = len(sheets) + 2
    ws.cell(total, 1, "합계").font = head
    ws.cell(total, 4, sheets[-1][1] - sheets[0][0]).font = head
    ws.cell(total, 5, sum(char_count(p) for p in parts)).font = head
    for col, width in zip("ABCDE", (34, 10, 10, 10, 26)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=1, max_row=total):
        for cell in row:
            if cell.column > 1:
                cell.alignment = Alignment(horizontal="right")
