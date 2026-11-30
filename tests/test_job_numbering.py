"""작업 번호: 작품마다 1부터 세는 순번, 변환 ↔ 작업본 버전 연결(작업본 묶임), 예전 기록 정리."""
from sqlalchemy import select

from app import config
from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_COMPLETED, JOB_FAILED, ConversionJob
from app.models.script_version import ScriptVersion
from app.models.script import Script
from app.services import ai_converter, job_numbering, script_store, work_binding
from tests.conftest import DOCX_MIME
from tests.test_ai_converter import FakeModel, _docx, entry
from tests.test_bible import project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_script_editor import sync_jobs  # noqa: F401  (픽스처 재사용)
from tests.test_works import bound_version


def _new_project(client, title: str) -> int:
    res = client.post("/projects", data={"title": title, "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    return int(res.headers["location"].split("/")[2].split("?")[0])


def _jobs(pid: int) -> list[tuple]:
    """(순번, 상태, 작업본 버전) — 만든 순서대로"""
    db = SessionLocal()
    try:
        rows = db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid).order_by(ConversionJob.id))
        rows = list(rows)
    finally:
        db.close()
    return [(j.seq, j.status, bound_version(pid, j.seq, j.work)) for j in rows]


def _notes(pid: int) -> list[str]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid).order_by(ScriptVersion.version))
        return [v.note for v in rows]
    finally:
        db.close()


def _backups() -> set:
    return set(config.DATABASE_PATH.parent.glob("*-backup-*.db"))


def test_conversion_numbers_count_per_project(client, sync_jobs, monkeypatch):
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([
        {"lines": [entry(2, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []},  # A 1화
        {"lines": [entry(1, character="성진우", confidence=0.9)], "new_characters": [], "renames": []},  # A 2화
        {"lines": [entry(2, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []},  # B 1화
    ]))
    a = _new_project(client, "작품 A")
    b = _new_project(client, "작품 B")
    client.post(f"/projects/{a}/convert", data={"episode_from": 1, "episode_to": 1})
    client.post(f"/projects/{a}/convert", data={"episode_from": 2, "episode_to": 2})
    client.post(f"/projects/{b}/convert", data={"episode_from": 1, "episode_to": 1})

    assert _jobs(a) == [(1, JOB_COMPLETED, 1), (2, JOB_COMPLETED, 2)]
    assert _jobs(b) == [(1, JOB_COMPLETED, 1)]  # DB 작업 번호는 3 이지만 작품 B 에서는 첫 변환
    assert _notes(a) == ["AI 변환 #1 (1. 시작)", "AI 변환 #2 (2. 끝)"]

    page = client.get(f"/projects/{a}").text
    assert "변환 #2 · 2화</strong>" in page and "<strong>작업본 1</strong></a>에 반영" in page
    assert "작업본 1 · 변환 #1 (1화), #2 (2화) 반영" in page  # 작업본 칸: 변환 번호·범위
    assert "v2 · 변환 #2 반영" in page and "v1 · 변환 #1 반영" in page  # 버전 → 변환 순번
    page = client.get(f"/projects/{b}").text
    assert "변환 #1 · 1화</strong>" in page and "<strong>작업본 1</strong></a>에 반영" in page

    # 편집 화면의 버전 목록 메모에도 같은 번호
    assert "AI 변환 #2 (2. 끝)" in client.get(f"/projects/{a}/script").text


def test_failed_conversion_has_no_version(client, sync_jobs, monkeypatch):
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([RuntimeError("사용 한도 초과")]))
    pid = _new_project(client, "실패 작품")
    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 1})
    assert _jobs(pid) == [(1, JOB_FAILED, None)]
    page = client.get(f"/projects/{pid}").text
    assert "변환 #1 · 1화</strong>" in page and "작업본 변경 없음" in page


