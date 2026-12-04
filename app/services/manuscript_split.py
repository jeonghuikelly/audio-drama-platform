"""큰 원고 나누기·합치기 (파일만 다룸, DB 는 모름).

- PDF: 쪽 경계에서 나눈다. 조각마다 limit 바이트를 넘지 않게. (pypdfium2, pdfplumber 와 함께 설치됨)
- Word: 앱은 글자만 쓰므로 먼저 그림·개체를 뺀다. 그래도 크면 문단 경계에서 나눈다.
- 합치기: 조각 Word 의 문단(스타일 그대로)을 순서대로 이어 붙여 원고 하나로. 원고를 읽는 곳(분석·변환·오디오북)은
  합친 원고만 읽으므로 조각을 모른다. 화가 조각 경계를 넘어가도 이어진다.

나누는 방법(PDF·Word 같음): 단위(쪽·문단) 수를 똑같이 나눈 뒤, 저장해 보니 limit 를 넘는 조각만 다시 둘로 나눈다.
단위 하나가 이미 limit 보다 크면 더 나눌 수 없으므로 그대로 둔다.
"""
import copy
import io
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from docx import Document
from docx.oxml.ns import qn

logger = logging.getLogger(__name__)

# 글자가 아닌 것: 그림(drawing·pict), 개체(object), 대체 내용(AlternateContent 안의 그림)
_NON_TEXT = (qn("w:drawing"), qn("w:pict"), qn("w:object"))
_MEDIA_RELS = ("/image", "/oleObject", "/package", "/video", "/audio", "/media")


@dataclass
class Piece:
    start: int  # 단위 번호 (0부터)
    end: int  # 끝 (포함하지 않음)
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)


def _split(total: int, build: Callable[[int, int], bytes], limit: int, whole_size: int) -> list[Piece]:
    """단위 total 개를 limit 바이트 이하 조각으로 나눈다. build(start, end) → 그 조각 파일 내용."""
    count = max(1, min(total, math.ceil(whole_size / limit)))
    bounds = [round(i * total / count) for i in range(count + 1)]
    pending = [(bounds[i], bounds[i + 1]) for i in range(count) if bounds[i] < bounds[i + 1]]
    pieces: list[Piece] = []
    while pending:
        start, end = pending.pop(0)
        data = build(start, end)
        if len(data) > limit and end - start > 1:
            mid = (start + end) // 2
            pending[:0] = [(start, mid), (mid, end)]
            continue
        if len(data) > limit:
            logger.warning("단위 하나가 나누는 크기보다 큽니다: %s번 %d bytes", start, len(data))
        pieces.append(Piece(start, end, data))
    return pieces


# ---------------------------------------------------------------- PDF

def pdf_page_count(path: Path) -> int:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        return len(doc)
    finally:
        doc.close()


def split_pdf(path: Path, limit: int) -> list[Piece]:
    """PDF 를 쪽 경계에서 limit 바이트 이하 조각으로. Piece.start/end = 쪽 번호(0부터, end 미포함)."""
    import pypdfium2 as pdfium

    src = pdfium.PdfDocument(str(path))
    try:
        def build(start: int, end: int) -> bytes:
            out = pdfium.PdfDocument.new()
            try:
                out.import_pages(src, list(range(start, end)))
                buf = io.BytesIO()
                out.save(buf)
                return buf.getvalue()
            finally:
                out.close()

        return _split(len(src), build, limit, path.stat().st_size)
    finally:
        src.close()


# ---------------------------------------------------------------- Word

def strip_media(path: Path) -> tuple[bytes, int]:
    """그림·개체를 뺀 Word 내용. 반환: (내용, 뺀 개수)"""
    doc = Document(str(path))
    removed = 0
    for part in doc.part.package.iter_parts():
        element = getattr(part, "_element", None)
        if element is not None:
            for tag in _NON_TEXT:
                for node in list(element.iter(tag)):
                    node.getparent().remove(node)
                    removed += 1
        for r_id, rel in list(part.rels.items()):
            if not rel.is_external and rel.reltype.endswith(_MEDIA_RELS):
                part.rels.pop(r_id)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), removed


def _blocks(body) -> list:
    """본문의 문단·표 (맨 끝 구역 설정 sectPr 은 뺌)."""
    return [child for child in body if child.tag != qn("w:sectPr")]


def split_docx(data: bytes, limit: int) -> list[Piece]:
    """Word 를 문단(·표) 경계에서 limit 바이트 이하 조각으로. Piece.start/end = 문단 번호."""
    total = len(_blocks(Document(io.BytesIO(data)).element.body))

    def build(start: int, end: int) -> bytes:
        doc = Document(io.BytesIO(data))
        for i, block in enumerate(_blocks(doc.element.body)):
            if not start <= i < end:
                block.getparent().remove(block)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    return _split(total, build, limit, len(data))


def merge_docx(paths: list[Path], target: Path, page_breaks: bool = False) -> None:
    """조각 Word 들을 순서대로 이어 붙여 target 에 저장. 첫 조각의 스타일·설정을 쓴다.

    page_breaks: 조각 사이에 구역 나누기를 넣는다. (PDF 변환본은 한 쪽 = 한 구역이라, 조각 경계도 쪽 경계로 남김)
    """
    merged = Document(str(paths[0]))
    body = merged.element.body
    end_sect = body.find(qn("w:sectPr"))
    for path in paths[1:]:
        if page_breaks and end_sect is not None:
            # 빈 문단에 구역 설정을 넣으면 거기서 구역이 끝난다 (빈 문단은 원고 분석에서 무시됨)
            para = merged.add_paragraph()._p
            para.get_or_add_pPr().append(copy.deepcopy(end_sect))
        for block in _blocks(Document(str(path)).element.body):
            if end_sect is not None:
                end_sect.addprevious(copy.deepcopy(block))
            else:
                body.append(copy.deepcopy(block))
    merged.save(str(target))
