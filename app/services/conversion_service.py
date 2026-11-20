"""AI 대본 변환 작업 관리 (백그라운드 실행, 진행률, 결과 저장)."""
import json
import logging
import re
import threading
from dataclasses import dataclass, field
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


def range_label(episode_from: int, episode_to: int) -> str:
    """변환 범위: (1, 2) → '1~2화', (3, 3) → '3화'"""
    return f"{episode_from}화" if episode_from == episode_to else f"{episode_from}~{episode_to}화"


def work_sources(db: Session, project_id: int) -> dict[int, list[dict]]:
    """작업본마다 결과가 들어간 변환: {작업본: [{"seq": 4, "range": "1~2화"}, …]} (번호 순)

    화면에서 작업본을 '작업본 1 · 변환 #4 반영 (1~2화)' 처럼 변환 번호·범위로 보여주는 데 쓴다.
    """
    by_work, _ = version_links(db, project_id)
    jobs = {j.seq: j for j in db.scalars(select(ConversionJob).where(
        ConversionJob.project_id == project_id, ConversionJob.deleted.is_(False)))}
    sources: dict[int, list[dict]] = {}
    for work, labels in by_work.items():
        seqs = sorted({int(n) for label in labels.values() for n in re.findall(r"\d+", label)})
        sources[work] = [{"seq": n, "range": range_label(jobs[n].episode_from, jobs[n].episode_to)}
                         for n in seqs if n in jobs]
    return sources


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


@dataclass
class JobDeleteResult:
    deleted: list[int] = field(default_factory=list)  # 지운 변환 순번 (함께 지운 것 포함)
    extra: list[int] = field(default_factory=list)  # 고르지 않았지만 같은 작업본이라 함께 지운 순번
    works: list[int] = field(default_factory=list)  # 함께 지운 작업본 번호
    busy: list[int] = field(default_factory=list)  # 진행 중이라 남긴 순번 (고른 것 중)


def work_links(db: Session, project_id: int) -> tuple[dict[int, list[int]], dict[int, list[int]]]:
    """변환 기록 ↔ 작업본 (지우지 않은 기록, 지금 있는 작업본만). 기록을 지울 때 함께 지울 작업본을 찾는 데 씀.

    반환: (변환 순번 → 결과가 들어간 작업본, 작업본 → 그 작업본과 묶인 변환 순번)
    작업본과 묶인 변환 = 결과가 들어간 변환(버전 메모 'AI 변환 #N') + 그 작업본에 넣으려던 변환(실패·중단 등)
    실패해서 들어간 결과가 없는 변환은 기록만 지운다. (작업본을 끌고 가지 않음)
    """
    works = set(script_store.list_works(project_id))
    _, by_job = version_links(db, project_id)
    job_works: dict[int, list[int]] = {}
    work_jobs: dict[int, set[int]] = {w: set() for w in works}
    for job in db.scalars(select(ConversionJob).where(ConversionJob.project_id == project_id,
                                                      ConversionJob.deleted.is_(False))):
        linked = sorted({w for w, _ in by_job.get(job.seq, []) if w in works})
        job_works[job.seq] = linked
        for w in linked:
            work_jobs[w].add(job.seq)
        if job.work in works:
            work_jobs[job.work].add(job.seq)
    return job_works, {w: sorted(seqs) for w, seqs in work_jobs.items()}


def _cascade(seqs: list[int], job_works: dict[int, list[int]], work_jobs: dict[int, list[int]]) -> tuple[set[int], set[int]]:
    """고른 변환 → 결과가 들어간 작업본 → 그 작업본의 다른 변환 → … 을 끝까지 따라간다. 반환: (변환 순번, 작업본)"""
    jobs, works = set(seqs), set()
    queue = list(seqs)
    while queue:
        for work in job_works.get(queue.pop(), []):
            if work in works:
                continue
            works.add(work)
            for other in work_jobs.get(work, []):
                if other not in jobs:
                    jobs.add(other)
                    queue.append(other)
    return jobs, works


def _remove(db: Session, project: Project, works: set[int], jobs: list[ConversionJob]) -> None:
    """작업본(폴더·버전)과 변환 기록(결과 파일)을 함께 지운다. 작업본 폴더를 먼저 옮겨 두고, DB 가 실패하면 되돌린다."""
    moved: dict[int, Path | None] = {}
    try:
        for work in sorted(works):
            moved[work] = script_store.detach_work(project.id, work)
    except OSError as exc:
        for work, path in moved.items():
            script_store.restore_work(project.id, work, path)
        raise ConversionStartError(
            "작업본 파일이 다른 프로그램에서 열려 있어 삭제하지 못했습니다. 닫은 뒤 다시 시도해 주세요."
        ) from exc
    result_files = []
    try:
        for work in works:
            script_store.delete_version_rows(db, project.id, work)
        for job in jobs:
            if job.result_filename:
                result_files.append(conversion_dir(project.id) / job.result_filename)
                job.result_filename = None
            job.deleted = True  # 번호가 다시 쓰이지 않도록 행은 남김
        if not script_store.list_works(project.id) and project.status == STATUS_CONVERTED:
            project.status = STATUS_UPLOADED
        db.commit()
    except Exception:
        db.rollback()
        for work, path in moved.items():
            script_store.restore_work(project.id, work, path)
        raise
    for path in moved.values():
        file_service.purge_dir(path)
    for path in result_files:
        path.unlink(missing_ok=True)


