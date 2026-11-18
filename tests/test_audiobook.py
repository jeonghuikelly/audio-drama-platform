"""오디오북: 작품 유형, 원고 정리(줄 잇기·쪽 경계), 문장 분리, 괄호 삭제, 파일 분할, XLSX/ZIP."""
import io
import re
import zipfile
from datetime import date
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from app.services import audiobook_parser, audiobook_script, audiobook_sentences, audiobook_xlsx
from app.services.audiobook_parser import SpacingModel, decide_join
from tests.conftest import DOCX_MIME

SAMPLES = Path(__file__).resolve().parent.parent / "docs" / "samples"


# ---------------------------------------------------------------- 문장 분리 (1차 규칙표)


@pytest.mark.parametrize("text, expected", [
    ("왜 그럴까. 왜 실패하는가? 정말!", ["왜 그럴까.", "왜 실패하는가?", "정말!"]),
    # 안긴 따옴표 문장은 나누지 않는다 (1-c)
    ("나는 “별것 아니다. 괜찮다. 버텨라” 하고 얘기했다. 맞는 말이다.",
     ["나는 “별것 아니다. 괜찮다. 버텨라” 하고 얘기했다.", "맞는 말이다."]),
    ("“거의 다 지워진 것 같아요. 정말요”라는 단말마다. 끝.", ["“거의 다 지워진 것 같아요. 정말요”라는 단말마다.", "끝."]),
    # 따옴표만으로 된 문장은 안의 문장마다 나눈다
    ("“A다. B다.” C다.", ["“A다.", "B다.”", "C다."]),
    # 괄호 안은 나누지 않고, 문장 뒤의 괄호는 따로 (4-b, 4-c)
    ("때문이다. (나는 은퇴하였다. 절반이다.) 그래서다.", ["때문이다.", "(나는 은퇴하였다. 절반이다.)", "그래서다."]),
    # 숫자·약어의 점은 문장 끝이 아니다
    ("앨프리드 P. 슬론의 책. 평균 45.2배다. 1. 언론", ["앨프리드 P. 슬론의 책.", "평균 45.2배다.", "1. 언론"]),
])
def test_split_sentences(text, expected):
    assert audiobook_sentences.split_sentences(text) == expected


def test_review_flags_for_human_rules():
    assert "colon" in audiobook_sentences.review_flags("조건 : 필요와 기능")
    assert "dash" in audiobook_sentences.review_flags("적산가옥―일제 시대의 집―의")
    assert "ellipsis" in audiobook_sentences.review_flags("저기…… 있잖아 그게")


# ---------------------------------------------------------------- 괄호 삭제 / 파일명


def test_remove_parentheses_records_edits():
    read, edits = audiobook_script.remove_parentheses("큰 공（드럼통） 모양의 물통을 만들었다.")
    assert read == "큰 공 모양의 물통을 만들었다."
    assert edits == [["（드럼통）", ""]]
    # 괄호만으로 된 문장은 지우지 않는다 (예외 규칙)
    assert audiobook_script.remove_parentheses("(다음날)") == ("(다음날)", [])


def test_build_filename_format():
    name = audiobook_xlsx.build_filename("당신이 옳다", 11, 57, "07", 1, "홍길동", "율아", date(2026, 11, 18))
    assert name == "book_당신이 옳다_(11~57)_07-1_홍길동_261118율아.xlsx"
    assert "/" not in audiobook_xlsx.build_filename("a/b", 1, 2, "07", 1, "x", "", date(2026, 1, 1))
    assert audiobook_xlsx.sheet_name("홍길동") == "홍길동성우님"


# ---------------------------------------------------------------- 줄 잇기 (W-1)


def _model():
    texts = ["사람을 살리는 개념이라니 심플하고 아름다웠다 매혹당하지 않을 수 없었다",
             "그 사람의 마음은 강물처럼 흘러 들어올 때가 있다 그 사람은 웃었다"] * 5
    return SpacingModel(texts)


