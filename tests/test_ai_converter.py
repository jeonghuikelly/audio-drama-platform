"""AI 대본 변환 테스트 — 실제 Claude API는 호출하지 않고 가짜 응답을 사용한다."""
import io
import json

import pytest

from app.models.script import Episode, LineType, Script, ScriptLine, Special
from app.services import ai_converter
from app.services.ai_converter import (
    OUTPUT_SCHEMA,
    CharacterRegistry,
    OutputTooLongError,
    Usage,
    apply_result,
    chunk_episode,
    convert_script,
)
from tests.conftest import DOCX_MIME


def entry(id, type="대사", character="", confidence=0.0, **kw):
    base = dict(id=id, type=type, character=character, confidence=confidence, reason="", scene="",
                scene_uncertain=False, special="", note="", text_uncertain=False, muffled=False,
                insert_scene_change_before=False, split=[])
    base.update(kw)
    return base


def L(t, text="", **kw):
    return ScriptLine(type=t, text=text, **kw)


def test_schema_all_properties_required():
    def check(schema):
        if schema.get("type") == "object":
            assert set(schema["required"]) == set(schema["properties"])
            assert schema["additionalProperties"] is False
            for p in schema["properties"].values():
                check(p)
        if schema.get("type") == "array":
            check(schema["items"])
    check(OUTPUT_SCHEMA)


def test_speaker_threshold():
    chunk = [(1, L(LineType.DIALOGUE, "안녕.")), (2, L(LineType.DIALOGUE, "누구지?")),
             (3, L(LineType.THOUGHT, "설마.")), (4, L(LineType.NARRATION, "해설."))]
    result = {"lines": [
        entry(1, character="성진우", confidence=0.95),
        entry(2, character="이주희", confidence=0.6, reason="이주희 또는 강태식"),
        entry(3, type="속마음", character="", confidence=0.0, reason="단서 없음"),
    ]}
    out = apply_result(chunk, result, 0.8, {})
    assert (out[0].display_character(), out[0].needs_yellow) == ("성진우", False)
    assert (out[1].display_character(), out[1].needs_yellow) == ("이주희?", True)
    assert "화자 추정 60%: 이주희 또는 강태식" in out[1].note
    assert out[2].display_character() == "?" and "단서 없음" in out[2].note
    assert out[3].display_character() == "해설"  # 주석 없는 행은 그대로


def test_note_when_ai_gives_no_reason():
    """기준을 0.8보다 높게 쓰면(Sonnet 0.85) AI 근거 없는 노란 칸이 생긴다 → 기준과 '근거 없음'을 메모로."""
    chunk = [(1, L(LineType.DIALOGUE, "가자.")), (2, L(LineType.DIALOGUE, "정말?")),
             (3, L(LineType.DIALOGUE, "누구야?")), (4, L(LineType.DOCUMENT, "공지입니다.")),
             (5, L(LineType.DIALOGUE, "좋아.")), (6, L(LineType.DIALOGUE, "그래."))]
    result = {"lines": [
        entry(1, character="헌터1", confidence=0.82),                       # 기준 미만, 근거 없음
        entry(2, character="헌터2", confidence=0.849),                      # 경계값: 반올림하면 85% 로 보임
        entry(3, character="", confidence=0.0),                             # 화자 미상, 근거 없음
        entry(4, type="문서", character="", confidence=0.0),                # 문서는 배역이 비어도 메모 안 함
        entry(5, character="이주희", confidence=0.7, reason="이주희 또는 강태식"),  # 근거 있으면 예전 형식
        entry(6, character="성진우", confidence=0.9),                       # 기준 이상: 메모 없음
    ]}
    out = apply_result(chunk, result, 0.85, {})
    assert out[0].needs_yellow and out[0].note == "화자 추정 82% (기준 85% 미만, AI 근거 없음 — 앞뒤 대화로 확인)"
    assert out[1].note.startswith("화자 추정 84% (기준 85% 미만")
    assert out[2].display_character() == "?" and out[2].note == "화자 미상 (AI 근거 없음 — 앞뒤 대화로 확인)"
    assert out[3].note == ""
    assert out[4].note == "화자 추정 70%: 이주희 또는 강태식"
    assert out[5].note == "" and not out[5].needs_yellow


