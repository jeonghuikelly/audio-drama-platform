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

# ---- Claude 연동 방식 (AI 대본 변환) ----
# cli: 이 PC의 Claude Code CLI(`claude -p`) 사용 → Claude 요금제 사용량에서 차감 (개인 로컬 POC용)
# api: Anthropic API 키 사용 → 토큰 사용량만큼 별도 과금 (서비스 운영용)
CLAUDE_BACKEND = os.getenv("CLAUDE_BACKEND", "cli").strip().lower()
CLAUDE_CLI_PATH = os.getenv("CLAUDE_CLI_PATH", "claude")
CLAUDE_CLI_TIMEOUT = int(os.getenv("CLAUDE_CLI_TIMEOUT", "1800"))  # 한 구간 최대 대기 시간(초)

# ---- Claude API (AI 대본 변환) ----
# API 키는 .env 의 ANTHROPIC_API_KEY 에서 SDK가 직접 읽는다. (코드/로그에 남기지 않음)
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
CLAUDE_EFFORT = os.getenv("CLAUDE_EFFORT", "medium")  # low | medium | high | xhigh | max
CLAUDE_MAX_TOKENS = int(os.getenv("CLAUDE_MAX_TOKENS", "64000"))
# 한 번의 API 호출에 보낼 최대 초안 행 수 (긴 화는 여러 번에 나눠 보냄)
CONVERT_CHUNK_LINES = int(os.getenv("CONVERT_CHUNK_LINES", "300"))
# 화자 확신도가 이 값 이상일 때만 배역을 확정 (미만이면 "이름?" 노란색)
SPEAKER_CONFIDENCE_THRESHOLD = float(os.getenv("SPEAKER_CONFIDENCE_THRESHOLD", "0.8"))
# 비용 추정용 단가 (USD / 100만 토큰). 모델을 바꾸면 .env 에서 함께 바꾼다.
PRICE_INPUT_PER_M = float(os.getenv("PRICE_INPUT_PER_M", "4.0"))
PRICE_OUTPUT_PER_M = float(os.getenv("PRICE_OUTPUT_PER_M", "20.0"))
PRICE_CACHE_WRITE_PER_M = float(os.getenv("PRICE_CACHE_WRITE_PER_M", "5.0"))
PRICE_CACHE_READ_PER_M = float(os.getenv("PRICE_CACHE_READ_PER_M", "0.2"))

PROMPT_DIR = BASE_DIR / "app" / "resources" / "prompts"
SCRIPT_GUIDE_PATH = BASE_DIR / "docs" / "script_guide.md"


def anthropic_workspace_id() -> str:
    """워크스페이스에 묶이지 않은 API 키를 쓸 때 필요한 워크스페이스 ID (선택)."""
    return os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()


def anthropic_api_key_configured() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY", "").strip())


def claude_backend_problem() -> str | None:
    """AI 변환을 시작할 수 없는 설정 문제가 있으면 안내 문구를, 없으면 None."""
    import shutil

    if CLAUDE_BACKEND == "api":
        if not anthropic_api_key_configured():
            return "ANTHROPIC_API_KEY 가 설정되지 않았습니다. .env 파일에 API 키를 넣고 서버를 다시 시작해 주세요."
        return None
    if CLAUDE_BACKEND == "cli":
        if shutil.which(CLAUDE_CLI_PATH) is None:
            return f"Claude Code CLI({CLAUDE_CLI_PATH})를 찾을 수 없습니다. 설치 후 다시 시도하거나 .env 의 CLAUDE_CLI_PATH 를 확인해 주세요."
        return None
    return f"CLAUDE_BACKEND 값이 올바르지 않습니다: {CLAUDE_BACKEND} (cli 또는 api)"


# 입력값 길이 제한
TITLE_MAX_LENGTH = 100
DESCRIPTION_MAX_LENGTH = 2000
FILENAME_MAX_LENGTH = 200
