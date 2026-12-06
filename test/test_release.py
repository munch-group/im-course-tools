"""Tests for the version check and the upgrade.

None of this asks a package index anything. The two questions worth testing —
is this version older than that one, and what upgrades an install of this kind
— are answered from a string and from a folder layout, and both can be put on
disk exactly. The index itself is handed made-up answers.
"""

import json
import time
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from im_course_tools import cli, environment, release, uvenv
from im_course_tools.cli import main
from im_course_tools.course import CourseFolderNotFound
from im_course_tools.release import (CONDA, CONDA_GLOBAL, CONDA_PROJECT, PACKAGE, PIP,
                                     PIPX, SOURCE, UV_PROJECT, UV_VENV, UVX, Install)

COURSE_PYPROJECT = '[project]\nname = "instructing-machines"\nversion = "0.1.0"\n'


def lock_naming(version: str) -> str:
    """A uv.lock whose entry for this package is at `version`."""
    return ('version = 1\nrevision = 3\nrequires-python = ">=3.13"\n\n'
            '[[package]]\nname = "click"\nversion = "8.3.0"\n\n'
            f'[[package]]\nname = "{PACKAGE}"\nversion = "{version}"\n'
            'source = { registry = "https://pypi.org/simple" }\n')


def uv_course(where: Path) -> tuple[Path, Path]:
    """A uv course folder with the .venv uv builds in it: (folder, prefix)."""
    folder = where / "instructing-machines"
    prefix = folder / ".venv"
    (prefix / "im_course_tools").mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /x/bin\nuv = 0.13.0\nprompt = instructing-machines\n")
    (folder / "pyproject.toml").write_text(COURSE_PYPROJECT)
    return folder, prefix


@pytest.fixture(autouse=True)
def a_fresh_start(monkeypatch, tmp_path):
    """The check switched on, no answer remembered, and nothing said yet.

    This is the one module where the version check is the thing being tested,
    so it undoes the suite-wide fixture that switches it off. The index is
    never actually asked: every test that gets that far replaces `ask_index`.
    """
    monkeypatch.delenv("IM_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(release, "_said", False)
    monkeypatch.setattr(release, "cache_file", lambda home=None: tmp_path / "latest.json")


def conda_prefix(where: Path, channel: str = "https://conda.anaconda.org/munch-group/",
                 version: str = "0.1.3") -> Path:
    """A prefix with the record conda writes when it installs the package."""
    meta = where / "conda-meta"
    meta.mkdir(parents=True)
    (meta / f"{PACKAGE}-{version}-pyhd8ed1ab_0.json").write_text(json.dumps(
        {"name": PACKAGE, "version": version, "channel": channel}))
    (where / "im_course_tools").mkdir(parents=True, exist_ok=True)
    return where


def code_in(prefix: Path) -> Path:
    """A path standing in for the module file, so the install counts as installed."""
    return prefix / "im_course_tools" / "release.py"


# --- is that one newer than this one ---------------------------------------- #

@pytest.mark.parametrize("version, numbers", [
    ("0.1.4", (0, 1, 4)),
    ("v0.1.4", (0, 1, 4)),
    ("1.0", (1, 0)),
    ("0.1.4.rc1", (0, 1, 4)),
    ("0.1.4rc1", (0, 1)),
    ("", ()),
])
def test_a_version_is_read_as_the_numbers_it_starts_with(version, numbers):
    assert release.as_numbers(version) == numbers


def test_a_later_version_is_newer():
    assert release.newer("0.1.4", "0.1.3")
    assert release.newer("0.2.0", "0.1.9")
    assert release.newer("1.0", "0.9.9")


def test_the_same_version_is_not():
    assert not release.newer("0.1.3", "0.1.3")


def test_an_earlier_version_is_not():
    assert not release.newer("0.1.2", "0.1.3")


def test_a_release_candidate_is_not_newer_than_the_release_it_precedes():
    """Erring this way means a student is never sent to something older."""
    assert not release.newer("0.1.4.rc1", "0.1.4")


def test_no_answer_at_all_is_not_newer():
    assert not release.newer(None, "0.1.3")
    assert not release.newer("", "0.1.3")


# --- how did this copy get here ---------------------------------------------- #

def test_a_pixi_global_install_is_recognised(tmp_path):
    home = tmp_path / "home"
    prefix = conda_prefix(home / ".pixi" / "envs" / PACKAGE)
    install = release.describe(prefix, home=home, code=code_in(prefix))
    assert install.kind == CONDA_GLOBAL
    assert install.version == "0.1.3"


def test_an_install_inside_a_course_environment_is_recognised(tmp_path):
    course = tmp_path / "instructing-machines"
    course.mkdir()
    (course / "pixi.toml").write_text("[workspace]\n")
    prefix = conda_prefix(course / ".pixi" / "envs" / "default")
    install = release.describe(prefix, home=tmp_path / "home", code=code_in(prefix))
    assert install.kind == CONDA_PROJECT
    assert install.project == course


def test_a_conda_environment_somewhere_else_is_recognised(tmp_path):
    prefix = conda_prefix(tmp_path / "miniconda3" / "envs" / "work")
    install = release.describe(prefix, home=tmp_path / "home", code=code_in(prefix))
    assert install.kind == CONDA


def test_a_pip_install_is_recognised(tmp_path):
    prefix = tmp_path / "venv"
    (prefix / "im_course_tools").mkdir(parents=True)
    assert release.describe(prefix, home=tmp_path, code=code_in(prefix)).kind == PIP


def test_a_pipx_install_is_recognised(tmp_path):
    prefix = tmp_path / ".local" / "pipx" / "venvs" / PACKAGE
    (prefix / "im_course_tools").mkdir(parents=True)
    assert release.describe(prefix, home=tmp_path, code=code_in(prefix)).kind == PIPX


def test_the_venv_in_a_uv_course_folder_is_recognised(tmp_path):
    """Before 0.2 this fell through to pip, whose upgrade a uv .venv cannot run."""
    folder, prefix = uv_course(tmp_path)
    install = release.describe(prefix, home=tmp_path / "home", code=code_in(prefix))
    assert install.kind == UV_PROJECT
    assert install.project == folder
    assert install.upgradable


def test_a_uv_venv_that_is_not_the_course_folder_is_upgraded_with_uv_pip(tmp_path,
                                                                        monkeypatch):
    folder, prefix = uv_course(tmp_path)
    (folder / "pyproject.toml").write_text('[project]\nname = "my-own-thing"\n')
    install = release.describe(prefix, home=tmp_path / "home", code=code_in(prefix))
    assert install.kind == UV_VENV
    monkeypatch.setattr(release.uvenv, "find_uv", lambda *a, **k: Path("/bin/uv"))
    command, _ = release.upgrade_command(install)
    assert command[:4] == ["/bin/uv", "pip", "install", "--upgrade"]


def test_a_venv_uv_did_not_make_is_still_pip(tmp_path):
    folder, prefix = uv_course(tmp_path)
    (prefix / "pyvenv.cfg").write_text("home = /usr/bin\n")
    assert release.describe(prefix, home=tmp_path, code=code_in(prefix)).kind == PIP


def test_a_copy_run_by_uvx_is_recognised_and_never_upgraded(tmp_path, monkeypatch):
    """It has no pip, and the next `uvx ... @latest` fetches a fresh one anyway."""
    prefix = tmp_path / ".cache" / "uv" / "archive-v0" / "Ab12Cd"
    (prefix / "im_course_tools").mkdir(parents=True)
    install = release.describe(prefix, home=tmp_path, code=code_in(prefix), environ={})
    assert install.kind == UVX
    assert not install.upgradable
    monkeypatch.setattr(release, "describe", lambda *a, **k: install)
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: pytest.fail("asked anyway"))
    assert release.upgrade_if_newer(lambda line: None) is None


