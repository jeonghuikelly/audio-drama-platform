"""Claude API 대본 변환.

설계: AI가 원문을 다시 쓰지 않는다.
  002의 규칙 기반 초안 행에 번호를 붙여 보내고, AI는 "판단이 필요한 정보"만 JSON으로 돌려준다.
  (화자, 장소, 특수 장면, 종류 수정, 행 분할, 불확실 표시, 새 배역, 배역명 변경)
  → 원문 보존이 보장되고, 출력 토큰(=비용)이 크게 줄어든다.

흐름: 화 순서대로 (필요하면 화를 여러 덩어리로 나눠) 호출하며 배역 목록을 다음 호출로 넘긴다.
     덩어리별 결과는 캐시 파일로 저장 → 중간에 실패해도 다시 실행하면 이어서 진행.
"""
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app import config
from app.models.script import (
    SPEAKER_TYPES,
    Episode,
    LineType,
    Script,
    ScriptLine,
    Special,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "convert-v2"  # 지시문/스키마를 바꾸면 올린다 (캐시 무효화)
CONTEXT_LINES = 8  # 덩어리 앞에 붙이는 "이전 문맥" 행 수
MIN_SPLIT_LINES = 20  # 출력 한도 초과 시 이보다 작으면 더 쪼개지 않음

# AI가 고를 수 있는 행 종류 (구분선/씬전환은 AI가 만들지 않음 → insert_scene_change_before 사용)
AI_LINE_TYPES = [t.value for t in LineType if t not in (LineType.DIVIDER, LineType.SCENE_CHANGE)]
AI_SPECIALS = [s.value for s in Special]

_PIECE_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": AI_LINE_TYPES},
        "text": {"type": "string"},
        "character": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["type", "text", "character", "confidence"],
    "additionalProperties": False,
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "type": {"type": "string", "enum": AI_LINE_TYPES},
                    "character": {"type": "string"},
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                    "scene": {"type": "string"},
                    "scene_uncertain": {"type": "boolean"},
                    "special": {"type": "string", "enum": AI_SPECIALS},
                    "note": {"type": "string"},
                    "text_uncertain": {"type": "boolean"},
                    "muffled": {"type": "boolean"},
                    "insert_scene_change_before": {"type": "boolean"},
                    "split": {"type": "array", "items": _PIECE_SCHEMA},
                },
                "required": [
                    "id", "type", "character", "confidence", "reason", "scene", "scene_uncertain",
                    "special", "note", "text_uncertain", "muffled", "insert_scene_change_before", "split",
                ],
                "additionalProperties": False,
            },
        },
        "new_characters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "description": {"type": "string"},
                },
                "required": ["name", "aliases", "description"],
                "additionalProperties": False,
            },
        },
        "renames": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["from", "to", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["lines", "new_characters", "renames"],
    "additionalProperties": False,
}


class ConversionError(Exception):
    """사용자에게 보여줄 변환 오류."""


class OutputTooLongError(ConversionError):
    """응답이 max_tokens에 걸려 잘림 → 덩어리를 더 작게 나눠 재시도."""


class ConversionCancelled(Exception):
    """사용자가 중단을 요청함. partial 에는 끝까지 변환된 화만 담긴다."""

    def __init__(self, partial: "ConversionResult"):
        super().__init__("사용자가 변환을 중단했습니다.")
        self.partial = partial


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
        return (
            self.input_tokens * config.PRICE_INPUT_PER_M
            + self.output_tokens * config.PRICE_OUTPUT_PER_M
            + self.cache_write_tokens * config.PRICE_CACHE_WRITE_PER_M
            + self.cache_read_tokens * config.PRICE_CACHE_READ_PER_M
        ) / 1_000_000


