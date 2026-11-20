"""인물표·장소표·줄거리·관계도 생성 (Claude).

2단계로 만든다. (작품 전체를 한 번에 보내면 요금제 한도에 걸리기 쉬움)
  1) 화별 수집: 화마다 원고 본문 + 그 화의 배역 목록 → 인물 정보/원문 인용, 장소, 줄거리, 관계
  2) 전체 정리: 화별 결과 요약 → 분류 그룹, 최종 설명, 장소 지역 정리, 전체 줄거리, 관계도, 설정 메모

품질 장치
  - 원문 인용은 실제 원고에 있는 문장인지 프로그램이 확인하고, 없으면 버린다.
  - 인물은 작업본 대본에서 대사가 있는 배역만 남긴다. (가이드: 대사 없는 인물은 배역표에서 제외)
  - 화별 결과는 캐시에 저장 → 중단/실패 후 다시 실행하면 이어서 진행
"""
import hashlib
import json
import logging
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from app import config
from app.models.bible import (
    MAIN_SECTION,
    Bible,
    CharacterEntry,
    EpisodeSummary,
    OtherQuote,
    PlaceEntry,
    Relation,
)
from app.models.script import SPEAKER_TYPES, Script
from app.services import ai_converter, llm
from app.services.ai_converter import ConversionError, Usage
from app.services.docx_parser import ParsedManuscript

logger = logging.getLogger(__name__)

PROMPT_VERSION = "bible-v1"
MAX_NARRATION_QUOTES = 6
MAX_OTHER_QUOTES = 4
MAX_APPEARANCE = 4
MAX_PLACE_QUOTES = 3

_STR_LIST = {"type": "array", "items": {"type": "string"}}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


EPISODE_SCHEMA = _obj({
    "characters": {"type": "array", "items": _obj({
        "name": {"type": "string"},
        "description": {"type": "string"},
        "facts": _STR_LIST,
        "appearance": _STR_LIST,
        "narration_quotes": _STR_LIST,
        "other_quotes": {"type": "array", "items": _obj({"speaker": {"type": "string"}, "text": {"type": "string"}})},
    })},
    "places": {"type": "array", "items": _obj({
        "name": {"type": "string"},
        "region": {"type": "string"},
        "area": {"type": "string"},
        "description_quotes": _STR_LIST,
    })},
    "summary": {"type": "string"},
    "relations": {"type": "array", "items": _obj({
        "a": {"type": "string"}, "b": {"type": "string"}, "relation": {"type": "string"},
    })},
})

MERGE_SCHEMA = _obj({
    "note": {"type": "string"},
    "characters": {"type": "array", "items": _obj({
        "name": {"type": "string"}, "group": {"type": "string"},
        "description": {"type": "string"}, "remarks": {"type": "string"},
    })},
    "places": {"type": "array", "items": _obj({
        "name": {"type": "string"}, "region": {"type": "string"}, "area": {"type": "string"},
        "aliases": _STR_LIST,
    })},
    "overall_plot": {"type": "string"},
    "relations": {"type": "array", "items": _obj({
        "a": {"type": "string"}, "b": {"type": "string"}, "relation": {"type": "string"},
        "episodes": _STR_LIST,
    })},
})


class BibleCancelled(Exception):
    """사용자가 중단을 요청함 (끝난 화의 결과는 캐시에 남음)."""


class BibleError(Exception):
    """사용자에게 보여줄 생성 오류."""


ProgressCallback = Callable[[int, int, str, Usage], None]
StepCallback = Callable[[str, str, int, float, bool], None]  # (event, kind, units, seconds, used_ai)


# ------------------------------------------------------------------ 보조


def section_of(title: str) -> str:
    """화 제목이 외전이면 구역 이름("외전 1"), 아니면 본편("")."""
    m = re.search(r"외전\s*(\d*)", title)
    if not m:
        return MAIN_SECTION
    return f"외전 {m.group(1)}".strip()


_QUOTE_NORM = re.compile(r"[\s“”\"‘’']")


def _qnorm(text: str) -> str:
    return _QUOTE_NORM.sub("", (text or "").replace("...", "…"))


def verify_quotes(quotes: list[str], source_norm: str, stats: Counter) -> list[str]:
    """원고에 실제로 있는 인용만 남긴다."""
    kept = []
    for q in quotes:
        q = (q or "").strip().strip("“”\"‘’'").strip()
        if not q:
            continue
        if _qnorm(q) and _qnorm(q) in source_norm:
            kept.append(q)
            stats["quotes_kept"] += 1
        else:
            stats["quotes_dropped"] += 1
    return kept


