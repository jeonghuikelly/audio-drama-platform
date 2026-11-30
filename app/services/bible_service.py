"""인물표·장소표·줄거리 자료 저장 + 생성 작업 관리 (백그라운드 실행, 진행률, 중단)."""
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
from app.services import (
    ai_job,
    bible_generator,
    bible_xlsx,
    conversion_service,
    file_service,
    job_numbering,
    llm,
    script_service,
    script_store,
)
from app.services.ai_converter import Usage

logger = logging.getLogger(__name__)


class BibleStartError(Exception):
    """생성을 시작할 수 없는 이유 (사용자에게 표시)."""


# ------------------------------------------------------------------ 저장


def bible_dir(project_id: int) -> Path:
    return file_service.project_upload_dir(project_id) / "bible"


def _bible_path(project_id: int) -> Path:
    return bible_dir(project_id) / "bible.json"


def load_bible(project_id: int) -> Bible | None:
    path = _bible_path(project_id)
    if not path.exists():
        return None
    return Bible.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save_bible(project_id: int, bible: Bible) -> None:
    path = _bible_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    bible.updated_at = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bible.to_dict(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def remove_backups(project_id: int) -> None:
    """다시 생성이 끝나면 백업은 두지 않는다 (예전 버전에서 남은 bible/backups/ 도 정리)."""
    bdir = bible_dir(project_id) / "backups"
    if bdir.exists():
        shutil.rmtree(bdir)
        logger.info("인물표 예전 백업 삭제: project=%s", project_id)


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
    }


# ------------------------------------------------------------------ 생성 작업


WORK_ALL = 0  # BibleJob.work: 작품 전체 대본 기준 (예전 기록은 고른 작업본 번호)


def project_script(project: Project) -> script_store.CombinedScript | None:
    """인물표·장소표·줄거리/관계도의 기준 대본: 지금까지 작업한 모든 작업본의 화를 원고 순서로 모은 것."""
    try:
        order = [e.title for e in script_service.analyze(project).episodes]
    except Exception:
        order = []
    return script_store.combined_script(project.id, project.title, order)


def source_summary(combined: script_store.CombinedScript | None) -> dict | None:
    """화면 표시용: 대상 화 수, 작업본별로 가져온 화, 가장 최근 변경 시각."""
    if combined is None:
        return None
    by_work: dict[int, list[str]] = {}
    for title, work in combined.sources.items():
        by_work.setdefault(work, []).append(title)
    return {"episodes": len(combined.sources), "by_work": dict(sorted(by_work.items())),
            "updated_at": combined.updated_at}


def is_outdated(bible: Bible | None, combined: script_store.CombinedScript | None) -> bool:
    """인물표를 만든 뒤 대본(작업본)이 바뀌었는지."""
    return bool(bible and combined and bible.generated_at and combined.updated_at > bible.generated_at)


def start_generation(db: Session, project: Project, confirm_overwrite: bool = False) -> BibleJob:
    """인물표·장소표·줄거리/관계도 생성 시작. 작품 단위 — 모든 작업본의 화를 모은 작품 전체 대본 기준."""
    problem = llm.problem()
    if problem:
        raise BibleStartError(problem)
    if not script_store.list_works(project.id):
        raise BibleStartError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    script_service.analyze(project)  # 원고가 없으면 ManuscriptParseError
    active = ai_job.latest(db, KIND, project.id)
    if active is not None and active.is_active:
        raise BibleStartError("이미 인물표·장소표를 생성하는 중입니다.")
    conv = ai_job.latest(db, conversion_service.KIND, project.id)
    if conv is not None and conv.is_active:
        raise BibleStartError("AI 대본 변환이 진행 중입니다. 변환이 끝난 뒤 생성해 주세요.")
    if load_bible(project.id) is not None and not confirm_overwrite:
        raise BibleStartError("이미 만든 인물표·장소표가 있습니다. 다시 만들려면 '다시 생성 (현재 내용은 새 결과로 바뀜)'에 체크해 주세요.")

    job = BibleJob(project_id=project.id, seq=job_numbering.next_seq(db, BibleJob, project.id), work=WORK_ALL,
                   status=JOB_QUEUED, model=llm.job_model_label(), effort=config.ai_effort()[:10])
    db.add(job)
    db.commit()
    db.refresh(job)
    logger.info("인물표·장소표 생성 시작: project=%s 생성 #%s (job=%s) 작품 전체 대본 기준", project.id, job.seq, job.id)
    ai_job.launch(KIND, job.id)
    return job


def _run(db: Session, job: BibleJob, ctx: ai_job.Context) -> None:
    """인물표 생성 할 일 (ai_job.run 이 백그라운드에서 부름): 화별 수집 → 작품 전체 정리 → 인물표 저장.

    중단·실패하면 bible.json 을 건드리지 않는다.
    """
    project = db.get(Project, job.project_id)
    combined = project_script(project)
    if combined is None:
        raise bible_generator.BibleError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    manuscript = script_service.analyze(project)
    logger.info("인물표 기준 대본: project=%s 화 %d개 (작업본별 %s)", project.id, len(combined.sources),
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
            cache_dir=bible_dir(project.id) / "cache", on_progress=on_progress, should_stop=ctx.should_stop,
            on_step=on_step,
        )
    except bible_generator.BibleCancelled:
        ctx.finish(JOB_CANCELLED, "중단됨 — 다시 생성하면 끝난 화는 건너뛰고 이어서 진행합니다.")
        logger.info("인물표·장소표 생성 중단: project=%s job=%s", project.id, job.id)
        return

    save_bible(project.id, result.bible)
    remove_backups(project.id)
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


def build_xlsx(project: Project) -> tuple[BytesIO, str]:
    bible = load_bible(project.id)
    if bible is None:
        raise FileNotFoundError("인물표·장소표가 없습니다. 먼저 생성해 주세요.")
    import re
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", project.title).strip() or f"작품{project.id}"
    return bible_xlsx.write_bible(bible), f"{title} 1차 인물표&장소표_{datetime.now():%y%m%d}.xlsx"
