"""AI 대본 변환 진행 상태: 구간별 행 수·걸린 시간 기록, 진행률·남은 예상 시간, 상태 주소(JSON)."""
from datetime import datetime, timedelta

from sqlalchemy import select

from app.database import SessionLocal
from app.models.conversion import JOB_COMPLETED, JOB_RUNNING, ConversionJob
from app.services import ai_converter, ai_job, conversion_service
from app.services.ai_converter import convert_script
from tests.conftest import DOCX_MIME
from tests.test_ai_converter import FakeModel, _docx, _draft, entry
from tests.test_works import fake_model


def test_convert_script_reports_chunk_lines_and_ai_lines(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([
        {"lines": [entry(2, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []},
        {"lines": [entry(1, character="김 씨", confidence=0.9)], "new_characters": [], "renames": []},
    ]))
    starts, dones = [], []
    result = convert_script(_draft(), [0, 1], tmp_path, on_chunk_start=starts.append,
                            on_chunk_done=lambda lines, ai, sec: dones.append((lines, ai)))
    assert starts == [2, 1] and dones == [(2, 2), (1, 1)]
    assert "_ai_lines" not in result.stats  # 결과 통계에는 넣지 않음
    # 캐시로 건너뛴 구간은 AI 처리 행 0 → 시간 계산에서 빠짐
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([]))
    dones.clear()
    convert_script(_draft(), [0, 1], tmp_path, on_chunk_done=lambda lines, ai, sec: dones.append((lines, ai)))
    assert dones == [(2, 0), (1, 0)]


def _job(**kw) -> ConversionJob:
    base = dict(id=999, project_id=1, seq=1, status=JOB_RUNNING, model="m1", effort="medium", total_chunks=3,
                done_chunks=1, total_lines=600, done_lines=300, chunk_lines=200, ai_lines=0, ai_seconds=0.0,
                cost_usd=0.0, current_label="2화")
    base.update(kw)
    return ConversionJob(**base)


def test_progress_info_uses_current_then_history_then_default(client):
    now = datetime(2026, 11, 20, 12, 0, 0)
    db = SessionLocal()
    try:
        # 기록 없음 → 기본 속도 (0.36초/행)
        job = _job(created_at=now - timedelta(seconds=150), chunk_started_at=now - timedelta(seconds=36))
        info = ai_job.progress(db, conversion_service.KIND, job, now)
        assert "기본 속도" in info["basis"]
        # 진행 중인 구간 200행 × 0.36 = 72초 중 36초 → 절반: (300 + 100) / 600
        assert info["percent"] == 66.7
        assert info["remaining"] == 36 + 100 * 0.36 // 1  # 구간 남은 36초 + 아직 시작 안 한 100행
        assert info["elapsed"] == 150 and not info["over"]

        # 같은 모델의 지난 변환 → 그 속도 (0.5초/행)
        db.add(ConversionJob(project_id=1, seq=1, status=JOB_COMPLETED, model="m1", effort="medium",
                             ai_lines=300, ai_seconds=150.0))
        db.add(ConversionJob(project_id=1, seq=2, status=JOB_COMPLETED, model="다른 모델", effort="medium",
                             ai_lines=300, ai_seconds=30.0))
        db.commit()
        info = ai_job.progress(db, conversion_service.KIND, job, now)
        assert info["basis"] == "지난 변환 1건 속도 기준"
        assert info["remaining"] == (100 - 36) + 100 * 0.5

        # 이번 변환에서 끝난 구간이 있으면 그 속도 (0.4초/행)
        job.ai_lines, job.ai_seconds = 300, 120.0
        info = ai_job.progress(db, conversion_service.KIND, job, now)
        assert info["basis"] == "이번 변환 속도 기준" and info["remaining"] == (80 - 36) + 40

        # 예상보다 오래 걸리면 그 구간은 95% 까지만, '곧 끝남'
        job.chunk_started_at = now - timedelta(seconds=500)
        info = ai_job.progress(db, conversion_service.KIND, job, now)
        assert info["over"] and info["percent"] == round((300 + 200 * 0.95) / 600 * 100, 1)
        assert info["remaining"] == 40  # 아직 시작 안 한 100행만

        # 구간 계획 전(행 수 모름)이나 끝난 변환은 남은 시간 없음
        assert ai_job.progress(db, conversion_service.KIND, _job(total_lines=0), now)["remaining"] is None
        assert ai_job.progress(db, conversion_service.KIND, _job(status=JOB_COMPLETED), now)["active"] is False
    finally:
        db.close()


def test_format_duration():
    f = ai_job.format_duration
    assert (f(45), f(60), f(80), f(3900), f(None)) == ("45초", "1분", "1분 20초", "1시간 5분", "")


def test_run_job_records_lines_and_status_endpoint(client, sync_jobs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_converter, "call_model", fake_model)
    res = client.post("/projects", data={"title": "진행", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    assert client.get(f"/projects/{pid}/convert/status").json() == {"active": False}

    client.post(f"/projects/{pid}/convert", data={"episode_from": 1, "episode_to": 2})
    db = SessionLocal()
    try:
        job = db.scalars(select(ConversionJob).where(ConversionJob.project_id == pid)).one()
        assert job.total_lines > 0 and job.done_lines == job.total_lines
        assert job.ai_lines == job.total_lines and job.ai_seconds >= 0
        assert job.chunk_lines == 0 and job.chunk_started_at is None
        data = client.get(f"/projects/{pid}/convert/status").json()
        assert data["active"] is False and data["seq"] == 1 and data["status"] == "completed"

        # 진행 중인 변환: 상세 화면에 진행률·남은 시간, 상태 주소는 같은 값을 JSON 으로
        job.status, job.done_lines, job.chunk_lines = JOB_RUNNING, 0, job.total_lines
        job.chunk_started_at = datetime.now()
        db.commit()
    finally:
        db.close()
    page = client.get(f"/projects/{pid}").text
    assert "data-job-progress" in page and "남은 예상 약" in page and "/static/js/job_progress.js" in page
    assert f"data-url=\"/projects/{pid}/convert/status\"" in page and " 구간 · " in page  # 공용 진행 상자
    assert '<meta http-equiv="refresh"' not in page.replace("<noscript><meta http-equiv=\"refresh\"", "")
    data = client.get(f"/projects/{pid}/convert/status").json()
    assert data["active"] is True and data["remaining"] is not None and 0 <= data["percent"] < 100
    assert client.get(f"/projects/{pid}/convert/status").headers["cache-control"] == "no-store"


# ------------------------------------------------------------- 인물표·장소표 생성 진행 상태

from app.models.bible_job import BibleJob  # noqa: E402
from app.services import bible_service  # noqa: E402
from tests.test_bible import project_ready  # noqa: E402,F401  (픽스처 재사용)


def _bjob(**kw) -> BibleJob:
    base = dict(id=999, project_id=1, seq=1, status=JOB_RUNNING, model="m1", effort="medium", total_steps=3,
                done_steps=1, current_label="2화 정보 수집", collect_total=20000, collect_done=8000, merge_units=2,
                step_kind="collect", step_units=12000, ai_collect_units=0, ai_collect_seconds=0.0,
                ai_merge_units=0, ai_merge_seconds=0.0, cost_usd=0.0)
    base.update(kw)
    return BibleJob(**base)


def test_bible_progress_info(client):
    now = datetime(2026, 11, 20, 12, 0, 0)
    db = SessionLocal()
    try:
        # 기본 속도: 글자당 0.0025초, 화당 정리 10초 (최소 15초)
        job = _bjob(created_at=now - timedelta(seconds=60), step_started_at=now - timedelta(seconds=15))
        info = ai_job.progress(db, bible_service.KIND, job, now)
        assert "기본 속도" in info["basis"] and info["label_text"] == "1/3 단계 · 2화 정보 수집"
        # 전체 예상 = 20000×0.0025 + max(2×10, 15) = 50 + 20 = 70초 / 진행 = 8000×0.0025 + 15 = 35초 → 50%
        assert info["percent"] == 50.0
        assert info["remaining"] == (30 - 15) + 0 + 20  # 진행 중인 화 남은 15초 + 정리 20초
        # 작품 전체 정리 단계
        job.step_kind, job.step_units, job.collect_done = "merge", 2, 20000
        job.step_started_at = now - timedelta(seconds=5)
        info = ai_job.progress(db, bible_service.KIND, job, now)
        assert info["remaining"] == 15 and info["percent"] == round((50 + 5) / 70 * 100, 1)
        # 지난 생성 기록의 속도 (같은 모델)
        db.add(BibleJob(project_id=1, seq=1, status="completed", model="m1", effort="medium",
                        ai_collect_units=10000, ai_collect_seconds=50.0, ai_merge_units=4, ai_merge_seconds=60.0))
        db.commit()
        info = ai_job.progress(db, bible_service.KIND, job, now)
        assert info["basis"] == "지난 생성 1건 속도 기준" and info["remaining"] == 30 - 5  # 화당 15초 × 2
        # 이번 생성에서 끝난 화가 있으면 그 속도
        job.ai_collect_units, job.ai_collect_seconds = 8000, 8.0
        assert ai_job.progress(db, bible_service.KIND, job, now)["basis"] == "이번 생성 속도 기준"
        # 준비 중이거나 끝난 생성은 남은 시간 없음
        assert ai_job.progress(db, bible_service.KIND, _bjob(collect_total=0), now)["remaining"] is None
        assert ai_job.progress(db, bible_service.KIND, _bjob(status=JOB_COMPLETED), now)["active"] is False
    finally:
        db.close()


def test_bible_run_records_steps_and_status(client, project_ready):  # noqa: F811
    pid = project_ready
    assert client.get(f"/projects/{pid}/bible/status").json() == {"active": False}
    client.post(f"/projects/{pid}/bible/generate")
    db = SessionLocal()
    try:
        job = db.scalars(select(BibleJob).where(BibleJob.project_id == pid)).one()
        assert job.status == "completed" and job.collect_total > 0 and job.collect_done == job.collect_total
        assert job.merge_units == 3 and job.ai_merge_units == 3 and job.ai_collect_units == job.collect_total
        assert job.step_kind == "" and job.step_started_at is None
        data = client.get(f"/projects/{pid}/bible/status").json()
        assert data["active"] is False and data["seq"] == 1

        # 다시 생성하면 모든 단계가 캐시 → AI 처리 시간 기록 없음
        client.post(f"/projects/{pid}/bible/generate", data={"confirm_overwrite": "1"})
        again = db.scalars(select(BibleJob).where(BibleJob.project_id == pid).order_by(BibleJob.id.desc())).first()
        db.refresh(again)
        assert again.seq == 2 and again.ai_collect_units == 0 and again.ai_merge_units == 0

        # 진행 중인 생성: 상세 화면에 진행 상자, 상태 주소는 JSON
        again.status, again.step_kind, again.step_units = JOB_RUNNING, "collect", 100
        again.collect_done, again.step_started_at = 0, datetime.now()
        db.commit()
    finally:
        db.close()
    page = client.get(f"/projects/{pid}").text
    assert f'data-url="/projects/{pid}/bible/status"' in page and "/static/js/job_progress.js" in page
    data = client.get(f"/projects/{pid}/bible/status").json()
    assert data["active"] is True and data["remaining"] is not None and "단계 ·" in data["label_text"]


def test_bible_history_rates_are_per_phase(client):
    """지난 기록은 단계마다 따로 고른다: 수집을 거의 캐시로 건너뛴 기록(2,000자 미만)은 수집 속도에 쓰지 않고, 정리 속도에만 쓴다."""
    now = datetime(2026, 11, 20, 12, 0, 0)
    db = SessionLocal()
    try:
        db.add(BibleJob(project_id=1, seq=1, status="completed", model="m1", effort="medium",
                        ai_collect_units=500, ai_collect_seconds=50.0, ai_merge_units=2, ai_merge_seconds=60.0))
        db.commit()
        job = _bjob(step_kind="merge", step_units=2, collect_done=20000, step_started_at=now - timedelta(seconds=5))
        info = ai_job.progress(db, bible_service.KIND, job, now)
        assert "기본 속도" in info["basis"]  # 수집 속도: 기본값 (500자 기록은 빼고)
        assert info["remaining"] == 60 - 5  # 정리 속도: 지난 기록의 화당 30초 × 2화
    finally:
        db.close()


def test_recover_interrupted_marks_both_kinds(client):
    """서버 재시작: 끝나지 못한 변환·인물표 생성을 모두 실패로, 종류마다 안내 문구."""
    db = SessionLocal()
    db.add_all([ConversionJob(project_id=1, seq=1, status=JOB_RUNNING, model="m", effort="medium"),
                BibleJob(project_id=1, seq=1, status="cancelling", model="m", effort="medium"),
                BibleJob(project_id=1, seq=2, status=JOB_COMPLETED, model="m", effort="medium")])
    db.commit()
    db.close()
    ai_job.recover_interrupted()
    db = SessionLocal()
    try:
        conv = db.scalars(select(ConversionJob)).one()
        bible = list(db.scalars(select(BibleJob).order_by(BibleJob.id)))
        assert conv.status == "failed" and "다시 실행하면 완료된 구간은 건너뛰고" in conv.error
        assert bible[0].status == "failed" and "다시 생성하면 끝난 화는 건너뜁니다" in bible[0].error
        assert bible[1].status == JOB_COMPLETED and bible[0].finished_at is not None
    finally:
        db.close()
