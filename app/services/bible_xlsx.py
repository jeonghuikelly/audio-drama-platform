"""인물표·장소표·줄거리/관계도 XLSX 생성.

템플릿(app/resources/character_place_template.xlsx)을 열어 테마·시트·열 너비를 유지한 채 채운다.
  - 인물표: 설정 메모(B3) → 머리글(5행) → 분류별 인물(분류 셀 세로 병합) → 외전 인물
  - 장소표: 지역 제목 → 구역 머리글 → "장소명 / 원문 묘사(회색)" 반복 → 외전 장소
  - 줄거리 및 관계도: 새 시트 (전체 줄거리, 화별 줄거리, 관계표)
"""
import logging
from collections import OrderedDict
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Border, Color, Font, PatternFill, Side
from openpyxl.worksheet.worksheet import Worksheet

from app import config
from app.models.bible import MAIN_SECTION, Bible, CharacterEntry, PlaceEntry

logger = logging.getLogger(__name__)

TEMPLATE = config.BASE_DIR / "app" / "resources" / "character_place_template.xlsx"
THIN, MED = Side(style="thin"), Side(style="medium")
GRAY = PatternFill(fill_type="solid", fgColor=Color(theme=0, tint=-0.0499893185216834), bgColor=Color(indexed=64))
WRAP_C = Alignment(horizontal="center", vertical="center", wrap_text=True)
WRAP_L = Alignment(horizontal="left", vertical="center", wrap_text=True)
WRAP_TL = Alignment(horizontal="left", vertical="top", wrap_text=True)
MAX_AREAS_PER_BLOCK = 6


def _font(size: float = 11, bold: bool = False) -> Font:
    return Font(name="맑은 고딕", size=size, bold=bold)


def _clear(ws: Worksheet, from_row: int = 1) -> None:
    for rng in list(ws.merged_cells.ranges):
        if rng.min_row >= from_row:
            ws.unmerge_cells(str(rng))
    if ws.max_row >= from_row:
        ws.delete_rows(from_row, ws.max_row - from_row + 1)
    for r in list(ws.row_dimensions):
        if r >= from_row:
            del ws.row_dimensions[r]


def _box(ws: Worksheet, r1: int, c1: int, r2: int, c2: int) -> None:
    """범위 바깥쪽 테두리를 굵게 (안쪽은 가늘게)."""
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            ws.cell(r, c).border = Border(
                top=MED if r == r1 else THIN, bottom=MED if r == r2 else THIN,
                left=MED if c == c1 else THIN, right=MED if c == c2 else THIN,
            )


def _put(ws, r, c, value, font=None, align=WRAP_L, fill=None):
    cell = ws.cell(r, c, value if value not in ("", None) else None)
    cell.font = font or _font()
    cell.alignment = align
    if fill is not None:
        cell.fill = fill
    return cell


# ------------------------------------------------------------------ 인물표

CHAR_HEADER = ["분류", "이름", "설명", "해설 직접 묘사 & 성격이 드러나는 행동", "타 캐릭터가 묘사하는", "외모", "비고"]


def _other_quotes_text(c: CharacterEntry) -> str:
    return "\n\n".join(f"{q.speaker}\n{q.text}" if q.speaker else q.text for q in c.other_quotes)