def test_decide_join_rules():
    m = _model()
    width = 20
    assert decide_join("그가 말했다.", "그리고", width, m) == (" ", True)  # 문장부호 뒤
    assert decide_join("짧은 줄", "다음", width, m)[0] == " "  # 짧은 줄 = 의도된 줄바꿈
    assert decide_join("주위를 보면 마음이 아픈 사람 천지", "다. 근래에", width, m) == ("", True)  # 어미 한 글자
    sep, _ = decide_join("이런 사람을 살리는 개념이라니 심플하고 아름", "다웠다", width, m)
    assert sep == ""


# ---------------------------------------------------------------- 원고 정리 (DOCX)


LONG = "가나다라마바사아자차카타파하 가나다라마바사아자차카타"  # 한 줄을 꽉 채우는 길이


def make_book_docx() -> bytes:
    doc = Document()
    doc.add_paragraph("테스트 책")
    doc.add_paragraph("• 차례")
    doc.add_paragraph("프롤로그 시작하며 5")
    doc.add_paragraph("첫째 이야기 9")
    doc.add_paragraph("둘째 이야기 20")
    doc.add_paragraph("프롤로그")
    body = doc.add_paragraph()
    body.add_run(f"{LONG}\n{LONG}\n그는 웃었다. “좋아요.” 하고 말했다. 큰 공（드럼통） 모양이다.")
    for _ in range(12):  # 줄 폭 추정용 본문
        doc.add_paragraph(f"{LONG}\n{LONG}\n{LONG}\n짧은 끝줄이다.")
    doc.add_paragraph("첫째 이야기", style="Heading 2")
    p1 = doc.add_paragraph()
    p1.add_run(f"{LONG}\n쪽이 넘어가는 곳에서 끊긴 문장의 앞부분이 여기에 있고 그 뒤")  # 마지막 줄이 꽉 참, 문장 안 끝남
    doc.add_paragraph("에 이어지는 말이다. 다음 문장.")
    doc.add_paragraph("둘째 이야기", style="Heading 2")
    doc.add_paragraph("마지막 문단이다.")
    doc.add_paragraph("초판 1쇄 2018년 10월 10일")
    doc.add_paragraph("펴낸이 아무개")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_parse_book_structure(tmp_path):
    path = tmp_path / "book.docx"
    path.write_bytes(make_book_docx())
    book = audiobook_parser.parse_book(path)
    texts = [b.text for b in book.blocks]
    assert texts[0] == "프롤로그"  # 표지·차례 제외
    assert not any("초판" in t or "펴낸이" in t for t in texts)  # 판권면 제외
    assert texts[-1] == "마지막 문단이다."  # 판권 바로 앞의 본문 문장은 남김
    assert [t.page for t in book.toc] == [5, 9, 20]
    assert all(t.block is not None for t in book.toc)
    heading = next(b for b in book.blocks if b.text == "첫째 이야기")
    assert heading.kind == audiobook_parser.HEADING and heading.toc_page == 9
    merged = next(b for b in book.blocks if "끊긴 문장" in b.text)
    assert "이어지는 말이다" in merged.text  # 쪽 경계 문단 잇기 (W-2)
    assert getattr(merged, "merged", 0) == 1
    assert "\n" not in "".join(texts)

    lines = audiobook_script.build_lines(book)
    kinds = [ln.kind for ln in lines]
    assert kinds[0] == "heading" and kinds[1] == "blank"
    assert lines[-1].kind != "blank"
    paren = next(ln for ln in lines if "드럼통" in ln.text)
    assert paren.read == "큰 공 모양이다." and paren.edits == [["（드럼통）", ""]]


# ---------------------------------------------------------------- 화면 / 내려받기


def _create_audiobook(client, **extra):
    data = {"title": "테스트 책", "description": "", "project_type": "audiobook",
            "book_number": "07", "narrator": "홍길동", "worker": "율아"}
    data.update(extra)
    return client.post("/projects", data=data,
                       files={"manuscript": ("책.docx", make_book_docx(), DOCX_MIME)}, follow_redirects=False)


