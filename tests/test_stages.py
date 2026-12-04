"""차수 확정 (PoC ②): 작품 단위 확정 · 순서 · 체크리스트 메모 · 잠금 · 파일명 SCver{차수} ·
차수별 인물표(확정 대본 기준, 다시 생성 전 백업, 되돌리기) · 예전 인물표 옮기기 · 확정 버전이 있는 작업본·작품 지우기 경고."""
import json
from urllib.parse import unquote

from sqlalchemy import select

from app.database import SessionLocal
from app.models.conversion import JOB_RUNNING, ConversionJob
from app.models.script_version import ScriptVersion
from app.services import bible_service, project_files, script_store, stage_service
from tests.test_bible import confirm_stage, project_ready  # noqa: F401  (픽스처 재사용)
from tests.test_works import two_works  # noqa: F401


def _confirm(client, pid, stage, confirm="1", checked=()):
    return client.post(f"/projects/{pid}/stage/confirm",
                       data={"stage": stage, "confirm": confirm, "checked": list(checked)}, follow_redirects=False)


def _stage_versions(pid: int) -> list[tuple[int, int, str, str]]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(ScriptVersion).where(ScriptVersion.project_id == pid, ScriptVersion.stage != "")
                          .order_by(ScriptVersion.id))
        return [(v.work, v.version, v.stage, v.note) for v in rows]
    finally:
        db.close()


def _filename(client, pid, work=1) -> str:
    res = client.get(f"/projects/{pid}/script.xlsx" + ("" if work == 1 else f"?work={work}"))
    assert res.status_code == 200
    return unquote(res.headers["content-disposition"].split("UTF-8''")[1])


def test_confirm_saves_every_work_in_order(client, two_works):  # noqa: F811
    pid = two_works  # 작업본 1, 2
    page = client.get(f"/projects/{pid}").text
    assert "아직 확정한 차수가 없습니다" in page and 'value="1" checked' in page

    res = _confirm(client, pid, "1", confirm="")
    assert res.status_code == 400 and "확정 버전으로 저장&#39;에 체크해 주세요" in res.text
    assert _confirm(client, pid, "2").status_code == 400  # 1차 전에 2차 불가 (건너뛰기)

    res = _confirm(client, pid, "1")
    assert res.status_code == 303 and "confirmed=1&works=1,2" in res.headers["location"]
    page = client.get(res.headers["location"]).text
    assert "1차 확정: 작업본 1, 2의 지금 내용을 &#39;1차 확정&#39; 버전으로 저장했습니다." in page
    assert [(w, s) for w, _, s, _ in _stage_versions(pid)] == [(1, "1"), (2, "1")]
    assert page.count('<span class="badge badge-stage">1차 확정</span>') >= 3  # 차수 칸 + 작업본마다 버전 목록

    page = client.get(f"/projects/{pid}").text
    assert "(다시 확정)" in page and 'value="2" checked' in page  # 지금 차수 다시 확정 또는 다음 차수
    assert _confirm(client, pid, "3").status_code == 400
    assert _confirm(client, pid, "1").status_code == 303  # 다시 확정
    for stage in ("2", "3"):
        assert _confirm(client, pid, stage).status_code == 303
    assert _confirm(client, pid, "1").status_code == 400  # 뒤로 가기 불가
    db = SessionLocal()
    try:
        assert stage_service.current(db, pid) == "3"
        assert stage_service.choices(db, pid) == ["3", "4"]
        latest = stage_service.confirmed_versions(db, pid, "1")
        assert {w: v.version for w, v in latest.items()} == {1: 3, 2: 3}  # 다시 확정한 것이 1차
    finally:
        db.close()


def test_checklist_goes_to_version_memo(client, two_works):  # noqa: F811
    pid = two_works
    for stage in ("1", "2", "3"):
        _confirm(client, pid, stage)
    page = client.get(f"/projects/{pid}").text
    assert 'value="4:원작사 각색 승인"' in page and 'value="4:캐스팅 확정"' in page
    res = _confirm(client, pid, "4", checked=["4:원작사 각색 승인", "M:후반 반영"])  # 다른 차수 항목은 무시
    assert res.status_code == 303
    notes = {n for _, _, s, n in _stage_versions(pid) if s == "4"}
    assert notes == {"4차 확정 · 체크리스트 ✓원작사 각색 승인 ✗캐스팅 확정"}
    assert "✓원작사 각색 승인 ✗캐스팅 확정" in client.get(f"/projects/{pid}").text  # 버전 목록에 보임
    assert _confirm(client, pid, "M").status_code == 303  # 체크하지 않아도 확정됨 (막지 않음)
    assert {n for _, _, s, n in _stage_versions(pid) if s == "M"} == {
        "Master 확정 · 체크리스트 ✗성우 최종 승인 (합성분) ✗후반 반영"}


