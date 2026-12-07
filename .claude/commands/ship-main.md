---
description: 테스트 → 금지 파일 확인 → main 에 커밋·푸시 (사용자가 요청했을 때만)
argument-hint: [커밋 메시지 요약]
---

사용자가 커밋·푸시를 요청했을 때만 실행한다. 요약: $ARGUMENTS

1. `.venv/bin/pytest -q` 전체 통과 확인. 실패하면 멈추고 보고.
2. `git status --short` 로 바뀐 파일을 보고, 이번 작업의 파일만 올린다 (`git add -u` + 새 파일은 이름을 지정해서).
   - 올리지 않는 것: `.env`, `data/`, `logs/`, `docs/samples/`, `.venv/`, 사용자가 '그대로 두기'로 정한 미추적 파일
   - `git diff --cached --name-only` 에 위 경로가 없는지, 변경 내용에 API 키가 없는지 확인
3. `docs/GUIDE.md` 1장 표에 지난 커밋의 `(이번)` 이 남아 있으면 그 커밋 번호로 바꾼다 (이번 작업 줄은 `(이번)` 그대로).
4. 커밋 메시지: 첫 줄은 한국어 한 줄 요약, 본문은 기능별 짧은 목록과 `테스트 N개 통과`, 마지막 줄:
   `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`
5. `git push origin main` → `git status -sb` 로 `main...origin/main` 확인, 남은 미추적 파일을 보고.