def _write_characters(ws: Worksheet, bible: Bible) -> None:
    _clear(ws)
    for col, width in zip("BCDEFGH", (13.1, 15, 40.6, 60.6, 40, 30.5, 25)):
        ws.column_dimensions[col].width = width

    if bible.note:
        ws.merge_cells("B3:H3")
        _put(ws, 3, 2, bible.note, align=WRAP_TL)
        ws.row_dimensions[3].height = max(45, min(300, 15 * (bible.note.count("\n") + 2 + len(bible.note) // 120)))

    main = [c for c in bible.characters if c.section == MAIN_SECTION]
    extra = [c for c in bible.characters if c.section != MAIN_SECTION]

    r = 5
    for i, h in enumerate(CHAR_HEADER):
        _put(ws, r, 2 + i, h, font=_font(14, True), align=WRAP_C)
    _box(ws, r, 2, r, 8)
    r += 1
    start = r
    groups: "OrderedDict[str, list[CharacterEntry]]" = OrderedDict()
    for c in main:
        groups.setdefault(c.group or "기타", []).append(c)
    for group, members in groups.items():
        g_start = r
        for c in members:
            _put(ws, r, 3, c.name, align=WRAP_C)
            _put(ws, r, 4, c.description)
            _put(ws, r, 5, "\n\n".join(c.narration_quotes))
            _put(ws, r, 6, _other_quotes_text(c))
            _put(ws, r, 7, "\n\n".join(c.appearance))
            _put(ws, r, 8, c.remarks)
            r += 1
        _put(ws, g_start, 2, group, font=_font(12, True), align=WRAP_C)
        if r - 1 > g_start:
            ws.merge_cells(start_row=g_start, start_column=2, end_row=r - 1, end_column=2)
    if r > start:
        _box(ws, start, 2, r - 1, 8)
    else:
        r += 1

    if extra:
        r += 2
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
        _put(ws, r, 2, "외전 인물", font=_font(18, True), align=WRAP_C)
        _box(ws, r, 2, r, 4)
        ws.row_dimensions[r].height = 27
        r += 1
        for i, h in enumerate(CHAR_HEADER[:3]):
            _put(ws, r, 2 + i, h, font=_font(14, True), align=WRAP_C)
        _box(ws, r, 2, r, 4)
        r += 1
        start = r
        sections: "OrderedDict[str, list[CharacterEntry]]" = OrderedDict()
        for c in extra:
            sections.setdefault(c.section, []).append(c)
        for section, members in sections.items():
            s_start = r
            for c in members:
                _put(ws, r, 3, c.name, align=WRAP_C)
                _put(ws, r, 4, c.description)
                r += 1
            _put(ws, s_start, 2, section, font=_font(12, True), align=WRAP_C)
            if r - 1 > s_start:
                ws.merge_cells(start_row=s_start, start_column=2, end_row=r - 1, end_column=2)
        _box(ws, start, 2, r - 1, 4)


# ------------------------------------------------------------------ 장소표


def _place_grid(ws: Worksheet, r: int, title: str, columns: list[tuple[str, list[PlaceEntry]]]) -> int:
    """제목 + 열별(구역별) 장소 목록을 그린다. 다음 시작 행을 돌려준다."""
    n = len(columns)
    c1, c2 = 2, 1 + n
    if n > 1:
        ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
    _put(ws, r, c1, title, font=_font(14, True), align=WRAP_C)
    _box(ws, r, c1, r, c2)
    ws.row_dimensions[r].height = 21
    r += 1
    for i, (header, _) in enumerate(columns):
        _put(ws, r, c1 + i, header, font=_font(12, True), align=WRAP_C)
    _box(ws, r, c1, r, c2)
    r += 1
    body_start = r
    depth = max(len(places) for _, places in columns)
    for k in range(depth):
        for i, (_, places) in enumerate(columns):
            p = places[k] if k < len(places) else None
            _put(ws, r, c1 + i, p.name if p else None, align=WRAP_C)
            desc = "\n\n".join(p.description_quotes) if p else None
            _put(ws, r + 1, c1 + i, desc, font=_font(9), align=WRAP_L, fill=GRAY)
        r += 2
    if depth:
        _box(ws, body_start, c1, r - 1, c2)
    return r + 2


def _write_places(ws: Worksheet, bible: Bible) -> None:
    _clear(ws)
    for col in "BCDEFG":
        ws.column_dimensions[col].width = 26
    main = [p for p in bible.places if p.section == MAIN_SECTION]
    extra = [p for p in bible.places if p.section != MAIN_SECTION]

    regions: "OrderedDict[str, OrderedDict[str, list[PlaceEntry]]]" = OrderedDict()
    for p in main:
        regions.setdefault(p.region or "기타", OrderedDict()).setdefault(p.area or "그 외", []).append(p)
    r = 3
    for region, areas in regions.items():
        items = list(areas.items())
        for b in range(0, len(items), MAX_AREAS_PER_BLOCK):
            title = region if b == 0 else f"{region} (계속)"
            r = _place_grid(ws, r, title, items[b:b + MAX_AREAS_PER_BLOCK])
    if extra:
        sections: "OrderedDict[str, list[PlaceEntry]]" = OrderedDict()
        for p in extra:
            sections.setdefault(p.section, []).append(p)
        items = list(sections.items())
        for b in range(0, len(items), MAX_AREAS_PER_BLOCK):
            r = _place_grid(ws, r, "외전 장소", items[b:b + MAX_AREAS_PER_BLOCK])


# ------------------------------------------------------------------ 줄거리 및 관계도


def _write_plot(ws: Worksheet, bible: Bible) -> None:
    for col, width in zip("BCDE", (20, 20, 70, 30)):
        ws.column_dimensions[col].width = width
    r = 2
    _put(ws, r, 2, "전체 줄거리", font=_font(14, True))
    r += 1
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=5)
    _put(ws, r, 2, bible.overall_plot, align=WRAP_TL)
    _box(ws, r, 2, r, 5)
    ws.row_dimensions[r].height = max(60, min(400, 16 * (2 + len(bible.overall_plot) // 90)))
    r += 3

    _put(ws, r, 2, "화별 줄거리", font=_font(14, True))
    r += 1
    _put(ws, r, 2, "화", font=_font(12, True), align=WRAP_C)
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=5)
    _put(ws, r, 3, "줄거리", font=_font(12, True), align=WRAP_C)
    _box(ws, r, 2, r, 5)
    r += 1
    start = r
    for e in bible.episodes:
        _put(ws, r, 2, e.title, align=WRAP_C)
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=5)
        _put(ws, r, 3, e.summary, align=WRAP_L)
        ws.row_dimensions[r].height = max(30, min(300, 16 * (1 + len(e.summary) // 80)))
        r += 1
    if r > start:
        _box(ws, start, 2, r - 1, 5)
    r += 2

    _put(ws, r, 2, "인물 관계도", font=_font(14, True))
    r += 1
    for i, h in enumerate(["인물 A", "인물 B", "관계", "드러난 화"]):
        _put(ws, r, 2 + i, h, font=_font(12, True), align=WRAP_C)
    _box(ws, r, 2, r, 5)
    r += 1
    start = r
    for rel in bible.relations:
        _put(ws, r, 2, rel.a, align=WRAP_C)
        _put(ws, r, 3, rel.b, align=WRAP_C)
        _put(ws, r, 4, rel.relation)
        _put(ws, r, 5, ", ".join(rel.episodes))
        r += 1
    if r > start:
        _box(ws, start, 2, r - 1, 5)


def write_bible(bible: Bible) -> BytesIO:
    wb = load_workbook(TEMPLATE)
    _write_characters(wb["인물표"], bible)
    _write_places(wb["장소표"], bible)
    name = "줄거리 및 관계도"
    if name in wb.sheetnames:
        del wb[name]
    _write_plot(wb.create_sheet(name), bible)
    out = BytesIO()
    wb.save(out)
    out.seek(0)
    logger.info("인물표·장소표 XLSX 생성: 인물 %d, 장소 %d, 관계 %d",
                len(bible.characters), len(bible.places), len(bible.relations))
    return out
