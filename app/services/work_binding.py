"""작업본 묶임: 변환 ↔ 작업본 연결의 기록·조회·삭제를 맡는 한 곳.

묶임 규칙 (GLOSSARY.md '작업본 묶임')
- 변환은 결과가 반영된 작업본, 그리고 넣으려던 작업본(job.work)과 묶인다.
- 기록을 지우면 결과가 들어간 작업본을 통째로 지우고, 그 작업본에 묶인 다른 변환 기록도 함께 지운다. (끝까지 따라감)
- 결과가 없는 변환(실패·중단)은 지워도 작업본을 끌고 가지 않는다.

연결은 work_bindings 표에 (작업본, 버전, DB 작업 id) 로 기록한다. 버전 메모의 'AI 변환 #N' 은 화면 표시용 글자다.
(예전 기록은 서버 시작 때 migrate_notes 가 메모를 읽어 표로 한 번 옮긴다)

바깥에서 쓰는 것: bind_result, view, delete, purge_orphans, migrate_notes, forget_project
(+ 화면 표시 도우미 seq_label, range_label)
"""
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.conversion import ConversionJob
from app.models.project import STATUS_CONVERTED, STATUS_UPLOADED, Project
from app.models.script import Script
from app.models.script_version import SOURCE_AI, ScriptVersion
from app.models.work_binding import WorkBinding
from app.services import ai_job, file_service, job_numbering, script_store

logger = logging.getLogger(__name__)


class WorkBindingError(Exception):
    """묶인 기록·작업본을 지울 수 없는 이유 (사용자에게 표시)."""


# ---------------------------------------------------------------- 화면 표시 도우미


def seq_label(seqs: list[int]) -> str:
    """변환 순번 표시: [1, 3] → '#1, #3'"""
    return ", ".join(f"#{s}" for s in seqs)


def range_label(episode_from: int, episode_to: int) -> str:
    """변환 범위: (1, 2) → '1~2화', (3, 3) → '3화'"""
    return f"{episode_from}화" if episode_from == episode_to else f"{episode_from}~{episode_to}화"


# ---------------------------------------------------------------- 기록

KIND_CONVERT = "convert"  # 변환이 끝나 고른 작업본에 들어감
KIND_PARTIAL = "partial"  # 중단된 변환의 중단 전까지 결과
KIND_APPLY = "apply"  # 변환 기록에서 [반영] (여러 개를 한 버전으로)
KIND_MIGRATE = "migrate"  # 예전 형식 결과를 작업본으로 옮김


def _note(kind: str, seqs: list[int], titles: list[str]) -> str:
    joined = ", ".join(titles)
    if kind == KIND_APPLY:
        return f"AI 변환 {seq_label(seqs)} 결과 반영 ({joined})"
    if kind == KIND_MIGRATE:
        return f"AI 변환 {seq_label(seqs)} 결과 (이전 버전에서 이관)"
    note = f"AI 변환 {seq_label(seqs)} ({joined})"
    return note + " — 중단 전까지" if kind == KIND_PARTIAL else note


def bind_result(db: Session, project_id: int, work: int, script: Script, order_titles: list[str],
                characters: dict, jobs: list[ConversionJob], kind: str) -> ScriptVersion | None:
    """변환 결과를 작업본에 반영하고 새 버전과 묶임을 함께 남긴다. 반영할 화가 없으면 None.

    jobs: 결과를 넣는 변환 (오래된 것부터). 같은 화는 script 에 이미 나중 결과로 정리돼 있어야 한다.
    """
    note = _note(kind, [j.seq for j in jobs], [e.title for e in script.episodes])
    version = script_store.merge_ai_result(db, project_id, script, order_titles, characters, note=note, work=work)
    if version is None:
        return None
    for job in jobs:
        db.add(WorkBinding(project_id=project_id, work=work, version=version.version, conversion_job_id=job.id))
    db.commit()
    return version


# ---------------------------------------------------------------- 조회


@dataclass
class Bindings:
    """작품 상세·검증 화면에 쓰는 묶임 정보. (지우지 않은 변환 기록, 지금 있는 작업본만, 변환은 화면 순번)"""
    sources: dict[int, list[dict]] = field(default_factory=dict)  # 작업본 → 결과가 들어간 변환 [{seq, range}]
    versions: dict[int, dict[int, str]] = field(default_factory=dict)  # 작업본 → {버전 → '#1, #3'}
    job_works: dict[int, list[int]] = field(default_factory=dict)  # 변환 → 결과가 들어간 작업본
    groups: dict[int, dict] = field(default_factory=dict)  # 변환 → 지우면 함께 지워질 {jobs, works}

    def reflected(self, seq: int, work: int) -> bool:
        """변환 #seq 결과가 작업본 work 에 들어갔는지."""
        return work in self.job_works.get(seq, [])


