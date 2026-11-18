"""오디오북 대본 화면: 원고 정리 결과 확인, 파일 나누기, 쪽 범위 입력, XLSX/ZIP 내려받기."""
import logging

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.routers.projects import _xlsx_response, templates
from app import config
from app.services import audiobook_service, audiobook_upload, project_service
from app.services.audiobook_service import AudiobookError
from app.services.project_service import ProjectValidationError

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_audiobook(db: Session, project_id: int, request: Request):
    project = project_service.get_project(db, project_id)
    if project is None or not project.is_audiobook:
        return None, templates.TemplateResponse(
            request, "not_found.html", {"message": "오디오북 작품을 찾을 수 없습니다."}, status_code=404)
    return project, None


def _render(request: Request, project, error: str | None = None, status_code: int = 200, book=None):
    if book is None and error is None:
        try:
            book = audiobook_service.ensure_book(project)
        except AudiobookError as exc:
            error, status_code = str(exc), 400
        except Exception:
            logger.exception("오디오북 대본 만들기 실패: project=%s", project.id)
            error, status_code = "오디오북 대본을 만들지 못했습니다. (logs/app.log 참고)", 500
    elif book is None:
        try:
            book = audiobook_service.load_book(project.id)
        except AudiobookError:
            book = None
    ctx = {
        "project": project,
        "error": error,
        "saved": request.query_params.get("saved"),
        "book": book,
        "summary": audiobook_service.summary(book),
        "parts": audiobook_service.parts_view(book, project) if book else [],
        "flag_counts": audiobook_service.flag_counts(book) if book else [],
        "max_lines": audiobook_service.MAX_LINES,
        "has_uploads": audiobook_service.has_uploaded_parts(book),
        "backups": audiobook_service.list_backups(project.id),
    }
    return templates.TemplateResponse(request, "audiobook.html", ctx, status_code=status_code)


