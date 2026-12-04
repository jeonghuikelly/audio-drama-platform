"""인물표·장소표·줄거리/관계도 (초안·최종): 화면, 저장 API, 생성/중단, 백업 되돌리기, 다운로드.

주소의 stage 로 고른다: 1 = 초안(1차 확정 대본), 4 = 최종(4차 확정 대본). 화면은 stage 가 없으면 최종, 없으면 초안.
"""
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Body, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.bible import Bible
from app.routers.projects import _render_detail, _xlsx_response, templates
from app.services import ai_job, bible_service, project_service, stage_service
from app.services.bible_service import BibleStartError
from app.services.docx_parser import ManuscriptParseError

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_ITEMS = 2000
MAX_TEXT = 20000


def _not_found(request: Request, message: str = "작품을 찾을 수 없습니다."):
    return templates.TemplateResponse(request, "not_found.html", {"message": message}, status_code=404)


def _stage(stage: str) -> str:
    """주소의 차수: 인물표는 초안(1)·최종(4)만. 그 밖(예전 2·3차·Master 인물표 포함)은 초안으로."""
    return stage if stage in stage_service.BIBLE_KINDS else "1"


@router.get("/projects/{project_id}/bible", response_class=HTMLResponse)
def bible_page(project_id: int, request: Request, stage: str = "", db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    have = bible_service.stages_with_bible(project_id)
    if not have:
        return _not_found(request, "인물표·장소표가 없습니다. 작품 상세 화면에서 차수를 확정한 뒤 생성해 주세요.")
    stage = stage if stage in have else have[-1]
    bible = bible_service.load_bible(project_id, stage)
    return templates.TemplateResponse(request, "bible.html", {
        "project": project,
        "stage": stage,
        "stage_label": stage_service.label(stage),
        "kind": stage_service.bible_kind(stage),
        "basis": stage_service.bible_basis(stage),
        "tabs": [{"stage": s, "kind": stage_service.bible_kind(s), "basis": stage_service.bible_basis(s)} for s in have],
        "summary": bible_service.bible_summary(bible),
        "backups": bible_service.list_backups(project_id, stage),
        "restored": request.query_params.get("restored") == "1",
        "error": request.query_params.get("error", "")[:200],
        "locked": ai_job.blocking(db, project_id, "bible_save") is not None,
    })


@router.post("/projects/{project_id}/bible/restore")
def restore(project_id: int, stage: str = Form(""), name: str = Form(""), db: Session = Depends(get_db)):
    """백업한 인물표로 되돌린다. (지금 것도 먼저 백업)"""
    stage = _stage(stage)
    try:
        bible_service.restore_backup(db, project_id, stage, name)
    except BibleStartError as exc:
        return RedirectResponse(url=f"/projects/{project_id}/bible?{urlencode({'stage': stage, 'error': str(exc)})}",
                                status_code=303)
    return RedirectResponse(url=f"/projects/{project_id}/bible?stage={stage}&restored=1", status_code=303)


@router.get("/api/projects/{project_id}/bible")
def get_bible(project_id: int, stage: str = ""):
    bible = bible_service.load_bible(project_id, _stage(stage))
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
def save_bible(project_id: int, payload: dict = Body(...), stage: str = "", db: Session = Depends(get_db)):
    stage = _stage(stage)
    if reason := ai_job.blocking(db, project_id, "bible_save"):
        return JSONResponse({"error": reason}, status_code=409)
    current = bible_service.load_bible(project_id, stage)
    if current is None:
        return JSONResponse({"error": "인물표·장소표가 없습니다."}, status_code=404)
    try:
        _check_sizes(payload)
        bible = Bible.from_dict({**payload, "generated_at": current.generated_at,
                                 "source_episodes": current.source_episodes, "pre_stage": current.pre_stage,
                                 "based_on": current.based_on})
        for c in bible.characters:
            if not c.name.strip():
                raise ValueError("이름이 비어 있는 인물이 있습니다.")
        for p in bible.places:
            if not p.name.strip():
                raise ValueError("이름이 비어 있는 장소가 있습니다.")
    except (ValueError, TypeError, KeyError) as exc:
        return JSONResponse({"error": f"저장할 수 없습니다: {exc}"}, status_code=400)
    bible_service.save_bible(project_id, bible, stage)
    logger.info("인물표 자료 웹 저장: project=%s %s", project_id, stage_service.label(stage))
    return {"ok": True, "summary": bible_service.bible_summary(bible)}


@router.post("/projects/{project_id}/bible/generate", response_class=HTMLResponse)
def generate(project_id: int, request: Request, stage: str = Form(""), confirm_overwrite: str = Form(""),
             db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    stage = stage or stage_service.default_bible_stage(db, project_id)  # 고르지 않으면 4차 확정 뒤 최종, 아니면 초안
    try:
        bible_service.start_generation(db, project, stage, confirm_overwrite=confirm_overwrite == "1")
    except (BibleStartError, ManuscriptParseError) as exc:
        logger.warning("인물표 생성 시작 실패: project=%s: %s", project_id, exc)
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}#bible", status_code=303)


@router.get("/projects/{project_id}/bible/status")
def bible_status(project_id: int, db: Session = Depends(get_db)):
    """가장 최근 인물표 생성의 진행 상태 (작품 상세 화면이 2초마다 읽음): 진행률·경과·남은 예상 시간."""
    job = ai_job.latest(db, bible_service.KIND, project_id)
    if job is None:
        return JSONResponse({"active": False}, headers={"Cache-Control": "no-store"})
    return JSONResponse(ai_job.progress(db, bible_service.KIND, job), headers={"Cache-Control": "no-store"})


@router.post("/projects/{project_id}/bible/cancel", response_class=HTMLResponse)
def cancel(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        ai_job.request_cancel(db, bible_service.KIND, project_id)
    except BibleStartError as exc:
        return _render_detail(request, project, db=db, error=str(exc), status_code=400)
    return RedirectResponse(url=f"/projects/{project_id}#bible", status_code=303)


@router.get("/projects/{project_id}/bible.xlsx")
def download(project_id: int, request: Request, stage: str = "", db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        stage = _stage(stage)
        data, filename = bible_service.build_xlsx(project, stage)
    except FileNotFoundError as exc:
        return _not_found(request, str(exc))
    return _xlsx_response(data, filename, f"bible_{project_id}_{stage}.xlsx")
