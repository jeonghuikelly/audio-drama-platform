"""인물표·장소표·줄거리 자료 저장 + 생성 작업 관리 (백그라운드 실행, 진행률, 중단)."""
import json
import logging
import shutil
import threading
from datetime import datetime
from io import BytesIO
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.database import SessionLocal
from app.models.bible import Bible
from app.models.bible_job import BibleJob
from app.models.conversion import (
    JOB_CANCELLED,
    JOB_CANCELLING,
    JOB_COMPLETED,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
)
from app.models.project import Project
from app.services import (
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


def save_bible(project_id: int, bible: Bible, backup: bool = False, reason: str = "") -> None:
    path = _bible_path(project_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        bdir = bible_dir(project_id) / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copyfile(path, bdir / f"bible_{stamp}.json")
        logger.info("인물표 자료 백업: project=%s (%s)", project_id, reason)
    bible.updated_at = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bible.to_dict(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def list_backups(project_id: int) -> list[str]:
    bdir = bible_dir(project_id) / "backups"
    return sorted((p.name for p in bdir.glob("bible_*.json")), reverse=True) if bdir.exists() else []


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


def latest_job(db: Session, project_id: int) -> BibleJob | None:
    return db.scalars(select(BibleJob).where(BibleJob.project_id == project_id).order_by(BibleJob.id.desc())).first()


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
    active = latest_job(db, project.id)
    if active is not None and active.is_active:
        raise BibleStartError("이미 인물표·장소표를 생성하는 중입니다.")
    conv = conversion_service.latest_job(db, project.id)
    if conv is not None and conv.is_active:
        raise BibleStartError("AI 대본 변환이 진행 중입니다. 변환이 끝난 뒤 생성해 주세요.")
    if load_bible(project.id) is not None and not confirm_overwrite:
        raise BibleStartError("이미 만든 인물표·장소표가 있습니다. 다시 만들려면 '다시 생성 (현재 내용은 백업)'에 체크해 주세요.")

    job = BibleJob(project_id=project.id, seq=job_numbering.next_seq(db, BibleJob, project.id), work=WORK_ALL,
                   status=JOB_QUEUED, model=llm.job_model_label(), effort=config.ai_effort()[:10])
    db.add(job)
    db.commit()
    db.refresh(job)
    logger.info("인물표·장소표 생성 시작: project=%s 생성 #%s (job=%s) 작품 전체 대본 기준", project.id, job.seq, job.id)
    launch(job.id)
    return job


def launch(job_id: int) -> None:
    """백그라운드 스레드에서 실행. (테스트에서는 바로 실행하도록 바꿔 끼운다)"""
    threading.Thread(target=run_job, args=(job_id,), daemon=True, name=f"bible-{job_id}").start()


def run_job(job_id: int) -> None:
    db = SessionLocal()
    try:
        job = db.get(BibleJob, job_id)
        project = db.get(Project, job.project_id)
        job.status = JOB_RUNNING
        db.commit()

        combined = project_script(project)
        if combined is None:
            raise bible_generator.BibleError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
        manuscript = script_service.analyze(project)
        logger.info("인물표 기준 대본: project=%s 화 %d개 (작업본별 %s)", project.id, len(combined.sources),
                    {w: len(t) for w, t in source_summary(combined)["by_work"].items()})

        def on_progress(done: int, total: int, label: str, usage: Usage) -> None:
            job.done_steps, job.total_steps, job.current_label = done, total, label[:200]
            _store_usage(job, usage)
            db.commit()

        def should_stop() -> bool:
            db.refresh(job)
            return job.status == JOB_CANCELLING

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
                cache_dir=bible_dir(project.id) / "cache", on_progress=on_progress, should_stop=should_stop,
                on_step=on_step,
            )
        except bible_generator.BibleCancelled:
            job.status = JOB_CANCELLED
            job.current_label = "중단됨 — 다시 생성하면 끝난 화는 건너뛰고 이어서 진행합니다."
            job.finished_at = datetime.now()
            db.commit()
            logger.info("인물표·장소표 생성 중단: project=%s job=%s", project.id, job.id)
            return

        save_bible(project.id, result.bible, backup=True, reason=f"인물표 생성 #{job.seq} (job={job.id})")
        _store_usage(job, result.usage)
        job.summary = json.dumps(result.stats, ensure_ascii=False)
        job.status = JOB_COMPLETED
        job.current_label = "완료"
        job.finished_at = datetime.now()
        db.commit()
        logger.info("인물표·장소표 생성 완료: project=%s 생성 #%s (job=%s) 비용≈$%.3f",
                    project.id, job.seq, job.id, job.cost_usd)
    except Exception as exc:
        db.rollback()
        known = isinstance(exc, (bible_generator.BibleError,))
        logger.exception("인물표·장소표 생성 실패: job=%s", job_id)
        _mark_failed(db, job_id, str(exc) if known else "생성 중 오류가 발생했습니다. (logs/app.log 참고)")
    finally:
        db.close()


def _store_usage(job: BibleJob, usage: Usage) -> None:
    job.input_tokens = usage.input_tokens
    job.output_tokens = usage.output_tokens
    job.cache_write_tokens = usage.cache_write_tokens
    job.cache_read_tokens = usage.cache_read_tokens
    job.cost_usd = round(usage.cost_usd, 4)


def _mark_failed(db: Session, job_id: int, message: str) -> None:
    job = db.get(BibleJob, job_id)
    if job is None:
        return
    job.status = JOB_FAILED
    job.error = message
    job.finished_at = datetime.now()
    db.commit()


def request_cancel(db: Session, project_id: int) -> BibleJob:
    job = latest_job(db, project_id)
    if job is None or not job.can_cancel:
        raise BibleStartError("중단할 생성 작업이 없습니다.")
    job.status = JOB_CANCELLING
    job.current_label = f"{job.current_label} — 중단 요청됨 (현재 단계가 끝나면 멈춥니다)"[:200]
    db.commit()
    return job


def mark_interrupted_jobs() -> None:
    db = SessionLocal()
    try:
        for job in db.scalars(select(BibleJob).where(BibleJob.status.in_([JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING]))):
            _mark_failed(db, job.id, "서버가 재시작되어 생성이 중단되었습니다. 다시 생성하면 끝난 화는 건너뜁니다.")
    finally:
        db.close()


# 남은 시간 기본값 (지난 기록이 없을 때) — 최근 기록: 화별 수집 3~25초, 4화 정리 약 37초 (Sonnet 5.5)
DEFAULT_COLLECT_SECONDS_PER_CHAR = 0.0025  # 화별 수집: 원고 1,000자당 약 2.5초
DEFAULT_MERGE_SECONDS_PER_EPISODE = 10.0  # 작품 전체 정리: 화 1개당 약 10초
MERGE_MIN_SECONDS = 15.0
_MIN_COLLECT_SAMPLE = 2000  # 이보다 적은 글자로는 속도를 정하지 않음


def _rates(db: Session, job: BibleJob) -> tuple[float, float, str]:
    """(글자당 수집 초, 화당 정리 초, 근거). 이번 생성 → 같은 모델의 지난 생성(최근 10건) → 기본값."""
    history = db.execute(
        select(BibleJob.ai_collect_seconds, BibleJob.ai_collect_units, BibleJob.ai_merge_seconds, BibleJob.ai_merge_units)
        .where(BibleJob.model == job.model, BibleJob.id != job.id,
               (BibleJob.ai_collect_units >= _MIN_COLLECT_SAMPLE) | (BibleJob.ai_merge_units > 0))
        .order_by(BibleJob.id.desc()).limit(10)
    ).all()
    merge_units = sum(r[3] for r in history)
    merge_rate = (sum(r[2] for r in history) / merge_units) if merge_units else DEFAULT_MERGE_SECONDS_PER_EPISODE
    if job.ai_collect_units >= _MIN_COLLECT_SAMPLE:
        return job.ai_collect_seconds / job.ai_collect_units, merge_rate, "이번 생성 속도 기준"
    collect_units = sum(r[1] for r in history)
    if collect_units:
        return (sum(r[0] for r in history) / collect_units, merge_rate,
                f"지난 생성 {len(history)}건 속도 기준")
    return DEFAULT_COLLECT_SECONDS_PER_CHAR, merge_rate, "기본 속도 기준 (첫 화가 끝나면 더 정확해집니다)"


def progress_info(db: Session, job: BibleJob, now: datetime | None = None) -> dict:
    """진행 중인 인물표 생성의 진행률(%)·경과·남은 예상 시간. (변환 진행 상태와 같은 형식)

    예상 시간 = 화별 수집(원고 글자 수 × 글자당 초) + 작품 전체 정리(화 수 × 화당 초)
    진행률 = 끝난 단계의 예상 시간 + 진행 중인 단계는 예상 시간에 맞춰 (끝나기 전에는 95% 까지)
    """
    now = now or datetime.now()
    end = job.finished_at if job.finished_at and not job.is_active else now
    elapsed = max((end - job.created_at).total_seconds(), 0) if job.created_at else 0
    info = {"active": job.is_active, "status": job.status, "status_label": job.status_label,
            "percent": job.progress_percent, "elapsed": int(elapsed), "remaining": None, "over": False,
            "basis": "", "cost": round(job.cost_usd, 3), "seq": job.seq,
            "label_text": f"{job.done_steps}/{job.total_steps or '?'} 단계 · {job.current_label or '준비 중'}"}
    if not job.is_active or not job.collect_total:
        return info  # 끝났거나, 아직 준비 중
    c_rate, m_rate, basis = _rates(db, job)
    merge_expected = max(job.merge_units * m_rate, MERGE_MIN_SECONDS)
    total_expected = job.collect_total * c_rate + merge_expected
    in_step = max((now - job.step_started_at).total_seconds(), 0) if job.step_started_at else 0.0
    if job.step_kind == "merge":
        step_expected = merge_expected
        done = job.collect_total * c_rate
        rest = 0.0
    else:
        step_expected = job.step_units * c_rate if job.step_kind == "collect" else 0.0
        done = job.collect_done * c_rate
        rest = max(job.collect_total - job.collect_done - job.step_units, 0) * c_rate + merge_expected
    part = min(in_step / step_expected, 0.95) if step_expected else 0.0
    done += step_expected * part
    remaining = max(step_expected - in_step, 0) + rest
    info.update(percent=round(min(done / total_expected * 100, 99.0), 1) if total_expected else 0,
                remaining=int(remaining), over=bool(step_expected) and in_step > step_expected, basis=basis)
    return info


def job_summary(job: BibleJob | None) -> dict:
    if job is None or not job.summary:
        return {}
    try:
        return json.loads(job.summary)
    except json.JSONDecodeError:
        return {}


def build_xlsx(project: Project) -> tuple[BytesIO, str]:
    bible = load_bible(project.id)
    if bible is None:
        raise FileNotFoundError("인물표·장소표가 없습니다. 먼저 생성해 주세요.")
    import re
    title = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", project.title).strip() or f"작품{project.id}"
    return bible_xlsx.write_bible(bible), f"{title} 1차 인물표&장소표_{datetime.now():%y%m%d}.xlsx"