@dataclass
class _Graph:
    jobs: dict[int, ConversionJob]  # DB 작업 id → 지우지 않은 변환 기록
    works: set[int]  # 지금 있는 작업본
    rows: list[WorkBinding]  # 이 작품의 묶임 (지운 변환을 가리키는 예전 행 포함)

    def results_in(self) -> dict[int, set[int]]:
        """DB 작업 id → 결과가 들어간 (지금 있는) 작업본"""
        out: dict[int, set[int]] = {}
        for r in self.rows:
            if r.conversion_job_id in self.jobs and r.work in self.works:
                out.setdefault(r.conversion_job_id, set()).add(r.work)
        return out

    def bound_to(self) -> dict[int, set[int]]:
        """작업본 → 묶인 DB 작업 id (결과가 들어간 것 + 그 작업본에 넣으려던 것)"""
        out: dict[int, set[int]] = {w: set() for w in self.works}
        for job_id, works in self.results_in().items():
            for w in works:
                out[w].add(job_id)
        for job in self.jobs.values():
            if job.work in self.works:
                out[job.work].add(job.id)
        return out

    def cascade(self, job_ids: set[int]) -> tuple[set[int], set[int]]:
        """고른 변환 → 결과가 들어간 작업본 → 그 작업본의 다른 변환 → … 끝까지. 반환: (DB 작업 id, 작업본)"""
        results, bound = self.results_in(), self.bound_to()
        jobs, works, queue = set(job_ids), set(), list(job_ids)
        while queue:
            for w in results.get(queue.pop(), ()):
                if w in works:
                    continue
                works.add(w)
                for other in bound[w] - jobs:
                    jobs.add(other)
                    queue.append(other)
        return jobs, works


def _graph(db: Session, project_id: int) -> _Graph:
    jobs = {j.id: j for j in db.scalars(select(ConversionJob).where(
        ConversionJob.project_id == project_id, ConversionJob.deleted.is_(False)))}
    rows = list(db.scalars(select(WorkBinding).where(WorkBinding.project_id == project_id)
                           .order_by(WorkBinding.work, WorkBinding.version, WorkBinding.id)))
    return _Graph(jobs=jobs, works=set(script_store.list_works(project_id)), rows=rows)


def view(db: Session, project_id: int) -> Bindings:
    g = _graph(db, project_id)
    out = Bindings()
    by_version: dict[tuple[int, int], list[int]] = {}
    for r in g.rows:
        job = g.jobs.get(r.conversion_job_id)
        if job is not None and r.work in g.works:
            by_version.setdefault((r.work, r.version), []).append(job.seq)
    for (work, version), seqs in by_version.items():
        out.versions.setdefault(work, {})[version] = seq_label(seqs)
    by_seq = {j.seq: j for j in g.jobs.values()}
    for work in sorted(g.works):
        seqs = sorted({s for (w, _), ss in by_version.items() if w == work for s in ss})
        if seqs:
            out.sources[work] = [{"seq": s, "range": range_label(by_seq[s].episode_from, by_seq[s].episode_to)}
                                 for s in seqs]
    results = g.results_in()
    for job in sorted(g.jobs.values(), key=lambda j: j.seq):
        out.job_works[job.seq] = sorted(results.get(job.id, ()))
        jobs, works = g.cascade({job.id})
        out.groups[job.seq] = {"jobs": sorted(g.jobs[j].seq for j in jobs), "works": sorted(works)}
    return out


# ---------------------------------------------------------------- 삭제


@dataclass
class JobDeleteResult:
    deleted: list[int] = field(default_factory=list)  # 지운 변환 순번 (함께 지운 것 포함)
    extra: list[int] = field(default_factory=list)  # 고르지 않았지만 같은 작업본이라 함께 지운 순번
    works: list[int] = field(default_factory=list)  # 함께 지운 작업본 번호
    busy: list[int] = field(default_factory=list)  # 진행 중이라 남긴 순번 (고른 것 중)


