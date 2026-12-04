"""지시서 005: 인물표·장소표·줄거리/관계도 생성, 화면, XLSX, 검토 목록, 배역 목록.
실제 Claude는 호출하지 않는다 (가짜 응답)."""
import io
from urllib.parse import unquote
from collections import Counter

import pytest
from openpyxl import load_workbook

from app.models.bible import Bible, CharacterEntry, OtherQuote, PlaceEntry, Relation
from app.models.script import Episode, LineType, Script, ScriptLine
from app.services import ai_converter, bible_generator, bible_service, bible_xlsx, project_files, script_store
from app.services.ai_converter import Usage
from app.services.bible_generator import EPISODE_SCHEMA, MERGE_SCHEMA
from app.services.docx_parser import parse_paragraphs
from tests.conftest import DOCX_MIME


def L(t, text="", **kw):
    return ScriptLine(type=t, text=text, **kw)


MANUSCRIPT = [
    "테스트 1권", "", "1. 시작", "2. 끝", "외전 1. 과거", "",
    "1. 시작", "", "진우는 키가 컸다.", "검은 머리의 청년이었다.", "“진아야, 밥 먹었어?”", "“오빠는 맨날 늦어.”",
    "게이트 앞은 차가운 바람이 불었다.",
    "2. 끝", "", "주희는 진우를 걱정했다.", "“또 다치셨어요?”", "“괜찮습니다.”",
    "외전 1. 과거", "", "어린 진아가 울었다.", "“엄마!”",
]


def working_script() -> Script:
    return Script("테스트", [
        Episode("1. 시작", [L(LineType.DIALOGUE, "진아야, 밥 먹었어?", character="성진우"),
                          L(LineType.DIALOGUE, "오빠는 맨날 늦어.", character="성진아")]),
        Episode("2. 끝", [L(LineType.DIALOGUE, "또 다치셨어요?", character="이주희"),
                         L(LineType.DIALOGUE, "괜찮습니다.", character="성진우")]),
        Episode("외전 1. 과거", [L(LineType.DIALOGUE, "엄마!", character="어린 성진아")]),
    ])


def ep_result(title):
    if title == "1. 시작":
        return {
            "characters": [
                {"name": "성진우", "description": "E급 헌터.", "facts": ["24살"],
                 "appearance": ["검은 머리의 청년이었다.", "눈이 파랬다."],  # 두 번째는 원고에 없음 → 제외
                 "narration_quotes": ["진우는 키가 컸다."],
                 "other_quotes": [{"speaker": "성진아", "text": "오빠는 맨날 늦어."}]},
                {"name": "성진아", "description": "여동생.", "facts": [], "appearance": [],
                 "narration_quotes": [], "other_quotes": []},
                {"name": "엑스트라", "description": "대사 없음", "facts": [], "appearance": [],
                 "narration_quotes": [], "other_quotes": []},  # 배역 목록에 없음 → 제외
            ],
            "places": [{"name": "게이트 앞", "region": "서울", "area": "", "description_quotes": ["게이트 앞은 차가운 바람이 불었다."]}],
            "summary": "진우와 진아의 아침.",
            "relations": [{"a": "성진우", "b": "성진아", "relation": "남매"}],
        }
    if title == "2. 끝":
        return {
            "characters": [{"name": "이주희", "description": "치유 헌터.", "facts": [], "appearance": [],
                            "narration_quotes": ["주희는 진우를 걱정했다."], "other_quotes": []},
                           {"name": "성진우", "description": "다쳤다.", "facts": [], "appearance": [],
                            "narration_quotes": [], "other_quotes": []}],
            "places": [{"name": "D급 게이트", "region": "서울", "area": "게이트", "description_quotes": []}],
            "summary": "주희가 진우를 치료.", "relations": [],
        }
    return {
        "characters": [{"name": "어린 성진아", "description": "어린 시절.", "facts": [], "appearance": [],
                        "narration_quotes": ["어린 진아가 울었다."], "other_quotes": []}],
        "places": [{"name": "옛 집", "region": "서울", "area": "", "description_quotes": []}],
        "summary": "과거 회상.", "relations": [],
    }