def test_code_run_from_outside_the_prefix_is_a_checkout(tmp_path):
    """The dev case: what is installed is not what is running, so nothing to upgrade."""
    prefix = conda_prefix(tmp_path / "env")
    install = release.describe(prefix, home=tmp_path,
                               code=tmp_path / "checkout" / "src" / "release.py")
    assert install.kind == SOURCE
    assert not install.upgradable


@pytest.mark.parametrize("channel, owner", [
    ("https://conda.anaconda.org/munch-group/", "munch-group"),
    ("https://conda.anaconda.org/munch-group/noarch", "munch-group"),
    ("https://conda.anaconda.org/conda-forge/osx-arm64", "conda-forge"),
    ("", release.DEFAULT_OWNER),
])
def test_the_publishing_account_is_read_off_the_channel(channel, owner):
    assert release.owner_of({"channel": channel}) == owner


# --- remembering the answer --------------------------------------------------- #

def test_a_recent_answer_is_used_without_asking_again(monkeypatch):
    release.write_cache("9.9.9")
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: pytest.fail("asked anyway"))
    assert release.latest(Install(PIP, "0.1.3", Path("/x"))) == "9.9.9"


def test_a_stale_answer_is_asked_again(monkeypatch):
    release.cache_file().parent.mkdir(parents=True, exist_ok=True)
    release.cache_file().write_text(json.dumps(
        {"asked": time.time() - release.GOOD_FOR - 1, "available": "0.0.1"}))
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: "9.9.9")
    assert release.latest(Install(PIP, "0.1.3", Path("/x"))) == "9.9.9"


