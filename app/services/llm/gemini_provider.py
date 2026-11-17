"""Google Gemini API 연결 (공식 SDK google-genai).

- API 키: .env 의 GEMINI_API_KEY (SDK가 직접 읽음)
- 응답 형식: response_json_schema 로 JSON 형식 강제
- 긴 응답도 끊기지 않도록 스트리밍으로 받아 합친다.
"""
import copy
import json
import logging
import time

from app import config
from app.services.llm import LLMError, OutputTooLongError, Usage

logger = logging.getLogger(__name__)

RETRY_CODES = {429, 500, 503}
RETRY_WAITS = (10, 30)  # 재시도 전 대기(초)
BLOCK_REASONS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"}


def _strip_additional_properties(schema):
    """일부 모델이 additionalProperties 를 지원하지 않을 때를 위한 대체 형식."""
    if isinstance(schema, dict):
        return {k: _strip_additional_properties(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_strip_additional_properties(v) for v in schema]
    return schema


_OUTPUT_LIMITS: dict[str, int] = {}  # 모델별 최대 출력 토큰 (한 번 조회 후 재사용)


def _max_output_tokens(client) -> int:
    """설정값과 모델의 최대 출력 중 작은 값. (예: gemini-4-carbon 은 32,768)"""
    model = config.GEMINI_MODEL
    if model not in _OUTPUT_LIMITS:
        try:
            _OUTPUT_LIMITS[model] = int(client.models.get(model=model).output_token_limit or 0)
        except Exception:  # 조회 실패 시 설정값 사용 (요청에서 오류가 나면 그때 안내)
            _OUTPUT_LIMITS[model] = 0
    limit = _OUTPUT_LIMITS[model]
    return min(config.GEMINI_MAX_OUTPUT_TOKENS, limit) if limit else config.GEMINI_MAX_OUTPUT_TOKENS


def _config(types, system: str, schema: dict, max_tokens: int):
    kwargs = dict(
        system_instruction=system,
        response_mime_type="application/json",
        response_json_schema=schema,
        max_output_tokens=max_tokens,
    )
    if config.GEMINI_THINKING_LEVEL:
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=config.GEMINI_THINKING_LEVEL)
    return types.GenerateContentConfig(**kwargs)


def _stream(client, types, system: str, user: str, schema: dict):
    parts, usage_meta, finish, block = [], None, None, None
    for chunk in client.models.generate_content_stream(
        model=config.GEMINI_MODEL, contents=user, config=_config(types, system, schema, _max_output_tokens(client))
    ):
        feedback = getattr(chunk, "prompt_feedback", None)
        if feedback is not None and getattr(feedback, "block_reason", None):
            block = str(getattr(feedback.block_reason, "name", feedback.block_reason))
        for cand in chunk.candidates or []:
            if cand.finish_reason:
                finish = getattr(cand.finish_reason, "name", str(cand.finish_reason))
            content = getattr(cand, "content", None)
            for part in (getattr(content, "parts", None) or []):
                if getattr(part, "text", None) and not getattr(part, "thought", False):
                    parts.append(part.text)
        if chunk.usage_metadata is not None:
            usage_meta = chunk.usage_metadata
    return "".join(parts), usage_meta, finish, block


