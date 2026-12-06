"""`im retire-pixi`, against fixture pixi-era folders in a temporary home.

Nothing here touches the real home folder, the real VS Code, the real shell
files or the real pixi: every one of them is handed in as a path or a stand-in.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from im_course_tools import editor, retire
from im_course_tools.cli import main

PIXI_TOML = "[workspace]\nname = 'instructing-machines'\nchannels = ['conda-forge']\n"

PATH_BLOCK = ('\n' + retire.SHELL_MARKER + '\n'
              'case ":$PATH:" in\n'
              '    *":$HOME/.pixi/bin:"*) ;;\n'
              '    *) export PATH="$HOME/.pixi/bin:$PATH" ;;\n'
              'esac\n')
BRIDGE_BLOCK = ('\n' + retire.SHELL_MARKER + '\n'
                '[[ -f ~/.zshrc ]] && source ~/.zshrc\n')


@pytest.fixture(autouse=True)
def no_real_vscode(tmp_path, monkeypatch):
    data = tmp_path / "vscode-data"
    monkeypatch.setattr(editor, "user_data_dir", lambda *a, **k: data)
    monkeypatch.setattr(editor, "code_command", lambda: None)
    return data


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def old_folder(home: Path, name: str = "instructing-machines-old-20260901-120000") -> Path:
    """A pixi-era course folder, with a student's work in it."""
    folder = home / name
    (folder / ".pixi" / "envs" / "default" / "bin").mkdir(parents=True)
    (folder / ".pixi" / "envs" / "default" / "bin" / "python").write_text("")
    (folder / "pixi.toml").write_text(PIXI_TOML)
    (folder / "pixi.lock").write_text("version: 6\n")
    (folder / "pixi.toml.backup").write_text(PIXI_TOML)
    (folder / ".pin_pixi_path.py").write_text("# tell VS Code where pixi is\n")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"")
    # The student's.
    (folder / "hello.ipynb").write_text("{}")
    (folder / "week1").mkdir()
    (folder / "week1" / "notes.ipynb").write_text("my notes")
    (folder / "week1" / "__pycache__").mkdir()
    (folder / "data").mkdir()
    (folder / "data" / "x.csv").write_text("a\n")
    (folder / "projects" / "alignmentproject").mkdir(parents=True)
    (folder / "projects" / "alignmentproject" / "alignmentproject.py").write_text("mine")
    return folder


STUDENTS = ("hello.ipynb", "week1/notes.ipynb", "week1/__pycache__", "data/x.csv",
            "projects/alignmentproject/alignmentproject.py")


class Pixi:
    def __init__(self, code: int = 0):
        self.calls = []
        self.code = code

    def __call__(self, command):
        self.calls.append(command)
        return self.code, "pixi said something\n"


def run(home: Path, *folders, windows: bool = False, ask=lambda q: True, **kwargs):
    said: list[str] = []
    kwargs.setdefault("which", lambda name: None)
    kwargs.setdefault("runner", Pixi())
    kwargs.setdefault("environ", {})
    kwargs.setdefault("roots", [])
    code = retire.retire(list(folders), said.append, ask, home=home, windows=windows,
                         pid=99, **kwargs)
    return code, "\n".join(said)


@pytest.mark.parametrize("windows", [False, True])
def test_an_old_folder_loses_its_pixi_files_and_keeps_the_students(home, windows):
    folder = old_folder(home)
    code, said = run(home, windows=windows, yes=True)
    assert code == 0, said
    for name in ("pixi.toml", "pixi.lock", "pixi.toml.backup", ".pin_pixi_path.py",
                 ".pixi", "__pycache__"):
        assert not (folder / name).exists(), name
    assert not list(folder.glob(retire.RETIRED + "*"))
    for name in STUDENTS:
        assert (folder / name).exists(), name
    assert "notebooks, data, week folders and projects are not touched" in said


def test_it_lists_and_asks_first_and_no_means_nothing(home):
    folder = old_folder(home)
    asked = []
    code, said = run(home, ask=lambda q: asked.append(q) or False)
    assert asked == ["Go ahead?"]
    assert ".pixi/" in said and "pixi.toml" in said
    assert "Nothing has been changed." in said
    assert (folder / ".pixi").exists() and (folder / "pixi.toml").exists()
    assert code == 0


def test_a_second_run_has_nothing_to_do(home):
    old_folder(home)
    run(home, yes=True)
    code, said = run(home, ask=lambda q: pytest.fail("asked with nothing to do"))
    assert code == 0
    assert "Nothing from the pixi version of the course is left" in said


@pytest.mark.skipif(sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="needs a folder the test user cannot delete from")
@pytest.mark.parametrize("windows", [False, True])
def test_a_run_after_a_partial_failure_finishes_the_job(home, windows):
    folder = old_folder(home)
    stuck = folder / ".pixi" / "envs" / "default" / "bin"
    stuck.chmod(0o500)                          # its file cannot be deleted
    try:
        code, said = run(home, windows=windows, yes=True)
        assert code == 1
        assert "Close VS Code" in said
        assert not (folder / "pixi.toml").exists()      # the rest went
    finally:
        for left in [folder / ".pixi", *folder.glob(retire.RETIRED + "*")]:
            inner = left / "envs" / "default" / "bin"
            if inner.exists():
                inner.chmod(0o700)
    code, said = run(home, windows=windows, yes=True)
    assert code == 0, said
    assert not (folder / ".pixi").exists()
    assert not list(folder.glob(retire.RETIRED + "*"))
    assert (folder / "week1" / "notes.ipynb").exists()


