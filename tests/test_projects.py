"""작품 등록 / 목록 / 업로드 / 상세 화면 테스트."""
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
    assert "1화 원고.docx" in page
    assert "원고 업로드 완료" in page

    # 상세 화면
    detail = client.get(location)
    assert detail.status_code == 200
    assert "작품이 등록되었습니다" in detail.text
    assert "업로드 완료" in detail.text
    assert saved[0].name in detail.text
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
    big = make_docx_bytes() + b"0" * (1024 * 1024 + 10)  # 테스트 제한 1MB 초과
    res = _create(client, file=("큰파일.docx", big, DOCX_MIME))
    assert res.status_code == 400
    assert "1MB 이하" in res.text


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
    assert "/script-draft.xlsx" in page


def test_detail_without_manuscript_has_no_download(client):
    res = _create(client, title="원고 없음")
    page = client.get(res.headers["location"]).text
    assert "원고를 업로드하면" in page
    assert "/script-draft.xlsx" not in page


def test_download_script_draft(client):
    import io
    from urllib.parse import unquote
    from openpyxl import load_workbook

    res = _create(client, title="다운로드/작품", file=("원고.docx", _docx_with_episodes(), DOCX_MIME))
    pid = res.headers["location"].split("/")[2].split("?")[0]
    dl = client.get(f"/projects/{pid}/script-draft.xlsx")
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("application/vnd.openxmlformats")
    disposition = unquote(dl.headers["content-disposition"])
    assert "다운로드_작품 SCver1_" in disposition and "_초안.xlsx" in disposition  # 파일명 금지문자 치환
    ws = load_workbook(io.BytesIO(dl.content)).worksheets[0]
    values = [ws.cell(r, 4).value for r in range(1, ws.max_row + 1)]
    assert "대사." in values and "(속) 속마음?" in values and "***" in values
    assert [ws.cell(r, 2).value for r in (2,)] == ["1. 시작"]


def test_download_without_manuscript(client):
    res = _create(client, title="원고 없음")
    pid = res.headers["location"].split("/")[2].split("?")[0]
    dl = client.get(f"/projects/{pid}/script-draft.xlsx")
    assert dl.status_code == 400
    assert "원고 파일이 없습니다" in dl.text


def test_download_not_found(client):
    assert client.get("/projects/9999/script-draft.xlsx").status_code == 404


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