def test_split_valid_and_type_change():
    chunk = [(1, L(LineType.NARRATION, "정보 창을 열어 보았다.\n띠링.")), (2, L(LineType.NARRATION, "웅성웅성."))]
    result = {"lines": [
        entry(1, type="해설", split=[
            {"type": "해설", "text": "정보 창을 열어 보았다.", "character": "", "confidence": 0},
            {"type": "효과음", "text": "띠링.", "character": "", "confidence": 0},
        ]),
        entry(2, type="효과음"),
    ]}
    stats = {}
    out = apply_result(chunk, result, 0.8, stats)
    assert [l.type for l in out] == [LineType.NARRATION, LineType.EFFECT, LineType.EFFECT]
    assert out[1].display_text() == "<띠링>"
    assert out[2].display_text() == "<웅성웅성>"
    assert stats["splits_applied"] == 1 and stats["type_changes"] == 1


def test_split_rejected_when_text_changes():
    original = L(LineType.NARRATION, "그가 말했다. 가자.")
    result = {"lines": [entry(1, type="해설", split=[
        {"type": "해설", "text": "그가 말했다.", "character": "", "confidence": 0},
        {"type": "대사", "text": "어서 가자!", "character": "성진우", "confidence": 0.9},  # 원문에 없는 글자
    ])]}
    stats = {}
    out = apply_result([(1, original)], result, 0.8, stats)
    assert len(out) == 1 and out[0].text == "그가 말했다. 가자."  # 원문 보존
    assert stats["splits_rejected"] == 1


def test_scene_special_note_and_scene_change():
    chunk = [(1, L(LineType.NARRATION, "장소 미상.", scene="[?]", scene_uncertain=True)),
             (2, L(LineType.DIALOGUE, "-아프시죠?")),
             (3, L(LineType.NARRATION, "병실이었다."))]
    result = {"lines": [
        entry(1, type="해설", scene="D급 게이트 앞", note="<다음 날 아침>"),
        entry(2, character="이주희", confidence=0.9, scene="회상", special="회상"),
        entry(3, type="해설", scene="병원 병실", insert_scene_change_before=True, scene_uncertain=True),
    ]}
    out = apply_result(chunk, result, 0.8, {})
    assert out[0].scene == "D급 게이트 앞" and not out[0].scene_uncertain and out[0].note == "<다음 날 아침>"
    assert out[1].special == Special.FLASHBACK and out[1].scene == "회상"
    assert out[2].type == LineType.SCENE_CHANGE
    assert out[3].scene == "병원 병실" and out[3].scene_uncertain


def test_registry_and_renames():
    reg = CharacterRegistry()
    reg.update([{"name": "김 씨", "aliases": ["김씨"], "description": "헌터"}])
    reg.rename("김 씨", "김상식")
    assert "김상식" in reg.characters and "김 씨" in reg.characters["김상식"]["aliases"]
    reg.rename("김상식", "김상식2")
    assert reg.resolve("김 씨") == "김상식2"  # 연쇄 변경


def test_chunk_episode_prefers_divider():
    lines = [L(LineType.NARRATION, f"{i}") for i in range(10)]
    lines[7] = L(LineType.DIVIDER)
    chunks = chunk_episode(lines, 9)
    assert [len(c) for c in chunks] == [8, 2]  # *** 다음에서 자름
    assert chunks[1][0][0] == 9  # 행 번호는 화 기준 유지


# ------------------------------------------------------------- 전체 흐름 (가짜 API)


def _draft() -> Script:
    return Script("테스트", [
        Episode("1. 시작", [L(LineType.NARRATION, "김 씨가 물었다."), L(LineType.DIALOGUE, "괜찮아?")]),
        Episode("2. 끝", [L(LineType.DIALOGUE, "응.")]),
    ])


class FakeModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[str] = []

    def __call__(self, system, user, schema=None):
        self.calls.append(user)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r, Usage(input_tokens=100, output_tokens=50, cache_read_tokens=1000)


