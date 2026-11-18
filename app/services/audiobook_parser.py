"""오디오북 원고(DOCX) 정리 — 1차 원본 검수 체크리스트의 '워드 작업' 단계를 코드로 처리한다.

오디오북 원고는 대부분 PDF 를 DOCX 로 바꾼 파일이라 다음 문제가 있다.
  - 문단 안에 인쇄 줄 끝의 줄바꿈이 남아 있다 (강제 줄넘김, 규칙 W-1)
      "저녁 강물처럼⏎흘러" → 띄어 씀,  "사람 살⏎리는" → 붙여 씀
  - 쪽이 넘어가는 곳에서 문단이 문장 중간에 끊겨 있다 ("…운반" / "할 수 있는 것은…")
  - 쪽 정보가 없다 → 차례의 쪽 번호만 쓸 수 있다
  - 문자 인식 잡문자가 섞여 있다 ("O ◎", "CPRO|")

이 모듈은 원문을 '고쳐 쓰지' 않는다. 줄 잇기·문단 잇기만 하고, 확신이 없는 곳은
검토 표시(flags)를 남겨 사람이 확인하게 한다.
"""
import logging
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

from app.services.docx_parser import ManuscriptParseError

logger = logging.getLogger(__name__)

# 블록 종류
HEADING = "heading"
PARAGRAPH = "paragraph"

# 검토 표시 코드 → 화면에 보여줄 설명 (규칙 번호는 docs/audiobook_rules.md)
FLAG_LABELS = {
    "join_uncertain": "줄 잇기 띄어쓰기 확인 (W-1)",
    "merged_page_break": "쪽 경계에서 끊긴 문단을 이음 — 띄어쓰기 확인 (W-2)",
    "period_added": "빠진 마침표를 추가함 — 확인 (1차 원본 오류 수정)",
    "noise": "문자 인식 잡문자 의심 (W-c)",
    "marked_by_user": "사람이 노란색으로 표시한 확인 필요 (수정본 업로드)",
    "section_number_guess": "절 번호 추정 (2-e)",
    "colon": "콜론 — 줄 분리 여부 확인 (1-g)",
    "ellipsis": "줄임표 — 줄 분리 여부 확인 (1-e)",
    "dash": "줄표(―) — 줄 분리 여부 확인 (1-d)",
    "long_line": "한 줄이 너무 김 — 문장 분리 확인 (1-a)",
}

_SENTENCE_END = ".?!…"
_CLOSERS = "”’\"')）」』》〉]"
_HANGUL = re.compile(r"[가-힣]")
_TOC_ENTRY = re.compile(r"^(?P<title>.+?)\s+(?P<page>\d{1,4})$")
_CHAPTER = re.compile(r"^(\d{1,2})\s*장$")
_SECTION_NUMBER = re.compile(r"^(\d{1,2}|[Il])$")
_COLOPHON = re.compile(r"(초판\s*\d*\s*쇄|펴낸이|펴낸곳|ISBN|파본은|출판등록|값\s*\d)")
# 따옴표 바로 뒤에 붙는 조사·어미 (”라고, ”며 …)
_AFTER_QUOTE = re.compile(r"^(라고|라는|라며|라면|란|라|는|고|며|를|을|이|가|와|과|도|에|로|의|만|처럼|하고(?=\S))")
# "아프다 마음이" 처럼 문장이 끝났는데 마침표가 빠진 곳 (뒤에 이어지는 말이면 제외)
_MISSING_PERIOD = re.compile(
    r"(?:었|았|였|했|겠|있|없|같|않|된|한|이|프|쁘|르|렵|럽|롭|지)다"
    r"(?= (?!보|가|해|하|싶|시피|못|며|면|는|고|던|라|도|치|든|손|아니|싶)[가-힣])")
_STRIP_L = "“‘\"'(（「『《〈["


@dataclass
class Block:
    """정리된 원고의 한 단위 (제목 1개 또는 문단 1개)."""
    kind: str  # HEADING | PARAGRAPH
    text: str
    source: int  # 원고 DOCX 의 문단 번호 (0부터)
    level: int = 0  # 제목 단계: 1=장·프롤로그 등, 2=차례에 있는 절, 3=소제목
    toc_page: int | None = None  # 차례에 적힌 시작 쪽
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # 검토 표시의 구체적 내용 (flags 와 같은 순서)

    def flag(self, code: str, note: str = "") -> None:
        self.flags.append(code)
        self.notes.append(note)