@dataclass
class CharacterRegistry:
    """작품 전체 배역 목록 (화를 넘어가며 유지)."""

    characters: dict[str, dict] = field(default_factory=dict)  # name → {aliases, description}
    renames: dict[str, str] = field(default_factory=dict)  # 옛 이름 → 새 이름

    def update(self, new_characters: list[dict]) -> None:
        for c in new_characters:
            name = c["name"].strip()
            if not name:
                continue
            entry = self.characters.setdefault(name, {"aliases": [], "description": ""})
            for a in c.get("aliases", []):
                if a and a != name and a not in entry["aliases"]:
                    entry["aliases"].append(a)
            if c.get("description"):
                entry["description"] = c["description"]

    def rename(self, old: str, new: str) -> None:
        old, new = old.strip(), new.strip()
        if not old or not new or old == new:
            return
        # 연쇄 변경 처리 (A→B, B→C 이면 A→C)
        for k, v in list(self.renames.items()):
            if v == old:
                self.renames[k] = new
        self.renames[old] = new
        if old in self.characters:
            entry = self.characters.pop(old)
            target = self.characters.setdefault(new, {"aliases": [], "description": entry["description"]})
            for a in entry["aliases"] + [old]:
                if a not in target["aliases"] and a != new:
                    target["aliases"].append(a)

    def resolve(self, name: str) -> str:
        return self.renames.get(name, name)

    def to_prompt(self) -> str:
        if not self.characters:
            return "(아직 없음)"
        rows = []
        for name, e in self.characters.items():
            alias = f" (별칭: {', '.join(e['aliases'])})" if e["aliases"] else ""
            desc = f" — {e['description']}" if e["description"] else ""
            rows.append(f"- {name}{alias}{desc}")
        return "\n".join(rows)


# ------------------------------------------------------------------ 프롬프트


def build_system_prompt() -> str:
    guide = config.SCRIPT_GUIDE_PATH.read_text(encoding="utf-8")
    instructions = (config.PROMPT_DIR / "convert_instructions.md").read_text(encoding="utf-8")
    return f"# 대본 작성 가이드\n\n{guide}\n\n---\n\n{instructions}"


def _line_for_prompt(n: int, line: ScriptLine) -> str:
    text = line.text.replace("\n", " / ") if line.type != LineType.DIVIDER else "***"
    extra = ""
    if line.note and line.hints:
        extra = f" {{메모: {line.note}}}"
    return f"[{n}] {line.type.value} | {text}{extra}"


def _context_line(line: ScriptLine) -> str:
    who = f"({line.character})" if line.character else ""
    text = line.display_text().replace("\n", " / ")
    if len(text) > 120:
        text = text[:120] + "…"
    return f"[이전] {line.type.value}{who} | {text}"


def build_user_message(
    work_title: str,
    episode_title: str,
    chunk: list[tuple[int, ScriptLine]],
    context: list[ScriptLine],
    registry: CharacterRegistry,
    part: str,
) -> str:
    parts = [
        f"작품: {work_title}",
        f"화: {episode_title}{part}",
        "",
        "## 현재 배역 목록",
        registry.to_prompt(),
        "",
    ]
    if context:
        parts += ["## 이전 문맥 (참고용, 주석 대상 아님)", *[_context_line(l) for l in context], ""]
    parts += ["## 초안 행", *[_line_for_prompt(n, l) for n, l in chunk]]
    return "\n".join(parts)


# ------------------------------------------------------------------ API 호출


def call_model(system: str, user: str, schema: dict | None = None) -> tuple[dict, Usage]:
    """Claude 호출 (설정에 따라 CLI 또는 API). schema: 응답 JSON 형식 (기본: 대본 변환용)
    테스트에서는 이 함수를 가짜로 바꿔 끼운다."""
    schema = schema or OUTPUT_SCHEMA
    if config.CLAUDE_BACKEND == "api":
        return call_model_api(system, user, schema)
    return call_model_cli(system, user, schema)


