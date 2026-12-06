"""`uv sync`, and the Windows dance around the running im.exe.

Nothing here runs uv. `sync` is handed a runner that stands in for it, and a
platform, so the Windows behavior is tested on any machine: renaming a file
works the same everywhere, and what Windows refuses is stood in for by a runner
that says "Access is denied".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from im_course_tools import environment, uvenv


@pytest.fixture(autouse=True)
def a_recent_uv(monkeypatch):
    monkeypatch.setattr(uvenv, "uv_version", lambda *a, **k: (0, 13, 0))


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A course folder whose .venv has the Windows im.exe in it."""
    folder = tmp_path / "instructing-machines"
    scripts = folder / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "im.exe").write_bytes(b"the old im")
    return folder


UV = Path("C:/Users/s/.local/bin/uv.exe")


class Runner:
    """Stands in for uv: records what it saw, answers from a script of results."""

    def __init__(self, folder: Path, results, writes_new_im: bool = False):
        self.folder = folder
        self.results = list(results)
        self.writes_new_im = writes_new_im
        self.saw_im_while_running: list[bool] = []
        self.commands: list[list[str]] = []

    def __call__(self, command):
        self.commands.append(command)
        im = uvenv.venv_script(self.folder, "im", windows=True)
        self.saw_im_while_running.append(im.exists())
        if self.writes_new_im:
            im.write_bytes(b"the new im")
        return self.results.pop(0)


def test_the_running_im_is_moved_aside_before_uv_runs(folder):
    runner = Runner(folder, [(0, "")])
    said = []
    assert environment.sync(folder, said.append, uv=UV, windows=True, runner=runner,
                            pid=42, sleep=lambda s: None) == 0
    assert runner.saw_im_while_running == [False]          # out of uv's way
    assert runner.commands == [[str(UV), "sync", "--inexact", "--directory", str(folder)]]


def test_im_is_put_back_when_uv_did_not_write_a_new_one(folder):
    """uv rewrites im.exe only when it reinstalls the package; otherwise the
    folder must not be left with no `im` at all."""
    environment.sync(folder, lambda line: None, uv=UV, windows=True,
                     runner=Runner(folder, [(0, "")]), pid=42, sleep=lambda s: None)
    assert (folder / ".venv" / "Scripts" / "im.exe").read_bytes() == b"the old im"


def test_a_new_im_from_uv_is_kept(folder):
    environment.sync(folder, lambda line: None, uv=UV, windows=True,
                     runner=Runner(folder, [(0, "")], writes_new_im=True), pid=42,
                     sleep=lambda s: None)
    scripts = folder / ".venv" / "Scripts"
    assert (scripts / "im.exe").read_bytes() == b"the new im"
    assert (scripts / "im.exe.old-42").read_bytes() == b"the old im"


def test_the_copies_put_aside_are_cleaned_up_on_the_next_run(folder):
    scripts = folder / ".venv" / "Scripts"
    (scripts / "im.exe.old-7").write_bytes(b"from an earlier run")
    environment.sync(folder, lambda line: None, uv=UV, windows=True,
                     runner=Runner(folder, [(0, "")]), pid=42, sleep=lambda s: None)
    assert not (scripts / "im.exe.old-7").exists()


def test_access_denied_is_retried_once(folder):
    runner = Runner(folder, [(2, "error: failed to remove file: Access is denied. (os error 5)"),
                             (0, "")])
    slept = []
    said = []
    assert environment.sync(folder, said.append, uv=UV, windows=True, runner=runner,
                            pid=42, sleep=slept.append) == 0
    assert len(runner.commands) == 2
    assert slept
    assert "Trying once more" in "\n".join(said)


def test_access_denied_twice_tells_the_student_to_close_notebooks(folder):
    denied = (2, "Access is denied. (os error 5)")
    said = []
    code = environment.sync(folder, said.append, uv=UV, windows=True,
                            runner=Runner(folder, [denied, denied]), pid=42,
                            sleep=lambda s: None)
    printed = "\n".join(said)
    assert code == 2
    assert "Close every notebook" in printed
    assert "sync --inexact --directory" in printed
    # And im.exe is back, so `im update` can be run again.
    assert (folder / ".venv" / "Scripts" / "im.exe").exists()


def test_some_other_failure_is_not_retried(folder):
    runner = Runner(folder, [(1, "error: No solution found")])
    assert environment.sync(folder, lambda line: None, uv=UV, windows=True,
                            runner=runner, pid=42, sleep=lambda s: None) == 1
    assert len(runner.commands) == 1


def test_a_rename_that_is_refused_is_retried_once_and_then_given_up(folder):
    attempts = []

    def refuse(source, target):
        attempts.append(source)
        raise PermissionError(13, "in use")

    said = []
    assert environment.move_aside(folder, said.append, pid=42, sleep=lambda s: None,
                                  rename=refuse) is None
    assert len(attempts) == 2
    assert "trying anyway" in "\n".join(said)


def test_nothing_is_renamed_anywhere_but_windows(tmp_path):
    folder = tmp_path / "course"
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / ".venv" / "bin" / "im").write_text("#!/bin/sh\n")
    runner = Runner(folder, [(0, "")])
    assert environment.sync(folder, lambda line: None, uv=UV, windows=False,
                            runner=runner) == 0
    assert (folder / ".venv" / "bin" / "im").exists()


def test_no_uv_at_all_says_where_to_get_it(tmp_path, monkeypatch):
    monkeypatch.setattr(uvenv, "find_uv", lambda *a, **k: None)
    said = []
    assert environment.sync(tmp_path, said.append, windows=False,
                            runner=lambda c: pytest.fail("ran anyway")) == 1
    assert "Install it again" in "\n".join(said)
