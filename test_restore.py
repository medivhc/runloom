import pytest
from test_evolution import board, start, submit
from verify_restore import rehearse


def test_restore_rejects_active_missing_and_corrupt(board, tmp_path):
    job = start(board)
    db = tmp_path / "state.db"
    runs = tmp_path / "runs"
    with pytest.raises(ValueError, match="lease"):
        rehearse(db, runs)
    submit(board, job)
    folder = runs / job["run"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "TASK.md").write_text("task")
    with pytest.raises(ValueError, match="Missing"):
        rehearse(db, runs)
    report = folder / "1-develop-report.md"
    report.write_text("wrong")
    with pytest.raises(ValueError, match="mismatch"):
        rehearse(db, runs)
    report.write_text("evidence")
    before = db.read_bytes()
    assert rehearse(db, runs)["reports"] == 1
    assert db.read_bytes() == before
    report.unlink()
    report.symlink_to(folder / "TASK.md")
    with pytest.raises(ValueError, match="unsafe"):
        rehearse(db, runs)
