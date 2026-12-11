"""작품 관련 화면(대시보드·선택 삭제, 등록, 상세) 라우터."""
import logging
from urllib.parse import quote, urlencode
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app import config
from app.database import get_db
from app.models.script_version import STAGES
from app.services import (
    ai_job,
    audiobook_service,
    bible_service,
    conversion_service,
    file_service,
    llm,
    project_service,
    script_service,
    script_store,
    stage_service,
    work_binding,
)
from app.services.conversion_service import ConversionStartError
from app.services.docx_parser import ManuscriptParseError
from app.services.file_service import FileValidationError
from app.services.project_service import ProjectValidationError

logger = logging.getLogger(__name__)

router = APIRouter()
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))
templates.env.globals["APP_NAME"] = config.APP_NAME
templates.env.globals["MAX_UPLOAD_SIZE_MB"] = config.MAX_UPLOAD_SIZE_MB
templates.env.globals["MAX_SOURCE_SIZE_MB"] = config.MAX_SOURCE_SIZE_MB
templates.env.globals["SPLIT_SIZE_MB"] = config.SPLIT_SIZE_MB
templates.env.globals["bible_kind"] = stage_service.bible_kind
templates.env.globals["TITLE_MAX_LENGTH"] = config.TITLE_MAX_LENGTH
templates.env.globals["DESCRIPTION_MAX_LENGTH"] = config.DESCRIPTION_MAX_LENGTH


def _format_size(size: int | None) -> str:
    if size is None:
        return "-"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / 1024 / 1024:.2f} MB"


templates.env.filters["filesize"] = _format_size


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    return _render_dashboard(request, db)


def _render_dashboard(request: Request, db: Session, error: str | None = None, status_code: int = 200):
    projects = project_service.list_projects(db)
    statuses = {p.id: project_service.status(db, p) for p in projects}  # 작품 상태 (계산값)
    # 재실행 확인창에 쓰는 확정 차수 (오디오드라마만): 작품 id → '1차, 2차'
    confirmed = {p.id: ", ".join(stage_service.label(s) for s in stage_service.confirmed_stages(db, p.id))
                 for p in projects if not p.is_audiobook}
    return templates.TemplateResponse(request, "dashboard.html",
                                      {"projects": projects, "statuses": statuses, "confirmed": confirmed,
                                       "status_label": project_service.status_label, "notice": _delete_notice(request),
                                       "error": error},
                                      status_code=status_code)


@router.post("/projects/rerun", response_class=HTMLResponse)
def rerun_project(request: Request, project_ids: list[int] = Form(default=[]), rerun_confirmed: str = Form(""),
                  db: Session = Depends(get_db)):
    """작품 목록에서 체크한 오디오드라마 작품 하나를 원고 분석부터 다시 (project_service.rerun)."""
    if len(project_ids) != 1:
        return _render_dashboard(request, db, error="재실행은 오디오드라마 작품을 하나만 선택해 주세요.", status_code=400)
    project = project_service.get_project(db, project_ids[0])
    if project is None:
        return _render_dashboard(request, db, error="선택한 작품을 찾을 수 없습니다.", status_code=404)
    try:
        result = project_service.rerun(db, project, allow_confirmed=rerun_confirmed == "1")
    except project_service.RerunError as exc:
        logger.warning("재실행 안 함: project=%s: %s", project.id, exc)
        return _render_dashboard(request, db, error=f"'{project.title}': {exc}", status_code=400)
    except Exception:
        logger.exception("재실행 중 오류: project=%s", project.id)
        return _render_dashboard(request, db, error="재실행 중 오류가 발생했습니다. (logs/app.log 참고)", status_code=500)
    query = urlencode({"rerun": 1, "works": result.works, "jobs": result.jobs, "stages": ", ".join(result.confirmed)})
    return RedirectResponse(url=f"/projects/{project.id}?{query}", status_code=303)