def delete(db: Session, project: Project, seqs: list[int]) -> JobDeleteResult:
    """고른 변환 기록을 지운다. 묶인 작업본(모든 버전·직접 수정한 내용 포함)과 그 작업본의 다른 기록도 함께.

    - 저장된 AI 결과 파일(job{id}.json)은 지우고, AI 캐시(conversion/cache, 다시 변환할 때 비용 절약)는 남긴다.
    - DB 행은 지우지 않고 '삭제됨'으로 표시한다. (속도 계산용 기록 보존)
    - 고른 변환이 진행 중이면 그것만 남긴다. 함께 지울 작업본을 진행 중인 AI 작업이 쓰고 있으면 아무것도 지우지 않는다.
    """
    g = _graph(db, project.id)
    selected = sorted((j for j in g.jobs.values() if j.seq in set(seqs)), key=lambda j: j.id)
    result = JobDeleteResult(busy=[j.seq for j in selected if j.is_active])
    chosen = {j.id for j in selected if not j.is_active}
    if not chosen:
        return result
    job_ids, works = g.cascade(chosen)
    rows = sorted((g.jobs[i] for i in job_ids), key=lambda j: j.id)
    if blocking := [j.seq for j in rows if j.is_active]:
        raise WorkBindingError(
            f"진행 중인 변환 {seq_label(blocking)} 이(가) 함께 지울 작업본({', '.join(map(str, sorted(works)))})을 쓰고 있어 "
            "삭제하지 않았습니다. 변환이 끝나거나 중단된 뒤 다시 시도해 주세요."
        )
    from app.services import bible_service  # 순환 import 방지 (bible_service → conversion_service → 이 module)
    bible_job = ai_job.latest(db, bible_service.KIND, project.id)
    if bible_job is not None and bible_job.is_active and works and (bible_job.work == 0 or bible_job.work in works):
        raise WorkBindingError(
            "인물표·장소표를 생성하는 중이라 작업본을 삭제하지 않았습니다. 생성이 끝난 뒤 다시 시도해 주세요."
        )
    _remove(db, project, works, rows)
    picked = {g.jobs[i].seq for i in chosen}
    result.deleted = sorted(j.seq for j in rows)
    result.extra = sorted(set(result.deleted) - picked)
    result.works = sorted(works)
    logger.info("변환 기록 삭제: project=%s 변환 %s (함께 %s) 작업본 %s (진행 중이라 남김 %s)",
                project.id, seq_label(sorted(picked)), seq_label(result.extra) or "-", result.works, result.busy)
    return result


def purge_orphans() -> None:
    """변환 기록을 모두 지운 작업본을 정리한다. (서버 시작 시)

    결과가 들어간 변환이 있었는데 그 기록이 모두 삭제된 작업본만 지운다.
    (변환 없이 만든 작업본은 건드리지 않음. 그 작업본에 넣으려던 실패 기록도 함께 지움)
    """
    db = SessionLocal()
    try:
        for project in db.scalars(select(Project)).all():
            g = _graph(db, project.id)
            if not g.works:
                continue
            linked: dict[int, set[int]] = {}
            for r in g.rows:
                linked.setdefault(r.work, set()).add(r.conversion_job_id)
            orphans = {w for w in g.works
                       if linked.get(w) and not linked[w] & g.jobs.keys()
                       and not any(j.is_active and j.work == w for j in g.jobs.values())}
            if not orphans:
                continue
            jobs = [j for j in g.jobs.values() if j.work in orphans]
            try:
                _remove(db, project, orphans, jobs)
            except Exception:
                logger.exception("기록을 지운 작업본 정리 실패: project=%s 작업본 %s", project.id, sorted(orphans))
                continue
            logger.info("기록을 모두 지운 작업본 정리: project=%s 작업본 %s (함께 지운 기록 %s)",
                        project.id, sorted(orphans), seq_label(sorted(j.seq for j in jobs)) or "-")
    finally:
        db.close()


def forget_project(db: Session, project_id: int) -> None:
    """작품을 지울 때 그 작품의 묶임 기록을 지운다. (commit 은 부르는 쪽에서)"""
    db.execute(sql_delete(WorkBinding).where(WorkBinding.project_id == project_id))


