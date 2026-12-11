# AI Audio Drama Studio

웹소설 Word(DOCX) 원고를 AI 오디오드라마 대본(XLSX)으로 변환·검증하고,
인물표·장소표를 만들어 등장인물별 TTS 목소리 매핑까지 이어 가는 **로컬 제작 플랫폼**입니다. (POC/MVP)
책 원고를 **오디오북 대본**(원본 / 읽을 내용, 성우 1명)으로 만드는 기능도 있습니다. 작품을 등록할 때 유형을 고릅니다.

> 📘 개발·운영 전체 지침: [`docs/GUIDE.md`](docs/GUIDE.md) · 드라마 대본 규칙: [`docs/script_guide.md`](docs/script_guide.md) · 오디오북 규칙: [`docs/audiobook_rules.md`](docs/audiobook_rules.md)

## 현재 기능 (지시서 001~006 + 오디오북 1단계)

| 지시서 | 내용 |
|---|---|
| 001 | 작품 관리 기본 골격 — 대시보드, 작품 등록, DOCX 업로드·검증, 작품 상세 |
| 002 | 원고 분석(목차·화 분할·통계), 규칙 기반 대본 행 분류, 템플릿 서식 그대로의 XLSX 생성 |
| 003 | 작품 정보 수정, **AI 대본 변환** (화자·장소·특수 장면, 확신도 80% 기준) |
| 004 | **작업본 대본** — 변환 중단, 웹 검증·수정, XLSX 다운로드/재업로드, 버전·되돌리기 |
| 005 | **인물표·장소표·줄거리/관계도** 생성·편집·XLSX, 전체 검토 목록, 배역 목록 |
| 006 | **AI 공급자 교체형 구조** (Claude·Gemini·ChatGPT), Windows/Linux 실행 스크립트 |
| — | **작품 선택 삭제** — 작품 목록에서 체크한 작품과 관련 정보(원고·대본·변환 기록·인물표·오디오북 파일) 완전 삭제 |
| — | **재실행** (오디오드라마) — 작품 목록에서 작품 하나를 골라 원고 분석부터 다시: 원고는 그대로, 작업본·변환 기록·차수 확정·인물표 삭제 (확정 버전이 있으면 한 번 더 동의) |
| — | **확정 차수 삭제** (오디오드라마) — [차수 확정] 옆 [확정 차수 삭제]: 라디오로 고른 차수(가장 나중 차수만)의 확정 버전·인물표를 백업 없이 삭제 |
| — | **작업 번호 작품별 순번** — 변환 `#N`·범위로 작업본과 연결 표시 (기록을 지우면 남은 마지막 번호 + 1, 없으면 #1), 인물표 `생성 #N` |
| — | **작업본 여러 개** — 변환 때 '새 작업본으로' / '작업본 N에 이어서' 선택, 작업본마다 편집·버전·XLSX (`작업본 1 · 변환 #4 (1~2화) 반영`) |
| — | **변환 기록** — 모든 변환을 목록으로, 체크한 변환 결과를 고른 작업본·새 작업본에 [반영](여러 개는 한 버전으로, AI 재호출 없음) 또는 [기록 삭제](결과가 들어간 작업본·같은 작업본의 기록도 함께 삭제) |
| — | **진행 상태** — AI 대본 변환·인물표 생성의 진행률·경과·남은 예상 시간 (2초마다 갱신) |
| — | **인물표 작품 단위** — 모든 작업본의 화를 모은 작품 전체 대본 기준으로 생성 |
| — | **PDF 원고** — 신규 등록에서 PDF 를 올리면 Word(DOCX)로 변환해 원고로 사용, 변환된 Word 내려받기, 고친 Word 로 원고 교체 |
| 오디오북 1단계 | **작품 유형(오디오드라마/오디오북)**, 1차 원본 검수 규칙으로 원고 정리·문장 분리, 장 단위 파일·시트당 900행 분할, 샘플 서식 XLSX/ZIP, **수정본 XLSX 파일 단위 교체**·백업 되돌리기 |

다음 단계: 오디오북 2단계(편집 화면, 숫자·영어 읽기 변환), 캐릭터별 TTS 목소리 매핑.

---

## 1. 빠른 시작 (소스만 받아서 어느 PC에서나)

`.env`(API 키), DB, 업로드한 원고는 GitHub에 올라가지 않습니다. 소스만 받아도 아래처럼 실행하면 필요한 것을 자동으로 준비합니다.

**준비물**: Python 3.10 이상 ([python.org](https://www.python.org/downloads/) — Windows 설치 시 *Add python.exe to PATH* 체크), 인터넷 연결

| | Windows | Ubuntu / WSL / macOS |
|---|---|---|
| 처음 설치 | `setup.bat` 더블클릭 | `./setup.sh` |
| 서버 실행 | `run.bat` 더블클릭 (설치 전이면 자동 설치) | `./run.sh` (설치 전이면 자동 설치) |
| 테스트 | `test.bat` | `.venv/bin/python -m pytest -q` |
| 가상환경 폴더 | `.venv-win` | `.venv` |

- 설치 스크립트가 하는 일: Python 확인 → 가상환경 생성 → 라이브러리 설치 → `data/`·`logs/` 생성 → **`.env` 가 없으면 `.env.example` 을 복사해서 만듦**
- 접속: http://127.0.0.1:8000 (Windows 는 브라우저가 자동으로 열림)
- 포트 바꾸기: Windows `set PORT=8001` 후 `run.bat` / Linux `PORT=8001 ./run.sh`
- Windows 와 WSL 에서 같은 폴더를 번갈아 써도 가상환경이 섞이지 않습니다 (`.venv-win` / `.venv`).
- 작업 데이터(작품·원고·대본)를 다른 PC로 옮기려면 서버를 끄고 `data/` 폴더를 통째로 복사하세요.

## 2. AI 설정 (`.env`)

AI 기능(대본 변환, 인물표 생성)은 `.env` 의 **`AI_PROVIDER` 한 줄**로 공급자를 고릅니다. 바꾼 뒤에는 **서버를 다시 시작**하세요.

| `AI_PROVIDER` | 공급자 | 과금 | 준비 |
|---|---|---|---|
| **`claude-cli`** (권장) | Claude Code CLI | Claude 요금제(Pro/Max) 사용량 | 터미널에서 `claude` → `/login` → **Claude account with subscription** |
| **`claude-api`** (현재) | Anthropic Claude API | 토큰 과금 | `ANTHROPIC_API_KEY` |
| `gemini` | Google Gemini API | 토큰 과금 | `GEMINI_API_KEY`, `GEMINI_MODEL` (**결제 연결된 키 권장**) |
| `openai` | OpenAI (ChatGPT) API | 토큰 과금 | `OPENAI_API_KEY`, `OPENAI_MODEL` |

- 사용 가능한 모델 확인 (토큰 사용 없음): `python -m tools.list_models gemini` (또는 `openai`, `claude-api`)
- 공급자를 바꾸면 1화만 먼저 변환해 품질을 확인하세요 → [지침서 7.3·7.5](docs/GUIDE.md)
- 1화 시험 결과 요약: Claude 확정 화자 정확도 97.5% (불확실한 행을 노란색으로 잘 골라냄) / Gemini 3.8 Flash 81.8% (틀려도 확신도가 높아 검토 표시가 거의 안 됨) / Gemini 4 Carbon 은 무료 등급 키로 사용 불가
- **현재: Anthropic Claude API + Claude Sonnet 5.5** (`CLAUDE_MODEL=claude-sonnet-5-5`, 화자 확정 기준 `SPEAKER_CONFIDENCE_THRESHOLD=0.85`)
  - 1화에서 Opus 5.5 와 같은 확정 정확도(97.4%)이고, 더 빠르며 요금제 사용량이 적습니다.
  - 기준을 0.8 로 두면 엑스트라를 과신하므로 0.85 를 씁니다 → [지침서 7.5.1](docs/GUIDE.md)

## 3. 개발용 실행 (코드 수정 시 자동 재시작)

```bash
cd ~/projects/audio-drama-platform && source .venv/bin/activate && uvicorn app.main:app --reload --host 0.0.0.0 --port 8800
```

접속: http://127.0.0.1:8800

`--reload` 는 코드(.py)가 바뀌면 자동으로 다시 시작하지만 **`.env` 변경은 감지하지 못합니다** → `.env` 를 고치면 서버를 다시 시작하세요.
**AI 변환·인물표 생성이 진행 중일 때 `.py` 를 고치면 서버가 다시 시작되며 그 작업이 중단됩니다.**

## 4. 테스트

```bash
cd ~/projects/audio-drama-platform && source .venv/bin/activate && python -m pytest -q
```

- 현재 **244개** — 임시 폴더를 쓰므로 실제 `data/` 에 영향 없음, AI 호출은 모두 가짜 응답(비용 없음), 실제 `.env` 의 키를 읽지 않음
- `docs/samples/`(저작권 자료, Git 제외)가 없으면 샘플 기준 테스트 4개는 건너뜁니다.

## 5. 작업 흐름

```
[오디오드라마]
작품 등록 + 원고 DOCX → 원고 분석(자동) → AI 대본 변환(화 범위, 새 작업본으로 / 작업본 N에 이어서, 중단 가능)
   → ★ 작업본 대본 (여러 개) ★ ─ 웹 검증·수정 / XLSX 다운로드 / 수정한 XLSX 재업로드 / 버전·되돌리기
   → 인물표·장소표·줄거리/관계도 생성 → 보기·수정 / XLSX 다운로드
   → (다음 단계) 캐릭터별 TTS 목소리 매핑

[오디오북]  (AI 없음, 비용 없음)
작품 등록(유형: 오디오북, 도서번호·작업자·성우(선택)) + 원고 DOCX
   → 원고 정리·문장 분리(자동) → 파일 나누기(장 단위, 시트당 900행) → 쪽 범위 확인
   → XLSX / ZIP 다운로드  book_{작품명}_({쪽})_{도서번호}-{순번}_{YYMMDD}{작업자}.xlsx
   → 엑셀에서 수정원칙대로 고침 → [수정본 올리기] → 미리보기 → 그 파일만 교체 (자동 백업)
   → (2단계) 웹 편집·읽을 내용 변환 → TTS
```

## 6. 화면 / URL

| URL | 설명 |
|---|---|
| `GET /` | 메인 대시보드 (작품 목록) |
| `POST /projects/delete` | 체크한 작품과 관련 정보 모두 삭제 (되돌릴 수 없음, AI 작업 중인 작품은 제외) |
| `GET /projects/new` · `POST /projects` | 신규 작품 등록 (원고는 선택: DOCX `manuscript` 또는 PDF `manuscript_pdf` → Word 로 변환) |
| `GET /projects/{id}` | 작품 상세 (원고 분석, AI 변환, 작업본, 인물표) |
| `POST /projects/{id}/edit` | 작품명·설명 수정 |
| `POST /projects/{id}/manuscript` | 원고 없이 등록한 작품에 원고 추가 |
| `GET /projects/{id}/manuscript/download` · `/manuscript/source.pdf` | 지금 원고(Word, PDF 면 변환본) · 원본 PDF 내려받기 |
| `POST /projects/{id}/manuscript/replace` | 수정한 DOCX 로 원고 교체 (이전 원고는 `manuscript_backups/`) |
| `POST /projects/{id}/convert` · `/convert/cancel` | AI 대본 변환 시작 (화 범위, `target`: 작업본 번호에 이어서 / `new` 새 작업본) · 중단 |
| `GET /projects/{id}/convert/status` | 변환 진행 상태 JSON (진행률·경과·남은 예상 시간) |
| `GET /projects/{id}/bible/status` | 인물표 생성 진행 상태 JSON (같은 형식) |
| `POST /projects/{id}/convert/apply` · `/convert/delete` | 체크한 변환(`seqs`)의 결과를 `target` 작업본(또는 `new`)에 반영 · 변환 기록 삭제(작업본 함께) |
| `GET /projects/{id}/script` | 대본 검증·수정 화면 (전체 검토 목록 포함). 작업본 2부터는 `?work=2` (아래 대본 주소 모두 같음) |
| `GET /projects/{id}/script/characters` | 배역 목록 (비슷한 이름 표시, 이름 변경) |
| `GET/PUT /api/projects/{id}/script/episodes/{n}` | 편집 화면용 화 단위 조회/저장 (JSON) |
| `GET /projects/{id}/script.xlsx` | 작업본 대본 XLSX 다운로드 |
| `POST /projects/{id}/script/upload` → `/upload/apply` | 수정한 XLSX 업로드 → 미리보기 → 적용 |
| `POST /projects/{id}/script/rename` | 배역명 일괄 변경 |
| `POST /projects/{id}/script/versions` · `/versions/{vid}/restore` | 버전 저장 · 되돌리기 |
| `POST /projects/{id}/bible/generate` · `/bible/cancel` | 인물표·장소표 생성 · 중단 |
| `GET /projects/{id}/bible` · `GET/PUT /api/projects/{id}/bible` (`?stage=1` 초안 · `4` 최종) | 인물표 초안·최종 보기·수정 · 조회/저장 API |
| `POST /projects/{id}/bible/restore` | 인물표 백업으로 되돌리기 |
| `POST /projects/{id}/stage/confirm` | 차수 확정 (모든 작업본 → 'n차 확정' 버전) |
| `GET /projects/{id}/manuscript/parts/{n}/docx` · `/pdf` · `POST …/parts/{n}/replace` | 원고 조각 내려받기 · 조각 교체 |
| `GET /projects/{id}/bible.xlsx` | 인물표·장소표·줄거리/관계도 XLSX 다운로드 |
| `GET /projects/{id}/audiobook` | 오디오북 대본: 정리 결과, 파일명 정보, 파일 목록(자동분할·내려받기·수정본 올리기), 백업 |
| `POST /projects/{id}/audiobook/meta` · `/parts` · `/regenerate` | 도서번호·성우·작업자 / 쪽 범위·포함 / 원고로 다시 만들기 |
| `GET /projects/{id}/audiobook/parts/{n}.xlsx` · `GET /projects/{id}/audiobook.zip` | 파일 하나 / 포함한 파일 모두 (`?marks=0` 검토 표시 없이) |
| `POST /projects/{id}/audiobook/parts/{n}/upload` → `/audiobook/upload/apply` (또는 `/cancel`) | 수정본 XLSX 올리기 → 미리보기 → 그 파일만 교체 |
| `POST /projects/{id}/audiobook/backups/restore` | 백업으로 되돌리기 |
| `GET /health` | 서버 동작 확인 |

## 7. 폴더 구조

```
audio-drama-platform/
├── app/
│   ├── main.py · config.py · database.py
│   ├── models/          # project, conversion(변환 작업), script_version, work_binding(작업본 묶임), bible_job (DB) / script, bible (데이터 구조)
│   ├── routers/         # projects(상세·변환), script(검증·업로드·버전·배역), bible(인물표)
│   ├── services/
│   │   ├── llm/         # ★ AI 공급자 교체형 연결: claude_provider, gemini_provider, openai_provider
│   │   ├── project_files · file_service   # 작품 폴더 배치(모든 경로·삭제 대기 폴더), 원고 저장·PDF 변환·원고 백업
│   │   ├── docx_parser · text_cleaner · draft_builder   # 원고 분석, 규칙 기반 초안
│   │   ├── ai_job · ai_converter · conversion_service · job_numbering · work_binding   # AI 작업 공용(시작·중단·진행률), AI 대본 변환, 작품별 작업 번호, 변환 ↔ 작업본 묶임
│   │   ├── stage_service   # 차수 확정(오디오드라마): 1차 → 4차 → Master, 체크리스트 메모, 파일명 SCver
│   │   ├── manuscript_split   # 큰 원고(50MB 초과)를 원고 조각으로 나누기·이어 붙이기
│   │   ├── script_store · script_upload · xlsx_writer · xlsx_reader   # 작업본, 버전, XLSX 입출력
│   │   ├── bible_generator · bible_service · bible_xlsx  # 인물표·장소표·줄거리
│   │   └── audiobook_parser · audiobook_sentences · audiobook_script · audiobook_xlsx · audiobook_service  # 오디오북
│   ├── resources/       # XLSX 템플릿(드라마·인물표·오디오북), AI 지시문(prompts/), 오디오북 규칙 목록(rules/)
│   ├── templates/ · static/
├── data/                # (Git 제외) DB, 작품별 원고·작업본·인물표·AI 캐시
├── docs/                # GUIDE.md(지침서), script_guide.md(드라마 규칙), audiobook_rules.md(오디오북 규칙), samples/(Git 제외)
├── tools/               # evaluate_conversion(드라마 정확도), evaluate_audiobook(오디오북 정확도), list_models(모델 목록)
├── tests/
├── setup.bat · run.bat · test.bat · setup.sh · run.sh
├── .env.example · requirements.txt
```

## 8. 업로드 규칙 / 상태값

- 원고: `.docx` 만, 최대 20MB(`MAX_UPLOAD_SIZE_MB`), 실제로 열리는 DOCX인지 확인, 파일명 경로·특수문자 제거, 이미 원고가 있으면 덮어쓰지 않음
- 대본 XLSX 재업로드: `.xlsx` 만, 다운로드한 양식 그대로 수정, 미리보기 후 적용 (직전 상태 자동 백업)
- 작품 유형: `drama`(오디오드라마, 기본) / `audiobook`(오디오북) — 대본 작업을 시작한 뒤에는 바꿀 수 없음
- 작품 상태: `registered`(등록됨) → `uploaded`(원고 업로드 완료) → `converting`(AI 변환 중) → `converted`(AI 대본 완료) / `convert_failed`(AI 변환 실패)
- 작업 상태(변환·인물표 생성): `queued` → `running` → `completed` / `failed` / `cancelling` → `cancelled`

## 9. 문제 해결 (자주 묻는 것)

| 증상 | 해결 |
|---|---|
| 오류 원인을 모르겠음 | `logs/app.log` 확인 |
| `.env` 를 고쳤는데 반영 안 됨 | 서버 재시작 |
| "Claude Code CLI에 로그인되어 있지 않습니다" / `Credit balance too low` | `claude` → `/logout` → `/login` → **Claude account with subscription** |
| "… API_KEY 가 설정되지 않았습니다" | 고른 공급자의 키를 `.env` 에 넣고 재시작 |
| Gemini "할당량이 없습니다" (`FreeTier`) | 무료 등급 키 → Google AI Studio 에서 결제 연결, 또는 다른 공급자 |
| `Address already in use` | 다른 포트로 실행 (`PORT=8001`) |
| 실수로 덮어씀 | 검증 화면 "버전" → [되돌리기] |

전체 표: [지침서 10장](docs/GUIDE.md)
