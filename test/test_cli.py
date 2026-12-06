"""Tests for the `im` command.

Each test runs against a fake course website on disk, reached through a file://
URL, and a fake course folder marked by a pyproject.toml naming the course.
Both are pointed at with the same environment variables a person would use to
try the tool against a local preview, so nothing here touches the real site.
Nor does anything here run the real uv or the real `code`, or read the real VS
Code settings: uv is stood in for, and VS Code's data folder is a temporary one.
"""

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from im_course_tools import editor, environment, uvenv
from im_course_tools.cli import main

CHAPTERS = ["iteration", "lists"]
PROJECTS = ["alignmentproject", "translationproject"]


def notebook_bytes(title: str) -> str:
    return json.dumps({
        "cells": [{"cell_type": "markdown", "metadata": {}, "source": [f"# {title}"]}],
        "metadata": {}, "nbformat": 4, "nbformat_minor": 5,
    })


PYPROJECT = '[project]\nname = "instructing-machines"\nversion = "0.1.0"\n'
LOCK = 'version = 1\nrevision = 3\n'

# The course folder as the website publishes it: the files `im update` keeps
# current, and two more that it must never touch.
TEMPLATE = {
    "pyproject.toml": PYPROJECT,
    "uv.lock": LOCK,
    ".gitignore": ".venv/\n__pycache__/\n",
    ".vscode/settings.json": ('{\n    // the course settings\n'
                              '    "jupyter.notebookFileRoot": "${workspaceFolder}"\n}\n'),
    ".vscode/extensions.json": '{\n    "recommendations": []\n}\n',
    ".im-conflicts.json": '{"extensions": []}\n',
    ".pin_shell_path.py": "# tell the terminal where uv is\n",
    ".pin_shell_path.sh": "# the same, in shell\n",
    "diagnose.sh": "# write a report\n",
    "diagnose.ps1": "# write a report\n",
    "widget-check.ipynb": notebook_bytes("widget check"),
    "week1/notebooks.ipynb": notebook_bytes("week one"),
    "data/data_table.csv": "a,b\n1,2\n",
}
ROOT = "instructing-machines"


def zip_bytes(entries: dict[str, str], root: str = ROOT) -> bytes:
    """One published course folder, laid out the way the book's build lays it out."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in entries.items():
            archive.writestr(f"{root}/{name}", text)
    return buffer.getvalue()


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """A published course website: notebooks, project zips and the course folder."""
    site = tmp_path / "site"
    (site / "notebooks").mkdir(parents=True)
    for name in CHAPTERS:
        (site / "notebooks" / f"{name}.ipynb").write_text(notebook_bytes(name))
    (site / "notebooks" / "index.txt").write_text("\n".join(CHAPTERS) + "\n")

    projects = site / "uv" / "projects"
    projects.mkdir(parents=True)
    for name in PROJECTS:
        with zipfile.ZipFile(projects / f"{name}.zip", "w") as zf:
            zf.writestr(f"{name}/{name}.py", "# write your code here\n")
            zf.writestr(f"{name}/test_{name}.py", "# the tests\n")
    (projects / "index.txt").write_text("\n".join(PROJECTS) + "\n")

    # Published loose as well as inside the zip, exactly as the site does it.
    (site / "uv" / "pyproject.toml").write_text(TEMPLATE["pyproject.toml"])
    (site / "uv" / "uv.lock").write_text(TEMPLATE["uv.lock"])
    (site / "uv" / f"{ROOT}.zip").write_bytes(zip_bytes(TEMPLATE))
    return site


def publish(site: Path, entries: dict[str, str], root: str = ROOT) -> None:
    """Put a different course folder on the website."""
    (site / "uv" / f"{ROOT}.zip").write_bytes(zip_bytes(entries, root))


@pytest.fixture(autouse=True)
def no_real_vscode(tmp_path, monkeypatch):
    """VS Code's data folder is a temporary one, and there is no `code` at all.

    `im update` reads the student's user settings and profiles and may edit
    them; in a test, those must be nobody's.
    """
    data = tmp_path / "vscode-data"
    monkeypatch.setattr(editor, "user_data_dir", lambda *a, **k: data)
    monkeypatch.setattr(editor, "code_command", lambda: None)
    return data


@pytest.fixture
def course(tmp_path: Path) -> Path:
    """A student's course folder, recognised by its pyproject.toml."""
    folder = tmp_path / "instructing-machines"
    folder.mkdir()
    (folder / "pyproject.toml").write_text(PYPROJECT)
    (folder / "uv.lock").write_text(LOCK)
    return folder


