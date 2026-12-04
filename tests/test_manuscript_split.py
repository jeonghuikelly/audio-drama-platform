"""큰 원고를 원고 조각으로 나눠 작품 하나에 담기.

실제 50MB 파일 대신 나누는 크기(config.SPLIT_SIZE_BYTES)를 아주 작게 바꿔서 시험한다.
"""
import io
import random

import pypdfium2 as pdfium
import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image
from sqlalchemy import func, select

from app import config
from app.database import SessionLocal
from app.models.manuscript_part import ManuscriptPart
from app.models.project import Project
from app.services import file_service, manuscript_split
from tests.conftest import DOCX_MIME
from tests.test_pdf import PARAS, _blank_pdf, make_book_pdf


@pytest.fixture(scope="module")
def big_pdf() -> bytes:
    return make_book_pdf(pages_min=10)


def _limit(monkeypatch, size: int) -> None:
    monkeypatch.setattr(config, "SPLIT_SIZE_BYTES", size)


def _register(client, files: dict, project_type="drama"):
    return client.post("/projects", data={"title": "큰 원고", "description": "", "project_type": project_type},
                       files=files, follow_redirects=False)


def _pid(res) -> int:
    assert res.status_code == 303, res.text[:500]
    return int(res.headers["location"].split("/")[2].split("?")[0])


def _state(pid: int) -> tuple[Project, list[ManuscriptPart]]:
    db = SessionLocal()
    try:
        project = db.get(Project, pid)
        parts = list(db.scalars(select(ManuscriptPart).where(ManuscriptPart.project_id == pid)
                                .order_by(ManuscriptPart.seq)))
        db.expunge_all()
        return project, parts
    finally:
        db.close()


def _text(path) -> str:
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


def _pages(data: bytes) -> int:
    return len(pdfium.PdfDocument(data))


def _docx_bytes(doc) -> bytes:
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _docx_limit(data: bytes, parts: int) -> int:
    """Word 조각 하나에는 스타일 등 고정 크기가 붙으므로, 그만큼 더한 나누는 크기."""
    empty = len(_docx_bytes(Document()))
    return empty + (len(data) - empty) * 3 // (parts * 2)


# ------------------------------------------------------------------ 나누기·합치기 (파일만)


def test_split_pdf_covers_all_pages_under_limit(tmp_path, big_pdf):
    path = tmp_path / "book.pdf"
    path.write_bytes(big_pdf)
    limit = len(big_pdf) // 3
    pieces = manuscript_split.split_pdf(path, limit)
    assert len(pieces) >= 3
    assert pieces[0].start == 0 and pieces[-1].end == _pages(big_pdf)
    assert all(a.end == b.start for a, b in zip(pieces, pieces[1:]))  # 빈틈·겹침 없음
    assert all(p.size <= limit or p.end - p.start == 1 for p in pieces)
    assert sum(_pages(p.data) for p in pieces) == _pages(big_pdf)


def test_split_and_merge_docx_keeps_all_paragraphs(tmp_path):
    doc = Document()
    doc.add_heading("제1장 시작", level=1)
    texts = [f"{i}번째 문단입니다. " + "가나다라마바사" * random.Random(i).randint(5, 30) for i in range(400)]
    for t in texts:
        doc.add_paragraph(t)
    data = _docx_bytes(doc)
    pieces = manuscript_split.split_docx(data, _docx_limit(data, 3))
    assert len(pieces) >= 3 and pieces[-1].end == 401
    paths = []
    for i, piece in enumerate(pieces):
        paths.append(tmp_path / f"p{i}.docx")
        paths[-1].write_bytes(piece.data)
    manuscript_split.merge_docx(paths, tmp_path / "merged.docx")
    merged = Document(str(tmp_path / "merged.docx"))
    assert [p.text for p in merged.paragraphs] == ["제1장 시작"] + texts
    assert merged.paragraphs[0].style.name == "Heading 1"  # 스타일 그대로 (오디오북 제목 찾기에 씀)


# ------------------------------------------------------------------ 큰 PDF 등록


