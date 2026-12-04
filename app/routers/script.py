"""작업본 대본: 웹 편집 화면, 저장 API, 다운로드, XLSX 재업로드, 버전.

작업본이 여러 개일 수 있다 (작업본 1, 2 …). 모든 주소는 ?work=번호 로 작업본을 고른다.
번호가 없으면 작업본 1 (예전 주소 그대로 동작).
"""
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.script import LineType, ScriptLine, Special
from app.models.script_version import SOURCE_WEB
from app.routers.projects import _xlsx_response, templates
from app.services import (ai_job, bible_service, conversion_service, project_service, script_store, script_upload,
                          stage_service, work_binding)

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_LINES_PER_EPISODE = 5000
MAX_TEXT_LEN = 10000
MAX_FIELD_LEN = 500

NO_WORKING = "작업본 대본이 없습니다. 먼저 작품 상세 화면에서 AI 대본 변환을 실행해 주세요."


def _bible_ref(project_id: int) -> dict:
    """대본 작업 때 참고할 인물표: 최종이 있으면 최종, 없으면 초안 (각색하며 원작의 인물을 확인).

    links: 볼 수 있는 인물표 링크 (최종이 앞), kind: 기준 이름, descriptions: 배역명 → 인물 설명
    """
    links = [{"stage": s, "kind": stage_service.bible_kind(s)}
             for s in reversed(bible_service.stages_with_bible(project_id))]
    ref = bible_service.reference(project_id)
    if ref is None:
        return {"links": links, "kind": "", "descriptions": {}}
    stage, bible = ref
    return {"links": links, "kind": stage_service.bible_kind(stage),
            "descriptions": {c.name: c.description or "(설명 없음)" for c in bible.characters}}


def _not_found(request: Request, message: str = "작품을 찾을 수 없습니다."):
    return templates.TemplateResponse(request, "not_found.html", {"message": message}, status_code=404)


def _work_query(work: int) -> dict:
    """주소에 붙일 작업본 번호. (작업본 1 은 붙이지 않아 예전 주소와 같음)"""
    return {"work": work} if work != 1 else {}


def _editor_url(project_id: int, msg: str = "", error: str = "", work: int = 1) -> str:
    params = _work_query(work)
    if msg:
        params["msg"] = msg
    elif error:
        params["error"] = error
    url = f"/projects/{project_id}/script"
    return f"{url}?{urlencode(params)}" if params else url


# ------------------------------------------------------------------ 편집 화면


