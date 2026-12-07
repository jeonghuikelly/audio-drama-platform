---
description: 개발 서버 실행 명령 안내와 상태(포트·AI 작업) 확인
---

1. `ss -ltnp | grep -E ':(8800|8801)'` 로 서버가 떠 있는지 확인한다.
2. 진행 중인 AI 작업: `.venv/bin/python .claude/skills/ai-job-guard/check_jobs.py`
3. 사용자에게는 아래 명령을 안내한다 (`run.sh` 와 8000 포트가 아님):

```bash
cd ~/projects/audio-drama-platform && source .venv/bin/activate && uvicorn app.main:app --reload --host 0.0.0.0 --port 8800
```

접속: http://localhost:8800 . 내가 시험용으로 띄울 때는 8801 등 다른 포트, 끝나면 끈다.
