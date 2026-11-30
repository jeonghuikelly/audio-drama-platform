"""작업본 묶임 (app/services/work_binding.py): 예전 메모 옮기기, 삭제 실패 시 되돌리기, interface 로 보는 묶음."""
import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models.conversion import JOB_COMPLETED, ConversionJob
from app.models.project import Project
from app.models.script import Script
from app.models.script_version import ScriptVersion
from app.models.work_binding import WorkBinding
from app.services import script_store, work_binding
from tests.test_bible import project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_script_editor import sync_jobs  # noqa: F401  (픽스처 재사용)
from tests.test_works import _job_row, _titles, two_works  # noqa: F401  (픽스처 재사용)


def _view(pid: int) -> work_binding.Bindings:
    db = SessionLocal()
    try:
        return work_binding.view(db, pid)
    finally:
        db.close()


def _rows(pid: int) -> list[tuple]:
    db = SessionLocal()
    try:
        return [(r.work, r.version, r.conversion_job_id) for r in db.scalars(
            select(WorkBinding).where(WorkBinding.project_id == pid).order_by(WorkBinding.id))]
    finally:
        db.close()


def test_view_of_two_works(client, two_works):
    """작업본 1 = 변환 #1, 작업본 2 = 변환 #2 (1~2화)."""
    b = _view(two_works)
    assert b.sources == {1: [{"seq": 1, "range": "1화"}], 2: [{"seq": 2, "range": "1~2화"}]}
    assert b.versions == {1: {1: "#1"}, 2: {1: "#2"}}
    assert b.job_works == {1: [1], 2: [2]}
    assert b.groups == {1: {"jobs": [1], "works": [1]}, 2: {"jobs": [2], "works": [2]}}
    assert b.reflected(1, 1) and not b.reflected(1, 2)


def test_memo_wording_no_longer_matters(client, two_works):
    """버전 메모는 표시용: 글자를 바꿔도 묶임과 기록 삭제는 그대로 동작한다."""
    pid = two_works
    db = SessionLocal()
    for v in db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid)):
        v.note = "사람이 고친 메모"
    db.commit()
    db.close()
    assert _view(pid).job_works == {1: [1], 2: [2]}
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]}, follow_redirects=False)
    assert "jobs_deleted=2&works_deleted=2" in res.headers["location"]
    assert script_store.list_works(pid) == [1]
    assert [w for w, *_ in _rows(pid)] == [1]  # 지운 작업본의 묶임도 지움


def test_delete_restores_folders_when_move_fails(client, two_works, monkeypatch):
    """작업본 폴더를 옮기다 실패하면 먼저 옮긴 폴더를 되돌리고 아무것도 지우지 않는다."""
    pid = two_works
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "1"})  # #3 → 작업본 1
    assert client.post(f"/projects/{pid}/convert/apply", data={"seqs": ["1"], "target": "2"},
                       follow_redirects=False).status_code == 303  # #1 → 작업본 2 도: 작업본 1·2 가 한 묶음
    real = work_binding._detach_work

    def flaky(project_id, work):
        if work == 2:
            raise OSError("다른 프로그램에서 열려 있음")
        return real(project_id, work)

    monkeypatch.setattr(work_binding, "_detach_work", flaky)
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["3"]}, follow_redirects=False)
    assert res.status_code == 400 and "다른 프로그램에서 열려 있어 삭제하지 못했습니다" in res.text
    assert script_store.list_works(pid) == [1, 2]  # 먼저 옮긴 작업본 1 도 제자리
    assert _titles(pid, 1) == ["1. 시작", "2. 끝"]
    assert not any(_job_row(pid, s).deleted for s in (1, 2, 3))


def test_delete_restores_folders_when_db_fails(client, two_works, monkeypatch):
    """DB 정리가 실패하면 되돌린다: 작업본 폴더·버전·묶임·기록 모두 그대로."""
    pid = two_works
    before = _rows(pid)

    def broken(*args, **kwargs):
        raise RuntimeError("DB 오류")

    monkeypatch.setattr(work_binding, "sql_delete", broken)
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]}, follow_redirects=False)
    assert res.status_code == 500
    assert script_store.list_works(pid) == [1, 2]
    assert _rows(pid) == before and not _job_row(pid, 2).deleted
    assert _job_row(pid, 2).result_filename


