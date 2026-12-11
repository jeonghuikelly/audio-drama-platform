"""AI 작업 (GLOSSARY.md): 변환과 인물표 생성이 함께 쓰는 수명 관리.

- 시작(백그라운드 실행) · 중단 요청 · 사용량 저장 · 실패 기록 · 서버 재시작 때 정리 · 진행률·경과·남은 시간
- 작업 종류마다 다른 것(할 일, DB 열 이름, 안내 문구, 진행 단계)은 Kind 로 넘긴다.
  변환: conversion_service.KIND / 인물표 생성: bible_service.KIND

바깥에서 쓰는 것: Kind · Phase · Context, launch(run), latest, request_cancel, progress, recover_interrupted, summary,
format_duration, 그리고 잠금 규칙표 blocking · active_jobs
"""
import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models.conversion import ACTIVE_STATUSES, JOB_CANCELLING, JOB_FAILED, JOB_RUNNING

logger = logging.getLogger(__name__)

_HISTORY_LIMIT = 10  # 지난 기록에서 속도를 구할 때 보는 최근 기록 수


@dataclass(frozen=True)
class Phase:
    """진행 단계 하나 (변환: 행 / 인물표 생성: 화별 수집 = 글자, 작품 전체 정리 = 화).

    열 이름은 그 작업 표(DB)의 열. done 이 빈 값이면 단계가 한 번에 끝나는 것 (끝나기 전에는 0).
    """
    name: str  # 진행 중인 단계 열(step)에 들어가는 값. 단계가 하나뿐이면 아무 값
    planned: str  # 이번 작업에서 할 단위 수
    done: str | None  # 끝난 단위 수
    ai_units: str  # AI 가 실제로 처리한 단위 수 (캐시 제외)
    ai_seconds: str  # 그 처리에 걸린 시간 (초)
    default_rate: float  # 지난 기록이 없을 때 단위당 초
    min_sample: int  # 이보다 적게 처리한 기록으로는 속도를 정하지 않음
    min_seconds: float = 0.0  # 단계 전체 예상 시간의 최솟값


@dataclass
class Kind:
    """AI 작업 종류 하나의 설명."""
    noun: str  # 화면·로그에 쓰는 말: "변환" / "생성"
    model: type  # DB 표 모델 (ConversionJob / BibleJob)
    thread: str  # 스레드 이름 앞부분
    error: type[Exception]  # 사용자에게 보여 줄 오류 (중단할 작업이 없을 때 등)
    run: Callable  # 할 일: run(db, job, ctx). 끝나면 ctx.finish(...) 를 부른다
    known_errors: tuple[type[Exception], ...]  # 이 오류는 메시지를 그대로 화면에 보여 줌
    failure_message: str  # 그 밖의 오류일 때 화면 메시지
    interrupted_message: str  # 서버 재시작으로 끊긴 작업의 메시지
    cancel_wait: str  # 중단 요청 안내: "현재 구간이 끝나면 멈춥니다"
    no_cancel_message: str  # 중단할 작업이 없을 때
    counter: tuple[str, str, str]  # (끝난 수 열, 전체 수 열, 단위 이름): 'N/M 구간'
    phases: tuple[Phase, ...]
    step: tuple[str | None, str, str]  # 진행 중인 단계: (단계 열 — 하나뿐이면 None, 단위 수 열, 시작 시각 열)
    first_unit: str  # 기본 속도 안내 (조사까지): "첫 구간이" / "첫 화가"

    def __post_init__(self) -> None:
        KINDS.append(self)


KINDS: list[Kind] = []  # 만들어진 종류 (서버 재시작 정리에서 모두 봄)


# ---------------------------------------------------------------- 실행


