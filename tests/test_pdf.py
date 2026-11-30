"""PDF 원고 → Word 변환: 변환기(문단·제목·쪽·머리말), 신규 등록(PDF), 변환된 Word·원본 PDF 내려받기, 원고 교체."""
import io
from pathlib import Path
from urllib.parse import unquote

import pytest
from docx import Document
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas
from sqlalchemy import select

from app.database import SessionLocal
from app.models.conversion import JOB_RUNNING, ConversionJob
from app.models.project import Project
from app.services import pdf_converter
from tests.conftest import DOCX_MIME, make_docx_bytes

FONT = "HYSMyeongJo-Medium"  # reportlab 내장 한글 CID 글꼴 (글꼴 파일 없이 한글 PDF 생성)
pdfmetrics.registerFont(UnicodeCIDFont(FONT))
W, H, LEFT, RIGHT = 420, 595, 50, 370

PARAS = [
    "어떤 단어가 사냥매처럼 마음속에 내리꽂히거나 저녁 강물처럼 흘러 들어올 때가 있다. 적정기술이란 단어가 그랬다. " * 3,
    "아프리카 어느 마을 식수가 부족해 아이들은 아침 일찍 물동이를 지고 물을 길러 나선다. 몇 시간을 걸어가서 물을 길어 온다. " * 5,
    "그후 아이들의 삶은 달라졌다. 아이들은 물을 꽉 채운 물동이를 놀이하듯 굴리며 돌아온다. " * 6,
]


def _wrap(text: str, size: float, indent: float) -> list[tuple[float, str]]:
    lines, cur, ind = [], "", indent
    for ch in text:
        if pdfmetrics.stringWidth(cur + ch, FONT, size) > RIGHT - LEFT - ind:
            lines.append((ind, cur))
            cur, ind = "", 0
        cur += ch
    lines.append((ind, cur))
    return lines


def make_book_pdf(pages_min: int = 3) -> bytes:
    """책 모양 PDF: 쪽마다 머리말 '당신이 옳다'와 쪽 번호, 큰 제목 2개, 들여쓰기 문단, 쪽을 넘어가는 문단."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    state = {"y": H - 90, "page": 1}

    def finish_page():
        c.setFont(FONT, 8)
        c.drawString(LEFT, H - 30, "당신이 옳다")
        c.drawCentredString(W / 2, 20, str(state["page"]))
        c.showPage()
        state["page"] += 1
        state["y"] = H - 90

    c.setFont(FONT, 18)
    c.drawString(LEFT, state["y"], "프롤로그")
    state["y"] -= 40
    c.setFont(FONT, 13)
    c.drawString(LEFT, state["y"], "소박한 집밥 같은 치유")
    state["y"] -= 30
    paras = PARAS * 3
    for text in paras:
        for ind, ln in _wrap(text, 10, 10):
            if state["y"] < 70:
                finish_page()
            c.setFont(FONT, 10)
            c.drawString(LEFT + ind, state["y"], ln)
            state["y"] -= 16
        state["y"] -= 4
    while state["page"] <= pages_min:
        finish_page()
    finish_page()
    c.save()
    return buf.getvalue()


def _blank_pdf() -> bytes:
    """글자가 없는 PDF (스캔 이미지 PDF 대신: 사각형만 있음)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.rect(50, 50, 200, 200, fill=1)
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture(scope="module")
def book_pdf() -> bytes:
    return make_book_pdf()


# ------------------------------------------------------------------ 변환기


def test_convert_book_pdf(tmp_path, book_pdf):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(book_pdf)
    result = pdf_converter.convert(pdf, tmp_path / "book.docx")
    doc = Document(str(tmp_path / "book.docx"))
    assert result.pages >= 3 and len(doc.sections) == result.pages  # PDF 한 쪽 = Word 구역 하나
    texts = [p.text for p in doc.paragraphs]
    styles = [p.style.name for p in doc.paragraphs]
    assert texts[0] == "프롤로그" and styles[0] == "Heading 1"
    assert texts[1] == "소박한 집밥 같은 치유" and styles[1] == "Heading 2"
    assert result.headings == 2
    # 머리말('당신이 옳다')과 쪽 번호는 뺌
    assert not any(t.strip() == "당신이 옳다" or t.strip().isdigit() for t in texts)
    assert result.removed >= result.pages * 2 - 2
    # 문단: 인쇄된 줄은 문단 안의 줄바꿈, 글자는 원문 그대로
    # (줄 끝 띄어쓰기는 PDF 에 남지 않으므로 띄어쓰기를 빼고 비교 — 줄 잇기 때 띄어쓰기는 원고 정리 단계가 정함)
    body = [p for p in doc.paragraphs if p.style.name == "Normal"]
    assert "\n" in body[0].text
    assert "".join(body[0].text.split()) == "".join(PARAS[0].split())
    assert "".join(body[1].text.split()) == "".join(PARAS[1].split())
    # 쪽을 넘어가며 끊긴 문단은 두 문단으로 남음 (원고 정리 단계가 이어 붙임) → 문단 수가 원래보다 많음
    assert len(body) > len(PARAS) * 3