def test_drama_is_default_type(client):
    res = client.post("/projects", data={"title": "드라마", "description": ""},
                      files={"manuscript": ("", b"", "application/octet-stream")}, follow_redirects=False)
    assert res.status_code == 303
    page = client.get(res.headers["location"]).text
    assert "오디오드라마" in page and "AI 대본 변환" in page
    assert "오디오북 대본" not in page


def test_audiobook_flow(client):
    res = _create_audiobook(client)
    assert res.status_code == 303
    detail = client.get("/projects/1").text
    assert "오디오북 대본" in detail and "AI 대본 변환" not in detail
    assert "대본 · 파일 나누기" in detail

    page = client.get("/projects/1/audiobook")
    assert page.status_code == 200
    assert "파일 목록" in page.text and "자동분할은 파일당 900행 이내로 분할을 진행합니다" in page.text
    assert "파일 나누는 위치" not in page.text and "검토 목록" not in page.text
    assert "book_테스트 책_(5~" in page.text  # 차례 쪽 번호로 시작 쪽

    # 쪽 범위 저장 + 잘못된 값 거부
    bad = client.post("/projects/1/audiobook/parts",
                      data={"count": "1", "page_from_0": "50", "page_to_0": "10", "include_0": "1"})
    assert bad.status_code == 400 and "끝 쪽이 시작 쪽보다" in bad.text
    ok = client.post("/projects/1/audiobook/parts",
                     data={"count": "1", "page_from_0": "11", "page_to_0": "57", "include_0": "1"},
                     follow_redirects=False)
    assert ok.status_code == 303

    res = client.get("/projects/1/audiobook/parts/0.xlsx")
    assert res.status_code == 200
    disp = res.headers["content-disposition"]
    today = date.today().strftime("%y%m%d")
    assert re.search(r"filename\*=UTF-8''", disp)
    from urllib.parse import unquote
    assert unquote(disp.split("UTF-8''")[1]) == f"book_테스트 책_(11~57)_07-1_홍길동_{today}율아.xlsx"
    ws = openpyxl.load_workbook(io.BytesIO(res.content)).worksheets[0]
    assert ws.title == "홍길동성우님"
    assert ws["C2"].value.startswith("책내용 원본")
    assert ws["B4"].value == 1 and ws["D4"].value == 1 and ws["C4"].value == "프롤로그"
    assert ws["C5"].value is None and ws["B5"].value == 2  # 빈 행에도 라인 번호
    row = next(r for r in range(4, ws.max_row + 1) if "드럼통" in (ws.cell(r, 3).value or ""))
    assert ws.cell(r := row, 5).value == "큰 공 모양이다." and ws.cell(r, 7).value == "（드럼통）"

    z = client.get("/projects/1/audiobook.zip")
    assert z.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert names == [f"book_테스트 책_(11~57)_07-1_홍길동_{today}율아.xlsx"]