def test_confirm_blocked_during_ai_and_warns_review(client, two_works):  # noqa: F811
    pid = two_works
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=9, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    job_id = db.scalars(select(ConversionJob.id).where(ConversionJob.seq == 9)).one()
    db.close()
    res = _confirm(client, pid, "1")
    assert res.status_code == 400 and "AI 변환이 진행 중입니다" in res.text
    assert _stage_versions(pid) == []
    db = SessionLocal()
    db.get(ConversionJob, job_id).status = "cancelled"
    db.commit()
    db.close()

    ws = script_store.load_working(pid, 1)
    ws.script.episodes[0].lines[0].scene_uncertain = True  # 검토 필요 (빨간 글씨)
    script_store.save_working(pid, ws, 1)
    review = script_store.summary(script_store.load_working(pid, 1))["review_needed"]
    res = _confirm(client, pid, "1")
    assert res.status_code == 303 and f"review={review}" in res.headers["location"] and review > 0
    assert "검토 필요 표시가" in client.get(res.headers["location"]).text


def test_audiobook_has_no_stage(client):
    from tests.test_audiobook import _create_audiobook
    _create_audiobook(client)
    res = _confirm(client, 1, "1")
    assert res.status_code == 400 and "오디오드라마에만" in res.text


def test_script_filename_follows_stage(client, two_works):  # noqa: F811
    pid = two_works
    assert " SCver1_" in _filename(client, pid)  # 확정 전
    _confirm(client, pid, "1")
    assert " SCver1_" in _filename(client, pid)  # 1차 확정 그대로
    ws = script_store.load_working(pid, 1)
    ws.script.episodes[0].lines[0].text = "확정 뒤 고친 대사"
    script_store.save_working(pid, ws, 1)
    assert " SCver2_" in _filename(client, pid)  # 고쳤으면 다음 차수 초안
    assert " 작업본2 SCver1_" in _filename(client, pid, 2)  # 안 고친 작업본은 그대로
    for stage in ("2", "3", "4", "M"):
        _confirm(client, pid, stage)
    assert " SCverMaster_" in _filename(client, pid)
    ws.script.episodes[0].lines[0].text = "Master 뒤에도 고침"
    script_store.save_working(pid, ws, 1)
    assert " SCverMaster_" in _filename(client, pid)  # 마지막 차수


def test_bible_per_stage_needs_confirm_and_keeps_backups(client, project_ready):  # noqa: F811
    pid = project_ready  # 1차 확정됨
    assert client.post(f"/projects/{pid}/bible/generate", data={"stage": "2"}).status_code == 400  # 2차 확정 없음
    assert client.post(f"/projects/{pid}/bible/generate", data={"stage": "1"}, follow_redirects=False).status_code == 303
    assert bible_service.stages_with_bible(pid) == ["1"]
    first = bible_service.load_bible(pid, "1")
    assert first.based_on and not first.pre_stage

    # 1차 인물표를 사람이 고침 → 다시 생성하면 고친 것은 백업에 남고, 되돌릴 수 있음
    data = client.get(f"/api/projects/{pid}/bible?stage=1").json()
    data["characters"][0]["description"] = "사람이 고친 설명"
    assert client.put(f"/api/projects/{pid}/bible?stage=1", json=data).status_code == 200
    client.post(f"/projects/{pid}/bible/generate", data={"stage": "1", "confirm_overwrite": "1"})
    assert bible_service.load_bible(pid, "1").characters[0].description != "사람이 고친 설명"
    backups = bible_service.list_backups(pid, "1")
    page = client.get(f"/projects/{pid}/bible?stage=1").text
    assert "이 상태로 되돌리기" in page and backups[0]["name"] in page
    res = client.post(f"/projects/{pid}/bible/restore", data={"stage": "1", "name": backups[0]["name"]},
                      follow_redirects=False)
    assert res.status_code == 303 and "restored=1" in res.headers["location"]
    assert bible_service.load_bible(pid, "1").characters[0].description == "사람이 고친 설명"
    assert len(bible_service.list_backups(pid, "1")) == 2  # 되돌리기 전 상태도 백업
    bad = client.post(f"/projects/{pid}/bible/restore", data={"stage": "1", "name": "../../x.json"},
                      follow_redirects=False)
    assert "error=" in bad.headers["location"]

    # 2·3차 확정 → 3차 인물표는 따로, 1차 인물표는 그대로
    for stage in ("2", "3"):
        confirm_stage(client, pid, stage)
    client.post(f"/projects/{pid}/bible/generate", data={"stage": "3"})
    assert bible_service.stages_with_bible(pid) == ["1", "3"]
    assert bible_service.load_bible(pid, "1").characters[0].description == "사람이 고친 설명"
    page = client.get(f"/projects/{pid}/bible").text  # 차수를 고르지 않으면 가장 나중 차수
    assert "<h1>3차 인물표" in page and "1차 인물표</a>" in page and "3차 인물표</a>" in page
    dl = client.get(f"/projects/{pid}/bible.xlsx?stage=3")
    assert "3차 인물표&장소표" in unquote(dl.headers["content-disposition"])
    detail = client.get(f"/projects/{pid}").text
    assert "<strong>1차 인물표</strong>" in detail and "<strong>3차 인물표</strong>" in detail
    assert "<strong>1차</strong> 확정 대본 — 화 3개" in detail and "<strong>3차</strong> 확정 대본" in detail


