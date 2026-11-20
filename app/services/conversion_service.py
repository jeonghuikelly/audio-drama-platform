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
from app.models.script import Episode, Script
from app.models.script_version import SOURCE_AI, ScriptVersion
from app.models.project import (
    STATUS_CONVERT_FAILED,
    STATUS_CONVERTED,
    STATUS_CONVERTING,
    STATUS_UPLOADED,
    Project,
)
from app.services import (
    ai_converter,
    draft_builder,
    file_service,
    job_numbering,
    llm,
    script_service,
    script_store,
    xlsx_writer,
)

logger = logging.getLogger(__name__)

_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class ConversionStartError(Exception):
    """변환을 시작할 수 없는 이유 (사용자에게 표시)."""


def conversion_dir(project_id: int) -> Path:
    return file_service.project_upload_dir(project_id) / "conversion"


def latest_job(db: Session, project_id: int) -> ConversionJob | None:
    """가장 최근 변환 (변환 기록에서 삭제한 것은 빼고)."""
    return db.scalars(
        select(ConversionJob).where(ConversionJob.project_id == project_id, ConversionJob.deleted.is_(False))
        .order_by(ConversionJob.id.desc())
    ).first()


def latest_completed_job(db: Session, project_id: int) -> ConversionJob | None:
    return db.scalars(
        select(ConversionJob)
        .where(ConversionJob.project_id == project_id, ConversionJob.status == JOB_COMPLETED,
               ConversionJob.deleted.is_(False))
        .order_by(ConversionJob.id.desc())
    ).first()


# AI 변환으로 만든 버전의 메모: "AI 변환 #3 (1. E급 헌터)", "AI 변환 #1, #3 결과 반영 (…)" 등
_AI_NOTE = re.compile(r"^AI 변환 (#\d+(?:, #\d+)*)")


def seq_label(seqs: list[int]) -> str:
    """변환 순번 표시: [1, 3] → '#1, #3'"""
    return ", ".join(f"#{s}" for s in seqs)


def version_links(db: Session, project_id: int) -> tuple[dict[int, dict[int, str]], dict[int, list[tuple[int, int]]]]:
    """작업본 버전 ↔ 변환 순번 연결. (AI 변환 버전 메모의 'AI 변환 #N' 으로 찾음 → 나중에 반영한 것도 포함)

    반환: (작업본 → {버전 → '#1, #3'}, 변환 순번 → [(작업본, 버전), …])
    예: ({1: {5: "#3"}}, {3: [(1, 5), (2, 1)]}) = 변환 #3 결과가 작업본 1 의 v5, 작업본 2 의 v1 에 들어감
    """
    by_work: dict[int, dict[int, str]] = {}
    by_job: dict[int, list[tuple[int, int]]] = {}
    rows = db.execute(
        select(ScriptVersion.work, ScriptVersion.version, ScriptVersion.note)
        .where(ScriptVersion.project_id == project_id, ScriptVersion.source == SOURCE_AI)
        .order_by(ScriptVersion.work, ScriptVersion.version)
    )
    for work, version, note in rows:
        match = _AI_NOTE.match(note or "")
        if not match:
            continue
        by_work.setdefault(work, {})[version] = match.group(1)
        for seq in re.findall(r"#(\d+)", match.group(1)):
            by_job.setdefault(int(seq), []).append((work, version))
    return by_work, by_job


def list_jobs(db: Session, project_id: int, limit: int = 50) -> list[ConversionJob]:
    """이 작품의 변환 기록 (최근 것부터, 삭제한 기록은 빼고)."""
    return list(db.scalars(
        select(ConversionJob).where(ConversionJob.project_id == project_id, ConversionJob.deleted.is_(False))
        .order_by(ConversionJob.id.desc()).limit(limit)
    ))


def has_result(project_id: int, job: ConversionJob) -> bool:
    """작업본에 반영할 수 있는 결과가 있는지. (끝났고, 결과 파일에 화가 1개 이상)"""
    if job.is_active or not job.result_filename or not (conversion_dir(project_id) / job.result_filename).exists():
        return False
    return job_summary(job).get("episodes", 1) > 0


TARGET_NEW = "new"  # 변환 대상: 새 작업본


def resolve_target(project_id: int, target: str | None) -> tuple[int, bool]:
    """변환 결과를 넣을 작업본 번호와 새 작업본인지.

    target: "new" = 새 작업본 / "2" = 작업본 2 에 이어서 / 비어 있으면 마지막 작업본에 이어서 (없으면 작업본 1 새로)
    """
    works = script_store.list_works(project_id)
    target = (target or "").strip()
    if target == TARGET_NEW or not works:
        return script_store.next_work(project_id), True
    if not target:
        return works[-1], False
    if not target.isdigit() or int(target) not in works:
        raise ConversionStartError("이어서 변환할 작업본을 찾을 수 없습니다. 작품 상세 화면을 새로고침해 주세요.")
    return int(target), False


