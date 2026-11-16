"""작품 관련 화면(대시보드, 등록, 상세) 라우터."""
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app import config
from app.database import get_db
from app.services import file_service, project_service, script_service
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
        request, "project_new.html", {"error": None, "form": {"title": "", "description": ""}}
    )


@router.post("/projects", response_class=HTMLResponse)
def create_project(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    manuscript: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    filename = manuscript.filename if manuscript else None
    file_obj = manuscript.file if manuscript else None
    try:
        project = project_service.create_project(db, title, description, file_obj, filename)
    except (ProjectValidationError, FileValidationError) as exc:
        logger.warning("작품 등록 실패 (입력 오류): %s / title=%r, file=%r", exc, title, filename)
        return templates.TemplateResponse(
            request,
            "project_new.html",
            {"error": str(exc), "form": {"title": title, "description": description}},
            status_code=400,
        )
    except Exception:
        logger.exception("작품 등록 중 서버 오류: title=%r, file=%r", title, filename)
        return templates.TemplateResponse(
            request,
            "project_new.html",
            {
                "error": "서버 오류로 등록하지 못했습니다. 잠시 후 다시 시도해 주세요. (logs/app.log 참고)",
                "form": {"title": title, "description": description},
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
    if not file_service.file_exists(project.id, project.stored_filename):
        return None, None
    try:
        return script_service.analyze(project), None
    except ManuscriptParseError as exc:
        return None, str(exc)
    except Exception:
        logger.exception("원고 분석 중 오류: project=%s", project.id)
        return None, "원고를 분석하지 못했습니다. (logs/app.log 참고)"


def _render_detail(request: Request, project, error: str | None = None, status_code: int = 200):
    analysis, analysis_error = _analyze_safely(project)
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
        },
        status_code=status_code,
    )


@router.get("/projects/{project_id}/script-draft.xlsx")
def download_script_draft(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    try:
        data, filename = script_service.build_draft_xlsx(project)
    except ManuscriptParseError as exc:
        return _render_detail(request, project, error=str(exc), status_code=400)
    except Exception:
        logger.exception("대본 초안 생성 중 오류: project=%s", project_id)
        return _render_detail(
            request, project,
            error="대본 초안을 만들지 못했습니다. (logs/app.log 참고)", status_code=500,
        )
    # 한글 파일명은 RFC 5987 형식(filename*)으로 전달
    ascii_name = f"script_draft_{project_id}.xlsx"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"
    return StreamingResponse(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disposition},
    )


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def project_detail(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return templates.TemplateResponse(
            request, "not_found.html", {"message": "작품을 찾을 수 없습니다."}, status_code=404
        )
    return _render_detail(request, project)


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
        return _render_detail(request, project, error=str(exc), status_code=400)
    except Exception:
        logger.exception("원고 업로드 중 서버 오류: project=%s, file=%r", project_id, filename)
        return _render_detail(
            request, project,
            error="서버 오류로 업로드하지 못했습니다. (logs/app.log 참고)", status_code=500,
        )
    finally:
        if manuscript:
            manuscript.file.close()

    return RedirectResponse(url=f"/projects/{project_id}?uploaded=1", status_code=303)
