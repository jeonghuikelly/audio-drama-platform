"""오디오북 문장 분리 — 1차 원본 검수 체크리스트 '규칙표' 1~4장.

- 마침표·물음표·느낌표 뒤에서 줄을 나눈다. (1-a)
- 따옴표·괄호가 문장부호 뒤에 붙어 있으면 앞 문장에 함께 둔다. (W-6)
- 따옴표 문장이 더 큰 문장 안에 안겨 있으면(“…”라고, “…” 하고, ‘…’ 안도하게) 나누지 않는다. (1-c)
- 따옴표만으로 된 문장은 안의 문장마다 나눈다. (기본 규칙)
- 괄호 안의 문장은 나누지 않는다. (4-c) 문장 끝 뒤에 오는 괄호는 따로 한 줄. (4-b)
- 숫자·약어 뒤의 점(45.2 / 1. / P. 슬론 / Q.)은 문장 끝으로 보지 않는다. (5-a, W-a)
- 줄임표·콜론·줄표는 나누지 않고 검토 표시만 한다. (1-e, 1-g, 1-d — 사람 판단)
"""
import re

_ENDS = ".?!"
_OPEN_TO_CLOSE = {"“": "”", "‘": "’", "(": ")", "（": "）", "「": "」", "『": "』", "《": "》", "〈": "〉", "[": "]"}
_CLOSE_TO_OPEN = {v: k for k, v in _OPEN_TO_CLOSE.items()}
_CLOSERS = "”’)）」』》〉]\"'"
_QUOTES = "“‘"
_PARENS = "(（「『《〈["
# 따옴표·괄호가 닫힌 직후 이 말이 오면 앞 문장에 안긴 것으로 본다
_EMBED_AFTER = re.compile(
    r"^(\s*(하고|하며|하는|하던|하면서|하니|한다|했다|하자|하듯|하기|라고|라는|라며|이라|이라고|이라는|"
    r"같은|같이|처럼|등의|등을|등)\b|[^\s.?!…])")


def _boundary_ok(text: str, i: int) -> bool:
    """text[i] 가 문장부호일 때, 여기서 문장이 끝나는지 (숫자·약어 점 제외)."""
    ch = text[i]
    if ch != ".":
        return True
    before = text[:i]
    token = before.split()[-1] if before.split() else ""
    token = token.lstrip("“‘\"'(（「『《〈[")
    if not token:
        return False
    if token.isdigit():  # "1." 목록 번호, "45.2"
        return False
    if re.fullmatch(r"[A-Za-z]{1,2}", token) or re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]?", token):
        return False  # P. 슬론, Q. / A.T
    after = text[i + 1:i + 2]
    if after.isdigit():
        return False
    return True


def _top_level_spans(text: str) -> list[tuple[int, int, str]]:
    """가장 바깥쪽 따옴표·괄호 구간 목록 → (여는 위치, 닫는 위치, 여는 부호). 짝이 없는 부호는 무시."""
    spans: list[tuple[int, int, str]] = []
    stack: list[tuple[str, int]] = []
    for i, ch in enumerate(text):
        closes_top = stack and ch in _CLOSE_TO_OPEN and stack[-1][0] == _CLOSE_TO_OPEN[ch]
        # 원고 인식 오류로 여는 따옴표가 두 번 나온 경우("‘나‘가") → 닫는 것으로 본다
        same_quote_again = stack and ch in _QUOTES and stack[-1][0] == ch and i > 0 and not text[i - 1].isspace()
        if closes_top or same_quote_again:
            opener, pos = stack.pop()
            if not stack:
                spans.append((pos, i, opener))
        elif ch in _OPEN_TO_CLOSE:
            stack.append((ch, i))
    return spans


def split_sentences(text: str) -> list[str]:
    """문단 하나를 문장 목록으로 나눈다. 원문 글자는 바꾸지 않는다(앞뒤 공백만 정리)."""
    text = text.strip()
    if not text:
        return []
    n = len(text)
    # 1) 문장 끝 후보: 문장부호(+닫는 부호) 뒤가 공백·끝·여는 부호인 곳
    candidates: list[int] = []
    i = 0
    while i < n:
        if text[i] in _ENDS and _boundary_ok(text, i):
            j = i + 1
            while j < n and text[j] in _ENDS + "…":
                j += 1
            while j < n and text[j] in _CLOSERS:
                j += 1
            if j >= n or text[j].isspace() or text[j] in _QUOTES + _PARENS:
                candidates.append(j)
            i = j
            continue
        i += 1
    if not candidates:
        return [text]

    # 2) 괄호 안, 안긴 따옴표 안의 후보는 지운다
    spans = _top_level_spans(text)
    keep = set(candidates)
    for open_pos, close_pos, opener in spans:
        inside = [c for c in candidates if open_pos < c <= close_pos]
        if not inside:
            continue
        if opener in _PARENS:
            keep.difference_update(inside)
            continue
        prev_bound = max([c for c in keep if c <= open_pos], default=0)
        before = text[prev_bound:open_pos].strip()
        embedded = bool(before) or bool(_EMBED_AFTER.match(text[close_pos + 1:]))
        if embedded:
            keep.difference_update(inside)

    # 3) 나누기
    out: list[str] = []
    start = 0
    for c in sorted(keep):
        piece = text[start:c].strip()
        if piece:
            out.append(piece)
        start = c
    rest = text[start:].strip()
    if rest:
        out.append(rest)
    return out


def review_flags(sentence: str) -> list[str]:
    """사람이 확인해야 할 문장 부호 (나누지 않고 표시만)."""
    flags = []
    if "…" in sentence.rstrip("…”’ ") or re.search(r"\.\.\.", sentence):
        flags.append("ellipsis")
    if re.search(r"\S\s?:\s", sentence) and not re.search(r"\d:\d", sentence):
        flags.append("colon")
    if "―" in sentence or "—" in sentence:
        flags.append("dash")
    if len(sentence) > 200:
        flags.append("long_line")
    return flags
