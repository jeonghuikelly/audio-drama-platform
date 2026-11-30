"""지시서 004: 작업본, 웹 편집, XLSX 재업로드, 버전, 변환 중단."""
import io

import pytest
from openpyxl import load_workbook

from app.models.script import Episode, LineType, Script, ScriptLine, Special
from app.services import ai_converter, script_store, xlsx_reader, xlsx_writer
from tests.conftest import DOCX_MIME
from tests.test_ai_converter import FakeModel, _docx, entry


def L(t, text="", **kw):
    return ScriptLine(type=t, text=text, **kw)


def sample_script() -> Script:
    return Script("테스트", [
        Episode("1. 시작", [
            L(LineType.MESSAGE, "[알림]"),
            L(LineType.NARRATION, "해설입니다.\n둘째 줄.", scene="게이트 앞"),
            L(LineType.DIALOGUE, "안녕.", character="성진우"),
            L(LineType.THOUGHT, "설마?", character="성진우"),
            L(LineType.DIALOGUE, "누구지?"),  # 화자 미상
            L(LineType.DIALOGUE, "어?", character="이주희", speaker_uncertain=True, note="화자 추정 60%"),
            L(LineType.DIVIDER),
            L(LineType.NARRATION, "장소 미상.", scene="[?]", scene_uncertain=True),
            L(LineType.EFFECT, "쿵!"), L(LineType.EFFECT, "쿵!"),
            L(LineType.MUSIC, "따라란-"),
            L(LineType.DIALOGUE, "-아프시죠?", character="이주희", scene="회상", special=Special.FLASHBACK),
            L(LineType.DIALOGUE, "여보세요?", character="집주인", scene="전화", special=Special.PHONE),
            L(LineType.STATUS, "[퀘스트]\n항목 : 값"),
            L(LineType.DOCUMENT, "[제목 : 글]", character="게시글"),
            L(LineType.NARRATION, "꿈 속이다.", scene="꿈", special=Special.DREAM),
            L(LineType.SCENE_CHANGE),
            L(LineType.NARRATION, "모호한 문장", text_uncertain=True, note="<다음 날 아침>"),
            L(LineType.DIALOGUE, "(마스크) 가자.", character="강태식", muffled=True),
        ]),
        Episode("2. 끝", [L(LineType.NARRATION, "끝.")]),
    ])


def comparable(line: ScriptLine) -> tuple:
    return (line.type, line.text, line.character, line.scene, line.note, line.special, line.muffled,
            line.speaker_uncertain, line.text_uncertain, line.scene_uncertain)


# ------------------------------------------------------------- XLSX 왕복


def test_xlsx_round_trip():
    original = sample_script()
    data = xlsx_writer.write_script(original).getvalue()
    back = xlsx_reader.read_script(data)
    assert [e.title for e in back.episodes] == ["1. 시작", "2. 끝"]
    for a, b in zip(original.episodes, back.episodes):
        assert [comparable(l) for l in b.lines] == [comparable(l) for l in a.lines]


def test_xlsx_reader_reads_sample_script():
    """실제 샘플 대본(사람이 만든 완성본)도 읽을 수 있어야 함."""
    from pathlib import Path
    sample = Path(__file__).resolve().parent.parent / "docs/samples/샘플_나혼자만레벨업_1권_261003율아.xlsx"
    if not sample.exists():
        pytest.skip("샘플 없음")
    script = xlsx_reader.read_script(sample.read_bytes())
    assert len(script.episodes) == 11
    lines = [l for e in script.episodes for l in e.lines]
    assert len(lines) > 4000
    assert sum(1 for l in lines if l.special == Special.FLASHBACK) > 30
    assert sum(1 for l in lines if l.type == LineType.EFFECT) > 200


