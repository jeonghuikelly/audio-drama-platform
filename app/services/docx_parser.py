"""DOCX 원고 분석: 목차 인식, 화(챕터) 분할, 출판사 서식 코드 처리."""
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

from app.services import text_cleaner

logger = logging.getLogger(__name__)

# "0. 프롤로그", "10. 이상한 레이드", "제3화 …", "3화 …", "외전 1. …" 형태의 화 제목
_TITLE_PATTERN = re.compile(
    r"^\s*(\d{1,4}\.\s*\S.*|제?\s*\d{1,4}\s*[화장]\b.*|외전\s*\d*\.?\s*\S.*|프롤로그.*|에필로그.*)$"
)
_TITLE_MAX_LEN = 40
# 작품명 뒤에 붙은 화수: "당신의 이해를 돕기 위하여 1화" 의 "1화" 부분 (뒤에 부제가 와도 됨)
_EPISODE_NO = re.compile(r"제?\s*\d{1,4}\s*화\b.*")

# 출판사 조판 서식 코드: "9.5//…//", "문서//…", "고딕//…"
_MARKUP_START = re.compile(r"^(\d+(?:\.\d+)?|문서|고딕|바탕|명조|굴림|돋움)//")
_MARKUP_END = re.compile(r"//\s*$")
_MARKUP_MAX_SPAN = 40  # 닫는 // 가 없을 때 최대 몇 문단까지 같은 서식으로 볼지

HINT_SMALL_FONT = "small_font"  # 9.5// 등 숫자 서식 → 회상/기억 속 음성 단서
HINT_DOCUMENT = "document"  # 문서//, 고딕// → 게시글/문서 단서


@dataclass
class Paragraph:
    index: int  # 원고 내 문단 번호 (0부터)
    text: str  # 서식 코드를 제거한 텍스트
    hint: str = ""  # HINT_SMALL_FONT / HINT_DOCUMENT
    markup: str = ""  # 원래 서식 코드 (예: "9.5")

    @property
    def is_blank(self) -> bool:
        return not self.text.strip()


@dataclass
class ParsedEpisode:
    title: str
    paragraphs: list[Paragraph] = field(default_factory=list)

    @property
    def stats(self) -> dict:
        body = [p for p in self.paragraphs if not p.is_blank]
        return {
            "paragraphs": len(body),
            "chars": sum(len(p.text) for p in body),
            "dialogues": sum(p.text.count("“") for p in body),
            "dividers": sum(1 for p in body if text_cleaner.is_divider(p.text)),
            "markups": sum(1 for p in body if p.markup),
        }


@dataclass
class ParsedManuscript:
    book_title: str
    episodes: list[ParsedEpisode]
    toc_found: bool
    total_paragraphs: int
    warnings: list[str] = field(default_factory=list)

    @property
    def stats(self) -> dict:
        keys = ["paragraphs", "chars", "dialogues", "dividers", "markups"]
        total = {k: 0 for k in keys}
        for ep in self.episodes:
            for k, v in ep.stats.items():
                total[k] += v
        return total


class ManuscriptParseError(Exception):
    """사용자에게 보여줄 원고 분석 오류."""


def parse_docx(path: Path, work_title: str = "") -> ParsedManuscript:
    try:
        doc = Document(str(path))
    except Exception as exc:
        logger.exception("DOCX 열기 실패: %s", path)
        raise ManuscriptParseError("원고 파일을 열 수 없습니다.") from exc
    texts = [p.text for p in doc.paragraphs]
    return parse_paragraphs(texts, work_title)


def parse_paragraphs(texts: list[str], work_title: str = "") -> ParsedManuscript:
    """work_title: 작품 이름. 원고에 "작품명 1화" 행이 있으면 작품명을 빼고 "1화" 를 화 제목으로 본다."""
    paragraphs = _strip_markup(texts)
    warnings: list[str] = []
    named = _strip_work_title(paragraphs, work_title)

    toc_start, toc_titles = _find_toc(paragraphs)
    book_title = work_title.strip() if named else _find_book_title(paragraphs, toc_start)

    if toc_titles:
        episodes = _split_by_toc(paragraphs, toc_start + len(toc_titles), toc_titles, warnings)
        toc_found = True
    else:
        episodes = _split_by_pattern(paragraphs)
        toc_found = False
        warnings.append("목차를 찾지 못해 제목 패턴으로 화를 나눴습니다. 결과를 확인해 주세요.")

    if not episodes or all(not ep.paragraphs for ep in episodes):
        body = [p for p in paragraphs if not p.is_blank]
        episodes = [ParsedEpisode(title="본문", paragraphs=body)]
        warnings.append("화 제목을 찾지 못해 전체를 하나의 화로 처리했습니다.")

    for ep in episodes:
        _trim_blank(ep.paragraphs)

    logger.info(
        "원고 분석: 문단 %d개, 화 %d개, 목차 %s", len(texts), len(episodes), "있음" if toc_found else "없음"
    )
    return ParsedManuscript(
        book_title=book_title,
        episodes=episodes,
        toc_found=toc_found,
        total_paragraphs=len(texts),
        warnings=warnings,
    )


# ---------------------------------------------------------------- 내부 함수