def test_converted_docx_works_with_audiobook_parser(tmp_path, book_pdf):
    """변환한 Word 를 오디오북 원고 정리가 그대로 읽는다. (제목 인식, 쪽 경계 문단 잇기)"""
    from app.services import audiobook_parser

    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(book_pdf)
    pdf_converter.convert(pdf, tmp_path / "book.docx")
    parsed = audiobook_parser.parse_book(tmp_path / "book.docx")
    headings = [b.text for b in parsed.blocks if b.kind == audiobook_parser.HEADING]
    paras = [b for b in parsed.blocks if b.kind == audiobook_parser.PARAGRAPH]
    assert headings[:2] == ["프롤로그", "소박한 집밥 같은 치유"]
    assert len(paras) == len(PARAS) * 3  # 쪽 경계에서 끊긴 문단이 다시 이어짐
    assert any(getattr(b, "merged", 0) for b in paras)


@pytest.mark.parametrize("data, message", [
    (_blank_pdf(), "글자를 찾지 못했습니다"),
    (b"%PDF-1.4 broken", "PDF 파일을 열 수 없습니다"),
])
def test_convert_errors(tmp_path, data, message):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(data)
    with pytest.raises(pdf_converter.PdfConvertError, match=message):
        pdf_converter.convert(pdf, tmp_path / "x.docx")
    assert not (tmp_path / "x.docx").exists()


def test_encrypted_pdf(tmp_path):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H), encrypt="secret")
    c.setFont(FONT, 10)
    c.drawString(50, 500, "암호가 걸린 문서입니다. " * 3)
    c.save()
    pdf = tmp_path / "locked.pdf"
    pdf.write_bytes(buf.getvalue())
    with pytest.raises(pdf_converter.PdfConvertError, match="암호"):
        pdf_converter.convert(pdf, tmp_path / "locked.docx")


# ------------------------------------------------------------------ 등록·내려받기·교체


def _register_pdf(client, pdf: bytes, name="당신이 옳다.pdf", project_type="drama", **extra):
    return client.post("/projects", data={"title": "PDF 작품", "description": "", "project_type": project_type,
                                          **extra},
                       files={"manuscript_pdf": (name, pdf, "application/pdf")}, follow_redirects=False)


def _project(pid: int) -> Project:
    db = SessionLocal()
    try:
        return db.get(Project, pid)
    finally:
        db.close()


def test_register_with_pdf_and_download(client, upload_dir, book_pdf):
    page = client.get("/projects/new").text
    assert page.index("원고 파일 (PDF)") < page.index("원고 파일 (DOCX)")  # 설명 다음에 PDF, 그다음 DOCX
    assert 'name="manuscript_pdf"' in page and 'name="manuscript"' in page

    res = _register_pdf(client, book_pdf)
    assert res.status_code == 303
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    project = _project(pid)
    from app.database import SessionLocal
    from app.services import project_service
    db = SessionLocal()
    assert project_service.status(db, project) == "uploaded" and project.from_pdf  # 원고가 있으면 '원고 업로드 완료'
    db.close()
    assert project.original_filename == "당신이 옳다.docx" and project.source_pdf_filename == "당신이 옳다.pdf"
    assert project.source_pdf_pages >= 3
    assert (upload_dir / str(pid) / project.stored_filename).exists()
    assert (upload_dir / str(pid) / project.source_pdf_stored).read_bytes() == book_pdf  # 원본 PDF 보관

    page = client.get(f"/projects/{pid}").text
    assert "PDF에서 변환" in page and "변환된 Word 다운로드" in page and "원고 교체" in page
    assert "당신이 옳다.pdf" in page and "원고 분석" in page

    res = client.get(f"/projects/{pid}/manuscript/download")
    assert res.status_code == 200 and res.headers["content-type"].startswith(DOCX_MIME)
    assert unquote(res.headers["content-disposition"]).endswith("당신이 옳다.docx")
    assert Document(io.BytesIO(res.content)).paragraphs[0].text == "프롤로그"
    res = client.get(f"/projects/{pid}/manuscript/source.pdf")
    assert res.status_code == 200 and res.content == book_pdf


