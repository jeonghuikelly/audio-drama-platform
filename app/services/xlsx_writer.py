"""대본 XLSX 생성기.

템플릿(app/resources/script_template.xlsx)을 열어서 채운다.
→ 템플릿의 테마(Office 2013~2022), 글꼴, 열 너비, 머리글 서식이 그대로 유지되므로
  "강조5, 80% 더 밝게" 같은 테마 색이 엑셀에서 샘플과 똑같이 보인다.

서식 규칙: docs/script_guide.md 0장
"""
import logging
from copy import copy
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Border, Color, Font, PatternFill, Side
from openpyxl.worksheet.worksheet import Worksheet

from app import config
from app.models.script import Episode, LineType, Script, ScriptLine, Special

logger = logging.getLogger(__name__)

# 열 번호
COL_LINE, COL_CHAR, COL_SCENE, COL_TEXT, COL_W, COL_NOTE, COL_FX = 1, 2, 3, 4, 5, 6, 7
BODY_COLS = (COL_CHAR, COL_SCENE, COL_TEXT)  # 블록 테두리/배경이 적용되는 열 (B~D)

TITLE_ROW_HEIGHT = 50.1
BLANK_ROWS_BETWEEN_EPISODES = 2


def _theme_fill(theme: int, tint: float) -> PatternFill:
    color = Color(theme=theme, tint=tint)
    return PatternFill(fill_type="solid", fgColor=color, bgColor=Color(indexed=64))


# 테마 색 번호: 0=배경1(흰색) 4=강조1 5=강조2 7=강조4 8=강조5
FILL_FLASHBACK = _theme_fill(0, -0.1499984740745262)  # 회상: 흰색, 배경1, 15% 더 어둡게
FILL_IMAGINATION = _theme_fill(0, -0.0499893185216834)  # 상상: 흰색, 배경1, 5% 더 어둡게
FILL_PHONE = _theme_fill(4, 0.7999816888943144)  # 전화: 강조1, 80% 더 밝게
FILL_SPECIAL = _theme_fill(8, 0.7999816888943144)  # 문서/꿈/편지 등: 강조5, 80% 더 밝게
FILL_MESSAGE = _theme_fill(7, 0.7999816888943144)  # 메시지: 강조4, 80% 더 밝게
FILL_STATUS = _theme_fill(5, 0.7999816888943144)  # 상태창: 강조2, 80% 더 밝게
FILL_DIVIDER = _theme_fill(7, 0.5999938962981048)  # ***/씬 전환: 강조4, 60% 더 밝게
FILL_YELLOW = PatternFill(fill_type="solid", fgColor="FFFFFF00", bgColor=Color(indexed=64))

RED = "FFFF0000"
THIN = Side(style="thin")
MEDIUM = Side(style="medium")


def line_fill(line: ScriptLine) -> PatternFill | None:
    """행 종류/특수 장면에 따른 배경색 (B~D열)."""
    if line.type in (LineType.DIVIDER, LineType.SCENE_CHANGE):
        return FILL_DIVIDER
    if line.special == Special.FLASHBACK:
        return FILL_FLASHBACK
    if line.special == Special.IMAGINATION:
        return FILL_IMAGINATION
    if line.special == Special.PHONE:
        return FILL_PHONE
    if line.special != Special.NONE:
        return FILL_SPECIAL
    if line.type == LineType.MESSAGE:
        return FILL_MESSAGE
    if line.type == LineType.STATUS:
        return FILL_STATUS
    if line.type == LineType.DOCUMENT:
        return FILL_SPECIAL
    return None


def _fill_key(line: ScriptLine) -> str:
    """같은 색 구간을 묶기 위한 키. 구분선/메시지/상태창은 한 행씩 따로 테두리."""
    if line.type in (LineType.DIVIDER, LineType.SCENE_CHANGE, LineType.MESSAGE, LineType.STATUS):
        return f"single-{id(line)}"
    fill = line_fill(line)
    if fill is None:
        return ""
    return f"{fill.fgColor.theme}/{fill.fgColor.tint}"


class _TemplateStyles:
    """템플릿에서 셀 서식을 읽어 둔다 (행을 지우기 전에)."""

    def __init__(self, ws: Worksheet):
        self.header = {c: copy(ws.cell(1, c)._style) for c in range(1, 8)}
        self.header_height = ws.row_dimensions[1].height
        self.title = {c: copy(ws.cell(2, c)._style) for c in range(1, 8)}
        self.subheader = {c: copy(ws.cell(3, c)._style) for c in range(1, 8)}
        self.body = {c: copy(ws.cell(4, c)._style) for c in range(1, 8)}