def test_convert_script_registry_cache_and_renames(monkeypatch, tmp_path):
    fake = FakeModel([
        {"lines": [entry(2, character="김 씨", confidence=0.9)],
         "new_characters": [{"name": "김 씨", "aliases": [], "description": "헌터"}], "renames": []},
        {"lines": [entry(1, character="김상식", confidence=0.85)],
         "new_characters": [], "renames": [{"from": "김 씨", "to": "김상식", "reason": "이름 밝혀짐"}]},
    ])
    monkeypatch.setattr(ai_converter, "call_model", fake)
    progress = []
    result = convert_script(_draft(), [0, 1], tmp_path, on_progress=lambda d, t, l, u: progress.append((d, t)))

    assert "김 씨" in fake.calls[1]  # 1화에서 찾은 배역이 2화 요청에 전달됨
    assert result.script.episodes[0].lines[1].character == "김상식"  # 이름 변경 일괄 적용
    assert result.stats["renamed_lines"] == 1
    assert result.stats["speaker_confirmed"] == 2
    assert result.usage.input_tokens == 200
    assert progress[-1] == (2, 2)

    # 같은 입력으로 다시 실행하면 캐시 사용 → API 호출 없음
    monkeypatch.setattr(ai_converter, "call_model", FakeModel([]))
    again = convert_script(_draft(), [0, 1], tmp_path)
    assert again.stats["cached_chunks"] == 2
    assert again.script.episodes[0].lines[1].character == "김상식"


def test_output_too_long_splits_chunk(monkeypatch, tmp_path):
    lines = [L(LineType.DIALOGUE, f"대사{i}") for i in range(40)]
    draft = Script("t", [Episode("1화", lines)])
    first_half = {"lines": [entry(i, character="A", confidence=0.9) for i in range(1, 21)],
                  "new_characters": [], "renames": []}
    second_half = {"lines": [entry(i, character="B", confidence=0.9) for i in range(21, 41)],
                   "new_characters": [], "renames": []}
    fake = FakeModel([OutputTooLongError("too long"), first_half, second_half])
    monkeypatch.setattr(ai_converter, "call_model", fake)
    result = convert_script(draft, [0], tmp_path)
    chars = [l.character for l in result.script.episodes[0].lines]
    assert chars == ["A"] * 20 + ["B"] * 20
    assert len(fake.calls) == 3


# ------------------------------------------------------------- 화면 / 작업 흐름


def _docx() -> bytes:
    from docx import Document
    doc = Document()
    for t in ["테스트 1권", "", "1. 시작", "2. 끝", "", "1. 시작", "", "김 씨가 물었다.", "“괜찮아?”",
              "2. 끝", "“응.”"]:
        doc.add_paragraph(t)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def project_id(client):
    res = client.post("/projects", data={"title": "AI 작품", "description": ""},
                      files={"manuscript": ("원고.docx", _docx(), DOCX_MIME)}, follow_redirects=False)
    return res.headers["location"].split("/")[2].split("?")[0]


@pytest.fixture()
def sync_jobs(monkeypatch):
    """백그라운드 스레드 대신 바로 실행."""
    from app.services import conversion_service
    from app import config
    monkeypatch.setattr(conversion_service, "launch", conversion_service.run_job)
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")