def test_xlsx_reader_rejects_wrong_files():
    with pytest.raises(xlsx_reader.XlsxImportError, match="열 수 없습니다"):
        xlsx_reader.read_script(b"not an xlsx")
    from openpyxl import Workbook
    wb = Workbook()
    wb.active["A1"] = "아무거나"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(xlsx_reader.XlsxImportError, match="대본 양식이 아닙니다"):
        xlsx_reader.read_script(buf.getvalue())


# ------------------------------------------------------------- 화면 / API

@pytest.fixture()
def project_with_script(client):
    res = client.post("/projects", data={"title": "편집 작품", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    from app.database import SessionLocal
    db = SessionLocal()
    script_store.merge_ai_result(db, pid, sample_script(), ["1. 시작", "2. 끝"], {"성진우": {"aliases": [], "description": ""}},
                                 note="테스트")
    db.close()
    return pid


def test_detail_shows_working_script(client, project_with_script):
    page = client.get(f"/projects/{project_with_script}").text
    assert "대본 (작업본)" in page and "검증·수정하기" in page
    assert "검토 필요 4행" in page  # ?(1) + 이름?(1) + [?](1) + 빨간 해설(1)


def test_editor_page_and_episode_api(client, project_with_script):
    pid = project_with_script
    page = client.get(f"/projects/{pid}/script").text
    assert "대본 검증·수정" in page and "1. 시작" in page and "v1" in page
    data = client.get(f"/api/projects/{pid}/script/episodes/0").json()
    assert data["title"] == "1. 시작" and len(data["lines"]) == 19
    assert data["lines"][4]["needs_yellow"] and data["lines"][5]["display_character"] == "이주희?"
    assert client.get(f"/api/projects/{pid}/script/episodes/9").status_code == 404


def test_save_episode(client, project_with_script):
    pid = project_with_script
    lines = client.get(f"/api/projects/{pid}/script/episodes/0").json()["lines"]
    lines[4]["character"] = "박 씨?"  # "?" 는 저장 시 제거
    lines[5]["speaker_uncertain"] = False  # [확인]
    lines[0]["text"] = "<script>alert(1)</script>"
    del lines[-1]
    res = client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": lines})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["review"] == 2 and len(data["lines"]) == 18
    saved = script_store.load_working(pid)
    assert saved.script.episodes[0].lines[4].character == "박 씨"
    assert "1. 시작" in saved.edited_episodes
    # 편집 화면은 사용자 입력을 innerHTML 로 넣지 않음 (JSON 데이터로만 전달)
    assert "<script>alert(1)</script>" not in client.get(f"/projects/{pid}/script").text


def test_save_episode_validation(client, project_with_script):
    pid = project_with_script
    bad = [{"type": "없는종류", "text": "x"}]
    assert client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": bad}).status_code == 400
    assert client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": "x"}).status_code == 400
    long = [{"type": "해설", "text": "가" * 10001}]
    res = client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": long})
    assert res.status_code == 400 and "10000자" in res.json()["error"]


def test_rename_character(client, project_with_script):
    pid = project_with_script
    res = client.post(f"/projects/{pid}/script/rename", data={"old": "성진우", "new": "진우"}, follow_redirects=True)
    assert "2행 변경" in res.text
    chars = {l.character for l in script_store.load_working(pid).script.episodes[0].lines}
    assert "진우" in chars and "성진우" not in chars


def test_versions_and_restore(client, project_with_script):
    pid = project_with_script
    client.post(f"/projects/{pid}/script/versions", data={"note": "검수 전"})
    lines = client.get(f"/api/projects/{pid}/script/episodes/1").json()["lines"]
    lines[0]["text"] = "바뀐 끝."
    client.put(f"/api/projects/{pid}/script/episodes/1", json={"lines": lines})
    from app.database import SessionLocal
    db = SessionLocal()
    v2 = [v for v in script_store.list_versions(db, pid) if v.version == 2][0]
    db.close()
    res = client.post(f"/projects/{pid}/script/versions/{v2.id}/restore", follow_redirects=True)
    assert "되돌렸습니다" in res.text
    assert script_store.load_working(pid).script.episodes[1].lines[0].text == "끝."
    page = client.get(f"/projects/{pid}/script").text
    assert "자동 백업" in page and "되돌리기" in page


def test_download_and_upload_flow(client, project_with_script):
    pid = project_with_script
    dl = client.get(f"/projects/{pid}/script.xlsx")
    assert dl.status_code == 200
    wb = load_workbook(io.BytesIO(dl.content))
    ws = wb.worksheets[0]
    # 엑셀에서 수정: 미상 화자 채우기 + 대사 고치기
    for r in range(1, ws.max_row + 1):
        if ws.cell(r, 4).value == "누구지?":
            ws.cell(r, 2).value = "김상식"
        if ws.cell(r, 4).value == "끝.":
            ws.cell(r, 4).value = "정말 끝."
    buf = io.BytesIO()
    wb.save(buf)

    res = client.post(f"/projects/{pid}/script/upload",
                      files={"file": ("수정본.xlsx", buf.getvalue(),
                                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert res.status_code == 200
    assert "업로드 미리보기" in res.text and "수정 2행" in res.text and "정말 끝." in res.text
    assert "김상식?" not in res.text
    # 적용 전에는 작업본이 그대로
    assert script_store.load_working(pid).script.episodes[1].lines[0].text == "끝."

    res = client.post(f"/projects/{pid}/script/upload/apply", follow_redirects=True)
    assert "업로드 내용을 반영했습니다" in res.text
    ws_after = script_store.load_working(pid)
    assert ws_after.script.episodes[1].lines[0].text == "정말 끝."
    fixed = ws_after.script.episodes[0].lines[4]
    assert fixed.character == "김상식" and not fixed.needs_yellow  # 노란 칸에 이름을 채우면 확인 완료
    assert client.post(f"/projects/{pid}/script/upload/apply", follow_redirects=True).text.count("적용할 업로드 파일이 없습니다") == 1


def test_upload_rejects_bad_files(client, project_with_script):
    pid = project_with_script
    res = client.post(f"/projects/{pid}/script/upload", files={"file": ("a.docx", b"x", DOCX_MIME)},
                      follow_redirects=True)
    assert "XLSX 파일(.xlsx)만" in res.text
    res = client.post(f"/projects/{pid}/script/upload", files={"file": ("a.xlsx", b"broken", "application/octet-stream")},
                      follow_redirects=True)
    assert "열 수 없습니다" in res.text


def test_upload_cancel(client, project_with_script):
    pid = project_with_script
    data = xlsx_writer.write_script(sample_script()).getvalue()
    client.post(f"/projects/{pid}/script/upload", files={"file": ("same.xlsx", data, "application/octet-stream")})
    res = client.post(f"/projects/{pid}/script/upload/cancel", follow_redirects=True)
    assert "업로드를 취소했습니다" in res.text


# ------------------------------------------------------------- AI 반영 / 덮어쓰기 / 중단


@pytest.fixture()
def sync_jobs(monkeypatch):
    from app import config
    from app.services import conversion_service
    monkeypatch.setattr(conversion_service, "launch", conversion_service.run_job)
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")


def test_ai_merge_keeps_order_and_overwrite_confirm(client, sync_jobs, monkeypatch):
    res = client.post("/projects", data={"title": "병합", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = res.headers["location"].split("/")[2].split("?")[0]
    # 2화 먼저, 그다음 1화 변환 → 작업본은 원고 순서(1, 2)
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([
        {"lines": [entry(1, character="성진우", confidence=0.9)], "new_characters": [], "renames": []},
        {"lines": [entry(2, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []},
    ]))
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2})
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})
    ws = script_store.load_working(int(pid))
    assert [e.title for e in ws.script.episodes] == ["1. 시작", "2. 끝"]

    # 1화를 직접 수정 → 다시 변환하려면 덮어쓰기 동의 필요
    lines = client.get(f"/api/projects/{pid}/script/episodes/0").json()["lines"]
    client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": lines})
    res = client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})
    assert res.status_code == 400 and "직접 수정한 화" in res.text
    res = client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1, "confirm_overwrite": "1"},
                      follow_redirects=False)
    assert res.status_code == 303  # (캐시 사용 → API 호출 없음)
    assert "1. 시작" not in script_store.load_working(int(pid)).edited_episodes
    page = client.get(f"/projects/{pid}/script").text
    assert "자동 백업" in page  # 덮어쓰기 전 백업


