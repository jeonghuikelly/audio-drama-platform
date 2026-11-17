"""현재 AI_PROVIDER(또는 지정한 공급자)에서 쓸 수 있는 모델 목록을 보여준다. (토큰 사용 없음)

사용법 (프로젝트 폴더에서):
    python -m tools.list_models            # .env 의 AI_PROVIDER 기준
    python -m tools.list_models gemini     # 공급자 지정: gemini | openai | claude-api
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402  (.env 로드)


def list_gemini() -> None:
    from google import genai
    client = genai.Client()
    rows = []
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if actions and "generateContent" not in actions:
            continue
        rows.append((m.name.removeprefix("models/"), getattr(m, "display_name", "") or "",
                     getattr(m, "output_token_limit", "") or ""))
    print(f"{'모델 ID (.env 의 GEMINI_MODEL)':45} {'이름':35} 최대 출력")
    for name, display, out in sorted(rows):
        print(f"{name:45} {display[:35]:35} {out}")


def list_openai() -> None:
    import openai
    for m in sorted(openai.OpenAI().models.list(), key=lambda m: m.id):
        print(m.id)


def list_claude() -> None:
    import anthropic
    for m in anthropic.Anthropic().models.list():
        print(f"{m.id:30} {m.display_name}")


def main() -> None:
    provider = sys.argv[1] if len(sys.argv) > 1 else config.ai_provider()
    print(f"[{provider}] 사용 가능한 모델\n")
    if provider == "gemini":
        list_gemini()
    elif provider == "openai":
        list_openai()
    elif provider in ("claude-api", "claude"):
        list_claude()
    else:
        print("claude-cli 는 모델 목록 조회 대신 .env 의 CLAUDE_MODEL 을 사용합니다.")


if __name__ == "__main__":
    main()