def speaker_counts(script: Script) -> dict[str, Counter]:
    """화 제목 → 배역별 대사 수 (대사·속마음, 배역이 있는 행만)."""
    out: dict[str, Counter] = {}
    for ep in script.episodes:
        c = Counter(l.character for l in ep.lines if l.type in SPEAKER_TYPES and l.character)
        out[ep.title] = c
    return out


def _cached_call(cache_dir: Path, system: str, user: str, schema: dict, usage: Usage, stats: Counter) -> dict:
    key = hashlib.sha256("\n".join([PROMPT_VERSION, *llm.cache_parts(),
                                    json.dumps(schema, sort_keys=True), system, user]).encode()).hexdigest()[:32]
    path = cache_dir / f"{key}.json"
    if path.exists():
        stats["cached_steps"] += 1
        return json.loads(path.read_text(encoding="utf-8"))["result"]
    try:
        result, u = ai_converter.call_model(system, user, schema)
    except ai_converter.OutputTooLongError as exc:
        raise BibleError("응답이 출력 한도를 넘었습니다. .env 의 최대 출력 토큰 설정을 늘려 주세요.") from exc
    except ConversionError as exc:
        raise BibleError(str(exc)) from exc
    usage.add(u)
    path.write_text(json.dumps({"result": result, "usage": u.__dict__}, ensure_ascii=False), encoding="utf-8")
    return result


def _system(prompt_file: str) -> str:
    guide = config.SCRIPT_GUIDE_PATH.read_text(encoding="utf-8")
    task = (config.PROMPT_DIR / prompt_file).read_text(encoding="utf-8")
    return f"# 대본 작성 가이드 (참고)\n\n{guide}\n\n---\n\n{task}"


# ------------------------------------------------------------------ 1단계: 화별 수집


def _episode_message(work_title: str, title: str, counts: Counter, registry: dict, body: str) -> str:
    rows = []
    for name, n in counts.most_common():
        desc = (registry.get(name) or {}).get("description", "")
        rows.append(f"- {name} (대사 {n})" + (f" — {desc}" if desc else ""))
    return "\n".join([
        f"작품: {work_title}", f"화: {title}", "",
        "## 이 화의 배역 목록 (이 이름만 사용)", *(rows or ["(대사가 있는 배역 없음)"]), "",
        "## 원고 본문", body,
    ])


@dataclass
class EpisodeInfo:
    title: str
    characters: list[dict] = field(default_factory=list)
    places: list[dict] = field(default_factory=list)
    summary: str = ""
    relations: list[dict] = field(default_factory=list)


def collect_episode(work_title, title, body, counts, registry, cache_dir, usage, stats) -> EpisodeInfo:
    raw = _cached_call(cache_dir, _system("bible_episode.md"),
                       _episode_message(work_title, title, counts, registry, body), EPISODE_SCHEMA, usage, stats)
    source = _qnorm(body)
    allowed = set(counts)
    info = EpisodeInfo(title=title, summary=(raw.get("summary") or "").strip())
    for c in raw.get("characters", []):
        name = (c.get("name") or "").strip()
        if name not in allowed:
            stats["characters_skipped"] += 1  # 대사가 없거나 배역명이 다른 인물
            continue
        info.characters.append({
            "name": name,
            "description": (c.get("description") or "").strip(),
            "facts": [f for f in c.get("facts", []) if f],
            "appearance": verify_quotes(c.get("appearance", []), source, stats),
            "narration_quotes": verify_quotes(c.get("narration_quotes", []), source, stats),
            "other_quotes": [
                {"speaker": (q.get("speaker") or "").strip(), "text": t}
                for q in c.get("other_quotes", [])
                for t in verify_quotes([q.get("text", "")], source, stats)
            ],
        })
    for p in raw.get("places", []):
        if not (p.get("name") or "").strip():
            continue
        info.places.append({
            "name": p["name"].strip(), "region": (p.get("region") or "기타").strip() or "기타",
            "area": (p.get("area") or "").strip(),
            "description_quotes": verify_quotes(p.get("description_quotes", []), source, stats),
        })
    for r in raw.get("relations", []):
        if r.get("a") in allowed and r.get("b") in allowed and r.get("relation"):
            info.relations.append({"a": r["a"], "b": r["b"], "relation": r["relation"].strip()})
    return info


# ------------------------------------------------------------------ 2단계: 전체 정리


