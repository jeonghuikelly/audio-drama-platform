"""규칙 기반 대본 초안 생성 (AI 없음).

원고 문단 → ScriptLine 목록. 판단이 필요한 부분(화자, 장소, 회상 여부 등)은
비워두고 표시만 해 둔다. 지시서 003에서 AI가 이 부분을 채운다.

- 대사 화자: "?" + 노란색 (화자 불확실)
- *** 다음 행 장소: "[?]" 빨간 글씨 (장소 불명확)
- 출판사 서식 단서: F 연출 열에 메모
"""
import re

from app import config
from app.models.script import Episode, LineType, Script, ScriptLine
from app.services import text_cleaner
from app.services.docx_parser import HINT_DOCUMENT, HINT_SMALL_FONT, ParsedEpisode, ParsedManuscript

# 효과음 후보: 짧고, 한글+문장부호만, '-' '!' 가 있거나 같은 글자가 반복 (예: 쿠웅-!, 화르륵!, 웅성웅성.)
_EFFECT_CHARS = re.compile(r"^[가-힣\s\-!~.…,]+$")
_EFFECT_MAX_LEN = 15
_NOT_EFFECT_ENDINGS = ("다.", "다!", "요.", "요!", "까?", "지.", "네.", "나?")


def build_script(manuscript: ParsedManuscript, title: str) -> Script:
    return Script(
        title=title,
        episodes=[build_episode(ep) for ep in manuscript.episodes],
    )


def build_episode(parsed: ParsedEpisode) -> Episode:
    lines: list[ScriptLine] = []
    narration_buf: list[str] = []
    narration_hint_notes: list[str] = []
    need_place = False  # *** 다음 첫 행에 [?] 장소 표시

    def add(line: ScriptLine) -> None:
        nonlocal need_place
        if need_place and line.type not in (LineType.DIVIDER, LineType.SCENE_CHANGE):
            line.scene = "[?]"
            line.scene_uncertain = True
            need_place = False
        lines.append(line)

    def flush_narration() -> None:
        if not narration_buf:
            return
        for chunk in _split_long("\n".join(narration_buf), config.NARRATION_MAX_CHARS):
            add(ScriptLine(type=LineType.NARRATION, text=chunk))
        if narration_hint_notes:
            lines[-1].note = "\n".join(dict.fromkeys(narration_hint_notes))
        narration_buf.clear()
        narration_hint_notes.clear()

    paragraphs = parsed.paragraphs
    k = 0
    while k < len(paragraphs):
        p = paragraphs[k]
        text = p.text.strip()

        if not text:
            flush_narration()
            k += 1
            continue

        if text_cleaner.is_divider(text):
            flush_narration()
            add(ScriptLine(type=LineType.DIVIDER))
            need_place = True
            k += 1
            continue

        # 문서 서식(문서//, 고딕//) 구간 → 문서 행
        if p.hint == HINT_DOCUMENT:
            flush_narration()
            add(ScriptLine(type=LineType.DOCUMENT, text=text_cleaner.remove_double_quotes(text),
                           note="원고 서식: 문서", hints=[HINT_DOCUMENT]))
            k += 1
            continue

        # [시스템 메시지] / 상태창 블록
        if text.startswith("[") and "“" not in text:
            flush_narration()
            block = [text]
            k += 1
            while k < len(paragraphs) and paragraphs[k].text.strip() and not _starts_quote(paragraphs[k].text):
                nxt = paragraphs[k].text.strip()
                if text_cleaner.is_divider(nxt):
                    break
                # 대괄호로 시작하지 않는 일반 문장이 오면 상태창 내용인지 해설인지 구분:
                # 상태창 내용은 보통 "항목 : 값" 형태이거나 ※ 로 시작한다.
                if not nxt.startswith("[") and not _looks_like_status_item(nxt):
                    break
                block.append(nxt)
                k += 1
            is_status = len(block) >= 3 or any(not b.startswith("[") for b in block)
            add(ScriptLine(type=LineType.STATUS if is_status else LineType.MESSAGE, text="\n".join(block)))
            continue

        # 효과음 후보
        if _looks_like_effect(text):
            flush_narration()
            add(ScriptLine(type=LineType.EFFECT, text=text.rstrip(".").strip()))
            k += 1
            continue

        # 일반 문단: 해설/대사/속마음 분리
        segments = text_cleaner.split_paragraph(text)
        hint_note = "원고 서식: 작은 글씨 (회상/기억 속 음성?)" if p.hint == HINT_SMALL_FONT else ""
        for seg in segments:
            if seg.kind == "narration":
                narration_buf.append(seg.text)
                if hint_note:
                    narration_hint_notes.append(hint_note)
                continue
            flush_narration()
            line_type = LineType.DIALOGUE if seg.kind == "dialogue" else LineType.THOUGHT
            line = ScriptLine(type=line_type, text=seg.text)
            if hint_note:
                line.note = hint_note
                line.hints.append(HINT_SMALL_FONT)
            add(line)
        k += 1

    flush_narration()
    return Episode(title=parsed.title, lines=lines)


def _starts_quote(text: str) -> bool:
    t = text.strip()
    return bool(t) and t[0] in "“\"‘'"


def _looks_like_status_item(text: str) -> bool:
    return " : " in text or text.startswith(("※", "-", "·", "•")) or bool(re.match(r"^\d+\)", text))


def _looks_like_effect(text: str) -> bool:
    t = text.strip()
    if len(t) > _EFFECT_MAX_LEN or not _EFFECT_CHARS.match(t):
        return False
    if t.endswith(_NOT_EFFECT_ENDINGS) or " " in t.strip(" .!"):
        return False
    core = re.sub(r"[\s\-!~.…,]", "", t)
    if not core:
        return False
    has_marks = "-" in t or "!" in t
    repeated = len(core) >= 2 and (len(set(core)) < len(core))
    return has_marks or repeated


def _split_long(text: str, max_chars: int) -> list[str]:
    """한 셀이 max_chars를 넘으면 줄(단락) 경계에서 나눈다."""
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.split("\n"):
        if current and size + len(line) + 1 > max_chars:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks
