"""PDF 원고 → Word(DOCX) 변환 (글자·문단 중심).

앱이 원고에서 쓰는 것은 글자뿐이라, 그림·표·글꼴 모양은 옮기지 않고
지금까지 쓰던 'PDF 를 Word 로 바꾼 원고'와 같은 형태로 만든다. (오디오북 원고 정리가 이 형태를 전제로 함)
  - 문단 하나 = Word 문단 하나, 인쇄된 줄은 문단 안의 줄바꿈으로 남긴다 (줄 잇기는 원고 정리 단계가 함)
  - PDF 한 쪽 = Word 구역 하나 (쪽이 넘어가며 끊긴 문단은 그대로 두고, 원고 정리 단계가 이어 붙임)
  - 본문보다 큰 글자 줄은 제목 스타일 (Heading 1·2)
  - 쪽 위·아래 여백의 쪽 번호, 여러 쪽에 반복되는 머리말·꼬리말은 뺀다

문단 나누기: 첫 줄 들여쓰기, 줄 간격이 크게 벌어짐, 앞 줄이 오른쪽 끝까지 차지 않음(문단 끝), 글자 크기가 바뀜.
글자가 없는 PDF(스캔 이미지)는 변환할 수 없다. (문자 인식은 하지 않음)
"""
import logging
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION

logger = logging.getLogger(__name__)

MARGIN_RATIO = 0.08  # 쪽 위·아래 이 비율 안의 줄은 머리말·꼬리말 후보
_PAGE_NUMBER = re.compile(r"^[-–—·\s]*\d{1,4}[-–—·\s]*$")
MIN_TEXT_CHARS = 20  # 이보다 글자가 적으면 글자가 없는 PDF(스캔 이미지)로 본다


class PdfConvertError(Exception):
    """PDF 를 변환할 수 없는 이유 (사용자에게 표시)."""


class NoTextError(PdfConvertError):
    """글자가 없는 PDF (스캔 이미지). 큰 원고의 조각 하나가 이렇다면 빈 조각으로 둔다."""


@dataclass
class Line:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float


@dataclass
class PageLines:
    width: float
    height: float
    lines: list[Line] = field(default_factory=list)


@dataclass
class ConvertResult:
    pages: int
    paragraphs: int
    headings: int
    removed: int  # 뺀 머리말·꼬리말·쪽 번호 줄 수


def _read_pages(path: Path) -> list[PageLines]:
    import pdfplumber  # 변환할 때만 불러온다 (서버 시작을 느리게 하지 않음)

    try:
        pdf = pdfplumber.open(str(path))
    except Exception as exc:
        detail = f"{type(exc).__name__} {exc!r}"
        if "Password" in detail or "Encrypt" in detail:
            raise PdfConvertError("암호가 걸린 PDF는 변환할 수 없습니다. 암호를 해제한 PDF를 올려 주세요.") from exc
        raise PdfConvertError("PDF 파일을 열 수 없습니다. 손상되었거나 PDF가 아닌 파일입니다.") from exc
    pages: list[PageLines] = []
    try:
        for page in pdf.pages:
            pl = PageLines(float(page.width), float(page.height))
            for ln in page.extract_text_lines(return_chars=True, strip=True):
                text = ln["text"].strip()
                if not text:
                    continue
                sizes = [ch["size"] for ch in ln["chars"] if ch["text"].strip()] or [0.0]
                pl.lines.append(Line(text, float(ln["x0"]), float(ln["x1"]), float(ln["top"]),
                                     float(ln["bottom"]), round(statistics.median(sizes), 1)))
            pl.lines.sort(key=lambda l: (round(l.top), l.x0))
            pages.append(pl)
    except PdfConvertError:
        raise
    except Exception as exc:
        raise PdfConvertError("PDF 내용을 읽지 못했습니다. 손상된 PDF일 수 있습니다.") from exc
    finally:
        pdf.close()
    return pages


def _margin_key(text: str) -> str:
    """머리말·꼬리말 비교용: 숫자를 지운 글자 (쪽마다 쪽 번호만 다른 '12 당신이 옳다' 같은 줄)."""
    return re.sub(r"\d+", "#", " ".join(text.split()))