def test_audiobook_split_and_exclude(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    from app.services import audiobook_service
    book = audiobook_service.load_book(1)
    second = next(i for i, b in enumerate(book["blocks"]) if b["text"] == "첫째 이야기")
    res = client.post("/projects/1/audiobook/split", data={"start": [str(second)]}, follow_redirects=False)
    assert res.status_code == 303
    book = audiobook_service.load_book(1)
    assert [p["start_block"] for p in book["parts"]] == [0, second]
    assert book["parts"][1]["page_from"] == 9 and book["parts"][0]["page_to"] == 8  # 차례 쪽 - 1

    # 첫 파일 제외 → 순번은 포함한 파일 기준으로 1번
    client.post("/projects/1/audiobook/parts", data={
        "count": "2", "page_from_0": "5", "page_to_0": "8", "page_from_1": "9", "page_to_1": "25", "include_1": "1"})
    page = client.get("/projects/1/audiobook").text
    assert "_(9~25)_07-1_홍길동_" in page
    assert client.get("/projects/1/audiobook/parts/0.xlsx").status_code == 400  # 제외한 파일

    # 제목이 아닌 곳에서는 나눌 수 없음
    body = next(i for i, b in enumerate(book["blocks"]) if b["kind"] == "paragraph")
    bad = client.post("/projects/1/audiobook/split", data={"start": [str(body)]})
    assert bad.status_code == 400


def test_audiobook_requires_filename_fields(client):
    _create_audiobook(client, book_number="", narrator="")
    page = client.get("/projects/1/audiobook").text
    assert "입력 필요: 도서번호, 성우 이름" in page
    assert client.get("/projects/1/audiobook/parts/0.xlsx").status_code == 400
    bad = client.post("/projects/1/audiobook/meta", data={"book_number": "07/../", "narrator": "a", "worker": ""})
    assert bad.status_code == 400
    ok = client.post("/projects/1/audiobook/meta", data={"book_number": "07", "narrator": "홍길동", "worker": ""},
                     follow_redirects=False)
    assert ok.status_code == 303
    assert client.get("/projects/1/audiobook/parts/0.xlsx").status_code == 200


def test_type_locked_after_work_started(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")  # 대본 생성
    res = client.post("/projects/1/edit", data={"title": "테스트 책", "description": "", "project_type": "drama"})
    assert res.status_code == 400 and "유형을 바꿀 수 없습니다" in res.text


def test_invalid_type_rejected(client):
    res = client.post("/projects", data={"title": "x", "description": "", "project_type": "movie"},
                      files={"manuscript": ("", b"", "application/octet-stream")})
    assert res.status_code == 400 and "작품 유형" in res.text


def test_drama_project_has_no_audiobook_page(client):
    client.post("/projects", data={"title": "드라마", "description": ""},
                files={"manuscript": ("", b"", "application/octet-stream")})
    assert client.get("/projects/1/audiobook").status_code == 404


def test_old_database_gets_new_columns(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    from app import database
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, title VARCHAR(100))"))
        conn.execute(text("INSERT INTO projects (id, title) VALUES (1, '예전 작품')"))
    monkeypatch.setattr(database, "engine", eng)
    database._add_missing_columns()
    cols = {c["name"] for c in inspect(eng).get_columns("projects")}
    assert {"project_type", "book_number", "narrator", "worker"} <= cols
    with eng.connect() as conn:
        assert conn.execute(text("SELECT project_type, title FROM projects")).one() == ("drama", "예전 작품")


# ---------------------------------------------------------------- 샘플 기준 (저작권 자료, 없으면 건너뜀)


@pytest.mark.skipif(not (SAMPLES / "book_당신이 옳다.docx").exists(), reason="docs/samples 없음")
def test_sample_sentence_split_accuracy():
    import difflib
    from tools.evaluate_audiobook import load_sample
    book = audiobook_parser.parse_book(SAMPLES / "book_당신이 옳다.docx")
    ours = [ln.text for ln in audiobook_script.build_lines(book)]
    sample = load_sample(SAMPLES / "book_당신이 옳다_(11~57)_07-1_홍길동_YYMMDD.xlsx")
    norm = lambda s: re.sub(r"\s", "", s)  # noqa: E731
    start = next(i for i, t in enumerate(ours) if norm(t) == norm(sample[0]))
    sm = difflib.SequenceMatcher(a=[norm(x) for x in sample], b=[norm(x) for x in ours[start:start + 760]],
                                 autojunk=False)
    matched = sum(size for _, _, size in sm.get_matching_blocks())
    assert matched / len(sample) >= 0.88  # 사람이 고친 문장이 있어 100%는 불가 (측정값 약 92%)


def test_rule_catalog_covers_all_flags():
    import json
    catalog = json.loads((Path(__file__).resolve().parent.parent / "app" / "resources" / "rules"
                          / "audiobook_rules.json").read_text(encoding="utf-8"))
    flags = {r.get("flag") for r in catalog["rules"]}
    assert set(audiobook_parser.FLAG_LABELS) <= flags
    assert all(r["handling"] in {"auto", "auto_flag", "flag", "phase2", "human"} for r in catalog["rules"])


# ---------------------------------------------------------------- 수정본 업로드 (파일 하나씩 교체)


def _download_part(client, index=0):
    res = client.get(f"/projects/1/audiobook/parts/{index}.xlsx")
    assert res.status_code == 200
    return openpyxl.load_workbook(io.BytesIO(res.content))


def _xlsx_bytes(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload(client, wb, index=0, name="book_테스트 책_(5~25)_07-1_홍길동_261118율아.xlsx"):
    return client.post(f"/projects/1/audiobook/parts/{index}/upload",
                       files={"file": (name, _xlsx_bytes(wb), "application/octet-stream")})


def _row_of(ws, needle):
    return next(r for r in range(4, ws.max_row + 1) if needle in str(ws.cell(r, 3).value or ""))


def test_upload_edit_preview_apply(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    wb = _download_part(client)
    ws = wb.worksheets[0]
    r = _row_of(ws, "그는 웃었다.")
    ws.cell(r, 5).value = "그는 웃었다요."  # 읽을 내용만 수정
    ws.cell(r, 7).value, ws.cell(r, 8).value = "웃었다", "웃었다요"  # 처리 전/후 기록
    preview = _upload(client, wb)
    assert preview.status_code == 200
    assert "수정본 업로드 미리보기" in preview.text and "수정 1행" in preview.text
    from app.services import audiobook_service
    before = audiobook_service.load_book(1)["lines"]
    assert all(ln["read"] != "그는 웃었다요." for ln in before)  # 아직 적용 전

    res = client.post("/projects/1/audiobook/upload/apply", follow_redirects=False)
    assert res.status_code == 303
    book = audiobook_service.load_book(1)
    line = next(ln for ln in book["lines"] if ln["text"].endswith("그는 웃었다."))
    assert line["read"] == "그는 웃었다요." and line["edits"] == [["웃었다", "웃었다요"]]
    assert book["parts"][0]["uploaded_at"]
    assert any(b["reason"] == "수정본 적용 전" for b in audiobook_service.list_backups(1))
    # 다시 내려받으면 수정 내용 그대로
    ws2 = _download_part(client).worksheets[0]
    r2 = _row_of(ws2, "그는 웃었다.")
    assert ws2.cell(r2, 5).value == "그는 웃었다요." and ws2.cell(r2, 8).value == "웃었다요"
    assert "반영됨" in client.get("/projects/1/audiobook").text


def test_upload_add_delete_rows_and_flags(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    from app.services import audiobook_service
    book = audiobook_service.load_book(1)
    flagged_before = sum(1 for ln in book["lines"] if ln["flags"])
    wb = _download_part(client)
    ws = wb.worksheets[0]
    # 노란 칠 모두 지움 → 확인 완료
    from openpyxl.styles import PatternFill
    for row in range(4, ws.max_row + 1):
        ws.cell(row, 3).fill = PatternFill()
    # 문장 하나를 둘로 나눔 (행 추가) + 한 행 삭제
    r = _row_of(ws, "다음 문장.")
    ws.insert_rows(r + 1)
    ws.cell(r + 1, 3).value = "새로 넣은 문장."
    ws.cell(r + 1, 5).value = "새로 넣은 문장."
    ws.cell(r + 1, 3).fill = PatternFill("solid", fgColor="FFFF00")  # 사람이 직접 표시
    d = _row_of(ws, "마지막 문단이다.")
    ws.delete_rows(d)
    preview = _upload(client, wb)
    assert "추가 1행" in preview.text and "삭제 1행" in preview.text
    client.post("/projects/1/audiobook/upload/apply")
    book = audiobook_service.load_book(1)
    texts = [ln["text"] for ln in book["lines"]]
    assert "새로 넣은 문장." in texts and "마지막 문단이다." not in texts
    new = next(ln for ln in book["lines"] if ln["text"] == "새로 넣은 문장.")
    assert new["flags"] == ["marked_by_user"]
    others = [ln for ln in book["lines"] if ln["flags"] and ln["text"] != "새로 넣은 문장."]
    assert flagged_before >= 0 and others == []  # 노란 칠을 지운 행은 확인 완료
    assert book["lines"][0]["kind"] == "heading"  # 제목 행 유지


def test_upload_cancel_and_restore(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    from app.services import audiobook_service
    original = audiobook_service.load_book(1)["lines"]
    wb = _download_part(client)
    ws = wb.worksheets[0]
    ws.cell(_row_of(ws, "그는 웃었다."), 3).value = "그녀는 웃었다."
    _upload(client, wb)
    client.post("/projects/1/audiobook/upload/cancel")
    assert audiobook_service.load_book(1)["lines"] == original
    assert client.post("/projects/1/audiobook/upload/apply").status_code == 400  # 취소 후엔 적용할 것 없음

    _upload(client, wb)
    client.post("/projects/1/audiobook/upload/apply")
    assert any(ln["text"] == "그녀는 웃었다." for ln in audiobook_service.load_book(1)["lines"])
    backup = next(b for b in audiobook_service.list_backups(1) if b["reason"] == "수정본 적용 전")
    res = client.post("/projects/1/audiobook/backups/restore", data={"name": backup["name"]}, follow_redirects=False)
    assert res.status_code == 303
    assert audiobook_service.load_book(1)["lines"] == original
    assert client.post("/projects/1/audiobook/backups/restore", data={"name": "../../app.db"}).status_code == 400


def test_upload_rejects_bad_files_and_warns(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    bad = client.post("/projects/1/audiobook/parts/0/upload", files={"file": ("a.docx", b"x", "application/octet-stream")})
    assert bad.status_code == 400 and "XLSX 파일(.xlsx)만" in bad.text
    broken = client.post("/projects/1/audiobook/parts/0/upload", files={"file": ("a.xlsx", b"not xlsx", "application/octet-stream")})
    assert broken.status_code == 400 and "열 수 없습니다" in broken.text
    other = openpyxl.Workbook()
    other.active["C2"] = "다른 양식"
    res = _upload(client, other)
    assert res.status_code == 400 and "오디오북 대본 양식이 아닙니다" in res.text
    # 파일명 번호가 다르면 경고
    wb = _download_part(client)
    warn = _upload(client, wb, name="book_테스트 책_(1~2)_07-3_홍길동_261118율아.xlsx")
    assert warn.status_code == 200 and "07-3" in warn.text and "다릅니다" in warn.text
    assert "달라진 내용이 없습니다" in warn.text


def test_upload_apply_refused_if_book_changed(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    wb = _download_part(client)
    wb.worksheets[0].cell(_row_of(wb.worksheets[0], "그는 웃었다."), 3).value = "바뀐 문장."
    _upload(client, wb)
    client.post("/projects/1/audiobook/meta", data={"book_number": "07", "narrator": "홍길동", "worker": ""})
    client.post("/projects/1/audiobook/parts", data={"count": "1", "page_from_0": "5", "page_to_0": "30", "include_0": "1"})
    res = client.post("/projects/1/audiobook/upload/apply")
    assert res.status_code == 400 and "다시 올려" in res.text


def test_regenerate_needs_confirm_after_upload(client):
    _create_audiobook(client)
    client.get("/projects/1/audiobook")
    wb = _download_part(client)
    wb.worksheets[0].cell(_row_of(wb.worksheets[0], "그는 웃었다."), 3).value = "바뀐 문장."
    _upload(client, wb)
    client.post("/projects/1/audiobook/upload/apply")
    res = client.post("/projects/1/audiobook/regenerate")
    assert res.status_code == 400 and "확인란" in res.text
    from app.services import audiobook_service
    assert any(ln["text"] == "바뀐 문장." for ln in audiobook_service.load_book(1)["lines"])
    ok = client.post("/projects/1/audiobook/regenerate", data={"confirm": "1"}, follow_redirects=False)
    assert ok.status_code == 303
    assert not any(ln["text"] == "바뀐 문장." for ln in audiobook_service.load_book(1)["lines"])
