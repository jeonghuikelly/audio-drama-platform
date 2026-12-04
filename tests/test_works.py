"""작업본 여러 개: 새 작업본으로 / 고른 작업본에 이어서 변환, 작업본마다 편집·버전·XLSX·업로드·인물표 기준,
변환 기록에서 체크한 변환 반영·기록 삭제(결과가 들어간 작업본도 함께)."""
import io
import re
from urllib.parse import unquote

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_COMPLETED, JOB_RUNNING, ConversionJob
from app.models.script_version import ScriptVersion
from app.services import ai_converter, bible_service, conversion_service, project_files, script_store, work_binding
from app.services.ai_converter import Usage
from tests.conftest import DOCX_MIME
from tests.test_ai_converter import _docx, entry
from tests.test_bible import confirm_stage, project_ready  # noqa: F401  (픽스처 재사용)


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


def bound_version(pid: int, seq: int, work: int) -> int | None:
    """변환 #seq 결과가 작업본 work 에 들어간 마지막 버전 (작업본 묶임으로 확인, 없으면 None)"""
    db = SessionLocal()
    try:
        labels = work_binding.view(db, pid).versions.get(work, {})
    finally:
        db.close()
    found = [v for v, label in labels.items() if f"#{seq}" in label.split(", ")]
    return max(found) if found else None


def _titles(pid: int, work: int) -> list[str]:
    return [e.title for e in script_store.load_working(pid, work).script.episodes]


def _jobs(pid: int) -> list[tuple]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid).order_by(ConversionJob.id))
        rows = list(rows)
    finally:
        db.close()
    return [(j.seq, j.work, j.status, bound_version(pid, j.seq, j.work)) for j in rows]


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
    assert "변환 #2 · 1~2화</strong>" in page and "<strong>작업본 2</strong></a>에 반영" in page
    assert page.count('class="draft-box work-box"') == 2  # 작업본 수만큼 대본 칸
    # 작업본 칸 제목은 변환 번호·범위 (버전 번호는 접힌 버전 목록에)
    assert '<strong class="work-title">작업본 1 · 변환 #1 (1화) 반영</strong>' in page
    assert '<strong class="work-title">작업본 2 · 변환 #2 (1~2화) 반영</strong>' in page
    assert "v1 · 변환 #1 반영" in page and "v1 · 변환 #2 반영" in page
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
    assert "마지막 저장(v1) 이후 고친 내용이 있습니다" in page and "+ 수정" in page
    editor = client.get(f"/projects/{pid}/script?work=2").text
    assert "대본 검증·수정 — 작업본 2 · 변환 #2 (1~2화) 반영" in editor and "+ 수정" in editor
    assert "마지막 저장 v1" in editor
    assert f'/projects/{pid}/script/versions?work=2' in editor and '"work": 2' in editor
    assert "작업본 1</a>" in editor  # 작업본 바꾸기 링크

    # 버전으로 저장 → 작업본 2 만 v2
    res = client.post(f"/projects/{pid}/script/versions?work=2", data={"note": "2번 검수"}, follow_redirects=False)
    assert res.status_code == 303 and "work=2" in res.headers["location"]
    assert _versions(pid, 2) == [1, 2] and _versions(pid, 1) == [1]
    page = client.get(f"/projects/{pid}").text
    assert "마지막 v2" in page and "v2 · 웹 편집 저장 (2번 검수)" in page
    assert "이후 고친 내용이 있습니다" not in page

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


