"""Claude 연결: Claude Code CLI(요금제) 또는 Anthropic API(키).

(지시서 003에서 ai_converter.py 에 있던 코드를 공급자 교체 구조로 옮김)
"""
import json
import logging
import re
import shutil
from pathlib import Path

from app import config
from app.services.llm import LLMError, OutputTooLongError, Usage

logger = logging.getLogger(__name__)


# CLI에 넘기지 않을 환경변수: API 키가 넘어가면 CLI가 요금제 대신 API 키로 과금한다.
_CLI_BLOCKED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_WORKSPACE_ID", "CLAUDECODE",
                    "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY")  # 다른 공급자 키도 넘기지 않음


def call_cli(system: str, user: str, schema: dict) -> tuple[dict, Usage]:
    """Claude Code CLI(`claude -p`)로 호출. 도구는 모두 끈 상태로 JSON 답만 받는다."""
    import os
    import subprocess
    import tempfile

    env = {k: v for k, v in os.environ.items() if k not in _CLI_BLOCKED_ENV}
    with tempfile.TemporaryDirectory(prefix="ads-cli-") as workdir:
        # 빈 임시 폴더에서 실행: 프로젝트 파일/설정(CLAUDE.md 등)을 읽지 않도록
        system_file = Path(workdir) / "system.md"
        system_file.write_text(system, encoding="utf-8")
        # Windows 에서는 npm 으로 설치한 claude 가 claude.cmd 이므로 전체 경로를 찾아서 실행
        cli = shutil.which(config.CLAUDE_CLI_PATH) or config.CLAUDE_CLI_PATH
        cmd = [
            cli, "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(schema, ensure_ascii=False),
            "--system-prompt-file", str(system_file),
            "--tools", "",  # 원고 내용에 지시문이 섞여 있어도 명령 실행/파일 수정이 불가능하도록
            "--strict-mcp-config",
            "--no-session-persistence",
            "--model", config.CLAUDE_MODEL,
            "--effort", config.CLAUDE_EFFORT,
        ]
        try:
            proc = subprocess.run(
                cmd, input=user, capture_output=True, text=True, encoding="utf-8",
                cwd=workdir, env=env, timeout=config.CLAUDE_CLI_TIMEOUT,
            )
        except FileNotFoundError as exc:
            raise LLMError(f"Claude Code CLI({config.CLAUDE_CLI_PATH})를 찾을 수 없습니다.") from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"Claude Code CLI 응답이 {config.CLAUDE_CLI_TIMEOUT}초 안에 오지 않았습니다.") from exc

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        logger.error("CLI 출력 해석 실패 (exit=%s): stdout=%s stderr=%s",
                     proc.returncode, proc.stdout[:500], proc.stderr[:500])
        raise LLMError("Claude Code CLI 응답을 해석하지 못했습니다. (logs/app.log 참고)") from exc

    u = data.get("usage") or {}
    usage = Usage(
        input_tokens=u.get("input_tokens", 0) or 0,
        output_tokens=u.get("output_tokens", 0) or 0,
        cache_write_tokens=u.get("cache_creation_input_tokens", 0) or 0,
        cache_read_tokens=u.get("cache_read_input_tokens", 0) or 0,
    )
    logger.info(
        "Claude CLI 응답: stop=%s terminal=%s error=%s in=%d out=%d cache_w=%d cache_r=%d cli_cost=$%s",
        data.get("stop_reason"), data.get("terminal_reason"), data.get("is_error"),
        usage.input_tokens, usage.output_tokens, usage.cache_write_tokens, usage.cache_read_tokens,
        data.get("total_cost_usd"),
    )

    if data.get("is_error"):
        message = str(data.get("result") or data.get("api_error_status") or "알 수 없는 오류")
        if "login" in message.lower() or "logged in" in message.lower():
            raise LLMError(
                "Claude Code CLI에 로그인되어 있지 않습니다. Ubuntu 터미널에서 `claude` 를 실행해 /login 으로 로그인한 뒤 다시 시도해 주세요."
            )
        raise LLMError(f"Claude Code CLI 오류: {message[:300]}")
    if data.get("stop_reason") == "max_tokens":
        raise OutputTooLongError("응답이 출력 한도를 넘었습니다.")
    if data.get("stop_reason") == "refusal":
        raise LLMError("AI가 이 구간의 변환을 거절했습니다.")

    structured = data.get("structured_output")
    if isinstance(structured, dict):
        return structured, usage
    text = str(data.get("result") or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as exc:
        logger.error("CLI 결과 JSON 파싱 실패: %s", text[:500])
        raise LLMError("AI 응답 형식이 올바르지 않습니다.") from exc


def call_api(system: str, user: str, schema: dict) -> tuple[dict, Usage]:
    """Anthropic API(키) 호출."""
    import anthropic

    headers = {}
    if config.anthropic_workspace_id():
        headers["anthropic-workspace-id"] = config.anthropic_workspace_id()
    client = anthropic.Anthropic(max_retries=4, default_headers=headers or None)
    try:
        with client.beta.messages.stream(
            model=config.CLAUDE_MODEL,
            max_tokens=config.CLAUDE_MAX_TOKENS,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={
                "effort": config.CLAUDE_EFFORT,
                "format": {"type": "json_schema", "schema": schema},
            },
            # 안전 분류기가 거절하면 서버가 권장 모델로 자동 재시도
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            message = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise LLMError("API 키가 올바르지 않습니다. .env 의 ANTHROPIC_API_KEY 를 확인해 주세요.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise LLMError("API 키에 이 모델을 사용할 권한이 없습니다.") from exc
    except anthropic.NotFoundError as exc:
        raise LLMError(f"모델을 찾을 수 없습니다: {config.CLAUDE_MODEL}") from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("API 사용량 한도에 걸렸습니다. 잠시 후 다시 시도해 주세요.") from exc
    except anthropic.BadRequestError as exc:
        if "anthropic-workspace-id" in str(exc.message):
            raise LLMError(
                "이 API 키는 워크스페이스에 묶여 있지 않습니다. .env 에 ANTHROPIC_WORKSPACE_ID 를 추가하거나, "
                "Claude Console에서 워크스페이스용 API 키를 새로 발급해 주세요."
            ) from exc
        raise LLMError(f"Claude API 요청 오류 (400): {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Claude API 오류 ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Claude API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from exc

    u = message.usage
    usage = Usage(
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
    )
    logger.info(
        "Claude 응답: request_id=%s model=%s stop=%s in=%d out=%d cache_w=%d cache_r=%d",
        getattr(message, "_request_id", ""), message.model, message.stop_reason,
        usage.input_tokens, usage.output_tokens, usage.cache_write_tokens, usage.cache_read_tokens,
    )

    if message.stop_reason == "refusal":
        category = getattr(message.stop_details, "category", None) if message.stop_details else None
        raise LLMError(f"AI가 이 구간의 변환을 거절했습니다. (분류: {category or '미상'})")
    if message.stop_reason == "max_tokens":
        raise OutputTooLongError("응답이 출력 한도를 넘었습니다.")

    # 서버 측 fallback이 일어났다면 마지막 fallback 블록 이후의 텍스트만 사용
    blocks = list(message.content)
    last_fallback = max((i for i, b in enumerate(blocks) if b.type == "fallback"), default=-1)
    text = "".join(b.text for b in blocks[last_fallback + 1:] if b.type == "text")
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as exc:
        logger.error("AI 응답 JSON 파싱 실패: %s", text[:500])
        raise LLMError("AI 응답 형식이 올바르지 않습니다.") from exc
