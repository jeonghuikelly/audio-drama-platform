"""AI 대본 변환 작업 관리 (백그라운드 실행, 진행률, 결과 저장)."""
import json
import logging
import re
import threading
from datetime import datetime
from io import BytesIO
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.database import SessionLocal
from app.models.conversion import (
    JOB_CANCELLED,
    JOB_CANCELLING,
    JOB_COMPLETED,
    JOB_FAILED,
    JOB_QUEUED,
    JOB_RUNNING,
    ConversionJob,
)
from app.models.project import (
    STATUS_CONVERT_FAILED,
    STATUS_CONVERTED,
    STATUS_CONVERTING,
    STATUS_UPLOADED,
    Project,
)
from app.services import ai_converter, draft_builder, file_service, script_service, script_store, xlsx_writer

logger = logging.getLogger(__name__)

_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class ConversionStartError(Exception):
    """변환을 시작할 수 없는 이유 (사용자에게 표시)."""


def conversion_dir(project_id: int) -> Path:
    return file_service.project_upload_dir(project_id) / "conversion"


def latest_job(db: Session, project_id: int) -> ConversionJob | None:
    return db.scalars(
        select(ConversionJob).where(ConversionJob.project_id == project_id).order_by(ConversionJob.id.desc())
    ).first()


def latest_completed_job(db: Session, project_id: int) -> ConversionJob | None:
    return db.scalars(
        select(ConversionJob)
        .where(ConversionJob.project_id == project_id, ConversionJob.status == JOB_COMPLETED)
        .order_by(ConversionJob.id.desc())
    ).first()


def start_conversion(
    db: Session, project: Project, episode_from: int, episode_to: int, confirm_overwrite: bool = False
) -> ConversionJob:
    problem = config.claude_backend_problem()
    if problem:
        raise ConversionStartError(problem)
    manuscript = script_service.analyze(project)  # 원고가 없으면 ManuscriptParseError
    count = len(manuscript.episodes)
    if not (1 <= episode_from <= episode_to <= count):
        raise ConversionStartError(f"변환 범위가 올바르지 않습니다. (1 ~ {count}화 사이에서 선택)")
    active = latest_job(db, project.id)
    if active is not None and active.is_active:
        raise ConversionStartError("이미 변환이 진행 중입니다.")
    from app.services import bible_service  # 순환 import 방지
    bible_job = bible_service.latest_job(db, project.id)
    if bible_job is not None and bible_job.is_active:
        raise ConversionStartError("인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 변환해 주세요.")
    titles = [e.title for e in manuscript.episodes[episode_from - 1:episode_to]]
    edited = script_store.edited_overlap(project.id, titles)
    if edited and not confirm_overwrite:
        raise ConversionStartError(
            f"직접 수정한 화가 변환 범위에 있습니다: {', '.join(edited)}. "
            "덮어쓰려면 '수정한 화 덮어쓰기'에 체크해 주세요. (이전 내용은 자동 백업됩니다)"
        )

    job = ConversionJob(
        project_id=project.id,
        status=JOB_QUEUED,
        model=config.CLAUDE_MODEL,
        effort=config.CLAUDE_EFFORT,
        episode_from=episode_from,
        episode_to=episode_to,
    )
    db.add(job)
    project.status = STATUS_CONVERTING
    db.commit()
    db.refresh(job)
    logger.info("AI 변환 시작: project=%s job=%s 범위=%d~%d화 model=%s effort=%s",
                project.id, job.id, episode_from, episode_to, job.model, job.effort)
    launch(job.id)
    return job


def launch(job_id: int) -> None:
    """백그라운드 스레드에서 변환 실행. (테스트에서는 바로 실행하도록 바꿔 끼운다)"""
    threading.Thread(target=run_job, args=(job_id,), daemon=True, name=f"convert-{job_id}").start()


def run_job(job_id: int) -> None:
    db = SessionLocal()
    try:
        job = db.get(ConversionJob, job_id)
        project = db.get(Project, job.project_id)
        job.status = JOB_RUNNING
        db.commit()

        manuscript = script_service.analyze(project)
        draft = draft_builder.build_script(manuscript, title=project.title)
        indexes = list(range(job.episode_from - 1, job.episode_to))
        job.total_chunks = sum(len(c) for _, c in ai_converter.plan_chunks(draft, indexes))
        db.commit()

        def on_progress(done: int, total: int, label: str, usage: ai_converter.Usage) -> None:
            job.done_chunks = min(done, job.total_chunks)
            job.total_chunks = max(total, job.total_chunks)
            job.current_label = label[:200]
            _store_usage(job, usage)
            db.commit()

        def should_stop() -> bool:
            # 다른 요청(중단 버튼)이 바꾼 상태를 DB에서 다시 읽는다
            db.refresh(job)
            return job.status == JOB_CANCELLING

        order_titles = [e.title for e in draft.episodes]
        try:
            result = ai_converter.convert_script(
                draft, indexes, cache_dir=conversion_dir(project.id) / "cache",
                on_progress=on_progress, should_stop=should_stop,
            )
            cancelled = False
        except ai_converter.ConversionCancelled as stop:
            result = stop.partial
            cancelled = True

        _save_result_file(project.id, job, result)
        if result.script.episodes:
            script_store.merge_ai_result(
                db, project.id, result.script, order_titles, result.registry.characters,
                note=f"AI 변환 작업 #{job.id} ({', '.join(e.title for e in result.script.episodes)})"
                     + (" — 중단 전까지" if cancelled else ""),
            )
        _store_usage(job, result.usage)
        job.summary = json.dumps(result.stats, ensure_ascii=False)
        job.finished_at = datetime.now()
        if cancelled:
            job.status = JOB_CANCELLED
            job.current_label = f"중단됨 ({len(result.script.episodes)}개 화 반영)"
        else:
            job.status = JOB_COMPLETED
            job.done_chunks = job.total_chunks
            job.current_label = "완료"
        project.status = STATUS_CONVERTED if script_store.load_working(project.id) else STATUS_UPLOADED
        db.commit()
        logger.info("AI 변환 %s: project=%s job=%s 비용≈$%.3f 통계=%s", "중단" if cancelled else "완료",
                    project.id, job.id, job.cost_usd, result.stats)
    except Exception as exc:
        db.rollback()
        message = str(exc) if isinstance(exc, (ai_converter.ConversionError,)) else "변환 중 오류가 발생했습니다. (logs/app.log 참고)"
        logger.exception("AI 변환 실패: job=%s", job_id)
        _mark_failed(db, job_id, message)
    finally:
        db.close()