# CLI에 넘기지 않을 환경변수: API 키가 넘어가면 CLI가 요금제 대신 API 키로 과금한다.
_CLI_BLOCKED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_WORKSPACE_ID", "CLAUDECODE")


def call_model_cli(system: str, user: str, schema: dict | None = None) -> tuple[dict, Usage]:
    """Claude Code CLI(`claude -p`)로 호출. 도구는 모두 끈 상태로 JSON 답만 받는다."""
    import os
    import subprocess
    import tempfile

    env = {k: v for k, v in os.environ.items() if k not in _CLI_BLOCKED_ENV}
    with tempfile.TemporaryDirectory(prefix="ads-cli-") as workdir:
        # 빈 임시 폴더에서 실행: 프로젝트 파일/설정(CLAUDE.md 등)을 읽지 않도록
        system_file = Path(workdir) / "system.md"
        system_file.write_text(system, encoding="utf-8")
        cmd = [
            config.CLAUDE_CLI_PATH, "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(schema or OUTPUT_SCHEMA, ensure_ascii=False),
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
            raise ConversionError(f"Claude Code CLI({config.CLAUDE_CLI_PATH})를 찾을 수 없습니다.") from exc
        except subprocess.TimeoutExpired as exc:
            raise ConversionError(f"Claude Code CLI 응답이 {config.CLAUDE_CLI_TIMEOUT}초 안에 오지 않았습니다.") from exc

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        logger.error("CLI 출력 해석 실패 (exit=%s): stdout=%s stderr=%s",
                     proc.returncode, proc.stdout[:500], proc.stderr[:500])
        raise ConversionError("Claude Code CLI 응답을 해석하지 못했습니다. (logs/app.log 참고)") from exc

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
            raise ConversionError(
                "Claude Code CLI에 로그인되어 있지 않습니다. Ubuntu 터미널에서 `claude` 를 실행해 /login 으로 로그인한 뒤 다시 시도해 주세요."
            )
        raise ConversionError(f"Claude Code CLI 오류: {message[:300]}")
    if data.get("stop_reason") == "max_tokens":
        raise OutputTooLongError("응답이 출력 한도를 넘었습니다.")
    if data.get("stop_reason") == "refusal":
        raise ConversionError("AI가 이 구간의 변환을 거절했습니다.")

    structured = data.get("structured_output")
    if isinstance(structured, dict):
        return structured, usage
    text = str(data.get("result") or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as exc:
        logger.error("CLI 결과 JSON 파싱 실패: %s", text[:500])
        raise ConversionError("AI 응답 형식이 올바르지 않습니다.") from exc


def call_model_api(system: str, user: str, schema: dict | None = None) -> tuple[dict, Usage]:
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
                "format": {"type": "json_schema", "schema": schema or OUTPUT_SCHEMA},
            },
            # 안전 분류기가 거절하면 서버가 권장 모델로 자동 재시도
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        ) as stream:
            message = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise ConversionError("API 키가 올바르지 않습니다. .env 의 ANTHROPIC_API_KEY 를 확인해 주세요.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise ConversionError("API 키에 이 모델을 사용할 권한이 없습니다.") from exc
    except anthropic.NotFoundError as exc:
        raise ConversionError(f"모델을 찾을 수 없습니다: {config.CLAUDE_MODEL}") from exc
    except anthropic.RateLimitError as exc:
        raise ConversionError("API 사용량 한도에 걸렸습니다. 잠시 후 다시 시도해 주세요.") from exc
    except anthropic.BadRequestError as exc:
        if "anthropic-workspace-id" in str(exc.message):
            raise ConversionError(
                "이 API 키는 워크스페이스에 묶여 있지 않습니다. .env 에 ANTHROPIC_WORKSPACE_ID 를 추가하거나, "
                "Claude Console에서 워크스페이스용 API 키를 새로 발급해 주세요."
            ) from exc
        raise ConversionError(f"Claude API 요청 오류 (400): {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise ConversionError(f"Claude API 오류 ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ConversionError("Claude API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요.") from exc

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
        raise ConversionError(f"AI가 이 구간의 변환을 거절했습니다. (분류: {category or '미상'})")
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
        raise ConversionError("AI 응답 형식이 올바르지 않습니다.") from exc


# ------------------------------------------------------------------ 결과 적용

_NORM = re.compile(r"[\s“”\"‘’'.…,!?~\-<>·/]|\(속\)|\(MF\)")
# AI에 보낼 때 셀 안 줄바꿈을 " / " 로 표시하므로, 분할 조각에서 다시 줄바꿈으로 되돌린다
_SLASH_BREAK = re.compile(r"\s+/\s+")


def _norm(text: str) -> str:
    return _NORM.sub("", text or "")


def _assign_speaker(line: ScriptLine, character: str, confidence: float, reason: str, threshold: float) -> None:
    character = (character or "").strip().rstrip("?")
    line.speaker_confidence = confidence
    if not character:
        if reason:
            line.note = _join_note(line.note, f"화자 미상: {reason}")
        return
    line.character = character
    if confidence < threshold:
        line.speaker_uncertain = True  # → "이름?" + 노란색
        line.note = _join_note(line.note, f"화자 추정 {confidence:.0%}" + (f": {reason}" if reason else ""))


def _join_note(a: str, b: str) -> str:
    if not b or b in (a or ""):
        return a
    return f"{a}\n{b}" if a else b


def _safe_type(value: str, fallback: LineType) -> LineType:
    try:
        t = LineType(value)
    except ValueError:
        return fallback
    return t if t.value in AI_LINE_TYPES else fallback


def _clean_piece_text(t: LineType, text: str) -> str:
    text = _SLASH_BREAK.sub("\n", text.strip())
    if t in (LineType.EFFECT, LineType.MUSIC):
        text = text.strip("<>").rstrip(".").strip()
    if t == LineType.THOUGHT:
        text = re.sub(r"^\(속\)\s*", "", text)
    return text


def apply_result(
    chunk: list[tuple[int, ScriptLine]],
    result: dict,
    threshold: float,
    stats: dict,
) -> list[ScriptLine]:
    """AI 결과를 초안 행에 적용해 새 행 목록을 만든다. (원문은 바꾸지 않음)"""
    entries = {e["id"]: e for e in result.get("lines", []) if isinstance(e.get("id"), int)}
    out: list[ScriptLine] = []
    for n, line in chunk:
        e = entries.get(n)
        if e is None:
            out.append(line)
            continue
        if line.type in (LineType.DIVIDER, LineType.SCENE_CHANGE):
            out.append(line)
            continue

        if e.get("insert_scene_change_before"):
            out.append(ScriptLine(type=LineType.SCENE_CHANGE))
            stats["scene_changes_added"] = stats.get("scene_changes_added", 0) + 1

        special = Special(e["special"]) if e.get("special") in AI_SPECIALS else Special.NONE
        pieces = e.get("split") or []
        new_lines: list[ScriptLine]
        if pieces:
            joined = "".join(_norm(p.get("text", "")) for p in pieces)
            if joined != _norm(line.text):
                stats["splits_rejected"] = stats.get("splits_rejected", 0) + 1
                logger.warning("행 분할 거부 (원문 불일치): %r → %r", line.text[:60], [p.get("text") for p in pieces])
                pieces = []
        if pieces:
            new_lines = []
            for p in pieces:
                pt = _safe_type(p.get("type", ""), line.type)
                piece = ScriptLine(type=pt, text=_clean_piece_text(pt, p.get("text", "")), hints=list(line.hints))
                if pt in SPEAKER_TYPES or pt == LineType.DOCUMENT:
                    _assign_speaker(piece, p.get("character", ""), float(p.get("confidence", 0) or 0),
                                    e.get("reason", ""), threshold)
                new_lines.append(piece)
            stats["splits_applied"] = stats.get("splits_applied", 0) + 1
        else:
            new_type = _safe_type(e.get("type", ""), line.type)
            if new_type != line.type:
                stats["type_changes"] = stats.get("type_changes", 0) + 1
                line.type = new_type
                line.text = _clean_piece_text(new_type, line.text)
            if line.type in SPEAKER_TYPES or line.type == LineType.DOCUMENT:
                _assign_speaker(line, e.get("character", ""), float(e.get("confidence", 0) or 0),
                                e.get("reason", ""), threshold)
            new_lines = [line]

        first = new_lines[0]
        if e.get("scene"):
            first.scene = e["scene"].strip()
            first.scene_uncertain = bool(e.get("scene_uncertain")) or first.scene == "[?]"
        if n == 1 and first.scene == "[?]":
            # 화 첫 장면의 미상 장소는 비워 둔다 (샘플 방식)
            first.scene, first.scene_uncertain = "", False
        for nl in new_lines:
            nl.special = special
            if e.get("muffled") and nl.type in SPEAKER_TYPES:
                nl.muffled = True
        if e.get("note"):
            first.note = _join_note(first.note, e["note"].strip())
        if e.get("text_uncertain"):
            for nl in new_lines:
                nl.text_uncertain = True
        out.extend(new_lines)
    return out


def apply_renames(script: Script, registry: CharacterRegistry) -> int:
    count = 0
    for ep in script.episodes:
        for line in ep.lines:
            if line.character and registry.resolve(line.character) != line.character:
                line.character = registry.resolve(line.character)
                count += 1
    return count


# ------------------------------------------------------------------ 덩어리 나누기 / 실행


def chunk_episode(lines: list[ScriptLine], max_lines: int) -> list[list[tuple[int, ScriptLine]]]:
    """행 번호(1부터)를 붙여 max_lines 이하로 나눈다. 가능하면 구분선(***) 직후에서 자른다."""
    numbered = list(enumerate(lines, start=1))
    chunks: list[list[tuple[int, ScriptLine]]] = []
    start = 0
    while start < len(numbered):
        end = min(start + max_lines, len(numbered))
        if end < len(numbered):
            # 뒤쪽 1/3 안에서 마지막 구분선 다음으로 자르기
            for k in range(end - 1, start + max_lines * 2 // 3, -1):
                if numbered[k][1].type in (LineType.DIVIDER, LineType.SCENE_CHANGE):
                    end = k + 1
                    break
        chunks.append(numbered[start:end])
        start = end
    return chunks


@dataclass
class ConversionResult:
    script: Script
    usage: Usage
    stats: dict
    registry: CharacterRegistry


ProgressCallback = Callable[[int, int, str, Usage], None]


def plan_chunks(draft: Script, episode_indexes: list[int]) -> list[tuple[int, list[list[tuple[int, ScriptLine]]]]]:
    return [(i, chunk_episode(draft.episodes[i].lines, config.CONVERT_CHUNK_LINES)) for i in episode_indexes]


def convert_script(
    draft: Script,
    episode_indexes: list[int],
    cache_dir: Path,
    on_progress: ProgressCallback | None = None,
    threshold: float | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ConversionResult:
    """should_stop 이 True를 돌려주면 진행 중인 구간까지 끝낸 뒤(결과는 캐시에 저장) 중단한다."""
    threshold = config.SPEAKER_CONFIDENCE_THRESHOLD if threshold is None else threshold
    cache_dir.mkdir(parents=True, exist_ok=True)
    system = build_system_prompt()
    registry = CharacterRegistry()
    usage = Usage()
    stats: dict = {}
    plan = plan_chunks(draft, episode_indexes)
    total = sum(len(chunks) for _, chunks in plan)
    done = 0
    out = Script(title=draft.title)

    for ep_index, chunks in plan:
        episode = draft.episodes[ep_index]
        converted: list[ScriptLine] = []
        for k, chunk in enumerate(chunks):
            if should_stop and should_stop():
                raise ConversionCancelled(_finish(out, registry, usage, stats, threshold))
            label = f"{episode.title}" + (f" ({k + 1}/{len(chunks)})" if len(chunks) > 1 else "")
            if on_progress:
                on_progress(done, total, label, usage)
            context = converted[-CONTEXT_LINES:] if converted else (
                out.episodes[-1].lines[-CONTEXT_LINES:] if out.episodes else [])
            converted.extend(_convert_chunk(
                system, draft.title, episode.title, chunk, context, registry, threshold, usage, stats, cache_dir,
            ))
            done += 1
        out.episodes.append(Episode(episode.title, converted))
        if on_progress:
            on_progress(done, total, f"{episode.title} 완료", usage)

    return _finish(out, registry, usage, stats, threshold)


def _finish(out: Script, registry: CharacterRegistry, usage: Usage, stats: dict, threshold: float) -> ConversionResult:
    stats["renamed_lines"] = apply_renames(out, registry)
    stats.update(speaker_stats(out, threshold))
    stats["characters"] = len(registry.characters)
    stats["episodes"] = len(out.episodes)
    return ConversionResult(script=out, usage=usage, stats=stats, registry=registry)


def _convert_chunk(system, work_title, ep_title, chunk, context, registry, threshold, usage, stats, cache_dir,
                   part: str = "") -> list[ScriptLine]:
    user = build_user_message(work_title, ep_title, chunk, context, registry, part)
    key = hashlib.sha256(
        "\n".join([PROMPT_VERSION, config.CLAUDE_MODEL, config.CLAUDE_EFFORT, system, user]).encode()
    ).hexdigest()[:32]
    cache_file = cache_dir / f"{key}.json"

    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        result = cached["result"]
        stats["cached_chunks"] = stats.get("cached_chunks", 0) + 1
    else:
        try:
            result, u = call_model(system, user)
        except OutputTooLongError:
            if len(chunk) < MIN_SPLIT_LINES:
                raise ConversionError(f"'{ep_title}' 구간의 응답이 너무 깁니다. CLAUDE_MAX_TOKENS 를 늘려 주세요.")
            half = len(chunk) // 2
            logger.info("출력 한도 초과 → 구간을 반으로 나눠 재시도: %s (%d행)", ep_title, len(chunk))
            first = _convert_chunk(system, work_title, ep_title, chunk[:half], context, registry,
                                   threshold, usage, stats, cache_dir, part=" (앞부분)")
            second = _convert_chunk(system, work_title, ep_title, chunk[half:], first[-CONTEXT_LINES:], registry,
                                    threshold, usage, stats, cache_dir, part=" (뒷부분)")
            return first + second
        usage.add(u)
        cache_file.write_text(
            json.dumps({"result": result, "usage": u.__dict__}, ensure_ascii=False), encoding="utf-8"
        )

    registry.update(result.get("new_characters", []))
    for r in result.get("renames", []):
        registry.rename(r.get("from", ""), r.get("to", ""))
    # 원본 행을 건드리지 않도록 복사본에 적용
    copied = [(n, ScriptLine.from_dict(l.to_dict())) for n, l in chunk]
    return apply_result(copied, result, threshold, stats)


def speaker_stats(script: Script, threshold: float) -> dict:
    lines = [l for e in script.episodes for l in e.lines if l.type in SPEAKER_TYPES]
    confirmed = sum(1 for l in lines if l.character and not l.speaker_uncertain)
    guessed = sum(1 for l in lines if l.character and l.speaker_uncertain)
    return {
        "speaker_lines": len(lines),
        "speaker_confirmed": confirmed,
        "speaker_guessed": guessed,
        "speaker_unknown": len(lines) - confirmed - guessed,
        "threshold": threshold,
    }
