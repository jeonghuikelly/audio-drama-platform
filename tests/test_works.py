"""작업본 여러 개: 새 작업본으로 / 고른 작업본에 이어서 변환, 작업본마다 편집·버전·XLSX·업로드·인물표 기준."""
import io
from urllib.parse import unquote

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_COMPLETED, JOB_RUNNING, ConversionJob
from app.models.script_version import ScriptVersion
from app.services import ai_converter, bible_service, conversion_service, script_store
from app.services.ai_converter import Usage
from tests.conftest import DOCX_MIME
from tests.test_ai_converter import _docx, entry
from tests.test_bible import project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_script_editor import sync_jobs  # noqa: F401  (픽스처 재사용)


def fake_model(system, user, schema=None):
    """어느 화를 보냈는지에 맞춰 답하는 가짜 AI (캐시 여부와 상관없이 동작)."""
    if "화: 2. 끝" in user:
        lines = [entry(1, character="성진우", confidence=0.9)]
    else:
        lines = [entry(2, character="김 씨", confidence=0.9)]
    return {"lines": lines, "new_characters": [], "renames": []}, Usage()


@pytest.fixture()
def two_works(client, sync_jobs, monkeypatch):  # noqa: F811
    """작업본 1 = 1화만, 작업본 2 = 새 작업본으로 1~2화."""
    monkeypatch.setattr(ai_converter, "call_model", fake_model)
    res = client.post("/projects", data={"title": "작업본 여러 개", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})  # 첫 변환 → 작업본 1
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 2, "target": "new"})
    return pid


def _titles(pid: int, work: int) -> list[str]:
    return [e.title for e in script_store.load_working(pid, work).script.episodes]


def _jobs(pid: int) -> list[tuple]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid).order_by(ConversionJob.id))
        return [(j.seq, j.work, j.status, j.script_version) for j in rows]
    finally:
        db.close()


def _versions(pid: int, work: int) -> list[int]:
    db = SessionLocal()
    try:
        return [v.version for v in script_store.list_versions(db, pid, work=work)][::-1]
    finally:
        db.close()


def test_new_work_keeps_existing_work(client, two_works, upload_dir):
    pid = two_works
    assert script_store.list_works(pid) == [1, 2]
    assert _titles(pid, 1) == ["1. 시작"]  # 기존 작업본은 그대로
    assert _titles(pid, 2) == ["1. 시작", "2. 끝"]
    assert _jobs(pid) == [(1, 1, JOB_COMPLETED, 1), (2, 2, JOB_COMPLETED, 1)]  # 변환 #2 → 작업본 2 · v1
    assert (upload_dir / str(pid) / "script" / "working.json").exists()  # 작업본 1 은 예전 위치
    assert (upload_dir / str(pid) / "script-2" / "working.json").exists()

    page = client.get(f"/projects/{pid}").text
    assert "최근 작업: 변환 #2" in page and "→ 작업본 <strong>2 · v1</strong>" in page
    assert page.count('class="draft-box work-box"') == 2  # 작업본 수만큼 대본 칸
    assert "작업본 1 · v1" in page and "작업본 2 · v1" in page
    assert "AI 변환 #1 반영" in page and "AI 변환 #2 반영" in page
    # 변환 폼: 마지막 작업본에 이어서가 기본, 새 작업본은 다음 번호
    assert 'name="target" value="2" checked' in page and 'name="target" value="1"' in page
    assert 'name="target" value="new"' in page and "작업본 3 생성" in page
    assert f'/projects/{pid}/script?work=2' in page and f'/projects/{pid}/script.xlsx?work=2' in page


def test_append_to_chosen_work(client, two_works):
    pid = two_works
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "1"})
    assert _titles(pid, 1) == ["1. 시작", "2. 끝"]  # 작업본 1 에 2화 추가
    assert _versions(pid, 1) == [1, 2] and _versions(pid, 2) == [1]  # 작업본 2 는 그대로
    assert _jobs(pid)[-1] == (3, 1, JOB_COMPLETED, 2)
    # 없는 작업본에 이어서 → 거부
    res = client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1, "target": "9"})
    assert res.status_code == 400 and "이어서 변환할 작업본을 찾을 수 없습니다" in res.text


def test_resolve_target(client, two_works):
    pid = two_works
    assert conversion_service.resolve_target(pid, "") == (2, False)  # 비우면 마지막 작업본에 이어서
    assert conversion_service.resolve_target(pid, "1") == (1, False)
    assert conversion_service.resolve_target(pid, "new") == (3, True)
    for bad in ("9", "abc", "0"):
        with pytest.raises(conversion_service.ConversionStartError):
            conversion_service.resolve_target(pid, bad)
    assert conversion_service.resolve_target(999, "") == (1, True)  # 작업본이 없으면 작업본 1 새로


