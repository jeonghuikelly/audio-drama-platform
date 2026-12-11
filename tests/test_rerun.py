"""작품 목록의 [재실행] (오디오드라마): 원고는 그대로 두고 작업본·변환 기록·차수 확정·인물표를 지워 원고 분석부터 다시.
하나만 선택 · 오디오북 안 됨 · AI 작업 중 안 됨 · 확정 버전이 있으면 동의 필요."""
from sqlalchemy import func, select

from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_RUNNING, ConversionJob
from app.models.script_version import ScriptVersion
from app.models.work_binding import WorkBinding
from app.services import bible_service, project_files, script_store
from tests.test_bible import confirm_stage, project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_works import two_works  # noqa: F401


def _count(model, pid: int) -> int:
    db = SessionLocal()
    try:
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == pid))
    finally:
        db.close()


def _rerun(client, ids, confirmed=""):
    return client.post("/projects/rerun", data={"project_ids": ids, "rerun_confirmed": confirmed},
                       follow_redirects=False)


def test_rerun_clears_results_and_keeps_manuscript(client, two_works):  # noqa: F811
    pid = two_works
    page = client.get("/").text
    assert "data-rerun-button" in page and 'data-drama="1"' in page
    assert script_store.list_works(pid) == [1, 2] and _count(ConversionJob, pid) == 2
    manuscript = client.get(f"/projects/{pid}/manuscript/download").content

    res = _rerun(client, [pid])
    assert res.status_code == 303
    assert res.headers["location"].startswith(f"/projects/{pid}?rerun=1&works=2&jobs=2")
    assert script_store.list_works(pid) == []
    for model in (ConversionJob, ScriptVersion, WorkBinding, BibleJob):
        assert _count(model, pid) == 0
    assert not project_files.conversion_dir(pid).exists()
    assert not any(p.name.startswith(".deleting-") for p in project_files.root(pid).iterdir())  # 다 지움
    assert client.get(f"/projects/{pid}/manuscript/download").content == manuscript  # 원고는 그대로

    detail = client.get(res.headers["location"]).text
    assert "원고 분석부터 다시 시작합니다" in detail and "작업본 2개, AI 변환 기록 2개" in detail
    assert "원고 업로드 완료" in client.get("/").text
    # 다시 변환하면 작업본 1·변환 #1 부터
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})
    assert script_store.list_works(pid) == [1]


def test_rerun_with_confirmed_needs_consent(client, project_ready):  # noqa: F811
    pid = project_ready  # 1차 확정됨
    assert client.post(f"/projects/{pid}/bible/generate", data={"stage": "1"}, follow_redirects=False).status_code == 303
    assert bible_service.stages_with_bible(pid) == ["1"]
    assert 'data-confirmed="1차"' in client.get("/").text  # 확인창에 '차수 확정 버전(1차)이 삭제됩니다'

    res = _rerun(client, [pid])
    assert res.status_code == 400 and "차수 확정 버전이 있어 재실행하지 않았습니다" in res.text
    assert script_store.list_works(pid) == [1] and _count(ScriptVersion, pid) > 0  # 아무것도 안 지움

    res = _rerun(client, [pid], confirmed="1")
    assert res.status_code == 303 and "stages=1%EC%B0%A8" in res.headers["location"]  # stages=1차
    assert script_store.list_works(pid) == [] and _count(ScriptVersion, pid) == 0 and _count(BibleJob, pid) == 0
    assert bible_service.stages_with_bible(pid) == [] and not project_files.bible_dir(pid).exists()
    assert "차수 확정(1차)" in client.get(res.headers["location"]).text


def test_rerun_needs_exactly_one_drama(client, two_works):  # noqa: F811
    pid = two_works
    res = _rerun(client, [])
    assert res.status_code == 400 and "하나만 선택" in res.text
    res = _rerun(client, [pid, pid + 100])
    assert res.status_code == 400 and "하나만 선택" in res.text
    assert _rerun(client, [9999]).status_code == 404
    assert script_store.list_works(pid) == [1, 2]

    from tests.test_audiobook import _create_audiobook
    _create_audiobook(client)
    book = max(p for p in (1, 2, 3) if client.get(f"/projects/{p}").status_code == 200)
    assert 'data-drama=""' in client.get("/").text
    res = _rerun(client, [book])
    assert res.status_code == 400 and "오디오드라마 작품에만" in res.text


def test_rerun_blocked_during_ai(client, two_works):  # noqa: F811
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=9, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    res = _rerun(client, [pid])
    assert res.status_code == 400 and "AI 작업이 진행 중이라 재실행하지 않았습니다" in res.text
    assert script_store.list_works(pid) == [1, 2]
