"""대본 XLSX → Script 변환 (xlsx_writer 의 반대 방향).

사용자가 엑셀에서 수정한 대본을 다시 업로드할 때 사용한다.
판별 순서
- 화 블록: A열이 비어 있고 B열에 값이 있으며 C·D가 비어 있는 행 = 화 제목, 바로 다음 "배역|씬|대사" 행은 건너뜀
- 행 종류: B열 배역(해설/E/M/메시지/상태창), D열 "***", C열 "씬 전환", D열 "(속)" 으로 판별
- 배경색: 회상/상상/전화/문서·특수장면 복원
- 빨간 글씨: C열 → 장소 불명확, D열 → 판별 모호 / 배역 "이름?" → 화자 불확실, "?" 또는 빈칸 → 화자 미상
"""
import logging
import re
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from app.models.script import Episode, LineType, Script, ScriptLine, Special

logger = logging.getLogger(__name__)

COL_LINE, COL_CHAR, COL_SCENE, COL_TEXT, COL_NOTE = 1, 2, 3, 4, 6

FIXED_TYPES = {"해설": LineType.NARRATION, "E": LineType.EFFECT, "M": LineType.MUSIC,
               "메시지": LineType.MESSAGE, "상태창": LineType.STATUS}
SPECIAL_BY_LABEL = {s.value: s for s in Special if s.value}

# (테마 번호, 밝기) → 배경색 의미 (xlsx_writer 의 색과 같음)
FILL_FLASHBACK = (0, -0.15)
FILL_IMAGINATION = (0, -0.05)
FILL_PHONE = (4, 0.8)
FILL_SPECIAL = (8, 0.8)  # 문서 또는 꿈/편지 등 기타 특수 장면

MAX_ROWS = 200_000


class XlsxImportError(Exception):
    """사용자에게 보여줄 업로드 오류."""


def _theme_fill(cell) -> tuple | None:
    f = cell.fill
    if not f or not f.fill_type or f.fgColor is None:
        return None
    if f.fgColor.type == "theme":
        return (f.fgColor.theme, round(f.fgColor.tint or 0, 2))
    return None