@pytest.fixture
def run(site, course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_URL", site.as_uri())
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))

    def invoke(*args):
        return CliRunner().invoke(main, list(args))
    return invoke


# --- listing --------------------------------------------------------------- #

def test_get_with_no_name_lists_both(run):
    result = run("get")
    assert result.exit_code == 0
    for name in CHAPTERS + PROJECTS:
        assert name in result.output


def test_a_site_without_projects_still_offers_chapters(run, site):
    (site / "uv" / "projects" / "index.txt").unlink()
    result = run("get")
    assert result.exit_code == 0
    assert "iteration" in result.output
    assert "alignmentproject" not in result.output


# --- chapters -------------------------------------------------------------- #

def test_get_saves_a_chapter(run, course):
    result = run("get", "iteration")
    assert result.exit_code == 0
    assert (course / "iteration.ipynb").exists()


def test_asking_twice_never_overwrites_a_notebook(run, course):
    run("get", "iteration")
    (course / "iteration.ipynb").write_text("my own edits")
    result = run("get", "iteration")
    assert result.exit_code == 0
    assert (course / "iteration.ipynb").read_text() == "my own edits"
    assert (course / "iteration-2.ipynb").exists()


def test_a_chapter_name_folds(run, course):
    assert run("get", "Iteration.ipynb").exit_code == 0
    assert (course / "iteration.ipynb").exists()


# --- projects -------------------------------------------------------------- #

def test_get_unpacks_a_project(run, course):
    result = run("get", "alignmentproject")
    assert result.exit_code == 0
    assert (course / "projects" / "alignmentproject" / "alignmentproject.py").exists()


@pytest.mark.parametrize("asked", ["alignment", "alignment-project", "alignment_project"])
def test_a_project_name_folds(run, course, asked):
    assert run("get", asked).exit_code == 0
    assert (course / "projects" / "alignmentproject").is_dir()


def test_asking_twice_never_overwrites_a_project(run, course):
    run("get", "alignmentproject")
    written = course / "projects" / "alignmentproject" / "alignmentproject.py"
    written.write_text("a week of my own work")
    result = run("get", "alignment")
    assert result.exit_code == 1
    assert written.read_text() == "a week of my own work"
    assert "left it alone" in result.output


def test_a_zip_cannot_write_outside_the_projects_folder(run, course, site):
    with zipfile.ZipFile(site / "uv" / "projects" / "alignmentproject.zip", "w") as zf:
        zf.writestr("../../escaped.py", "should never be written\n")
    result = run("get", "alignmentproject")
    assert result.exit_code == 1
    assert not (course.parent / "escaped.py").exists()
    assert not (course / "escaped.py").exists()


# --- not found, and nowhere to put it -------------------------------------- #

def test_a_near_miss_is_suggested(run):
    result = run("get", "iterashun")
    assert result.exit_code == 1
    assert "iteration" in result.output


def test_an_unknown_name_points_at_the_list(run):
    result = run("get", "bananas")
    assert result.exit_code == 1
    assert "im get" in result.output


def test_outside_a_course_folder_it_says_so(run, monkeypatch, tmp_path):
    monkeypatch.delenv("IM_COURSE_FOLDER")
    monkeypatch.chdir(tmp_path)
    result = run("get", "iteration")
    assert result.exit_code != 0
    assert "course folder" in result.output


def test_a_pyproject_for_something_else_is_not_a_course_folder(run, monkeypatch,
                                                                tmp_path):
    """A pyproject.toml is far too common to mark the course folder on its own."""
    other = tmp_path / "my-own-project"
    other.mkdir()
    (other / "pyproject.toml").write_text('[project]\nname = "my-own-project"\n')
    monkeypatch.delenv("IM_COURSE_FOLDER")
    monkeypatch.chdir(other)
    result = run("get", "iteration")
    assert result.exit_code != 0
    assert "course folder" in result.output
    assert not (other / "iteration.ipynb").exists()


def test_a_pixi_folder_is_not_a_uv_course_folder(run, monkeypatch, tmp_path):
    old = tmp_path / "instructing-machines-old-1"
    old.mkdir()
    (old / "pixi.toml").write_text("[workspace]\nname = 'instructing-machines'\n")
    monkeypatch.delenv("IM_COURSE_FOLDER")
    monkeypatch.chdir(old)
    assert run("get", "iteration").exit_code != 0