def test_register_big_pdf_as_parts(client, upload_dir, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) * 2 // 3)  # 조각마다 3쪽 이상 (머리말 찾기는 3쪽 이상 반복)
    pid = _pid(_register(client, {"manuscript_pdf": ("큰 책.pdf", big_pdf, "application/pdf")}))
    project, parts = _state(pid)
    root = upload_dir / str(pid)
    assert len(parts) >= 3
    assert [p.seq for p in parts] == list(range(1, len(parts) + 1))
    assert parts[0].first == 1 and parts[-1].last == project.source_pdf_pages == _pages(big_pdf)
    assert all(a.last + 1 == b.first for a, b in zip(parts, parts[1:]))
    assert all(p.unit == "page" and p.pdf_stored and not p.replaced for p in parts)
    assert (root / project.source_pdf_stored).read_bytes() == big_pdf  # 나누기 전 원본 보관
    assert project.from_pdf and project.original_filename == "큰 책.docx"

    merged = _text(root / project.stored_filename)  # 합친 원고 = 조각 Word 를 순서대로
    joined = "\n".join(_text(root / p.docx_stored) for p in parts)
    assert merged.replace("\n", "") == joined.replace("\n", "")
    assert merged.startswith("프롤로그")
    for sentence in ("적정기술이란 단어가 그랬다", "물동이를 놀이하듯 굴리며"):
        assert sentence in merged

    page = client.get(f"/projects/{pid}").text
    assert "원고 조각" in page and "합친 원고 Word 다운로드" in page and f"1~{parts[0].last}쪽" in page
    assert "원고 교체</strong>" not in page  # 원고 전체 교체 대신 조각마다 교체
    assert "원고 분석" in page  # 합친 원고로 분석
    res = client.get(f"/projects/{pid}/manuscript/parts/2/pdf")
    assert res.status_code == 200 and _pages(res.content) == parts[1].last - parts[1].first + 1
    res = client.get(f"/projects/{pid}/manuscript/parts/2/docx")
    assert res.status_code == 200 and res.headers["content-type"].startswith(DOCX_MIME)
    assert client.get(f"/projects/{pid}/manuscript/parts/99/docx").status_code == 404
    assert client.get(f"/projects/{pid}/manuscript/source.pdf").content == big_pdf


def test_small_pdf_is_not_split(client, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) + 1)
    pid = _pid(_register(client, {"manuscript_pdf": ("책.pdf", big_pdf, "application/pdf")}))
    project, parts = _state(pid)
    assert parts == [] and project.from_pdf
    assert "원고 교체</strong>" in client.get(f"/projects/{pid}").text


def test_replace_part_rebuilds_merged(client, upload_dir, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) * 2 // 3)  # 조각마다 3쪽 이상 (머리말 찾기는 3쪽 이상 반복)
    pid = _pid(_register(client, {"manuscript_pdf": ("큰 책.pdf", big_pdf, "application/pdf")}))
    before, parts = _state(pid)
    root = upload_dir / str(pid)
    doc = Document()
    doc.add_paragraph("조각 둘을 고친 새 문장입니다.")
    res = client.post(f"/projects/{pid}/manuscript/parts/2/replace",
                      files={"manuscript": ("고친 조각.docx", _docx_bytes(doc), DOCX_MIME)}, follow_redirects=False)
    assert res.headers["location"] == f"/projects/{pid}?replaced=1&part=2"
    after, new_parts = _state(pid)
    merged = _text(root / after.stored_filename)
    assert "조각 둘을 고친 새 문장입니다." in merged
    assert merged.startswith("프롤로그")  # 다른 조각은 그대로
    assert after.stored_filename != before.stored_filename and not after.from_pdf
    assert new_parts[1].replaced and new_parts[1].docx_name == "고친 조각.docx"
    assert not (root / before.stored_filename).exists() and not (root / parts[1].docx_stored).exists()
    backups = sorted(p.name for p in (root / "manuscript_backups").iterdir())
    assert any(before.stored_filename in n for n in backups) and any("-part-" in n for n in backups)
    page = client.get(res.headers["location"]).text
    assert "원고 조각 2을(를) 수정한 Word로 교체" in page and "수정본" in page

    # 원고 전체 교체는 막음
    res = client.post(f"/projects/{pid}/manuscript/replace",
                      files={"manuscript": ("전체.docx", _docx_bytes(doc), DOCX_MIME)})
    assert res.status_code == 400 and "조각마다 교체" in res.text


def test_part_failure_leaves_nothing(client, upload_dir, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) * 2 // 3)  # 조각마다 3쪽 이상 (머리말 찾기는 3쪽 이상 반복)
    original = file_service.convert_pdf
    calls = []

    def failing(project_id, pdf_stored, stored_name=None):
        calls.append(pdf_stored)
        if len(calls) == 2:
            raise RuntimeError("변환 중 오류")
        return original(project_id, pdf_stored, stored_name)

    monkeypatch.setattr(file_service, "convert_pdf", failing)
    res = _register(client, {"manuscript_pdf": ("큰 책.pdf", big_pdf, "application/pdf")})
    assert res.status_code == 500
    db = SessionLocal()
    assert db.scalar(select(func.count()).select_from(Project)) == 0
    assert db.scalar(select(func.count()).select_from(ManuscriptPart)) == 0
    db.close()
    assert not any(upload_dir.iterdir()) if upload_dir.exists() else True