def delete_jobs(db: Session, project: Project, seqs: list[int]) -> JobDeleteResult:
    """고른 변환 기록을 지운다. 변환과 작업본은 묶여 있으므로 결과가 들어간 작업본도 통째로 지운다.

    - 작업본을 지우면 그 작업본의 모든 버전(직접 수정한 내용 포함)과, 같은 작업본에 묶인 다른 변환 기록도 함께 지운다.
    - 저장된 AI 결과 파일(job{id}.json)은 지우고, AI 캐시(conversion/cache, 다시 변환할 때 비용 절약)는 남긴다.
    - 번호가 다시 쓰이지 않도록 DB 행은 지우지 않고 '삭제됨'으로 표시한다.
    - 고른 변환이 진행 중이면 그것만 남긴다. 함께 지울 작업본을 진행 중인 AI 작업이 쓰고 있으면 아무것도 지우지 않는다.
    """
    selected = _selected_jobs(db, project.id, seqs)
    result = JobDeleteResult(busy=[j.seq for j in selected if j.is_active])
    chosen = [j.seq for j in selected if not j.is_active]
    if not chosen:
        return result
    job_works, work_jobs = work_links(db, project.id)
    seq_set, works = _cascade(chosen, job_works, work_jobs)
    rows = _selected_jobs(db, project.id, sorted(seq_set))
    if blocking := [j.seq for j in rows if j.is_active]:
        raise ConversionStartError(
            f"진행 중인 변환 {seq_label(blocking)} 이(가) 함께 지울 작업본({', '.join(map(str, sorted(works)))})을 쓰고 있어 "
            "삭제하지 않았습니다. 변환이 끝나거나 중단된 뒤 다시 시도해 주세요."
        )
    from app.services import bible_service  # 순환 import 방지
    bible_job = bible_service.latest_job(db, project.id)
    if bible_job is not None and bible_job.is_active and works and (bible_job.work == 0 or bible_job.work in works):
        raise ConversionStartError(
            "인물표·장소표를 생성하는 중이라 작업본을 삭제하지 않았습니다. 생성이 끝난 뒤 다시 시도해 주세요."
        )
    _remove(db, project, works, rows)
    result.deleted = sorted(seq_set)
    result.extra = sorted(seq_set - set(chosen))
    result.works = sorted(works)
    logger.info("변환 기록 삭제: project=%s 변환 %s (함께 %s) 작업본 %s (진행 중이라 남김 %s)",
                project.id, seq_label(chosen), seq_label(result.extra) or "-", result.works, result.busy)
    return result


def purge_orphan_works() -> None:
    """변환 기록을 모두 지운 작업본을 정리한다. (서버 시작 시)

    작업본에 결과가 들어간 변환이 있었는데 그 기록이 모두 삭제된 경우만 지운다.
    (변환 없이 만든 작업본은 건드리지 않음. 그 작업본에 넣으려던 실패 기록도 함께 지움)
    """
    db = SessionLocal()
    try:
        for project in db.scalars(select(Project)).all():
            works = script_store.list_works(project.id)
            if not works:
                continue
            by_work, _ = version_links(db, project.id)
            live = list(db.scalars(select(ConversionJob).where(ConversionJob.project_id == project.id,
                                                               ConversionJob.deleted.is_(False))))
            live_seqs = {j.seq for j in live}
            orphans = set()
            for work in works:
                linked = {int(n) for label in by_work.get(work, {}).values() for n in re.findall(r"\d+", label)}
                if linked and not linked & live_seqs and not any(j.is_active and j.work == work for j in live):
                    orphans.add(work)
            if not orphans:
                continue
            jobs = [j for j in live if j.work in orphans]
            try:
                _remove(db, project, orphans, jobs)
            except Exception:
                logger.exception("기록을 지운 작업본 정리 실패: project=%s 작업본 %s", project.id, sorted(orphans))
                continue
            logger.info("기록을 모두 지운 작업본 정리: project=%s 작업본 %s (함께 지운 기록 %s)",
                        project.id, sorted(orphans), seq_label(sorted(j.seq for j in jobs)) or "-")
    finally:
        db.close()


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
        plan = ai_converter.plan_chunks(draft, indexes)
        job.total_chunks = sum(len(c) for _, c in plan)
        job.total_lines = sum(len(chunk) for _, chunks in plan for chunk in chunks)
        db.commit()

        def on_chunk_start(lines: int) -> None:
            job.chunk_lines = lines
            job.chunk_started_at = datetime.now()
            db.commit()

        def on_chunk_done(lines: int, ai_lines: int, seconds: float) -> None:
            job.done_lines = min(job.done_lines + lines, job.total_lines)
            job.chunk_lines = 0
            job.chunk_started_at = None
            if ai_lines:  # 캐시로 건너뛴 구간은 시간 계산에서 뺌
                job.ai_lines += ai_lines
                job.ai_seconds = round(job.ai_seconds + seconds, 2)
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
                on_chunk_start=on_chunk_start, on_chunk_done=on_chunk_done,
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