def test_bible_numbers_count_per_project(client, project_ready):  # noqa: F811
    other = _new_project(client, "다른 작품")
    db = SessionLocal()
    for _ in range(2):  # 다른 작품의 생성 기록이 먼저 있어도
        db.add(BibleJob(project_id=other, seq=job_numbering.next_seq(db, BibleJob, other), status=JOB_COMPLETED,
                        model="m", effort="medium"))
        db.commit()
    db.close()

    client.post(f"/projects/{project_ready}/bible/generate")
    assert "최근 생성 #1" in client.get(f"/projects/{project_ready}").text  # 이 작품에서는 첫 생성
    client.post(f"/projects/{project_ready}/bible/generate", data={"confirm_overwrite": "1"})
    assert "최근 생성 #2" in client.get(f"/projects/{project_ready}").text
    assert "최근 생성 #2" in client.get(f"/projects/{other}").text


def test_number_existing_jobs(client):
    """순번이 없는 예전 기록: 작품마다 만든 순서대로 번호, 버전 연결·메모 정리, 바꾸기 전 DB 백업."""
    a = _new_project(client, "예전 A")
    b = _new_project(client, "예전 B")
    db = SessionLocal()
    # 실제 데이터처럼 두 작품의 작업이 섞인 순서로 쌓여 있음 (seq=0: 순번이 없던 때의 기록)
    jobs = [ConversionJob(project_id=pid, status=status, model="m", effort="medium")
            for pid, status in ((a, JOB_FAILED), (b, JOB_COMPLETED), (a, JOB_COMPLETED), (a, JOB_COMPLETED))]
    db.add_all(jobs)
    db.commit()
    ids = [j.id for j in jobs]
    db.add_all([
        ScriptVersion(project_id=b, version=1, source="ai", filename="v1.json", note=f"AI 변환 작업 #{ids[1]} (1. 시작)"),
        ScriptVersion(project_id=a, version=1, source="ai", filename="v1.json",
                      note=f"AI 변환 작업 #{ids[2]} 결과 (이전 버전에서 이관)"),
        ScriptVersion(project_id=a, version=2, source="backup", filename="v2.json",
                      note="수정한 화를 AI 결과로 덮어쓰기 직전 자동 백업"),
        ScriptVersion(project_id=a, version=3, source="ai", filename="v3.json",
                      note=f"AI 변환 작업 #{ids[3]} (2. 끝) — 중단 전까지"),
        BibleJob(project_id=b, status=JOB_COMPLETED, model="m", effort="medium"),
        BibleJob(project_id=a, status=JOB_COMPLETED, model="m", effort="medium"),
        BibleJob(project_id=b, status=JOB_COMPLETED, model="m", effort="medium"),
    ])
    db.commit()
    db.close()
    before = _backups()

    job_numbering.number_existing_jobs()
    made = _backups() - before
    assert len(made) == 1  # 바꾸기 전 DB 백업
    work_binding.migrate_notes()  # 서버 시작 순서와 같게: 순번 정리 다음에 메모 → 묶임 표
    for pid in (a, b):  # 묶임은 지금 있는 작업본만 보여 주므로 작업본 파일을 둔다
        script_store.save_working(pid, script_store.WorkingScript(script=Script(title="예전")))

    assert _jobs(a) == [(1, JOB_FAILED, None), (2, JOB_COMPLETED, 1), (3, JOB_COMPLETED, 3)]
    assert _jobs(b) == [(1, JOB_COMPLETED, 1)]
    assert _notes(a) == ["AI 변환 #2 결과 (이전 버전에서 이관)", "수정한 화를 AI 결과로 덮어쓰기 직전 자동 백업",
                         "AI 변환 #3 (2. 끝) — 중단 전까지"]
    assert _notes(b) == ["AI 변환 #1 (1. 시작)"]
    db = SessionLocal()
    assert [(j.project_id, j.seq) for j in db.scalars(select(BibleJob).order_by(BibleJob.id))] == [(b, 1), (a, 1), (b, 2)]
    db.close()

    # 다시 실행해도 바뀌지 않고 백업도 새로 만들지 않음
    snapshot = _backups()
    job_numbering.number_existing_jobs()
    work_binding.migrate_notes()
    assert _jobs(a) == [(1, JOB_FAILED, None), (2, JOB_COMPLETED, 1), (3, JOB_COMPLETED, 3)]
    assert _backups() == snapshot

    page = client.get(f"/projects/{a}").text
    assert "변환 #3 · " in page and "<strong>작업본 1</strong></a>에 반영" in page