@router.get("/projects/{project_id}/audiobook", response_class=HTMLResponse)
def audiobook_page(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    return _render(request, project)


@router.post("/projects/{project_id}/audiobook/regenerate", response_class=HTMLResponse)
async def regenerate(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    form = await request.form()
    try:
        audiobook_service.generate(project, confirm_discard_uploads=form.get("confirm") == "1")
    except AudiobookError as exc:
        return _render(request, project, error=str(exc), status_code=400)
    except Exception:
        logger.exception("오디오북 대본 다시 만들기 실패: project=%s", project_id)
        return _render(request, project, error="다시 만들지 못했습니다. (logs/app.log 참고)", status_code=500)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=regenerated", status_code=303)


@router.post("/projects/{project_id}/audiobook/meta", response_class=HTMLResponse)
async def save_meta(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    form = await request.form()
    try:
        project_service.update_project(db, project, project.title, project.description,
                                       book_number=str(form.get("book_number", "")),
                                       narrator=str(form.get("narrator", "")),
                                       worker=str(form.get("worker", "")))
    except ProjectValidationError as exc:
        db.refresh(project)
        return _render(request, project, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=meta#parts", status_code=303)


@router.post("/projects/{project_id}/audiobook/split", response_class=HTMLResponse)
async def save_split(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    form = await request.form()
    try:
        if form.get("auto") == "1":
            audiobook_service.auto_split(project_id)
        else:
            starts = []
            for v in form.getlist("start"):
                if not str(v).isdigit():
                    raise AudiobookError("나누는 위치가 올바르지 않습니다.")
                starts.append(int(v))
            audiobook_service.set_split(project_id, starts)
    except AudiobookError as exc:
        logger.warning("오디오북 분할 저장 실패: project=%s: %s", project_id, exc)
        return _render(request, project, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=split#parts", status_code=303)


@router.post("/projects/{project_id}/audiobook/parts", response_class=HTMLResponse)
async def save_parts(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    form = await request.form()
    try:
        count = int(form.get("count", "-1"))
        values = [{"page_from": form.get(f"page_from_{k}"), "page_to": form.get(f"page_to_{k}"),
                   "include": form.get(f"include_{k}") == "1"} for k in range(max(count, 0))]
        audiobook_service.set_parts(project_id, values)
    except (AudiobookError, ValueError) as exc:
        msg = str(exc) if isinstance(exc, AudiobookError) else "입력값이 올바르지 않습니다."
        logger.warning("오디오북 파일 정보 저장 실패: project=%s: %s", project_id, msg)
        return _render(request, project, error=msg, status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=parts#parts", status_code=303)


@router.get("/projects/{project_id}/audiobook/parts/{index}.xlsx")
def download_part(project_id: int, index: int, request: Request, marks: int = 1, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    try:
        book = audiobook_service.load_book(project_id)
        if book is None:
            raise AudiobookError("오디오북 대본이 아직 없습니다.")
        data, filename = audiobook_service.part_xlsx(project, book, index, marks=bool(marks))
    except AudiobookError as exc:
        return _render(request, project, error=str(exc), status_code=400)
    return _xlsx_response(data, filename, f"book_{project_id}_{index + 1}.xlsx")


@router.get("/projects/{project_id}/audiobook.zip")
def download_zip(project_id: int, request: Request, marks: int = 1, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    try:
        book = audiobook_service.load_book(project_id)
        if book is None:
            raise AudiobookError("오디오북 대본이 아직 없습니다.")
        data, filename = audiobook_service.all_parts_zip(project, book, marks=bool(marks))
    except AudiobookError as exc:
        return _render(request, project, error=str(exc), status_code=400)
    from urllib.parse import quote
    return StreamingResponse(data, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename=\"book_{project_id}.zip\"; filename*=UTF-8''{quote(filename)}"})


# ---------------------------------------------------------------- 수정본 업로드 (파일 하나씩 교체)


@router.post("/projects/{project_id}/audiobook/parts/{index}/upload", response_class=HTMLResponse)
def upload_part(project_id: int, index: int, request: Request, file: UploadFile | None = File(None),
                db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    try:
        data = file.file.read(config.MAX_UPLOAD_SIZE_BYTES + 1) if file else b""
        preview = audiobook_upload.read_upload(project, index, file.filename if file else None, data)
    except AudiobookError as exc:
        logger.warning("오디오북 수정본 업로드 거부: project=%s, 파일 %s: %s", project_id, index + 1, exc)
        return _render(request, project, error=str(exc), status_code=400)
    except Exception:
        logger.exception("오디오북 수정본 업로드 오류: project=%s, 파일 %s", project_id, index + 1)
        return _render(request, project, error="업로드한 파일을 읽지 못했습니다. (logs/app.log 참고)", status_code=500)
    finally:
        if file:
            file.file.close()
    return templates.TemplateResponse(request, "audiobook_upload_preview.html",
                                      {"project": project, "preview": preview})


@router.post("/projects/{project_id}/audiobook/upload/apply", response_class=HTMLResponse)
def apply_upload(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    try:
        audiobook_upload.apply_pending(project_id)
    except AudiobookError as exc:
        return _render(request, project, error=str(exc), status_code=400)
    except Exception:
        logger.exception("오디오북 수정본 적용 오류: project=%s", project_id)
        return _render(request, project, error="적용하지 못했습니다. (logs/app.log 참고)", status_code=500)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=uploaded#parts", status_code=303)


@router.post("/projects/{project_id}/audiobook/upload/cancel")
def cancel_upload(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    audiobook_upload.discard_pending(project_id)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=upload_cancelled#parts", status_code=303)


@router.post("/projects/{project_id}/audiobook/backups/restore", response_class=HTMLResponse)
async def restore_backup(project_id: int, request: Request, db: Session = Depends(get_db)):
    project, resp = _get_audiobook(db, project_id, request)
    if resp:
        return resp
    form = await request.form()
    try:
        audiobook_service.restore_backup(project_id, str(form.get("name", "")))
    except AudiobookError as exc:
        return _render(request, project, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}/audiobook?saved=restored", status_code=303)
