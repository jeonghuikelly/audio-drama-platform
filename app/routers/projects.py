"""작품 관련 화면(대시보드·선택 삭제, 등록, 상세) 라우터."""
import logging
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app import config
from app.database import get_db
from app.services import llm, conversion_service, file_service, project_service, script_service, script_store
from app.services.conversion_service import ConversionStartError
from app.services.docx_parser import ManuscriptParseError
from app.services.file_service import FileValidationError
from app.services.project_service import ProjectValidationError

logger = logging.getLogger(__name__)

router = APIRouter()
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))
templates.env.globals["APP_NAME"] = config.APP_NAME
templates.env.globals["MAX_UPLOAD_SIZE_MB"] = config.MAX_UPLOAD_SIZE_MB
templates.env.globals["MAX_PDF_SIZE_MB"] = config.MAX_PDF_SIZE_MB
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
    projects = project_service.list_projects(db)
    return templates.TemplateResponse(request, "dashboard.html",
                                      {"projects": projects, "notice": _delete_notice(request)})


def _delete_notice(request: Request) -> dict:
    """삭제 결과 안내. (삭제 후 목록 주소의 ?deleted=2&busy=1 … 로 전달)"""
    notice = {}
    for key in ("deleted", "busy", "failed", "missing"):
        try:
            notice[key] = max(0, int(request.query_params.get(key, "0")))
        except ValueError:
            notice[key] = 0
    notice["none"] = request.query_params.get("none") == "1"
    notice["error"] = request.query_params.get("error") == "1"
    return notice


@router.post("/projects/delete")
def delete_projects(project_ids: list[int] = Form(default=[]), db: Session = Depends(get_db)):
    """작품 목록에서 체크한 작품과 관련 정보를 모두 삭제한다.

    결과는 목록으로 돌아가서 보여준다. (새로고침해도 삭제 요청이 다시 가지 않도록 이동)
    """
    if not project_ids:
        return RedirectResponse(url="/?none=1", status_code=303)
    try:
        result = project_service.delete_projects(db, project_ids)
    except Exception:
        logger.exception("작품 삭제 중 오류: ids=%s", project_ids)
        return RedirectResponse(url="/?error=1", status_code=303)
    counts = {"deleted": len(result.deleted), "busy": len(result.busy),
              "failed": len(result.failed), "missing": result.missing}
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


def _render_detail(
    request: Request,
    project,
    error: str | None = None,
    status_code: int = 200,
    edit_form: dict | None = None,
    db: Session | None = None,
):
    analysis, analysis_error = _analyze_safely(project)
    job = None
    version_jobs = {}
    works, jobs = [], []
    job_works, work_jobs, work_sources = {}, {}, {}
    if db is not None:
        job = conversion_service.latest_job(db, project.id)
        version_jobs, _ = conversion_service.version_links(db, project.id)
        works = script_store.work_cards(db, project.id)
        job_works, work_jobs = conversion_service.work_links(db, project.id)
        work_sources = conversion_service.work_sources(db, project.id)
        jobs = [{"job": j, "stats": conversion_service.job_summary(j),
                 "can_apply": conversion_service.has_result(project.id, j)}
                for j in conversion_service.list_jobs(db, project.id)]
    from app.services import audiobook_service, bible_service  # 순환 import 방지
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
    bible_job = bible_service.latest_job(db, project.id) if db is not None else None
    # 인물표 기준 대본: 모든 작업본의 화를 모은 작품 전체 대본
    combined = script_store.combined_script(project.id, project.title,
                                            [e.title for e in analysis.episodes] if analysis else [])
    bible = bible_service.load_bible(project.id)
    return templates.TemplateResponse(
        request,
        "project_detail.html",
        {
            "project": project,
            "file_size": file_service.get_file_size(project.id, project.stored_filename),
            "file_exists": file_service.file_exists(project.id, project.stored_filename),
            "created": request.query_params.get("created") == "1",
            "uploaded": request.query_params.get("uploaded") == "1",
            "replaced": request.query_params.get("replaced") == "1",
            "error": error,
            "analysis": analysis,
            "analysis_error": analysis_error,
            "updated": request.query_params.get("updated") == "1",
            # 수정 폼: 오류가 났을 때는 입력값을 유지한 채 폼을 열어 둔다
            "edit_open": edit_form is not None,
            "edit_form": edit_form or {"title": project.title, "description": project.description,
                                       "project_type": project.project_type, "book_number": project.book_number,
                                       "narrator": project.narrator, "worker": project.worker},
            "type_locked": _type_locked(project, db),
            "audiobook": audiobook,
            "audiobook_error": audiobook_error,
            "job": job,
            "job_summary": conversion_service.job_summary(job),
            "job_progress": conversion_service.progress_info(db, job) if job is not None and job.is_active else None,
            "fmt_duration": conversion_service.format_duration,
            "works": works,  # 작업본마다: 요약, 지금 내용이 어느 버전인지, 최근 버전 (script_store.work_cards)
            "work_numbers": [c["work"] for c in works],
            "edited_works": [c for c in works if c["edited_titles"]],  # 직접 수정한 화가 있는 작업본
            "next_work": script_store.next_work(project.id),
            "work_sources": work_sources,  # 작업본 → 결과가 들어간 변환 [{seq, range}] ('작업본 1 · 변환 #4 (1~2화) 반영')
            "range_label": conversion_service.range_label,
            "version_jobs": version_jobs,  # 작업본 번호 → {버전 번호 → 그 버전을 만든 변환 순번}
            "job_works": job_works,  # 변환 순번 → 결과가 들어간 작업본 (기록을 지우면 함께 지워짐)
            "work_jobs": work_jobs,  # 작업본 → 묶인 변환 순번
            "jobs": jobs,  # 변환 기록 (최근 것부터): 작업, 통계, 반영 가능 여부 (들어간 작업본은 job_works)
            "notices": _conversion_notices(request),  # 반영·기록 삭제 결과 안내
            "bible": bible_service.bible_summary(bible),
            "bible_source": bible_service.source_summary(combined),  # 대상 화 수, 작업본별로 가져온 화
            "bible_outdated": bible_service.is_outdated(bible, combined),  # 만든 뒤 대본이 바뀜
            "bible_job": bible_job,
            "bible_job_summary": bible_service.job_summary(bible_job),
            "bible_progress": bible_service.progress_info(db, bible_job) if bible_job is not None and bible_job.is_active else None,
            "backend_problem": llm.problem(),
            "ai": llm.info(),
            "speaker_threshold": config.SPEAKER_CONFIDENCE_THRESHOLD,
        },
        status_code=status_code,
    )