@dataclass
class TocEntry:
    title: str
    page: int
    block: int | None = None  # 매칭된 Block 번호


@dataclass
class ParsedBook:
    title: str
    blocks: list[Block]
    toc: list[TocEntry]
    excluded: list[str]  # 본문에서 뺀 부분 (표지·차례·판권 등) 요약
    line_width: int  # 인쇄 한 줄 글자 수 추정

    @property
    def stats(self) -> dict:
        return {
            "headings": sum(1 for b in self.blocks if b.kind == HEADING),
            "paragraphs": sum(1 for b in self.blocks if b.kind == PARAGRAPH),
            "chars": sum(len(b.text) for b in self.blocks),
            "flags": sum(len(b.flags) for b in self.blocks),
            "toc_matched": sum(1 for t in self.toc if t.block is not None),
            "toc_total": len(self.toc),
        }


# ---------------------------------------------------------------- 줄 잇기


def _norm(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", text)


class SpacingModel:
    """원고 자체의 띄어쓰기 통계로 '줄 끝에서 잘린 단어인지'를 판단한다.

    - 두 글자(줄 끝 글자 + 다음 줄 첫 글자)가 원고의 다른 곳에서 단어 안에 붙어 나오는지,
      띄어쓰기를 사이에 두고 나오는지 센다.
    - 줄 끝 글자가 단어 끝에 잘 오는 글자인지, 다음 줄 첫 글자가 단어 첫머리에 잘 오는 글자인지 본다.
    - 이어 붙인 말이 원고에 실제 어절로 나오는지 본다.
    (샘플 '당신이 옳다' 기준 사람 작업과 95% 일치, docs/audiobook_rules.md W-1)
    """

    def __init__(self, texts: list[str]):
        self.inside: Counter = Counter()
        self.across: Counter = Counter()
        self.end: Counter = Counter()
        self.start: Counter = Counter()
        self.any: Counter = Counter()
        self.words: Counter = Counter()
        for text in texts:
            for line in text.split("\n"):
                tokens = line.split()
                for w in tokens[1:-1]:  # 줄 처음/끝 어절은 잘린 조각일 수 있음
                    w = w.strip(_CLOSERS + _STRIP_L + ",.?!…:;·")
                    if w:
                        self.words[w] += 1
                hangul = re.sub(r"[^가-힣 ]", " ", line).split()
                for w in hangul:
                    self.any.update(w)
                    self.end[w[-1]] += 1
                    self.start[w[0]] += 1
                    for x, y in zip(w, w[1:]):
                        self.inside[x + y] += 1
                for x, y in zip(hangul, hangul[1:]):
                    self.across[x[-1] + y[0]] += 1
        self._sorted = sorted(self.words)
        self._prefix: dict[str, int] = {}

    def prefix_count(self, prefix: str) -> int:
        if prefix not in self._prefix:
            import bisect
            i = bisect.bisect_left(self._sorted, prefix)
            total = 0
            while i < len(self._sorted) and self._sorted[i].startswith(prefix):
                total += self.words[self._sorted[i]]
                i += 1
            self._prefix[prefix] = total
        return self._prefix[prefix]

    def join_score(self, left_word: str, right_word: str) -> float:
        """양수면 붙여 쓰기, 음수면 띄어 쓰기 쪽. 절댓값이 클수록 확실."""
        last, first = left_word[-1], right_word[0]
        bigram = last + first
        score = 1.5 * math.log((self.inside[bigram] + 0.5) / (self.across[bigram] + 0.5))
        p_end = (self.end[last] + 1) / (self.any[last] + 2)
        p_start = (self.start[first] + 1) / (self.any[first] + 2)
        score += 0.5 * (math.log((1 - p_end) / p_end) + math.log((1 - p_start) / p_start))
        joined = self.prefix_count(left_word + right_word)
        if joined:
            score += 1.5 * math.log1p(joined)
        else:
            if self.words.get(left_word) and self.prefix_count(right_word):
                score -= 1.5 * math.log1p(min(self.words[left_word], self.prefix_count(right_word)))
            if self.words.get(left_word) and self.words.get(right_word):
                score -= 1.0 * math.log1p(min(self.words[left_word], self.words[right_word]))
        return score


JOIN_SURE = 2.0  # 이 값보다 확실하지 않으면 검토 표시 (샘플: 검토 표시 11%, 표시 없이 틀린 곳 1.5%)
_ONE_SYLLABLE_ENDINGS = set("다요죠까나만지고며면서게는은을를이가도의에로")  # 이 값보다 확실하지 않으면 검토 표시


def decide_join(left: str, right: str, width: int, model: SpacingModel) -> tuple[str, bool]:
    """줄바꿈 하나를 띄어쓰기(' ')로 바꿀지 붙일지('') 정한다. → (구분자, 확실한지)"""
    left_s, right_s = left.rstrip(), right.lstrip()
    if not left_s or not right_s:
        return "", True
    last, first = left_s[-1], right_s[0]
    if last in _SENTENCE_END + ",;:":
        return " ", True
    if first in _CLOSERS or first in ".,?!…":
        return "", True
    # 다음 줄이 "다." 처럼 어미 한 글자 + 문장부호로 시작하면 앞말에 붙는다 (줄 길이와 무관)
    if _HANGUL.match(last) and len(right_s) > 1 and right_s[0] in _ONE_SYLLABLE_ENDINGS \
            and right_s[1] in _SENTENCE_END + ",”’":
        return "", True
    if visual_width(left_s.split("\n")[-1]) < width * 0.85:
        return " ", True  # 짧은 줄 뒤의 줄바꿈은 의도된 것 (시·서명 등) → 띄어 씀
    if last in _CLOSERS:
        return ("" if _AFTER_QUOTE.match(right_s) else " "), False
    if not (_HANGUL.match(last) and _HANGUL.match(first)):
        if last.isascii() and first.isascii() and last.isalnum() and first.isalnum():
            return "", False  # 영문·숫자 단어 중간
        if re.match(r"[一-龥]", last) or first in "+-~〜·/":
            return "", False
        return " ", True
    left_word = left_s.split()[-1].lstrip(_STRIP_L)
    right_word = right_s.split()[0].rstrip(_CLOSERS + ",.?!…:;")
    if not left_word or not right_word or not _HANGUL.match(left_word[-1]) or not _HANGUL.match(right_word[0]):
        return " ", False
    # 다음 줄이 어미·조사 한 글자뿐이면("천지⏎다.", "불가능하지⏎만") 앞말에 붙는다
    if len(right_word) == 1 and right_word in _ONE_SYLLABLE_ENDINGS and len(left_word) >= 2:
        followed_by_mark = len(right_s) > 1 and right_s[1] in _SENTENCE_END + ",”’"
        return "", followed_by_mark or model.join_score(left_word, right_word) > JOIN_SURE
    score = model.join_score(left_word, right_word)
    return ("" if score > 0 else " "), abs(score) > JOIN_SURE


def join_lines(text: str, width: int, model: SpacingModel) -> tuple[str, list[str]]:
    """문단 안의 줄바꿈을 모두 정리한다. → (정리된 문장, 애매했던 곳 목록)"""
    text = text.replace("\t", " ")  # 탭 문자 (W-3)
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return "", []
    out = lines[0]
    current_line = lines[0]
    unsure: list[str] = []
    for nxt in lines[1:]:
        sep, sure = decide_join(current_line, nxt, width, model)
        if not sure:
            unsure.append(_context(out, nxt, sep))
        out = out + sep + nxt
        current_line = nxt
    return re.sub(r"[ \t\u3000]{2,}", " ", out), unsure


def _context(left: str, right: str, sep: str) -> str:
    tail = left.split()[-1] if left.split() else left
    head = right.split()[0] if right.split() else right
    return f"{tail}{sep}{head}"


def visual_width(line: str) -> float:
    """인쇄 폭 추정: 한글·한자 1, 공백·영문·숫자·문장부호는 그보다 좁다."""
    total = 0.0
    for ch in line.strip():
        if ch.isspace():
            total += 0.35
        elif ord(ch) < 128:
            total += 0.55
        elif ch in "“”‘’·…,.":
            total += 0.5
        else:
            total += 1.0
    return total


def estimate_line_width(texts: list[str]) -> int:
    lengths = [visual_width(ln) for t in texts for ln in t.split("\n")[:-1] if ln.strip()]
    if len(lengths) < 20:
        return 30
    return int(statistics.median(lengths))


# ---------------------------------------------------------------- 차례


def parse_toc(paragraphs: list[tuple[int, str, str]]) -> tuple[list[TocEntry], set[int]]:
    """'차례'/'목차' 다음에 오는 "제목 … 쪽번호" 문단들을 읽는다. → (차례 항목, 차례 문단 번호들)"""
    start = None
    for pos, (_, text, _) in enumerate(paragraphs):
        if re.fullmatch(r"[\W_]*\s*(차\s*례|목\s*차|contents)\s*", text.strip(), re.IGNORECASE):
            start = pos
            break
    if start is None:
        return [], set()
    entries: list[TocEntry] = []
    used = {paragraphs[start][0]}
    last_entry_idx = paragraphs[start][0]
    misses = 0
    for idx, text, _ in paragraphs[start + 1:]:
        t = " ".join(text.split())
        m = _TOC_ENTRY.match(t)
        if m and len(t) < 80:
            entries.append(TocEntry(m.group("title").strip(), int(m.group("page"))))
            used.add(idx)
            last_entry_idx = idx
            misses = 0
            continue
        # 쪽 번호 없는 장 제목 줄도 차례의 일부 (단, 연속 4줄 넘게 없으면 차례 끝)
        if len(t) < 40 and misses < 4:
            used.add(idx)
            misses += 1
            continue
        break
    # 마지막 쪽 번호 줄 뒤의 짧은 줄은 본문 시작일 수 있으므로 차례에서 뺀다
    used = {i for i in used if i <= last_entry_idx}
    return entries, used


# ---------------------------------------------------------------- 본문


def _style_role(style: str, text: str, body_style: str) -> str:
    """문단 스타일과 내용으로 제목/본문/잡문자를 구분한다."""
    t = " ".join(text.split())
    if not t:
        return "blank"
    if not _HANGUL.search(t) and not re.search(r"[A-Za-z]{3,}", t) and not _SECTION_NUMBER.match(t):
        return "noise"
    lowered = style.lower()
    if style == body_style or "본문" in style and t.endswith(tuple(_SENTENCE_END + "”’")):
        return "body"
    if "heading" in lowered or "제목" in style or "머리글" in style or style != body_style:
        if len(t) <= 60 and not re.search(r"[.?!]\s*$", t):
            return "heading"
    return "body"


def parse_book(path: Path) -> ParsedBook:
    try:
        doc = Document(str(path))
    except Exception as exc:
        raise ManuscriptParseError("원고 DOCX 파일을 열 수 없습니다.") from exc

    raw = [(i, p.text, p.style.name if p.style is not None else "") for i, p in enumerate(doc.paragraphs)]
    nonblank = [r for r in raw if r[1].strip()]
    if not nonblank:
        raise ManuscriptParseError("원고에 내용이 없습니다.")

    style_counts = Counter(s for _, t, s in nonblank)
    body_style = style_counts.most_common(1)[0][0]
    body_texts = [t for _, t, s in nonblank if s == body_style]
    width = estimate_line_width(body_texts)
    model = SpacingModel([t for _, t, _ in nonblank])

    toc, toc_paras = parse_toc(nonblank)
    excluded: list[str] = []
    if toc_paras:
        excluded.append(f"차례 {len(toc_paras)}문단")

    # 판권면: 끝부분에서 판권 표시가 처음 나오는 곳부터 제외
    colophon_from = None
    tail_start = int(len(nonblank) * 0.9)
    for pos in range(tail_start, len(nonblank)):
        if _COLOPHON.search(nonblank[pos][1]):
            colophon_from = pos
            # 판권 바로 앞의 짧은 줄(책 제목 등, 문장부호로 끝나지 않음)은 3줄까지 함께 제외
            moved = 0
            while (moved < 3 and colophon_from > tail_start
                   and len(nonblank[colophon_from - 1][1].strip()) < 20
                   and not nonblank[colophon_from - 1][1].strip().endswith(tuple(_SENTENCE_END + "”’"))):
                colophon_from -= 1
                moved += 1
            break
    if colophon_from is not None:
        excluded.append(f"판권면 {len(nonblank) - colophon_from}문단")
        nonblank = nonblank[:colophon_from]

    blocks: list[Block] = []
    pending_number: str | None = None
    for idx, text, style in nonblank:
        if idx in toc_paras:
            continue
        role = _style_role(style, text, body_style)
        flat = " ".join(text.split())
        if role == "noise":
            if _SECTION_NUMBER.match(flat):
                pending_number = "1" if flat in ("I", "l") else flat
                continue
            excluded.append(f"잡문자 의심 문단 {idx + 1}: {flat[:20]}")
            continue
        if role == "heading":
            joined, heading_unsure = join_lines(text, width, model)
            joined = " ".join(joined.split())
            m = _CHAPTER.match(joined)
            if m:
                joined = f"{m.group(1)}장"
            if _SECTION_NUMBER.match(joined):
                pending_number = "1" if joined in ("I", "l") else joined
                continue
            prev = blocks[-1] if blocks else None
            # 여러 문단으로 쪼개진 제목("자기 소멸의" / "벼랑 끝에서")은 하나로 합친다
            if (prev is not None and prev.kind == HEADING and getattr(prev, "style", "") == style
                    and getattr(prev, "source_end", prev.source) == idx - 1 - _gap(raw, idx)
                    and not _CHAPTER.match(prev.text) and "머리글" in style):
                prev.text = f"{prev.text} {joined}"
                prev.source_end = idx  # type: ignore[attr-defined]
                for u in heading_unsure:
                    prev.flag("join_uncertain", u)
                continue
            block = Block(HEADING, joined, idx)
            block.style = style  # type: ignore[attr-defined]
            for u in heading_unsure:
                block.flag("join_uncertain", u)
            if pending_number is not None:
                block.text = f"{pending_number}. {block.text}"
                block.number = pending_number  # type: ignore[attr-defined]
                pending_number = None
            blocks.append(block)
            continue

        joined, unsure = join_lines(text, width, model)
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        prev = blocks[-1] if blocks else None
        if prev is not None and prev.kind == PARAGRAPH and _continues(prev, width):
            # 쪽 경계에서 끊긴 문단 → 앞 문단에 이어 붙인다 (W-2)
            sep, sure = decide_join(prev.last_line, lines[0], width, model)  # type: ignore[attr-defined]
            context = _context(prev.text, joined, sep)
            prev.text = prev.text.rstrip() + sep + joined
            prev.merged = getattr(prev, "merged", 0) + 1  # type: ignore[attr-defined]
            if not sure:  # 이어 붙인 것 자체는 확실(줄이 꽉 찼고 문장이 안 끝남) — 띄어쓰기만 애매하면 표시
                prev.flag("merged_page_break", context)
            for u in unsure:
                prev.flag("join_uncertain", u)
            prev.last_line = lines[-1]  # type: ignore[attr-defined]
            continue
        block = Block(PARAGRAPH, joined, idx)
        block.last_line = lines[-1]  # type: ignore[attr-defined]
        for u in unsure:
            block.flag("join_uncertain", u)
        blocks.append(block)

    _match_toc(blocks, toc)
    _trim_front_matter(blocks, toc, excluded)
    _assign_levels(blocks)
    _guess_section_numbers(blocks)
    for b in blocks:
        if b.kind == PARAGRAPH:
            b.text = _add_missing_periods(b)
            if re.search(r"[|¦]|[A-Za-z][가-힣]{0,1}[一-龥]|[少、]", b.text):
                b.flag("noise", b.text[:30])

    title = _book_title(raw)
    logger.info("오디오북 원고 정리: 블록 %s개, 차례 %s/%s 매칭, 줄 폭 %s자",
                len(blocks), sum(1 for t in toc if t.block is not None), len(toc), width)
    return ParsedBook(title, blocks, toc, excluded, width)


def _add_missing_periods(block: Block) -> str:
    """문자 인식 과정에서 빠진 마침표("아프다 마음이")를 넣는다. 넣은 곳은 모두 검토 표시. (1차: 원본 오류 수정)"""
    text = block.text
    out = []
    pos = 0
    for m in _MISSING_PERIOD.finditer(text):
        # 따옴표 안(인용)에서는 넣지 않는다
        before = text[:m.end()]
        if before.count("“") > before.count("”") or before.count("‘") > before.count("’"):
            continue
        out.append(text[pos:m.end()] + ".")
        pos = m.end()
        left = text[:m.end()].split()
        block.flag("period_added", " ".join(left[-2:]) + ".")  # 마침표를 넣은 문장 끝 (예: "너나없이 아프다.")
    out.append(text[pos:])
    return "".join(out)


def _gap(raw, idx: int) -> int:
    """idx 바로 앞의 빈 문단 수."""
    gap = 0
    j = idx - 1
    while j >= 0 and not raw[j][1].strip():
        gap += 1
        j -= 1
    return gap


def _continues(prev: Block, width: int) -> bool:
    """앞 문단이 쪽 경계에서 끊겼는지: 마지막 인쇄 줄이 꽉 찼고 문장이 끝나지 않았으면 이어진 것으로 본다."""
    last_line = getattr(prev, "last_line", "")
    text = prev.text.rstrip()
    if not text:
        return False
    ended = text[-1] in _SENTENCE_END or text[-1] in _CLOSERS
    return visual_width(last_line) >= width * 0.85 and not ended


def _match_toc(blocks: list[Block], toc: list[TocEntry]) -> None:
    """차례 항목을 본문 제목에 순서대로 맞춘다. (제목이 차례와 조금 달라도 앞부분이 같으면 인정)"""
    pos = 0
    for entry in toc:
        target = _norm(entry.title)
        if not target:
            continue
        for j in range(pos, len(blocks)):
            b = blocks[j]
            if len(b.text) > 80:
                continue
            cand = _norm(re.sub(r"^\d+\.\s*", "", b.text))
            if len(cand) < 2:
                continue
            if cand == target or target.startswith(cand) or cand.startswith(target) or (len(cand) >= 6 and cand in target):
                if b.kind != HEADING:
                    b.kind = HEADING
                b.toc_page = entry.page
                entry.block = j
                pos = j + 1
                break


def _trim_front_matter(blocks: list[Block], toc: list[TocEntry], excluded: list[str]) -> None:
    """첫 차례 항목 앞(표지·속표지)을 본문에서 뺀다."""
    first = next((t.block for t in toc if t.block is not None), None)
    if not first:
        return
    excluded.append(f"표지·속표지 {first}블록")
    del blocks[:first]
    for t in toc:
        if t.block is not None:
            t.block -= first


def _assign_levels(blocks: list[Block]) -> None:
    for b in blocks:
        if b.kind != HEADING:
            continue
        if _CHAPTER.match(b.text) or re.match(r"^(프롤로그|에필로그|들어가며|나가며|머리말|맺음말|읽는 이에게)", b.text):
            b.level = 1
        elif b.toc_page is not None:
            b.level = 2
        else:
            b.level = 3
    # 장 번호 바로 뒤의 제목(장 이름)도 1단계
    for prev, cur in zip(blocks, blocks[1:]):
        if prev.kind == HEADING and cur.kind == HEADING and _CHAPTER.match(prev.text) and cur.level != 2:
            cur.level = 1


def _guess_section_numbers(blocks: list[Block]) -> None:
    """같은 장 안에서 2번 절부터 번호가 있고 첫 절에만 번호가 없으면 '1.' 을 붙인다."""
    chapter_sections: list[list[Block]] = [[]]
    for b in blocks:
        if b.kind == HEADING and _CHAPTER.match(b.text):
            chapter_sections.append([])
        elif b.kind == HEADING and b.level == 2:
            chapter_sections[-1].append(b)
    for sections in chapter_sections:
        if len(sections) >= 2 and not hasattr(sections[0], "number") and getattr(sections[1], "number", None) == "2":
            sections[0].text = f"1. {sections[0].text}"
            sections[0].number = "1"  # type: ignore[attr-defined]
            sections[0].flag("section_number_guess", "다음 절이 2번이라 1번으로 추정")


def _book_title(raw) -> str:
    for _, text, _ in raw:
        t = " ".join(text.split())
        if t:
            return t[:100]
    return ""