def _merge_message(work_title: str, infos: list[EpisodeInfo], line_counts: Counter) -> str:
    chars: dict[str, dict] = {}
    places: dict[str, dict] = {}
    for info in infos:
        for c in info.characters:
            e = chars.setdefault(c["name"], {"name": c["name"], "lines": line_counts.get(c["name"], 0),
                                              "episodes": [], "descriptions": [], "facts": []})
            e["episodes"].append(info.title)
            if c["description"]:
                e["descriptions"].append(f"[{info.title}] {c['description']}")
            e["facts"].extend(c["facts"])
        for p in info.places:
            e = places.setdefault(p["name"], {"name": p["name"], "region": p["region"], "area": p["area"],
                                               "episodes": []})
            e["episodes"].append(info.title)
    payload = {
        "characters": list(chars.values()),
        "places": list(places.values()),
        "episode_summaries": [{"title": i.title, "summary": i.summary} for i in infos],
        "relations": [{**r, "episode": i.title} for i in infos for r in i.relations],
    }
    return f"작품: {work_title}\n\n## 화별 수집 결과 (JSON)\n" + json.dumps(payload, ensure_ascii=False, indent=1)


def assemble(infos: list[EpisodeInfo], merged: dict, line_counts: Counter) -> Bible:
    """화별 결과(인용) + 전체 정리 결과(분류·설명) → Bible."""
    per_char: dict[str, dict] = defaultdict(lambda: {"narration": [], "other": [], "appearance": [],
                                                     "episodes": [], "descriptions": []})
    for info in infos:
        for c in info.characters:
            d = per_char[c["name"]]
            d["episodes"].append(info.title)
            d["descriptions"].append(c["description"])
            for q in c["narration_quotes"]:
                if q not in d["narration"]:
                    d["narration"].append(q)
            for q in c["other_quotes"]:
                if all(q["text"] != x["text"] for x in d["other"]):
                    d["other"].append(q)
            for q in c["appearance"]:
                if q not in d["appearance"]:
                    d["appearance"].append(q)

    def char_section(name: str) -> str:
        sections = {section_of(t) for t in per_char[name]["episodes"]}
        if MAIN_SECTION in sections or not sections:
            return MAIN_SECTION
        return sorted(sections)[0]

    bible = Bible(note=(merged.get("note") or "").strip(),
                  overall_plot=(merged.get("overall_plot") or "").strip())
    seen = set()
    for c in merged.get("characters", []):
        name = (c.get("name") or "").strip()
        if name not in per_char or name in seen:
            continue
        seen.add(name)
        d = per_char[name]
        bible.characters.append(CharacterEntry(
            name=name, group=(c.get("group") or "기타").strip() or "기타",
            description=(c.get("description") or "").strip() or " ".join(x for x in d["descriptions"] if x),
            narration_quotes=d["narration"][:MAX_NARRATION_QUOTES],
            other_quotes=[OtherQuote(**q) for q in d["other"][:MAX_OTHER_QUOTES]],
            appearance=d["appearance"][:MAX_APPEARANCE],
            remarks=(c.get("remarks") or "").strip(),
            section=char_section(name), line_count=line_counts.get(name, 0),
        ))
    for name, d in per_char.items():  # 전체 정리에서 빠진 배역도 반드시 포함
        if name not in seen:
            bible.characters.append(CharacterEntry(
                name=name, description=" ".join(x for x in d["descriptions"] if x),
                narration_quotes=d["narration"][:MAX_NARRATION_QUOTES],
                other_quotes=[OtherQuote(**q) for q in d["other"][:MAX_OTHER_QUOTES]],
                appearance=d["appearance"][:MAX_APPEARANCE], section=char_section(name),
                line_count=line_counts.get(name, 0),
            ))

    # 장소: 화별 결과를 이름으로 모으고, 전체 정리 결과(지역/구역/별칭)를 적용
    per_place: dict[str, dict] = {}
    for info in infos:
        for p in info.places:
            d = per_place.setdefault(p["name"], {"quotes": [], "region": p["region"], "area": p["area"],
                                                 "episodes": []})
            d["episodes"].append(info.title)
            for q in p["description_quotes"]:
                if q not in d["quotes"]:
                    d["quotes"].append(q)
    used = set()
    for p in merged.get("places", []):
        name = (p.get("name") or "").strip()
        if not name or name in used:
            continue
        names = [name] + [a for a in p.get("aliases", []) if a and a != name]
        quotes, episodes = [], []
        for n in names:
            if n in per_place:
                used.add(n)
                quotes += [q for q in per_place[n]["quotes"] if q not in quotes]
                episodes += per_place[n]["episodes"]
        used.add(name)
        bible.places.append(PlaceEntry(
            name=name, region=(p.get("region") or "기타").strip() or "기타", area=(p.get("area") or "").strip(),
            description_quotes=quotes[:MAX_PLACE_QUOTES], aliases=names[1:],
            section=_place_section(episodes),
        ))
    for name, d in per_place.items():
        if name not in used:
            bible.places.append(PlaceEntry(name=name, region=d["region"], area=d["area"],
                                           description_quotes=d["quotes"][:MAX_PLACE_QUOTES],
                                           section=_place_section(d["episodes"])))

    bible.episodes = [EpisodeSummary(title=i.title, summary=i.summary) for i in infos]
    known = {c.name for c in bible.characters}
    for r in merged.get("relations", []):
        if r.get("a") in known and r.get("b") in known and r.get("relation"):
            bible.relations.append(Relation(a=r["a"], b=r["b"], relation=r["relation"].strip(),
                                            episodes=[e for e in r.get("episodes", []) if e]))
    return bible