def test_cancel_keeps_finished_chunk(client, sync_jobs, monkeypatch):
    """중단 요청 → 진행 중이던 구간 결과는 반영하고 다음 구간부터 멈춤."""
    from app.database import SessionLocal
    from app.models.conversion import JOB_CANCELLED, JOB_CANCELLING, ConversionJob
    from app.services import conversion_service

    res = client.post("/projects", data={"title": "중단", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])

    def first_call_then_cancel(system, user, schema=None):
        # 1화 변환 중에 사용자가 [변환 중단]을 누른 상황
        db = SessionLocal()
        conversion_service.request_cancel(db, pid)
        db.close()
        return {"lines": [entry(2, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []}, ai_converter.Usage()

    monkeypatch.setattr(ai_converter, "call_model", first_call_then_cancel)
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 2})

    db = SessionLocal()
    job = db.query(ConversionJob).filter_by(project_id=pid).one()
    assert job.status == JOB_CANCELLED and "1개 화 반영" in job.current_label
    db.close()
    ws = script_store.load_working(pid)
    assert [e.title for e in ws.script.episodes] == ["1. 시작"]  # 끝난 1화만 반영
    page = client.get(f"/projects/{pid}").text
    assert "중단됨" in page and "이어서 진행" in page
    assert JOB_CANCELLING  # 상수 존재 확인