def test_edit_and_versions_are_per_work(client, two_works):
    pid = two_works
    lines = client.get(f"/api/projects/{pid}/script/episodes/0?work=2").json()["lines"]
    lines[0]["note"] = "작업본 2 에서만 고침"
    res = client.put(f"/api/projects/{pid}/script/episodes/0?work=2", json={"lines": lines})
    assert res.status_code == 200
    assert script_store.load_working(pid, 2).script.episodes[0].lines[0].note == "작업본 2 에서만 고침"
    assert script_store.load_working(pid, 1).script.episodes[0].lines[0].note != "작업본 2 에서만 고침"

    # 마지막 버전(v1) 이후 고침 → '+ 수정'
    page = client.get(f"/projects/{pid}").text
    assert "v1 저장 이후 고친 내용이 있습니다" in page and "+ 수정" in page
    editor = client.get(f"/projects/{pid}/script?work=2").text
    assert "대본 검증·수정 — 작업본 2 · v1" in editor and "+ 수정" in editor
    assert f'/projects/{pid}/script/versions?work=2' in editor and '"work": 2' in editor
    assert "작업본 1</a>" in editor  # 작업본 바꾸기 링크

    # 버전으로 저장 → 작업본 2 만 v2
    res = client.post(f"/projects/{pid}/script/versions?work=2", data={"note": "2번 검수"}, follow_redirects=False)
    assert res.status_code == 303 and "work=2" in res.headers["location"]
    assert _versions(pid, 2) == [1, 2] and _versions(pid, 1) == [1]
    page = client.get(f"/projects/{pid}").text
    assert "작업본 2 · v2" in page and "2번 검수" in page and "v1 저장 이후 고친 내용이 있습니다" not in page

    # 되돌리기: 다른 작업본의 버전은 쓸 수 없음
    db = SessionLocal()
    v1_of_work1 = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid, ScriptVersion.work == 1)).first()
    db.close()
    res = client.post(f"/projects/{pid}/script/versions/{v1_of_work1.id}/restore?work=2", follow_redirects=False)
    assert "error=" in res.headers["location"] and _versions(pid, 2) == [1, 2]

    # 없는 작업본
    assert client.get(f"/projects/{pid}/script?work=9").status_code == 404
    assert client.get(f"/api/projects/{pid}/script/episodes/0?work=9").status_code == 404


def test_xlsx_and_upload_per_work(client, two_works):
    pid = two_works
    res = client.get(f"/projects/{pid}/script.xlsx?work=2")
    assert res.status_code == 200 and "작업본2" in unquote(res.headers["content-disposition"])
    sheet_text = " ".join(str(c.value) for row in load_workbook(io.BytesIO(res.content)).active.iter_rows()
                          for c in row if c.value)
    assert "2. 끝" in sheet_text
    one = unquote(client.get(f"/projects/{pid}/script.xlsx").headers["content-disposition"])
    assert "작업본 여러 개 SCver1_" in one and "작업본1" not in one  # 작업본 1 은 예전 파일명 그대로

    # 작업본 2 의 XLSX 를 그대로 다시 올림 → 작업본 2 에만 반영
    preview = client.post(f"/projects/{pid}/script/upload?work=2",
                          files={"file": ("작업본2.xlsx", res.content, "application/octet-stream")})
    assert preview.status_code == 200 and "작업본 2" in preview.text
    assert f"/projects/{pid}/script/upload/apply?work=2" in preview.text
    applied = client.post(f"/projects/{pid}/script/upload/apply?work=2", follow_redirects=False)
    assert "work=2" in applied.headers["location"]
    assert _versions(pid, 2) == [1, 2, 3] and _versions(pid, 1) == [1]  # 자동 백업 v2 + 업로드 v3

    # 없는 작업본 번호로 올려도 새 작업본이 생기지 않음
    bad = client.post(f"/projects/{pid}/script/upload?work=7",
                      files={"file": ("x.xlsx", res.content, "application/octet-stream")})
    assert bad.status_code == 404 and script_store.list_works(pid) == [1, 2]


def test_overwrite_check_only_for_target_work(client, two_works):
    pid = two_works
    lines = client.get(f"/api/projects/{pid}/script/episodes/0").json()["lines"]
    client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": lines})  # 작업본 1 의 1화 직접 수정
    res = client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1, "target": "1"})
    assert res.status_code == 400 and "작업본 1에서 직접 수정한 화" in res.text
    # 새 작업본으로는 덮어쓸 것이 없으므로 바로 진행
    res = client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1, "target": "new"},
                      follow_redirects=False)
    assert res.status_code == 303 and script_store.list_works(pid) == [1, 2, 3]
    assert "1. 시작" in script_store.load_working(pid, 1).edited_episodes  # 작업본 1 은 그대로


def test_converting_locks_only_target_work(client, two_works):
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=9, work=2, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    lines = client.get(f"/api/projects/{pid}/script/episodes/0?work=2").json()["lines"]
    assert client.put(f"/api/projects/{pid}/script/episodes/0?work=2", json={"lines": lines}).status_code == 409
    lines = client.get(f"/api/projects/{pid}/script/episodes/0").json()["lines"]
    assert client.put(f"/api/projects/{pid}/script/episodes/0", json={"lines": lines}).status_code == 200


