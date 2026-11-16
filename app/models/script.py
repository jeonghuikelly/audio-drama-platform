"""대본 행 데이터 구조.

원고 → (규칙 분류 / 추후 AI 변환) → ScriptLine 목록 → XLSX 생성기
의 흐름에서 가운데 형식이다. DB 테이블이 아니라 메모리용 데이터 클래스다.

규칙 문서: docs/script_guide.md
"""
from dataclasses import dataclass, field
from enum import Enum


class LineType(str, Enum):
    NARRATION = "해설"
    DIALOGUE = "대사"
    THOUGHT = "속마음"  # 대사 열에 "(속) " 접두어
    EFFECT = "효과음"  # 배역 E, 대사 열 <…>
    MUSIC = "음악"  # 배역 M, 대사 열 <…>
    MESSAGE = "메시지"  # 시스템 음성/알림
    STATUS = "상태창"  # 상태창/퀘스트 창
    DOCUMENT = "문서"  # 게시글, 댓글, 편지 내용 등
    DIVIDER = "구분선"  # 원작의 *** (대사 열에 ***)
    SCENE_CHANGE = "씬전환"  # 원작에 *** 는 없지만 장소가 바뀜 (씬 열에 "씬 전환")


class Special(str, Enum):
    """특수 장면 구분 (배경색과 씬 열 표기에 사용)."""

    NONE = ""
    FLASHBACK = "회상"
    IMAGINATION = "상상"
    PHONE = "전화"
    DREAM = "꿈"
    LETTER = "편지"
    NOTE = "쪽지"
    OTHER = "기타"  # 그 밖의 특수 장면 (씬 열에 상황을 적음)


# 배역 열에 자동으로 들어가는 이름
FIXED_CHARACTER = {
    LineType.NARRATION: "해설",
    LineType.EFFECT: "E",
    LineType.MUSIC: "M",
    LineType.MESSAGE: "메시지",
    LineType.STATUS: "상태창",
}

# 화자가 있어야 하는 행 종류
SPEAKER_TYPES = {LineType.DIALOGUE, LineType.THOUGHT}


@dataclass
class ScriptLine:
    type: LineType
    text: str = ""  # 따옴표 정제가 끝난 본문 ("(속) ", "<>" 같은 표기는 XLSX 생성 시 붙인다)
    character: str = ""  # 비워두면 FIXED_CHARACTER 또는 "?" 사용
    scene: str = ""  # 씬 열: 장소명 또는 특수 장면 표기
    note: str = ""  # F 연출 열: 시간 정보, 메모
    special: Special = Special.NONE
    muffled: bool = False  # (MF) 입이 가려진 대사
    speaker_uncertain: bool = False  # 화자 불확실 → "이름?" + 노란색
    text_uncertain: bool = False  # 해설/대사/속마음 판별 모호 → 대사 열 빨간 글씨
    scene_uncertain: bool = False  # 장소 불명확/유추 → 씬 열 빨간 글씨
    hints: list[str] = field(default_factory=list)  # 원고 서식 단서 등 (AI 변환용 참고)
    speaker_confidence: float | None = None  # AI가 매긴 화자 확신도 (검증/통계용)

    def to_dict(self) -> dict:
        return {
            "type": self.type.value, "text": self.text, "character": self.character,
            "scene": self.scene, "note": self.note, "special": self.special.value,
            "muffled": self.muffled, "speaker_uncertain": self.speaker_uncertain,
            "text_uncertain": self.text_uncertain, "scene_uncertain": self.scene_uncertain,
            "hints": list(self.hints), "speaker_confidence": self.speaker_confidence,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ScriptLine":
        return cls(
            type=LineType(d["type"]), text=d.get("text", ""), character=d.get("character", ""),
            scene=d.get("scene", ""), note=d.get("note", ""), special=Special(d.get("special", "")),
            muffled=d.get("muffled", False), speaker_uncertain=d.get("speaker_uncertain", False),
            text_uncertain=d.get("text_uncertain", False), scene_uncertain=d.get("scene_uncertain", False),
            hints=list(d.get("hints", [])), speaker_confidence=d.get("speaker_confidence"),
        )

    def display_character(self) -> str:
        if self.type in (LineType.DIVIDER, LineType.SCENE_CHANGE):
            return ""
        name = self.character or FIXED_CHARACTER.get(self.type, "")
        if self.type == LineType.DOCUMENT and not name:
            name = "문서"
        if self.type in SPEAKER_TYPES and not name:
            return "?"
        if self.speaker_uncertain and not name.endswith("?"):
            name += "?"
        return name

    def display_scene(self) -> str:
        if self.type == LineType.SCENE_CHANGE:
            return "씬 전환"
        return self.scene

    def display_text(self) -> str:
        if self.type == LineType.DIVIDER:
            return "***"
        if self.type == LineType.SCENE_CHANGE:
            return ""
        text = self.text
        if self.type in (LineType.EFFECT, LineType.MUSIC) and not text.startswith("<"):
            text = f"<{text}>"
        if self.type == LineType.THOUGHT and not text.startswith("(속)"):
            text = f"(속) {text}"
        if self.muffled and "(MF)" not in text:
            text = f"(MF) {text}"
        return text

    @property
    def needs_yellow(self) -> bool:
        return self.speaker_uncertain or (self.type in SPEAKER_TYPES and not self.character)


@dataclass
class Episode:
    title: str
    lines: list[ScriptLine] = field(default_factory=list)


@dataclass
class Script:
    title: str
    episodes: list[Episode] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "episodes": [{"title": e.title, "lines": [l.to_dict() for l in e.lines]} for e in self.episodes],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Script":
        return cls(
            title=d["title"],
            episodes=[Episode(e["title"], [ScriptLine.from_dict(l) for l in e["lines"]]) for e in d["episodes"]],
        )
