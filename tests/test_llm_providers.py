"""AI 공급자 교체 구조 테스트 — 실제 Gemini/OpenAI/Claude 는 호출하지 않는다 (SDK 가짜)."""
import json
import types

import pytest

from app import config
from app.services import ai_converter, llm
from app.services.ai_converter import OUTPUT_SCHEMA, OutputTooLongError

EMPTY = {"lines": [], "new_characters": [], "renames": []}


# ------------------------------------------------------------- 설정 / 전환


def test_provider_selection_and_info(monkeypatch):
    monkeypatch.setattr(config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(config, "GEMINI_MODEL", "gemini-test")
    info = llm.info()
    assert info["provider"] == "gemini" and info["model"] == "gemini-test" and not info["subscription"]
    assert llm.job_model_label() == "gemini/gemini-test"

    monkeypatch.setattr(config, "AI_PROVIDER", "")  # 예전 설정(CLAUDE_BACKEND) 호환
    monkeypatch.setattr(config, "CLAUDE_BACKEND", "cli")
    assert llm.provider() == "claude-cli" and llm.info()["subscription"]
    monkeypatch.setattr(config, "CLAUDE_BACKEND", "api")
    assert llm.provider() == "claude-api"


def test_problem_messages(monkeypatch):
    for provider, key, word in (("gemini", "GEMINI_API_KEY", "GEMINI_API_KEY"),
                                ("openai", "OPENAI_API_KEY", "OPENAI_API_KEY"),
                                ("claude-api", "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")):
        monkeypatch.setattr(config, "AI_PROVIDER", provider)
        monkeypatch.setenv(key, "")
        assert word in llm.problem()
        monkeypatch.setenv(key, "test-key")
        assert llm.problem() is None
    monkeypatch.setattr(config, "AI_PROVIDER", "nope")
    assert "올바르지 않습니다" in llm.problem()


def test_cache_parts_separate_providers(monkeypatch):
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-cli")
    claude = llm.cache_parts()
    assert claude == [config.CLAUDE_MODEL, config.CLAUDE_EFFORT]  # 예전 캐시 그대로 사용
    monkeypatch.setattr(config, "AI_PROVIDER", "gemini")
    assert llm.cache_parts()[0] == "gemini" and llm.cache_parts() != claude


def test_prices_per_provider(monkeypatch):
    monkeypatch.setattr(config, "AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_PRICE_INPUT_PER_M", "2")
    monkeypatch.setenv("GEMINI_PRICE_OUTPUT_PER_M", "10")
    assert llm.Usage(input_tokens=1_000_000, output_tokens=100_000).cost_usd == pytest.approx(3.0)
    monkeypatch.setattr(config, "AI_PROVIDER", "openai")
    assert llm.Usage(input_tokens=1_000_000).cost_usd == 0  # 단가 미설정


def test_call_model_dispatches(monkeypatch):
    seen = {}
    from app.services.llm import gemini_provider
    monkeypatch.setattr(config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(gemini_provider, "call", lambda s, u, schema: (seen.update(schema=schema) or EMPTY, llm.Usage()))
    assert ai_converter.call_model("s", "u")[0] == EMPTY
    assert seen["schema"] is OUTPUT_SCHEMA


# ------------------------------------------------------------- Gemini


def _chunk(text=None, finish=None, usage=None, block=None, thought=False):
    parts = [types.SimpleNamespace(text=text, thought=thought)] if text is not None else []
    cand = types.SimpleNamespace(finish_reason=types.SimpleNamespace(name=finish) if finish else None,
                                 content=types.SimpleNamespace(parts=parts))
    return types.SimpleNamespace(
        candidates=[cand], usage_metadata=usage,
        prompt_feedback=types.SimpleNamespace(block_reason=block) if block else None,
    )


def _meta(prompt=100, cached=40, out=30, thoughts=20):
    return types.SimpleNamespace(prompt_token_count=prompt, cached_content_token_count=cached,
                                 candidates_token_count=out, thoughts_token_count=thoughts)


class FakeGemini:
    """google.genai.Client 대역: 준비한 응답(청크 목록 또는 예외)을 차례로 돌려준다."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        outer = self

        class Models:
            def generate_content_stream(self, model, contents, config):
                outer.calls.append({"model": model, "contents": contents, "config": config})
                r = outer.responses.pop(0)
                if isinstance(r, Exception):
                    raise r
                return iter(r)

        Models.get = lambda self, model: types.SimpleNamespace(output_token_limit=32768)
        self.models = Models()

    def __call__(self, **kwargs):
        self.client_kwargs = kwargs
        return self


@pytest.fixture()
def gemini(monkeypatch):
    from google import genai
    monkeypatch.setattr(config, "AI_PROVIDER", "gemini")
    monkeypatch.setattr(config, "GEMINI_MODEL", "gemini-test")
    monkeypatch.setattr("time.sleep", lambda s: None)
    from app.services.llm import gemini_provider
    gemini_provider._OUTPUT_LIMITS.clear()

    def install(responses):
        fake = FakeGemini(responses)
        monkeypatch.setattr(genai, "Client", fake)
        return fake
    return install


def test_gemini_success(gemini):
    body = json.dumps(EMPTY)
    fake = gemini([[_chunk("생각 중", thought=True), _chunk(body[:10]), _chunk(body[10:], finish="STOP", usage=_meta())]])
    data, usage = ai_converter.call_model("지시문", "원고")
    assert data == EMPTY
    assert (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (60, 40, 50)
    call = fake.calls[0]
    assert call["model"] == "gemini-test" and call["contents"] == "원고"
    cfg = call["config"]
    assert cfg.system_instruction == "지시문" and cfg.response_mime_type == "application/json"
    assert cfg.response_json_schema == OUTPUT_SCHEMA
    assert cfg.max_output_tokens == 32768  # 모델 최대 출력에 맞춰 자동으로 줄임


def test_gemini_finish_reasons(gemini):
    gemini([[_chunk("{", finish="MAX_TOKENS")]])
    with pytest.raises(OutputTooLongError):
        ai_converter.call_model("s", "u")
    gemini([[_chunk("", finish="RECITATION")]])
    with pytest.raises(llm.LLMError, match="RECITATION"):
        ai_converter.call_model("s", "u")
    gemini([[_chunk("", finish="SAFETY")]])
    with pytest.raises(llm.LLMError, match="안전 정책"):
        ai_converter.call_model("s", "u")
    gemini([[_chunk(block="PROHIBITED_CONTENT")]])
    with pytest.raises(llm.LLMError, match="차단"):
        ai_converter.call_model("s", "u")
    gemini([[_chunk("not json", finish="STOP")]])
    with pytest.raises(llm.LLMError, match="형식"):
        ai_converter.call_model("s", "u")


def test_gemini_errors_and_retry(gemini):
    from google.genai import errors

    def err(code, msg="x"):
        cls = errors.ServerError if code >= 500 else errors.ClientError
        return cls(code, {"error": {"code": code, "message": msg, "status": "X"}})

    fake = gemini([err(429), err(503), [_chunk(json.dumps(EMPTY), finish="STOP")]])
    assert ai_converter.call_model("s", "u")[0] == EMPTY and len(fake.calls) == 3  # 2번 재시도 후 성공

    gemini([err(429), err(429), err(429)])
    with pytest.raises(llm.LLMError, match="사용량 한도"):
        ai_converter.call_model("s", "u")
    gemini([err(400, "API key not valid")])
    with pytest.raises(llm.LLMError, match="GEMINI_API_KEY"):
        ai_converter.call_model("s", "u")
    gemini([err(404, "model not found")])
    with pytest.raises(llm.LLMError, match="list_models"):
        ai_converter.call_model("s", "u")

    # additionalProperties 미지원 → 형식에서 빼고 한 번 더
    fake = gemini([err(400, "Unknown name additionalProperties"), [_chunk(json.dumps(EMPTY), finish="STOP")]])
    ai_converter.call_model("s", "u")
    assert "additionalProperties" not in json.dumps(fake.calls[1]["config"].response_json_schema)


# ------------------------------------------------------------- OpenAI


class FakeOpenAI:
    def __init__(self, result):
        self.result = result
        self.kwargs = None
        outer = self

        class Responses:
            def create(self, **kwargs):
                outer.kwargs = kwargs
                if isinstance(outer.result, Exception):
                    raise outer.result
                return outer.result

        self.responses = Responses()

    def __call__(self, **kwargs):
        return self


def _resp(text="", status="completed", reason=None, refusal=False):
    usage = types.SimpleNamespace(input_tokens=100, output_tokens=20,
                                  input_tokens_details=types.SimpleNamespace(cached_tokens=30))
    content = [types.SimpleNamespace(type="refusal")] if refusal else [types.SimpleNamespace(type="output_text")]
    return types.SimpleNamespace(id="resp_1", status=status, output_text=text, usage=usage,
                                 incomplete_details=types.SimpleNamespace(reason=reason),
                                 output=[types.SimpleNamespace(content=content)])


@pytest.fixture()
def openai_fake(monkeypatch):
    import openai
    monkeypatch.setattr(config, "AI_PROVIDER", "openai")
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-test")

    def install(result):
        fake = FakeOpenAI(result)
        monkeypatch.setattr(openai, "OpenAI", fake)
        return fake
    return install


def test_openai_success(openai_fake):
    fake = openai_fake(_resp(json.dumps(EMPTY)))
    data, usage = ai_converter.call_model("지시문", "원고")
    assert data == EMPTY and (usage.input_tokens, usage.cache_read_tokens, usage.output_tokens) == (70, 30, 20)
    k = fake.kwargs
    assert k["model"] == "gpt-test" and k["instructions"] == "지시문" and k["input"] == "원고"
    fmt = k["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["schema"] == OUTPUT_SCHEMA


def test_openai_failures(openai_fake):
    openai_fake(_resp("{", status="incomplete", reason="max_output_tokens"))
    with pytest.raises(OutputTooLongError):
        ai_converter.call_model("s", "u")
    openai_fake(_resp("", status="incomplete", reason="content_filter"))
    with pytest.raises(llm.LLMError, match="content_filter"):
        ai_converter.call_model("s", "u")
    openai_fake(_resp("", refusal=True))
    with pytest.raises(llm.LLMError, match="거절"):
        ai_converter.call_model("s", "u")

    import httpx2
    import openai
    req = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    openai_fake(openai.AuthenticationError("bad key", response=httpx2.Response(401, request=req), body=None))
    with pytest.raises(llm.LLMError, match="OPENAI_API_KEY"):
        ai_converter.call_model("s", "u")
    openai_fake(openai.RateLimitError("limit", response=httpx2.Response(429, request=req), body=None))
    with pytest.raises(llm.LLMError, match="한도"):
        ai_converter.call_model("s", "u")


def test_cli_does_not_receive_other_provider_keys(monkeypatch):
    """Claude CLI 하위 프로세스에는 어떤 공급자 키도 넘기지 않는다."""
    import subprocess
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        out = {"type": "result", "is_error": False, "stop_reason": "end_turn", "structured_output": EMPTY,
               "usage": {}}
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)

    monkeypatch.setattr(config, "AI_PROVIDER", "claude-cli")
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(k, "secret")
    monkeypatch.setattr(subprocess, "run", fake_run)
    ai_converter.call_model("s", "u")
    assert not {"GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"} & set(seen["env"])


def test_gemini_quota_exhausted_no_retry(gemini):
    from google.genai import errors
    err = errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                             "message": "You exceeded your current quota, please check your plan and billing details."}})
    fake = gemini([err])
    with pytest.raises(llm.LLMError, match="결제를 연결"):
        ai_converter.call_model("s", "u")
    assert len(fake.calls) == 1  # 기다려도 풀리지 않는 할당량 소진은 재시도하지 않음