def test_a_question_that_could_not_be_asked_is_retried_sooner(monkeypatch):
    """Being offline should cost one timeout an hour, not one every command."""
    now = time.time()
    assert release.fresh({"asked": now, "available": None})
    assert not release.fresh({"asked": now - release.RETRY_AFTER - 1, "available": None})
    assert release.fresh({"asked": now - release.RETRY_AFTER - 1, "available": "1.0"})


def test_an_answer_to_one_question_is_not_read_as_the_answer_to_another(monkeypatch):
    """A pixi global im from last year and this year's course im share a cache."""
    release.write_cache("0.1.29", "conda")
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: "0.2.1")
    assert release.latest(Install(UV_PROJECT, "0.2.0", Path("/x"))) == "0.2.1"
    assert release.latest(Install(UV_PROJECT, "0.2.0", Path("/x"))) == "0.2.1"


def test_the_check_can_be_switched_off_entirely(monkeypatch):
    monkeypatch.setenv("IM_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: pytest.fail("asked anyway"))
    assert release.latest() is None


# --- what upgrades it --------------------------------------------------------- #

@pytest.fixture
def tools(monkeypatch):
    """pixi, conda and pipx all present, so the command chosen is the tested part."""
    monkeypatch.setattr(release.shutil, "which", lambda name: f"/bin/{name}")


def test_a_global_install_is_upgraded_globally(tools):
    command, folder = release.upgrade_command(Install(CONDA_GLOBAL, "0.1.3", Path("/x")))
    assert command == ["/bin/pixi", "global", "update", PACKAGE]
    assert folder is None


def test_a_course_environment_is_upgraded_in_the_course_folder(tools, tmp_path):
    command, folder = release.upgrade_command(
        Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path))
    assert command == ["/bin/pixi", "update", PACKAGE]
    assert folder == tmp_path


def test_a_course_upgrade_installs_after_updating_the_lock(tools, tmp_path):
    """`pixi update` only rewrites pixi.lock; the environment changes on install."""
    prepared = release.upgrade_command(
        Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path))
    assert release.as_typed(prepared) == [
        f'cd "{tmp_path}"', f"/bin/pixi update {PACKAGE}", "/bin/pixi install"]


def test_a_course_upgrade_runs_the_install_and_reads_the_new_version(tools, tmp_path,
                                                                    monkeypatch):
    prefix = conda_prefix(tmp_path / "env", version="0.1.3")
    install = Install(CONDA_PROJECT, "0.1.3", prefix, project=tmp_path)
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[1:] == ["install"]:               # what actually changes the env
            meta = prefix / "conda-meta"
            for old in meta.glob(f"{PACKAGE}-*.json"):
                old.unlink()
            (meta / f"{PACKAGE}-0.2.0-py_0.json").write_text(json.dumps(
                {"name": PACKAGE, "version": "0.2.0"}))
        return type("Finished", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    lines = []
    assert release.upgrade(install, lines.append) == 0
    assert calls == [["/bin/pixi", "update", PACKAGE], ["/bin/pixi", "install"]]
    assert "still" not in "\n".join(lines)


def test_a_failed_lock_update_is_not_followed_by_an_install(tools, tmp_path, monkeypatch):
    install = Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path)
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return type("Finished", (), {"returncode": 2, "stdout": ""})()

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    assert release.upgrade(install, lambda line: None) == 2
    assert calls == [["/bin/pixi", "update", PACKAGE]]


def test_another_conda_environment_is_upgraded_from_its_own_channel(tools):
    command, _ = release.upgrade_command(
        Install(CONDA, "0.1.3", Path("/x"), owner="munch-group"))
    assert command[:2] == ["/bin/conda", "update"]
    assert "munch-group" in command


def test_a_pip_install_is_upgraded_with_pip(tools):
    command, _ = release.upgrade_command(Install(PIP, "0.1.3", Path("/x")))
    assert command[1:] == ["-m", "pip", "install", "--upgrade", PACKAGE]


def test_a_pipx_install_is_upgraded_with_pipx(tools):
    command, _ = release.upgrade_command(Install(PIPX, "0.1.3", Path("/x")))
    assert command == ["/bin/pipx", "upgrade", PACKAGE]


def test_a_course_environment_is_told_to_run_im_update(tools):
    """`uv sync` alone would rebuild from the lock already in the folder."""
    command, folder = release.upgrade_command(Install(UV_PROJECT, "0.2.0", Path("/x"),
                                                      project=Path("/c")))
    assert command == ["im", "update"]


def test_a_checkout_has_nothing_to_run(tools):
    assert release.upgrade_command(Install(SOURCE, "0.1.3", Path("/x"))) is None


def test_a_conda_install_with_no_conda_to_drive_it_has_nothing_to_run(monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: None)
    assert release.upgrade_command(Install(CONDA, "0.1.3", Path("/x"))) is None


# --- saying so ---------------------------------------------------------------- #

def test_nothing_is_said_when_this_is_the_current_version(tools):
    lines = []
    assert not release.say_if_newer(lines.append, "0.1.3", Install(PIP, "0.1.3", Path("/x")))
    assert lines == []


