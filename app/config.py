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

# 원고 (신규 등록·원고 추가에서 올리는 DOCX·PDF, PDF 는 Word 로 변환해 원고로 씀)
MAX_SOURCE_SIZE_MB = int(os.getenv("MAX_SOURCE_SIZE_MB", "500"))  # 한 파일 최대
MAX_SOURCE_SIZE_BYTES = MAX_SOURCE_SIZE_MB * 1024 * 1024
# 이보다 크면 원고 조각으로 나눈다 (PDF 는 쪽 경계, Word 는 그림을 뺀 뒤 문단 경계). 원고 교체(조각 하나) 최대이기도 함
SPLIT_SIZE_MB = int(os.getenv("SPLIT_SIZE_MB", "50"))
SPLIT_SIZE_BYTES = SPLIT_SIZE_MB * 1024 * 1024

# 대본 생성: 해설 한 셀의 최대 글자 수 (넘으면 단락 경계에서 다음 행으로 나눔)
NARRATION_MAX_CHARS = int(os.getenv("NARRATION_MAX_CHARS", "500"))

# 대본 XLSX 템플릿 (테마 색·글꼴·열 너비를 유지하기 위해 이 파일을 열어서 채운다)
SCRIPT_TEMPLATE_PATH = BASE_DIR / "app" / "resources" / "script_template.xlsx"

# ==================================================================== AI 공급자
# .env 의 AI_PROVIDER 로 고른다: gemini | openai | claude-cli | claude-api
# (지시서 003~005 의 CLAUDE_BACKEND=cli|api 설정도 AI_PROVIDER 가 없을 때 계속 인식)
# API 키는 각 SDK 가 환경변수에서 직접 읽는다. 코드/로그에 남기지 않는다.
AI_PROVIDER = os.getenv("AI_PROVIDER", "").strip().lower()
AI_PROVIDERS = ("gemini", "openai", "claude-cli", "claude-api")

# 공통: 한 번의 호출에 보낼 최대 초안 행 수, 화자 확정 기준
CONVERT_CHUNK_LINES = int(os.getenv("CONVERT_CHUNK_LINES", "300"))
SPEAKER_CONFIDENCE_THRESHOLD = float(os.getenv("SPEAKER_CONFIDENCE_THRESHOLD", "0.8"))
AI_TIMEOUT = int(os.getenv("AI_TIMEOUT", os.getenv("CLAUDE_CLI_TIMEOUT", "1800")))  # 한 번 호출 최대 대기(초)

# ---- Google Gemini (AI_PROVIDER=gemini) ----
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-carbon")  # 목록: python -m tools.list_models
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "").strip().lower()  # 비우면 모델 기본값 (low | high 등)
GEMINI_MAX_OUTPUT_TOKENS = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "65536"))  # 모델 최대치를 넘으면 자동으로 줄임

# ---- OpenAI / ChatGPT (AI_PROVIDER=openai) ----
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5")
OPENAI_REASONING_EFFORT = os.getenv("OPENAI_REASONING_EFFORT", "medium").strip().lower()  # 비우면 모델 기본값
OPENAI_MAX_OUTPUT_TOKENS = int(os.getenv("OPENAI_MAX_OUTPUT_TOKENS", "64000"))

# ---- Claude (AI_PROVIDER=claude-cli / claude-api) ----
# claude-cli: 이 PC의 Claude Code CLI(`claude -p`) → Claude 요금제 사용량에서 차감 (개인 로컬 POC용)
# claude-api: Anthropic API 키 → 토큰 과금
CLAUDE_BACKEND = os.getenv("CLAUDE_BACKEND", "cli").strip().lower()  # (예전 설정, AI_PROVIDER 가 우선)
CLAUDE_CLI_PATH = os.getenv("CLAUDE_CLI_PATH", "claude")
CLAUDE_CLI_TIMEOUT = AI_TIMEOUT
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
CLAUDE_EFFORT = os.getenv("CLAUDE_EFFORT", "medium")  # low | medium | high | xhigh | max
CLAUDE_MAX_TOKENS = int(os.getenv("CLAUDE_MAX_TOKENS", "64000"))