def test_a_pixi_project_that_is_not_the_course_is_refused(home):
    other = home / "my-pixi-project"
    (other / ".pixi").mkdir(parents=True)
    (other / "pixi.toml").write_text("[workspace]\nname = 'my-thesis'\n")
    code, said = run(home, other, yes=True)
    assert code == 1
    assert "will not touch it" in said
    assert (other / ".pixi").exists() and (other / "pixi.toml").exists()


def test_one_wrong_folder_stops_the_whole_request(home):
    folder = old_folder(home)
    code, _ = run(home, folder, home / "nonexistent", yes=True)
    assert code == 1
    assert (folder / "pixi.toml").exists()


def test_a_pixi_project_that_is_not_the_course_is_not_found_either(home):
    other = home / "instructing-machines-old-1"
    (other / ".pixi").mkdir(parents=True)
    (other / "pixi.toml").write_text("[workspace]\nname = 'something-else'\n")
    code, said = run(home, yes=True)
    assert code == 0
    assert (other / ".pixi").exists()


def test_the_home_folder_is_never_a_course_folder(home):
    """Its .pixi is pixi's own home, holding every global tool."""
    (home / ".pixi" / "bin").mkdir(parents=True)
    (home / "widget-check.ipynb").write_text("{}")
    (home / "pixi.toml").write_text(PIXI_TOML)
    code, _ = run(home, home, yes=True)
    assert code == 1
    assert (home / ".pixi" / "bin").exists()


def test_the_book_repository_is_never_a_course_folder(home):
    # The book's repository is cloned to ~/instructing-machines, where
    # find_folders looks, and its authoring pixi.toml carries the course name.
    repo = home / "instructing-machines"
    (repo / ".git").mkdir(parents=True)
    (repo / ".pixi" / "envs" / "default").mkdir(parents=True)
    (repo / "pixi.toml").write_text(PIXI_TOML)
    (repo / "pixi.lock").write_text("version: 6\n")
    assert not retire.is_pixi_course_folder(repo, home, {})
    assert retire.find_folders(home, windows=False, roots=[], environ={}) == []
    code, said = run(home, repo, yes=True)
    assert code != 0
    assert (repo / "pixi.toml").exists() and (repo / ".pixi").exists()


def test_a_course_named_manifest_alone_is_not_enough(home):
    # No .git, but none of the files only a student's course folder has either.
    folder = home / "instructing-machines"
    (folder / ".pixi").mkdir(parents=True)
    (folder / "pixi.toml").write_text(PIXI_TOML)
    assert not retire.is_pixi_course_folder(folder, home, {})


def test_a_folder_with_only_its_environment_left_is_still_recognised(home):
    folder = old_folder(home)
    (folder / "pixi.toml").unlink()
    (folder / ".check_env.py").write_text("")
    code, _ = run(home, folder, yes=True)
    assert code == 0
    assert not (folder / ".pixi").exists()


def test_a_uv_folder_is_left_alone(home):
    """~/instructing-machines is this year's folder once step 3 is done."""
    new = home / "instructing-machines"
    (new / ".venv").mkdir(parents=True)
    (new / "pyproject.toml").write_text('[project]\nname = "instructing-machines"\n')
    code, said = run(home, yes=True)
    assert code == 0
    assert (new / ".venv").exists()
    assert "Nothing from the pixi version" in said


def test_old_folders_on_the_windows_drive_are_found_too(home, tmp_path):
    drive = tmp_path / "C"
    folder = old_folder(drive, "instructing-machines")
    code, _ = run(home, windows=True, roots=[drive], yes=True)
    assert code == 0
    assert not (folder / ".pixi").exists()


# --- the machine ---------------------------------------------------------------- #

def test_the_user_setting_the_extension_wrote_is_removed(home, no_real_vscode):
    user = no_real_vscode / "User"
    user.mkdir(parents=True)
    (user / "settings.json").write_text(
        '{\n    // mine\n    "python.useEnvironmentsExtension": false,\n'
        '    "editor.fontSize": 13\n}\n')
    code, said = run(home, yes=True)
    assert code == 0
    text = (user / "settings.json").read_text()
    assert "useEnvironmentsExtension" not in text
    assert "// mine" in text and '"editor.fontSize": 13' in text
    assert list(user.glob("settings.json.*.backup"))


def test_the_settings_that_outrank_the_venv_are_named_and_kept(home, no_real_vscode):
    user = no_real_vscode / "User"
    user.mkdir(parents=True)
    (user / "settings.json").write_text('{"python-envs.defaultEnvManager": "x"}')
    code, said = run(home, yes=True)
    assert "python-envs.defaultEnvManager" in said
    assert "defaultEnvManager" in (user / "settings.json").read_text()


