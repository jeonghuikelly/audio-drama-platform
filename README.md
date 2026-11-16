# AI Audio Drama Studio

웹소설 Word(DOCX) 원고를 업로드해 AI 오디오드라마 대본(XLSX)으로 변환하고,
등장인물별 TTS 목소리를 매핑하는 제작 플랫폼입니다. (로컬 실행용 POC/MVP)

> - 지시서 001: 작품 관리 기본 골격 — 대시보드, 작품 등록, DOCX 업로드, 작품 상세 화면
> - 지시서 002: 원고 분석(화 분할·통계) + 규칙 기반 **대본 초안 XLSX** 다운로드 (AI 미사용)
> - AI 대본 변환·캐릭터/TTS 설정은 다음 단계에서 구현합니다.

## 1. 요구 사항

- Ubuntu (WSL2 포함), Python 3.10 이상 (개발 환경: Python 3.14)

## 2. 설치 (최초 1회)

```bash
cd ~/projects/audio-drama-platform
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # 필요하면 .env 값 수정
```

## 3. 서버 실행

```bash
cd ~/projects/audio-drama-platform
source .venv/bin/activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

브라우저에서 접속: **http://127.0.0.1:8000**
(WSL2에서 실행해도 Windows 브라우저에서 같은 주소로 접속됩니다.)

종료: 터미널에서 `Ctrl + C`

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
| `GET /projects/{id}/script-draft.xlsx` | 대본 초안 XLSX 다운로드 |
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

## 9. 대본 초안 XLSX (지시서 002)

- 규칙 문서: [`docs/script_guide.md`](docs/script_guide.md) — **0장 확정 결정사항이 가이드 원문보다 우선**합니다.
- 템플릿 `app/resources/script_template.xlsx` 를 열어서 채우므로 테마 색·글꼴·열 너비가 샘플과 같습니다.
  (openpyxl로 새 파일을 만들면 다른 테마가 들어가 색이 달라지므로 템플릿을 꼭 사용)
- 초안에서 자동 처리되는 것: 화 분할, 따옴표 정제, 해설/대사/속마음 분리, `***` 구분선, 메시지·상태창, 효과음(일부), 문서 서식, 색상·테두리·E 병합
- 초안에서 비워두는 것 (AI 변환 단계에서 채움): 대사 화자(`?` 노란색), 장소(`[?]` 빨간 글씨), 회상·상상·전화 판별
- 해설 한 셀 최대 글자 수: `.env` 의 `NARRATION_MAX_CHARS` (기본 500)

## 10. 문제 해결

- 오류가 나면 `logs/app.log` 를 먼저 확인하세요.
- `Address already in use` → 이미 서버가 실행 중입니다. 기존 터미널을 종료하거나 `--port 8001` 로 실행하세요.
- 데이터를 처음부터 다시 시작하려면 서버를 끈 뒤 `data/app.db` 와 `data/uploads/` 안의 폴더를 직접 백업/삭제하세요.
