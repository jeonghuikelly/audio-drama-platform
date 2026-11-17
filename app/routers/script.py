"""작업본 대본: 웹 편집 화면, 저장 API, 다운로드, XLSX 재업로드, 버전."""
import logging
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.script import LineType, ScriptLine, Special
from app.models.script_version import SOURCE_WEB
from app.routers.projects import _xlsx_response, templates
from app.services import conversion_service, project_service, script_store, script_upload

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_LINES_PER_EPISODE = 5000
MAX_TEXT_LEN = 10000
MAX_FIELD_LEN = 500


def _not_found(request: Request, message: str = "작품을 찾을 수 없습니다."):
    return templates.TemplateResponse(request, "not_found.html", {"message": message}, status_code=404)


def _editor_url(project_id: int, msg: str = "", error: str = "") -> str:
    url = f"/projects/{project_id}/script"
    if msg:
        url += f"?msg={quote(msg)}"
    elif error:
        url += f"?error={quote(error)}"
    return url


# ------------------------------------------------------------------ 편집 화면


@router.get("/projects/{project_id}/script", response_class=HTMLResponse)
def script_editor(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    ws = script_store.load_working(project_id)
    if ws is None:
        return _not_found(request, "작업본 대본이 없습니다. 먼저 작품 상세 화면에서 AI 대본 변환을 실행해 주세요.")
    job = conversion_service.latest_job(db, project_id)
    return templates.TemplateResponse(request, "script_editor.html", {
        "project": project,
        "episodes": script_store.episode_list(ws),
        "summary": script_store.summary(ws),
        "characters": sorted({l.character for e in ws.script.episodes for l in e.lines if l.character}),
        "versions": script_store.list_versions(db, project_id),
        "converting": bool(job and job.is_active),
        "msg": request.query_params.get("msg", ""),
        "error": request.query_params.get("error", ""),
        "review_items": script_store.review_items(ws),
        "line_types": [t.value for t in LineType],
        "specials": [s.value for s in Special],
    })


@router.get("/projects/{project_id}/script/characters", response_class=HTMLResponse)
def character_list(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    ws = script_store.load_working(project_id)
    if ws is None:
        return _not_found(request, "작업본 대본이 없습니다.")
    return templates.TemplateResponse(request, "script_characters.html", {
        "project": project, "characters": script_store.character_stats(ws),
        "msg": request.query_params.get("msg", ""), "error": request.query_params.get("error", ""),
    })


# ------------------------------------------------------------------ JSON API (편집 화면 전용)


def _line_json(line: ScriptLine) -> dict:
    d = line.to_dict()
    d["display_character"] = line.display_character()
    d["needs_yellow"] = line.needs_yellow
    d["needs_review"] = script_store.needs_review(line)
    return d


@router.get("/api/projects/{project_id}/script/episodes/{index}")
def get_episode(project_id: int, index: int):
    ws = script_store.load_working(project_id)
    if ws is None or not 0 <= index < len(ws.script.episodes):
        return JSONResponse({"error": "화를 찾을 수 없습니다."}, status_code=404)
    ep = ws.script.episodes[index]
    return {"index": index, "title": ep.title, "edited": ep.title in ws.edited_episodes,
            "lines": [_line_json(l) for l in ep.lines]}


def _parse_lines(raw) -> list[ScriptLine]:
    if not isinstance(raw, list):
        raise ValueError("lines 형식이 올바르지 않습니다.")
    if len(raw) > MAX_LINES_PER_EPISODE:
        raise ValueError(f"한 화의 행은 {MAX_LINES_PER_EPISODE}개 이하여야 합니다.")
    lines = []
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{i}행 형식이 올바르지 않습니다.")
        try:
            LineType(item.get("type"))
            Special(item.get("special", ""))
        except ValueError:
            raise ValueError(f"{i}행: 행 종류 또는 특수 장면 값이 올바르지 않습니다.") from None
        for key, limit in (("text", MAX_TEXT_LEN), ("character", MAX_FIELD_LEN),
                           ("scene", MAX_FIELD_LEN), ("note", MAX_TEXT_LEN)):
            value = item.get(key, "")
            if not isinstance(value, str):
                raise ValueError(f"{i}행: {key} 값이 올바르지 않습니다.")
            if len(value) > limit:
                raise ValueError(f"{i}행: {key} 는 {limit}자 이하여야 합니다.")
        clean = {k: item.get(k) for k in (
            "type", "text", "character", "scene", "note", "special", "muffled",
            "speaker_uncertain", "text_uncertain", "scene_uncertain", "hints", "speaker_confidence")
            if k in item}
        clean["character"] = clean.get("character", "").strip().rstrip("?").strip()
        clean["hints"] = [h for h in clean.get("hints", []) if isinstance(h, str)][:10]
        for flag in ("muffled", "speaker_uncertain", "text_uncertain", "scene_uncertain"):
            clean[flag] = bool(clean.get(flag, False))
        conf = clean.get("speaker_confidence")
        clean["speaker_confidence"] = conf if isinstance(conf, (int, float)) else None
        lines.append(ScriptLine.from_dict(clean))
    return lines


@router.put("/api/projects/{project_id}/script/episodes/{index}")
def save_episode(project_id: int, index: int, payload: dict = Body(...), db: Session = Depends(get_db)):
    job = conversion_service.latest_job(db, project_id)
    if job is not None and job.is_active:
        return JSONResponse({"error": "AI 변환이 진행 중일 때는 저장할 수 없습니다. 변환이 끝난 뒤 다시 저장해 주세요."},
                            status_code=409)
    try:
        lines = _parse_lines(payload.get("lines"))
        ws = script_store.replace_episode(project_id, index, lines)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("웹 편집 저장 오류: project=%s index=%s", project_id, index)
        return JSONResponse({"error": "저장하지 못했습니다. (logs/app.log 참고)"}, status_code=500)
    ep = ws.script.episodes[index]
    return {"ok": True, "review": script_store.review_count(ep.lines), "lines": [_line_json(l) for l in ep.lines],
            "summary": script_store.summary(ws)}


# ------------------------------------------------------------------ 일괄 변경 / 버전


@router.post("/projects/{project_id}/script/rename")
def rename_character(project_id: int, old: str = Form(""), new: str = Form(""), back: str = Form(""),
                     db: Session = Depends(get_db)):
    def go(msg: str = "", error: str = ""):
        url = _editor_url(project_id, msg=msg, error=error)
        if back == "characters":
            url = url.replace("/script?", "/script/characters?", 1)
        return RedirectResponse(url, status_code=303)

    job = conversion_service.latest_job(db, project_id)
    if job is not None and job.is_active:
        return go(error="AI 변환 중에는 배역을 바꿀 수 없습니다.")
    try:
        count = script_store.rename_character(project_id, old, new)
    except ValueError as exc:
        return go(error=str(exc))
    return go(msg=f"'{old.strip()}' → '{new.strip()}' {count}행 변경")


@router.post("/projects/{project_id}/script/versions")
def save_version(project_id: int, note: str = Form(""), db: Session = Depends(get_db)):
    version = script_store.create_version(db, project_id, SOURCE_WEB, note.strip() or "웹 편집 버전 저장")
    if version is None:
        return RedirectResponse(_editor_url(project_id, error="작업본이 없습니다."), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"v{version.version} 으로 저장했습니다."), status_code=303)


@router.post("/projects/{project_id}/script/versions/{version_id}/restore")
def restore_version(project_id: int, version_id: int, db: Session = Depends(get_db)):
    job = conversion_service.latest_job(db, project_id)
    if job is not None and job.is_active:
        return RedirectResponse(_editor_url(project_id, error="AI 변환 중에는 되돌릴 수 없습니다."), status_code=303)
    try:
        version = script_store.restore_version(db, project_id, version_id)
    except ValueError as exc:
        return RedirectResponse(_editor_url(project_id, error=str(exc)), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"되돌렸습니다. (새 버전 v{version.version})"), status_code=303)