def test_a_newer_version_is_named_with_the_command_that_gets_it(tools):
    lines = []
    assert release.say_if_newer(lines.append, "0.2.0", Install(PIP, "0.1.3", Path("/x")))
    printed = "\n".join(lines)
    assert "0.1.3 -> 0.2.0" in printed
    assert "pip install --upgrade" in printed


def test_it_is_only_said_once(tools):
    lines = []
    install = Install(PIP, "0.1.3", Path("/x"))
    assert release.say_if_newer(lines.append, "0.2.0", install)
    assert not release.say_if_newer(lines.append, "0.2.0", install)


def test_a_checkout_is_told_it_cannot_be_upgraded(tools):
    lines = []
    release.say_if_newer(lines.append, "0.2.0", Install(SOURCE, "0.1.3", Path("/x")))
    assert "cannot upgrade" in "\n".join(lines)


def test_the_background_notice_stays_quiet_when_switched_off(monkeypatch):
    monkeypatch.setenv("IM_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(release, "describe", lambda *a, **k: pytest.fail("looked anyway"))
    lines = []
    release.announce_later(lines.append)
    assert lines == []


# --- doing it ----------------------------------------------------------------- #

@pytest.fixture
def upgradable(monkeypatch, tools):
    """An install one version behind, with the index saying so."""
    install = Install(PIP, "0.1.3", Path("/x"))
    monkeypatch.setattr(release, "describe", lambda *a, **k: install)
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: "0.2.0")
    return install


def ran(monkeypatch, returncode: int, becomes: str = "0.2.0", again: int = 0) -> list:
    """Stand in for the upgrade, the version probe after it, and the rerun.

    `becomes` is what the package reports afterwards, which is how an upgrade
    that ran perfectly and changed nothing gets to be tested. `again` is what
    the command says for itself when it is run the second time.
    """
    calls = []

    def fake_run(command, **kwargs):
        if any("importlib.metadata" in str(part) for part in command):
            return type("Finished", (), {"returncode": 0, "stdout": f"{becomes}\n"})()
        calls.append((command, kwargs))
        # The first is the upgrade, and anything after it is the command being
        # run again on what the upgrade installed.
        return type("Finished", (), {
            "returncode": returncode if len(calls) == 1 else again,
            "stdout": "",
        })()

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    monkeypatch.setattr(release.sys, "argv", ["im", "doctor", "--report"])
    return calls


def test_a_successful_upgrade_runs_the_whole_command_again(upgradable, monkeypatch):
    calls = ran(monkeypatch, 0)
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1) == 0
    assert len(calls) == 2                      # the upgrade, then the command
    assert calls[1][0][-2:] == ["doctor", "--report"]
    assert "Running `im doctor --report` again" in "\n".join(lines)


def test_nobody_is_asked_whether_to_upgrade(upgradable, monkeypatch):
    """The question is one a student cannot answer — they do not know what is
    in the newer one, and they are running this because something is already
    wrong. Not even the terminal is asked whether there is somebody there."""
    monkeypatch.setattr(release.sys.stdin, "isatty",
                        lambda: pytest.fail("looked for somebody to ask"))
    calls = ran(monkeypatch, 0)
    lines = []
    release.upgrade_if_newer(lines.append, timeout=0.1)
    assert len(calls) == 2
    assert "?" not in "\n".join(lines)


def test_what_the_new_one_says_is_what_im_exits_with(upgradable, monkeypatch):
    """The student typed one command and gets that command's answer, not the
    upgrade's."""
    ran(monkeypatch, 0, again=1)
    assert release.upgrade_if_newer(lambda line: None, timeout=0.1) == 1


def test_the_command_run_again_is_not_allowed_to_upgrade_as_well(upgradable, monkeypatch):
    calls = ran(monkeypatch, 0)
    release.upgrade_if_newer(lambda line: None, timeout=0.1)
    assert calls[1][1]["env"]["IM_NO_UPDATE_CHECK"] == "1"


def test_a_course_install_is_run_again_through_pixi_quietly(tools, tmp_path):
    """pixi is how everything else in that folder is reached, and its own
    progress is not what was asked for."""
    install = Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path)
    command, folder = release.rerun_command(install, ["doctor", "--report"])
    assert command == ["/bin/pixi", "--quiet", "run", "im", "doctor", "--report"]
    assert folder == tmp_path


def test_a_uv_course_install_is_run_again_through_uv_quietly(monkeypatch, tmp_path):
    """In the folder the student typed it in, with no second sync."""
    monkeypatch.setattr(release.uvenv, "find_uv", lambda *a, **k: Path("/bin/uv"))
    install = Install(UV_PROJECT, "0.2.0", Path("/x"), project=tmp_path)
    command, folder = release.rerun_command(install, ["doctor", "--report"])
    assert command == ["/bin/uv", "run", "--quiet", "--no-sync", "--project",
                       str(tmp_path), "im", "doctor", "--report"]
    assert folder is None


