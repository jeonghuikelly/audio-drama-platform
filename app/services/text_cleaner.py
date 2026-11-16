"""따옴표 정제 및 문단 쪼개기 (가이드 3.2, 3.4).

판단이 필요 없는 기계적인 규칙만 여기서 처리한다.
"""
import re
from dataclasses import dataclass

DOUBLE_QUOTES = "“”\""
OPEN_SINGLE = "‘'"
CLOSE_SINGLE = "’'"

DIVIDER_PATTERN = re.compile(r"^\s*(\*\s*){3,}\s*$|^\s*(＊\s*){3,}\s*$")

# 큰따옴표로 둘러싸인 구간 (“…” 또는 "…")
_DOUBLE_SEGMENT = re.compile(r"“[^“”]*”|\"[^\"]*\"")
# 작은따옴표 구간 (‘…’)
_SINGLE_SEGMENT = re.compile(r"‘[^‘’]*’")
# 속마음으로 볼 수 있는 작은따옴표 구간: 안쪽이 문장부호로 끝남 (‘설마…… 오늘도?’)
_THOUGHT_END = re.compile(r"[.?!…~]\s*$")


def remove_double_quotes(text: str) -> str:
    """모든 큰따옴표 삭제."""
    return text.translate({ord(q): None for q in DOUBLE_QUOTES}).strip()


def is_divider(text: str) -> bool:
    return bool(DIVIDER_PATTERN.match(text))


def is_whole_single_quoted(text: str) -> bool:
    """문단 전체가 ‘…’ 로 감싸져 있는지 (속마음)."""
    t = text.strip()
    return (
        len(t) >= 2
        and t[0] in OPEN_SINGLE
        and t[-1] in CLOSE_SINGLE
        and not any(q in t[1:-1] for q in "‘’")
    )


def to_thought_text(text: str) -> str:
    """‘속마음’ → 따옴표만 제거한 본문. ("(속) " 접두어는 XLSX 생성 시 붙임)"""
    t = text.strip()
    if is_whole_single_quoted(t):
        t = t[1:-1]
    return t.strip()


def thought_line(text: str) -> str:
    """가이드 3.4: 여는 작은따옴표 → "(속) ", 닫는 작은따옴표 삭제."""
    return f"(속) {to_thought_text(text)}"


@dataclass
class Segment:
    kind: str  # "narration" | "dialogue" | "thought"
    text: str


def split_paragraph(text: str) -> list[Segment]:
    """한 문단을 해설 / 대사 / 속마음 조각으로 나눈다.

    - “…” 구간 → 대사 (큰따옴표 삭제)
    - 문단 전체가 ‘…’ → 속마음
    - 해설 안의 ‘…’ 는 문장부호로 끝나는 경우만 속마음으로 분리, 나머지(강조)는 원문 유지
    """
    t = text.strip()
    if not t:
        return []
    if is_whole_single_quoted(t):
        return [Segment("thought", to_thought_text(t))]

    segments: list[Segment] = []
    pos = 0
    for m in _DOUBLE_SEGMENT.finditer(t):
        _append_narration(segments, t[pos:m.start()])
        inner = remove_double_quotes(m.group())
        if inner:
            segments.append(Segment("dialogue", inner))
        pos = m.end()
    _append_narration(segments, t[pos:])

    # 짝이 맞지 않는 큰따옴표가 남았으면 정리
    for s in segments:
        if any(q in s.text for q in DOUBLE_QUOTES):
            s.text = remove_double_quotes(s.text)
    return [s for s in segments if s.text]


def _append_narration(segments: list[Segment], chunk: str) -> None:
    chunk = chunk.strip()
    if not chunk:
        return
    pos = 0
    for m in _SINGLE_SEGMENT.finditer(chunk):
        inner = m.group()[1:-1].strip()
        # 문장부호로 끝나고 앞뒤가 문장 경계일 때만 속마음으로 분리
        before = chunk[:m.start()].rstrip()
        after = chunk[m.end():].lstrip()
        boundary_before = not before or before[-1] in ".?!…"
        boundary_after = not after or after[0] in "“‘" or _starts_new_sentence(after)
        if _THOUGHT_END.search(inner) and boundary_before and boundary_after:
            narration_before = chunk[pos:m.start()].strip()
            if narration_before:
                segments.append(Segment("narration", narration_before))
            segments.append(Segment("thought", inner))
            pos = m.end()
    rest = chunk[pos:].strip()
    if rest:
        segments.append(Segment("narration", rest))


def _starts_new_sentence(text: str) -> bool:
    # 한국어 조사로 이어지면(‘그것’이라면) 강조로 본다.
    return not re.match(r"^[이가은는을를의에와과도만로라고며면]", text)