MERGED = {
    "note": "1권에서 해가 바뀜.",
    "characters": [
        {"name": "성진우", "group": "성진우의 가족들", "description": "나이 : 24살. E급 헌터.", "remarks": "주인공"},
        {"name": "성진아", "group": "성진우의 가족들", "description": "여동생.", "remarks": ""},
        # 이주희 누락 → 자동 추가돼야 함
        {"name": "없는사람", "group": "기타", "description": "", "remarks": ""},  # 무시돼야 함
    ],
    "places": [{"name": "게이트 앞", "region": "서울", "area": "게이트", "aliases": ["D급 게이트"]}],
    "overall_plot": "진우의 이야기.",
    "relations": [{"a": "성진우", "b": "성진아", "relation": "남매", "episodes": ["1. 시작"]},
                  {"a": "성진우", "b": "없는사람", "relation": "?", "episodes": []}],
}


class FakeBibleModel:
    def __init__(self):
        self.calls = []

    def __call__(self, system, user, schema=None):
        self.calls.append(schema)
        if schema is MERGE_SCHEMA:
            return MERGED, Usage(input_tokens=10, output_tokens=5)
        assert schema is EPISODE_SCHEMA
        title = next(line[3:].strip() for line in user.splitlines() if line.startswith("화: "))
        return ep_result(title), Usage(input_tokens=100, output_tokens=50)


def test_section_and_quote_verification():
    assert bible_generator.section_of("외전 1. 과거") == "외전 1"
    assert bible_generator.section_of("3. 마지막 시험") == ""
    stats = Counter()
    src = bible_generator._qnorm("진우는 “키가” 컸다... 그리고")
    kept = bible_generator.verify_quotes(["진우는 키가 컸다…", "지어낸 문장", ""], src, stats)
    assert kept == ["진우는 키가 컸다…"] and stats["quotes_dropped"] == 1


def test_generate_assembles_bible(monkeypatch, tmp_path):
    fake = FakeBibleModel()
    monkeypatch.setattr(ai_converter, "call_model", fake)
    result = bible_generator.generate("테스트", working_script(), parse_paragraphs(MANUSCRIPT), {}, tmp_path)
    b = result.bible
    names = [c.name for c in b.characters]
    assert names == ["성진우", "성진아", "이주희", "어린 성진아"]  # 정리 순서 + 누락 자동 추가, 엑스트라 제외
    jinwoo = b.characters[0]
    assert jinwoo.group == "성진우의 가족들" and jinwoo.description.startswith("나이 : 24살")
    assert jinwoo.appearance == ["검은 머리의 청년이었다."]  # 원고에 없는 인용 제외
    assert jinwoo.other_quotes[0].speaker == "성진아"
    assert jinwoo.line_count == 2
    assert b.characters[3].section == "외전 1" and b.characters[0].section == ""
    assert b.note == "1권에서 해가 바뀜."
    gate = next(p for p in b.places if p.name == "게이트 앞")
    assert gate.aliases == ["D급 게이트"] and gate.area == "게이트"
    assert not any(p.name == "D급 게이트" for p in b.places)  # 별칭은 합쳐짐
    assert next(p for p in b.places if p.name == "옛 집").section == "외전 1"
    assert [(r.a, r.b) for r in b.relations] == [("성진우", "성진아")]
    assert [e.title for e in b.episodes] == ["1. 시작", "2. 끝", "외전 1. 과거"]
    assert result.stats["characters_skipped"] == 1 and result.stats["quotes_dropped"] == 1
    assert len(fake.calls) == 4

    # 다시 실행하면 캐시 사용 (API 호출 없음)
    fake2 = FakeBibleModel()
    monkeypatch.setattr(ai_converter, "call_model", fake2)
    bible_generator.generate("테스트", working_script(), parse_paragraphs(MANUSCRIPT), {}, tmp_path)
    assert fake2.calls == []


def test_generate_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_converter, "call_model", FakeBibleModel())
    with pytest.raises(bible_generator.BibleCancelled):
        bible_generator.generate("테스트", working_script(), parse_paragraphs(MANUSCRIPT), {}, tmp_path,
                                 should_stop=lambda: True)


