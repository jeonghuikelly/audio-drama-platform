"""XLSX 생성기 서식 테스트 (docs/script_guide.md 0장)."""
import re

import pytest
from openpyxl import load_workbook

from app.models.script import Episode, LineType, Script, ScriptLine, Special
from app.services.xlsx_writer import write_script


def L(t, text="", **kw):
    return ScriptLine(type=t, text=text, **kw)


@pytest.fixture()
def ws_and_wb():
    script = Script(title="테스트", episodes=[
        Episode("1. 첫 화", [
            L(LineType.MESSAGE, "[알림]"),                                    # 4
            L(LineType.NARRATION, "해설입니다."),                              # 5
            L(LineType.DIALOGUE, "안녕.", character="성진우"),                  # 6
            L(LineType.THOUGHT, "설마?", character="성진우"),                   # 7
            L(LineType.DIALOGUE, "누구지?"),                                   # 8 화자 미상
            L(LineType.DIVIDER),                                               # 9
            L(LineType.NARRATION, "장소 미상.", scene="[?]", scene_uncertain=True),  # 10
            L(LineType.EFFECT, "쿵!"),                                         # 11
            L(LineType.EFFECT, "쿵!"),                                         # 12
            L(LineType.MUSIC, "따라란-"),                                       # 13
            L(LineType.DIALOGUE, "-아프시죠?", character="이주희", scene="회상", special=Special.FLASHBACK),  # 14
            L(LineType.DIALOGUE, "-또요?", character="이주희", special=Special.FLASHBACK),  # 15
            L(LineType.DIALOGUE, "여보세요?", character="집주인", scene="전화", special=Special.PHONE),  # 16
            L(LineType.STATUS, "[퀘스트]\n항목 : 값"),                          # 17
            L(LineType.DOCUMENT, "[제목 : 글]", character="게시글"),            # 18
            L(LineType.SCENE_CHANGE),                                          # 19
            L(LineType.NARRATION, "모호한 문장", text_uncertain=True, note="<다음 날 아침>"),  # 20
            L(LineType.DIALOGUE, "어?", character="이주희", speaker_uncertain=True, note="근거"),  # 21
        ]),
        Episode("2. 둘째 화", [L(LineType.NARRATION, "끝.")]),
    ])
    path_buf = write_script(script)
    wb = load_workbook(path_buf)
    return wb.worksheets[0], wb


def fill(ws, r, c=4):
    cell = ws.cell(r, c)
    if not cell.fill.fill_type:
        return None
    col = cell.fill.fgColor
    if col.type == "theme":
        return (col.theme, round(col.tint, 2))
    return col.rgb


def border(ws, r, c=4):
    b = ws.cell(r, c).border
    return (b.top.style, b.bottom.style)


def test_theme_and_columns_kept_from_template(ws_and_wb):
    ws, wb = ws_and_wb
    theme = wb.loaded_theme.decode()
    # 템플릿 테마(Office 2013~2022)의 강조5 = 4472C4 가 유지되어야 색이 샘플과 같게 보임
    assert re.search(r"<a:accent5>.*?4472C4", theme, re.S)
    assert [ws.cell(1, c).value for c in range(1, 8)] == ["라인", "배역", "씬", "대사", "W", "연출", " Effect / BG"]
    assert ws.freeze_panes == "A2"
    assert ws.column_dimensions["D"].width == pytest.approx(70.6, abs=0.1)


def test_episode_block_structure(ws_and_wb):
    ws, _ = ws_and_wb
    assert ws.cell(2, 2).value == "1. 첫 화"
    assert "B2:D2" in {str(m) for m in ws.merged_cells.ranges}
    assert ws.row_dimensions[2].height == pytest.approx(50.1)
    assert ws.cell(2, 2).font.sz == 30
    assert [ws.cell(3, c).value for c in (2, 3, 4)] == ["배역", "씬", "대사"]
    assert ws.cell(4, 1).value == 1 and ws.cell(21, 1).value == 18  # 라인 번호
    # 마지막 본문 행 아래 굵은 테두리 → 빈 행 2줄 → 다음 화
    assert border(ws, 21)[1] == "medium"
    assert ws.cell(22, 2).value is None and ws.cell(23, 2).value is None
    assert ws.cell(24, 2).value == "2. 둘째 화"
    assert ws.cell(26, 1).value == 1  # 화마다 라인 번호 초기화


def test_cell_texts(ws_and_wb):
    ws, _ = ws_and_wb
    assert (ws.cell(7, 2).value, ws.cell(7, 4).value) == ("성진우", "(속) 설마?")
    assert ws.cell(8, 2).value == "?"
    assert ws.cell(9, 4).value == "***"
    assert (ws.cell(11, 2).value, ws.cell(11, 4).value) == ("E", "<쿵!>")
    assert (ws.cell(13, 2).value, ws.cell(13, 4).value) == ("M", "<따라란->")
    assert ws.cell(19, 3).value == "씬 전환"
    assert ws.cell(20, 6).value == "<다음 날 아침>"  # 시간 정보는 F 연출 열
    assert ws.cell(21, 2).value == "이주희?"


def test_fills(ws_and_wb):
    ws, _ = ws_and_wb
    assert fill(ws, 4) == (7, 0.8)    # 메시지: 강조4 80%
    assert fill(ws, 5) is None        # 해설: 색 없음
    assert fill(ws, 9) == (7, 0.6)    # ***: 강조4 60%
    assert fill(ws, 14) == (0, -0.15)  # 회상: 배경1 15% 어둡게
    assert fill(ws, 16) == (4, 0.8)   # 전화: 강조1 80%
    assert fill(ws, 17) == (5, 0.8)   # 상태창: 강조2 80%
    assert fill(ws, 18) == (8, 0.8)   # 문서: 강조5 80%
    assert fill(ws, 19) == (7, 0.6)   # 씬 전환
    # 화자 미상/불확실: B열과 F열만 노란색
    for r in (8, 21):
        assert fill(ws, r, 2) == "FFFFFF00" and fill(ws, r, 6) == "FFFFFF00"
        assert fill(ws, r, 4) is None


def test_red_font(ws_and_wb):
    ws, _ = ws_and_wb
    assert ws.cell(10, 3).font.color.rgb == "FFFF0000"  # [?] 장소
    assert ws.cell(20, 4).font.color.rgb == "FFFF0000"  # 모호한 해설
    assert ws.cell(5, 4).font.color is None or ws.cell(5, 4).font.color.rgb != "FFFF0000"


def test_borders(ws_and_wb):
    ws, _ = ws_and_wb
    assert border(ws, 4) == ("medium", "medium")   # 메시지 단독 행
    assert border(ws, 6) == ("thin", "thin")       # 일반 행
    assert border(ws, 9) == ("medium", "medium")   # ***
    # 회상 2행은 한 구간: 위는 첫 행, 아래는 마지막 행만 굵게
    assert border(ws, 14) == ("medium", "thin")
    assert border(ws, 15) == ("thin", "medium")
    assert ws.cell(6, 2).border.left.style == "medium"
    assert ws.cell(6, 4).border.right.style == "medium"


def test_effect_rows_merged(ws_and_wb):
    ws, _ = ws_and_wb
    merged = {str(m) for m in ws.merged_cells.ranges}
    assert "B11:B12" in merged   # 연속 E 병합
    assert not any(m.startswith("B13") for m in merged)  # M 단독
