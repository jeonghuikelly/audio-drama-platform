"""작업본 대본 저장소.

작품마다 "작업본" 대본을 여러 개(작업본 1, 2 …) JSON 파일로 관리한다.
AI 대본 변환을 '새 작업본으로' 하면 번호가 하나 늘고, 기존 작업본은 그대로 남는다.
  data/uploads/{작품ID}/script/working.json        ← 작업본 1 (예전부터 쓰던 위치)
  data/uploads/{작품ID}/script/versions/v{n}.json  ← 작업본 1 의 버전 (DB의 script_versions 에 목록 기록)
  data/uploads/{작품ID}/script-2/ …                ← 작업본 2 (같은 구조)

작업본을 바꾸는 경로: AI 변환 반영(화 단위 병합), 웹 편집 저장(화 단위), XLSX 재업로드(전체), 되돌리기(전체)
"""
import json
import logging
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models.script import SPEAKER_TYPES, Episode, Script, ScriptLine
from app.models.script_version import SOURCE_AI, SOURCE_BACKUP, SOURCE_RESTORE, ScriptVersion
from app.services import file_service

logger = logging.getLogger(__name__)


@dataclass
class WorkingScript:
    script: Script
    edited_episodes: set[str] = field(default_factory=set)  # 사람이 수정한 화 제목
    characters: dict = field(default_factory=dict)  # 배역 목록 (AI가 정리한 설명 포함)
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "script": self.script.to_dict(),
            "edited_episodes": sorted(self.edited_episodes),
            "characters": self.characters,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "WorkingScript":
        return cls(
            script=Script.from_dict(d["script"]),
            edited_episodes=set(d.get("edited_episodes", [])),
            characters=d.get("characters", {}),
            updated_at=d.get("updated_at", ""),
        )


# ---------------------------------------------------------------- 검토 표시


def needs_review(line: ScriptLine) -> bool:
    """노란색(화자 미상/추정) 또는 빨간 글씨(판별 모호/장소 불명확) 행."""
    return line.needs_yellow or line.text_uncertain or line.scene_uncertain


def review_count(lines: list[ScriptLine]) -> int:
    return sum(1 for line in lines if needs_review(line))


def summary(ws: WorkingScript) -> dict:
    lines = [l for e in ws.script.episodes for l in e.lines]
    speakers = [l for l in lines if l.type in SPEAKER_TYPES]
    return {
        "episodes": len(ws.script.episodes),
        "lines": len(lines),
        "review_needed": review_count(lines),
        "speaker_lines": len(speakers),
        "characters": len({l.character for l in speakers if l.character}),
        "edited_episodes": len(ws.edited_episodes),
        "updated_at": ws.updated_at,
    }


def episode_list(ws: WorkingScript) -> list[dict]:
    return [
        {"index": i, "title": e.title, "lines": len(e.lines), "review": review_count(e.lines),
         "edited": e.title in ws.edited_episodes}
        for i, e in enumerate(ws.script.episodes)
    ]


def review_reasons(line: ScriptLine) -> list[str]:
    reasons = []
    if line.type in SPEAKER_TYPES and not line.character:
        reasons.append("화자 미상")
    elif line.speaker_uncertain:
        reasons.append("화자 추정")
    if line.scene_uncertain:
        reasons.append("장소 불명확")
    if line.text_uncertain:
        reasons.append("판별 모호")
    return reasons


def review_items(ws: WorkingScript, limit: int = 500) -> list[dict]:
    """작품 전체의 검토 필요 행 목록 (화를 넘나드는 검토용)."""
    items = []
    for ei, ep in enumerate(ws.script.episodes):
        for li, line in enumerate(ep.lines):
            if not needs_review(line):
                continue
            items.append({
                "episode_index": ei, "episode": ep.title, "line": li + 1,
                "character": line.display_character(), "text": line.display_text()[:80].replace("\n", " "),
                "reasons": review_reasons(line), "note": line.note[:80],
            })
            if len(items) >= limit:
                return items
    return items


def character_stats(ws: WorkingScript) -> list[dict]:
    """배역별 대사 수, 등장 화, 확인 필요 수, 비슷한 이름."""
    stats: dict[str, dict] = {}
    for ep in ws.script.episodes:
        for line in ep.lines:
            if line.type not in SPEAKER_TYPES or not line.character:
                continue
            s = stats.setdefault(line.character, {"name": line.character, "lines": 0, "uncertain": 0, "episodes": []})
            s["lines"] += 1
            s["uncertain"] += int(line.speaker_uncertain)
            if ep.title not in s["episodes"]:
                s["episodes"].append(ep.title)
    names = list(stats)
    for s in stats.values():
        s["similar"] = [n for n in names if n != s["name"] and _similar(s["name"], n)]
        s["description"] = (ws.characters.get(s["name"]) or {}).get("description", "")
    return sorted(stats.values(), key=lambda s: -s["lines"])