def test_part_without_text_becomes_empty(client, upload_dir, monkeypatch, big_pdf, tmp_path):
    """그림만 있는 쪽들로 된 조각은 빈 조각으로 두고 등록은 된다."""
    doc = pdfium.PdfDocument(big_pdf)
    blank = pdfium.PdfDocument(_blank_pdf())
    for _ in range(len(doc)):
        doc.import_pages(blank)
    buf = io.BytesIO()
    doc.save(buf)
    data = buf.getvalue()
    _limit(monkeypatch, len(data) // 3)
    pid = _pid(_register(client, {"manuscript_pdf": ("반은 그림.pdf", data, "application/pdf")}))
    project, parts = _state(pid)
    assert project.source_pdf_pages == _pages(data)
    assert _text(upload_dir / str(pid) / parts[-1].docx_stored).strip() == ""
    assert "적정기술" in _text(upload_dir / str(pid) / project.stored_filename)


def test_big_audiobook_pdf(client, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) * 2 // 3)  # 조각마다 3쪽 이상 (머리말 찾기는 3쪽 이상 반복)
    pid = _pid(_register(client, {"manuscript_pdf": ("큰 책.pdf", big_pdf, "application/pdf")},
                         project_type="audiobook"))
    page = client.get(f"/projects/{pid}").text
    assert "원고 조각" in page and 'id="audiobook"' in page
    assert "오디오북 대본을 만들지 못했습니다" not in page and "alert-error" not in page


# ------------------------------------------------------------------ 큰 Word 등록


def _picture_docx(paragraphs: int = 3) -> bytes:
    rng = random.Random(1)
    img = Image.frombytes("RGB", (200, 200), bytes(rng.getrandbits(8) for _ in range(200 * 200 * 3)))
    png = io.BytesIO()
    img.save(png, "PNG")
    doc = Document()
    for i in range(paragraphs):
        doc.add_paragraph(f"{i + 1}번째 문단. " + PARAS[i % len(PARAS)])
        doc.add_picture(io.BytesIO(png.getvalue()), width=Inches(1))
    return _docx_bytes(doc)


def test_big_docx_strips_pictures_without_split(client, upload_dir, monkeypatch):
    data = _picture_docx()
    _limit(monkeypatch, len(data) // 2)  # 그림을 빼면 이보다 작아짐
    pid = _pid(_register(client, {"manuscript": ("그림 많은 원고.docx", data, DOCX_MIME)}))
    project, parts = _state(pid)
    assert parts == []
    stored = upload_dir / str(pid) / project.stored_filename
    assert stored.stat().st_size < len(data) // 2
    doc = Document(str(stored))
    assert not doc.inline_shapes and "1번째 문단." in _text(stored)
    assert not (upload_dir / str(pid) / "source").exists()  # 나누기 전 Word 는 지움
    assert project.original_filename == "그림 많은 원고.docx"


def test_big_docx_split_into_parts(client, upload_dir, monkeypatch):
    doc = Document()
    texts = [f"{i}번째 문단. " + "".join(random.Random(i).choice("가나다라마바사아자차카타파하") for _ in range(200))
             for i in range(300)]
    for t in texts:
        doc.add_paragraph(t)
    data = _docx_bytes(doc)
    _limit(monkeypatch, _docx_limit(data, 3))
    pid = _pid(_register(client, {"manuscript": ("긴 원고.docx", data, DOCX_MIME)}))
    project, parts = _state(pid)
    root = upload_dir / str(pid)
    assert len(parts) >= 3 and all(p.unit == "para" and not p.pdf_stored for p in parts)
    assert parts[0].first == 1 and parts[-1].last == 300
    assert [p.text for p in Document(str(root / project.stored_filename)).paragraphs] == texts
    page = client.get(f"/projects/{pid}").text
    assert f"1~{parts[0].last}문단" in page and "/parts/1/pdf" not in page

    new = Document()
    new.add_paragraph("마지막 조각을 바꿈")
    client.post(f"/projects/{pid}/manuscript/parts/{len(parts)}/replace",
                files={"manuscript": ("끝.docx", _docx_bytes(new), DOCX_MIME)})
    project, _ = _state(pid)
    merged = [p.text for p in Document(str(root / project.stored_filename)).paragraphs]
    assert merged[0] == texts[0] and merged[-1] == "마지막 조각을 바꿈" and texts[-1] not in merged


def test_delete_project_removes_parts(client, monkeypatch, big_pdf):
    _limit(monkeypatch, len(big_pdf) * 2 // 3)  # 조각마다 3쪽 이상 (머리말 찾기는 3쪽 이상 반복)
    pid = _pid(_register(client, {"manuscript_pdf": ("큰 책.pdf", big_pdf, "application/pdf")}))
    client.post("/projects/delete", data={"project_ids": [pid]})
    db = SessionLocal()
    assert db.scalar(select(func.count()).select_from(ManuscriptPart)) == 0
    db.close()


def test_attach_big_docx_to_project_without_manuscript(client, upload_dir, monkeypatch):
    data = _picture_docx()
    _limit(monkeypatch, len(data) // 2)
    pid = _pid(_register(client, {}))
    res = client.post(f"/projects/{pid}/manuscript", files={"manuscript": ("나중 원고.docx", data, DOCX_MIME)},
                      follow_redirects=False)
    assert res.status_code == 303
    project, _ = _state(pid)
    assert not Document(str(upload_dir / str(pid) / project.stored_filename)).inline_shapes