def test_the_pixi_extension_is_uninstalled(home, tmp_path, monkeypatch):
    log = tmp_path / "code.log"
    stub = tmp_path / "code"
    stub.write_text("#!/bin/sh\n"
                    f'echo "$@" >> "{log}"\n'
                    f'if [ "$1" = "--list-extensions" ]; then echo {editor.PIXI_EXTENSION}; fi\n')
    stub.chmod(0o755)
    if sys.platform == "win32":
        pytest.skip("the stand-in `code` is a shell script")
    code, said = run(home, yes=True, code=stub)
    assert f"--uninstall-extension {editor.PIXI_EXTENSION}" in log.read_text()
    assert "Reload Window" in said


def test_the_courses_pixi_global_im_is_uninstalled_and_nothing_else(home):
    pixi_home = home / ".pixi"
    (pixi_home / "envs" / "im-course-tools").mkdir(parents=True)
    (pixi_home / "envs" / "quarto").mkdir(parents=True)
    (pixi_home / "bin").mkdir()
    (pixi_home / "bin" / "pixi").write_text("")
    pixi = Pixi()
    code, said = run(home, yes=True, runner=pixi)
    assert code == 0
    assert pixi.calls == [[str(pixi_home / "bin" / "pixi"), "global", "uninstall",
                           "im-course-tools"]]
    assert (pixi_home / "envs" / "quarto").exists()


def test_no_global_im_means_pixi_is_not_run(home):
    (home / ".pixi" / "envs" / "quarto").mkdir(parents=True)
    pixi = Pixi()
    run(home, yes=True, runner=pixi, which=lambda name: "/bin/pixi")
    assert pixi.calls == []


def test_pixi_home_is_where_pixi_says(home, tmp_path):
    elsewhere = tmp_path / "pixi-home"
    (elsewhere / "envs" / "im-course-tools").mkdir(parents=True)
    pixi = Pixi()
    run(home, yes=True, runner=pixi, which=lambda name: "/bin/pixi",
        environ={"PIXI_HOME": str(elsewhere)})
    assert pixi.calls == [["/bin/pixi", "global", "uninstall", "im-course-tools"]]


def test_a_failed_global_uninstall_is_said_and_fails_the_run(home):
    (home / ".pixi" / "envs" / "im-course-tools").mkdir(parents=True)
    code, said = run(home, yes=True, runner=Pixi(code=1), which=lambda n: "/bin/pixi")
    assert code == 1
    assert "pixi said something" in said


# --- the shell lines --------------------------------------------------------------- #

def test_the_path_lines_are_left_alone_without_shell(home):
    (home / ".zshenv").write_text("export EDITOR=vim\n" + PATH_BLOCK)
    old_folder(home)
    code, said = run(home, yes=True)
    assert retire.SHELL_MARKER in (home / ".zshenv").read_text()
    assert "--shell" in said


def test_with_shell_the_pixi_line_goes_and_the_rest_stays(home):
    (home / ".zshenv").write_text("export EDITOR=vim\n" + PATH_BLOCK)
    (home / ".zprofile").write_text("# mine\n" + BRIDGE_BLOCK)
    fish = home / ".config" / "fish" / "config.fish"
    fish.parent.mkdir(parents=True)
    fish.write_text("set -x A 1\n\n" + retire.SHELL_MARKER + '\nfish_add_path "$HOME/.pixi/bin"\n')
    code, said = run(home, yes=True, shell=True)
    assert code == 0
    assert (home / ".zshenv").read_text() == "export EDITOR=vim\n"
    assert (home / ".zprofile").read_text() == "# mine\n" + BRIDGE_BLOCK   # the bridge stays
    assert fish.read_text() == "set -x A 1\n"
    assert list(home.glob(".zshenv.*.backup"))


def test_windows_has_no_shell_lines_to_look_for(home):
    (home / ".bashrc").write_text(PATH_BLOCK)
    code, said = run(home, yes=True, shell=True, windows=True)
    assert retire.SHELL_MARKER in (home / ".bashrc").read_text()


def test_the_block_finder_leaves_what_it_does_not_recognise():
    text = "a\n" + retire.SHELL_MARKER + "\nsomething the course never wrote\n"
    assert retire.without_pixi_lines(text) == (text, 0)


# --- the command ------------------------------------------------------------------ #

def test_the_command_passes_its_flags_through(monkeypatch, tmp_path):
    seen = {}

    def fake(folders, echo, ask, yes, shell):
        seen.update(folders=folders, yes=yes, shell=shell)
        return 0

    monkeypatch.setattr(retire, "retire", fake)
    result = CliRunner().invoke(main, ["retire-pixi", "--yes", "--shell", str(tmp_path)])
    assert result.exit_code == 0
    assert seen == {"folders": [tmp_path], "yes": True, "shell": True}


def test_the_command_does_not_upgrade_im_first(monkeypatch):
    from im_course_tools import release
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("upgraded anyway"))
    monkeypatch.setattr(retire, "retire", lambda *a, **k: 0)
    assert CliRunner().invoke(main, ["retire-pixi"]).exit_code == 0