def _similar(a: str, b: str) -> bool:
    """같은 사람일 수 있는 배역명: 한쪽이 다른 쪽을 포함, "김 씨"↔"김상식" 처럼 같은 성 + 호칭, 이름 부분 같음."""
    a2, b2 = a.replace(" ", ""), b.replace(" ", "")
    if len(a2) >= 2 and len(b2) >= 2 and (a2 in b2 or b2 in a2):
        return True
    titles = ("씨", "님", "군", "양")
    for x, y in ((a2, b2), (b2, a2)):
        if len(x) == 2 and x[1] in titles and len(y) == 3 and y[0] == x[0]:
            return True
    return len(a2) == 3 and len(b2) == 3 and a2[1:] == b2[1:]


# ---------------------------------------------------------------- 파일 입출력
# 작업본 번호(work)별 폴더: 작업본 1 은 예전부터 쓰던 script/, 2 부터는 script-2/, script-3/ …


def script_dir(project_id: int, work: int = 1) -> Path:
    name = "script" if work == 1 else f"script-{work}"
    return file_service.project_upload_dir(project_id) / name


def _working_path(project_id: int, work: int = 1) -> Path:
    return script_dir(project_id, work) / "working.json"


def list_works(project_id: int) -> list[int]:
    """작업본 번호 목록. (작업본 파일이 있는 것만, 작은 번호부터)"""
    base = file_service.project_upload_dir(project_id)
    works = [1] if (base / "script" / "working.json").exists() else []
    for path in base.glob("script-*/working.json"):
        number = path.parent.name.removeprefix("script-")
        if number.isdigit() and int(number) > 1:
            works.append(int(number))
    return sorted(works)


def next_work(project_id: int) -> int:
    """새 작업본 번호. (폴더가 이미 있는 번호는 건너뜀 — 남아 있던 파일이 섞이지 않게)"""
    work = 1
    while script_dir(project_id, work).exists():
        work += 1
    return work


def detach_work(project_id: int, work: int) -> Path | None:
    """작업본 폴더를 삭제 대기 이름으로 옮긴다. (작업본 목록에서 바로 빠짐) 폴더가 없으면 None.

    파일이 다른 프로그램에서 열려 있으면 (Windows) OSError 가 나고, 이때는 아무것도 바뀌지 않는다.
    """
    source = script_dir(project_id, work)
    if not source.exists():
        return None
    target = source.with_name(f"{file_service.DELETING_PREFIX}{source.name}-{uuid.uuid4().hex[:8]}")
    source.rename(target)
    return target


def restore_work(project_id: int, work: int, moved: Path | None) -> None:
    """DB 정리가 실패했을 때 옮겨 둔 작업본 폴더를 되돌린다."""
    if moved is not None:
        moved.rename(script_dir(project_id, work))


def delete_version_rows(db: Session, project_id: int, work: int) -> None:
    """작업본의 버전 목록(DB)을 지운다. (commit 은 부르는 쪽에서)"""
    db.execute(delete(ScriptVersion).where(ScriptVersion.project_id == project_id, ScriptVersion.work == work))


def load_working(project_id: int, work: int = 1) -> WorkingScript | None:
    path = _working_path(project_id, work)
    if not path.exists():
        return None
    return WorkingScript.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save_working(project_id: int, ws: WorkingScript, work: int = 1) -> None:
    ws.updated_at = datetime.now().isoformat(timespec="seconds")
    path = _working_path(project_id, work)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ws.to_dict(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # 쓰는 도중 오류가 나도 기존 파일이 깨지지 않도록


# ---------------------------------------------------------------- 버전 (작업본마다 v1, v2 …)


def create_version(db: Session, project_id: int, source: str, note: str = "", work: int = 1) -> ScriptVersion | None:
    """현재 작업본을 새 버전으로 보관."""
    ws = load_working(project_id, work)
    if ws is None:
        return None
    number = (db.scalar(select(func.max(ScriptVersion.version)).where(
        ScriptVersion.project_id == project_id, ScriptVersion.work == work)) or 0) + 1
    filename = f"v{number}.json"
    vdir = script_dir(project_id, work) / "versions"
    vdir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_working_path(project_id, work), vdir / filename)
    s = summary(ws)
    version = ScriptVersion(
        project_id=project_id, work=work, version=number, source=source, note=note[:500], filename=filename,
        episodes=s["episodes"], lines=s["lines"], review_needed=s["review_needed"],
    )
    db.add(version)
    db.commit()
    db.refresh(version)
    logger.info("작업본 버전 저장: project=%s 작업본 %d v%d (%s) %s", project_id, work, number, source, note)
    return version