def test_bible_uses_whole_project_script(client, project_ready, monkeypatch):  # noqa: F811
    """인물표·장소표는 작품 단위: 차수 확정 때 모든 작업본의 화를 모은 작품 전체 대본 기준 (같은 화는 최근에 고친 작업본)."""
    pid = project_ready  # 작업본 1 = 1. 시작, 2. 끝, 외전 1. 과거
    work1 = script_store.load_working(pid, 1)
    order = [e.title for e in work1.script.episodes]
    from app.models.script import Script
    newer = Script("t", [work1.script.episodes[1]])  # 작업본 2 = '2. 끝' 만 (나중에 만듦 → 이 화는 작업본 2 것)
    db = SessionLocal()
    script_store.merge_ai_result(db, pid, newer, order, {"새 배역": {"description": "작업본 2"}}, note="2", work=2)
    db.close()
    ws2 = script_store.load_working(pid, 2)
    ws2.updated_at = "2999-01-01T00:00:00"  # 확실히 더 최근
    path = project_files.work_dir(pid, 2) / "working.json"
    path.write_text(__import__("json").dumps(ws2.to_dict(), ensure_ascii=False), encoding="utf-8")

    combined = script_store.combined_script(pid, "설정 작품", order)
    assert [e.title for e in combined.script.episodes] == order  # 원고 순서
    assert combined.sources == {"1. 시작": 1, "2. 끝": 2, "외전 1. 과거": 1}
    assert "새 배역" in combined.characters

    page = client.get(f"/projects/{pid}").text
    assert '<select name="work">' not in page  # 작업본 고르기 없음
    assert "작업본 2에서" not in page  # 1차 확정 뒤에 만든 작업본 2는 아직 1차 확정 대본에 없음
    confirm_stage(client, pid, "1")  # 1차 다시 확정 → 작업본 2 포함
    page = client.get(f"/projects/{pid}").text
    assert "1차 확정 대본 화 3개" in page and "작업본 1에서 2개 · 작업본 2에서 1개" in page
    ws1 = script_store.load_working(pid, 1)  # 확정 뒤에 고친 내용은 인물표에 들어가지 않음
    ws1.characters["확정 뒤 배역"] = {"description": "x"}
    script_store.save_working(pid, ws1, 1)

    seen = {}
    real = bible_service.bible_generator.generate

    def spy(title, script, manuscript, registry, **kw):
        seen["titles"] = [e.title for e in script.episodes]
        seen["registry"] = registry
        return real(title, script, manuscript, registry, **kw)

    monkeypatch.setattr(bible_service.bible_generator, "generate", spy)
    client.post(f"/projects/{pid}/bible/generate", data={"work": "1"})  # 예전 형식의 work 는 무시
    assert seen["titles"] == order and "새 배역" in seen["registry"] and "확정 뒤 배역" not in seen["registry"]
    db = SessionLocal()
    job = db.scalars(select(BibleJob).where(BibleJob.project_id == pid)).one()
    db.close()
    assert job.work == bible_service.WORK_ALL and job.stage == "1" and job.status == "completed"
    page = client.get(f"/projects/{pid}").text
    assert "1차 확정 대본 기준" in page and "다시 확정했습니다" not in page
    confirm_stage(client, pid, "1")
    assert "만든 뒤 1차를 다시 확정했습니다" in client.get(f"/projects/{pid}").text


# ------------------------------------------------------------- 변환 기록: 체크한 변환 반영 / 기록 삭제


def _apply(client, pid, seqs, target, **extra):
    return client.post(f"/projects/{pid}/convert/apply", data={"seqs": seqs, "target": target, **extra},
                       follow_redirects=False)


def _job_row(pid: int, seq: int) -> ConversionJob:
    db = SessionLocal()
    try:
        return db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid, ConversionJob.seq == seq)
                          .order_by(ConversionJob.id.desc())).first()  # 번호를 다시 쓰면 같은 번호의 삭제된 행이 있음
    finally:
        db.close()


