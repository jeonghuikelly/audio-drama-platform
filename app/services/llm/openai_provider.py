"""OpenAI(ChatGPT) API 연결 (공식 SDK openai, Responses API).

- API 키: .env 의 OPENAI_API_KEY (SDK가 직접 읽음)
- 응답 형식: text.format = json_schema (strict) 로 JSON 형식 강제
"""
import json
import logging

from app import config
from app.services.llm import LLMError, OutputTooLongError, Usage

logger = logging.getLogger(__name__)


def call(system: str, user: str, schema: dict) -> tuple[dict, Usage]:
    import openai

    client = openai.OpenAI(timeout=config.AI_TIMEOUT, max_retries=3)
    kwargs = dict(
        model=config.OPENAI_MODEL,
        instructions=system,
        input=user,
        max_output_tokens=config.OPENAI_MAX_OUTPUT_TOKENS,
        text={"format": {"type": "json_schema", "name": "result", "schema": schema, "strict": True}},
    )
    if config.OPENAI_REASONING_EFFORT:
        kwargs["reasoning"] = {"effort": config.OPENAI_REASONING_EFFORT}
    try:
        resp = client.responses.create(**kwargs)
    except openai.AuthenticationError as exc:
        raise LLMError("OpenAI API 키가 올바르지 않습니다. .env 의 OPENAI_API_KEY 를 확인해 주세요.") from exc
    except openai.PermissionDeniedError as exc:
        raise LLMError("OpenAI API 키에 이 모델을 사용할 권한이 없습니다.") from exc
    except openai.NotFoundError as exc:
        raise LLMError(f"OpenAI 모델을 찾을 수 없습니다: {config.OPENAI_MODEL} — "
                       "`python -m tools.list_models` 로 확인해 .env 의 OPENAI_MODEL 을 바꿔 주세요.") from exc
    except openai.RateLimitError as exc:
        raise LLMError("OpenAI 사용량 한도 또는 잔액 부족입니다. 결제 상태를 확인하거나 잠시 후 다시 시도해 주세요.") from exc
    except openai.BadRequestError as exc:
        raise LLMError(f"OpenAI API 요청 오류(400): {getattr(exc, 'message', exc)}") from exc
    except openai.APIStatusError as exc:
        raise LLMError(f"OpenAI API 오류({exc.status_code}): {getattr(exc, 'message', exc)}") from exc
    except openai.APIConnectionError as exc:
        raise LLMError("OpenAI API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from exc

    u = getattr(resp, "usage", None)
    cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0 if u else 0
    usage = Usage(
        input_tokens=max(0, (getattr(u, "input_tokens", 0) or 0) - cached),
        output_tokens=getattr(u, "output_tokens", 0) or 0,
        cache_read_tokens=cached,
    )
    logger.info("OpenAI 응답: id=%s model=%s status=%s in=%d out=%d cache_r=%d",
                getattr(resp, "id", ""), config.OPENAI_MODEL, getattr(resp, "status", ""),
                usage.input_tokens, usage.output_tokens, usage.cache_read_tokens)

    if getattr(resp, "status", "") == "incomplete":
        reason = getattr(getattr(resp, "incomplete_details", None), "reason", "")
        if reason == "max_output_tokens":
            raise OutputTooLongError("응답이 출력 한도를 넘었습니다.")
        raise LLMError(f"OpenAI 응답이 중간에 멈췄습니다. (사유: {reason or '미상'})")
    for item in getattr(resp, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", "") == "refusal":
                raise LLMError("AI가 이 구간의 처리를 거절했습니다.")
    text = getattr(resp, "output_text", "") or ""
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as exc:
        logger.error("OpenAI 응답 JSON 파싱 실패: %s", text[:500])
        raise LLMError("AI 응답 형식이 올바르지 않습니다.") from exc