def list_versions(db: Session, project_id: int, limit: int = 20, work: int = 1) -> list[ScriptVersion]:
    return list(db.scalars(
        select(ScriptVersion).where(ScriptVersion.project_id == project_id, ScriptVersion.work == work)
        .order_by(ScriptVersion.version.desc()).limit(limit)
    ))


def restore_version(db: Session, project_id: int, version_id: int, work: int = 1) -> ScriptVersion:
    version = db.get(ScriptVersion, version_id)
    if version is None or version.project_id != project_id or version.work != work:
        raise ValueError("버전을 찾을 수 없습니다.")
    path = script_dir(project_id, work) / "versions" / version.filename
    if not path.exists():
        raise ValueError("버전 파일이 없습니다.")
    create_version(db, project_id, SOURCE_BACKUP, f"v{version.version} 되돌리기 직전 자동 백업", work=work)
    restored = WorkingScript.from_dict(json.loads(path.read_text(encoding="utf-8")))
    save_working(project_id, restored, work)
    return create_version(db, project_id, SOURCE_RESTORE, f"v{version.version} 으로 되돌림", work=work)


def _content(path: Path) -> dict | None:
    """비교용 작업본 내용 (저장 시각은 뺌)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    data.pop("updated_at", None)
    return data


def is_saved_as(project_id: int, version: ScriptVersion, work: int = 1) -> bool:
    """지금 작업본 내용이 그 버전과 같은지. (다르면 그 버전 저장 이후 고친 내용이 있음)"""
    current = _content(_working_path(project_id, work))
    return current is not None and current == _content(script_dir(project_id, work) / "versions" / version.filename)


def work_cards(db: Session, project_id: int, version_limit: int = 5) -> list[dict]:
    """작품 상세 화면의 작업본 칸: 작업본마다 요약, 지금 내용이 어느 버전인지, 최근 버전."""
    cards = []
    for work in list_works(project_id):
        ws = load_working(project_id, work)
        if ws is None:
            continue
        versions = list_versions(db, project_id, limit=version_limit, work=work)
        latest = versions[0] if versions else None
        cards.append({
            "work": work,
            "summary": summary(ws),
            "edited_titles": sorted(ws.edited_episodes),
            "versions": versions,
            "latest": latest,  # 마지막 버전
            "modified": latest is None or not is_saved_as(project_id, latest, work),  # 그 뒤에 고쳤는지
        })
    return cards


@dataclass
class CombinedScript:
    """작품 전체 대본: 모든 작업본의 화를 모은 것 (인물표·장소표·줄거리/관계도 생성용)."""
    script: Script
    characters: dict  # 배역 목록 (작업본들의 배역 설명을 합침, 최근에 고친 작업본이 우선)
    sources: dict[str, int]  # 화 제목 → 그 화를 가져온 작업본 번호
    updated_at: str = ""  # 작업본 중 가장 최근 변경 시각


def combined_script(project_id: int, title: str = "", order: list[str] | None = None) -> CombinedScript | None:
    """모든 작업본의 화를 모아 작품 전체 대본을 만든다. 작업본이 없으면 None.

    - 같은 화가 여러 작업본에 있으면 가장 최근에 고친(마지막 변경 시각이 늦은) 작업본의 것을 쓴다. 같으면 번호가 큰 작업본.
    - 화 순서는 order(원고의 화 순서)를 따르고, 원고에 없는 화는 뒤에 붙인다.
    """
    loaded = [(w, ws) for w in list_works(project_id) if (ws := load_working(project_id, w)) is not None]
    if not loaded:
        return None
    loaded.sort(key=lambda item: (item[1].updated_at, item[0]))  # 오래된 것부터 → 나중 것이 덮어씀
    episodes: dict[str, Episode] = {}
    sources: dict[str, int] = {}
    characters: dict = {}
    for work, ws in loaded:
        for ep in ws.script.episodes:
            episodes[ep.title] = ep
            sources[ep.title] = work
        characters.update(ws.characters)
    rank = {t: i for i, t in enumerate(order or [])}
    first_seen = {t: i for i, t in enumerate(episodes)}
    titles = sorted(episodes, key=lambda t: (rank.get(t, len(rank)), first_seen[t]))
    return CombinedScript(
        script=Script(title=title, episodes=[episodes[t] for t in titles]),
        characters=characters,
        sources={t: sources[t] for t in titles},
        updated_at=loaded[-1][1].updated_at,
    )


# ---------------------------------------------------------------- 작업본 변경


def edited_overlap(project_id: int, titles: list[str], work: int = 1) -> list[str]:
    """titles 중 사람이 수정한 화 (AI 재변환 시 덮어쓰기 경고용)."""
    ws = load_working(project_id, work)
    if ws is None:
        return []
    return [t for t in titles if t in ws.edited_episodes]


def merge_ai_result(
    db: Session,
    project_id: int,
    ai_script: Script,
    order_titles: list[str],
    characters: dict,
    note: str,
    work: int = 1,
) -> ScriptVersion | None:
    """AI 변환 결과를 화 단위로 작업본에 합친다. (같은 제목의 화는 교체, 작업본이 없으면 새로 만듦)"""
    if not ai_script.episodes:
        return None
    ws = load_working(project_id, work)
    if ws is not None and any(e.title in ws.edited_episodes for e in ai_script.episodes):
        create_version(db, project_id, SOURCE_BACKUP, "수정한 화를 AI 결과로 덮어쓰기 직전 자동 백업", work=work)
    if ws is None:
        ws = WorkingScript(script=Script(title=ai_script.title))

    by_title = {e.title: e for e in ws.script.episodes}
    for e in ai_script.episodes:
        by_title[e.title] = Episode(e.title, list(e.lines))
        ws.edited_episodes.discard(e.title)
    order = {t: i for i, t in enumerate(order_titles)}
    ws.script.episodes = sorted(by_title.values(), key=lambda e: order.get(e.title, len(order)))
    for name, info in characters.items():
        ws.characters[name] = info
    save_working(project_id, ws, work)
    return create_version(db, project_id, SOURCE_AI, note, work=work)


def replace_episode(project_id: int, index: int, lines: list[ScriptLine], work: int = 1) -> WorkingScript:
    """웹 편집 저장: 한 화의 행 전체를 교체."""
    ws = load_working(project_id, work)
    if ws is None:
        raise ValueError("작업본이 없습니다.")
    if not 0 <= index < len(ws.script.episodes):
        raise ValueError("화를 찾을 수 없습니다.")
    episode = ws.script.episodes[index]
    episode.lines = lines
    ws.edited_episodes.add(episode.title)
    save_working(project_id, ws, work)
    logger.info("웹 편집 저장: project=%s 작업본 %d 화=%r 행=%d", project_id, work, episode.title, len(lines))
    return ws


def rename_character(project_id: int, old: str, new: str, work: int = 1) -> int:
    """배역명 일괄 변경. 바뀐 행 수를 돌려준다."""
    old, new = old.strip().rstrip("?"), new.strip().rstrip("?")
    if not old or not new:
        raise ValueError("바꿀 배역명과 새 배역명을 모두 입력해 주세요.")
    ws = load_working(project_id, work)
    if ws is None:
        raise ValueError("작업본이 없습니다.")
    count = 0
    for e in ws.script.episodes:
        changed = False
        for line in e.lines:
            if line.character == old:
                line.character = new
                count += 1
                changed = True
        if changed:
            ws.edited_episodes.add(e.title)
    if old in ws.characters:
        ws.characters.setdefault(new, ws.characters.pop(old))
    if count:
        save_working(project_id, ws, work)
    logger.info("배역 일괄 변경: project=%s 작업본 %d %r → %r (%d행)", project_id, work, old, new, count)
    return count


def replace_all(db: Session, project_id: int, script: Script, source: str, note: str,
                work: int = 1) -> ScriptVersion | None:
    """XLSX 업로드 반영: 작업본 전체 교체 (직전 상태는 자동 백업)."""
    ws = load_working(project_id, work)
    if ws is not None:
        create_version(db, project_id, SOURCE_BACKUP, "XLSX 업로드 반영 직전 자동 백업", work=work)
        characters, edited = ws.characters, set(ws.edited_episodes)
    else:
        characters, edited = {}, set()
    edited |= {e.title for e in script.episodes}
    save_working(project_id, WorkingScript(script=script, edited_episodes=edited, characters=characters), work)
    return create_version(db, project_id, source, note, work=work)
