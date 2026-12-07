# 개발 규칙 (코드·문서·테스트)

`AGENTS.md` 에서 가리키는 내부 규칙. 사람용 개발 원칙은 `docs/GUIDE.md` 2장, 이 파일은 코드를 고칠 때 지키는 규칙이다.

## 작업 중 확인 (서버가 켜져 있을 때)

`.py` 를 고치기 전에 진행 중인 AI 작업을 확인한다. 하나라도 있으면 고치지 말고 사용자에게 알린다.

```bash
.venv/bin/python .claude/skills/ai-job-guard/check_jobs.py
```

## 한 가지 일은 한 모듈에서

같은 규칙을 두 곳에서 구현하지 않는다. 바꿀 때는 아래 모듈 한 곳만 고친다.

| 일 | 모듈 |
|---|---|
| AI 작업(변환·인물표 생성)의 시작·중단·진행률, **AI 작업 중 막는 행동**(`RULES` 표) | `app/services/ai_job.py` |
| 작품 폴더 안의 모든 경로, 삭제 대기 폴더 옮기기·되돌리기·정리 | `app/services/project_files.py` |
| 변환 ↔ 작업본 연결(작업본 묶임), 함께 지우기 | `app/services/work_binding.py` |
| 차수 순서·확정·체크리스트, 인물표 종류(초안 1차·최종 4차 `BIBLE_KINDS`), 대본 파일명 `SCver` | `app/services/stage_service.py` |
| 인물표 저장·백업·생성 시작 | `app/services/bible_service.py` |
| 큰 원고 나누기·합치기 (파일만) | `app/services/manuscript_split.py` |
| 원고 넣기·교체·조각 교체, 작품 삭제 | `app/services/project_service.py` |
| 작품 상태 (저장하지 않고 계산) | `project_service.status` |

- 새 저장 영역(예: 목소리 배정)은 `project_files.py` 에 경로 함수를 더한다. 다른 곳에서 경로를 이어 붙이지 않는다.
- 새 'AI 작업 중 막는 행동'은 `ai_job.RULES` 에 한 줄 더하고 `tests/test_locks.py` 의 `EXPECTED` 도 고친다.

## DB

- 새 표는 서버 시작 때 자동 생성 (`app/database.py` 의 모델 import 목록에 더함).
- 기존 표에 열을 더할 때는 `app/database.py` 의 `_ADDED_COLUMNS` 에 적는다 (서버 시작 때 없는 열만 기본값으로 추가). GUIDE 8.4 에 'N번째' 로 기록.
- 열 이름 바꾸기·지우기는 이 방식으로 안 되므로 따로 계획한다.

## 오디오드라마와 오디오북

작품 유형마다 흐름이 다르다. 차수·확정·인물표·배역은 **오디오드라마에만** 있고, 오디오북은 장 단위 파일·시트당 900행·성우 한 명. 규칙표(`docs/audiobook_rules.md`)는 오디오북 전용, 대본 작성 규칙은 `docs/script_guide.md`.

## 화면·문구

- 사용자에게 보이는 글(오류·안내·버튼)은 쉬운 한국어 문장, GLOSSARY 용어로. 예외는 사용자에게 보여 줄 오류 클래스(`…Error`)로 던지고 라우터가 화면에 표시.
- 지우거나 덮어쓰는 행동은 확인란 또는 확인 창을 거치고, 바꾸기 전 상태를 백업한다.
- 프레임워크 없는 HTML/CSS/JS. 화면 조각·스크립트는 기능마다 파일 하나.

## 테스트

- 기능마다 `tests/test_*.py` 에 시험을 더한다. AI 는 가짜 응답, 파일은 임시 폴더 (`tests/conftest.py`).
- 끝나면 **일부러 망가뜨리기**: 핵심 줄을 잠깐 바꿔 테스트가 실패하는지 확인하고 되돌린다 (`git diff --stat` 로 되돌린 것 확인).
- 실데이터 확인은 `data/` 복사본으로 다른 포트에 띄워서 (`DATABASE_PATH=… UPLOAD_DIR=… LOG_DIR=… uvicorn … --port 8801`).

## 문서

기능을 마치면 `.claude/skills/feature-docs/SKILL.md` 점검 목록대로 GUIDE·GLOSSARY·README·`.env.example` 을 맞춘다.
결정은 GUIDE 11장 표에 '결정 (날짜) | 이유' 로 남기고, 예전 결정을 바꾸면 무엇을 바꿨는지 적는다.