def _strip_markup(texts: list[str]) -> list[Paragraph]:
    """서식 코드(9.5// … //)를 제거하고, 해당 구간 문단에 hint를 단다."""
    result: list[Paragraph] = []
    open_code = ""
    open_since = 0
    for i, raw in enumerate(texts):
        text = raw
        code = ""
        m = _MARKUP_START.match(text.strip())
        if m:
            code = m.group(1)
            text = text.strip()[m.end():]
            open_code, open_since = code, i
        elif open_code and i - open_since <= _MARKUP_MAX_SPAN and text.strip():
            code = open_code

        if code and _MARKUP_END.search(text):
            text = _MARKUP_END.sub("", text)
            open_code = ""
        if open_code and not text.strip() and not m:
            # 빈 줄을 만나면 닫히지 않은 서식은 종료로 본다.
            open_code = ""

        hint = ""
        if code:
            hint = HINT_SMALL_FONT if code[0].isdigit() else HINT_DOCUMENT
        result.append(Paragraph(index=i, text=text.strip(), hint=hint, markup=code))
    return result


def _strip_work_title(paragraphs: list[Paragraph], work_title: str) -> bool:
    """"작품명 N화" 행에서 작품명을 뺀다. 작품명은 작품 이름과 같은 글자일 때만 (띄어쓰기 차이는 무시).

    반환: 뺀 행이 있으면 True
    """
    chars = [c for c in work_title if not c.isspace()]
    if not chars:
        return False
    prefix = re.compile(r"^\s*" + r"\s*".join(re.escape(c) for c in chars) + r"\s*")
    found = False
    for p in paragraphs:
        m = prefix.match(p.text)
        if not m:
            continue
        rest = p.text[m.end():].strip()
        if _EPISODE_NO.fullmatch(rest) and _is_title_like(rest):
            p.text = rest
            found = True
    return found


def _is_title_like(text: str) -> bool:
    t = text.strip()
    return bool(t) and len(t) <= _TITLE_MAX_LEN and bool(_TITLE_PATTERN.match(t))


def _find_toc(paragraphs: list[Paragraph]) -> tuple[int, list[str]]:
    """원고 앞부분에서 연속된 화 제목 목록(목차)을 찾는다.

    목차의 제목들이 본문에서 다시 나와야 목차로 인정한다.
    반환: (목차 시작 위치, 제목 목록) / 없으면 (0, [])
    """
    head_limit = min(len(paragraphs), 300)
    i = 0
    while i < head_limit:
        if not _is_title_like(paragraphs[i].text):
            i += 1
            continue
        # 제목 형태 문단이 빈 줄 없이 연속되는 구간 = 목차 후보
        j = i
        while j < len(paragraphs) and _is_title_like(paragraphs[j].text):
            j += 1
        titles = [p.text.strip() for p in paragraphs[i:j]]
        later = {p.text.strip() for p in paragraphs[j:]}
        if len(titles) >= 2 and sum(t in later for t in titles) >= len(titles) * 0.8:
            return i, titles
        i = j
    return 0, []


def _find_book_title(paragraphs: list[Paragraph], toc_start: int) -> str:
    for p in paragraphs[:toc_start] if toc_start else paragraphs[:5]:
        if not p.is_blank and not _is_title_like(p.text):
            return p.text.strip()
    return ""


def _split_by_toc(paragraphs, body_start, titles, warnings) -> list[ParsedEpisode]:
    """목차 제목을 순서대로 본문에서 찾아 그 사이를 한 화로 자른다."""
    positions: list[tuple[int, str]] = []
    search_from = body_start
    for title in titles:
        found = next(
            (k for k in range(search_from, len(paragraphs)) if paragraphs[k].text.strip() == title),
            None,
        )
        if found is None:
            warnings.append(f"목차의 '{title}' 제목을 본문에서 찾지 못했습니다.")
            continue
        positions.append((found, title))
        search_from = found + 1

    episodes = []
    for n, (pos, title) in enumerate(positions):
        end = positions[n + 1][0] if n + 1 < len(positions) else len(paragraphs)
        episodes.append(ParsedEpisode(title=title, paragraphs=paragraphs[pos + 1:end]))
    return episodes


def _split_by_pattern(paragraphs: list[Paragraph]) -> list[ParsedEpisode]:
    """목차가 없을 때: 앞뒤가 빈 줄인 짧은 제목 형태 문단을 화 제목으로 본다."""
    episodes: list[ParsedEpisode] = []
    current: ParsedEpisode | None = None
    for k, p in enumerate(paragraphs):
        prev_blank = k == 0 or paragraphs[k - 1].is_blank
        next_blank = k + 1 >= len(paragraphs) or paragraphs[k + 1].is_blank
        if _is_title_like(p.text) and prev_blank and next_blank:
            current = ParsedEpisode(title=p.text.strip())
            episodes.append(current)
        elif current is not None:
            current.paragraphs.append(p)
    return episodes


def _trim_blank(paragraphs: list[Paragraph]) -> None:
    while paragraphs and paragraphs[0].is_blank:
        paragraphs.pop(0)
    while paragraphs and paragraphs[-1].is_blank:
        paragraphs.pop()