def test_bible_page_before_any_confirm(client, two_works):  # noqa: F811
    pid = two_works
    page = client.get(f"/projects/{pid}").text
    assert "먼저 위 대본 칸에서" in page and "/bible/generate" not in page
    res = client.post(f"/projects/{pid}/bible/generate")
    assert res.status_code == 400 and "1차 확정이 없습니다" in res.text


def test_legacy_bible_moves_to_first_stage(client, project_ready):  # noqa: F811
    pid = project_ready
    client.post(f"/projects/{pid}/bible/generate", data={"stage": "1"})
    data = json.loads(project_files.bible_file(pid, "1").read_text(encoding="utf-8"))
    project_files.bible_file(pid, "1").unlink()
    data.pop("based_on")
    project_files.bible_legacy_file(pid).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    stale = project_files.bible_old_backups(pid)  # 예전 버전에서 남은 백업
    stale.mkdir(parents=True)
    (stale / "bible_20260101_000000.json").write_text("{}", encoding="utf-8")

    bible_service.migrate_legacy()
    assert not project_files.bible_legacy_file(pid).exists() and not stale.exists()
    moved = bible_service.load_bible(pid, "1")
    assert moved.pre_stage and moved.characters
    page = client.get(f"/projects/{pid}").text
    assert "차수 확정 전에 만든 인물표" in page and "만든 뒤 1차를 다시 확정했습니다" in page
    assert "차수 확정 전에 (작업 중 대본으로) 만든 인물표" in client.get(f"/projects/{pid}/bible").text
    bible_service.migrate_legacy()  # 다시 불러도 그대로
    assert bible_service.load_bible(pid, "1").pre_stage


def test_deleting_confirmed_work_needs_check(client, two_works):  # noqa: F811
    pid = two_works
    _confirm(client, pid, "1")
    page = client.get(f"/projects/{pid}").text
    assert "확정 버전이 있는 작업본도 삭제" in page
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"]})
    assert res.status_code == 400 and "함께 지울 작업본 2에 차수 확정 버전이 있습니다" in res.text
    assert script_store.list_works(pid) == [1, 2]
    res = client.post(f"/projects/{pid}/convert/delete", data={"seqs": ["2"], "allow_confirmed": "1"},
                      follow_redirects=False)
    assert res.status_code == 303 and script_store.list_works(pid) == [1]


def test_deleting_confirmed_project_needs_check(client, two_works):  # noqa: F811
    pid = two_works
    _confirm(client, pid, "1")
    res = client.post("/projects/delete", data={"project_ids": [pid]}, follow_redirects=False)
    assert "confirmed=1" in res.headers["location"]
    assert "차수 확정 버전이 있는 작품 1개는 삭제하지 않았습니다" in client.get(res.headers["location"]).text
    assert client.get(f"/projects/{pid}").status_code == 200
    res = client.post("/projects/delete", data={"project_ids": [pid], "allow_confirmed": "1"}, follow_redirects=False)
    assert "deleted=1" in res.headers["location"]
    assert client.get(f"/projects/{pid}").status_code == 404