def _remove_running_lines(pages: list[PageLines]) -> int:
    """쪽 번호, 여러 쪽에 반복되는 머리말·꼬리말을 뺀다. 반환: 뺀 줄 수"""
    def in_margin(pl: PageLines, ln: Line) -> bool:
        return ln.top < pl.height * MARGIN_RATIO or ln.bottom > pl.height * (1 - MARGIN_RATIO)

    counts = Counter(_margin_key(ln.text) for pl in pages for ln in pl.lines if in_margin(pl, ln))
    repeat = max(3, int(len(pages) * 0.2))  # 쪽의 20% 이상(최소 3쪽)에 같은 자리에 나오면 머리말·꼬리말
    removed = 0
    for pl in pages:
        kept = []
        for ln in pl.lines:
            if in_margin(pl, ln) and (_PAGE_NUMBER.match(ln.text) or counts[_margin_key(ln.text)] >= repeat):
                removed += 1
                continue
            kept.append(ln)
        pl.lines = kept
    return removed


def _body_size(pages: list[PageLines]) -> float:
    """본문 글자 크기: 글자 수가 가장 많은 크기."""
    weight: Counter = Counter()
    for pl in pages:
        for ln in pl.lines:
            weight[round(ln.size * 2) / 2] += len(ln.text)
    return weight.most_common(1)[0][0] if weight else 10.0


def _heading_level(size: float, body: float) -> int:
    """0 = 본문, 1·2 = 제목 (본문보다 1.5배 이상 / 1.12배 이상 큰 글자)."""
    if body and size >= body * 1.5:
        return 1
    if body and size >= body * 1.12:
        return 2
    return 0


def _paragraphs(pl: PageLines, body: float) -> list[tuple[int, list[str]]]:
    """한 쪽의 줄을 문단으로 묶는다. 반환: [(제목 단계 0/1/2, [인쇄된 줄, …]), …]"""
    body_lines = [ln for ln in pl.lines if _heading_level(ln.size, body) == 0]
    if body_lines:
        left = min(ln.x0 for ln in body_lines)
        right = statistics.quantiles([ln.x1 for ln in body_lines], n=10)[-1] if len(body_lines) >= 3 \
            else max(ln.x1 for ln in body_lines)
        gaps = [b.top - a.top for a, b in zip(body_lines, body_lines[1:]) if 0 < b.top - a.top < body * 3]
        step = statistics.median(gaps) if gaps else body * 1.6
    else:
        left, right, step = 0.0, pl.width, body * 1.6

    out: list[tuple[int, list[str]]] = []
    prev: Line | None = None
    for ln in pl.lines:
        level = _heading_level(ln.size, body)
        new = prev is None or not out or out[-1][0] != level
        if not new and prev is not None:
            if level:  # 같은 크기 제목이 바로 이어지면 한 제목 (줄 간격이 크면 따로)
                new = ln.top - prev.top > ln.size * 2.2
            else:
                indent = ln.x0 - left > body * 0.6  # 첫 줄 들여쓰기
                far = ln.top - prev.top > step * 1.45  # 줄 간격이 크게 벌어짐
                short = right - prev.x1 > body * 1.5  # 앞 줄이 오른쪽 끝까지 차지 않음 = 문단 끝
                new = indent or far or short
        if new:
            out.append((level, [ln.text]))
        else:
            out[-1][1].append(ln.text)
        prev = ln
    return out


def convert(pdf_path: Path, docx_path: Path) -> ConvertResult:
    """PDF 를 읽어 DOCX 로 저장한다. 글자가 없거나 열 수 없으면 PdfConvertError."""
    pages = _read_pages(pdf_path)
    if not pages:
        raise PdfConvertError("PDF에 쪽이 없습니다.")
    total_chars = sum(len(ln.text) for pl in pages for ln in pl.lines)
    if total_chars < MIN_TEXT_CHARS:
        raise NoTextError("PDF에서 글자를 찾지 못했습니다. 스캔한 이미지로 된 PDF는 변환할 수 없습니다. "
                              "(글자를 선택·복사할 수 있는 PDF만 가능)")
    removed = _remove_running_lines(pages)
    body = _body_size(pages)

    doc = Document()
    paragraphs = headings = 0
    for number, pl in enumerate(pages):
        if number:
            doc.add_section(WD_SECTION.NEW_PAGE)  # PDF 한 쪽 = Word 구역 하나
        for level, lines in _paragraphs(pl, body):
            para = doc.add_paragraph(style=f"Heading {level}" if level else None)
            run = para.add_run()
            for i, text in enumerate(lines):
                if i:
                    run.add_break()  # 인쇄된 줄 끝 → 문단 안의 줄바꿈
                run.add_text(text)
            paragraphs += 1
            headings += bool(level)
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(docx_path))
    logger.info("PDF → DOCX 변환: %s쪽, 문단 %s개 (제목 %s), 머리말·꼬리말·쪽 번호 %s줄 제외, 본문 %spt",
                len(pages), paragraphs, headings, removed, body)
    return ConvertResult(pages=len(pages), paragraphs=paragraphs, headings=headings, removed=removed)