def test_the_course_folder_is_found_from_a_subfolder(run, course, monkeypatch):
    deep = course / "week2" / "scratch"
    deep.mkdir(parents=True)
    monkeypatch.delenv("IM_COURSE_FOLDER")
    monkeypatch.chdir(deep)
    assert run("get", "lists").exit_code == 0
    assert (course / "lists.ipynb").exists()
    assert not (deep / "lists.ipynb").exists()


# --- the environment ------------------------------------------------------- #

def test_there_is_no_check_command(run):
    """Checking is `im doctor`, from the .venv or from uvx, and diagnose.sh/.ps1.

    A fourth command for "is my environment working?" would arrive inside the
    environment it was asked about.
    """
    result = run("check")
    assert result.exit_code != 0
    assert "check" not in run("--help").output.split("Commands:")[1]


def test_the_help_names_retire_pixi(run):
    assert "retire-pixi" in run("--help").output


REAL_RUN = subprocess.run


class FakeUv:
    """A uv that records what it was asked to do instead of doing it.

    subprocess.run is one function for the whole process, so anything else run
    through it (the stand-in `code` some tests use) is passed through.
    """

    def __init__(self, path: Path, code: int = 0):
        self.path = path
        self.calls: list[list[str]] = []
        self.code = code

    def run(self, command, **kwargs) -> subprocess.CompletedProcess:
        if str(command[0]) != str(self.path):
            return REAL_RUN(command, **kwargs)
        self.calls.append([str(part) for part in command[1:]])
        return subprocess.CompletedProcess(command, self.code)


@pytest.fixture
def uv(monkeypatch, tmp_path) -> FakeUv:
    found = tmp_path / "bin" / "uv"
    fake = FakeUv(found)
    monkeypatch.setattr(environment.uvenv, "find_uv", lambda *a, **k: found)
    monkeypatch.setattr(environment.uvenv, "uv_version", lambda *a, **k: (0, 13, 0))
    monkeypatch.setattr(environment.subprocess, "run", fake.run)
    monkeypatch.setattr(environment.sys, "platform", "darwin")
    return fake


@pytest.fixture
def no_uv(monkeypatch):
    """`im update` up to the point where it would hand over to uv, with no uv."""
    monkeypatch.setattr(environment.uvenv, "find_uv", lambda *a, **k: None)
    return monkeypatch


def stub_code(tmp_path: Path, listed: str) -> tuple[Path, Path]:
    calls = tmp_path / "code-calls.log"
    stub = tmp_path / "code"
    stub.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{calls}"\n'
        f'if [ "$1" = "--list-extensions" ]; then echo {listed}; fi\n'
    )
    stub.chmod(0o755)
    return stub, calls


def test_update_syncs_the_environment_inexactly(run, course, uv):
    """So that a package installed from one of VS Code's prompts is not pruned."""
    result = run("update")
    assert result.exit_code == 0
    assert uv.calls == [["sync", "--inexact", "--directory", str(course)]]
    assert "Done." in result.output


def test_update_says_which_half_failed_when_the_sync_does(run, course, uv):
    uv.code = 2
    result = run("update")
    assert result.exit_code == 2
    assert "`uv sync` did not finish cleanly" in result.output


def test_update_gives_up_only_when_uv_is_nowhere(run, course, no_uv):
    result = run("update")
    assert result.exit_code == 1
    assert "where its installer puts it" in result.output


def test_update_refuses_a_uv_too_old_for_the_course_folder(run, course, uv, monkeypatch):
    monkeypatch.setattr(environment.uvenv, "uv_version", lambda *a, **k: (0, 9, 2))
    result = run("update")
    assert result.exit_code == 1
    assert "self update" in result.output
    assert uv.calls == []


def test_update_removes_a_conflicting_vs_code_extension(run, course, site, uv,
                                                       monkeypatch, tmp_path):
    """The whole point of the published list, end to end.

    The conflict is named in the archive `im update` downloads rather than in
    the copy already in the folder, which is what lets one added this morning be
    acted on this morning.
    """
    stub, calls = stub_code(tmp_path, editor.PIXI_EXTENSION)
    monkeypatch.setattr(editor, "code_command", lambda: stub)
    publish(site, {**TEMPLATE, ".im-conflicts.json": json.dumps({"extensions": [
        {"id": editor.PIXI_EXTENSION, "why": "It belonged to the pixi course."},
    ]})})

    result = run("update")

    assert f"--uninstall-extension {editor.PIXI_EXTENSION}" in calls.read_text()
    assert f"Removed the VS Code extension {editor.PIXI_EXTENSION}." in result.output
    assert "It belonged to the pixi course." in result.output
    # And the list itself is now in the folder, so `im doctor` can read it offline.
    assert (course / ".im-conflicts.json").is_file()


