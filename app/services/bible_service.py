"""인물표·장소표·줄거리 자료 저장(차수별) + 생성 작업 관리 (백그라운드 실행, 진행률, 중단)."""
import json
import logging
import shutil
from datetime import datetime
from io import BytesIO
from pathlib import Path

from sqlalchemy.orm import Session

from app import config
from app.models.bible import Bible
from app.models.bible_job import BibleJob
from app.models.conversion import (
    JOB_CANCELLED,
    JOB_COMPLETED,
    JOB_QUEUED,
)
from app.models.project import Project
from app.models.script_version import STAGES
from app.services import (
    ai_job,
    bible_generator,
    bible_xlsx,
    project_files,
    job_numbering,
    llm,
    script_service,
    script_store,
    stage_service,
)
from app.services.ai_converter import Usage

logger = logging.getLogger(__name__)


class BibleStartError(Exception):
    """생성을 시작할 수 없는 이유 (사용자에게 표시)."""


# ------------------------------------------------------------------ 저장 (차수별)
# 인물표는 차수를 확정한 뒤 그 확정 버전 기준으로 만들고, 차수마다 따로 둔다. (bible/stage-{차수}/bible.json)
# 다시 생성·되돌리기 전에는 지금 것을 backups/ 에 남긴다.

BACKUP_KEEP = 20  # 차수마다 남길 백업 수