def test_convert_requires_api_key(client, project_id, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    page = client.get(f"/projects/{project_id}").text
    assert "ANTHROPIC_API_KEY 가 설정되지 않았습니다" in page
    res = client.post(f"/projects/{project_id}/convert", data={"episode_from": 1, "episode_to": 2})
    assert res.status_code == 400 and "ANTHROPIC_API_KEY" in res.text


def test_convert_invalid_range(client, project_id, sync_jobs):
    res = client.post(f"/projects/{project_id}/convert", data={"episode_from": 2, "episode_to": 5})
    assert res.status_code == 400 and "변환 범위가 올바르지 않습니다" in res.text


def test_convert_end_to_end(client, project_id, sync_jobs, monkeypatch):
    from openpyxl import load_workbook

    fake = FakeModel([
        {"lines": [entry(2, character="김 씨", confidence=0.95)], "new_characters": [], "renames": []},
        {"lines": [entry(1, character="성진우", confidence=0.5, reason="추정")], "new_characters": [], "renames": []},
    ])
    monkeypatch.setattr(ai_converter, "call_model", fake)
    res = client.post(f"/projects/{project_id}/convert", data={"episode_from": 1, "episode_to": 2},
                      follow_redirects=False)
    assert res.status_code == 303

    page = client.get(f"/projects/{project_id}").text
    assert "완료" in page and "검증·수정하기" in page
    assert "확정 1" in page and "추정 1" in page
    assert "AI 대본 완료" in client.get("/").text  # 작품 상태

    dl = client.get(f"/projects/{project_id}/script.xlsx")
    assert dl.status_code == 200
    ws = load_workbook(io.BytesIO(dl.content)).worksheets[0]
    chars = [ws.cell(r, 2).value for r in range(1, ws.max_row + 1)]
    assert "김 씨" in chars and "성진우?" in chars


def test_convert_failure_shown(client, project_id, sync_jobs, monkeypatch):
    monkeypatch.setattr(ai_converter, "call_model",
                        FakeModel([ai_converter.ConversionError("API 키가 올바르지 않습니다.")]))
    client.post(f"/projects/{project_id}/convert", data={"episode_from": 1, "episode_to": 1})
    page = client.get(f"/projects/{project_id}").text
    assert "실패" in page and "API 키가 올바르지 않습니다." in page
    assert client.get(f"/projects/{project_id}/script.xlsx").status_code == 404  # 작업본 없음


def test_interrupted_jobs_marked_failed(client, project_id):
    from app.database import SessionLocal
    from app.models.conversion import JOB_FAILED, JOB_RUNNING, ConversionJob
    from app.services import conversion_service

    db = SessionLocal()
    job = ConversionJob(project_id=int(project_id), status=JOB_RUNNING, model="m", effort="medium")
    db.add(job)
    db.commit()
    conversion_service.mark_interrupted_jobs()
    db.refresh(job)
    assert job.status == JOB_FAILED and "재시작" in job.error
    db.close()


def test_real_call_model_parses_fallback_and_refusal(monkeypatch):
    """call_model의 응답 처리 (SDK 응답 객체를 흉내 내어 검증)."""
    import types

    def make_message(stop_reason, blocks):
        usage = types.SimpleNamespace(input_tokens=10, output_tokens=5,
                                      cache_creation_input_tokens=0, cache_read_input_tokens=0)
        return types.SimpleNamespace(content=blocks, usage=usage, stop_reason=stop_reason,
                                     stop_details=types.SimpleNamespace(category="cyber"),
                                     model="m", _request_id="req")

    class FakeStream:
        def __init__(self, message):
            self.message = message
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def get_final_message(self):
            return self.message

    holder = {}

    class FakeClient:
        def __init__(self, **kw):
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(stream=self.stream))
        def stream(self, **kw):
            holder["kw"] = kw
            return FakeStream(holder["message"])

    import anthropic
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.setattr(anthropic, "Anthropic", FakeClient)
    text = lambda t: types.SimpleNamespace(type="text", text=t)
    fallback = types.SimpleNamespace(type="fallback")

    holder["message"] = make_message("end_turn", [text('{"broken'), fallback, text('{"lines": [], '),
                                                   text('"new_characters": [], "renames": []}')])
    data, usage = ai_converter.call_model("sys", "user")
    assert data == {"lines": [], "new_characters": [], "renames": []} and usage.input_tokens == 10
    assert holder["kw"]["fallbacks"] == "default"
    assert holder["kw"]["output_config"]["format"]["type"] == "json_schema"
    assert holder["kw"]["system"][0]["cache_control"] == {"type": "ephemeral"}

    holder["message"] = make_message("refusal", [])
    with pytest.raises(ai_converter.ConversionError, match="거절"):
        ai_converter.call_model("sys", "user")

    holder["message"] = make_message("max_tokens", [text("{")])
    with pytest.raises(OutputTooLongError):
        ai_converter.call_model("sys", "user")