# 남은 시간 기본값 (지난 기록이 없을 때): 최근 기록에서 300행 구간이 약 100~110초 (Sonnet 5.5, CLI·API 비슷)
DEFAULT_SECONDS_PER_LINE = 0.36
_MIN_SAMPLE_LINES = 30  # 이보다 적게 처리했으면 그 기록으로 속도를 정하지 않음


def seconds_per_line(db: Session, job: ConversionJob) -> tuple[float, str]:
    """행당 걸리는 시간과 그 근거. 이번 변환에서 끝난 구간 → 같은 모델의 지난 변환(최근 10건) → 기본값 순서."""
    if job.ai_lines >= _MIN_SAMPLE_LINES:
        return job.ai_seconds / job.ai_lines, "이번 변환 속도 기준"
    rows = db.execute(
        select(ConversionJob.ai_seconds, ConversionJob.ai_lines)
        .where(ConversionJob.model == job.model, ConversionJob.id != job.id,
               ConversionJob.ai_lines >= _MIN_SAMPLE_LINES)
        .order_by(ConversionJob.id.desc()).limit(10)
    ).all()
    if rows:
        return sum(r[0] for r in rows) / sum(r[1] for r in rows), f"지난 변환 {len(rows)}건 속도 기준"
    return DEFAULT_SECONDS_PER_LINE, "기본 속도 기준 (첫 구간이 끝나면 더 정확해집니다)"


def progress_info(db: Session, job: ConversionJob, now: datetime | None = None) -> dict:
    """진행 중인 변환의 진행률(%)·경과·남은 예상 시간.

    진행률은 행 단위: 끝난 구간 + 진행 중인 구간은 예상 시간에 맞춰 채우되, 끝나기 전에는 그 구간의 95% 까지만.
    남은 시간 = (진행 중인 구간의 남은 예상 시간) + (아직 시작하지 않은 행 × 행당 초)
    """
    now = now or datetime.now()
    end = job.finished_at if job.finished_at and not job.is_active else now
    elapsed = max((end - job.created_at).total_seconds(), 0) if job.created_at else 0
    info = {"active": job.is_active, "status": job.status, "status_label": job.status_label,
            "done_chunks": job.done_chunks, "total_chunks": job.total_chunks, "label": job.current_label,
            "percent": job.progress_percent, "elapsed": int(elapsed), "remaining": None, "over": False,
            "basis": "", "cost": round(job.cost_usd, 3),
            "label_text": f"{job.done_chunks}/{job.total_chunks or '?'} 구간 · {job.current_label or '준비 중'}"}
    if not job.is_active or not job.total_lines:
        return info  # 끝났거나, 아직 준비 중 (구간 계획 전)
    rate, basis = seconds_per_line(db, job)
    in_chunk = 0.0
    chunk_expected = job.chunk_lines * rate
    if job.chunk_started_at is not None and job.chunk_lines:
        in_chunk = max((now - job.chunk_started_at).total_seconds(), 0)
    chunk_part = min(in_chunk / chunk_expected, 0.95) if chunk_expected else 0.0
    done = job.done_lines + job.chunk_lines * chunk_part
    rest_lines = max(job.total_lines - job.done_lines - job.chunk_lines, 0)
    remaining = max(chunk_expected - in_chunk, 0) + rest_lines * rate
    info.update(percent=round(min(done / job.total_lines * 100, 99.0), 1), remaining=int(remaining),
                over=bool(chunk_expected) and in_chunk > chunk_expected, basis=basis)
    return info


def format_duration(seconds: int | None) -> str:
    """초 → '1분 20초' / '45초' / '1시간 5분'"""
    if seconds is None:
        return ""
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}시간 {minutes}분"
    if minutes:
        return f"{minutes}분 {secs}초" if secs else f"{minutes}분"
    return f"{secs}초"


def job_summary(job: ConversionJob | None) -> dict:
    if job is None or not job.summary:
        return {}
    try:
        return json.loads(job.summary)
    except json.JSONDecodeError:
        return {}
