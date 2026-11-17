# AI Audio Drama Studio

웹소설 Word(DOCX) 원고를 업로드해 AI 오디오드라마 대본(XLSX)으로 변환하고,
등장인물별 TTS 목소리를 매핑하는 제작 플랫폼입니다. (로컬 실행용 POC/MVP)

> - 지시서 001: 작품 관리 기본 골격 — 대시보드, 작품 등록, DOCX 업로드, 작품 상세 화면
> - 지시서 002: 원고 분석(화 분할·통계) + 규칙 기반 **대본 초안 XLSX** 다운로드 (AI 미사용)
> - 지시서 003: 작품 정보 수정 + **Claude API 대본 변환** (화자·장소·특수 장면 주석, 확신도 80% 기준)
> - 지시서 004: **작업본 대본** 중심 흐름 — 변환 중단, 웹 검증·수정, XLSX 다운로드/재업로드, 버전 관리
> - 지시서 005: **인물표·장소표·줄거리/관계도** 생성·편집·XLSX, 전체 검토 목록, 배역 목록
> - 지시서 006: **AI 공급자 교체형 구조** — 기본 Gemini, `.env` 의 `AI_PROVIDER` 로 ChatGPT·Claude 전환 ([지침서 7.3](docs/GUIDE.md))
> - 캐릭터/TTS 설정은 다음 단계에서 구현합니다.

> 📘 개발·운영 전체 지침: [`docs/GUIDE.md`](docs/GUIDE.md)

## 1. 요구 사항

- Ubuntu (WSL2 포함), Python 3.10 이상 (개발 환경: Python 3.14)

## 2. 다른 PC에서 실행하기 (소스만 받아서)

`.env`(API 키), DB, 업로드한 원고는 GitHub에 올라가지 않습니다. 소스만 받아도 아래처럼 실행하면 필요한 것을 자동으로 만듭니다.

