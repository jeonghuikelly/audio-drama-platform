"""원고 분석기 / 초안 생성 테스트.

샘플 원고(docs/samples/)가 있을 때만 실행되는 테스트도 포함한다.
(샘플은 저작권 자료라 Git에 포함되지 않으므로, 없으면 자동으로 건너뜀)
"""
from pathlib import Path

import pytest

from app.models.script import LineType
from app.services.docx_parser import HINT_DOCUMENT, HINT_SMALL_FONT, parse_paragraphs
from app.services.draft_builder import build_episode, build_script

SAMPLES = Path(__file__).resolve().parent.parent / "docs" / "samples"
SAMPLE_DOCX = SAMPLES / "나혼자만레벨업 1권.docx"
SAMPLE_XLSX = SAMPLES / "샘플_나혼자만레벨업_1권_261003율아.xlsx"


SIMPLE = [
    "테스트 소설 1권", "",
    "1. 시작", "2. 끝", "",
    "1. 시작", "", "",
    "첫 문장이다.", "둘째 문장이다.",
    "“안녕.”", "‘설마?’",
    "", "***", "",
    "쿠웅-!",
    "[알림이 도착했습니다.]",
    "9.5//“기억 속 목소리.”//",
    "문서//[제목 : 공지]",
    "[내용 : 본문]//",
    "2. 끝",
    "10분의 1초.",
    "마지막 문장.",
]


def test_toc_and_episodes():
    m = parse_paragraphs(SIMPLE)
    assert m.toc_found
    assert m.book_title == "테스트 소설 1권"
    assert [e.title for e in m.episodes] == ["1. 시작", "2. 끝"]
    # 숫자로 시작하는 본문 문장은 화 제목으로 오인하지 않음
    assert "10분의 1초." in [p.text for p in m.episodes[1].paragraphs]


def test_markup_removed_and_hinted():
    m = parse_paragraphs(SIMPLE)
    paras = {p.text: p for p in m.episodes[0].paragraphs}
    assert paras["“기억 속 목소리.”"].hint == HINT_SMALL_FONT
    assert paras["[제목 : 공지]"].hint == HINT_DOCUMENT
    assert paras["[내용 : 본문]"].hint == HINT_DOCUMENT
    assert not any("//" in p.text for e in m.episodes for p in e.paragraphs)


def test_no_toc_fallback():
    m = parse_paragraphs(["", "제1화 시작", "", "본문.", "", "제2화 다음", "", "본문2."])
    assert not m.toc_found
    assert [e.title for e in m.episodes] == ["제1화 시작", "제2화 다음"]


def test_no_title_at_all():
    m = parse_paragraphs(["그냥 본문.", "또 본문."])
    assert [e.title for e in m.episodes] == ["본문"]
    assert m.warnings


def test_draft_lines():
    m = parse_paragraphs(SIMPLE)
    ep = build_episode(m.episodes[0])
    types = [l.type for l in ep.lines]
    assert types == [
        LineType.NARRATION, LineType.DIALOGUE, LineType.THOUGHT, LineType.DIVIDER,
        LineType.EFFECT, LineType.MESSAGE, LineType.DIALOGUE, LineType.DOCUMENT, LineType.DOCUMENT,
    ]
    narration, dialogue, thought, divider, effect = ep.lines[:5]
    assert narration.display_text() == "첫 문장이다.\n둘째 문장이다."  # 연속 해설은 한 셀
    assert dialogue.display_character() == "?" and dialogue.needs_yellow
    assert thought.display_text() == "(속) 설마?"
    assert divider.display_text() == "***"
    assert effect.display_character() == "E" and effect.display_text() == "<쿠웅-!>"
    assert effect.scene == "[?]" and effect.scene_uncertain  # *** 다음 행 장소 미상
    assert "작은 글씨" in ep.lines[6].note


def test_long_narration_split(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "NARRATION_MAX_CHARS", 30)
    m = parse_paragraphs(["1. 가", "2. 나", "", "1. 가"] + ["열 글자짜리 문장입니다."] * 6 + ["2. 나", "끝."])
    ep = build_episode(m.episodes[0])
    assert len(ep.lines) >= 2
    assert all(len(l.text) <= 30 for l in ep.lines)


# ------------------------------------------------------------ 샘플 원고 기준 검증

needs_sample = pytest.mark.skipif(not SAMPLE_DOCX.exists(), reason="샘플 원고 없음 (docs/samples/)")


@needs_sample
def test_sample_episodes_match_sample_script():
    from docx import Document

    m = parse_paragraphs([p.text for p in Document(str(SAMPLE_DOCX)).paragraphs])
    titles = [e.title for e in m.episodes]
    assert len(titles) == 11
    assert titles[0] == "0. 프롤로그" and titles[-1] == "10. 이상한 레이드"
    assert m.stats["dividers"] == 47

    if SAMPLE_XLSX.exists():
        from openpyxl import load_workbook

        ws = load_workbook(SAMPLE_XLSX, read_only=True).worksheets[0]
        sample_titles = [r[1] for r in ws.iter_rows(min_row=2, max_col=2, values_only=True)
                         if r[0] is None and r[1] and r[1] != "배역"]
        assert titles == sample_titles


@needs_sample
def test_sample_draft_quality():
    from docx import Document

    m = parse_paragraphs([p.text for p in Document(str(SAMPLE_DOCX)).paragraphs])
    script = build_script(m, "샘플")
    lines = [l for e in script.episodes for l in e.lines]
    texts = [l.display_text() for l in lines]
    # 큰따옴표가 하나도 남지 않아야 함
    assert not any(q in t for t in texts for q in "“”\"")
    # 서식 코드가 남지 않아야 함
    assert not any("//" in t for t in texts)
    # 속마음 수: 샘플 대본 628건과 비슷해야 함 (±10%)
    thoughts = sum(1 for l in lines if l.type == LineType.THOUGHT)
    assert 565 <= thoughts <= 691
    assert sum(1 for l in lines if l.type == LineType.DIVIDER) == 47


# ---------------------------------------------------------------- "작품명 N화" 행


NAMED = ["달빛 검객 1화", " ", "첫 화 본문.", "", "", "달빛 검객 2화 재회", "", "둘째 화 본문.", "달빛 검객 3화를 보았다."]


def test_work_title_prefix_removed_from_episode_titles():
    m = parse_paragraphs(NAMED, "달빛 검객")
    assert [e.title for e in m.episodes] == ["1화", "2화 재회"]
    assert m.book_title == "달빛 검객"
    # 작품명 뒤가 화 제목 형태가 아닌 문장은 본문 그대로
    assert m.episodes[1].paragraphs[-1].text == "달빛 검객 3화를 보았다."


def test_work_title_prefix_ignores_spacing():
    m = parse_paragraphs(["달빛검객 1화", "", "본문.", "", "달빛  검객 2화", "", "본문2."], "달빛 검객")
    assert [e.title for e in m.episodes] == ["1화", "2화"]


def test_work_title_prefix_must_match_work_title():
    # 작품 이름과 다른 글자면 빼지 않는다 → 화 제목을 찾지 못함
    m = parse_paragraphs(NAMED, "다른 작품")
    assert [e.title for e in m.episodes] == ["본문"]
    m = parse_paragraphs(NAMED)
    assert [e.title for e in m.episodes] == ["본문"]
