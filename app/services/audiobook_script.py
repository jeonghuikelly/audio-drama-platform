"""오디오북 대본 만들기: 정리된 원고 → 대본 행(원본 C열 / 읽을 내용 E열) → 쪽 추정 → 파일 분할안 → 시트 나누기.

대본 행 규칙 (샘플 'book_당신이 옳다_(11~57)_07-1_…xlsx' 기준)
  - 한 문장 = 한 행, 제목도 한 행
  - 문단·제목 사이에는 빈 행 1개 (빈 행에도 라인 번호가 붙음)
  - 읽을 내용(E열)은 원본과 같게 두되, 부연 설명 괄호만 지우고 처리 전/후(G:H…)에 기록한다.
    숫자·영어·기호 읽기 변환은 2단계에서 한다.
"""
import re
from dataclasses import asdict, dataclass, field

from app.services import audiobook_sentences
from app.services.audiobook_parser import HEADING, ParsedBook

MAX_LINES_PER_SHEET = 900  # 시트당 최대 행 수 (규칙표 '분량 나눔', 사용자 결정 2026-12-04)
KIND_HEADING = "heading"
KIND_SENTENCE = "sentence"
KIND_BLANK = "blank"

# 부연 설명 괄호 (전각·반각). 괄호만으로 된 줄은 지우지 않는다.
_PAREN = re.compile(r"\s?[（(][^（）()]{1,80}[）)]")


@dataclass
class BookLine:
    kind: str  # heading | sentence | blank
    text: str = ""  # C열: 책내용 원본
    read: str = ""  # E열: 읽을 내용 (TTS 입력)
    edits: list[list[str]] = field(default_factory=list)  # [[처리 전, 처리 후], …]
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    block: int = 0  # 원고 블록 번호
    level: int = 0  # 제목 단계

    def to_dict(self) -> dict:
        return asdict(self)


def remove_parentheses(text: str) -> tuple[str, list[list[str]]]:
    """문장 속 부연 설명 괄호를 지운다. (2차 1-1) → (지운 문장, [[처리 전, 처리 후]])"""
    stripped = text.strip()
    if re.fullmatch(r"[（(].*[）)][.?!]?", stripped):
        return text, []  # 괄호만으로 된 문장 — 사람이 판단 (예외 규칙)
    edits: list[list[str]] = []

    def _cut(m: re.Match) -> str:
        edits.append([m.group().strip(), ""])
        return ""

    result = _PAREN.sub(_cut, text)
    result = re.sub(r"\s{2,}", " ", result).strip()
    return result, edits