@dataclass
class Context:
    """할 일(Kind.run)에 넘기는 도구."""
    db: Session
    job: object
    kind: Kind
    finished: bool = field(default=False, init=False)

    def should_stop(self) -> bool:
        """중단 요청이 있었는지. (다른 요청(중단 버튼)이 바꾼 상태를 DB에서 다시 읽는다)"""
        self.db.refresh(self.job)
        return self.job.status == JOB_CANCELLING

    def store_usage(self, usage) -> None:
        job = self.job
        job.input_tokens = usage.input_tokens
        job.output_tokens = usage.output_tokens
        job.cache_write_tokens = usage.cache_write_tokens
        job.cache_read_tokens = usage.cache_read_tokens
        job.cost_usd = round(usage.cost_usd, 4)

    def finish(self, status: str, label: str, usage=None, stats: dict | None = None) -> None:
        """끝 (완료·중단). 사용량·결과 통계를 남기고 commit 한다."""
        job = self.job
        if usage is not None:
            self.store_usage(usage)
        if stats is not None:
            job.summary = json.dumps(stats, ensure_ascii=False)
        job.status = status
        job.current_label = label[:200]
        job.finished_at = datetime.now()
        self.db.commit()
        self.finished = True


def launch(kind: Kind, job_id: int) -> None:
    """백그라운드 스레드에서 실행. (테스트에서는 run 으로 바꿔 끼워 바로 실행한다)"""
    threading.Thread(target=run, args=(kind, job_id), daemon=True, name=f"{kind.thread}-{job_id}").start()


def run(kind: Kind, job_id: int) -> None:
    db = SessionLocal()
    try:
        job = db.get(kind.model, job_id)
        job.status = JOB_RUNNING
        db.commit()
        kind.run(db, job, Context(db, job, kind))
    except Exception as exc:
        db.rollback()
        logger.exception("AI %s 실패: %s job=%s", kind.noun, kind.thread, job_id)
        _mark_failed(db, kind, job_id, str(exc) if isinstance(exc, kind.known_errors) else kind.failure_message)
    finally:
        db.close()


def _mark_failed(db: Session, kind: Kind, job_id: int, message: str) -> None:
    job = db.get(kind.model, job_id)
    if job is None:
        return
    job.status = JOB_FAILED
    job.error = message
    job.finished_at = datetime.now()
    db.commit()


def recover_interrupted() -> None:
    """서버 시작 시: 이전 실행에서 끝나지 못한 작업을 모든 종류에서 실패로 표시. (다시 실행하면 캐시로 이어서 진행)"""
    db = SessionLocal()
    try:
        for kind in KINDS:
            for job in db.scalars(select(kind.model).where(kind.model.status.in_(ACTIVE_STATUSES))).all():
                logger.warning("중단된 AI %s 작업 정리: %s job=%s", kind.noun, kind.thread, job.id)
                _mark_failed(db, kind, job.id, kind.interrupted_message)
    finally:
        db.close()


# ---------------------------------------------------------------- 조회·중단


def kind(name: str) -> Kind:
    """등록된 작업 종류 (Kind.thread 이름: "convert" / "bible")."""
    return next(k for k in KINDS if k.thread == name)


def latest(db: Session, kind: Kind, project_id: int):
    """이 작품의 가장 최근 작업 (변환 기록에서 삭제한 것은 빼고)."""
    query = select(kind.model).where(kind.model.project_id == project_id)
    if hasattr(kind.model, "deleted"):
        query = query.where(kind.model.deleted.is_(False))
    return db.scalars(query.order_by(kind.model.id.desc())).first()


def request_cancel(db: Session, kind: Kind, project_id: int):
    """중단 요청: 진행 중인 구간(단계)이 끝나면 멈춘다. 중단할 작업이 없으면 kind.error."""
    job = latest(db, kind, project_id)
    if job is None or not job.can_cancel:
        raise kind.error(kind.no_cancel_message)
    job.status = JOB_CANCELLING
    job.current_label = f"{job.current_label} — 중단 요청됨 ({kind.cancel_wait})"[:200]
    db.commit()
    logger.info("AI %s 중단 요청: project=%s job=%s", kind.noun, project_id, job.id)
    return job


def summary(job) -> dict:
    """결과 통계 (JSON). 없거나 깨졌으면 빈 dict."""
    if job is None or not job.summary:
        return {}
    try:
        return json.loads(job.summary)
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------- 잠금 규칙표
# 행동 → {작업 종류(Kind.thread): (범위, 막을 때 문구)}. 표에 없는 종류는 그 행동을 막지 않는다.
#   PROJECT: 이 작품에 그 종류의 진행 중인 작업이 하나라도 있으면 막음
#   WORK: 그 작업본(work)에 결과를 넣는 중인 작업이 있을 때만 막음 (다른 작업본은 그대로 편집 가능)
# 변환 기록 삭제는 함께 지울 작업본이 정해진 뒤에 판단하므로 work_binding.delete 에 있다. (active_jobs 를 씀)

