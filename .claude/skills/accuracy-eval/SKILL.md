---
name: accuracy-eval
description: AI 공급자·모델·확신도 기준을 바꾸거나 변환 품질을 확인할 때, 샘플 정답 대본과 비교해 정확도·비용을 측정한다 (실제 AI 호출은 사용자 승인 후).
---

# AI 변환 정확도 측정

판단 기준은 **틀린 행을 노란 칸(검토 필요)으로 표시하는가** 다. 싸고 빨라도 틀린 행을 확정해 버리면 쓰지 않는다 (GUIDE 7.5 Gemini Flash 사례).

1. **승인**: 실제 변환은 비용이 든다. 공급자·모델·범위(기본 1화)·예상 비용을 말하고 승인을 받는다.
2. **시험용 작품**: 기존 작품과 섞이지 않게 새 작품으로 등록해 변환한다 (예: `… (Sonnet 시험)`). `.env` 의 `AI_PROVIDER`·`CLAUDE_MODEL` 등을 바꿨다면 서버 재시작.
3. **측정** (프로젝트 폴더에서, 샘플은 `docs/samples/`):
   ```bash
   .venv/bin/python -m tools.evaluate_conversion data/uploads/<작품ID>/conversion/job<DB작업ID>.json "docs/samples/샘플_나혼자만레벨업_1권_261003율아.xlsx"
   ```
   - `job<N>` 의 N 은 DB 작업 id (화면의 '변환 #' 순번과 다름).
   - 모델 비교는 **임시 호칭=실명** 값으로 한다.
   - 오디오북은 `python -m tools.evaluate_audiobook <원고.docx> <샘플.xlsx>` (AI 호출 없음).
4. **기록**: 확정 비율·확정 정확도·구간별 실제 정확도(기준 0.80/0.85/0.90)·검토 행 수·시간·비용을 GUIDE 7.5 표 형식으로 추가하고, 기준을 바꾸면 11장 결정 기록과 GUIDE 1장 'AI 설정' 줄도 바꾼다.

샘플 원고·대본은 저작권 자료라 Git·외부 서비스(무료 등급 키 포함)로 보내지 않는다.