# ---- 비용 추정용 단가 (USD / 100만 토큰) — 공급자별. 모델을 바꾸면 함께 바꾼다. 0이면 비용 0으로 표시
PRICE_INPUT_PER_M = float(os.getenv("PRICE_INPUT_PER_M", "4.0"))  # Claude (예전 이름 유지)
PRICE_OUTPUT_PER_M = float(os.getenv("PRICE_OUTPUT_PER_M", "20.0"))
PRICE_CACHE_WRITE_PER_M = float(os.getenv("PRICE_CACHE_WRITE_PER_M", "5.0"))
PRICE_CACHE_READ_PER_M = float(os.getenv("PRICE_CACHE_READ_PER_M", "0.2"))


def _price(prefix: str, kind: str) -> float:
    return float(os.getenv(f"{prefix}_PRICE_{kind}_PER_M", "0") or 0)


PROMPT_DIR = BASE_DIR / "app" / "resources" / "prompts"
SCRIPT_GUIDE_PATH = BASE_DIR / "docs" / "script_guide.md"


def ai_provider() -> str:
    if AI_PROVIDER:
        return AI_PROVIDER
    return "claude-api" if CLAUDE_BACKEND == "api" else "claude-cli" if CLAUDE_BACKEND == "cli" else CLAUDE_BACKEND


def ai_model() -> str:
    p = ai_provider()
    return {"gemini": GEMINI_MODEL, "openai": OPENAI_MODEL}.get(p, CLAUDE_MODEL)


def ai_effort() -> str:
    p = ai_provider()
    if p == "gemini":
        return GEMINI_THINKING_LEVEL or "기본"
    if p == "openai":
        return OPENAI_REASONING_EFFORT or "기본"
    return CLAUDE_EFFORT


def ai_prices() -> dict:
    p = ai_provider()
    if p.startswith("claude"):
        return {"input": PRICE_INPUT_PER_M, "output": PRICE_OUTPUT_PER_M,
                "cache_write": PRICE_CACHE_WRITE_PER_M, "cache_read": PRICE_CACHE_READ_PER_M}
    prefix = "GEMINI" if p == "gemini" else "OPENAI"
    return {"input": _price(prefix, "INPUT"), "output": _price(prefix, "OUTPUT"),
            "cache_write": _price(prefix, "CACHE_WRITE"), "cache_read": _price(prefix, "CACHE_READ")}


def anthropic_workspace_id() -> str:
    """워크스페이스에 묶이지 않은 API 키를 쓸 때 필요한 워크스페이스 ID (선택)."""
    return os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()


def anthropic_api_key_configured() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY", "").strip())


def _key_set(name: str) -> bool:
    return bool(os.getenv(name, "").strip())


def ai_backend_problem() -> str | None:
    """AI 기능을 시작할 수 없는 설정 문제가 있으면 안내 문구를, 없으면 None."""
    import shutil

    p = ai_provider()
    restart = " .env 파일에 넣고 서버를 다시 시작해 주세요."
    if p == "gemini":
        if not (_key_set("GEMINI_API_KEY") or _key_set("GOOGLE_API_KEY")):
            return "GEMINI_API_KEY 가 설정되지 않았습니다. Google AI Studio 에서 발급한 키를" + restart
        return None
    if p == "openai":
        return None if _key_set("OPENAI_API_KEY") else "OPENAI_API_KEY 가 설정되지 않았습니다. OpenAI API 키를" + restart
    if p == "claude-api":
        return None if anthropic_api_key_configured() else "ANTHROPIC_API_KEY 가 설정되지 않았습니다. API 키를" + restart
    if p == "claude-cli":
        if shutil.which(CLAUDE_CLI_PATH) is None:
            return f"Claude Code CLI({CLAUDE_CLI_PATH})를 찾을 수 없습니다. 설치 후 다시 시도하거나 .env 의 CLAUDE_CLI_PATH 를 확인해 주세요."
        return None
    return f"AI_PROVIDER 값이 올바르지 않습니다: {p} ({', '.join(AI_PROVIDERS)} 중 하나)"


claude_backend_problem = ai_backend_problem  # 예전 이름 (호환)


# 입력값 길이 제한
TITLE_MAX_LENGTH = 100
DESCRIPTION_MAX_LENGTH = 2000
FILENAME_MAX_LENGTH = 200
