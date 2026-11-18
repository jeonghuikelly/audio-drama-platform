"""작품 관련 화면(대시보드, 등록, 상세) 라우터."""
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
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
    return templates.TemplateResponse(request, "dashboard.html", {"projects": projects})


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
    db: Session = Depends(get_db),
):
    filename = manuscript.filename if manuscript else None
    file_obj = manuscript.file if manuscript else None
    form = _new_form(title, description, project_type, book_number, narrator, worker)
    try:
        project = project_service.create_project(db, title, description, file_obj, filename, project_type,
                                                 book_number, narrator, worker)
    except (ProjectValidationError, FileValidationError) as exc:
        logger.warning("작품 등록 실패 (입력 오류): %s / title=%r, file=%r", exc, title, filename)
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
        if manuscript:
            manuscript.file.close()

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
    versions = []
    if db is not None:
        job = conversion_service.latest_job(db, project.id)
        versions = script_store.list_versions(db, project.id, limit=5)
    working = script_store.load_working(project.id)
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
    return templates.TemplateResponse(
        request,
        "project_detail.html",
        {
            "project": project,
            "file_size": file_service.get_file_size(project.id, project.stored_filename),
            "file_exists": file_service.file_exists(project.id, project.stored_filename),
            "created": request.query_params.get("created") == "1",
            "uploaded": request.query_params.get("uploaded") == "1",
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
            "working": script_store.summary(working) if working else None,
            "edited_titles": sorted(working.edited_episodes) if working else [],
            "versions": versions,
            "bible": bible_service.bible_summary(bible_service.load_bible(project.id)),
            "bible_job": bible_job,
            "bible_job_summary": bible_service.job_summary(bible_job),
            "backend_problem": llm.problem(),
            "ai": llm.info(),
            "speaker_threshold": config.SPEAKER_CONFIDENCE_THRESHOLD,
        },
        status_code=status_code,
    )


def _type_locked(project, db: Session | None) -> bool:
    """대본 작업을 이미 시작했으면 유형을 바꿀 수 없다."""
    from app.services import audiobook_service
    if audiobook_service.book_path(project.id).exists() or script_store.load_working(project.id) is not None:
        return True
    return db is not None and conversion_service.latest_job(db, project.id) is not None


@router.post("/projects/{project_id}/convert", response_class=HTMLResponse)
def start_conversion(
    project_id: int,
    request: Request,
    episode_from: int = Form(1),
    episode_to: int = Form(1),
    confirm_overwrite: str = Form(""),
    db: Session = Depends(get_db),
):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        conversion_service.start_conversion(db, project, episode_from, episode_to,
                                            confirm_overwrite=confirm_overwrite == "1")
    except (ConversionStartError, ManuscriptParseError) as exc:
        logger.warning("AI 변환 시작 실패: project=%s: %s", project_id, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    except Exception:
        logger.exception("AI 변환 시작 중 오류: project=%s", project_id)
        return _render_detail(request, project, db=db, error="변환을 시작하지 못했습니다. (logs/app.log 참고)",
                              status_code=500)
    return RedirectResponse(url=f"/projects/{project_id}#ai-convert", status_code=303)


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