def test_migrate_notes_from_old_memos(client, project_ready, monkeypatch):  # noqa: F811
    """표가 생기기 전 버전: 메모의 'AI 변환 #N' 을 묶임으로 옮김. 같은 순번이면 지우지 않은 기록, 없으면 지운 기록."""
    pid = project_ready
    db = SessionLocal()
    db.query(WorkBinding).filter_by(project_id=pid).delete()  # 픽스처가 만든 묶임은 지우고 예전 상태로
    db.query(ScriptVersion).filter_by(project_id=pid).delete()
    db.query(ConversionJob).filter_by(project_id=pid).delete()
    old2 = ConversionJob(project_id=pid, seq=2, work=1, status=JOB_COMPLETED, model="m", effort="m", deleted=True)
    new2 = ConversionJob(project_id=pid, seq=2, work=1, status=JOB_COMPLETED, model="m", effort="m")
    gone4 = ConversionJob(project_id=pid, seq=4, work=2, status=JOB_COMPLETED, model="m", effort="m", deleted=True)
    one = ConversionJob(project_id=pid, seq=1, work=1, status=JOB_COMPLETED, model="m", effort="m")
    db.add_all([old2, new2, gone4, one])
    db.flush()
    db.add_all([
        ScriptVersion(project_id=pid, work=1, version=1, source="ai", filename="v1.json", note="AI 변환 #1 (1. 시작)"),
        ScriptVersion(project_id=pid, work=1, version=2, source="ai", filename="v2.json",
                      note="AI 변환 #1, #2 결과 반영 (1. 시작, 2. 끝)"),
        ScriptVersion(project_id=pid, work=1, version=3, source="web", filename="v3.json", note="AI 변환 #2 아님"),
        ScriptVersion(project_id=pid, work=2, version=1, source="ai", filename="v1.json", note="AI 변환 #4 (2. 끝)"),
        ScriptVersion(project_id=pid, work=2, version=2, source="ai", filename="v2.json", note="AI 변환 #9 (없는 번호)"),
    ])
    db.commit()
    ids = {"old2": old2.id, "new2": new2.id, "gone4": gone4.id, "one": one.id}
    db.close()
    script_store.save_working(pid, script_store.WorkingScript(script=Script(title="예전")), 2)
    backups = []  # 백업 파일명은 초 단위라 같은 초의 다른 테스트 백업과 겹칠 수 있음 → 호출 횟수로 확인
    monkeypatch.setattr(work_binding.job_numbering, "backup_database", lambda: backups.append(1))

    work_binding.migrate_notes()

    assert _rows(pid) == [(1, 1, ids["one"]), (1, 2, ids["one"]), (1, 2, ids["new2"]), (2, 1, ids["gone4"])]
    assert len(backups) == 1  # 옮기기 전 DB 백업
    assert _view(pid).versions == {1: {1: "#1", 2: "#1, #2"}}  # 지운 #4 는 화면에 없음
    work_binding.migrate_notes()  # 다시 실행: 바뀌지 않고 백업도 만들지 않음 (#9 는 계속 옮길 곳 없음)
    assert len(_rows(pid)) == 4 and len(backups) == 1

    work_binding.purge_orphans()  # 작업본 2 는 지운 #4 에만 묶여 있음 → 정리
    assert script_store.list_works(pid) == [1]


def test_project_delete_forgets_bindings(client, two_works):
    pid = two_works
    assert _rows(pid)
    res = client.post("/projects/delete", data={"project_ids": [str(pid)]}, follow_redirects=False)
    assert res.status_code == 303
    db = SessionLocal()
    assert db.get(Project, pid) is None
    db.close()
    assert _rows(pid) == []


@pytest.mark.parametrize("picked, jobs, works", [
    (["1"], [1, 3], [1, 3]),
    (["2"], [2], [2]),
    (["1", "2"], [1, 2, 3], [1, 2, 3]),
])
def test_groups_union_matches_server_delete(client, two_works, picked, jobs, works):
    """화면은 변환마다 받은 묶음을 합치기만 한다 → 서버가 실제로 지우는 것과 같아야 한다."""
    pid = two_works
    client.post(f"/projects/{pid}/convert", data={"episode_from": 2, "episode_to": 2, "target": "1"})  # #3 → 작업본 1
    assert client.post(f"/projects/{pid}/convert/apply", data={"seqs": ["1"], "target": "new"},
                       follow_redirects=False).status_code == 303  # #1 → 작업본 3
    groups = _view(pid).groups
    union_jobs = sorted({j for s in picked for j in groups[int(s)]["jobs"]})
    union_works = sorted({w for s in picked for w in groups[int(s)]["works"]})
    assert (union_jobs, union_works) == (jobs, works)
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": picked}, follow_redirects=False)
    loc = res.headers["location"]
    assert f"jobs_deleted={','.join(map(str, jobs))}" in loc and f"works_deleted={','.join(map(str, works))}" in loc