def test_history_keeps_previous_jobs_and_apply_to_new_work(client, two_works):
    pid = two_works
    page = client.get(f"/projects/{pid}").text
    assert "<strong>변환 기록</strong> 2건" in page  # 새 변환을 해도 이전 변환이 목록에 남음
    assert "<td><strong>#1</strong></td>" in page and "<td><strong>#2</strong></td>" in page
    assert 'name="seqs" value="1"' in page and 'name="seqs" value="2"' in page
    assert f'action="/projects/{pid}/convert/apply"' in page and f'formaction="/projects/{pid}/convert/delete"' in page

    res = _apply(client, pid, ["1"], "new")
    assert res.status_code == 303 and "applied=1&work=3&v=1" in res.headers["location"]
    assert script_store.list_works(pid) == [1, 2, 3] and _titles(pid, 3) == ["1. 시작"]
    db = SessionLocal()
    note = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid, ScriptVersion.work == 3)).one().note
    db.close()
    assert note == "AI 변환 #1 결과 반영 (1. 시작)"

    page = client.get(res.headers["location"]).text
    assert "변환 #1 결과를 작업본 3에 반영했습니다. (버전 v1 로 저장)" in page
    assert '<a href="#work-1">작업본 1</a>, <a href="#work-3">작업본 3</a>' in page  # 변환 #1 이 들어간 곳 모두
    assert '<strong class="work-title">작업본 3 · 변환 #1 (1화) 반영</strong>' in page
    assert _jobs(pid) == [(1, 1, JOB_COMPLETED, 1), (2, 2, JOB_COMPLETED, 1)]  # AI 를 다시 부르지 않음


def test_apply_several_jobs_as_one_version(client, two_works):
    """여러 변환을 골라 한 번에 반영: 버전 1개, 같은 화는 나중 변환 결과."""
    pid = two_works
    res = _apply(client, pid, ["1", "2"], "new")
    assert "applied=1,2&work=3&v=1" in res.headers["location"]
    assert _titles(pid, 3) == ["1. 시작", "2. 끝"] and _versions(pid, 3) == [1]
    db = SessionLocal()
    note = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid, ScriptVersion.work == 3)).one().note
    db.close()
    assert note == "AI 변환 #1, #2 결과 반영 (1. 시작, 2. 끝)"
    page = client.get(res.headers["location"]).text
    assert "변환 #1, #2 결과를 작업본 3에 반영했습니다. (버전 v1 로 저장)" in page
    assert '<strong class="work-title">작업본 3 · 변환 #1 (1화), #2 (1~2화) 반영</strong>' in page  # 작업본 3 칸
    assert '<a href="#work-1">작업본 1</a>, <a href="#work-3">작업본 3</a>' in page
    assert '<a href="#work-2">작업본 2</a>, <a href="#work-3">작업본 3</a>' in page


def test_apply_into_existing_work_and_overwrite_check(client, two_works):
    pid = two_works
    res = _apply(client, pid, ["2"], "1")
    assert res.status_code == 303
    assert _titles(pid, 1) == ["1. 시작", "2. 끝"] and _versions(pid, 1) == [1, 2]  # 작업본 1 에 2화 추가

    lines = client.get(f"/api/projects/{pid}/script/episodes/1").json()["lines"]
    client.put(f"/api/projects/{pid}/script/episodes/1", json={"lines": lines})  # 작업본 1 의 2화 직접 수정
    res = _apply(client, pid, ["2"], "1")
    assert res.status_code == 400 and "작업본 1에서 직접 수정한 화가 변환 #2 결과에 있습니다: 2. 끝" in res.text
    res = _apply(client, pid, ["2"], "1", confirm_overwrite="1")
    assert res.status_code == 303 and _versions(pid, 1) == [1, 2, 3, 4]  # 덮어쓰기 직전 자동 백업 v3 + 반영 v4
    assert "2. 끝" not in script_store.load_working(pid, 1).edited_episodes