def start_conversion(
    db: Session, project: Project, episode_from: int, episode_to: int, confirm_overwrite: bool = False,
    target: str | None = None,
) -> ConversionJob:
    """AI 대본 변환 시작. target 은 resolve_target 참고 (새 작업본으로 / 고른 작업본에 이어서)."""
    problem = llm.problem()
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
    work, is_new = resolve_target(project.id, target)
    titles = [e.title for e in manuscript.episodes[episode_from - 1:episode_to]]
    edited = [] if is_new else script_store.edited_overlap(project.id, titles, work)
    if edited and not confirm_overwrite:
        raise ConversionStartError(
            f"작업본 {work}에서 직접 수정한 화가 변환 범위에 있습니다: {', '.join(edited)}. "
            "덮어쓰려면 '수정한 화 덮어쓰기'에 체크해 주세요. (이전 내용은 자동 백업됩니다) "
            "기존 작업본을 그대로 두려면 '새 작업본으로'를 고르세요."
        )

    job = ConversionJob(
        project_id=project.id,
        seq=job_numbering.next_seq(db, ConversionJob, project.id),
        work=work,
        status=JOB_QUEUED,
        model=llm.job_model_label(),
        effort=config.ai_effort()[:10],
        episode_from=episode_from,
        episode_to=episode_to,
    )
    db.add(job)
    project.status = STATUS_CONVERTING
    db.commit()
    db.refresh(job)
    logger.info("AI 변환 시작: project=%s 변환 #%s (job=%s) → 작업본 %s%s 범위=%d~%d화 model=%s effort=%s",
                project.id, job.seq, job.id, work, " (새로)" if is_new else " (이어서)", episode_from, episode_to,
                job.model, job.effort)
    launch(job.id)
    return job


def _selected_jobs(db: Session, project_id: int, seqs: list[int]) -> list[ConversionJob]:
    """고른 변환 기록 (오래된 것부터, 삭제한 기록은 빼고)."""
    if not seqs:
        return []
    return list(db.scalars(
        select(ConversionJob).where(ConversionJob.project_id == project_id, ConversionJob.seq.in_(set(seqs)),
                                    ConversionJob.deleted.is_(False))
        .order_by(ConversionJob.id)
    ))


def apply_results(db: Session, project: Project, seqs: list[int], target: str | None,
                  confirm_overwrite: bool = False) -> tuple[ScriptVersion, list[int], list[int]]:
    """고른 변환들(끝난 것)의 결과를 한 작업본에 반영한다. target 은 resolve_target 참고 (새 작업본으로도 가능)

    - 저장해 둔 AI 결과(job{id}.json)를 쓰므로 AI 를 다시 부르지 않는다.
    - 여러 변환에 같은 화가 있으면 나중 변환의 결과가 들어간다.
    - 버전은 한 번만 만든다. 메모: "AI 변환 #1, #3 결과 반영 (0. 프롤로그, …)"
    반환: (만든 버전, 반영한 순번, 결과가 없어 건너뛴 순번)
    """
    if not seqs:
        raise ConversionStartError("반영할 변환을 선택해 주세요.")
    jobs = _selected_jobs(db, project.id, seqs)
    if not jobs:
        raise ConversionStartError("변환 기록을 찾을 수 없습니다.")
    active = latest_job(db, project.id)
    if active is not None and active.is_active:
        raise ConversionStartError("AI 변환이 진행 중입니다. 변환이 끝난 뒤 반영해 주세요.")
    from app.services import bible_service  # 순환 import 방지
    bible_job = bible_service.latest_job(db, project.id)
    if bible_job is not None and bible_job.is_active:
        raise ConversionStartError("인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 반영해 주세요.")
    usable = [j for j in jobs if has_result(project.id, j)]
    skipped = [j.seq for j in jobs if j not in usable]
    if not usable:
        raise ConversionStartError(f"고른 변환({seq_label(skipped)})에는 반영할 결과가 없습니다. (실패했거나 반영할 화가 없음)")

    episodes: dict[str, Episode] = {}
    characters: dict = {}
    for job in usable:  # 오래된 것부터 → 같은 화는 나중 결과
        payload = json.loads((conversion_dir(project.id) / job.result_filename).read_text(encoding="utf-8"))
        for ep in Script.from_dict(payload["script"]).episodes:
            episodes[ep.title] = ep
        characters.update(payload.get("characters", {}))
    try:
        order = [e.title for e in script_service.analyze(project).episodes]
    except Exception:
        order = list(episodes)
    rank = {t: i for i, t in enumerate(order)}
    titles = sorted(episodes, key=lambda t: rank.get(t, len(rank)))
    if not titles:
        raise ConversionStartError("고른 변환에는 반영할 화가 없습니다.")

    work, is_new = resolve_target(project.id, target)
    edited = [] if is_new else script_store.edited_overlap(project.id, titles, work)
    applied = [j.seq for j in usable]
    if edited and not confirm_overwrite:
        raise ConversionStartError(
            f"작업본 {work}에서 직접 수정한 화가 변환 {seq_label(applied)} 결과에 있습니다: {', '.join(edited)}. "
            "덮어쓰려면 '수정한 화 덮어쓰기'에 체크해 주세요. (이전 내용은 자동 백업됩니다)"
        )
    combined = Script(title=project.title, episodes=[episodes[t] for t in titles])
    version = script_store.merge_ai_result(
        db, project.id, combined, order, characters,
        note=f"AI 변환 {seq_label(applied)} 결과 반영 ({', '.join(titles)})", work=work,
    )
    project.status = STATUS_CONVERTED
    db.commit()
    logger.info("변환 결과 반영: project=%s 변환 %s → 작업본 %s%s v%s (건너뜀 %s)",
                project.id, seq_label(applied), work, " (새로)" if is_new else "", version.version, skipped)
    return version, applied, skipped