PROJECT, WORK = "project", "work"
_SCRIPT_WORK = "이 작업본으로 AI 변환이 진행 중일 때는 저장할 수 없습니다. 변환이 끝난 뒤 다시 저장해 주세요."
_MANUSCRIPT = "AI 작업이 진행 중이라 원고를 교체할 수 없습니다. 작업이 끝난 뒤 다시 시도해 주세요."
RULES: dict[str, dict[str, tuple[str, str]]] = {
    "convert_start": {"convert": (PROJECT, "이미 변환이 진행 중입니다."),
                      "bible": (PROJECT, "인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 변환해 주세요.")},
    "convert_apply": {"convert": (PROJECT, "AI 변환이 진행 중입니다. 변환이 끝난 뒤 반영해 주세요."),
                      "bible": (PROJECT, "인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 반영해 주세요.")},
    "bible_start": {"convert": (PROJECT, "AI 대본 변환이 진행 중입니다. 변환이 끝난 뒤 생성해 주세요."),
                    "bible": (PROJECT, "이미 인물표·장소표를 생성하는 중입니다.")},
    "bible_save": {"bible": (PROJECT, "생성이 진행 중일 때는 저장할 수 없습니다.")},
    "script_save": {"convert": (WORK, _SCRIPT_WORK)},
    "script_rename": {"convert": (WORK, "AI 변환 중에는 배역을 바꿀 수 없습니다.")},
    "script_restore": {"convert": (WORK, "AI 변환 중에는 되돌릴 수 없습니다.")},
    "script_upload": {"convert": (WORK, "AI 변환 중에는 업로드할 수 없습니다.")},  # 미리보기·적용 모두
    "manuscript_replace": {"convert": (PROJECT, _MANUSCRIPT), "bible": (PROJECT, _MANUSCRIPT)},
    "stage_confirm": {"convert": (PROJECT, "AI 변환이 진행 중입니다. 변환이 끝난 뒤 확정해 주세요."),
                      "bible": (PROJECT, "인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 확정해 주세요.")},
    "stage_unconfirm": {"convert": (PROJECT, "AI 변환이 진행 중입니다. 변환이 끝난 뒤 확정을 삭제해 주세요."),
                        "bible": (PROJECT, "인물표·장소표를 생성하는 중입니다. 생성이 끝난 뒤 확정을 삭제해 주세요.")},
    "project_delete": {"convert": (PROJECT, "AI 작업이 진행 중이라 삭제하지 않았습니다."),
                       "bible": (PROJECT, "AI 작업이 진행 중이라 삭제하지 않았습니다.")},
    "project_rerun": {"convert": (PROJECT, "AI 작업이 진행 중이라 재실행하지 않았습니다. 작업이 끝나거나 중단된 뒤 다시 해 주세요."),
                      "bible": (PROJECT, "AI 작업이 진행 중이라 재실행하지 않았습니다. 작업이 끝나거나 중단된 뒤 다시 해 주세요.")},
}


def active_jobs(db: Session, project_id: int) -> list[tuple[Kind, object]]:
    """이 작품에서 진행 중인 AI 작업 (종류, 작업) 목록. 변환 기록에서 지운 것도 포함 (진행 중이면 지워지지 않음)."""
    out = []
    for kind in KINDS:
        m = kind.model
        out += [(kind, job) for job in db.scalars(
            select(m).where(m.project_id == project_id, m.status.in_(ACTIVE_STATUSES)).order_by(m.id))]
    return out


def blocking(db: Session, project_id: int, action: str, work: int | None = None) -> str | None:
    """이 행동을 지금 할 수 없으면 화면에 보여 줄 이유, 할 수 있으면 None. (RULES 참고)"""
    rules = RULES[action]
    for kind, job in active_jobs(db, project_id):
        rule = rules.get(kind.thread)
        if rule is None:
            continue
        scope, message = rule
        if scope == PROJECT or job.work == work:
            return message
    return None


# ---------------------------------------------------------------- 진행 상태


