"""작품 설정 자료(인물표·장소표·줄거리·관계도) 데이터 구조.

DB 테이블이 아니라 JSON 파일(data/uploads/{작품ID}/bible/bible.json)로 저장한다.
"""
from dataclasses import asdict, dataclass, field

MAIN_SECTION = ""  # 본편. 외전은 "외전 1" 처럼 구역 이름을 쓴다.


@dataclass
class OtherQuote:
    speaker: str
    text: str


@dataclass
class CharacterEntry:
    name: str
    group: str = "기타"
    description: str = ""
    narration_quotes: list[str] = field(default_factory=list)  # 해설 직접 묘사 & 성격이 드러나는 행동
    other_quotes: list[OtherQuote] = field(default_factory=list)  # 타 캐릭터가 묘사하는
    appearance: list[str] = field(default_factory=list)  # 외모
    remarks: str = ""  # 비고
    section: str = MAIN_SECTION
    line_count: int = 0  # 대본 대사 수 (참고용)


@dataclass
class PlaceEntry:
    name: str
    region: str = "기타"
    area: str = ""
    description_quotes: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    section: str = MAIN_SECTION


@dataclass
class EpisodeSummary:
    title: str
    summary: str = ""


@dataclass
class Relation:
    a: str
    b: str
    relation: str
    episodes: list[str] = field(default_factory=list)


@dataclass
class Bible:
    note: str = ""  # 설정 메모 (시간 흐름, 모순·확인 필요 사항)
    characters: list[CharacterEntry] = field(default_factory=list)
    places: list[PlaceEntry] = field(default_factory=list)
    overall_plot: str = ""
    episodes: list[EpisodeSummary] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)
    generated_at: str = ""
    updated_at: str = ""
    source_episodes: list[str] = field(default_factory=list)  # 생성에 사용한 화
    pre_stage: bool = False  # 차수 확정 전에 (작업 중 대본으로) 만든 인물표 — 1차로 옮긴 것
    based_on: str = ""  # 기준으로 삼은 차수 확정 시각 (그 뒤 다시 확정하면 '바뀜' 표시)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Bible":
        return cls(
            note=d.get("note", ""),
            characters=[
                CharacterEntry(
                    **{**c, "other_quotes": [OtherQuote(**q) for q in c.get("other_quotes", [])]}
                )
                for c in d.get("characters", [])
            ],
            places=[PlaceEntry(**p) for p in d.get("places", [])],
            overall_plot=d.get("overall_plot", ""),
            episodes=[EpisodeSummary(**e) for e in d.get("episodes", [])],
            relations=[Relation(**r) for r in d.get("relations", [])],
            generated_at=d.get("generated_at", ""),
            updated_at=d.get("updated_at", ""),
            source_episodes=list(d.get("source_episodes", [])),
            pre_stage=bool(d.get("pre_stage", False)),
            based_on=d.get("based_on", ""),
        )