def build_lines(book: ParsedBook) -> list[BookLine]:
    lines: list[BookLine] = []
    for bi, block in enumerate(book.blocks):
        if lines:
            lines.append(BookLine(KIND_BLANK, block=bi))
        if block.kind == HEADING:
            read, edits = remove_parentheses(block.text)
            lines.append(BookLine(KIND_HEADING, block.text, read, edits, list(block.flags),
                                  [n for n in block.notes if n], bi, block.level or 3))
            continue
        sentences = audiobook_sentences.split_sentences(block.text)
        block_notes = _notes_by_flag(block)
        # 문장 경계에 걸친 메모(예: "끝났다.␣그리고")는 앞부분이 들어 있는 문장에 붙인다
        targets = []
        for code, note in block_notes:
            idx = next((k for k, x in enumerate(sentences) if note and _contains(x, note)), None)
            if idx is None and note:
                half = note.split(" ")[0] if " " in note else note[: max(2, len(note) // 2)]
                idx = next((k for k, x in enumerate(sentences) if _contains(x, half)), 0)
            targets.append((code, note, idx if idx is not None else 0))
        for k, s in enumerate(sentences):
            read, edits = remove_parentheses(s)
            line = BookLine(KIND_SENTENCE, s, read, edits, block=bi)
            # 문단 단위 검토 표시는 해당 내용이 들어 있는 문장에 붙인다
            for code, note, idx in targets:
                if idx == k:
                    line.flags.append(code)
                    if note:
                        line.notes.append(note)
            for code in audiobook_sentences.review_flags(s):
                line.flags.append(code)
            lines.append(line)
    return lines


def _notes_by_flag(block) -> list[tuple[str, str]]:
    return list(zip(block.flags, block.notes))


def _contains(sentence: str, note: str) -> bool:
    """검토 메모(앞뒤 몇 글자)가 이 문장 안에 있는지. 띄어쓰기 차이는 무시."""
    key = re.sub(r"\s", "", note)
    flat = re.sub(r"\s", "", sentence)
    return bool(key) and key in flat


# ---------------------------------------------------------------- 쪽 추정 / 분할


def estimate_pages(book: ParsedBook, lines: list[BookLine]) -> dict[int, tuple[int, bool]]:
    """블록별 시작 쪽 추정 → {블록 번호: (쪽, 차례에서 확인했는지)}.

    차례에 있는 제목은 그 쪽 번호를 그대로 쓰고, 그 사이는 글자 수 비율로 나눈다.
    """
    offsets = []
    total = 0
    for b in book.blocks:
        offsets.append(total)
        total += len(b.text)
    anchors = [(i, b.toc_page) for i, b in enumerate(book.blocks) if b.toc_page is not None]
    anchors = [a for k, a in enumerate(anchors) if k == 0 or a[1] >= anchors[k - 1][1]]  # 쪽이 거꾸로 가면 무시
    pages: dict[int, tuple[int, bool]] = {}
    if not anchors:
        return pages
    span_chars = offsets[anchors[-1][0]] - offsets[anchors[0][0]]
    span_pages = anchors[-1][1] - anchors[0][1]
    chars_per_page = span_chars / span_pages if span_pages > 0 and span_chars > 0 else 800.0
    for i in range(len(book.blocks)):
        prev = max((a for a in anchors if a[0] <= i), default=None, key=lambda a: a[0])
        nxt = min((a for a in anchors if a[0] > i), default=None, key=lambda a: a[0])
        if prev is not None and prev[0] == i:
            pages[i] = (prev[1], True)
            continue
        if prev is None:
            pages[i] = (max(1, anchors[0][1] - round((offsets[anchors[0][0]] - offsets[i]) / chars_per_page)), False)
        elif nxt is None:
            pages[i] = (prev[1] + int((offsets[i] - offsets[prev[0]]) / chars_per_page), False)
        else:
            ratio = (offsets[i] - offsets[prev[0]]) / max(1, offsets[nxt[0]] - offsets[prev[0]])
            pages[i] = (prev[1] + int(ratio * (nxt[1] - prev[1])), False)
    pages[-1] = (pages[len(book.blocks) - 1][0] + max(1, round(len(book.blocks[-1].text) / chars_per_page)), False)
    return pages


def block_line_ranges(lines: list[BookLine]) -> dict[int, tuple[int, int]]:
    """블록 번호 → (첫 행 위치, 마지막 행 위치)  (앞의 빈 행 제외)."""
    ranges: dict[int, tuple[int, int]] = {}
    for pos, line in enumerate(lines):
        if line.kind == KIND_BLANK:
            continue
        start, _ = ranges.get(line.block, (pos, pos))
        ranges[line.block] = (start, pos)
    return ranges


# 파일은 장 단위 (사용자 결정 2026-12-04)
#   - 장 = 번호가 붙은 1단계 제목 ("1장", "제1장"). 장이 없으면 부("1부", "제1부").
#     부 제목처럼 장 바로 앞에 이어진 제목은 그 장의 파일에 넣는다.
#   - 첫 장 앞의 내용(머리말·추천의 글·프롤로그 …)은 앞부분 파일 하나.
#   - 첫 장 뒤에 오는 에필로그·맺음말·나가며 … 부터 끝까지는 뒷부분 파일 하나.
#   - 장 제목이 없는 책은 파일 하나 (시트로만 나눔).
_CHAPTER = re.compile(r"^(제\s*)?\d+\s*장")
_VOLUME = re.compile(r"^(제\s*)?\d+\s*부")
_BACK_MATTER = re.compile(r"^(에필로그|맺음말|나가며|마치며|맺는\s*말|끝맺으며|후기|작가의\s*말|감사의\s*(글|말)|부록)")


def propose_parts(book: ParsedBook, lines: list[BookLine]) -> list[int]:
    """파일을 나눌 시작 블록 번호 목록을 제안한다. (장 단위, 앞부분·뒷부분은 따로 파일 하나)"""
    blocks = book.blocks
    ranges = block_line_ranges(lines)
    if not ranges:
        return []
    top = [i for i, b in enumerate(blocks) if b.kind == HEADING and b.level == 1]
    units = [i for i in top if _CHAPTER.match(blocks[i].text)] or [i for i in top if _VOLUME.match(blocks[i].text)]
    if not units:
        return [0]
    starts = []
    for u in units:
        start = u
        # 장 바로 앞에 이어진 제목(부 제목 등)은 그 장의 파일로
        while start - 1 > (starts[-1] if starts else 0) and blocks[start - 1].kind == HEADING \
                and _VOLUME.match(blocks[start - 1].text):
            start -= 1
        starts.append(start)
    back = next((i for i in top if i > units[0] and _BACK_MATTER.match(blocks[i].text)), None)
    if back is not None:
        starts = [s for s in starts if s < back] + [back]
    if starts[0] != 0:
        starts.insert(0, 0)
    return starts


def split_sheets(lines: list[BookLine], max_lines: int = MAX_LINES_PER_SHEET) -> list[tuple[int, int]]:
    """파일 하나의 행을 시트로 나눈다. 반환: [(시작 위치, 끝 위치 + 1), …]

    max_lines 를 넘으면 시트 수 = 올림(행 수 / max_lines) 로 정하고 고르게 나눈다.
    문단 경계(빈 행 다음 행)에서 자르고, 목표 위치 가까이에 제목이 있으면 제목 앞에서 자른다.
    문단 사이 빈 행은 앞 시트의 끝에 남는다.
    """
    n = len(lines)
    if n <= max_lines:
        return [(0, n)]
    count = -(-n // max_lines)
    paragraph = [p for p in range(1, n) if lines[p].kind != KIND_BLANK and lines[p - 1].kind == KIND_BLANK]
    sheets: list[tuple[int, int]] = []
    start = 0
    for k in range(count - 1, 0, -1):  # k = 이 시트 뒤에 남는 시트 수
        target = start + (n - start) / (k + 1)
        low, high = max(start + 1, n - k * max_lines), start + max_lines  # 이 시트도, 남은 시트도 넘치지 않게
        allowed = [p for p in paragraph if low <= p <= high]
        if not allowed:
            cut = min(high, n - 1)  # 문단이 너무 길면 문단 안에서 자름
        else:
            window = (n - start) / (k + 1) * 0.15
            headings = [p for p in allowed if lines[p].kind == KIND_HEADING and abs(p - target) <= window]
            cut = min(headings or allowed, key=lambda p: abs(p - target))
        sheets.append((start, cut))
        start = cut
    sheets.append((start, n))
    return sheets


def part_lines(lines: list[BookLine], starts: list[int], index: int) -> list[BookLine]:
    """index 번째 파일에 들어갈 행 (앞뒤 빈 행 제거)."""
    ranges = block_line_ranges(lines)
    last_block = max(ranges) if ranges else 0
    s = starts[index]
    end_block = starts[index + 1] - 1 if index + 1 < len(starts) else last_block
    blocks = [b for b in range(s, end_block + 1) if b in ranges]
    if not blocks:
        return []
    return lines[min(ranges[b][0] for b in blocks): max(ranges[b][1] for b in blocks) + 1]