def _is_red(cell) -> bool:
    c = cell.font.color if cell.font else None
    return bool(c is not None and c.type == "rgb" and str(c.rgb).upper().endswith("FF0000"))


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def read_script(source: Path | BytesIO | bytes, title: str = "") -> Script:
    if isinstance(source, bytes):
        source = BytesIO(source)
    try:
        wb = load_workbook(source)
    except Exception as exc:
        raise XlsxImportError("XLSX 파일을 열 수 없습니다. 엑셀에서 .xlsx 형식으로 저장했는지 확인해 주세요.") from exc
    ws = wb.worksheets[0]

    header = [_text(ws.cell(1, c).value) for c in (COL_CHAR, COL_SCENE, COL_TEXT)]
    if header != ["배역", "씬", "대사"]:
        raise XlsxImportError("대본 양식이 아닙니다. 첫 줄에 '라인 | 배역 | 씬 | 대사' 머리글이 있어야 합니다.")
    if ws.max_row > MAX_ROWS:
        raise XlsxImportError(f"행이 너무 많습니다. (최대 {MAX_ROWS:,}행)")

    # 병합된 배역 셀(연속 E 등): 아래쪽 칸도 위 칸의 값을 쓴다
    merged_char: dict[int, str] = {}
    for rng in ws.merged_cells.ranges:
        if rng.min_col == COL_CHAR == rng.max_col and rng.max_row > rng.min_row:
            value = _text(ws.cell(rng.min_row, COL_CHAR).value)
            for r in range(rng.min_row + 1, rng.max_row + 1):
                merged_char[r] = value

    script = Script(title=title)
    episode: Episode | None = None
    special_run: Special | None = None  # 같은 색 구간의 특수 장면 (구간 첫 행 C열 표기로 결정)
    prev_fill = None

    for r in range(2, ws.max_row + 1):
        a = ws.cell(r, COL_LINE).value
        b_cell, c_cell, d_cell = ws.cell(r, COL_CHAR), ws.cell(r, COL_SCENE), ws.cell(r, COL_TEXT)
        b, c, d = _text(b_cell.value), _text(c_cell.value), _text(d_cell.value)
        note = _text(ws.cell(r, COL_NOTE).value)
        if r in merged_char and not b:
            b = merged_char[r]

        if a is None and b and not c and not d and b not in ("배역",):
            episode = Episode(title=b)
            script.episodes.append(episode)
            prev_fill = None
            continue
        if b == "배역" and c == "씬" and d == "대사":
            continue
        if not any([b, c, d, note]):
            prev_fill = None
            continue
        if episode is None:
            raise XlsxImportError(f"{r}행: 화 제목 행보다 앞에 대본 내용이 있습니다.")

        fill = _theme_fill(d_cell)
        line = _parse_row(b, c, d, note)
        if line is None:
            continue

        # 배경색 → 특수 장면/문서
        if fill in (FILL_FLASHBACK, FILL_IMAGINATION, FILL_PHONE, FILL_SPECIAL):
            # 같은 하늘색이라도 C열에 상황 표기(꿈/편지 등)가 나오면 새 구간 (문서 바로 뒤에 꿈 장면 등)
            if fill != prev_fill or (fill == FILL_SPECIAL and c and line.type != LineType.SCENE_CHANGE):
                special_run = _special_for_run(fill, c)
            if special_run is not None:
                line.special = special_run
            elif fill == FILL_SPECIAL and line.type in (LineType.NARRATION, LineType.DIALOGUE):
                line.type = LineType.DOCUMENT
        prev_fill = fill

        # 화자 불확실은 배역 끝의 "?" 로만 판단한다. (엑셀에서 노란 칸에 이름을 채우거나 "?"를 지우면 확인 완료)
        line.text_uncertain = _is_red(d_cell)
        line.scene_uncertain = _is_red(c_cell) or line.scene == "[?]"
        episode.lines.append(line)

    if not script.episodes:
        raise XlsxImportError("화 제목 행을 찾지 못했습니다. 다운로드한 대본 양식을 그대로 사용해 주세요.")
    logger.info("XLSX 읽기: 화 %d개, 행 %d개", len(script.episodes), sum(len(e.lines) for e in script.episodes))
    return script


def _special_for_run(fill: tuple, label: str) -> Special | None:
    if fill == FILL_FLASHBACK:
        return Special.FLASHBACK
    if fill == FILL_IMAGINATION:
        return Special.IMAGINATION
    if fill == FILL_PHONE:
        return Special.PHONE
    # 강조5(하늘색): 구간 첫 행 C열에 상황 표기가 있으면 특수 장면, 없으면 문서
    if label:
        return SPECIAL_BY_LABEL.get(label, Special.OTHER)
    return None


def _parse_row(b: str, c: str, d: str, note: str) -> ScriptLine | None:
    if d == "***":
        return ScriptLine(type=LineType.DIVIDER, note=note)
    if c == "씬 전환" and not d:
        return ScriptLine(type=LineType.SCENE_CHANGE, note=note)

    text = d
    muffled = False
    if text.startswith("(MF)"):
        muffled, text = True, text[4:].strip()

    if b in FIXED_TYPES:
        line_type = FIXED_TYPES[b]
        character = ""
        if line_type in (LineType.EFFECT, LineType.MUSIC):
            text = text.strip()
            if text.startswith("<") and text.endswith(">"):
                text = text[1:-1].strip()
    elif text.startswith("(속)"):
        line_type, character = LineType.THOUGHT, b
        text = re.sub(r"^\(속\)\s*", "", text)
    else:
        line_type, character = LineType.DIALOGUE, b

    uncertain = False
    if character.endswith("?"):
        uncertain = True
        character = character.rstrip("?").strip()
    if line_type in (LineType.DIALOGUE, LineType.THOUGHT) and not character:
        uncertain = False  # "?" 만 있으면 화자 미상 (빈 배역)

    return ScriptLine(
        type=line_type, text=text, character=character, scene=c, note=note,
        muffled=muffled, speaker_uncertain=uncertain,
    )
