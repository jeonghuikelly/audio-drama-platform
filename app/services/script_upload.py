"""수정한 대본 XLSX 재업로드: 읽기 → 미리보기(변경 요약) → 적용."""
import difflib
import json
import logging
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import config
from app.models.script import Script, ScriptLine
from app.models.script_version import SOURCE_UPLOAD
from app.services import script_store, xlsx_reader

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

MAX_EXAMPLES = 40


class UploadError(Exception):
    """사용자에게 보여줄 업로드 오류."""


@dataclass
class UploadPreview:
    filename: str
    episodes: int = 0
    lines: int = 0
    changed: int = 0
    added: int = 0
    removed: int = 0
    episodes_added: list[str] = field(default_factory=list)
    episodes_removed: list[str] = field(default_factory=list)
    episode_changes: list[dict] = field(default_factory=list)  # 화별 변경 수
    examples: list[dict] = field(default_factory=list)  # 변경 예시

    @property
    def has_changes(self) -> bool:
        return bool(self.changed or self.added or self.removed or self.episodes_added or self.episodes_removed)


def _pending_path(project_id: int, work: int = 1):
    return script_store.script_dir(project_id, work) / "pending_upload.json"


def _signature(line: ScriptLine) -> tuple:
    """변경 비교용: 화면/엑셀에 보이는 내용 기준."""
    return (line.display_character(), line.display_scene(), line.display_text(), line.note,
            line.special.value, line.text_uncertain, line.scene_uncertain)


def _row_view(line: ScriptLine | None) -> dict | None:
    if line is None:
        return None
    return {"character": line.display_character(), "scene": line.display_scene(),
            "text": line.display_text()[:150], "note": line.note[:80]}


def read_upload(project_id: int, filename: str | None, data: bytes, work: int = 1) -> UploadPreview:
    """업로드 파일을 읽어 대기 파일로 저장하고 미리보기를 만든다."""
    if not filename or not filename.strip().lower().endswith(".xlsx"):
        raise UploadError("XLSX 파일(.xlsx)만 업로드할 수 있습니다.")
    # 경로/특수문자 제거 (기록·표시용)
    name = _UNSAFE.sub("_", filename.replace("\\", "/").split("/")[-1]).strip()[:200]
    if not data:
        raise UploadError("빈 파일은 업로드할 수 없습니다.")
    if len(data) > config.MAX_UPLOAD_SIZE_BYTES:
        raise UploadError(f"파일 크기는 {config.MAX_UPLOAD_SIZE_MB}MB 이하여야 합니다.")
    try:
        script = xlsx_reader.read_script(data)
    except xlsx_reader.XlsxImportError as exc:
        raise UploadError(str(exc)) from exc

    working = script_store.load_working(project_id, work)
    preview = build_preview(working.script if working else Script(title=""), script, name)

    path = _pending_path(project_id, work)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"filename": preview.filename, "script": script.to_dict()}, ensure_ascii=False),
                    encoding="utf-8")
    logger.info("XLSX 업로드 미리보기: project=%s 작업본 %d file=%s 변경=%d 추가=%d 삭제=%d",
                project_id, work, preview.filename, preview.changed, preview.added, preview.removed)
    return preview


def build_preview(old: Script, new: Script, filename: str) -> UploadPreview:
    p = UploadPreview(filename=filename, episodes=len(new.episodes),
                      lines=sum(len(e.lines) for e in new.episodes))
    old_by_title = {e.title: e for e in old.episodes}
    new_titles = {e.title for e in new.episodes}
    p.episodes_removed = [t for t in old_by_title if t not in new_titles]
    for ep in new.episodes:
        before = old_by_title.get(ep.title)
        if before is None:
            p.episodes_added.append(ep.title)
            continue
        a = [_signature(l) for l in before.lines]
        b = [_signature(l) for l in ep.lines]
        changed = added = removed = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            if tag == "replace":
                n = min(i2 - i1, j2 - j1)
                changed += n
                added += max(0, (j2 - j1) - n)
                removed += max(0, (i2 - i1) - n)
                for k in range(n):
                    _example(p, ep.title, j1 + k + 1, before.lines[i1 + k], ep.lines[j1 + k])
            elif tag == "insert":
                added += j2 - j1
                for k in range(j1, j2):
                    _example(p, ep.title, k + 1, None, ep.lines[k])
            elif tag == "delete":
                removed += i2 - i1
                for k in range(i1, i2):
                    _example(p, ep.title, None, before.lines[k], None)
        if changed or added or removed:
            p.episode_changes.append({"title": ep.title, "changed": changed, "added": added, "removed": removed})
        p.changed += changed
        p.added += added
        p.removed += removed
    return p


def _example(p: UploadPreview, title: str, line_no: int | None, old: ScriptLine | None, new: ScriptLine | None):
    if len(p.examples) < MAX_EXAMPLES:
        p.examples.append({"episode": title, "line": line_no, "old": _row_view(old), "new": _row_view(new)})


def has_pending(project_id: int, work: int = 1) -> bool:
    return _pending_path(project_id, work).exists()


def apply_pending(db: Session, project_id: int, work: int = 1):
    path = _pending_path(project_id, work)
    if not path.exists():
        raise UploadError("적용할 업로드 파일이 없습니다. 다시 업로드해 주세요.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    script = Script.from_dict(payload["script"])
    version = script_store.replace_all(db, project_id, script, SOURCE_UPLOAD, f"XLSX 업로드: {payload['filename']}",
                                       work=work)
    path.unlink(missing_ok=True)
    logger.info("XLSX 업로드 적용: project=%s 작업본 %d file=%s", project_id, work, payload["filename"])
    return version


def discard_pending(project_id: int, work: int = 1) -> None:
    _pending_path(project_id, work).unlink(missing_ok=True)
