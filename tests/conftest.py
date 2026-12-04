"""테스트 공통 설정.

실제 data/ 폴더를 건드리지 않도록 임시 폴더를 DB·업로드·로그 경로로 지정한다.
(app 모듈을 import 하기 전에 환경변수를 먼저 설정해야 한다.)
"""
import io
import os
import shutil
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ads-test-"))
os.environ["DATABASE_PATH"] = str(_TMP / "test.db")
os.environ["UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["LOG_DIR"] = str(_TMP / "logs")
os.environ["MAX_UPLOAD_SIZE_MB"] = "1"
os.environ["MAX_SOURCE_SIZE_MB"] = "2"
# 실제 .env 의 AI 설정·키를 테스트가 읽지 않도록 고정 (load_dotenv 는 이미 있는 값을 덮어쓰지 않음)
os.environ["AI_PROVIDER"] = "claude-cli"
for _key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_WORKSPACE_ID"):
    os.environ[_key] = ""

import pytest  # noqa: E402
from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    # 테스트마다 빈 DB / 빈 업로드 폴더에서 시작 (임시 폴더이므로 실제 데이터와 무관)
    Base.metadata.drop_all(bind=engine)
    shutil.rmtree(os.environ["UPLOAD_DIR"], ignore_errors=True)
    with TestClient(app) as c:  # with 블록 안에서 lifespan(init_db) 실행
        yield c


@pytest.fixture()
def sync_jobs(monkeypatch):
    """AI 작업(변환·인물표 생성)을 백그라운드 스레드 대신 바로 실행. AI 설정은 가짜 키 (호출은 각 테스트가 바꿔 끼움)."""
    from app import config
    from app.services import ai_job
    monkeypatch.setattr(ai_job, "launch", ai_job.run)
    monkeypatch.setattr(config, "AI_PROVIDER", "claude-api")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")


@pytest.fixture()
def upload_dir() -> Path:
    return Path(os.environ["UPLOAD_DIR"])


def make_docx_bytes(text: str = "제1화. 테스트 원고입니다.") -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