# ------------------------------------------------------------------ 다운로드 / 업로드


@router.get("/projects/{project_id}/script.xlsx")
def download_script(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        data, filename = conversion_service.build_working_xlsx(project)
    except FileNotFoundError as exc:
        return _not_found(request, str(exc))
    return _xlsx_response(data, filename, f"script_{project_id}.xlsx")


@router.post("/projects/{project_id}/script/upload", response_class=HTMLResponse)
def upload_script(project_id: int, request: Request, file: UploadFile | None = File(None),
                  db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    job = conversion_service.latest_job(db, project_id)
    if job is not None and job.is_active:
        return RedirectResponse(_editor_url(project_id, error="AI 변환 중에는 업로드할 수 없습니다."), status_code=303)
    try:
        data = file.file.read(script_upload.config.MAX_UPLOAD_SIZE_BYTES + 1) if file else b""
        preview = script_upload.read_upload(project_id, file.filename if file else None, data)
    except script_upload.UploadError as exc:
        logger.warning("대본 XLSX 업로드 거부: project=%s: %s", project_id, exc)
        return RedirectResponse(_editor_url(project_id, error=str(exc)), status_code=303)
    except Exception:
        logger.exception("대본 XLSX 업로드 오류: project=%s", project_id)
        return RedirectResponse(_editor_url(project_id, error="업로드한 파일을 읽지 못했습니다. (logs/app.log 참고)"),
                                status_code=303)
    finally:
        if file:
            file.file.close()
    return templates.TemplateResponse(request, "script_upload_preview.html",
                                      {"project": project, "preview": preview})


@router.post("/projects/{project_id}/script/upload/apply")
def apply_upload(project_id: int, db: Session = Depends(get_db)):
    try:
        version = script_upload.apply_pending(db, project_id)
    except script_upload.UploadError as exc:
        return RedirectResponse(_editor_url(project_id, error=str(exc)), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"업로드 내용을 반영했습니다. (v{version.version})"),
                            status_code=303)


@router.post("/projects/{project_id}/script/upload/cancel")
def cancel_upload(project_id: int):
    script_upload.discard_pending(project_id)
    return RedirectResponse(_editor_url(project_id, msg="업로드를 취소했습니다."), status_code=303)