def write_script(script: Script, output: Path | BytesIO | None = None) -> BytesIO | Path:
    """Script를 템플릿 서식의 XLSX로 저장한다. output이 없으면 BytesIO 반환."""
    wb = load_workbook(config.SCRIPT_TEMPLATE_PATH)
    ws = wb.worksheets[0]
    styles = _TemplateStyles(ws)

    # 템플릿의 예시 블록(1화, 2화) 제거 — 머리글 1행만 남긴다.
    for rng in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(rng))
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    for r in list(ws.row_dimensions):
        if r != 1:
            del ws.row_dimensions[r]

    ws.title = "대본"
    row = 2
    for n, episode in enumerate(script.episodes):
        if n > 0:
            row += BLANK_ROWS_BETWEEN_EPISODES
        row = _write_episode(ws, styles, episode, row)

    ws.freeze_panes = "A2"
    target = output if output is not None else BytesIO()
    wb.save(target)
    if isinstance(target, BytesIO):
        target.seek(0)
    logger.info("대본 XLSX 생성: 화 %d개, 마지막 행 %d", len(script.episodes), row - 1)
    return target


def _write_episode(ws: Worksheet, styles: _TemplateStyles, episode: Episode, row: int) -> int:
    # 제목 행 (B:D 병합)
    for c in range(1, 8):
        ws.cell(row, c)._style = copy(styles.title[c])
    ws.cell(row, COL_CHAR, episode.title)
    ws.merge_cells(start_row=row, start_column=COL_CHAR, end_row=row, end_column=COL_TEXT)
    ws.row_dimensions[row].height = TITLE_ROW_HEIGHT
    row += 1

    # 소제목 행
    for c in range(1, 8):
        ws.cell(row, c)._style = copy(styles.subheader[c])
    ws.cell(row, COL_CHAR, "배역")
    ws.cell(row, COL_SCENE, "씬")
    ws.cell(row, COL_TEXT, "대사")
    row += 1

    lines = episode.lines
    first_row = row
    keys = [_fill_key(line) for line in lines]
    for i, line in enumerate(lines):
        r = first_row + i
        for c in range(1, 8):
            ws.cell(r, c)._style = copy(styles.body[c])
        ws.cell(r, COL_LINE, i + 1)
        ws.cell(r, COL_CHAR, line.display_character() or None)
        ws.cell(r, COL_SCENE, line.display_scene() or None)
        ws.cell(r, COL_TEXT, line.display_text() or None)
        if line.note:
            ws.cell(r, COL_NOTE, line.note)

        fill = line_fill(line)
        if fill is not None:
            for c in BODY_COLS:
                ws.cell(r, c).fill = copy(fill)
        if line.needs_yellow:
            ws.cell(r, COL_CHAR).fill = copy(FILL_YELLOW)
            ws.cell(r, COL_NOTE).fill = copy(FILL_YELLOW)
        if line.text_uncertain:
            _make_red(ws.cell(r, COL_TEXT))
        if line.scene_uncertain:
            _make_red(ws.cell(r, COL_SCENE))

        # 테두리: 블록 첫 행/마지막 행, 색 구간이 시작/끝나는 경계는 굵게
        top_thick = i == 0 or _is_boundary(keys[i - 1], keys[i])
        bottom_thick = i == len(lines) - 1 or _is_boundary(keys[i], keys[i + 1])
        _set_row_border(ws, r, top_thick, bottom_thick)

    if not lines:
        # 내용이 없는 화도 블록 모양은 유지
        for c in range(1, 8):
            ws.cell(first_row, c)._style = copy(styles.body[c])
        _set_row_border(ws, first_row, True, True)
        return first_row + 1

    _merge_effect_runs(ws, lines, first_row)
    return first_row + len(lines)


def _is_boundary(key_a: str, key_b: str) -> bool:
    """두 행 사이가 색 구간의 경계인지 (둘 다 색 없음이면 경계 아님)."""
    return key_a != key_b and bool(key_a or key_b)


def _set_row_border(ws: Worksheet, r: int, top_thick: bool, bottom_thick: bool) -> None:
    top = MEDIUM if top_thick else THIN
    bottom = MEDIUM if bottom_thick else THIN
    ws.cell(r, COL_CHAR).border = Border(left=MEDIUM, right=THIN, top=top, bottom=bottom)
    ws.cell(r, COL_SCENE).border = Border(left=THIN, right=THIN, top=top, bottom=bottom)
    ws.cell(r, COL_TEXT).border = Border(left=THIN, right=MEDIUM, top=top, bottom=bottom)


def _make_red(cell) -> None:
    font = copy(cell.font)
    font.color = Color(rgb=RED)
    cell.font = font


def _merge_effect_runs(ws: Worksheet, lines: list[ScriptLine], first_row: int) -> None:
    """연속된 E(또는 M) 행의 배역 셀을 병합 (샘플 방식)."""
    i = 0
    while i < len(lines):
        t = lines[i].type
        if t in (LineType.EFFECT, LineType.MUSIC):
            j = i
            while j + 1 < len(lines) and lines[j + 1].type == t and not lines[j + 1].character:
                j += 1
            if j > i:
                top_border = ws.cell(first_row + i, COL_CHAR).border
                bottom_border = ws.cell(first_row + j, COL_CHAR).border
                ws.merge_cells(start_row=first_row + i, start_column=COL_CHAR,
                               end_row=first_row + j, end_column=COL_CHAR)
                ws.cell(first_row + i, COL_CHAR).border = Border(
                    left=MEDIUM, right=THIN, top=top_border.top, bottom=bottom_border.bottom
                )
            i = j + 1
        else:
            i += 1