def test_bible_uses_chosen_work(client, project_ready):  # noqa: F811
    pid = project_ready
    db = SessionLocal()
    work1 = script_store.load_working(pid, 1)
    script_store.merge_ai_result(db, pid, work1.script, [e.title for e in work1.script.episodes], {},
                                 note="복사", work=2)
    db.close()
    page = client.get(f"/projects/{pid}").text
    assert '<select name="work">' in page and "작업본 2 (화 3개)" in page  # 기준 작업본 고르기 (기본: 마지막)

    client.post(f"/projects/{pid}/bible/generate", data={"work": "1"})
    db = SessionLocal()
    job = db.scalars(select(BibleJob).where(BibleJob.project_id == pid)).one()
    db.close()
    assert job.work == 1
    assert "작업본 1 기준" in client.get(f"/projects/{pid}").text
    with pytest.raises(bible_service.BibleStartError):
        db = SessionLocal()
        try:
            from app.models.project import Project
            bible_service.start_generation(db, db.get(Project, pid), confirm_overwrite=True, work=9)
        finally:
            db.close()


# ------------------------------------------------------------- 변환 기록 + 반영 (끝난 변환 결과를 고른 작업본에)


def test_history_keeps_previous_jobs_and_apply_to_new_work(client, two_works):
    pid = two_works
    page = client.get(f"/projects/{pid}").text
    assert "<strong>변환 기록</strong> 2건" in page  # 새 변환을 해도 이전 변환이 목록에 남음
    assert "<td><strong>#1</strong></td>" in page and "<td><strong>#2</strong></td>" in page
    assert f'action="/projects/{pid}/convert/1/apply"' in page

    res = client.post(f"/projects/{pid}/convert/1/apply", data={"target": "new"}, follow_redirects=False)
    assert res.status_code == 303 and "applied=1&work=3&v=1" in res.headers["location"]
    assert script_store.list_works(pid) == [1, 2, 3] and _titles(pid, 3) == ["1. 시작"]
    db = SessionLocal()
    note = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid, ScriptVersion.work == 3)).one().note
    db.close()
    assert note == "AI 변환 #1 결과 반영 (1. 시작)"

    page = client.get(res.headers["location"]).text
    assert "변환 #1 결과를 작업본 3 · v1 에 반영했습니다." in page
    assert "작업본 1 · v1, 작업본 3 · v1" in page  # 변환 #1 이 들어간 곳 모두
    assert "작업본 3 · v1" in page and page.count("AI 변환 #1 반영") >= 2  # 작업본 1·3 의 v1 모두 변환 #1 결과
    assert _jobs(pid) == [(1, 1, JOB_COMPLETED, 1), (2, 2, JOB_COMPLETED, 1)]  # AI 를 다시 부르지 않음 (새 변환 없음)


def test_apply_into_existing_work_and_overwrite_check(client, two_works):
    pid = two_works
    res = client.post(f"/projects/{pid}/convert/2/apply", data={"target": "1"}, follow_redirects=False)
    assert res.status_code == 303
    assert _titles(pid, 1) == ["1. 시작", "2. 끝"] and _versions(pid, 1) == [1, 2]  # 작업본 1 에 2화 추가

    lines = client.get(f"/api/projects/{pid}/script/episodes/1").json()["lines"]
    client.put(f"/api/projects/{pid}/script/episodes/1", json={"lines": lines})  # 작업본 1 의 2화 직접 수정
    res = client.post(f"/projects/{pid}/convert/2/apply", data={"target": "1"})
    assert res.status_code == 400 and "작업본 1에서 직접 수정한 화가 변환 #2 결과에 있습니다: 2. 끝" in res.text
    res = client.post(f"/projects/{pid}/convert/2/apply", data={"target": "1", "confirm_overwrite": "1"},
                      follow_redirects=False)
    assert res.status_code == 303 and _versions(pid, 1) == [1, 2, 3, 4]  # 덮어쓰기 직전 자동 백업 v3 + 반영 v4
    assert "2. 끝" not in script_store.load_working(pid, 1).edited_episodes


def test_apply_rejects_failed_missing_or_busy(client, two_works):
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=3, work=1, status="failed", model="m", effort="medium", error="한도 초과"))
    db.commit()
    db.close()
    page = client.get(f"/projects/{pid}").text
    assert f'action="/projects/{pid}/convert/3/apply"' not in page  # 결과가 없는 변환에는 반영 버튼이 없음
    res = client.post(f"/projects/{pid}/convert/3/apply", data={"target": "new"})
    assert res.status_code == 400 and "변환 #3 에는 반영할 결과가 없습니다" in res.text
    res = client.post(f"/projects/{pid}/convert/99/apply", data={"target": "new"})
    assert res.status_code == 400 and "변환 기록을 찾을 수 없습니다" in res.text

    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=4, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/1/apply", data={"target": "new"})
    assert res.status_code == 400 and "AI 변환이 진행 중입니다" in res.text
    assert 'class="apply-form"' not in client.get(f"/projects/{pid}").text  # 진행 중에는 반영 버튼을 숨김
    assert script_store.list_works(pid) == [1, 2]