def _delete_notice(request: Request) -> dict:
    """삭제 결과 안내. (삭제 후 목록 주소의 ?deleted=2&busy=1 … 로 전달)"""
    notice = {}
    for key in ("deleted", "busy", "failed", "missing", "confirmed"):
        try:
            notice[key] = max(0, int(request.query_params.get(key, "0")))
        except ValueError:
            notice[key] = 0
    notice["none"] = request.query_params.get("none") == "1"
    notice["error"] = request.query_params.get("error") == "1"
    return notice


@router.post("/projects/delete")
def delete_projects(project_ids: list[int] = Form(default=[]), allow_confirmed: str = Form(""),
                    db: Session = Depends(get_db)):
    """작품 목록에서 체크한 작품과 관련 정보를 모두 삭제한다.

    결과는 목록으로 돌아가서 보여준다. (새로고침해도 삭제 요청이 다시 가지 않도록 이동)
    """
    if not project_ids:
        return RedirectResponse(url="/?none=1", status_code=303)
    try:
        result = project_service.delete_projects(db, project_ids, allow_confirmed=allow_confirmed == "1")
    except Exception:
        logger.exception("작품 삭제 중 오류: ids=%s", project_ids)
        return RedirectResponse(url="/?error=1", status_code=303)
    counts = {"deleted": len(result.deleted), "busy": len(result.busy),
              "failed": len(result.failed), "missing": result.missing, "confirmed": len(result.confirmed)}
    query = urlencode({k: v for k, v in counts.items() if v})
    return RedirectResponse(url=f"/?{query}", status_code=303)


@router.get("/projects/new", response_class=HTMLResponse)
def new_project_form(request: Request):
    return templates.TemplateResponse(
        request, "project_new.html", {"error": None, "form": _new_form()}
    )


def _new_form(title="", description="", project_type="drama", book_number="", narrator="", worker="") -> dict:
    return {"title": title, "description": description, "project_type": project_type,
            "book_number": book_number, "narrator": narrator, "worker": worker}