def delete_jobs(db: Session, project: Project, seqs: list[int]) -> tuple[list[int], list[int]]:
    """고른 변환 기록을 지운다. 목록에서 빼고, 저장해 둔 AI 결과 파일(job{id}.json)도 지운다.

    - 작업본에 이미 들어간 내용과 AI 캐시(conversion/cache, 다시 변환할 때 비용 절약)는 그대로 둔다.
    - 번호가 다시 쓰이지 않도록 DB 행은 지우지 않고 '삭제됨'으로 표시한다.
    반환: (지운 순번, 진행 중이라 남긴 순번)
    """
    deleted, busy = [], []
    for job in _selected_jobs(db, project.id, seqs):
        if job.is_active:
            busy.append(job.seq)
            continue
        if job.result_filename:
            (conversion_dir(project.id) / job.result_filename).unlink(missing_ok=True)
            job.result_filename = None
        job.deleted = True
        deleted.append(job.seq)
    db.commit()
    if deleted:
        logger.info("변환 기록 삭제: project=%s 변환 %s (진행 중이라 남김 %s)", project.id, seq_label(deleted), busy)
    return deleted, busy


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
            version = script_store.merge_ai_result(
                db, project.id, result.script, order_titles, result.registry.characters,
                note=f"AI 변환 #{job.seq} ({', '.join(e.title for e in result.script.episodes)})"
                     + (" — 중단 전까지" if cancelled else ""),
                work=job.work,
            )
            if version is not None:
                job.script_version = version.version  # 변환 #N → 작업본 W · vM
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
        project.status = STATUS_CONVERTED if script_store.list_works(project.id) else STATUS_UPLOADED
        db.commit()
        logger.info("AI 변환 %s: project=%s 변환 #%s (job=%s) → 작업본 %s v%s 비용≈$%.3f 통계=%s",
                    "중단" if cancelled else "완료", project.id, job.seq, job.id, job.work, job.script_version or "-",
                    job.cost_usd, result.stats)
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
        project.status = STATUS_CONVERTED if script_store.list_works(project.id) else STATUS_CONVERT_FAILED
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
            if script_store.list_works(project.id):
                continue
            job = latest_completed_job(db, project.id)
            if job is None or not job.result_filename:
                continue
            path = conversion_dir(project.id) / job.result_filename
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            script = Script.from_dict(payload["script"])
            try:
                order = [e.title for e in script_service.analyze(project).episodes]
            except Exception:
                order = [e.title for e in script.episodes]
            version = script_store.merge_ai_result(db, project.id, script, order, payload.get("characters", {}),
                                                   note=f"AI 변환 #{job.seq} 결과 (이전 버전에서 이관)", work=job.work)
            if version is not None:
                job.script_version = version.version
                db.commit()
            logger.info("이전 변환 결과를 작업본으로 이관: project=%s 변환 #%s (job=%s)", project.id, job.seq, job.id)
    except Exception:
        logger.exception("이전 변환 결과 이관 중 오류")
    finally:
        db.close()


def build_working_xlsx(project: Project, work: int = 1) -> tuple[BytesIO, str]:
    """작업본을 템플릿 서식의 XLSX로. (작업본 2부터는 파일명에 작업본 번호를 넣음)"""
    ws = script_store.load_working(project.id, work)
    if ws is None:
        raise FileNotFoundError("작업본 대본이 없습니다. 먼저 AI 대본 변환을 실행해 주세요.")
    script = ws.script
    script.title = project.title
    data = xlsx_writer.write_script(script)
    title = _UNSAFE_FILENAME.sub("_", project.title).strip() or f"작품{project.id}"
    work_label = f" 작업본{work}" if work > 1 else ""
    return data, f"{title}{work_label} SCver1_{datetime.now():%y%m%d}.xlsx"


def job_summary(job: ConversionJob | None) -> dict:
    if job is None or not job.summary:
        return {}
    try:
        return json.loads(job.summary)
    except json.JSONDecodeError:
        return {}