def call(system: str, user: str, schema: dict) -> tuple[dict, Usage]:
    from google import genai
    from google.genai import errors, types

    client = genai.Client(http_options=types.HttpOptions(timeout=config.AI_TIMEOUT * 1000))  # 밀리초
    attempt = 0
    current_schema = schema
    while True:
        try:
            text, meta, finish, block = _stream(client, types, system, user, current_schema)
            break
        except errors.APIError as exc:
            code = getattr(exc, "code", None)
            message = str(getattr(exc, "message", "") or exc)
            if code == 400 and "additionalProperties" in message and current_schema is schema:
                logger.warning("Gemini가 additionalProperties 를 지원하지 않아 형식을 바꿔 재시도합니다.")
                current_schema = _strip_additional_properties(copy.deepcopy(schema))
                continue
            details = getattr(exc, "details", None)
            logger.warning("Gemini 오류 %s 상세: %s | %s", code, message[:1000], str(details)[:1500] if details else "")
            quota_exhausted = code == 429 and "exceeded your current quota" in message
            if code in RETRY_CODES and attempt < len(RETRY_WAITS) and not quota_exhausted:
                logger.warning("Gemini 오류 %s → %d초 후 재시도: %s", code, RETRY_WAITS[attempt], message[:200])
                time.sleep(RETRY_WAITS[attempt])
                attempt += 1
                continue
            raise _friendly_error(code, message) from exc
        except Exception as exc:  # 네트워크 오류 등
            if "timeout" in str(exc).lower() or "timed out" in str(exc).lower():
                raise LLMError(f"Gemini 응답이 {config.AI_TIMEOUT}초 안에 오지 않았습니다.") from exc
            if type(exc).__name__ in ("ConnectError", "ConnectionError", "NetworkError"):
                raise LLMError("Gemini API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from exc
            raise

    usage = _usage(meta)
    logger.info("Gemini 응답: model=%s finish=%s in=%d out=%d cache_r=%d",
                config.GEMINI_MODEL, finish, usage.input_tokens, usage.output_tokens, usage.cache_read_tokens)

    if block:
        raise LLMError(f"Gemini가 요청 내용을 차단했습니다. (사유: {block}) 다른 AI 공급자로 바꿔 시도해 보세요.")
    if finish == "MAX_TOKENS":
        raise OutputTooLongError("응답이 출력 한도를 넘었습니다.")
    if finish == "RECITATION":
        raise LLMError(
            "Gemini가 '저작물 문장 재현(RECITATION)'으로 응답을 중단했습니다. 원고 문장을 그대로 옮기는 작업이라 "
            "생길 수 있습니다. 다시 시도하거나, CONVERT_CHUNK_LINES 를 줄이거나, 다른 AI 공급자로 바꿔 주세요."
        )
    if finish in BLOCK_REASONS:
        raise LLMError(f"Gemini 안전 정책으로 응답이 차단되었습니다. (사유: {finish}) 다른 AI 공급자로 바꿔 시도해 보세요.")
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as exc:
        logger.error("Gemini 응답 JSON 파싱 실패 (finish=%s): %s", finish, text[:500])
        raise LLMError("AI 응답 형식이 올바르지 않습니다.") from exc


def _usage(meta) -> Usage:
    if meta is None:
        return Usage()
    prompt = meta.prompt_token_count or 0
    cached = meta.cached_content_token_count or 0
    return Usage(
        input_tokens=max(0, prompt - cached),
        output_tokens=(meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0),
        cache_read_tokens=cached,
    )


def _friendly_error(code, message: str) -> LLMError:
    if code in (401, 403) or "API key" in message or "API_KEY" in message:
        return LLMError("Gemini API 키가 올바르지 않거나 권한이 없습니다. .env 의 GEMINI_API_KEY 를 확인해 주세요.")
    if code == 404:
        return LLMError(f"Gemini 모델을 찾을 수 없습니다: {config.GEMINI_MODEL} — "
                        "`python -m tools.list_models` 로 사용 가능한 모델을 확인해 .env 의 GEMINI_MODEL 을 바꿔 주세요.")
    if code == 429 and "exceeded your current quota" in message:
        return LLMError(
            f"Gemini 할당량이 없습니다 (모델: {config.GEMINI_MODEL}). 무료 등급 키는 상위 모델을 쓸 수 없거나 한도가 매우 작습니다. "
            "Google AI Studio 에서 이 키의 프로젝트에 결제를 연결하거나(유료 등급), .env 의 GEMINI_MODEL 을 무료 등급에서 쓸 수 있는 모델로 바꿔 주세요. "
            "(사용량 확인: https://aistudio.google.com/usage)"
        )
    if code == 429:
        return LLMError("Gemini 사용량 한도(요청 수/토큰)에 걸렸습니다. 잠시 후 다시 시도하거나 결제 등급을 확인해 주세요.")
    if code and code >= 500:
        return LLMError(f"Gemini 서버 오류({code})입니다. 잠시 후 다시 시도해 주세요.")
    return LLMError(f"Gemini API 요청 오류({code}): {message[:300]}")
