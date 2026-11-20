"""인물표·장소표·줄거리/관계도: 화면, 저장 API, 생성/중단, 다운로드."""
import logging

from fastapi import APIRouter, Body, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.bible import Bible
from app.routers.projects import _render_detail, _xlsx_response, templates
from app.services import bible_service, project_service
from app.services.bible_service import BibleStartError
from app.services.docx_parser import ManuscriptParseError

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_ITEMS = 2000
MAX_TEXT = 20000


def _not_found(request: Request, message: str = "작품을 찾을 수 없습니다."):
    return templates.TemplateResponse(request, "not_found.html", {"message": message}, status_code=404)


@router.get("/projects/{project_id}/bible", response_class=HTMLResponse)
def bible_page(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    bible = bible_service.load_bible(project_id)
    if bible is None:
        return _not_found(request, "인물표·장소표가 없습니다. 작품 상세 화면에서 먼저 생성해 주세요.")
    job = bible_service.latest_job(db, project_id)
    return templates.TemplateResponse(request, "bible.html", {
        "project": project,
        "summary": bible_service.bible_summary(bible),
        "locked": bool(job and job.is_active),
        "backups": bible_service.list_backups(project_id)[:10],
    })


@router.get("/api/projects/{project_id}/bible")
def get_bible(project_id: int):
    bible = bible_service.load_bible(project_id)
    if bible is None:
        return JSONResponse({"error": "인물표·장소표가 없습니다."}, status_code=404)
    return bible.to_dict()


def _check_sizes(data: dict) -> None:
    for key in ("characters", "places", "episodes", "relations"):
        if not isinstance(data.get(key, []), list):
            raise ValueError(f"{key} 형식이 올바르지 않습니다.")
        if len(data.get(key, [])) > MAX_ITEMS:
            raise ValueError(f"{key} 항목이 너무 많습니다.")

    def walk(value, path="") -> None:
        if isinstance(value, str) and len(value) > MAX_TEXT:
            raise ValueError(f"{path} 내용이 너무 깁니다. ({MAX_TEXT}자 이하)")
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else k)
        if isinstance(value, list):
            for v in value:
                walk(v, path)
    walk(data)


@router.put("/api/projects/{project_id}/bible")
def save_bible(project_id: int, payload: dict = Body(...), db: Session = Depends(get_db)):
    job = bible_service.latest_job(db, project_id)
    if job is not None and job.is_active:
        return JSONResponse({"error": "생성이 진행 중일 때는 저장할 수 없습니다."}, status_code=409)
    current = bible_service.load_bible(project_id)
    if current is None:
        return JSONResponse({"error": "인물표·장소표가 없습니다."}, status_code=404)
    try:
        _check_sizes(payload)
        bible = Bible.from_dict({**payload, "generated_at": current.generated_at,
                                 "source_episodes": current.source_episodes})
        for c in bible.characters:
            if not c.name.strip():
                raise ValueError("이름이 비어 있는 인물이 있습니다.")
        for p in bible.places:
            if not p.name.strip():
                raise ValueError("이름이 비어 있는 장소가 있습니다.")
    except (ValueError, TypeError, KeyError) as exc:
        return JSONResponse({"error": f"저장할 수 없습니다: {exc}"}, status_code=400)
    bible_service.save_bible(project_id, bible)
    logger.info("인물표 자료 웹 저장: project=%s", project_id)
    return {"ok": True, "summary": bible_service.bible_summary(bible)}


@router.post("/projects/{project_id}/bible/generate", response_class=HTMLResponse)
def generate(project_id: int, request: Request, confirm_overwrite: str = Form(""), db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        bible_service.start_generation(db, project, confirm_overwrite=confirm_overwrite == "1")
    except (BibleStartError, ManuscriptParseError) as exc:
        logger.warning("인물표 생성 시작 실패: project=%s: %s", project_id, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}#bible", status_code=303)


@router.get("/projects/{project_id}/bible/status")
def bible_status(project_id: int, db: Session = Depends(get_db)):
    """가장 최근 인물표 생성의 진행 상태 (작품 상세 화면이 2초마다 읽음): 진행률·경과·남은 예상 시간."""
    job = bible_service.latest_job(db, project_id)
    if job is None:
        return JSONResponse({"active": False}, headers={"Cache-Control": "no-store"})
    return JSONResponse(bible_service.progress_info(db, job), headers={"Cache-Control": "no-store"})


@router.post("/projects/{project_id}/bible/cancel", response_class=HTMLResponse)
def cancel(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        bible_service.request_cancel(db, project_id)
    except BibleStartError as exc:
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}#bible", status_code=303)


@router.get("/projects/{project_id}/bible.xlsx")
def download(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        data, filename = bible_service.build_xlsx(project)
    except FileNotFoundError as exc:
        return _not_found(request, str(exc))
    return _xlsx_response(data, filename, f"bible_{project_id}.xlsx")
