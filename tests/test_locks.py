"""잠금 규칙표 (ai_job.RULES · blocking): 진행 중인 AI 작업이 있을 때 어떤 행동을 막는지, 작품 상태 계산."""
import pytest

from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_CANCELLING, JOB_COMPLETED, JOB_FAILED, JOB_QUEUED, JOB_RUNNING, ConversionJob
from app.services import ai_job, bible_service, conversion_service, script_store  # noqa: F401  (두 작업 종류 등록)
from tests.test_bible import project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_works import two_works  # noqa: F401  (픽스처 재사용)

# 행동 → (변환 중일 때, 인물표 생성 중일 때). 'work' = 그 작업본으로 변환 중일 때만 막음, None = 막지 않음
EXPECTED = {
    "convert_start": ("project", "project"),
    "convert_apply": ("project", "project"),
    "bible_start": ("project", "project"),
    "bible_save": (None, "project"),
    "script_save": ("work", None),
    "script_rename": ("work", None),
    "script_restore": ("work", None),
    "script_upload": ("work", None),
    "manuscript_replace": ("project", "project"),
    "project_delete": ("project", "project"),
    "project_rerun": ("project", "project"),
    "stage_unconfirm": ("project", "project"),
    "stage_confirm": ("project", "project"),
}


def _add(job) -> None:
    db = SessionLocal()
    db.add(job)
    db.commit()
    db.close()


def _blocking(project_id: int, action: str, work: int | None = None) -> str | None:
    db = SessionLocal()
    try:
        return ai_job.blocking(db, project_id, action, work)
    finally:
        db.close()


def test_rule_table_is_complete():
    assert set(ai_job.RULES) == set(EXPECTED)


@pytest.mark.parametrize("action", sorted(EXPECTED))
@pytest.mark.parametrize("status", [JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING])
def test_conversion_in_progress(client, action, status):
    _add(ConversionJob(project_id=1, seq=1, work=2, status=status, model="m", effort="medium"))
    expect = EXPECTED[action][0]
    other_project = _blocking(2, action, work=2)
    same_work, other_work = _blocking(1, action, work=2), _blocking(1, action, work=1)
    assert other_project is None  # 다른 작품은 상관없음
    if expect is None:
        assert same_work is None and other_work is None
    elif expect == "work":
        assert same_work and other_work is None  # 다른 작업본은 그대로 편집 가능
    else:
        assert same_work and other_work


@pytest.mark.parametrize("action", sorted(EXPECTED))
def test_bible_generation_in_progress(client, action):
    _add(BibleJob(project_id=1, seq=1, work=0, status=JOB_RUNNING, model="m", effort="medium"))
    expect = EXPECTED[action][1]
    got = _blocking(1, action, work=1)
    assert bool(got) == (expect is not None)


@pytest.mark.parametrize("status", [JOB_COMPLETED, JOB_FAILED, "cancelled"])
def test_finished_jobs_do_not_block(client, status):
    _add(ConversionJob(project_id=1, seq=1, work=1, status=status, model="m", effort="medium"))
    _add(BibleJob(project_id=1, seq=1, work=0, status=status, model="m", effort="medium"))
    assert all(_blocking(1, action, work=1) is None for action in EXPECTED)


def test_messages_match_previous_wording(client):
    _add(ConversionJob(project_id=1, seq=1, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    assert _blocking(1, "convert_start") == "이미 변환이 진행 중입니다."
    assert _blocking(1, "script_rename", work=1) == "AI 변환 중에는 배역을 바꿀 수 없습니다."
    assert _blocking(1, "manuscript_replace").startswith("AI 작업이 진행 중이라 원고를 교체할 수 없습니다.")


def test_upload_apply_blocked_if_conversion_started_after_preview(client, two_works):  # noqa: F811
    """XLSX 미리보기 → 그 사이 같은 작업본으로 변환 시작 → [적용] 은 막힘 (예전에는 확인하지 않던 빈틈)."""
    pid = two_works
    xlsx = client.get(f"/projects/{pid}/script.xlsx?work=2").content
    preview = client.post(f"/projects/{pid}/script/upload?work=2",
                          files={"file": ("작업본2.xlsx", xlsx, "application/octet-stream")})
    assert preview.status_code == 200
    _add(ConversionJob(project_id=pid, seq=3, work=2, status=JOB_RUNNING, model="m", effort="medium"))
    res = client.post(f"/projects/{pid}/script/upload/apply?work=2", follow_redirects=False)
    assert res.status_code == 303 and "error=" in res.headers["location"]
    db = SessionLocal()
    try:
        assert [v.version for v in script_store.list_versions(db, pid, work=2)] == [1]  # 덮어쓰지 않음
    finally:
        db.close()


def _status(pid: int) -> str:
    from app.services import project_service
    db = SessionLocal()
    try:
        from app.models.project import Project
        return project_service.status(db, db.get(Project, pid))
    finally:
        db.close()


def test_project_status_is_computed(client, two_works):  # noqa: F811
    """작품 상태는 저장하지 않고 계산: 원고·진행 중인 변환·작업본·마지막 변환."""
    from tests.conftest import DOCX_MIME
    from tests.test_ai_converter import _docx
    pid = two_works
    assert _status(pid) == "converted"  # 작업본 있음
    # 새 작업본(9)으로 변환 중 (작업본 1·2 와 묶이지 않음)
    _add(ConversionJob(project_id=pid, seq=3, work=9, status=JOB_RUNNING, model="m", effort="medium"))
    assert _status(pid) == "converting"  # 변환 진행 중 (작업본이 있어도)
    db = SessionLocal()
    job = db.query(ConversionJob).filter_by(project_id=pid, seq=3).one()
    job.status = JOB_FAILED
    db.commit()
    db.close()
    assert _status(pid) == "converted"  # 실패해도 작업본이 있으면 완료
    # 기록을 지워 작업본이 0개 + 남은 마지막 변환이 실패 → AI 변환 실패 (예전에는 '원고 업로드 완료')
    client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["1", "2"]})
    assert script_store.list_works(pid) == [] and _status(pid) == "convert_failed"
    client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]})
    assert _status(pid) == "uploaded"  # 기록도 없음 → 원고 업로드 완료
    assert "원고 업로드 완료" in client.get("/").text and "원고 업로드 완료" in client.get(f"/projects/{pid}").text

    res = client.post("/projects", data={"title": "원고 없음", "description": ""}, follow_redirects=False)
    empty = int(res.headers["location"].split("/")[2].split("?")[0])
    assert _status(empty) == "registered"
    res = client.post("/projects", data={"title": "새 원고", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    assert _status(int(res.headers["location"].split("/")[2].split("?")[0])) == "uploaded"