@router.post("/projects", response_class=HTMLResponse)
def create_project(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    project_type: str = Form("drama"),
    book_number: str = Form(""),
    narrator: str = Form(""),
    worker: str = Form(""),
    manuscript: UploadFile | None = File(None),
    manuscript_pdf: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    filename = manuscript.filename if manuscript else None
    file_obj = manuscript.file if manuscript else None
    pdf_name = manuscript_pdf.filename if manuscript_pdf else None
    form = _new_form(title, description, project_type, book_number, narrator, worker)
    try:
        project = project_service.create_project(db, title, description, file_obj, filename, project_type,
                                                 book_number, narrator, worker,
                                                 pdf_obj=manuscript_pdf.file if manuscript_pdf else None,
                                                 pdf_filename=pdf_name)
    except (ProjectValidationError, FileValidationError) as exc:
        logger.warning("작품 등록 실패 (입력 오류): %s / title=%r, file=%r, pdf=%r", exc, title, filename, pdf_name)
        return templates.TemplateResponse(
            request,
            "project_new.html",
            {"error": str(exc), "form": form},
            status_code=400,
        )
    except Exception:
        logger.exception("작품 등록 중 서버 오류: title=%r, file=%r", title, filename)
        return templates.TemplateResponse(
            request,
            "project_new.html",
            {
                "error": "서버 오류로 등록하지 못했습니다. 잠시 후 다시 시도해 주세요. (logs/app.log 참고)",
                "form": form,
            },
            status_code=500,
        )
    finally:
        for upload in (manuscript, manuscript_pdf):
            if upload:
                upload.file.close()

    # 등록 후 새로고침 시 중복 등록되지 않도록 상세 화면으로 이동 (PRG 패턴)
    return RedirectResponse(url=f"/projects/{project.id}?created=1", status_code=303)


def _analyze_safely(project):
    """원고 분석 결과와 오류 메시지를 돌려준다. (상세 화면은 분석이 실패해도 열려야 함)"""
    if project.is_audiobook or not file_service.file_exists(project.id, project.stored_filename):
        return None, None
    try:
        return script_service.analyze(project), None
    except ManuscriptParseError as exc:
        return None, str(exc)
    except Exception:
        logger.exception("원고 분석 중 오류: project=%s", project.id)
        return None, "원고를 분석하지 못했습니다. (logs/app.log 참고)"


def _rerun_notice(request: Request) -> dict | None:
    """재실행 결과 안내. (재실행 뒤 상세 주소의 ?rerun=1&works=2&jobs=3&stages=1차 로 전달)"""
    q = request.query_params
    if q.get("rerun") != "1":
        return None
    counts = {}
    for key in ("works", "jobs"):
        try:
            counts[key] = max(0, int(q.get(key, "0")))
        except ValueError:
            counts[key] = 0
    return {**counts, "stages": q.get("stages", "")[:50]}


def _render_detail(
    request: Request,
    project,
    error: str | None = None,
    status_code: int = 200,
    edit_form: dict | None = None,
    db: Session | None = None,
):
    analysis, analysis_error = _analyze_safely(project)
    status = project_service.status(db, project) if db is not None else None
    job = None
    works, jobs = [], []
    bindings = work_binding.Bindings()
    if db is not None:
        job = ai_job.latest(db, conversion_service.KIND, project.id)
        works = script_store.work_cards(db, project.id)
        bindings = work_binding.view(db, project.id)
        jobs = [{"job": j, "stats": ai_job.summary(j),
                 "can_apply": conversion_service.has_result(project.id, j)}
                for j in conversion_service.list_jobs(db, project.id)]
    audiobook = None
    audiobook_error = None
    if project.is_audiobook and file_service.file_exists(project.id, project.stored_filename):
        try:
            audiobook = audiobook_service.summary(audiobook_service.ensure_book(project))
        except audiobook_service.AudiobookError as exc:
            audiobook_error = str(exc)
        except Exception:
            logger.exception("오디오북 대본 만들기 실패: project=%s", project.id)
            audiobook_error = "오디오북 대본을 만들지 못했습니다. (logs/app.log 참고)"
    bible_job = ai_job.latest(db, bible_service.KIND, project.id) if db is not None else None
    stages = stage_service.view(db, project.id) if db is not None and not project.is_audiobook else None
    bibles = _bible_rows(db, project, [e.title for e in analysis.episodes] if analysis else []) if stages else []
    return templates.TemplateResponse(
        request,
        "project_detail.html",
        {
            "project": project,
            "file_size": file_service.get_file_size(project.id, project.stored_filename),
            "file_exists": file_service.file_exists(project.id, project.stored_filename),
            "parts": project_service.parts(db, project.id) if db is not None else [],
            "created": request.query_params.get("created") == "1",
            "uploaded": request.query_params.get("uploaded") == "1",
            "replaced": request.query_params.get("replaced") == "1",
            "rerun": _rerun_notice(request),
            "error": error,
            "analysis": analysis,
            "analysis_error": analysis_error,
            "updated": request.query_params.get("updated") == "1",
            # 수정 폼: 오류가 났을 때는 입력값을 유지한 채 폼을 열어 둔다
            "edit_open": edit_form is not None,
            "edit_form": edit_form or {"title": project.title, "description": project.description,
                                       "project_type": project.project_type, "book_number": project.book_number,
                                       "narrator": project.narrator, "worker": project.worker},
            "type_locked": db is not None and project_service.type_locked(db, project),
            "status": status,  # 작품 상태 (계산값): project_service.status
            "status_label": project_service.status_label,
            "audiobook": audiobook,
            "audiobook_error": audiobook_error,
            "job": job,
            "job_summary": ai_job.summary(job),
            "job_progress": ai_job.progress(db, conversion_service.KIND, job) if job is not None and job.is_active else None,
            "fmt_duration": ai_job.format_duration,
            "works": works,  # 작업본마다: 요약, 지금 내용이 어느 버전인지, 최근 버전 (script_store.work_cards)
            "work_numbers": [c["work"] for c in works],
            "edited_works": [c for c in works if c["edited_titles"]],  # 직접 수정한 화가 있는 작업본
            "next_work": script_store.next_work(project.id),
            # 작업본 묶임 (work_binding.Bindings): sources 작업본 → 반영된 변환 [{seq, range}], versions 작업본 → {버전 → '#1, #3'},
            # job_works 변환 → 결과가 들어간 작업본, groups 변환 → 지우면 함께 지워질 {jobs, works}
            "bindings": bindings,
            "range_label": work_binding.range_label,
            "jobs": jobs,  # 변환 기록 (최근 것부터): 작업, 통계, 반영 가능 여부
            "notices": _conversion_notices(request),  # 반영·기록 삭제 결과 안내
            "stages": stages,  # 차수 칸: 지금 차수, 확정 기록, 확정할 수 있는 차수·체크리스트 (stage_service.view)
            "stage_notices": _stage_notices(request),
            "stage_label": stage_service.label,
            "bibles": bibles,  # 차수마다 인물표 (있거나 확정한 차수): _bible_rows
            "bible_stages": [b for b in bibles if b["confirmed"]],  # 생성할 수 있는 차수
            "bible_job": bible_job,
            "bible_job_summary": ai_job.summary(bible_job),
            "bible_progress": ai_job.progress(db, bible_service.KIND, bible_job) if bible_job is not None and bible_job.is_active else None,
            "backend_problem": llm.problem(),
            "ai": llm.info(),
            "speaker_threshold": config.SPEAKER_CONFIDENCE_THRESHOLD,
        },
        status_code=status_code,
    )


def _bible_rows(db: Session, project, order: list[str]) -> list[dict]:
    """인물표 칸: 초안(1차)·최종(4차). 확정했으면 기준 대본(확정 버전) 요약과 '다시 확정됨' 여부."""
    have = set(bible_service.stages_with_bible(project.id))
    confirmed = set(stage_service.confirmed_stages(db, project.id))
    default = stage_service.default_bible_stage(db, project.id)
    rows = []
    for stage in stage_service.BIBLE_KINDS:
        bible = bible_service.load_bible(project.id, stage) if stage in have else None
        combined = bible_service.stage_script(db, project, stage, order) if stage in confirmed else None
        rows.append({
            "stage": stage, "label": stage_service.label(stage), "kind": stage_service.bible_kind(stage),
            "basis": stage_service.bible_basis(stage), "confirmed": stage in confirmed, "default": stage == default,
            "summary": bible_service.bible_summary(bible),
            "source": bible_service.source_summary(combined),  # 대상 화 수, 작업본별로 가져온 화
            "outdated": bible_service.is_outdated(db, project.id, stage, bible),  # 만든 뒤 그 차수를 다시 확정함
        })
    return rows


def _stage_notices(request: Request) -> list[tuple[str, str]]:
    """차수 확정 결과 안내 (?confirmed=1&works=1,2&review=3), 확정 삭제 결과 안내 (?unconfirmed=2&versions=2&bible=1)."""
    q = request.query_params
    removed = q.get("unconfirmed", "")
    if removed in STAGES:
        versions = q.get("versions", "0")
        text = (f"{stage_service.label(removed)} 확정을 삭제했습니다."
                f" (확정 버전 {int(versions) if versions.isdigit() else 0}개 삭제, 작업본 지금 내용은 그대로)")
        if q.get("bible") == "1":
            text += f" {stage_service.label(removed)} 인물표({stage_service.bible_kind(removed)})도 삭제했습니다."
        return [("success", text)]
    stage = q.get("confirmed", "")
    if stage not in STAGES:
        return []
    works = _seq_param(request, "works")
    notices = [("success", f"{stage_service.label(stage)} 확정: 작업본 {', '.join(map(str, works))}의 지금 내용을"
                           f" '{stage_service.label(stage)} 확정' 버전으로 저장했습니다.")]
    review = q.get("review", "0")
    if review.isdigit() and int(review):
        notices.append(("warn", f"검토 필요 표시가 {int(review)}행 남은 채로 확정했습니다. 필요하면 고친 뒤 다시 확정할 수 있습니다."))
    return notices


def _seq_param(request: Request, key: str) -> list[int]:
    """주소의 변환 순번 목록 (?applied=1,3 → [1, 3]). 형식이 틀리면 빈 목록."""
    raw = request.query_params.get(key, "")
    parts = raw.split(",") if raw else []
    return [int(p) for p in parts] if parts and all(p.isdigit() for p in parts) else []


def _conversion_notices(request: Request) -> list[tuple[str, str]]:
    """변환 기록 반영·삭제 결과 안내: [(종류 success/warn, 문구), …]"""
    q = request.query_params
    label = work_binding.seq_label
    notices = []
    applied = _seq_param(request, "applied")
    if applied and q.get("work", "").isdigit() and q.get("v", "").isdigit():
        notices.append(("success", f"변환 {label(applied)} 결과를 작업본 {q['work']}에 반영했습니다. (버전 v{q['v']} 로 저장)"))
    if skipped := _seq_param(request, "skipped"):
        notices.append(("warn", f"변환 {label(skipped)} 은(는) 반영할 결과가 없어 건너뛰었습니다."))
    if removed := _seq_param(request, "jobs_deleted"):
        works = _seq_param(request, "works_deleted")
        extra = _seq_param(request, "jobs_extra")
        text = f"변환 기록 {label(removed)} 을(를) 삭제했습니다."
        if works:
            text += f" 결과가 들어간 작업본 {', '.join(map(str, works))}도 함께 삭제했습니다."
        if extra:
            text += f" (같은 작업본의 변환 기록 {label(extra)} 포함)"
        notices.append(("success", text))
    if busy := _seq_param(request, "jobs_busy"):
        notices.append(("warn", f"진행 중인 변환 {label(busy)} 은(는) 삭제하지 않았습니다."))
    if q.get("jobs_none") == "1":
        notices.append(("error", "변환 기록을 선택해 주세요."))
    return notices


@router.post("/projects/{project_id}/stage/confirm", response_class=HTMLResponse)
def confirm_stage(project_id: int, request: Request, stage: str = Form(""), confirm: str = Form(""),
                  checked: list[str] = Form(default=[]), db: Session = Depends(get_db)):
    """[n차 확정]: 모든 작업본의 지금 내용을 'n차 확정' 버전으로. checked: '차수:항목' 체크리스트"""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    if confirm != "1":
        return _render_detail(request, project, db=db, status_code=400,
                              error="확정하려면 '모든 작업본의 지금 내용을 확정 버전으로 저장'에 체크해 주세요.")
    items = [c.split(":", 1)[1] for c in checked if c.startswith(f"{stage}:")]
    try:
        result = stage_service.confirm(db, project, stage, items)
    except stage_service.StageError as exc:
        logger.warning("차수 확정 안 함: project=%s %s: %s", project_id, stage, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    params = {"confirmed": stage, "works": ",".join(str(v.work) for v in result.versions),
              "review": result.review_needed}
    return RedirectResponse(url=f"/projects/{project_id}?{urlencode(params, safe=',')}#working-script",
                            status_code=303)


@router.post("/projects/{project_id}/stage/unconfirm", response_class=HTMLResponse)
def unconfirm_stage(project_id: int, request: Request, stage: str = Form(""), db: Session = Depends(get_db)):
    """[확정 차수 삭제]: 고른 차수(가장 나중 차수만)의 확정 버전과 인물표를 지운다. (stage_service.unconfirm)"""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        result = stage_service.unconfirm(db, project, stage)
    except stage_service.StageError as exc:
        logger.warning("확정 삭제 안 함: project=%s %s: %s", project_id, stage, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("확정 삭제 중 오류: project=%s %s", project_id, stage)
        return _render_detail(request, project, db=db, error="확정을 삭제하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    params = {"unconfirmed": stage, "versions": result.versions, "bible": int(result.bible)}
    return RedirectResponse(url=f"/projects/{project_id}?{urlencode(params)}#working-script", status_code=303)


@router.post("/projects/{project_id}/convert", response_class=HTMLResponse)
def start_conversion(
    project_id: int,
    request: Request,
    episode_from: int = Form(1),
    episode_to: int = Form(1),
    confirm_overwrite: str = Form(""),
    target: str = Form(""),  # "new" = 새 작업본으로, "2" = 작업본 2 에 이어서 (비우면 마지막 작업본에 이어서)
    db: Session = Depends(get_db),
):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        conversion_service.start_conversion(db, project, episode_from, episode_to,
                                            confirm_overwrite=confirm_overwrite == "1", target=target)
    except (ConversionStartError, ManuscriptParseError) as exc:
        logger.warning("AI 변환 시작 실패: project=%s: %s", project_id, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("AI 변환 시작 중 오류: project=%s", project_id)
        return _render_detail(request, project, db=db, error="변환을 시작하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    return RedirectResponse(url=f"/projects/{project_id}#ai-convert", status_code=303)


@router.post("/projects/{project_id}/convert/apply", response_class=HTMLResponse)
def apply_conversions(
    project_id: int,
    request: Request,
    seqs: list[int] = Form(default=[]),  # 변환 기록에서 체크한 변환 순번
    target: str = Form(""),  # "new" = 새 작업본으로, "2" = 작업본 2 에
    confirm_overwrite: str = Form(""),
    db: Session = Depends(get_db),
):
    """체크한 변환(끝난 것)의 결과를 고른 작업본에 반영 (AI 를 다시 부르지 않음)."""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        version, applied, skipped = conversion_service.apply_results(
            db, project, seqs, target, confirm_overwrite=confirm_overwrite == "1")
    except ConversionStartError as exc:
        logger.warning("변환 결과 반영 실패: project=%s 변환 %s: %s", project_id, seqs, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("변환 결과 반영 중 오류: project=%s 변환 %s", project_id, seqs)
        return _render_detail(request, project, db=db, error="반영하지 못했습니다. (logs/app.log 참고)", status_code=500)
    params = {"applied": ",".join(map(str, applied)), "work": version.work, "v": version.version}
    if skipped:
        params["skipped"] = ",".join(map(str, skipped))
    return RedirectResponse(url=f"/projects/{project_id}?{urlencode(params, safe=',')}#working-script",
                            status_code=303)


@router.post("/projects/{project_id}/convert/delete", response_class=HTMLResponse)
def delete_conversions(project_id: int, request: Request, seqs: list[int] = Form(default=[]),
                       allow_confirmed: str = Form(""), db: Session = Depends(get_db)):
    """체크한 변환 기록 삭제. 결과가 들어간 작업본(같은 작업본의 다른 기록 포함)도 통째로 지운다."""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    if not seqs:
        return RedirectResponse(url=f"/projects/{project_id}?jobs_none=1#ai-convert", status_code=303)
    try:
        result = work_binding.delete(db, project, seqs, allow_confirmed=allow_confirmed == "1")
    except work_binding.WorkBindingError as exc:
        logger.warning("변환 기록 삭제 안 함: project=%s 변환 %s: %s", project_id, seqs, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("변환 기록 삭제 중 오류: project=%s 변환 %s", project_id, seqs)
        return _render_detail(request, project, db=db, error="변환 기록을 삭제하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    params = {}
    for key, values in (("jobs_deleted", result.deleted), ("jobs_extra", result.extra),
                        ("works_deleted", result.works), ("jobs_busy", result.busy)):
        if values:
            params[key] = ",".join(map(str, values))
    query = urlencode(params, safe=",")
    return RedirectResponse(url=f"/projects/{project_id}{'?' + query if query else ''}#ai-convert", status_code=303)


@router.get("/projects/{project_id}/convert/status")
def conversion_status(project_id: int, db: Session = Depends(get_db)):
    """가장 최근 변환의 진행 상태 (작품 상세 화면이 2초마다 읽음): 진행률·경과·남은 예상 시간."""
    job = ai_job.latest(db, conversion_service.KIND, project_id)
    if job is None:
        return JSONResponse({"active": False}, headers={"Cache-Control": "no-store"})
    return JSONResponse(ai_job.progress(db, conversion_service.KIND, job), headers={"Cache-Control": "no-store"})


@router.post("/projects/{project_id}/convert/cancel", response_class=HTMLResponse)
def cancel_conversion(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        ai_job.request_cancel(db, conversion_service.KIND, project_id)
    except ConversionStartError as exc:
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}#ai-convert", status_code=303)


def _xlsx_response(data, filename: str, ascii_name: str) -> StreamingResponse:
    # 한글 파일명은 RFC 5987 형식(filename*)으로 전달
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return StreamingResponse(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disposition},
    )


@router.post("/projects/{project_id}/edit", response_class=HTMLResponse)
def edit_project(
    project_id: int,
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    project_type: str | None = Form(None),
    book_number: str | None = Form(None),
    narrator: str | None = Form(None),
    worker: str | None = Form(None),
    db: Session = Depends(get_db),
):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    form = {"title": title, "description": description, "project_type": project_type or project.project_type,
            "book_number": book_number if book_number is not None else project.book_number,
            "narrator": narrator if narrator is not None else project.narrator,
            "worker": worker if worker is not None else project.worker}
    try:
        project_service.update_project(db, project, title, description, project_type, book_number, narrator, worker)
    except ProjectValidationError as exc:
        logger.warning("작품 정보 수정 실패 (입력 오류): project=%s: %s", project_id, exc)
        db.refresh(project)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400, edit_form=form)
    except Exception:
        logger.exception("작품 정보 수정 중 서버 오류: project=%s", project_id)
        db.refresh(project)
        return _render_detail(
            request, project, db=db, error="서버 오류로 저장하지 못했습니다. (logs/app.log 참고)",
            status_code=500, edit_form=form,
        )
    return RedirectResponse(url=f"/projects/{project_id}?updated=1", status_code=303)


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def project_detail(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    return _render_detail(request, project, db=db)


def _attachment(path, filename: str, media_type: str) -> FileResponse:
    """한글 파일명도 깨지지 않게 내려받기 (RFC 5987)."""
    return FileResponse(path, media_type=media_type,
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


@router.get("/projects/{project_id}/manuscript/download")
def download_manuscript(project_id: int, request: Request, db: Session = Depends(get_db)):
    """지금 원고(Word) 내려받기. PDF 로 올렸으면 변환한 Word, 교체했으면 교체한 Word."""
    project = project_service.get_project(db, project_id)
    if project is None or not file_service.file_exists(project_id, project.stored_filename):
        return templates.TemplateResponse(request, "not_found.html", {"message": "원고 파일을 찾을 수 없습니다."},
                                          status_code=404)
    return _attachment(file_service.manuscript_file(project_id, project.stored_filename),
                       project.original_filename or "원고.docx",
                       "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@router.get("/projects/{project_id}/manuscript/source.pdf")
def download_source_pdf(project_id: int, request: Request, db: Session = Depends(get_db)):
    """원본 PDF 내려받기."""
    project = project_service.get_project(db, project_id)
    if project is None or not project.source_pdf_stored or \
            not file_service.manuscript_file(project_id, project.source_pdf_stored):
        return templates.TemplateResponse(request, "not_found.html", {"message": "원본 PDF를 찾을 수 없습니다."},
                                          status_code=404)
    return _attachment(file_service.manuscript_file(project_id, project.source_pdf_stored),
                       project.source_pdf_filename or "원고.pdf", "application/pdf")


@router.post("/projects/{project_id}/manuscript/replace", response_class=HTMLResponse)
def replace_manuscript(project_id: int, request: Request, manuscript: UploadFile | None = File(None),
                       db: Session = Depends(get_db)):
    """수정한 Word(DOCX)로 원고 교체. 지금 원고는 manuscript_backups/ 에 보관."""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    filename = manuscript.filename if manuscript else None
    try:
        project_service.replace_manuscript(db, project, manuscript.file if manuscript else None, filename)
    except FileValidationError as exc:
        logger.warning("원고 교체 실패: project=%s, file=%r: %s", project_id, filename, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("원고 교체 중 서버 오류: project=%s, file=%r", project_id, filename)
        return _render_detail(request, project, db=db, error="서버 오류로 원고를 교체하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    finally:
        if manuscript:
            manuscript.file.close()
    return RedirectResponse(url=f"/projects/{project_id}?replaced=1", status_code=303)


@router.get("/projects/{project_id}/manuscript/parts/{seq}/{kind}")
def download_part(project_id: int, seq: int, kind: str, request: Request, db: Session = Depends(get_db)):
    """원고 조각 내려받기: kind = docx(지금 조각 Word) / pdf(조각 PDF)."""
    part = project_service.part(db, project_id, seq)
    stored = (part.docx_stored if kind == "docx" else part.pdf_stored if kind == "pdf" else "") if part else ""
    path = file_service.manuscript_file(project_id, stored)
    if path is None:
        return templates.TemplateResponse(request, "not_found.html", {"message": "원고 조각을 찾을 수 없습니다."},
                                          status_code=404)
    if kind == "pdf":
        return _attachment(path, f"{Path(part.docx_name).stem}.pdf", "application/pdf")
    return _attachment(path, part.docx_name,
                       "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@router.post("/projects/{project_id}/manuscript/parts/{seq}/replace", response_class=HTMLResponse)
def replace_part(project_id: int, seq: int, request: Request, manuscript: UploadFile | None = File(None),
                 db: Session = Depends(get_db)):
    """원고 조각 하나를 수정한 Word 로 교체하고 합친 원고를 다시 만든다."""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    filename = manuscript.filename if manuscript else None
    try:
        project_service.replace_part(db, project, seq, manuscript.file if manuscript else None, filename)
    except FileValidationError as exc:
        logger.warning("원고 조각 교체 실패: project=%s, 조각 %s, file=%r: %s", project_id, seq, filename, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("원고 조각 교체 중 서버 오류: project=%s, 조각 %s, file=%r", project_id, seq, filename)
        return _render_detail(request, project, db=db, error="서버 오류로 원고 조각을 교체하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    finally:
        if manuscript:
            manuscript.file.close()
    return RedirectResponse(url=f"/projects/{project_id}?replaced=1&part={seq}", status_code=303)


@router.post("/projects/{project_id}/manuscript", response_class=HTMLResponse)
def upload_manuscript(
    project_id: int,
    request: Request,
    manuscript: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )

    filename = manuscript.filename if manuscript else None
    try:
        project_service.attach_manuscript(
            db, project, manuscript.file if manuscript else None, filename
        )
    except FileValidationError as exc:
        logger.warning("원고 업로드 실패 (입력 오류): project=%s, file=%r: %s", project_id, filename, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("원고 업로드 중 서버 오류: project=%s, file=%r", project_id, filename)
        return _render_detail(
            request, project, db=db,
            error="서버 오류로 업로드하지 못했습니다. (logs/app.log 참고)", status_code=500,
        )
    finally:
        if manuscript:
            manuscript.file.close()

    return RedirectResponse(url=f"/projects/{project_id}?uploaded=1", status_code=303)