@router.get("/projects/{project_id}/script", response_class=HTMLResponse)
def script_editor(project_id: int, request: Request, work: int = 1, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    ws = script_store.load_working(project_id, work)
    if ws is None:
        return _not_found(request, NO_WORKING)
    versions = script_store.list_versions(db, project_id, work=work)
    return templates.TemplateResponse(request, "script_editor.html", {
        "project": project,
        "work": work,
        "work_qs": urlencode(_work_query(work)),  # 주소 뒤에 붙일 '?work=2' (작업본 1 은 빈 값)
        "works": script_store.list_works(project_id),
        "episodes": script_store.episode_list(ws),
        "summary": script_store.summary(ws),
        "characters": sorted({l.character for e in ws.script.episodes for l in e.lines if l.character}),
        "versions": versions,
        "modified": not versions or not script_store.is_saved_as(project_id, versions[0], work),
        "sources": work_binding.view(db, project_id).sources.get(work, []),  # 결과가 들어간 변환 (#4, 1~2화)
        "converting": ai_job.blocking(db, project_id, "script_save", work) is not None,  # 이 작업본으로 변환 중
        "msg": request.query_params.get("msg", ""),
        "error": request.query_params.get("error", ""),
        "review_items": script_store.review_items(ws),
        "line_types": [t.value for t in LineType],
        "specials": [s.value for s in Special],
        "bible_ref": _bible_ref(project_id),
    })


@router.get("/projects/{project_id}/script/characters", response_class=HTMLResponse)
def character_list(project_id: int, request: Request, work: int = 1, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    ws = script_store.load_working(project_id, work)
    if ws is None:
        return _not_found(request, NO_WORKING)
    return templates.TemplateResponse(request, "script_characters.html", {
        "project": project, "work": work, "work_qs": urlencode(_work_query(work)),
        "characters": script_store.character_stats(ws),
        "bible_ref": _bible_ref(project_id),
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
def get_episode(project_id: int, index: int, work: int = 1):
    ws = script_store.load_working(project_id, work)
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
def save_episode(project_id: int, index: int, payload: dict = Body(...), work: int = 1,
                 db: Session = Depends(get_db)):
    if reason := ai_job.blocking(db, project_id, "script_save", work):
        return JSONResponse({"error": reason}, status_code=409)
    try:
        lines = _parse_lines(payload.get("lines"))
        ws = script_store.replace_episode(project_id, index, lines, work)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("웹 편집 저장 오류: project=%s 작업본 %s index=%s", project_id, work, index)
        return JSONResponse({"error": "저장하지 못했습니다. (logs/app.log 참고)"}, status_code=500)
    ep = ws.script.episodes[index]
    return {"ok": True, "review": script_store.review_count(ep.lines), "lines": [_line_json(l) for l in ep.lines],
            "summary": script_store.summary(ws)}


# ------------------------------------------------------------------ 일괄 변경 / 버전


@router.post("/projects/{project_id}/script/rename")
def rename_character(project_id: int, old: str = Form(""), new: str = Form(""), back: str = Form(""),
                     work: int = 1, db: Session = Depends(get_db)):
    def go(msg: str = "", error: str = ""):
        url = _editor_url(project_id, msg=msg, error=error, work=work)
        if back == "characters":
            url = url.replace("/script?", "/script/characters?", 1)
        return RedirectResponse(url, status_code=303)

    if reason := ai_job.blocking(db, project_id, "script_rename", work):
        return go(error=reason)
    try:
        count = script_store.rename_character(project_id, old, new, work)
    except ValueError as exc:
        return go(error=str(exc))
    return go(msg=f"'{old.strip()}' → '{new.strip()}' {count}행 변경")


@router.post("/projects/{project_id}/script/versions")
def save_version(project_id: int, note: str = Form(""), work: int = 1, db: Session = Depends(get_db)):
    version = script_store.create_version(db, project_id, SOURCE_WEB, note.strip() or "웹 편집 버전 저장", work=work)
    if version is None:
        return RedirectResponse(_editor_url(project_id, error="작업본이 없습니다.", work=work), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"v{version.version} 으로 저장했습니다.", work=work),
                            status_code=303)


@router.post("/projects/{project_id}/script/versions/{version_id}/restore")
def restore_version(project_id: int, version_id: int, work: int = 1, db: Session = Depends(get_db)):
    if reason := ai_job.blocking(db, project_id, "script_restore", work):
        return RedirectResponse(_editor_url(project_id, error=reason, work=work),
                                status_code=303)
    try:
        version = script_store.restore_version(db, project_id, version_id, work)
    except ValueError as exc:
        return RedirectResponse(_editor_url(project_id, error=str(exc), work=work), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"되돌렸습니다. (새 버전 v{version.version})", work=work),
                            status_code=303)


# ------------------------------------------------------------------ 다운로드 / 업로드


@router.get("/projects/{project_id}/script.xlsx")
def download_script(project_id: int, request: Request, work: int = 1, db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    try:
        data, filename = conversion_service.build_working_xlsx(db, project, work)
    except FileNotFoundError as exc:
        return _not_found(request, str(exc))
    return _xlsx_response(data, filename, f"script_{project_id}_{work}.xlsx")


@router.post("/projects/{project_id}/script/upload", response_class=HTMLResponse)
def upload_script(project_id: int, request: Request, file: UploadFile | None = File(None), work: int = 1,
                  db: Session = Depends(get_db)):
    project = project_service.get_project(db, project_id)
    if project is None:
        return _not_found(request)
    if script_store.load_working(project_id, work) is None:  # 없는 작업본 번호로 새 작업본이 생기지 않게
        return _not_found(request, NO_WORKING)
    if reason := ai_job.blocking(db, project_id, "script_upload", work):
        return RedirectResponse(_editor_url(project_id, error=reason, work=work),
                                status_code=303)
    try:
        data = file.file.read(script_upload.config.MAX_UPLOAD_SIZE_BYTES + 1) if file else b""
        preview = script_upload.read_upload(project_id, file.filename if file else None, data, work)
    except script_upload.UploadError as exc:
        logger.warning("대본 XLSX 업로드 거부: project=%s 작업본 %s: %s", project_id, work, exc)
        return RedirectResponse(_editor_url(project_id, error=str(exc), work=work), status_code=303)
    except Exception:
        logger.exception("대본 XLSX 업로드 오류: project=%s 작업본 %s", project_id, work)
        return RedirectResponse(_editor_url(project_id, error="업로드한 파일을 읽지 못했습니다. (logs/app.log 참고)",
                                            work=work), status_code=303)
    finally:
        if file:
            file.file.close()
    return templates.TemplateResponse(request, "script_upload_preview.html",
                                      {"project": project, "preview": preview, "work": work,
                                       "work_qs": urlencode(_work_query(work))})


@router.post("/projects/{project_id}/script/upload/apply")
def apply_upload(project_id: int, work: int = 1, db: Session = Depends(get_db)):
    if script_store.load_working(project_id, work) is None:
        return RedirectResponse(_editor_url(project_id, error="작업본이 없습니다.", work=work), status_code=303)
    if reason := ai_job.blocking(db, project_id, "script_upload", work):  # 미리보기 뒤에 변환이 시작됐으면
        return RedirectResponse(_editor_url(project_id, error=reason, work=work), status_code=303)
    try:
        version = script_upload.apply_pending(db, project_id, work)
    except script_upload.UploadError as exc:
        return RedirectResponse(_editor_url(project_id, error=str(exc), work=work), status_code=303)
    return RedirectResponse(_editor_url(project_id, msg=f"업로드 내용을 반영했습니다. (v{version.version})", work=work),
                            status_code=303)


@router.post("/projects/{project_id}/script/upload/cancel")
def cancel_upload(project_id: int, work: int = 1):
    script_upload.discard_pending(project_id, work)
    return RedirectResponse(_editor_url(project_id, msg="업로드를 취소했습니다.", work=work), status_code=303)