def _rate(db: Session, kind: Kind, job, phase: Phase) -> tuple[float, str]:
    """단위당 초와 그 근거: 이번 작업 → 같은 모델의 지난 작업(최근 10건, 이 단계를 충분히 처리한 것) → 기본값."""
    units, seconds = getattr(job, phase.ai_units), getattr(job, phase.ai_seconds)
    if units >= phase.min_sample:
        return seconds / units, f"이번 {kind.noun} 속도 기준"
    m = kind.model
    rows = db.execute(
        select(getattr(m, phase.ai_seconds), getattr(m, phase.ai_units))
        .where(m.model == job.model, m.id != job.id, getattr(m, phase.ai_units) >= phase.min_sample)
        .order_by(m.id.desc()).limit(_HISTORY_LIMIT)
    ).all()
    if rows:
        return sum(r[0] for r in rows) / sum(r[1] for r in rows), f"지난 {kind.noun} {len(rows)}건 속도 기준"
    return phase.default_rate, f"기본 속도 기준 ({kind.first_unit} 끝나면 더 정확해집니다)"


def progress(db: Session, kind: Kind, job, now: datetime | None = None) -> dict:
    """진행률(%)·경과·남은 예상 시간.

    단계마다 예상 시간 = max(할 단위 × 단위당 초, 최솟값). 진행률 = 끝난 시간 / 전체 예상 시간.
    진행 중인 단계는 예상 시간에 맞춰 채우되 끝나기 전에는 95% 까지, 전체는 99% 까지.
    남은 시간 = (진행 중인 단계의 남은 예상 시간) + (그 단계의 아직 시작 안 한 단위) + (뒤 단계들)
    """
    now = now or datetime.now()
    end = job.finished_at if job.finished_at and not job.is_active else now
    elapsed = max((end - job.created_at).total_seconds(), 0) if job.created_at else 0
    done_attr, total_attr, unit = kind.counter
    done_n, total_n = getattr(job, done_attr), getattr(job, total_attr)
    info = {"active": job.is_active, "status": job.status, "status_label": job.status_label, "seq": job.seq,
            "percent": job.progress_percent, "elapsed": int(elapsed), "remaining": None, "over": False,
            "basis": "", "cost": round(job.cost_usd, 3),
            "label_text": f"{done_n}/{total_n or '?'} {unit} · {job.current_label or '준비 중'}"}
    if not job.is_active or not getattr(job, kind.phases[0].planned):
        return info  # 끝났거나, 아직 준비 중 (계획 전)

    rates = [_rate(db, kind, job, p) for p in kind.phases]
    basis = rates[0][1]
    expected = [max(getattr(job, p.planned) * r, p.min_seconds) for p, (r, _) in zip(kind.phases, rates)]
    done_units = [getattr(job, p.done) if p.done else 0 for p in kind.phases]

    step_attr, units_attr, started_attr = kind.step
    step_name = getattr(job, step_attr) if step_attr else kind.phases[0].name
    step_units, started = getattr(job, units_attr), getattr(job, started_attr)
    names = [p.name for p in kind.phases]
    if step_name in names and step_units:
        k = names.index(step_name)
    else:  # 진행 중인 단계 없음 → 아직 끝나지 않은 첫 단계
        step_units = 0
        k = next((i for i, p in enumerate(kind.phases) if done_units[i] < getattr(job, p.planned)), len(names) - 1)
    rate_k, phase_k = rates[k][0], kind.phases[k]
    step_expected = max(step_units * rate_k, phase_k.min_seconds) if step_units else 0.0
    in_step = max((now - started).total_seconds(), 0) if started is not None and step_units else 0.0
    part = min(in_step / step_expected, 0.95) if step_expected else 0.0

    done_time = sum(expected[:k]) + done_units[k] * rate_k + step_expected * part
    rest = max(expected[k] - done_units[k] * rate_k - step_expected, 0) + sum(expected[k + 1:])
    total_expected = sum(expected)
    info.update(percent=round(min(done_time / total_expected * 100, 99.0), 1) if total_expected else 0,
                remaining=int(max(step_expected - in_step, 0) + rest),
                over=bool(step_expected) and in_step > step_expected, basis=basis)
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