def _remove(db: Session, project: Project, works: set[int], jobs: list[ConversionJob]) -> None:
    """작업본(폴더·버전·묶임)과 변환 기록(결과 파일)을 함께 지운다. 작업본 폴더를 먼저 옮겨 두고, DB 가 실패하면 되돌린다."""
    moved: dict[int, Path | None] = {}
    try:
        for work in sorted(works):
            moved[work] = _detach_work(project.id, work)
    except OSError as exc:
        for work, path in moved.items():
            _restore_work(project.id, work, path)
        raise WorkBindingError(
            "작업본 파일이 다른 프로그램에서 열려 있어 삭제하지 못했습니다. 닫은 뒤 다시 시도해 주세요."
        ) from exc
    result_files = []
    try:
        for work in works:
            for model in (ScriptVersion, WorkBinding):
                db.execute(sql_delete(model).where(model.project_id == project.id, model.work == work))
        for job in jobs:
            if job.result_filename:
                result_files.append(file_service.conversion_dir(project.id) / job.result_filename)
                job.result_filename = None
            job.deleted = True  # 행은 남김 (속도 계산용). 번호는 남은 마지막 번호 + 1 로 다시 쓴다
        if not script_store.list_works(project.id) and project.status == STATUS_CONVERTED:
            project.status = STATUS_UPLOADED
        db.commit()
    except Exception:
        db.rollback()
        for work, path in moved.items():
            _restore_work(project.id, work, path)
        raise
    for path in moved.values():
        file_service.purge_dir(path)
    for path in result_files:
        path.unlink(missing_ok=True)


def _detach_work(project_id: int, work: int) -> Path | None:
    """작업본 폴더를 삭제 대기 이름으로 옮긴다. (작업본 목록에서 바로 빠짐) 폴더가 없으면 None.

    파일이 다른 프로그램에서 열려 있으면 (Windows) OSError 가 나고, 이때는 아무것도 바뀌지 않는다.
    """
    source = script_store.script_dir(project_id, work)
    if not source.exists():
        return None
    target = source.with_name(f"{file_service.DELETING_PREFIX}{source.name}-{uuid.uuid4().hex[:8]}")
    source.rename(target)
    return target


def _restore_work(project_id: int, work: int, moved: Path | None) -> None:
    """DB 정리가 실패했을 때 옮겨 둔 작업본 폴더를 되돌린다."""
    if moved is not None:
        moved.rename(script_store.script_dir(project_id, work))


# ---------------------------------------------------------------- 예전 기록 옮기기

# 표가 생기기 전 버전 메모: "AI 변환 #3 (1. E급 헌터)", "AI 변환 #1, #3 결과 반영 (…)" 등
_AI_NOTE = re.compile(r"^AI 변환 (#\d+(?:, #\d+)*)")


def migrate_notes() -> None:
    """묶임이 없는 예전 AI 버전의 메모('AI 변환 #N')를 읽어 묶임 표로 옮긴다. (서버 시작 시, 메모 글자는 그대로)

    - 옮길 것이 있을 때만 먼저 DB 를 data/app-backup-{날짜시각}.db 로 복사한다. 옮길 것이 없으면 아무것도 하지 않는다.
    - 같은 순번이 여럿이면(기록 삭제 후 번호를 다시 씀) 지우지 않은 기록, 없으면 가장 최근에 지운 기록으로 잇는다.
    - job_numbering.number_existing_jobs (더 예전 메모 형식 고치기) 다음, purge_orphans 앞에 불러야 한다.
    """
    db = SessionLocal()
    try:
        bound = {(r.project_id, r.work, r.version) for r in db.scalars(select(WorkBinding))}
        pending: list[tuple[ScriptVersion, list[int]]] = []
        for v in db.scalars(select(ScriptVersion).where(ScriptVersion.source == SOURCE_AI)
                            .order_by(ScriptVersion.id)):
            match = _AI_NOTE.match(v.note or "")
            if match and (v.project_id, v.work, v.version) not in bound:
                pending.append((v, [int(n) for n in re.findall(r"\d+", match.group(1))]))
        if not pending:
            return
        rows = []
        for v, seqs in pending:
            for seq in seqs:
                job = _job_for_seq(db, v.project_id, seq)
                if job is not None:
                    rows.append(WorkBinding(project_id=v.project_id, work=v.work, version=v.version,
                                            conversion_job_id=job.id))
        if not rows:
            return
        backup = job_numbering.backup_database()
        db.add_all(rows)
        db.commit()
        logger.info("버전 메모의 변환 연결을 묶임 표로 옮김: %d건 (버전 %d개, 바꾸기 전 DB 백업: %s)",
                    len(rows), len({id(v) for v, _ in pending}), backup)
    except Exception:
        db.rollback()
        logger.exception("버전 메모 → 묶임 표 옮기기 중 오류 (기존 기록은 바뀌지 않음)")
    finally:
        db.close()


def _job_for_seq(db: Session, project_id: int, seq: int) -> ConversionJob | None:
    candidates = list(db.scalars(select(ConversionJob).where(
        ConversionJob.project_id == project_id, ConversionJob.seq == seq).order_by(ConversionJob.id.desc())))
    live = [j for j in candidates if not j.deleted]
    return (live or candidates or [None])[0]