def sample_bible() -> Bible:
    return Bible(
        note="설정 메모",
        characters=[
            CharacterEntry(name="성진우", group="가족", description="주인공", narration_quotes=["a", "b"],
                           other_quotes=[OtherQuote("성진아", "오빠")], appearance=["키 큼"], remarks="비고"),
            CharacterEntry(name="성진아", group="가족", description="동생"),
            CharacterEntry(name="이주희", group="헌터", description="치유"),
            CharacterEntry(name="어린 성진아", group="기타", description="과거", section="외전 1"),
        ],
        places=[PlaceEntry(name="게이트 앞", region="서울", area="게이트", description_quotes=["바람"]),
                PlaceEntry(name="병실", region="서울", area="병원"),
                PlaceEntry(name="옛 집", region="서울", section="외전 1")],
        overall_plot="전체 줄거리",
        relations=[Relation("성진우", "성진아", "남매", ["1. 시작"])],
    )


def test_xlsx_layout():
    wb = load_workbook(bible_xlsx.write_bible(sample_bible()))
    assert wb.sheetnames == ["인물표", "장소표", "줄거리 및 관계도"]
    ws = wb["인물표"]
    assert ws["B3"].value == "설정 메모"
    assert [ws.cell(5, c).value for c in range(2, 9)][:3] == ["분류", "이름", "설명"]
    assert (ws["B6"].value, ws["C6"].value, ws["C7"].value) == ("가족", "성진우", "성진아")
    merged = {str(m) for m in ws.merged_cells.ranges}
    assert "B6:B7" in merged  # 같은 분류 세로 병합
    assert ws["E6"].value == "a\n\nb" and ws["F6"].value == "성진아\n오빠"
    extra_title = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 2).value == "외전 인물")
    assert ws.cell(extra_title + 2, 2).value == "외전 1" and ws.cell(extra_title + 2, 3).value == "어린 성진아"

    ws = wb["장소표"]
    assert ws["B3"].value == "서울" and "B3:C3" in {str(m) for m in ws.merged_cells.ranges}
    assert [ws.cell(4, c).value for c in (2, 3)] == ["게이트", "병원"]
    assert ws["B5"].value == "게이트 앞" and ws["B6"].value == "바람" and ws["B6"].fill.fill_type == "solid"
    assert any(ws.cell(r, 2).value == "외전 장소" for r in range(1, ws.max_row + 1))

    ws = wb["줄거리 및 관계도"]
    values = [ws.cell(r, c).value for r in range(1, ws.max_row + 1) for c in range(2, 6)]
    assert "전체 줄거리" in values and "남매" in values
    assert re_theme(wb)


def re_theme(wb) -> bool:
    import re
    return bool(re.search(r"<a:accent5>", wb.loaded_theme.decode()))


# ------------------------------------------------------------- 화면 / 작업 흐름


def _docx_bytes() -> bytes:
    from docx import Document
    doc = Document()
    for t in MANUSCRIPT:
        doc.add_paragraph(t)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def confirm_stage(client, pid: int, stage: str, *checked: str):
    res = client.post(f"/projects/{pid}/stage/confirm",
                      data={"stage": stage, "confirm": "1", "checked": [f"{stage}:{c}" for c in checked]},
                      follow_redirects=False)
    assert res.status_code == 303, res.text[-500:]
    return res


