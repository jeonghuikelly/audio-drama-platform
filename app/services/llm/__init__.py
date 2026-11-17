"""AI 공급자 연결 (교체형).

.env 의 AI_PROVIDER 로 공급자를 고른다.
  gemini      : Google Gemini API (GEMINI_API_KEY)
  openai      : OpenAI(ChatGPT) API (OPENAI_API_KEY)
  claude-cli  : Claude Code CLI (Claude 요금제 로그인)
  claude-api  : Anthropic API (ANTHROPIC_API_KEY)

모든 공급자는 같은 형태로 동작한다:
  call(system, user, schema) → (JSON 결과 dict, Usage)
  - system: 지시문, user: 원고 등 요청 내용, schema: 응답 JSON 형식 (모든 항목 필수, 정의 외 항목 금지)
"""
from dataclasses import dataclass

from app import config


class LLMError(Exception):
    """사용자에게 보여줄 AI 호출 오류."""


class OutputTooLongError(LLMError):
    """응답이 출력 한도에 걸려 잘림 → 호출하는 쪽에서 요청을 나눠 재시도."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cache_read_tokens += other.cache_read_tokens

    @property
    def cost_usd(self) -> float:
        p = config.ai_prices()
        return (
            self.input_tokens * p["input"] + self.output_tokens * p["output"]
            + self.cache_write_tokens * p["cache_write"] + self.cache_read_tokens * p["cache_read"]
        ) / 1_000_000


PROVIDER_LABELS = {
    "gemini": "Google Gemini API",
    "openai": "OpenAI (ChatGPT) API",
    "claude-cli": "Claude Code CLI",
    "claude-api": "Anthropic Claude API",
}
BILLING = {
    "gemini": "API 토큰 과금",
    "openai": "API 토큰 과금",
    "claude-cli": "Claude 요금제 사용량",
    "claude-api": "API 토큰 과금",
}


def provider() -> str:
    return config.ai_provider()


def info() -> dict:
    """화면 표시·작업 기록용 현재 공급자 정보."""
    p = provider()
    return {
        "provider": p,
        "label": PROVIDER_LABELS.get(p, p),
        "billing": BILLING.get(p, ""),
        "model": config.ai_model(),
        "effort": config.ai_effort(),
        "subscription": p == "claude-cli",  # 요금제 방식이면 비용은 "API 환산"
    }


def job_model_label() -> str:
    """작업 기록(model 열)에 남길 문자열: '공급자/모델'."""
    return f"{provider()}/{config.ai_model()}"[:50]


def cache_parts() -> list[str]:
    """AI 결과 캐시 키에 넣을 값. 공급자/모델이 바뀌면 캐시도 따로 쓴다.
    (Claude 는 지시서 003~005 때 만든 캐시를 계속 쓸 수 있도록 예전과 같은 값을 쓴다)"""
    p = provider()
    if p.startswith("claude"):
        return [config.CLAUDE_MODEL, config.CLAUDE_EFFORT]
    return [p, config.ai_model(), config.ai_effort()]


def problem() -> str | None:
    """설정 문제가 있으면 안내 문구, 없으면 None."""
    return config.ai_backend_problem()


def call(system: str, user: str, schema: dict) -> tuple[dict, Usage]:
    p = provider()
    if p == "gemini":
        from app.services.llm import gemini_provider
        return gemini_provider.call(system, user, schema)
    if p == "openai":
        from app.services.llm import openai_provider
        return openai_provider.call(system, user, schema)
    if p == "claude-api":
        from app.services.llm import claude_provider
        return claude_provider.call_api(system, user, schema)
    if p == "claude-cli":
        from app.services.llm import claude_provider
        return claude_provider.call_cli(system, user, schema)
    raise LLMError(f"AI_PROVIDER 값이 올바르지 않습니다: {p} (gemini, openai, claude-cli, claude-api 중 하나)")