def load_bible(project_id: int, stage: str) -> Bible | None:
    path = project_files.bible_file(project_id, stage)
    if not path.exists():
        return None
    return Bible.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save_bible(project_id: int, bible: Bible, stage: str) -> None:
    path = project_files.bible_file(project_id, stage)
    path.parent.mkdir(parents=True, exist_ok=True)
    bible.updated_at = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bible.to_dict(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def stages_with_bible(project_id: int) -> list[str]:
    """인물표(초안·최종)가 있는 차수 (순서대로). 예전에 만든 2·3차·Master 인물표는 숨긴다 (파일은 그대로)."""
    return [s for s in stage_service.BIBLE_KINDS if project_files.bible_file(project_id, s).exists()]


def reference(project_id: int) -> tuple[str, Bible] | None:
    """대본 작업 때 참고할 인물표: 최종이 있으면 최종, 없으면 초안. 반환: (차수, 인물표)"""
    for stage in ("4", "1"):
        bible = load_bible(project_id, stage)
        if bible is not None:
            return stage, bible
    return None


def backup(project_id: int, stage: str, reason: str) -> Path | None:
    """지금 인물표를 backups/{시각}-{이유}.json 으로 남긴다. 없으면 None."""
    path = project_files.bible_file(project_id, stage)
    if not path.exists():
        return None
    bdir = project_files.bible_backups(project_id, stage)
    bdir.mkdir(parents=True, exist_ok=True)
    target = bdir / f"{datetime.now():%Y%m%d-%H%M%S-%f}-{reason}.json"
    shutil.copyfile(path, target)
    for old in sorted(bdir.glob("*.json"))[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    return target


_BACKUP_REASONS = {"regenerate": "다시 생성 전", "restore": "되돌리기 전"}


def list_backups(project_id: int, stage: str) -> list[dict]:
    """백업 목록 (최근 것부터): [{name, at, reason}]"""
    bdir = project_files.bible_backups(project_id, stage)
    out = []
    for path in sorted(bdir.glob("*.json"), reverse=True) if bdir.exists() else []:
        day, clock, _, reason = (path.stem.split("-", 3) + ["", "", "", ""])[:4]
        at = f"{day[4:6]}-{day[6:8]} {clock[:2]}:{clock[2:4]}" if len(day) == 8 and len(clock) >= 4 else ""
        out.append({"name": path.name, "at": at, "reason": _BACKUP_REASONS.get(reason, reason)})
    return out


def restore_backup(db: Session, project_id: int, stage: str, name: str) -> None:
    """백업한 인물표로 되돌린다. (지금 것도 먼저 백업)"""
    if reason := ai_job.blocking(db, project_id, "bible_save"):
        raise BibleStartError(reason)
    source = project_files.bible_backups(project_id, stage) / name
    if "/" in name or "\\" in name or not name.endswith(".json") or not source.exists():
        raise BibleStartError("백업을 찾을 수 없습니다.")
    bible = Bible.from_dict(json.loads(source.read_text(encoding="utf-8")))
    backup(project_id, stage, "restore")
    save_bible(project_id, bible, stage)
    logger.info("인물표 되돌리기: project=%s %s ← %s", project_id, stage_service.label(stage), name)


def migrate_legacy() -> None:
    """차수 구분 전의 인물표(bible/bible.json)를 1차 인물표로 옮긴다. (서버 시작 시, 옮길 것이 있을 때만)

    작업 중 대본으로 만든 것이므로 '차수 확정 전에 만든 인물표'로 표시한다. 예전 버전이 남긴 bible/backups/ 는 지운다.
    """
    if not config.UPLOAD_DIR.exists():
        return
    for folder in config.UPLOAD_DIR.iterdir():
        if not folder.name.isdigit():
            continue
        project_id = int(folder.name)
        old_backups = project_files.bible_old_backups(project_id)
        if old_backups.exists():
            shutil.rmtree(old_backups, ignore_errors=True)
        legacy = project_files.bible_legacy_file(project_id)
        if not legacy.exists():
            continue
        target = project_files.bible_file(project_id, STAGES[0])
        if target.exists():
            logger.warning("예전 인물표를 옮기지 않음 (1차 인물표가 이미 있음): %s", legacy)
            continue
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.exception("예전 인물표를 읽지 못해 옮기지 않음: %s", legacy)
            continue
        data["pre_stage"] = True
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        legacy.unlink()
        logger.info("예전 인물표를 1차 인물표로 옮김: project=%s", project_id)


def bible_summary(bible: Bible | None) -> dict | None:
    if bible is None:
        return None
    return {
        "characters": len(bible.characters),
        "groups": len({c.group for c in bible.characters}),
        "places": len(bible.places),
        "relations": len(bible.relations),
        "episodes": len(bible.source_episodes),
        "updated_at": bible.updated_at,
        "generated_at": bible.generated_at,
        "pre_stage": bible.pre_stage,
    }


# ------------------------------------------------------------------ 생성 작업


WORK_ALL = 0  # BibleJob.work: 작품 전체 대본 기준 (예전 기록은 고른 작업본 번호)


def stage_script(db: Session, project: Project, stage: str,
                 order: list[str] | None = None) -> script_store.CombinedScript | None:
    """인물표의 기준 대본: 그 차수 확정 버전들의 화를 원고 순서로 모은 작품 전체 대본. 확정이 없으면 None.

    order: 원고의 화 순서 (없으면 원고를 분석해 구함)
    """
    versions = stage_service.confirmed_versions(db, project.id, stage)
    if not versions:
        return None
    if order is None:
        try:
            order = [e.title for e in script_service.analyze(project).episodes]
        except Exception:
            order = []
    return script_store.combined_script(project.id, project.title, order, versions=versions)


def source_summary(combined: script_store.CombinedScript | None) -> dict | None:
    """화면 표시용: 대상 화 수, 작업본별로 가져온 화, 가장 최근 변경 시각."""
    if combined is None:
        return None
    by_work: dict[int, list[str]] = {}
    for title, work in combined.sources.items():
        by_work.setdefault(work, []).append(title)
    return {"episodes": len(combined.sources), "by_work": dict(sorted(by_work.items())),
            "updated_at": combined.updated_at}


def is_outdated(db: Session, project_id: int, stage: str, bible: Bible | None) -> bool:
    """인물표를 만든 뒤 그 차수를 다시 확정했는지. (차수 확정 전에 만든 인물표는 1차 확정이 있으면 바뀐 것으로 봄)"""
    at = stage_service.confirmed_at(db, project_id, stage)
    if bible is None or at is None:
        return False
    return bible.based_on != at.isoformat()


def start_generation(db: Session, project: Project, stage: str, confirm_overwrite: bool = False) -> BibleJob:
    """n차 인물표·장소표·줄거리/관계도 생성 시작. 기준: n차 확정 버전들을 모은 작품 전체 대본."""
    problem = llm.problem()
    if problem:
        raise BibleStartError(problem)
    if stage not in stage_service.BIBLE_KINDS:
        raise BibleStartError("인물표는 초안(1차 확정 뒤)과 최종(4차 확정 뒤)만 만듭니다.")
    if not script_store.list_works(project.id):
        raise BibleStartError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    name, kind = stage_service.label(stage), stage_service.bible_kind(stage)
    if not stage_service.confirmed_versions(db, project.id, stage):
        raise BibleStartError(f"인물표 {kind}은 {name} 확정 대본으로 만듭니다. 먼저 대본 칸에서 [{name} 확정]을 해 주세요.")
    script_service.analyze(project)  # 원고가 없으면 ManuscriptParseError
    if reason := ai_job.blocking(db, project.id, "bible_start"):
        raise BibleStartError(reason)
    if load_bible(project.id, stage) is not None and not confirm_overwrite:
        raise BibleStartError(f"이미 만든 인물표 {kind}이 있습니다. 다시 만들려면"
                              " '다시 생성 (지금 내용은 백업 후 새 결과로 바뀜)'에 체크해 주세요.")

    job = BibleJob(project_id=project.id, seq=job_numbering.next_seq(db, BibleJob, project.id), work=WORK_ALL,
                   stage=stage, status=JOB_QUEUED, model=llm.job_model_label(), effort=config.ai_effort()[:10])
    db.add(job)
    db.commit()
    db.refresh(job)
    logger.info("인물표·장소표 생성 시작: project=%s 생성 #%s (job=%s) %s 확정 대본 기준", project.id, job.seq, job.id, name)
    ai_job.launch(KIND, job.id)
    return job


def _run(db: Session, job: BibleJob, ctx: ai_job.Context) -> None:
    """인물표 생성 할 일 (ai_job.run 이 백그라운드에서 부름): 화별 수집 → 작품 전체 정리 → 인물표 저장.

    중단·실패하면 bible.json 을 건드리지 않는다.
    """
    project = db.get(Project, job.project_id)
    stage = job.stage or STAGES[0]
    confirmed = stage_service.confirmed_at(db, project.id, stage)
    based_on = confirmed.isoformat() if confirmed else ""
    combined = stage_script(db, project, stage)
    if combined is None:
        raise bible_generator.BibleError(f"{stage_service.label(stage)} 확정 대본이 없습니다. 먼저 차수를 확정해 주세요.")
    manuscript = script_service.analyze(project)
    logger.info("인물표 기준 대본: project=%s %s 확정 화 %d개 (작업본별 %s)", project.id, stage_service.label(stage),
                len(combined.sources),
                {w: len(t) for w, t in source_summary(combined)["by_work"].items()})

    def on_progress(done: int, total: int, label: str, usage: Usage) -> None:
        job.done_steps, job.total_steps, job.current_label = done, total, label[:200]
        ctx.store_usage(usage)
        db.commit()

    def on_step(event: str, kind: str, units: int, seconds: float, used_ai: bool) -> None:
        if event == "plan":
            if kind == "collect":
                job.collect_total = units
            else:
                job.merge_units = units
        elif event == "start":
            job.step_kind, job.step_units, job.step_started_at = kind, units, datetime.now()
        else:  # done
            if kind == "collect":
                job.collect_done = min(job.collect_done + units, job.collect_total)
            if used_ai:  # 캐시로 건너뛴 단계는 시간 계산에서 뺌
                if kind == "collect":
                    job.ai_collect_units += units
                    job.ai_collect_seconds = round(job.ai_collect_seconds + seconds, 2)
                else:
                    job.ai_merge_units += units
                    job.ai_merge_seconds = round(job.ai_merge_seconds + seconds, 2)
            job.step_kind, job.step_units, job.step_started_at = "", 0, None
        db.commit()

    try:
        result = bible_generator.generate(
            project.title, combined.script, manuscript, combined.characters,
            cache_dir=project_files.bible_cache(project.id), on_progress=on_progress, should_stop=ctx.should_stop,
            on_step=on_step,
        )
    except bible_generator.BibleCancelled:
        ctx.finish(JOB_CANCELLED, "중단됨 — 다시 생성하면 끝난 화는 건너뛰고 이어서 진행합니다.")
        logger.info("인물표·장소표 생성 중단: project=%s job=%s", project.id, job.id)
        return

    backup(project.id, stage, "regenerate")  # 다시 생성이면 지금 것을 남김 (사람이 고친 내용 보호)
    result.bible.based_on = based_on
    save_bible(project.id, result.bible, stage)
    ctx.finish(JOB_COMPLETED, "완료", result.usage, result.stats)
    logger.info("인물표·장소표 생성 완료: project=%s 생성 #%s (job=%s) 비용≈$%.3f",
                project.id, job.seq, job.id, job.cost_usd)


# 남은 시간 기본값 (지난 기록이 없을 때) — 최근 기록: 화별 수집 3~25초, 4화 정리 약 37초 (Sonnet 5.5)
DEFAULT_COLLECT_SECONDS_PER_CHAR = 0.0025  # 화별 수집: 원고 1,000자당 약 2.5초
DEFAULT_MERGE_SECONDS_PER_EPISODE = 10.0  # 작품 전체 정리: 화 1개당 약 10초
MERGE_MIN_SECONDS = 15.0

KIND = ai_job.Kind(
    noun="생성", model=BibleJob, thread="bible", error=BibleStartError, run=_run,
    known_errors=(bible_generator.BibleError,),
    failure_message="생성 중 오류가 발생했습니다. (logs/app.log 참고)",
    interrupted_message="서버가 재시작되어 생성이 중단되었습니다. 다시 생성하면 끝난 화는 건너뜁니다.",
    cancel_wait="현재 단계가 끝나면 멈춥니다",
    no_cancel_message="중단할 생성 작업이 없습니다.",
    counter=("done_steps", "total_steps", "단계"),
    phases=(
        ai_job.Phase("collect", planned="collect_total", done="collect_done", ai_units="ai_collect_units",
                     ai_seconds="ai_collect_seconds", default_rate=DEFAULT_COLLECT_SECONDS_PER_CHAR, min_sample=2000),
        ai_job.Phase("merge", planned="merge_units", done=None, ai_units="ai_merge_units",
                     ai_seconds="ai_merge_seconds", default_rate=DEFAULT_MERGE_SECONDS_PER_EPISODE, min_sample=1,
                     min_seconds=MERGE_MIN_SECONDS),
    ),
    step=("step_kind", "step_units", "step_started_at"),
    first_unit="첫 화가",
)


def build_xlsx(project: Project, stage: str) -> tuple[BytesIO, str]:
    bible = load_bible(project.id, stage)
    if bible is None:
        raise FileNotFoundError("인물표·장소표가 없습니다. 먼저 생성해 주세요.")
    import re
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", project.title).strip() or f"작품{project.id}"
    return bible_xlsx.write_bible(bible), f"{title} {stage_service.label(stage)} 인물표&장소표_{datetime.now():%y%m%d}.xlsx"
