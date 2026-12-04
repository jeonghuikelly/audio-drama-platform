"""작품 등록 / 목록 / 업로드 / 상세 화면 / 선택 삭제 테스트."""
from sqlalchemy import func, select

from app.database import SessionLocal
from app.models.bible_job import BibleJob
from app.models.conversion import JOB_COMPLETED, JOB_RUNNING, ConversionJob
from app.models.project import Project
from app.models.script_version import ScriptVersion
from app.services import project_files, project_service
from tests.conftest import DOCX_MIME, make_docx_bytes


def _create(client, title="테스트 작품", description="설명", file=None):
    files = {"manuscript": file} if file else {"manuscript": ("", b"", "application/octet-stream")}
    return client.post(
        "/projects",
        data={"title": title, "description": description},
        files=files,
        follow_redirects=False,
    )


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_dashboard_empty(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "AI Audio Drama Studio" in res.text
    assert "신규 작품 등록" in res.text
    assert "등록된 작품이 없습니다" in res.text


def test_new_form(client):
    res = client.get("/projects/new")
    assert res.status_code == 200
    assert 'name="title"' in res.text
    assert 'accept=".docx"' in res.text


def test_create_with_docx_and_list(client, upload_dir):
    res = _create(client, title="달빛 검객", file=("1화 원고.docx", make_docx_bytes(), DOCX_MIME))
    assert res.status_code == 303
    location = res.headers["location"]
    assert location.startswith("/projects/1")

    # 파일이 프로젝트별 폴더에 저장되었는지
    saved = list((upload_dir / "1").glob("*.docx"))
    assert len(saved) == 1

    # 목록에 표시
    page = client.get("/").text
    assert "달빛 검객" in page
    assert "1화 원고.docx" not in page  # 목록에서는 원고 파일명을 숨김 (상세 화면에서 확인)
    assert "원고 업로드 완료" in page

    # 상세 화면
    detail = client.get(location)
    assert detail.status_code == 200
    assert "작품이 등록되었습니다" in detail.text
    assert "업로드 완료" in detail.text
    assert saved[0].name in detail.text
    assert "1화 원고.docx" in detail.text
    assert "대본 변환" in detail.text
    assert "캐릭터 및 TTS 설정" in detail.text


def test_create_without_file(client):
    res = _create(client, title="원고 없는 작품")
    assert res.status_code == 303
    detail = client.get(res.headers["location"]).text
    assert "미업로드" in detail


def test_reject_wrong_extension(client, upload_dir):
    res = _create(client, file=("원고.txt", b"hello", "text/plain"))
    assert res.status_code == 400
    assert "DOCX 파일(.docx)만" in res.text
    # DB와 폴더에 아무것도 남지 않아야 함
    assert "등록된 작품이 없습니다" in client.get("/").text
    assert not (upload_dir / "1").exists()


def test_reject_fake_docx(client, upload_dir):
    res = _create(client, file=("가짜.docx", b"this is not a docx", DOCX_MIME))
    assert res.status_code == 400
    assert "올바른 DOCX 파일이 아닙니다" in res.text
    assert "등록된 작품이 없습니다" in client.get("/").text
    assert not (upload_dir / "1").exists()


def test_reject_too_large(client):
    big = make_docx_bytes() + b"0" * (2 * 1024 * 1024 + 10)  # 테스트 원고 제한(MAX_SOURCE_SIZE_MB) 2MB 초과
    res = _create(client, file=("큰파일.docx", big, DOCX_MIME))
    assert res.status_code == 400
    assert "2MB 이하" in res.text


def test_reject_empty_title(client):
    res = _create(client, title="   ")
    assert res.status_code == 400
    assert "작품명을 입력해 주세요" in res.text


def test_reject_long_title(client):
    res = _create(client, title="가" * 101)
    assert res.status_code == 400
    assert "100자 이하" in res.text


def test_path_in_filename_is_stripped(client):
    res = _create(client, file=("../../etc/원고.docx", make_docx_bytes(), DOCX_MIME))
    assert res.status_code == 303
    detail = client.get(res.headers["location"]).text
    assert "원고.docx" in detail
    assert "../" not in detail


def test_upload_manuscript_later(client, upload_dir):
    res = _create(client, title="나중에 원고")
    pid = res.headers["location"].split("/")[2].split("?")[0]

    bad = client.post(f"/projects/{pid}/manuscript",
                      files={"manuscript": ("a.hwp", b"x", "application/octet-stream")})
    assert bad.status_code == 400
    assert "DOCX 파일(.docx)만" in bad.text

    ok = client.post(f"/projects/{pid}/manuscript",
                     files={"manuscript": ("2화.docx", make_docx_bytes(), DOCX_MIME)},
                     follow_redirects=False)
    assert ok.status_code == 303
    assert "원고가 업로드되었습니다" in client.get(ok.headers["location"]).text

    # 이미 원고가 있으면 덮어쓰지 않음
    again = client.post(f"/projects/{pid}/manuscript",
                        files={"manuscript": ("3화.docx", make_docx_bytes(), DOCX_MIME)})
    assert again.status_code == 400
    assert len(list((upload_dir / pid).glob("*.docx"))) == 1


def test_detail_not_found(client):
    res = client.get("/projects/9999")
    assert res.status_code == 404
    assert "작품을 찾을 수 없습니다" in res.text


def test_html_is_escaped(client):
    res = _create(client, title="<script>alert(1)</script>")
    detail = client.get(res.headers["location"]).text
    assert "<script>alert(1)</script>" not in detail
    assert "&lt;script&gt;" in detail


def _docx_with_episodes() -> bytes:
    import io
    from docx import Document
    doc = Document()
    for t in ["테스트 1권", "", "1. 시작", "2. 끝", "", "1. 시작", "", "해설 문장.", "“대사.”", "***",
              "‘속마음?’", "2. 끝", "마지막."]:
        doc.add_paragraph(t)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_detail_shows_analysis(client):
    res = _create(client, title="분석 작품", file=("원고.docx", _docx_with_episodes(), DOCX_MIME))
    page = client.get(res.headers["location"]).text
    assert "원고 분석" in page
    assert "목차를 찾아 화를 나눴습니다" in page
    assert "1. 시작" in page and "2. 끝" in page
    assert "/script-draft.xlsx" not in page  # 규칙 기반 초안 다운로드는 제공하지 않음


def test_detail_without_manuscript_has_no_download(client):
    res = _create(client, title="원고 없음")
    page = client.get(res.headers["location"]).text
    assert "원고를 업로드하면" in page
    assert "/script-draft.xlsx" not in page


def test_rule_draft_download_removed(client):
    res = _create(client, title="초안", file=("원고.docx", _docx_with_episodes(), DOCX_MIME))
    pid = res.headers["location"].split("/")[2].split("?")[0]
    assert client.get(f"/projects/{pid}/script-draft.xlsx").status_code == 404


def test_download_not_found(client):
    assert client.get("/projects/9999/script.xlsx").status_code == 404


def _pid(res):
    return res.headers["location"].split("/")[2].split("?")[0]


def test_edit_project(client):
    pid = _pid(_create(client, title="원래 제목", description="원래 설명"))
    res = client.post(f"/projects/{pid}/edit", data={"title": "  바뀐 제목 ", "description": "바뀐 설명"},
                      follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].endswith("?updated=1")
    page = client.get(res.headers["location"]).text
    assert "작품 정보가 수정되었습니다" in page
    assert "바뀐 제목" in page and "바뀐 설명" in page
    assert "바뀐 제목" in client.get("/").text  # 목록에도 반영


def test_edit_project_validation(client):
    pid = _pid(_create(client, title="원래 제목"))
    res = client.post(f"/projects/{pid}/edit", data={"title": "   ", "description": "x"})
    assert res.status_code == 400
    assert "작품명을 입력해 주세요" in res.text
    assert "<details class=\"edit-box\" open>" in res.text  # 오류 시 수정 폼 열린 상태 유지
    assert "원래 제목" in client.get(f"/projects/{pid}").text  # 저장되지 않음

    res = client.post(f"/projects/{pid}/edit", data={"title": "가" * 101})
    assert res.status_code == 400 and "100자 이하" in res.text


def test_edit_project_not_found(client):
    assert client.post("/projects/9999/edit", data={"title": "x"}).status_code == 404


def test_favicon(client):
    res = client.get("/favicon.ico")
    assert res.status_code == 200 and res.headers["content-type"] == "image/x-icon"
    assert res.content[:4] == b"\x00\x00\x01\x00"  # ICO 파일 시그니처
    assert client.get("/static/favicon.ico").status_code == 200
    assert '<link rel="icon" href="/static/favicon.ico"' in client.get("/").text


# ---------------------------------------------------------------- 작품 선택 삭제


def _docx_file(name="원고.docx"):
    return (name, make_docx_bytes(), DOCX_MIME)


def _add_related(pid: str, job_status: str = JOB_COMPLETED) -> None:
    """AI 변환 기록·인물표 생성 기록·대본 버전과 작품 폴더 안의 파일을 만든다."""
    db = SessionLocal()
    db.add(ConversionJob(project_id=int(pid), status=job_status, model="m", effort="medium"))
    db.add(BibleJob(project_id=int(pid), status=JOB_COMPLETED, model="m", effort="medium"))
    db.add(ScriptVersion(project_id=int(pid), version=1, source="ai", filename="v1.json"))
    db.commit()
    db.close()
    folder = project_files.root(int(pid))
    for rel in ("script/working.json", "script/versions/v1.json", "conversion/cache/a.json", "bible/bible.json"):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("{}", encoding="utf-8")


def _records(pid: str) -> dict:
    """작품 번호로 남아 있는 DB 기록 수."""
    db = SessionLocal()
    try:
        counts = {m.__tablename__: db.scalar(select(func.count()).select_from(m).where(m.project_id == int(pid)))
                  for m in (ConversionJob, BibleJob, ScriptVersion)}
        counts["projects"] = int(db.get(Project, int(pid)) is not None)
        return counts
    finally:
        db.close()


GONE = {"projects": 0, "conversion_jobs": 0, "bible_jobs": 0, "script_versions": 0}


def test_dashboard_has_delete_controls(client):
    _create(client, title="삭제 화면")
    page = client.get("/").text
    assert 'action="/projects/delete"' in page and "data-check-all" in page
    assert 'name="project_ids" value="1"' in page
    assert "data-delete-button disabled" in page  # 아무것도 고르지 않으면 누를 수 없음
    assert "되돌릴 수 없습니다" in page
    assert client.get("/static/js/dashboard.js").status_code == 200


def test_delete_selected_projects(client, upload_dir):
    a = _pid(_create(client, title="지울 작품 A", file=_docx_file()))
    b = _pid(_create(client, title="지울 작품 B", file=_docx_file()))
    keep = _pid(_create(client, title="남길 작품", file=_docx_file()))
    for pid in (a, b, keep):
        _add_related(pid)

    res = client.post("/projects/delete", data={"project_ids": [a, b]}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/?deleted=2"
    for pid in (a, b):
        assert _records(pid) == GONE
        assert not (upload_dir / pid).exists()
        assert client.get(f"/projects/{pid}").status_code == 404
    # 고르지 않은 작품은 그대로
    assert _records(keep) == {"projects": 1, "conversion_jobs": 1, "bible_jobs": 1, "script_versions": 1}
    assert (upload_dir / keep / "script" / "working.json").exists()
    assert not list(upload_dir.glob(".deleting-*"))  # 삭제 대기 폴더도 남지 않음

    page = client.get(res.headers["location"]).text
    assert "작품 2개와 관련 정보를 모두 삭제했습니다" in page
    assert "지울 작품 A" not in page and "남길 작품" in page


def test_delete_skips_project_with_active_ai_job(client, upload_dir):
    converting = _pid(_create(client, title="변환 중", file=_docx_file()))
    _add_related(converting, job_status=JOB_RUNNING)
    generating = _pid(_create(client, title="인물표 생성 중", file=_docx_file()))
    db = SessionLocal()
    db.add(BibleJob(project_id=int(generating), status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    done = _pid(_create(client, title="끝난 작품", file=_docx_file()))
    _add_related(done)

    res = client.post("/projects/delete", data={"project_ids": [converting, generating, done]},
                      follow_redirects=False)
    assert res.headers["location"] == "/?deleted=1&busy=2"
    assert _records(converting)["projects"] == 1 and _records(generating)["projects"] == 1
    assert (upload_dir / converting / "script" / "working.json").exists()
    assert _records(done) == GONE
    assert "진행 중인 작품 2개는 삭제하지 않았습니다" in client.get(res.headers["location"]).text


def test_delete_nothing_selected(client):
    _create(client, title="그대로 둘 작품")
    res = client.post("/projects/delete", data={}, follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/?none=1"
    page = client.get(res.headers["location"]).text
    assert "삭제할 작품을 선택해 주세요" in page and "그대로 둘 작품" in page


def test_delete_missing_project(client):
    res = client.post("/projects/delete", data={"project_ids": ["999"]}, follow_redirects=False)
    assert res.headers["location"] == "/?missing=1"
    assert "이미 삭제되어 있었습니다" in client.get(res.headers["location"]).text


def test_new_project_after_delete_starts_clean(client, upload_dir):
    """DB 가 지운 작품의 번호를 다시 쓰므로, 지운 작품의 파일·기록이 새 작품에 섞이면 안 된다."""
    _create(client, title="먼저 등록한 작품")
    old = _pid(_create(client, title="지울 최신 작품", file=_docx_file()))
    _add_related(old)
    client.post("/projects/delete", data={"project_ids": [old]})

    new = _pid(_create(client, title="새 작품", file=_docx_file("새 원고.docx")))
    assert new == old  # 같은 번호를 다시 씀
    assert [p.suffix for p in (upload_dir / new).iterdir()] == [".docx"]  # 새 원고만 있음
    assert _records(new) == {"projects": 1, "conversion_jobs": 0, "bible_jobs": 0, "script_versions": 0}
    detail = client.get(f"/projects/{new}").text
    assert "AI 대본 변환을 실행하면 이곳에 작업본 대본이 만들어집니다" in detail  # 지운 작품의 작업본이 보이지 않음


def test_delete_keeps_project_when_folder_cannot_move(client, upload_dir, monkeypatch):
    pid = _pid(_create(client, title="파일이 열린 작품", file=_docx_file()))

    def locked(project_id):
        raise PermissionError("다른 프로그램에서 사용 중")

    monkeypatch.setattr(project_files, "detach_project", locked)
    res = client.post("/projects/delete", data={"project_ids": [pid]}, follow_redirects=False)
    assert res.headers["location"] == "/?failed=1"
    assert _records(pid)["projects"] == 1 and list((upload_dir / pid).glob("*.docx"))
    assert "삭제하지 못했습니다" in client.get(res.headers["location"]).text


def test_delete_restores_folder_when_db_fails(client, upload_dir, monkeypatch):
    pid = _pid(_create(client, title="DB 오류", file=_docx_file()))
    _add_related(pid)

    def broken(*args, **kwargs):
        raise RuntimeError("DB 오류")

    monkeypatch.setattr(project_service, "delete", broken)
    res = client.post("/projects/delete", data={"project_ids": [pid]}, follow_redirects=False)
    assert res.headers["location"] == "/?failed=1"
    assert _records(pid) == {"projects": 1, "conversion_jobs": 1, "bible_jobs": 1, "script_versions": 1}
    assert (upload_dir / pid / "script" / "working.json").exists()  # 폴더가 원래 자리로 돌아옴
    assert not list(upload_dir.glob(".deleting-*"))


def test_purge_leftover_folders(client, upload_dir):
    leftover = upload_dir / ".deleting-7-abcd1234"
    (leftover / "script").mkdir(parents=True)
    (leftover / "script" / "working.json").write_text("{}", encoding="utf-8")
    project_files.purge_leftovers()
    assert not leftover.exists()