def test_apply_skips_or_rejects_jobs_without_result(client, two_works):
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=3, work=1, status="failed", model="m", effort="medium", error="한도 초과"))
    db.commit()
    db.close()
    page = client.get(f"/projects/{pid}").text
    assert re.search(r'name="seqs" value="3"\s+data-has-result="0"', page) and "(반영할 결과 없음)" in page

    res = _apply(client, pid, ["1", "3"], "new")  # 결과가 있는 #1 만 반영
    assert "applied=1&work=3&v=1&skipped=3" in res.headers["location"]
    assert "변환 #3 은(는) 반영할 결과가 없어 건너뛰었습니다." in client.get(res.headers["location"]).text
    res = _apply(client, pid, ["3"], "new")
    assert res.status_code == 400 and "고른 변환(#3)에는 반영할 결과가 없습니다" in res.text
    res = _apply(client, pid, [], "new")
    assert res.status_code == 400 and "반영할 변환을 선택해 주세요" in res.text
    res = _apply(client, pid, ["99"], "new")
    assert res.status_code == 400 and "변환 기록을 찾을 수 없습니다" in res.text

    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=4, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    res = _apply(client, pid, ["1"], "new")
    assert res.status_code == 400 and "AI 변환이 진행 중입니다" in res.text
    page = client.get(f"/projects/{pid}").text
    assert 'data-locked="1"' in page  # 진행 중에는 [반영] 잠금
    assert 'name="seqs" value="4"' in page and "진행 중인 변환은 고를 수 없습니다" in page
    assert script_store.list_works(pid) == [1, 2, 3]


def test_delete_job_records_with_its_work(client, two_works, upload_dir):
    """변환 #2 (→ 작업본 2) 기록을 지우면 작업본 2 도 통째로 지워진다. 작업본 1 과 캐시는 그대로."""
    pid = two_works
    result_file = project_files.conversion_dir(pid) / _job_row(pid, 2).result_filename
    cache_files = list((project_files.conversion_dir(pid) / "cache").glob("*.json"))
    assert result_file.exists() and cache_files
    page = client.get(f"/projects/{pid}").text
    # 확인 창에서 함께 지울 작업본·기록을 보여주기 위한 정보 (서버가 변환마다 계산)
    assert 'data-groups=\'{"1": {"jobs": [1], "works": [1]}, "2": {"jobs": [2], "works": [2]}}\'' in page

    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]}, follow_redirects=False)
    assert res.status_code == 303
    assert "jobs_deleted=2&works_deleted=2" in res.headers["location"]
    page = client.get(res.headers["location"]).text
    assert "변환 기록 #2 을(를) 삭제했습니다. 결과가 들어간 작업본 2도 함께 삭제했습니다." in page
    assert "<strong>변환 기록</strong> 1건" in page and "<td><strong>#2</strong></td>" not in page
    assert "변환 #1 · 1화</strong>" in page  # 남은 기록 중 가장 최근
    assert not result_file.exists()  # 저장된 AI 결과는 지움
    assert all(f.exists() for f in cache_files)  # 캐시는 그대로 (다시 변환할 때 비용 절약)
    assert script_store.list_works(pid) == [1]  # 작업본 2 삭제, 작업본 1 은 그대로
    assert not project_files.work_dir(pid, 2).exists()
    assert not list((upload_dir / str(pid)).glob(".deleting-*"))  # 옮겨 둔 폴더도 지움
    assert _versions(pid, 2) == [] and _versions(pid, 1) == [1]
    assert _titles(pid, 1) == ["1. 시작"]
    job = _job_row(pid, 2)
    assert job.deleted and job.result_filename is None  # 번호가 다시 쓰이지 않도록 행은 남김

    res = _apply(client, pid, ["2"], "new")  # 지운 기록은 반영할 수 없음
    assert res.status_code == 400 and "변환 기록을 찾을 수 없습니다" in res.text
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1, "target": "new"})
    assert [s for s, *_ in _jobs(pid)] == [1, 2, 2]  # 새 변환은 남은 기록의 마지막 번호(#1) + 1 = #2
    assert script_store.list_works(pid) == [1, 2]  # 빈 번호 2 로 새 작업본
    assert _versions(pid, 2) == [1]  # 지운 작업본 2 의 버전과 섞이지 않고 v1 부터
    page = client.get(f"/projects/{pid}").text
    assert '<strong class="work-title">작업본 2 · 변환 #2 (1화) 반영</strong>' in page  # 지운 #2 와 섞이지 않음
    assert "<strong>변환 기록</strong> 2건" in page