def test_update_leaves_extensions_alone_when_none_conflict(run, course, uv,
                                                           monkeypatch, tmp_path):
    stub, calls = stub_code(tmp_path, "ms-python.python")
    monkeypatch.setattr(editor, "code_command", lambda: stub)
    result = run("update")
    # Nothing named means VS Code is not consulted at all, not even to list.
    assert not calls.exists()
    assert "Removed the VS Code extension" not in result.output


def test_update_takes_the_pixi_extensions_user_setting_away(run, course, uv,
                                                            no_real_vscode):
    user = no_real_vscode / "User"
    user.mkdir(parents=True)
    (user / "settings.json").write_text(
        '{\n    "editor.fontSize": 14,\n    "python.useEnvironmentsExtension": false\n}\n')
    result = run("update")
    assert "useEnvironmentsExtension" not in (user / "settings.json").read_text()
    assert '"editor.fontSize": 14' in (user / "settings.json").read_text()
    assert "Reload Window" in result.output


def test_update_replaces_an_old_file_and_keeps_what_was_there(run, course, uv):
    (course / "pyproject.toml").write_text('[project]\nname = "instructing-machines"\n'
                                           'version = "0.0.1"\n')
    result = run("update")
    assert "0.0.1" in (course / "pyproject.toml.backup").read_text()
    assert (course / "pyproject.toml").read_text() == TEMPLATE["pyproject.toml"]
    assert ("Updated pyproject.toml, keeping your old one as pyproject.toml.backup"
            in result.output)
    assert result.exit_code == 0


def test_update_brings_the_configs_and_the_scripts_too(run, course, uv):
    """The whole point: a fix to any of these used to reach nobody."""
    run("update")
    for name in (".gitignore", ".pin_shell_path.py", ".pin_shell_path.sh",
                 "diagnose.sh", "diagnose.ps1", ".vscode/settings.json",
                 ".vscode/extensions.json", "widget-check.ipynb"):
        assert course.joinpath(*name.split("/")).read_text() == TEMPLATE[name], name


def test_the_pixi_scripts_are_no_longer_managed():
    for name in ("pixi.toml", "pixi.lock", ".check_env.py", ".check_vscode.py",
                 ".pin_pixi_path.py"):
        assert name not in environment.FILES
    assert environment.ESSENTIAL == ("pyproject.toml", "uv.lock")


def test_update_leaves_a_file_that_is_already_current_completely_alone(run, course, uv):
    (course / ".gitignore").write_text(TEMPLATE[".gitignore"])
    result = run("update")
    assert not (course / ".gitignore.backup").exists()
    assert ".gitignore" not in result.output.split("Installing")[0]


