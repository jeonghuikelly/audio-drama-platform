# 환경·권한·외부 도구(MCP) 정리

다른 PC나 다른 AI 코딩 도구(Codex 등)로 옮길 때 다시 맞춰야 하는 설정을 모았다. 2026-12-07 기준, 이 PC(Ubuntu/WSL) 에서 확인한 값.
**비밀값(API 키)은 여기에 적지 않는다.** 키는 '설정됨/없음'만 적고, 값은 옮길 PC의 `.env` 에 직접 넣는다.

## 1. 실행 환경

| 항목 | 이 PC 값 | 비고 |
|---|---|---|
| OS | Ubuntu 26.04.1 (WSL2, Windows 위) | Windows 단독 실행도 가능 (`run.bat`) |
| Python | 3.14.4 | 가상환경 `.venv/` — 옮길 PC에서 새로 만든다 |
| Node.js | 24.3.0 | 앱에는 필요 없음 (AI 도구용) |
| Git 원격 | GitHub, SSH 주소 | `gh` CLI 로그인됨 |
| Claude Code | 2.1.328 (데스크톱 앱 Code 탭) | |
| Codex | 설치 안 됨 | |

옮길 PC 준비:
```bash
git clone <저장소 SSH 주소> ~/projects/audio-drama-platform
cd ~/projects/audio-drama-platform
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env   # 아래 2장 값을 채운다
.venv/bin/pytest -q    # 301개 통과 확인
```
Git 에 없는 것 — 필요하면 직접 복사: `.env`, `data/`(DB·업로드 원고), `docs/samples/`(샘플 원고·정답 대본, 정확도 측정용).

## 2. 환경 변수 (`.env`)

설명은 `.env.example` 과 `docs/GUIDE.md` 3.4 에 있다. 이 PC 의 값:

| 변수 | 이 PC 값 | 비고 |
|---|---|---|
| `DATABASE_PATH` | `data/app.db` | |
| `UPLOAD_DIR` | `data/uploads` | |
| `LOG_DIR` | `logs` | |
| `MAX_UPLOAD_SIZE_MB` | 20 | |
| `MAX_SOURCE_SIZE_MB` / `SPLIT_SIZE_MB` | (기본값 500 / 50) | `.env` 에 없으면 기본값 |
| `NARRATION_MAX_CHARS` | 500 | |
| `AI_PROVIDER` | `claude-api` | gemini / openai / claude-cli / claude-api |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | |
| `SPEAKER_CONFIDENCE_THRESHOLD` | 0.85 | GUIDE 7.5 측정으로 정한 값 |
| `PRICE_INPUT_PER_M` / `OUTPUT` / `CACHE_WRITE` / `CACHE_READ` | 2.0 / 10.0 / 2.5 / 0.1 | 비용 표시용 (USD, 100만 토큰당) |
| `ANTHROPIC_API_KEY` | **설정됨** (값은 옮기지 않음) | 새 PC 에서 직접 입력 |
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | 없음 (주석 처리) | 쓰지 않음 |

나머지(`CONVERT_CHUNK_LINES`, `AI_TIMEOUT`, `CLAUDE_EFFORT`, `CLAUDE_MAX_TOKENS`, `OPENAI_*`, `CLAUDE_CLI_PATH`)는 기본값.

## 3. AI 도구 지침 파일 (이 저장소)

| 파일 | 역할 | Codex 에서 |
|---|---|---|
| `AGENTS.md` | 프로젝트 지침 원본 (작업 방식·승인·실행·테스트) | 그대로 읽음 |
| `CLAUDE.md` | `@AGENTS.md` 를 불러오고 Claude Code 전용 내용만 덧붙임 | 안 씀 |
| `docs/DEV_RULES.md` | 코드·DB·화면·테스트·문서 규칙 | AGENTS.md 가 가리킴 |
| `.claude/commands/*.md` | `/plan-report`, `/result-report`, `/ship-main`, `/run-server` | 4장 참고 |
| `.claude/skills/*/SKILL.md` | `ai-job-guard`(+`check_jobs.py`), `feature-docs`, `accuracy-eval` | 4장 참고 |

## 4. Claude Code 전역 설정 (이 PC, `~/.claude/`)

- **권한(명령 실행 허용)**: 허용 목록(`permissions.allow`) 없음. 데스크톱 앱의 **auto 모드**로, 위험해 보이는 명령만 묻는다. 프로젝트 신뢰(trust) 승인됨.
  - 실제로 지키는 규칙은 AGENTS.md '승인이 필요한 일': 실제 AI 호출, 커밋·푸시, `data/` 쓰기는 사용자 승인 후.
- **MCP 서버**: 로컬에 직접 등록한 서버(`~/.claude.json`·`.mcp.json` 의 `mcpServers`) **없음**.
  - claude.ai 계정 커넥터(Google Drive, Google Docs/Sheets, Claude Docs 등)와 데스크톱 앱 내장 도구(브라우저·컴퓨터 사용·화면 표시)만 씀. 이 프로젝트 코드는 어느 MCP 에도 의존하지 않는다.
  - 꺼 둔 커넥터: Google Calendar, Figma, Google Slides, kling-ai.
- **플러그인**: `mattpocock-skills` 1.3.2 (grilling·domain-modeling·tdd·code-review 등 일반 개발 스킬).
- **전역 스킬** (`~/.claude/skills/`): `hf-cli`, 동기화된 `docx`·`xlsx`·`pdf`·`pptx`·`docs`·`exec-report-writer`·브라우저/컴퓨터 사용. 이 프로젝트 필수 아님.
- **메모리**: `~/.claude/projects/<프로젝트>/memory/` — 내용은 AGENTS.md·DEV_RULES.md 에 옮겨 두었으므로 옮기지 않아도 된다.

## 5. Codex 로 옮길 때 대응표

Codex 쪽 위치·이름은 **설치한 Codex 버전 문서로 확인**한다 (버전마다 다를 수 있음).

| Claude Code | Codex |
|---|---|
| `CLAUDE.md` → `AGENTS.md` | `AGENTS.md` 를 그대로 프로젝트 지침으로 읽음 |
| `.claude/commands/*.md` | 사용자 프롬프트 폴더(예: `~/.codex/prompts/`)에 복사, 본문의 `$ARGUMENTS` 표기는 Codex 형식에 맞춤 |
| `.claude/skills/*/SKILL.md` | Codex 스킬 폴더(예: `~/.codex/skills/` 또는 저장소 안 스킬 폴더)에 복사 — `name`·`description` 머리말 형식 같음 |
| MCP 서버 | `~/.codex/config.toml` 의 `[mcp_servers.<이름>]` — 지금은 옮길 것 없음 |
| 권한 auto 모드 | `config.toml` 의 `approval_policy`(예: `on-request`), `sandbox_mode`(예: `workspace-write`) |
| `.env`, `data/`, `docs/samples/` | 직접 복사 (Git 에 없음) |

Codex 에서 `AGENTS.md` 의 "작업 목록·마무리 요약·아티팩트"(데스크톱 앱 전용) 내용은 CLAUDE.md 에만 있으므로 신경 쓰지 않아도 된다.
