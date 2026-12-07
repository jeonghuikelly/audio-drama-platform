@AGENTS.md

## Claude Code 전용

- 커스텀 커맨드: `.claude/commands/` — `/plan-report` 계획 보고, `/result-report` 9항목 결과 보고, `/ship-main` 커밋·푸시, `/run-server` 서버 확인
- 스킬: `.claude/skills/` — `ai-job-guard`(.py 고치기 전 AI 작업 확인), `feature-docs`(기능 뒤 문서 갱신), `accuracy-eval`(AI 정확도·비용 측정)
- 데스크톱 앱에서는 작업 목록·마무리 요약 도구를 쓰고, 공유할 보고서는 아티팩트로 만든다.
