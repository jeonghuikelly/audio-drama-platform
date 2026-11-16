"""애플리케이션 설정.

모든 설정값은 .env 파일(또는 환경변수)에서 읽는다.
API Key, 비밀번호 등은 절대 코드에 직접 쓰지 않는다.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

# 프로젝트 루트 폴더 (audio-drama-platform/)
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def _resolve_path(value: str) -> Path:
    """상대경로이면 프로젝트 루트 기준으로 바꾼다."""
    path = Path(value)
    return path if path.is_absolute() else BASE_DIR / path


APP_NAME = "AI Audio Drama Studio"

# SQLite 데이터베이스 파일 위치
DATABASE_PATH = _resolve_path(os.getenv("DATABASE_PATH", "data/app.db"))

# 업로드 원고 저장 폴더
UPLOAD_DIR = _resolve_path(os.getenv("UPLOAD_DIR", "data/uploads"))

# 로그 파일 폴더
LOG_DIR = _resolve_path(os.getenv("LOG_DIR", "logs"))

# 업로드 최대 용량 (MB)
MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "20"))
MAX_UPLOAD_SIZE_BYTES = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# 허용 확장자
ALLOWED_EXTENSIONS = {".docx"}

# 대본 생성: 해설 한 셀의 최대 글자 수 (넘으면 단락 경계에서 다음 행으로 나눔)
NARRATION_MAX_CHARS = int(os.getenv("NARRATION_MAX_CHARS", "500"))

# 대본 XLSX 템플릿 (테마 색·글꼴·열 너비를 유지하기 위해 이 파일을 열어서 채운다)
SCRIPT_TEMPLATE_PATH = BASE_DIR / "app" / "resources" / "script_template.xlsx"

# 입력값 길이 제한
TITLE_MAX_LENGTH = 100
DESCRIPTION_MAX_LENGTH = 2000
FILENAME_MAX_LENGTH = 200