def test_register_pdf_errors_leave_nothing(client, upload_dir, book_pdf):
    # PDF 와 DOCX 를 함께 올리면 안 됨
    res = client.post("/projects", data={"title": "둘 다", "description": ""},
                      files={"manuscript_pdf": ("a.pdf", book_pdf, "application/pdf"),
                             "manuscript": ("a.docx", make_docx_bytes(), DOCX_MIME)})
    assert res.status_code == 400 and "DOCX 또는 PDF 중 하나만" in res.text
    # 글자가 없는 PDF, PDF 가 아닌 파일, 확장자 틀림
    assert "글자를 찾지 못했습니다" in _register_pdf(client, _blank_pdf()).text
    assert "올바른 PDF 파일이 아닙니다" in _register_pdf(client, b"not a pdf at all").text
    assert "PDF 파일(.pdf)만" in _register_pdf(client, book_pdf, name="책.txt").text
    db = SessionLocal()
    try:
        assert db.scalars(select(Project)).all() == []  # 실패하면 작품도 파일도 남지 않음
    finally:
        db.close()
    assert not [p for p in upload_dir.iterdir() if p.name != ".gitkeep"] if upload_dir.exists() else True


def test_docx_registration_unchanged(client):
    res = client.post("/projects", data={"title": "DOCX 작품", "description": ""},
                      files={"manuscript": ("원고.docx", make_docx_bytes(), DOCX_MIME)}, follow_redirects=False)
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    project = _project(pid)
    assert project.original_filename == "원고.docx" and not project.from_pdf and not project.source_pdf_filename
    page = client.get(f"/projects/{pid}").text
    assert "원고 Word 다운로드" in page and "PDF에서 변환" not in page and "원본 PDF" not in page
    assert client.get(f"/projects/{pid}/manuscript/source.pdf").status_code == 404


def test_replace_manuscript_with_edited_word(client, upload_dir, book_pdf):
    pid = int(_register_pdf(client, book_pdf).headers["location"].split("/")[2].split("?")[0])
    converted = _project(pid).stored_filename

    res = client.post(f"/projects/{pid}/manuscript/replace",
                      files={"manuscript": ("당신이 옳다 수정.docx", make_docx_bytes("제1화. 고친 원고입니다."), DOCX_MIME)},
                      follow_redirects=False)
    assert res.status_code == 303 and "replaced=1" in res.headers["location"]
    project = _project(pid)
    assert project.stored_filename != converted and project.original_filename == "당신이 옳다 수정.docx"
    assert not project.from_pdf and project.converted_filename == converted  # PDF 정보는 남김
    backups = list((upload_dir / str(pid) / "manuscript_backups").glob(f"*-{converted}"))
    assert len(backups) == 1 and not (upload_dir / str(pid) / converted).exists()  # 이전 원고는 백업으로
    page = client.get(res.headers["location"]).text
    assert "원고를 수정한 Word로 교체했습니다" in page and "수정본으로 교체됨" in page and "원고 Word 다운로드" in page
    res = client.get(f"/projects/{pid}/manuscript/download")
    assert Document(io.BytesIO(res.content)).paragraphs[0].text == "제1화. 고친 원고입니다."

    # DOCX 가 아니면 교체하지 않음
    res = client.post(f"/projects/{pid}/manuscript/replace", files={"manuscript": ("x.pdf", book_pdf, "application/pdf")})
    assert res.status_code == 400 and "DOCX 파일(.docx)만" in res.text
    assert _project(pid).original_filename == "당신이 옳다 수정.docx"


def test_replace_blocked_while_ai_job_running(client, book_pdf):
    pid = int(_register_pdf(client, book_pdf).headers["location"].split("/")[2].split("?")[0])
    db = SessionLocal()
    db.add(ConversionJob(project_id=pid, seq=1, work=1, status=JOB_RUNNING, model="m", effort="medium"))
    db.commit()
    db.close()
    before = _project(pid).stored_filename
    res = client.post(f"/projects/{pid}/manuscript/replace",
                      files={"manuscript": ("새.docx", make_docx_bytes(), DOCX_MIME)})
    assert res.status_code == 400 and "AI 작업이 진행 중" in res.text
    assert _project(pid).stored_filename == before


def test_audiobook_from_pdf_and_replace_rebuilds(client, book_pdf):
    """오디오북을 PDF 로 등록 → 변환한 Word 로 대본이 만들어지고, 원고를 교체하면 새 원고로 다시 만든다."""
    res = _register_pdf(client, book_pdf, project_type="audiobook", book_number="07", narrator="홍길동", worker="율아")
    pid = int(res.headers["location"].split("/")[2].split("?")[0])
    from app.services import audiobook_service

    page = client.get(f"/projects/{pid}").text
    assert "PDF에서 변환" in page
    book = audiobook_service.load_book(pid)
    assert book is not None and book["source_file"] == _project(pid).stored_filename
    assert any("프롤로그" in (b.get("text") or "") for b in book["blocks"])

    client.post(f"/projects/{pid}/manuscript/replace",
                files={"manuscript": ("수정.docx", make_docx_bytes("제1장. 고친 책입니다."), DOCX_MIME)})
    client.get(f"/projects/{pid}")  # 상세 화면을 열 때 새 원고로 다시 만듦 (이전 대본은 백업)
    rebuilt = audiobook_service.load_book(pid)
    assert rebuilt["source_file"] == _project(pid).stored_filename != book["source_file"]
    assert audiobook_service.list_backups(pid)
