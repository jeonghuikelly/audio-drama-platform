"""차수 확정 (오디오드라마): 1차 → 2차 → 3차 → 4차(녹음 대본) → Master.

- 확정은 작품 단위: 그때의 모든 작업본 지금 내용을 작업본마다 'n차 확정' 버전으로 저장한다. (버전에 차수만 표시)
- 다음 차수로만 나아가고, 지금 차수는 다시 확정할 수 있다. 같은 차수가 여러 번이면 가장 최근 것이 그 차수다.
- 확정 뒤에 고친 내용은 다음 차수의 초안이다. (대본 내려받기 파일명 SCver{차수})
- 확정 체크리스트: 앱 밖 일(원작사 승인·캐스팅 …)을 확인한 결과를 버전 메모에 남긴다. 확정을 막지는 않는다.
- AI 작업 중에는 확정하지 않는다. (잠금 규칙표 ai_job.RULES 'stage_confirm')
- 인물표는 두 가지만: 초안(1차 확정 대본, 각색 전 검토용) · 최종(4차 확정 대본, 목소리 배정·녹음용). BIBLE_KINDS
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.project import Project
from app.models.script_version import SOURCE_CONFIRM, STAGE_LABELS, STAGES, ScriptVersion
from app.services import ai_job, script_store

logger = logging.getLogger(__name__)

CHECKLIST: dict[str, tuple[str, ...]] = {
    "4": ("원작사 각색 승인", "캐스팅 확정"),
    "M": ("성우 최종 승인 (합성분)", "후반 반영"),
}
_FILE_LABELS = {"M": "Master"}  # 대본 파일명 SCver{…}: 1 ~ 4, Master
# 인물표를 만드는 차수 → 화면 이름. 2·3차·Master 인물표는 만들지 않는다 (예전에 만든 것은 화면에서 숨김)
BIBLE_KINDS: dict[str, str] = {"1": "초안", "4": "최종"}
_BIBLE_BASIS = {"1": "1차 대본 기준", "4": "녹음 대본(4차) 기준"}


class StageError(Exception):
    """사용자에게 보여줄 오류."""


@dataclass
class ConfirmResult:
    stage: str
    versions: list[ScriptVersion] = field(default_factory=list)
    review_needed: int = 0  # 확정했지만 검토 필요로 남은 행 (경고용)


def label(stage: str) -> str:
    return STAGE_LABELS.get(stage, stage)


def next_stage(stage: str | None) -> str | None:
    if stage is None:
        return STAGES[0]
    i = STAGES.index(stage)
    return STAGES[i + 1] if i + 1 < len(STAGES) else None


def _confirmed(db: Session, project_id: int) -> list[ScriptVersion]:
    return list(db.scalars(select(ScriptVersion).where(
        ScriptVersion.project_id == project_id, ScriptVersion.stage != "").order_by(ScriptVersion.id)))


def current(db: Session, project_id: int) -> str | None:
    """가장 나중 차수 (확정한 적 없으면 None)."""
    stages = {v.stage for v in _confirmed(db, project_id) if v.stage in STAGES}
    return max(stages, key=STAGES.index) if stages else None


def choices(db: Session, project_id: int) -> list[str]:
    """지금 확정할 수 있는 차수: 지금 차수(다시 확정)와 다음 차수."""
    cur = current(db, project_id)
    nxt = next_stage(cur)
    return [s for s in (cur, nxt) if s is not None]


def confirmed_versions(db: Session, project_id: int, stage: str) -> dict[int, ScriptVersion]:
    """그 차수의 확정 버전: 작업본 번호 → 가장 최근에 확정한 버전.

    확정은 그때 있는 모든 작업본을 함께 저장하고, 작업본을 지우면 버전도 함께 지워지므로
    작업본마다 가장 최근 것이 곧 마지막 확정의 것이다.
    """
    out: dict[int, ScriptVersion] = {}
    for v in _confirmed(db, project_id):  # id 순서 → 나중 것이 덮어씀
        if v.stage == stage:
            out[v.work] = v
    return out


def confirmed_at(db: Session, project_id: int, stage: str) -> datetime | None:
    versions = confirmed_versions(db, project_id, stage)
    return max((v.created_at for v in versions.values()), default=None)


def confirmed_stages(db: Session, project_id: int) -> list[str]:
    """확정한 적 있는 차수 (순서대로)."""
    found = {v.stage for v in _confirmed(db, project_id)}
    return [s for s in STAGES if s in found]


def works_with_confirmed(db: Session, project_id: int) -> set[int]:
    """확정 버전이 있는 작업본 번호. (지울 때 경고)"""
    return {v.work for v in _confirmed(db, project_id)}


def confirm(db: Session, project: Project, stage: str, checked: list[str] | None = None) -> ConfirmResult:
    """작품의 모든 작업본 지금 내용을 'n차 확정' 버전으로 저장한다."""
    if project.is_audiobook:
        raise StageError("차수 확정은 오디오드라마에만 있습니다.")
    if stage not in STAGES:
        raise StageError("차수가 올바르지 않습니다.")
    allowed = choices(db, project.id)
    if stage not in allowed:
        names = " 또는 ".join(label(s) for s in allowed)
        raise StageError(f"{label(stage)}는 지금 확정할 수 없습니다. 다음 차수로만 나아갈 수 있습니다. (지금 가능: {names})")
    works = script_store.list_works(project.id)
    if not works:
        raise StageError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    if reason := ai_job.blocking(db, project.id, "stage_confirm"):
        raise StageError(reason)
    note = f"{label(stage)} 확정" + _checklist_note(stage, checked or [])
    result = ConfirmResult(stage)
    for work in works:
        version = script_store.create_version(db, project.id, SOURCE_CONFIRM, note, work=work, stage=stage)
        if version is not None:
            result.versions.append(version)
            result.review_needed += version.review_needed
    logger.info("차수 확정: project=%s %s 작업본 %s (검토 필요 %s행) %s", project.id, label(stage),
                [v.work for v in result.versions], result.review_needed, note)
    return result


def _checklist_note(stage: str, checked: list[str]) -> str:
    items = CHECKLIST.get(stage, ())
    if not items:
        return ""
    marks = [("✓" if item in checked else "✗") + item for item in items]
    return " · 체크리스트 " + " ".join(marks)


def bible_kind(stage: str) -> str:
    """인물표 이름: 초안 / 최종."""
    return BIBLE_KINDS.get(stage, label(stage))


def bible_basis(stage: str) -> str:
    return _BIBLE_BASIS.get(stage, f"{label(stage)} 대본 기준")


def default_bible_stage(db: Session, project_id: int) -> str:
    """인물표 생성 기본 선택: 4차를 확정했으면 최종, 아니면 초안."""
    return "4" if confirmed_versions(db, project_id, "4") else "1"


def file_label(db: Session, project_id: int, work: int) -> str:
    """대본 XLSX 파일명의 차수 (SCver{…}).

    확정한 적 없으면 1. 지금 내용이 지금 차수의 확정 버전과 같으면 그 차수, 다르면(고쳤거나 확정 뒤 만든 작업본) 다음 차수 초안.
    """
    cur = current(db, project_id)
    if cur is None:
        return "1"
    version = confirmed_versions(db, project_id, cur).get(work)
    stage = cur if version is not None and script_store.is_saved_as(project_id, version, work) else (next_stage(cur) or cur)
    return _FILE_LABELS.get(stage, stage)


def view(db: Session, project_id: int) -> dict:
    """작품 상세 화면의 차수 칸."""
    cur = current(db, project_id)
    return {
        "current": cur,
        "current_label": label(cur) if cur else "",
        "current_at": confirmed_at(db, project_id, cur) if cur else None,
        "history": [{"stage": s, "label": label(s), "at": confirmed_at(db, project_id, s)}
                    for s in confirmed_stages(db, project_id)],
        "choices": [{"stage": s, "label": label(s), "again": s == cur, "checklist": CHECKLIST.get(s, ())}
                    for s in choices(db, project_id)],
        "confirmed_works": sorted(works_with_confirmed(db, project_id)),
    }
