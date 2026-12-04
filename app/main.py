"""AI Audio Drama Studio - FastAPI 진입점.

실행: uvicorn app.main:app --reload
"""
import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config
from app.database import init_db
from app.routers import audiobook, bible, projects, script
from app.services import ai_job, bible_service, conversion_service, job_numbering, project_files, work_binding  # noqa: F401  (bible_service: 인물표 생성 종류를 ai_job 에 등록)


def setup_logging() -> None:
    """콘솔과 logs/app.log 파일에 로그를 남긴다."""
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(getattr(h, "_ads_handler", False) for h in root.handlers):
        return  # 중복 설정 방지 (--reload 시)

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    file_handler = RotatingFileHandler(
        config.LOG_DIR / "app.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler._ads_handler = True
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler._ads_handler = True

    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console_handler)


setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    job_numbering.number_existing_jobs()  # 예전 작업 기록에 작품별 순번 (처음 한 번만, 바꾸기 전 DB 백업)
    work_binding.migrate_notes()  # 예전 버전 메모의 변환 연결을 묶임 표로 (옮길 것이 있을 때만, 옮기기 전 DB 백업)
    ai_job.recover_interrupted()  # 변환·인물표 생성: 끝나지 못한 AI 작업을 실패로 표시
    conversion_service.migrate_legacy_results()
    work_binding.purge_orphans()  # 변환 기록을 모두 지운 작업본 정리
    project_files.purge_leftovers()  # 작품 삭제 때 다 지우지 못한 폴더가 있으면 다시 지움
    bible_service.migrate_legacy()  # 차수 구분 전 인물표(bible/bible.json) → 1차 인물표
    logger.info("서버 시작: DB=%s, 업로드 폴더=%s", config.DATABASE_PATH, config.UPLOAD_DIR)
    yield
    logger.info("서버 종료")


app = FastAPI(title=config.APP_NAME, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "app" / "static")), name="static")
app.include_router(projects.router)
app.include_router(script.router)
app.include_router(bible.router)
app.include_router(audiobook.router)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """404, 413 등 HTTP 오류를 사용자 친화적인 화면으로 보여준다."""
    if exc.status_code == 404:
        message = "요청한 페이지를 찾을 수 없습니다."
    else:
        message = f"요청을 처리할 수 없습니다. ({exc.status_code})"
    logger.warning("HTTP %s: %s %s", exc.status_code, request.method, request.url.path)
    return projects.templates.TemplateResponse(
        request, "not_found.html", {"message": message}, status_code=exc.status_code
    )


FAVICON_PATH = config.BASE_DIR / "app" / "static" / "favicon.ico"


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """브라우저가 기본으로 요청하는 /favicon.ico (페이지의 <link rel="icon"> 과 같은 파일)."""
    return FileResponse(FAVICON_PATH, media_type="image/x-icon")


@app.get("/health")
def health():
    """서버 동작 확인용."""
    return {"status": "ok"}