def test_delete_cascades_to_other_records_and_works(client, two_works):
    """작업본 1 에 #1·#3 이 있고, #1 을 새 작업본 3 에도 반영 → #3 을 지우면 작업본 1·3 과 #1 도 함께 지워진다."""
    pid = two_works
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "1"})  # #3 → 작업본 1
    assert _apply(client, pid, ["1"], "new").status_code == 303  # #1 → 작업본 3
    assert script_store.list_works(pid) == [1, 2, 3]
    db = SessionLocal()
    try:
        bindings = work_binding.view(db, pid)
    finally:
        db.close()
    assert bindings.job_works == {1: [1, 3], 2: [2], 3: [1]}
    assert bindings.groups == {1: {"jobs": [1, 3], "works": [1, 3]}, 2: {"jobs": [2], "works": [2]},
                               3: {"jobs": [1, 3], "works": [1, 3]}}

    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]}, follow_redirects=False)
    assert "jobs_deleted=1,3&jobs_extra=1&works_deleted=1,3" in res.headers["location"]
    page = client.get(res.headers["location"]).text
    assert "결과가 들어간 작업본 1, 3도 함께 삭제했습니다. (같은 작업본의 변환 기록 #1 포함)" in page
    assert script_store.list_works(pid) == [2]  # 작업본 2 (#2) 만 남음
    assert _job_row(pid, 1).deleted and _job_row(pid, 3).deleted and not _job_row(pid, 2).deleted


def test_failed_job_deletes_only_record_but_goes_with_its_work(client, two_works):
    """결과가 들어가지 않은 (실패한) 변환은 기록만 지운다. 그 변환이 넣으려던 작업본을 지우면 함께 지워진다."""
    pid = two_works
    db = SessionLocal()
    db.add_all([ConversionJob(project_id=pid, seq=3, work=1, status="failed", model="m", effort="medium"),
                ConversionJob(project_id=pid, seq=4, work=2, status="failed", model="m", effort="medium")])
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]}, follow_redirects=False)
    assert "jobs_deleted=3" in res.headers["location"] and "works_deleted" not in res.headers["location"]
    assert script_store.list_works(pid) == [1, 2]
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]}, follow_redirects=False)
    assert "jobs_deleted=2,4&jobs_extra=4&works_deleted=2" in res.headers["location"]
    assert script_store.list_works(pid) == [1]


def test_delete_all_works_resets_status(client, two_works):
    pid = two_works
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["1", "2"]}, follow_redirects=False)
    assert "works_deleted=1,2" in res.headers["location"]
    assert script_store.list_works(pid) == []
    page = client.get(f"/projects/{pid}").text
    assert "원고 업로드 완료" in page  # 작업본이 없으면 'AI 대본 완료' 가 아님
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})  # 다시 변환하면 작업본 1 부터
    assert script_store.list_works(pid) == [1] and _versions(pid, 1) == [1]


def test_delete_skips_running_job_and_requires_selection(client, two_works):
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=3, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2", "3"]}, follow_redirects=False)
    assert "jobs_deleted=2&works_deleted=2&jobs_busy=3" in res.headers["location"]
    assert "진행 중인 변환 #3 은(는) 삭제하지 않았습니다." in client.get(res.headers["location"]).text
    assert not _job_row(pid, 3).deleted
    # 작업본 1 은 진행 중인 #3 이 결과를 넣을 곳 → #1 을 지우면 작업본 1 을 지워야 하므로 아무것도 지우지 않음
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["1"]}, follow_redirects=False)
    assert res.status_code == 400 and "진행 중인 변환 #3 이(가) 함께 지울 작업본(1)을 쓰고 있어" in res.text
    assert not _job_row(pid, 1).deleted and script_store.list_works(pid) == [1]
    res = client.post(f"/projects/{pid}/convert/delete", data={}, follow_redirects=False)
    assert "jobs_none=1" in res.headers["location"]
    assert "변환 기록을 선택해 주세요." in client.get(res.headers["location"]).text