def _save_result_file(project_id: int, job: ConversionJob, result: ai_converter.ConversionResult) -> None:
    """AI 원본 결과 보관 (정확도 측정 도구 등에서 사용)."""
    out_dir = conversion_dir(project_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = f"job{job.id}.json"
    payload = {
        "script": result.script.to_dict(),
        "characters": result.registry.characters,
        "renames": result.registry.renames,
        "stats": result.stats,
    }
    (out_dir / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    job.result_filename = filename


def request_cancel(db: Session, project_id: int) -> ConversionJob:
    """중단 요청: 진행 중인 구간이 끝나면 멈춘다. (그 구간 결과는 저장됨)"""
    job = latest_job(db, project_id)
    if job is None or not job.can_cancel:
        raise ConversionStartError("중단할 변환 작업이 없습니다.")
    job.status = JOB_CANCELLING
    job.current_label = f"{job.current_label} — 중단 요청됨 (현재 구간이 끝나면 멈춥니다)"[:200]
    db.commit()
    logger.info("AI 변환 중단 요청: project=%s job=%s", project_id, job.id)
    return job


def _store_usage(job: ConversionJob, usage: ai_converter.Usage) -> None:
    job.input_tokens = usage.input_tokens
    job.output_tokens = usage.output_tokens
    job.cache_write_tokens = usage.cache_write_tokens
    job.cache_read_tokens = usage.cache_read_tokens
    job.cost_usd = round(usage.cost_usd, 4)


def _mark_failed(db: Session, job_id: int, message: str) -> None:
    job = db.get(ConversionJob, job_id)
    if job is None:
        return
    job.status = JOB_FAILED
    job.error = message
    job.finished_at = datetime.now()
    project = db.get(Project, job.project_id)
    if project is not None:
        project.status = STATUS_CONVERTED if script_store.load_working(project.id) else STATUS_CONVERT_FAILED
    db.commit()


def mark_interrupted_jobs() -> None:
    """서버 시작 시: 이전 실행에서 끝나지 못한 작업을 실패로 표시. (다시 실행하면 캐시로 이어서 진행)"""
    db = SessionLocal()
    try:
        jobs = db.scalars(select(ConversionJob).where(
            ConversionJob.status.in_([JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING]))).all()
        for job in jobs:
            logger.warning("중단된 변환 작업 정리: job=%s", job.id)
            _mark_failed(db, job.id, "서버가 재시작되어 변환이 중단되었습니다. 다시 실행하면 완료된 구간은 건너뛰고 이어서 진행합니다.")
    finally:
        db.close()


def migrate_legacy_results() -> None:
    """지시서 004 이전에 완료된 변환 결과(작업본 없음)를 작업본으로 옮긴다. (서버 시작 시 1회)"""
    db = SessionLocal()
    try:
        for project in db.scalars(select(Project)).all():
            if script_store.load_working(project.id) is not None:
                continue
            job = latest_completed_job(db, project.id)
            if job is None or not job.result_filename:
                continue
            path = conversion_dir(project.id) / job.result_filename
            if not path.exists():
                continue
            from app.models.script import Script
            payload = json.loads(path.read_text(encoding="utf-8"))
            script = Script.from_dict(payload["script"])
            try:
                order = [e.title for e in script_service.analyze(project).episodes]
            except Exception:
                order = [e.title for e in script.episodes]
            script_store.merge_ai_result(db, project.id, script, order, payload.get("characters", {}),
                                         note=f"AI 변환 작업 #{job.id} 결과 (이전 버전에서 이관)")
            logger.info("이전 변환 결과를 작업본으로 이관: project=%s job=%s", project.id, job.id)
    except Exception:
        logger.exception("이전 변환 결과 이관 중 오류")
    finally:
        db.close()


def build_working_xlsx(project: Project) -> tuple[BytesIO, str]:
    """현재 작업본을 템플릿 서식의 XLSX로."""
    ws = script_store.load_working(project.id)
    if ws is None:
        raise FileNotFoundError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    script = ws.script
    script.title = project.title
    data = xlsx_writer.write_script(script)
    title = _UNSAFE_FILENAME.sub("_", project.title).strip() or f"작품{project.id}"
    return data, f"{title} SCver1_{datetime.now():%y%m%d}.xlsx"


def job_summary(job: ConversionJob | None) -> dict:
    if job is None or not job.summary:
        return {}
    try:
        return json.loads(job.summary)
    except json.JSONDecodeError:
        return {}