def test_workspace_header(monkeypatch):
    import anthropic
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    seen = {}

    class Stop(Exception):
        pass

    def fake_client(**kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(anthropic, "Anthropic", fake_client)
    monkeypatch.setenv("ANTHROPIC_WORKSPACE_ID", "wrkspc_test")
    with pytest.raises(Stop):
        ai_converter.call_model("s", "u")
    assert seen["default_headers"] == {"anthropic-workspace-id": "wrkspc_test"}
    monkeypatch.delenv("ANTHROPIC_WORKSPACE_ID")
    with pytest.raises(Stop):
        ai_converter.call_model("s", "u")
    assert seen["default_headers"] is None


# ------------------------------------------------------------- CLI 연동 (subprocess 가짜)


class FakeRun:
    def __init__(self, payload, returncode=0):
        self.payload = payload
        self.returncode = returncode
        self.kwargs = None
        self.cmd = None

    def __call__(self, cmd, **kwargs):
        import types
        self.cmd, self.kwargs = cmd, kwargs
        stdout = self.payload if isinstance(self.payload, str) else json.dumps(self.payload)
        return types.SimpleNamespace(stdout=stdout, stderr="", returncode=self.returncode)


def _cli_payload(**kw):
    base = {"type": "result", "is_error": False, "stop_reason": "end_turn", "result": "",
            "usage": {"input_tokens": 12, "output_tokens": 34, "cache_creation_input_tokens": 0,
                      "cache_read_input_tokens": 5}, "total_cost_usd": 0.01}
    base.update(kw)
    return base


@pytest.fixture()
def cli_backend(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-cli")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-leak")


def test_cli_call_flags_and_structured_output(monkeypatch, cli_backend):
    import subprocess
    out = {"lines": [], "new_characters": [], "renames": []}
    fake = FakeRun(_cli_payload(structured_output=out))
    monkeypatch.setattr(subprocess, "run", fake)
    data, usage = ai_converter.call_model("시스템", "사용자 메시지")
    assert data == out and usage.input_tokens == 12 and usage.cache_read_tokens == 5
    cmd = fake.cmd
    assert cmd[cmd.index("--tools") + 1] == ""  # 도구 전부 비활성
    assert "-p" in cmd and "--no-session-persistence" in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == OUTPUT_SCHEMA
    assert fake.kwargs["input"] == "사용자 메시지"  # 원고는 stdin 으로 전달
    assert "ANTHROPIC_API_KEY" not in fake.kwargs["env"]  # API 키로 과금되지 않도록 차단


def test_cli_result_text_fallback(monkeypatch, cli_backend):
    import subprocess
    text = "```json\n" + json.dumps({"lines": [], "new_characters": [], "renames": []}) + "\n```"
    monkeypatch.setattr(subprocess, "run", FakeRun(_cli_payload(result=text)))
    data, _ = ai_converter.call_model("s", "u")
    assert data["lines"] == []


def test_cli_errors(monkeypatch, cli_backend):
    import subprocess
    monkeypatch.setattr(subprocess, "run", FakeRun(_cli_payload(is_error=True, result="Not logged in · Please run /login")))
    with pytest.raises(ai_converter.ConversionError, match="로그인"):
        ai_converter.call_model("s", "u")

    monkeypatch.setattr(subprocess, "run", FakeRun(_cli_payload(is_error=True, result="usage limit reached")))
    with pytest.raises(ai_converter.ConversionError, match="usage limit"):
        ai_converter.call_model("s", "u")

    monkeypatch.setattr(subprocess, "run", FakeRun(_cli_payload(stop_reason="max_tokens")))
    with pytest.raises(OutputTooLongError):
        ai_converter.call_model("s", "u")

    monkeypatch.setattr(subprocess, "run", FakeRun("not json", returncode=1))
    with pytest.raises(ai_converter.ConversionError, match="해석하지 못했습니다"):
        ai_converter.call_model("s", "u")

    def missing(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(ai_converter.ConversionError, match="찾을 수 없습니다"):
        ai_converter.call_model("s", "u")


def test_backend_problem(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-cli")
    monkeypatch.setattr(config, "CLAUDE_CLI_PATH", "no-such-claude-binary")
    assert "찾을 수 없습니다" in config.claude_backend_problem()
    monkeypatch.setattr(config, "AI_PROVIDER", "nope")
    assert "올바르지 않습니다" in config.claude_backend_problem()


def test_split_with_slash_line_breaks():
    """AI가 프롬프트의 줄바꿈 표시(" / ")를 분할 조각에 그대로 쓴 경우도 원문 일치로 인정."""
    original = L(LineType.NARRATION, "책을 받아 들었다.\n글자가 없었다.\n철컥.")
    result = {"lines": [entry(1, type="해설", split=[
        {"type": "해설", "text": "책을 받아 들었다. / 글자가 없었다.", "character": "", "confidence": 0},
        {"type": "효과음", "text": "철컥", "character": "", "confidence": 0},
    ])]}
    stats = {}
    out = apply_result([(1, original)], result, 0.8, stats)
    assert stats.get("splits_applied") == 1 and "splits_rejected" not in stats
    assert out[0].text == "책을 받아 들었다.\n글자가 없었다."  # 줄바꿈 복원
    assert out[1].display_text() == "<철컥>"