@pytest.fixture()
def project_ready(client, sync_jobs, monkeypatch):
    from app.database import SessionLocal
    res = client.post("/projects", data={"title": "설정 작품", "description": ""},
                      files={"manuscript": ("원고.docx", _docx_bytes(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    db = SessionLocal()
    script_store.merge_ai_result(db, pid, working_script(), ["1. 시작", "2. 끝", "외전 1. 과거"], {}, note="t")
    db.close()
    confirm_stage(client, pid, "1")  # 인물표는 차수 확정 뒤에 만든다
    monkeypatch.setattr(ai_converter, "call_model", FakeBibleModel())
    return pid


def test_generate_flow(client, project_ready):
    pid = project_ready
    res = client.post(f"/projects/{pid}/bible/generate", follow_redirects=False)
    assert res.status_code == 303
    page = client.get(f"/projects/{pid}").text
    assert "인물 4명" in page and "보기·수정하기" in page and "원고에 없어 제외 1" in page

    # 이미 있으면 다시 생성 동의 필요
    res = client.post(f"/projects/{pid}/bible/generate")
    assert res.status_code == 400 and "다시 생성" in res.text
    assert client.post(f"/projects/{pid}/bible/generate", data={"confirm_overwrite": "1"},
                       follow_redirects=False).status_code == 303
    backups = bible_service.list_backups(pid, "1")  # 다시 생성 전 상태를 남김
    assert len(backups) == 1 and backups[0]["reason"] == "다시 생성 전"

    assert client.get(f"/projects/{pid}/bible").status_code == 200
    dl = client.get(f"/projects/{pid}/bible.xlsx")
    assert dl.status_code == 200
    assert "1차 인물표&장소표" in unquote(dl.headers["content-disposition"])
    assert load_workbook(io.BytesIO(dl.content))["인물표"]["C6"].value == "성진우"


def test_bible_api_save_and_validation(client, project_ready):
    pid = project_ready
    client.post(f"/projects/{pid}/bible/generate")
    data = client.get(f"/api/projects/{pid}/bible").json()
    data["characters"][0]["description"] = "수정한 설명 <b>"
    data["relations"].append({"a": "성진우", "b": "이주희", "relation": "동료", "episodes": ["2. 끝"]})
    res = client.put(f"/api/projects/{pid}/bible", json=data)
    assert res.status_code == 200, res.text
    saved = bible_service.load_bible(pid, "1")
    assert saved.characters[0].description == "수정한 설명 <b>" and len(saved.relations) == 2
    assert saved.generated_at  # 생성 정보는 유지

    bad = dict(data, characters=[{"name": ""}])
    assert client.put(f"/api/projects/{pid}/bible", json=bad).status_code == 400
    bad = dict(data, characters=[{"name": "x", "unknown_field": 1}])
    assert client.put(f"/api/projects/{pid}/bible", json=bad).status_code == 400
    long = dict(data, note="가" * 20001)
    assert client.put(f"/api/projects/{pid}/bible", json=long).status_code == 400


def test_generate_requires_working_script(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    res = client.post("/projects", data={"title": "빈 작품", "description": ""},
                      files={"manuscript": ("원고.docx", _docx_bytes(), DOCX_MIME)}, follow_redirects=False)
    pid = res.headers["location"].split("/")[2].split("?")[0]
    res = client.post(f"/projects/{pid}/bible/generate")
    assert res.status_code == 400 and "작업본 대본이 없습니다" in res.text
    assert client.get(f"/projects/{pid}/bible").status_code == 404


def test_generate_blocked_during_conversion(client, project_ready):
    from app.database import SessionLocal
    from app.models.conversion import JOB_RUNNING, ConversionJob
    db = SessionLocal()
    db.add(ConversionJob(project_id=project_ready, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    res = client.post(f"/projects/{project_ready}/bible/generate")
    assert res.status_code == 400 and "AI 대본 변환이 진행 중" in res.text


def test_bible_cancel_without_job(client, project_ready):
    res = client.post(f"/projects/{project_ready}/bible/cancel")
    assert res.status_code == 400 and "중단할 생성 작업이 없습니다" in res.text


# ------------------------------------------------------------- 검토 목록 / 배역 목록


def test_review_list_and_character_page(client, project_ready):
    pid = project_ready
    lines = client.get(f"/api/projects/{pid}/script/episodes/1").json()["lines"]
    lines.append({"type": "대사", "text": "누구야?", "character": "", "scene": "[?]", "scene_uncertain": True})
    lines.append({"type": "대사", "text": "나야.", "character": "주희", "speaker_uncertain": True})
    client.put(f"/api/projects/{pid}/script/episodes/1", json={"lines": lines})

    page = client.get(f"/projects/{pid}/script").text
    assert "전체 검토 목록" in page and 'data-ep="1" data-line="3"' in page
    assert "화자 미상" in page and "장소 불명확" in page and "화자 추정" in page

    page = client.get(f"/projects/{pid}/script/characters").text
    assert "배역 목록" in page and "성진우" in page
    # "주희" ↔ "이주희" 비슷한 이름 표시
    assert page.count("mark-yellow\">이주희") >= 1 or page.count("mark-yellow\">주희") >= 1

    res = client.post(f"/projects/{pid}/script/rename", data={"old": "주희", "new": "이주희", "back": "characters"},
                      follow_redirects=False)
    assert "/script/characters?" in res.headers["location"]
    chars = {l.character for e in script_store.load_working(pid).script.episodes for l in e.lines}
    assert "주희" not in chars


def test_similar_names():
    assert script_store._similar("김 씨", "김상식")
    assert script_store._similar("주희", "이주희")
    assert script_store._similar("성진아", "어린 성진아")
    assert not script_store._similar("성진우", "이주희")