def write_everything(course: Path) -> None:
    for name, text in TEMPLATE.items():
        if name in ("week1/notebooks.ipynb", "data/data_table.csv"):
            continue
        target = course.joinpath(*name.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def test_update_says_so_when_there_was_nothing_to_do(run, course, uv):
    write_everything(course)
    result = run("update")
    # Counted from FILES rather than written down, so that adding a file to the
    # course folder does not leave this test asserting last term's number.
    assert (f"All {len(environment.FILES)} of your course folder's files were "
            "already up to date.") in result.output
    assert not list(course.rglob("*.backup"))


def test_update_counts_the_ones_it_did_not_have_to_touch(run, course, uv):
    write_everything(course)
    (course / ".gitignore").write_text("something else\n")
    assert "The other 10 files were already up to date." in run("update").output


def test_update_does_not_touch_a_notebook_or_the_data(run, course, uv):
    """Both are in the same download, and both are places a student works."""
    (course / "week1").mkdir()
    (course / "week1" / "notebooks.ipynb").write_text("my own work")
    (course / "data").mkdir()
    (course / "data" / "data_table.csv").write_text("mine\n")
    run("update")
    assert (course / "week1" / "notebooks.ipynb").read_text() == "my own work"
    assert (course / "data" / "data_table.csv").read_text() == "mine\n"
    assert not list((course / "data").rglob("*.backup"))


def test_update_adds_a_data_file_the_student_does_not_have(run, course, site,
                                                          no_uv):
    """A data file published after the folder was downloaded still arrives."""
    published = dict(TEMPLATE)
    published["data/new_this_week.fasta"] = ">seq\nATGTAG\n"
    published["data/sub/nested.csv"] = "x\n1\n"
    (site / "uv" / f"{ROOT}.zip").write_bytes(zip_bytes(published))
    (course / "data").mkdir()
    (course / "data" / "data_table.csv").write_text("mine\n")

    result = run("update")

    assert (course / "data" / "new_this_week.fasta").read_text() == ">seq\nATGTAG\n"
    assert (course / "data" / "sub" / "nested.csv").read_text() == "x\n1\n"
    assert "Added data/new_this_week.fasta, a new data file" in result.output
    # The one already there is the student's, and is neither replaced nor backed up.
    assert (course / "data" / "data_table.csv").read_text() == "mine\n"
    assert not list((course / "data").rglob("*.backup"))
    assert "data_table.csv" not in result.output


def test_update_creates_the_data_folder_when_it_is_missing(run, course,
                                                          no_uv):
    run("update")
    assert (course / "data" / "data_table.csv").read_text() == TEMPLATE["data/data_table.csv"]


def test_update_never_adds_data_over_something_in_the_way(run, course, site,
                                                         no_uv):
    """A folder, or a file where a folder should be, is the student's, not ours."""
    published = dict(TEMPLATE)
    published["data/blocked/inner.csv"] = "x\n"
    (site / "uv" / f"{ROOT}.zip").write_bytes(zip_bytes(published))
    (course / "data").mkdir()
    (course / "data" / "data_table.csv").mkdir()        # a folder of that name
    (course / "data" / "blocked").write_text("a file\n")  # a file where a folder goes

    result = run("update")

    assert (course / "data" / "data_table.csv").is_dir()
    assert (course / "data" / "blocked").read_text() == "a file\n"
    assert "Added data/" not in result.output
    assert "Installing" in result.output                 # and it carried on


@pytest.mark.parametrize("name", ["data/../escaped.txt", "data/./x.csv",
                                  "data//x.csv", "data/..\\escaped.txt",
                                  "data/c:x.csv", "data", "elsewhere/x.csv"])
def test_a_data_name_outside_the_data_folder_is_refused(name):
    assert not environment.safe_data_name(name)


def test_update_writes_nothing_outside_the_data_folder(run, course, site, tmp_path,
                                                       no_uv):
    published = dict(TEMPLATE)
    published["data/../../escaped.txt"] = "should not be here\n"
    published["notes/elsewhere.txt"] = "nor here\n"
    (site / "uv" / f"{ROOT}.zip").write_bytes(zip_bytes(published))

    run("update")

    assert not (tmp_path / "escaped.txt").exists()
    assert not (course / "escaped.txt").exists()
    assert not (course / "notes").exists()


def test_a_data_name_inside_the_data_folder_is_accepted():
    assert environment.safe_data_name("data/x.csv")
    assert environment.safe_data_name("data/sub/x.csv")


def test_a_widget_check_that_has_been_run_is_not_out_of_date(run, course, uv):
    """Its outputs and VS Code's kernel metadata are not the website's business."""
    write_everything(course)
    notebook = json.loads(TEMPLATE["widget-check.ipynb"])
    notebook["cells"][0]["outputs"] = [{"output_type": "stream", "text": ["hi"]}]
    notebook["cells"][0]["execution_count"] = 3
    notebook["cells"][0]["metadata"] = {"collapsed": True}
    notebook["metadata"] = {"kernelspec": {"name": "python3"}}
    (course / "widget-check.ipynb").write_text(json.dumps(notebook, indent=1))
    result = run("update")
    assert not (course / "widget-check.ipynb.backup").exists()
    assert "widget-check" not in result.output.split("Installing")[0]


def test_a_widget_check_whose_cells_changed_is_replaced(run, course, uv, site):
    write_everything(course)
    publish(site, {**TEMPLATE, "widget-check.ipynb": notebook_bytes("a better check")})
    run("update")
    assert "a better check" in (course / "widget-check.ipynb").read_text()
    assert (course / "widget-check.ipynb.backup").exists()


def test_update_ignores_line_endings_a_windows_editor_rewrote(run, course, uv):
    (course / ".gitignore").write_bytes(
        TEMPLATE[".gitignore"].replace("\n", "\r\n").encode())
    run("update")
    assert not (course / ".gitignore.backup").exists()


def test_update_still_works_when_the_course_folder_drops_a_file(run, course, site, uv):
    publish(site, {k: v for k, v in TEMPLATE.items() if k != ".gitignore"})
    result = run("update")
    assert not (course / ".gitignore").exists()
    assert (course / "diagnose.sh").exists()
    assert result.exit_code == 0


def test_update_refuses_a_page_that_is_not_the_course_folder(run, course, site, uv):
    (site / "uv" / f"{ROOT}.zip").write_bytes(b"<!DOCTYPE html><title>404</title>")
    before = (course / "pyproject.toml").read_text()
    result = run("update")
    assert result.exit_code == 1
    assert (course / "pyproject.toml").read_text() == before
    assert not list(course.rglob("*.backup"))
    assert uv.calls == []


def test_update_refuses_a_download_with_no_environment_in_it(run, course, site, uv):
    publish(site, {k: v for k, v in TEMPLATE.items() if k != "uv.lock"})
    result = run("update")
    assert result.exit_code == 1
    assert "no uv.lock" in result.output
    assert not (course / "diagnose.sh").exists()        # nothing written at all


def test_update_refuses_a_manifest_that_is_not_a_manifest(run, course, site, uv):
    publish(site, {**TEMPLATE, "pyproject.toml": "<!DOCTYPE html><title>404</title>"})
    before = (course / "pyproject.toml").read_text()
    result = run("update")
    assert result.exit_code == 1
    assert (course / "pyproject.toml").read_text() == before
    assert not (course / "diagnose.sh").exists()


def test_update_takes_the_folder_whatever_it_unpacks_into(run, course, site, uv):
    """The name of the folder in the zip is the website's business, not ours."""
    publish(site, TEMPLATE, root="im-2027")
    run("update")
    assert (course / "diagnose.sh").exists()


def test_update_fetches_from_the_uv_part_of_the_site(run, course, uv):
    assert "/uv/instructing-machines.zip" in run("update").output


# --- the settings, merged ----------------------------------------------------- #

def settings_of(course: Path) -> Path:
    return course / ".vscode" / "settings.json"


def test_update_keeps_the_students_own_settings_and_comments(run, course, uv):
    """Merged, not replaced: their keys and their comments survive."""
    target = settings_of(course)
    target.parent.mkdir(parents=True)
    target.write_text('{\n    // my own note\n    "editor.fontSize": 16\n}\n')
    result = run("update")
    text = target.read_text()
    assert "// my own note" in text
    assert '"editor.fontSize": 16' in text
    assert '"jupyter.notebookFileRoot": "${workspaceFolder}"' in text
    assert "keeping your own settings" in result.output
    # A dated backup, not the single .backup the old replace overwrote each time.
    backups = list(target.parent.glob("settings.json.*.backup"))
    assert len(backups) == 1
    assert backups[0].read_text() == '{\n    // my own note\n    "editor.fontSize": 16\n}\n'


def test_a_merged_settings_file_is_current_on_the_next_run(run, course, uv):
    target = settings_of(course)
    target.parent.mkdir(parents=True)
    target.write_text('{\n    "editor.fontSize": 16\n}\n')
    run("update")
    after = target.read_text()
    result = run("update")
    assert target.read_text() == after
    assert len(list(target.parent.glob("settings.json.*.backup"))) == 1
    assert "settings.json" not in result.output.split("Installing")[0]


def test_the_published_value_wins_for_a_published_key(run, course, uv):
    target = settings_of(course)
    target.parent.mkdir(parents=True)
    target.write_text('{\n    // mine\n    "jupyter.notebookFileRoot": "/elsewhere",\n'
                      '    "editor.fontSize": 16\n}\n')
    run("update")
    text = target.read_text()
    assert '"jupyter.notebookFileRoot": "${workspaceFolder}"' in text
    assert "// mine" in text and '"editor.fontSize": 16' in text


def test_settings_that_cannot_be_read_are_replaced_and_kept(run, course, uv):
    target = settings_of(course)
    target.parent.mkdir(parents=True)
    target.write_text('{ "half a file": ')
    result = run("update")
    assert target.read_text() == TEMPLATE[".vscode/settings.json"]
    assert "could not be read as settings" in result.output
    (backup,) = target.parent.glob("settings.json.*.backup")
    assert backup.read_text() == '{ "half a file": '