def test_cancel_without_active_job(client, project_with_script):
    res = client.post(f"/projects/{project_with_script}/convert/cancel")
    assert res.status_code == 400 and "중단할 변환 작업이 없습니다" in res.text


def test_save_blocked_while_converting(client, project_with_script):
    from app.database import SessionLocal
    from app.models.conversion import JOB_RUNNING, ConversionJob
    db = SessionLocal()
    db.add(ConversionJob(project_id=project_with_script, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    lines = client.get(f"/api/projects/{project_with_script}/script/episodes/0").json()["lines"]
    res = client.put(f"/api/projects/{project_with_script}/script/episodes/0", json={"lines": lines})
    assert res.status_code == 409


def test_legacy_result_migrated(client):
    """004 이전에 완료된 변환 결과(job JSON)만 있고 작업본이 없으면 시작 시 작업본으로 이관."""
    import json
    from app.database import SessionLocal
    from app.models.conversion import JOB_COMPLETED, ConversionJob
    from app.services import conversion_service

    res = client.post("/projects", data={"title": "이관", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    out = conversion_service.conversion_dir(pid)
    out.mkdir(parents=True, exist_ok=True)
    (out / "job1.json").write_text(json.dumps({"script": sample_script().to_dict(), "characters": {}}), encoding="utf-8")
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, status=JOB_COMPLETED, model="m", effort="medium", result_filename="job1.json"))
    db.commit()
    db.close()
    from app.models.script_version import ScriptVersion
    from app.services import job_numbering
    job_numbering.number_existing_jobs()  # 서버 시작 순서와 같게: 순번 먼저
    conversion_service.migrate_legacy_results()
    assert script_store.load_working(pid) is not None
    db = SessionLocal()
    job = db.query(ConversionJob).filter_by(project_id=pid).one()
    version = db.query(ScriptVersion).filter_by(project_id=pid).one()
    db.close()
    from app.services import work_binding
    db = SessionLocal()
    assert work_binding.view(db, pid).versions == {1: {version.version: "#1"}}  # 변환 #1 → 작업본 1 · v1
    db.close()
    assert job.seq == 1
    assert version.note == "AI 변환 #1 결과 (이전 버전에서 이관)"
