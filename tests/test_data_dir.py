"""~/.skyfall holds the brain's control socket, so it must stay private (0700)."""

import pytest

from skyfall.server import socket_path
from skyfall.tasks import TaskStore


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".skyfall" / "tasks.sqlite").close()
    assert mode(home / ".skyfall") == 0o700


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".skyfall" / "tasks.sqlite").close()
    assert socket_path(8765) == home / ".skyfall" / "control-8765.sock"


def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".skyfall").mkdir(mode=0o755)
    (home / ".skyfall").chmod(0o755)
    socket_path(8765)
    assert mode(home / ".skyfall") == 0o700


@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".skyfall").mkdir()
    (home / ".skyfall").chmod(unsafe)
    with pytest.raises(PermissionError):
        socket_path(8765)
    assert mode(home / ".skyfall") == unsafe