def _seq_param(request: Request, key: str) -> list[int]:
    """주소의 변환 순번 목록 (?applied=1,3 → [1, 3]). 형식이 틀리면 빈 목록."""
    raw = request.query_params.get(key, "")
    parts = raw.split(",") if raw else []
    return [int(p) for p in parts] if parts and all(p.isdigit() for p in parts) else []


def _conversion_notices(request: Request) -> list[tuple[str, str]]:
    """변환 기록 반영·삭제 결과 안내: [(종류 success/warn, 문구), …]"""
    q = request.query_params
    label = conversion_service.seq_label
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


def _type_locked(project, db: Session | None) -> bool:
    """대본 작업을 이미 시작했으면 유형을 바꿀 수 없다."""
    from app.services import audiobook_service
    if audiobook_service.book_path(project.id).exists() or script_store.list_works(project.id):
        return True
    return db is not None and conversion_service.latest_job(db, project.id) is not None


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
                       db: Session = Depends(get_db)):
    """체크한 변환 기록 삭제. 결과가 들어간 작업본(같은 작업본의 다른 기록 포함)도 통째로 지운다."""
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    if not seqs:
        return RedirectResponse(url=f"/projects/{project_id}?jobs_none=1#ai-convert", status_code=303)
    try:
        result = conversion_service.delete_jobs(db, project, seqs)
    except ConversionStartError as exc:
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
    job = conversion_service.latest_job(db, project_id)
    if job is None:
        return JSONResponse({"active": False}, headers={"Cache-Control": "no-store"})
    info = conversion_service.progress_info(db, job)
    info["seq"] = job.seq
    return JSONResponse(info, headers={"Cache-Control": "no-store"})


@router.post("/projects/{project_id}/convert/cancel", response_class=HTMLResponse)
def cancel_conversion(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        conversion_service.request_cancel(db, project_id)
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
        project_service.update_project(db, project, title, description, project_type, book_number, narrator, worker,
                                       type_locked=_type_locked(project, db))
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
    return _attachment(file_service.project_upload_dir(project_id) / project.stored_filename,
                       project.original_filename or "원고.docx",
                       "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


@router.get("/projects/{project_id}/manuscript/source.pdf")
def download_source_pdf(project_id: int, request: Request, db: Session = Depends(get_db)):
    """원본 PDF 내려받기."""
    project = project_service.get_project(db, project_id)
    if project is None or not project.source_pdf_stored or \
            not (file_service.project_upload_dir(project_id) / project.source_pdf_stored).exists():
        return templates.TemplateResponse(request, "not_found.html", {"message": "원본 PDF를 찾을 수 없습니다."},
                                          status_code=404)
    return _attachment(file_service.project_upload_dir(project_id) / project.source_pdf_stored,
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