**준비물**: Python 3.10 이상 ([python.org](https://www.python.org/downloads/) — Windows 설치 시 *Add python.exe to PATH* 체크), 인터넷 연결

| | Windows | Ubuntu / WSL / macOS |
|---|---|---|
| 처음 설치 | `setup.bat` 더블클릭 | `./setup.sh` |
| 서버 실행 | `run.bat` 더블클릭 (설치가 안 됐으면 자동 설치) | `./run.sh` |
| 테스트 | `test.bat` | `.venv/bin/python -m pytest -q` |
| 가상환경 폴더 | `.venv-win` | `.venv` |

- 설치 스크립트가 하는 일: Python 확인 → 가상환경 생성 → 라이브러리 설치(`requirements.txt`) → `data/`, `logs/` 폴더 생성 → **`.env` 가 없으면 `.env.example` 을 복사해서 만듦**
- 실행 후 브라우저에서 http://127.0.0.1:8000 (Windows 는 자동으로 열림)
- 포트 바꾸기: Windows `set PORT=8001` 후 `run.bat` / Linux `PORT=8001 ./run.sh`
- **AI 기능**: 만들어진 `.env` 에 `AI_PROVIDER` 와 해당 API 키를 넣고 서버를 다시 시작 ([지침서 7.3](docs/GUIDE.md))
- 다른 PC의 작업 데이터(작품·원고·대본)는 옮겨지지 않습니다. 옮기려면 서버를 끄고 `data/` 폴더를 통째로 복사하세요.
- Windows 와 WSL 에서 같은 폴더를 번갈아 써도 가상환경이 섞이지 않도록 폴더를 나눴습니다 (`.venv-win` / `.venv`).

## 3. 개발용 실행 (코드 수정 시 자동 재시작)

```bash
cd ~/projects/audio-drama-platform
source .venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

`--reload` 는 코드(.py)가 바뀌면 자동으로 다시 시작하지만 `.env` 변경은 감지하지 못합니다 → `.env` 를 고치면 서버를 다시 시작하세요.

## 4. 테스트

```bash
source .venv/bin/activate
python -m pytest -v
```

테스트는 임시 폴더를 사용하므로 실제 `data/` 의 DB와 원고에는 영향을 주지 않습니다.

## 5. 폴더 구조

```
audio-drama-platform/
├── app/
│   ├── main.py              # FastAPI 앱 생성, 로그 설정, 라우터 등록
│   ├── config.py            # .env 설정값 읽기
│   ├── database.py          # SQLite 연결, 테이블 생성
│   ├── models/project.py    # Project 테이블 + 작업 상태값
│   ├── models/script.py     # 대본 행 데이터 구조 (ScriptLine / Episode / Script)
│   ├── routers/projects.py  # 화면 URL 처리 (대시보드/등록/상세/업로드/초안 다운로드)
│   ├── services/
│   │   ├── project_service.py  # 작품 입력 검증, 생성, 조회
│   │   ├── file_service.py     # DOCX 검증, 저장
│   │   ├── docx_parser.py      # 원고 분석: 목차 인식, 화 분할, 출판사 서식코드 처리
│   │   ├── text_cleaner.py     # 따옴표 정제, 해설/대사/속마음 분리
│   │   ├── draft_builder.py    # 규칙 기반 대본 초안 (ScriptLine 목록) 생성
│   │   ├── xlsx_writer.py      # 템플릿 기반 대본 XLSX 생성 (색상/테두리/병합)
│   │   └── script_service.py   # 화면과 위 기능 연결
│   ├── resources/           # 대본·인물표/장소표 XLSX 템플릿 (빈 양식)
│   ├── templates/           # HTML 화면 (Jinja2)
│   └── static/              # CSS, JavaScript
├── data/
│   ├── app.db               # SQLite DB (자동 생성, Git 제외)
│   └── uploads/{작품ID}/    # 업로드 원고 (Git 제외)
├── logs/app.log             # 실행/오류 로그 (Git 제외)
├── docs/
│   ├── script_guide.md      # 대본 작성 가이드 + 확정 결정사항 (규칙의 기준 문서)
│   └── samples/             # 샘플 원고·대본 (저작권 자료, Git 제외)
├── tests/                   # pytest 테스트
├── .env.example             # 설정 예시
└── requirements.txt
```

## 6. 화면 / URL

| URL | 설명 |
|---|---|
| `GET /` | 메인 대시보드 (작품 목록) |
| `GET /projects/new` | 신규 작품 등록 화면 |
| `POST /projects` | 작품 등록 (원고 DOCX는 선택) |
| `GET /projects/{id}` | 작품 상세 화면 |
| `POST /projects/{id}/manuscript` | 원고 없이 등록한 작품에 원고 추가 |
| `POST /projects/{id}/edit` | 작품명/작품 설명 수정 |
| `POST /projects/{id}/convert` | AI 대본 변환 시작 (화 범위 지정) |
| `POST /projects/{id}/convert/cancel` | AI 변환 중단 (진행 중인 구간이 끝나면 멈춤) |
| `GET /projects/{id}/script` | 대본 검증·수정 화면 |
| `GET/PUT /api/projects/{id}/script/episodes/{n}` | 편집 화면용 화 단위 조회/저장 (JSON) |
| `GET /projects/{id}/script.xlsx` | 작업본 대본 XLSX 다운로드 |
| `POST /projects/{id}/script/upload` → `/upload/apply` | 수정한 XLSX 업로드 → 미리보기 → 적용 |
| `POST /projects/{id}/script/rename` | 배역명 일괄 변경 |
| `GET /projects/{id}/script/characters` | 배역 목록 (비슷한 이름 표시, 이름 변경) |
| `POST /projects/{id}/bible/generate` · `/bible/cancel` | 인물표·장소표 생성 · 중단 |
| `GET /projects/{id}/bible` · `GET/PUT /api/projects/{id}/bible` | 인물표 보기·수정 화면 · 조회/저장 API |
| `GET /projects/{id}/bible.xlsx` | 인물표·장소표·줄거리/관계도 XLSX 다운로드 |
| `POST /projects/{id}/script/versions` · `/versions/{vid}/restore` | 버전 저장 · 되돌리기 |
| `GET /health` | 서버 동작 확인 |

## 7. 업로드 규칙

- `.docx` 파일만 허용 (확장자 + 실제 DOCX 열림 여부 둘 다 확인)
- 최대 용량: `.env` 의 `MAX_UPLOAD_SIZE_MB` (기본 20MB)
- 파일명: 경로/특수문자 제거, 200자 이하
- 저장 위치: `data/uploads/{작품ID}/{무작위이름}.docx` (원본 파일명은 DB에 저장)
- 이미 원고가 있는 작품은 덮어쓰지 않음

## 8. 작업 상태값

| 값 | 화면 표시 |
|---|---|
| `registered` | 등록됨 (원고 없음) |
| `uploaded` | 원고 업로드 완료 |

## 9. 대본 XLSX 서식 (지시서 002)

- 규칙 문서: [`docs/script_guide.md`](docs/script_guide.md) — **0장 확정 결정사항이 가이드 원문보다 우선**합니다.
- 템플릿 `app/resources/script_template.xlsx` 를 열어서 채우므로 테마 색·글꼴·열 너비가 샘플과 같습니다.
  (openpyxl로 새 파일을 만들면 다른 테마가 들어가 색이 달라지므로 템플릿을 꼭 사용)
- 규칙 기반 초안은 다운로드하지 않고 AI 변환의 입력으로만 사용합니다. 초안에서 자동 처리되는 것: 화 분할, 따옴표 정제, 해설/대사/속마음 분리, `***` 구분선, 메시지·상태창, 효과음(일부), 문서 서식, 색상·테두리·E 병합
- 초안에서 비워두는 것 (AI 변환 단계에서 채움): 대사 화자(`?` 노란색), 장소(`[?]` 빨간 글씨), 회상·상상·전화 판별
- 해설 한 셀 최대 글자 수: `.env` 의 `NARRATION_MAX_CHARS` (기본 500)

## 10. AI 대본 변환 (지시서 003)

1. 연동 방식 선택 (`.env` 의 `CLAUDE_BACKEND`)
   - `cli` (기본): Claude Code CLI 사용 → Claude 요금제 사용량에서 차감. Ubuntu 터미널에서 `claude` 실행 → `/login` 으로 1회 로그인 필요. 도구는 모두 끈 상태(`--tools ""`)로 호출하며 API 키는 CLI에 전달하지 않음
   - `api`: `ANTHROPIC_API_KEY` 입력 (키가 워크스페이스에 묶여 있지 않으면 `ANTHROPIC_WORKSPACE_ID` 도 입력) → 토큰 과금
   - `.env` 를 바꾼 뒤에는 서버 재시작
2. 작품 상세 → "AI 대본 변환"에서 화 범위를 고르고 시작 → 진행률 자동 갱신 → 완료 후 다운로드

- 방식: 규칙 기반 초안 행에 AI가 **주석만** 단다 (원문 보존). 지시문: `app/resources/prompts/convert_instructions.md`
- 화자 확신도 `SPEAKER_CONFIDENCE_THRESHOLD`(기본 0.8) 이상만 배역 확정, 미만은 `이름?` 노란색 + F열 근거
- 구간별 결과는 `data/uploads/{작품ID}/conversion/cache/` 에 저장 → 실패/재시작 후 다시 실행하면 이어서 진행 (이미 변환한 구간은 API 재호출 없음)
- 비용/토큰은 화면과 `logs/app.log` 에 기록 (단가는 `.env` 의 `PRICE_*`)
- 정확도 측정 (샘플 정답 대본과 비교):
  ```bash
  python -m tools.evaluate_conversion data/uploads/<작품ID>/conversion/job<작업ID>.json "docs/samples/<샘플대본>.xlsx"
  ```

## 11. 작업본 대본 · 검증 · 재업로드 (지시서 004)

- **작업본**: 작품마다 하나인 "현재 대본" (`data/uploads/{작품ID}/script/working.json`)
  - AI 변환이 끝나면 화 단위로 작업본에 합쳐짐 (원고 순서 유지). 직접 수정한 화를 다시 변환하려면 "수정한 화 덮어쓰기" 체크 필요 (자동 백업)
- **변환 중단**: [변환 중단] → 진행 중인 구간까지 끝내고 멈춤. 끝까지 변환된 화만 작업본에 반영, 다시 시작하면 이어서 진행
- **검증·수정 화면** (`/projects/{id}/script`): 화 선택, 엑셀과 같은 색 표시, "검토 필요만 보기", 셀 수정, 종류/특수 장면 변경, [확인], 행 추가/삭제, `Ctrl+S` 저장
  - 배역을 직접 고치면 화자 확인 완료로 처리
- **XLSX 재업로드**: 다운로드한 양식 그대로 수정 → 업로드 → 변경 요약/예시 미리보기 → [적용]
  - 배역 끝의 `?` 를 지우거나 노란 칸에 이름을 채우면 확인 완료로 인식, 빨간 글씨는 불확실 표시로 유지
- **버전**: AI 반영·업로드·되돌리기 시 자동 기록 (덮어쓰기 직전 자동 백업 포함), 수동 [버전 저장], [되돌리기]

## 12. 문제 해결

- 오류가 나면 `logs/app.log` 를 먼저 확인하세요.
- `Address already in use` → 이미 서버가 실행 중입니다. 기존 터미널을 종료하거나 `--port 8001` 로 실행하세요.
- 데이터를 처음부터 다시 시작하려면 서버를 끈 뒤 `data/app.db` 와 `data/uploads/` 안의 폴더를 직접 백업/삭제하세요.