def test_anywhere_else_it_is_the_script_beside_this_interpreter(monkeypatch, tmp_path,
                                                                tools):
    """Not whatever `im` means on this PATH, which on a machine carrying two
    of them would pick the wrong one as often as not."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "im").write_text("")
    monkeypatch.setattr(release.sys, "executable", str(tmp_path / "bin" / "python"))
    command, folder = release.rerun_command(Install(PIP, "0.1.3", Path("/x")), ["doctor"])
    assert command == [str(tmp_path / "bin" / "im"), "doctor"]
    assert folder is None


def test_without_a_script_the_interpreter_is_asked_for_it_by_name(monkeypatch, tmp_path,
                                                                  tools):
    monkeypatch.setattr(release.sys, "executable", str(tmp_path / "python"))
    command, _ = release.rerun_command(Install(PIP, "0.1.3", Path("/x")), ["doctor"])
    assert command == [str(tmp_path / "python"), "-m", "im_course_tools", "doctor"]


def test_a_new_one_that_will_not_start_says_so_rather_than_pretending(upgradable,
                                                                      monkeypatch):
    calls = ran(monkeypatch, 0)

    def upgrade_then_refuse(command, **kwargs):
        if any("importlib.metadata" in str(part) for part in command):
            return type("Finished", (), {"returncode": 0, "stdout": "0.2.0\n"})()
        calls.append((command, kwargs))
        if len(calls) > 1:
            raise OSError("no such file")
        return type("Finished", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr(release.subprocess, "run", upgrade_then_refuse)
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1) == 1
    assert "could not be started" in "\n".join(lines)


def test_an_upgrade_that_ran_and_changed_nothing_is_not_called_a_success(upgradable,
                                                                          monkeypatch):
    """Otherwise the student is sent round the same loop for as long as they will go."""
    calls = ran(monkeypatch, 0, becomes="0.1.3")
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1) == 1
    printed = "\n".join(lines)
    assert "still 0.1.3" in printed
    assert len(calls) == 1                      # and it was not run again


def test_the_version_afterwards_is_read_off_disk_for_a_conda_install(tmp_path):
    """Not out of this process, which loaded its own version before any upgrade."""
    prefix = conda_prefix(tmp_path / "env", version="0.9.0")
    assert release.installed_now(Install(CONDA, "0.1.3", prefix)) == "0.9.0"


def test_a_failed_upgrade_stops_with_its_own_code_and_says_why(upgradable, monkeypatch):
    calls = ran(monkeypatch, 3)
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1) == 3
    assert "did not finish cleanly" in "\n".join(lines)
    assert len(calls) == 1                      # and it was not run again


def test_an_up_to_date_im_is_left_alone(monkeypatch, tools):
    monkeypatch.setattr(release, "describe",
                        lambda *a, **k: Install(PIP, "0.1.3", Path("/x")))
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: "0.1.3")
    calls = ran(monkeypatch, 0)
    assert release.upgrade_if_newer(lambda line: None, timeout=0.1) is None
    assert calls == []


def test_a_checkout_is_never_upgraded_underneath_a_developer(monkeypatch, tools):
    monkeypatch.setattr(release, "describe",
                        lambda *a, **k: Install(SOURCE, "0.1.3", Path("/x")))
    monkeypatch.setattr(release, "ask_index", lambda *a, **k: pytest.fail("asked anyway"))
    assert release.upgrade_if_newer(lambda line: None, timeout=0.1) is None


# --- the other half: the course folder ---------------------------------------- #

def nowhere(*args, **kwargs):
    """A machine where nothing at or above the working folder is a course folder."""
    raise CourseFolderNotFound("nothing here has a pixi.toml in it")


@pytest.fixture
def standing_in_one(tmp_path, monkeypatch):
    """A course folder, and the student standing in it."""
    folder = tmp_path / "instructing-machines"
    folder.mkdir()
    (folder / "pyproject.toml").write_text(COURSE_PYPROJECT)
    monkeypatch.setenv("IM_COURSE_FOLDER", str(folder))
    return folder


def test_the_folder_is_offered_the_same_fix_and_refreshed_when_asked(
        upgradable, standing_in_one, monkeypatch):
    """And refreshed by the `im` just installed, not by the one being replaced:
    it is run the same way the command itself is run again."""
    calls = ran(monkeypatch, 0)
    lines = []
    release.upgrade_if_newer(lines.append, timeout=0.1, ask=lambda _: True)
    assert [command[-2:] for command, _ in calls[1:]] == [
        ["update", "--no-upgrade"],             # the other half
        ["doctor", "--report"],                 # and then what was actually typed
    ]
    assert "may be out of date too" in "\n".join(lines)


def test_the_refresh_is_not_allowed_to_upgrade_as_well(upgradable, standing_in_one,
                                                       monkeypatch):
    calls = ran(monkeypatch, 0)
    release.upgrade_if_newer(lambda line: None, timeout=0.1, ask=lambda _: True)
    assert calls[1][1]["env"]["IM_NO_UPDATE_CHECK"] == "1"


def test_saying_no_leaves_the_folder_alone_and_names_the_command_for_later(
        upgradable, standing_in_one, monkeypatch):
    calls = ran(monkeypatch, 0)
    lines = []
    release.upgrade_if_newer(lines.append, timeout=0.1, ask=lambda _: False)
    assert len(calls) == 2                      # the upgrade and the rerun, no refresh
    assert "Run `im update`" in "\n".join(lines)


def test_what_was_typed_is_run_again_even_when_the_refresh_failed(
        upgradable, standing_in_one, monkeypatch):
    """The refresh was this command's idea rather than the student's, and it
    has already said for itself what went wrong."""
    calls = []

    def fake_run(command, **kwargs):
        if any("importlib.metadata" in str(part) for part in command):
            return type("Finished", (), {"returncode": 0, "stdout": "0.2.0\n"})()
        calls.append(command)
        return type("Finished", (), {"returncode": 1 if len(calls) == 2 else 0}) ()

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    monkeypatch.setattr(release.sys, "argv", ["im", "get", "iteration"])
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1, ask=lambda _: True) == 0
    assert calls[-1][-2:] == ["get", "iteration"]
    assert "did not finish" in "\n".join(lines)


def test_a_refresh_that_will_not_start_is_said_rather_than_swallowed(
        upgradable, standing_in_one, monkeypatch):
    calls = []

    def upgrade_then_refuse(command, **kwargs):
        if any("importlib.metadata" in str(part) for part in command):
            return type("Finished", (), {"returncode": 0, "stdout": "0.2.0\n"})()
        calls.append(command)
        if calls[-1][-2:] == ["update", "--no-upgrade"]:
            raise OSError("no such file")
        return type("Finished", (), {"returncode": 0})()

    monkeypatch.setattr(release.subprocess, "run", upgrade_then_refuse)
    monkeypatch.setattr(release.sys, "argv", ["im", "doctor"])
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=0.1, ask=lambda _: True) == 0
    assert "could not be started" in "\n".join(lines)
    assert calls[-1][-1:] == ["doctor"]         # and it still ran what was typed


def test_outside_a_course_folder_nobody_is_asked_and_the_line_says_why(
        upgradable, monkeypatch):
    """There is nothing to refresh, so the question would be one with no
    answer — and a student who expected their folder to be brought up to date
    should be told that it was not."""
    monkeypatch.setattr(release, "course_folder", nowhere)
    calls = ran(monkeypatch, 0)
    lines = []
    release.upgrade_if_newer(lines.append, timeout=0.1,
                             ask=lambda _: pytest.fail("asked with nowhere to do it"))
    assert len(calls) == 2                      # the upgrade and the rerun
    assert "Not in a course folder" in "\n".join(lines)


def test_an_im_inside_a_course_folder_names_one_from_anywhere(monkeypatch, tmp_path,
                                                              tools):
    """It is the folder the relaunch runs in, so it is the folder to refresh."""
    monkeypatch.setattr(release, "course_folder", nowhere)
    (tmp_path / "pixi.toml").write_text("[workspace]\n")
    install = Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path)
    assert release.folder_to_refresh(install) == tmp_path


def test_a_pixi_project_that_is_not_a_course_folder_is_not_offered_one(monkeypatch,
                                                                       tmp_path, tools):
    monkeypatch.setattr(release, "course_folder", nowhere)
    install = Install(CONDA_PROJECT, "0.1.3", Path("/x"), project=tmp_path)
    assert release.folder_to_refresh(install) is None


def test_a_command_that_offers_nothing_refreshes_nothing(upgradable, standing_in_one,
                                                         monkeypatch):
    """`im update` leaves `ask` out, because it is the question."""
    calls = ran(monkeypatch, 0)
    release.upgrade_if_newer(lambda line: None, timeout=0.1)
    assert len(calls) == 2


# --- the commands -------------------------------------------------------------- #

@pytest.fixture
def course(tmp_path: Path) -> Path:
    folder = tmp_path / "instructing-machines"
    folder.mkdir()
    (folder / "pyproject.toml").write_text(COURSE_PYPROJECT)
    return folder


def test_update_upgrades_im_before_touching_the_environment(course, monkeypatch):
    """The refresh that follows should be done by the new code, not the old."""
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    monkeypatch.setattr(release, "upgrade_if_newer", lambda *a, **k: 0)
    monkeypatch.setattr("im_course_tools.environment.update",
                        lambda *a, **k: pytest.fail("carried on with the old code"))
    result = CliRunner().invoke(main, ["update"])
    assert result.exit_code == 0


def test_update_can_be_told_to_leave_im_alone(course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("upgraded anyway"))
    monkeypatch.setattr("im_course_tools.environment.update", lambda *a, **k: 0)
    assert CliRunner().invoke(main, ["update", "--no-upgrade"]).exit_code == 0


@pytest.fixture
def quick_doctor(monkeypatch) -> dict:
    """The scan stood in for, so these tests are about the flags alone.

    Returns what the scan was handed.
    """
    seen = {}

    def scan(echo, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(cli, "diagnose", scan)
    return seen


def test_doctor_can_be_told_to_leave_im_alone(monkeypatch, quick_doctor):
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("upgraded anyway"))
    result = CliRunner().invoke(main, ["doctor", "--offline", "--no-upgrade"])
    assert result.exit_code == 0


def test_doctor_offline_never_reaches_for_a_new_version(monkeypatch, quick_doctor):
    """--offline means offline: the index is a network call like any other."""
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("asked anyway"))
    result = CliRunner().invoke(main, ["doctor", "--offline"])
    assert result.exit_code == 0


def test_doctor_in_ci_never_upgrades_and_says_so_to_the_scan(monkeypatch, quick_doctor):
    """A test run must test the version it is about, not whatever is newest."""
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("upgraded anyway"))
    result = CliRunner().invoke(main, ["doctor", "--ci"])
    assert result.exit_code == 0
    assert quick_doctor["ci"] is True and quick_doctor["fix"] is False


def test_doctor_hands_fix_to_the_scan(monkeypatch, quick_doctor):
    monkeypatch.setattr(release, "upgrade_if_newer", lambda *a, **k: None)
    CliRunner().invoke(main, ["doctor", "--fix"])
    assert quick_doctor["fix"] is True and quick_doctor["ci"] is False


def test_doctor_reports_which_im_this_is(monkeypatch):
    from im_course_tools import checks
    monkeypatch.setattr(checks.release, "describe",
                        lambda *a, **k: Install(CONDA_GLOBAL, "0.1.3", Path("/x")))
    monkeypatch.setattr(checks.release, "known_latest", lambda: None)
    finding = checks.version_check(checks.Context(system="Darwin", cwd=Path("/x")))
    assert finding.status == "ok"
    assert "im 0.1.3" in finding.title
    assert "pixi global install" in "\n".join(finding.detail)


def test_doctor_warns_when_a_newer_im_is_already_known_about(monkeypatch, tools):
    from im_course_tools import checks
    monkeypatch.setattr(checks.release, "describe",
                        lambda *a, **k: Install(PIP, "0.1.3", Path("/x")))
    monkeypatch.setattr(checks.release, "known_latest", lambda: "0.2.0")
    finding = checks.version_check(checks.Context(system="Darwin", cwd=Path("/x")))
    assert finding.status == "warn"
    assert "0.2.0 is out" in finding.title
    assert "pip install --upgrade" in "\n".join(finding.advice)


def test_every_command_upgrades_im_before_doing_its_own_work(course, monkeypatch):
    """`get` included: what the website is offering today is as much a part of
    a release as the tool that fetches it."""
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    monkeypatch.setattr(release, "upgrade_if_newer", lambda *a, **k: 0)
    monkeypatch.setattr("im_course_tools.notebooks.available",
                        lambda *a, **k: pytest.fail("carried on with the old code"))
    assert CliRunner().invoke(main, ["get", "iteration"]).exit_code == 0


def test_get_can_be_told_to_leave_im_alone(course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda *a, **k: pytest.fail("upgraded anyway"))
    monkeypatch.setattr("im_course_tools.notebooks.available", lambda *a, **k: [])
    monkeypatch.setattr("im_course_tools.projects.available", lambda *a, **k: [])
    assert CliRunner().invoke(main, ["get", "--no-upgrade"]).exit_code == 1


def asked_with(monkeypatch) -> dict:
    """What the command handed to the upgrade, without letting it run."""
    seen = {}
    monkeypatch.setattr(release, "upgrade_if_newer",
                        lambda echo, **kwargs: seen.update(kwargs) or 0)
    return seen


def test_get_and_doctor_offer_the_folder_the_same_fix(course, monkeypatch, quick_doctor):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    for argv in (["get", "iteration"], ["doctor"]):
        seen = asked_with(monkeypatch)
        CliRunner().invoke(main, argv)
        assert seen["ask"] is not None, argv


def test_update_is_never_asked_whether_to_refresh_the_folder(course, monkeypatch):
    """It is that question, already answered by whoever typed it."""
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    seen = asked_with(monkeypatch)
    CliRunner().invoke(main, ["update"])
    assert seen["ask"] is None


def test_a_terminal_with_nobody_at_it_answers_no(monkeypatch):
    """Rather than hanging, or spending minutes on an install nobody asked for."""
    def no_one_there(*args, **kwargs):
        raise click.Abort()

    monkeypatch.setattr(cli.click, "confirm", no_one_there)
    assert cli._confirm("Refresh it now?") is False


def test_the_question_defaults_to_yes(monkeypatch):
    """The only thing ever asked about here is worth doing."""
    seen = {}
    monkeypatch.setattr(cli.click, "confirm",
                        lambda question, **kwargs: seen.update(kwargs) or True)
    assert cli._confirm("Refresh it now?") is True
    assert seen["default"] is True


# --- the uv course environment upgrading itself ------------------------------- #

@pytest.fixture
def course_site(tmp_path, monkeypatch) -> Path:
    """The course website, publishing a lock that has moved this package to 0.2.1."""
    site = tmp_path / "site"
    (site / "uv").mkdir(parents=True)
    (site / "uv" / "uv.lock").write_text(lock_naming("0.2.1"))
    (site / "uv" / "pyproject.toml").write_text(COURSE_PYPROJECT)
    monkeypatch.setenv("IM_COURSE_URL", site.as_uri())
    return site


def test_the_version_in_a_lock_is_read_off_its_package_entry():
    assert release.locked_version(lock_naming("0.2.7")) == "0.2.7"
    assert release.locked_version(lock_naming("0.2.7").replace("\n", "\r\n")) == "0.2.7"
    assert release.locked_version("version = 1\n") is None


def test_a_course_install_asks_the_courses_lock_rather_than_pypi(course_site):
    assert release.ask_index(Install(UV_PROJECT, "0.2.0", Path("/x"))) == "0.2.1"


def test_a_lock_that_has_not_moved_is_no_upgrade_at_all(course_site, monkeypatch,
                                                         tmp_path):
    """PyPI may have 0.2.2; until the course moves its lock there, nothing to do,
    and nothing said: no upgrade that runs, changes nothing and runs again."""
    (course_site / "uv" / "uv.lock").write_text(lock_naming("0.2.0"))
    install = Install(UV_PROJECT, "0.2.0", tmp_path, project=tmp_path)
    monkeypatch.setattr(release, "describe", lambda *a, **k: install)
    calls = ran(monkeypatch, 0)
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=1) is None
    assert calls == [] and lines == []


def test_a_course_install_upgrades_by_syncing_to_the_courses_new_lock(
        course_site, monkeypatch, tmp_path):
    folder, prefix = uv_course(tmp_path)
    (folder / "uv.lock").write_text(lock_naming("0.2.0"))
    install = Install(UV_PROJECT, "0.2.0", prefix, project=folder)
    monkeypatch.setattr(release, "describe", lambda *a, **k: install)
    monkeypatch.setattr(uvenv, "find_uv", lambda *a, **k: Path("/bin/uv"))
    monkeypatch.setattr(uvenv, "uv_version", lambda *a, **k: (0, 13, 0))
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    calls = ran(monkeypatch, 0, becomes="0.2.1")

    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=1) == 0
    assert (folder / "uv.lock").read_text() == lock_naming("0.2.1")
    assert (folder / "uv.lock.backup").read_text() == lock_naming("0.2.0")
    assert calls[0][0] == ["/bin/uv", "sync", "--inexact", "--directory", str(folder)]
    assert calls[1][0][:4] == ["/bin/uv", "run", "--quiet", "--no-sync"]
    assert calls[1][0][-2:] == ["doctor", "--report"]


def test_a_course_upgrade_that_changed_nothing_says_so_and_stops(
        course_site, monkeypatch, tmp_path):
    folder, prefix = uv_course(tmp_path)
    install = Install(UV_PROJECT, "0.2.0", prefix, project=folder)
    monkeypatch.setattr(release, "describe", lambda *a, **k: install)
    monkeypatch.setattr(uvenv, "find_uv", lambda *a, **k: Path("/bin/uv"))
    monkeypatch.setattr(uvenv, "uv_version", lambda *a, **k: (0, 13, 0))
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    calls = ran(monkeypatch, 0, becomes="0.2.0")
    lines = []
    assert release.upgrade_if_newer(lines.append, timeout=1) == 1
    assert "still 0.2.0" in "\n".join(lines)
    assert len(calls) == 1                      # the sync, and no rerun


def test_a_course_upgrade_offline_changes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("IM_COURSE_URL", (tmp_path / "nowhere").as_uri())
    folder, prefix = uv_course(tmp_path)
    install = Install(UV_PROJECT, "0.2.0", prefix, project=folder)
    calls = ran(monkeypatch, 0)
    lines = []
    assert release.upgrade(install, lines.append) == 1
    assert calls == []
    assert not (folder / "uv.lock").exists()