def _place_section(episodes: list[str]) -> str:
    sections = {section_of(t) for t in episodes}
    if MAIN_SECTION in sections or not sections:
        return MAIN_SECTION
    return sorted(sections)[0]


# ------------------------------------------------------------------ 실행


@dataclass
class BibleResult:
    bible: Bible
    usage: Usage
    stats: dict


def generate(
    work_title: str,
    script: Script,
    manuscript: ParsedManuscript,
    registry: dict,
    cache_dir: Path,
    on_progress: ProgressCallback | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_step: StepCallback | None = None,
) -> BibleResult:
    """on_step: 진행률·남은 시간 계산용. 단계마다 on_step(event, kind, units, seconds, used_ai) 를 부른다.
    event: "plan"(시작 전 한 번, kind="collect" units=전체 글자 수 / kind="merge" units=화 수) · "start" · "done"
    kind: "collect"(화별 수집, units=그 화 원고 글자 수) · "merge"(작품 전체 정리, units=화 수)
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    bodies = {e.title: "\n".join(p.text for p in e.paragraphs if not p.is_blank) for e in manuscript.episodes}
    counts = speaker_counts(script)
    titles = [e.title for e in script.episodes if e.title in bodies]
    if not titles:
        raise BibleError("작업본 대본의 화를 원고에서 찾지 못했습니다.")
    line_counts: Counter = Counter()
    for c in counts.values():
        line_counts.update(c)

    usage, stats = Usage(), Counter()
    total = len(titles) + 1
    step = on_step or (lambda *a: None)
    step("plan", "collect", sum(len(bodies[t]) for t in titles), 0.0, False)
    step("plan", "merge", len(titles), 0.0, False)
    infos: list[EpisodeInfo] = []
    for k, title in enumerate(titles):
        if should_stop and should_stop():
            raise BibleCancelled()
        if on_progress:
            on_progress(k, total, f"{title} 정보 수집", usage)
        units, cached, started = len(bodies[title]), stats["cached_steps"], time.monotonic()
        step("start", "collect", units, 0.0, False)
        infos.append(collect_episode(work_title, title, bodies[title], counts.get(title, Counter()),
                                     registry, cache_dir, usage, stats))
        step("done", "collect", units, time.monotonic() - started, stats["cached_steps"] == cached)

    if should_stop and should_stop():
        raise BibleCancelled()
    if on_progress:
        on_progress(len(titles), total, "작품 전체 정리", usage)
    cached, started = stats["cached_steps"], time.monotonic()
    step("start", "merge", len(titles), 0.0, False)
    merged = _cached_call(cache_dir, _system("bible_merge.md"), _merge_message(work_title, infos, line_counts),
                          MERGE_SCHEMA, usage, stats)
    step("done", "merge", len(titles), time.monotonic() - started, stats["cached_steps"] == cached)
    bible = assemble(infos, merged, line_counts)
    now = datetime.now().isoformat(timespec="seconds")
    bible.generated_at = bible.updated_at = now
    bible.source_episodes = titles
    if on_progress:
        on_progress(total, total, "완료", usage)

    stats.update({"characters": len(bible.characters), "places": len(bible.places),
                  "relations": len(bible.relations), "episodes": len(titles)})
    logger.info("인물표·장소표 생성: 화 %d개 통계=%s", len(titles), dict(stats))
    return BibleResult(bible=bible, usage=usage, stats=dict(stats))