def test_delete_blocked_while_bible_uses_work(client, two_works):
    pid = two_works
    db = SessionLocal()
    db.add(BibleJob(project_id=pid, seq=1, work=2, status="running", model="m", effort="medium"))
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]}, follow_redirects=False)
    assert res.status_code == 400 and "인물표·장소표를 생성하는 중이라 작업본을 삭제하지 않았습니다" in res.text
    assert script_store.list_works(pid) == [1, 2]
    db = SessionLocal()
    job = db.scalars(select(BibleJob).where(BibleJob.project_id == pid)).one()
    job.work = bible_service.WORK_ALL  # 지금 방식: 작품 전체 대본 기준 → 어느 작업본도 삭제하지 않음
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["1"]}, follow_redirects=False)
    assert res.status_code == 400 and script_store.list_works(pid) == [1, 2]
    # 결과가 없는(작업본과 묶이지 않은) 기록 삭제는 막지 않음
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=3, work=1, status="failed", model="m", effort="medium"))
    db.commit()
    db.close()
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]}, follow_redirects=False)
    assert res.status_code == 303


def test_startup_purges_works_whose_records_were_deleted(client, two_works, upload_dir):
    """예전 방식(기록만 삭제)으로 지운 기록의 작업본은 서버 시작 때 정리. 변환 없이 만든 작업본은 그대로."""
    pid = two_works
    db = SessionLocal()
    job = db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid, ConversionJob.seq == 2)).one()
    job.deleted = True  # 예전 방식: 기록만 지움
    db.add(ConversionJob(project_id=pid, seq=3, work=2, status="failed", model="m", effort="medium"))
    db.commit()
    db.close()
    other = project_files.work_dir(pid, 3)  # 변환 기록과 묶이지 않은 작업본 (예: 직접 만든 것)
    other.mkdir(parents=True)
    (other / "working.json").write_text((project_files.work_dir(pid, 1) / "working.json").read_text(encoding="utf-8"),
                                        encoding="utf-8")
    (upload_dir / str(pid) / ".deleting-script-9-abcd").mkdir()  # 지우다 남은 폴더

    work_binding.purge_orphans()
    project_files.purge_leftovers()
    assert script_store.list_works(pid) == [1, 3]
    assert _versions(pid, 2) == [] and _job_row(pid, 3).deleted  # 작업본 2 에 넣으려던 실패 기록도 함께
    assert not list((upload_dir / str(pid)).glob(".deleting-*"))
    work_binding.purge_orphans()  # 두 번 불러도 그대로
    assert script_store.list_works(pid) == [1, 3]


def test_numbering_after_delete_restarts_or_continues(client, two_works):
    """기록을 지운 뒤 새 변환 번호: 남은 기록이 없으면 #1 부터, 있으면 남은 기록의 마지막 번호 + 1."""
    pid = two_works
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "new"})  # #3 → 작업본 3
    client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]})
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "new"})
    assert _job_row(pid, 3).deleted is False  # 지운 #3 다음이 아니라 남은 마지막 #2 + 1 = #3 (다시 씀)

    client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["1", "2", "3"]})  # 모두 삭제
    assert script_store.list_works(pid) == []
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 2})
    live = [s for s, *_ in _jobs(pid)]
    assert live[-1] == 1  # 남은 기록이 없으면 #1 부터 다시
    page = client.get(f"/projects/{pid}").text
    assert "변환 #1 · 1~2화</strong>" in page and "<strong>변환 기록</strong> 1건" in page
    assert '<strong class="work-title">작업본 1 · 변환 #1 (1~2화) 반영</strong>' in page
