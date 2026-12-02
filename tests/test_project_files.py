"""작품 폴더 배치 (app/services/project_files.py): 작업본 번호 ↔ 폴더 이름, 지우다 남은 폴더 정리."""
from app.services import project_files


def _make_work(pid: int, work: int) -> None:
    folder = project_files.work_dir(pid, work)
    folder.mkdir(parents=True, exist_ok=True)
    project_files.working_file(pid, work).write_text("{}", encoding="utf-8")


def test_work_number_and_folder_name_round_trip(client):
    for work in (1, 2, 10):
        _make_work(5, work)
    assert [project_files.work_dir(5, w).name for w in (1, 2, 10)] == ["script", "script-2", "script-10"]
    # 작업본 폴더처럼 보이지만 아닌 것: 번호 1 을 다른 이름으로, 숫자가 아님, 0, working.json 없음
    for name in ("script-1", "script-x", "script-0", "script-3"):
        (project_files.root(5) / name).mkdir()
    (project_files.root(5) / "script-1" / "working.json").write_text("{}", encoding="utf-8")
    assert project_files.works(5) == [1, 2, 10]
    assert project_files.works(999) == []  # 작품 폴더가 없음


def test_detached_work_leaves_list_and_returns_on_restore(client):
    _make_work(5, 1)
    _make_work(5, 2)
    moved = project_files.detach_work(5, 2)
    assert moved.name.startswith(".deleting-script-2-") and project_files.works(5) == [1]
    project_files.restore_work(5, 2, moved)
    assert project_files.works(5) == [1, 2]
    assert project_files.detach_work(5, 7) is None  # 없는 작업본


def test_purge_leftovers_removes_what_detach_made(client):
    """실제로 옮겨 만든 이름을 서버 시작 때 치우는지: 만드는 규칙과 찾는 규칙이 어긋나면 여기서 잡힌다."""
    _make_work(5, 1)
    _make_work(5, 2)
    _make_work(6, 1)
    work_left = project_files.detach_work(5, 2)  # 지우기 전에 서버가 꺼졌다고 침
    project_left = project_files.detach_project(6)
    assert work_left.exists() and project_left.exists()
    project_files.purge_leftovers()
    assert not work_left.exists() and not project_left.exists()
    assert project_files.works(5) == [1]  # 남은 작업본은 그대로


def test_restore_project(client):
    _make_work(5, 1)
    moved = project_files.detach_project(5)
    assert not project_files.root(5).exists()
    project_files.restore_project(5, moved)
    assert project_files.works(5) == [1]
    assert project_files.detach_project(999) is None
