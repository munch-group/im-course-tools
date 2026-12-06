"""The `im` command: the one terminal tool the course asks students to learn.

    im doctor                why is my setup not working?
    im get iteration         a chapter notebook
    im get alignmentproject  a whole project
    im get                   everything on offer
    im update                refresh the course folder from the website
    im retire-pixi           clear away last year's pixi course folder

There is no separate "is my environment working?" command, because the answer
comes in three layers and none of them is a fourth `im` command. `im doctor`,
run from the course .venv in VS Code's terminal, is the first resort: it is
already installed and needs no network to start. When the environment is what
is broken, the same doctor runs from outside it, with `uvx --system-certs
--managed-python --from im-course-tools@latest im doctor`. And when uv itself
cannot get that far, diagnose.sh / diagnose.ps1 in the course folder need no
Python at all: they arrive in the zip before uv does, which makes them the one
diagnostic certain to exist.

Every command that writes something writes it into the course folder, found by
walking up from wherever the student happens to be, and none of them ever
overwrite work: a notebook that already exists is left alone and the fresh copy
lands beside it, and a project that already exists stops the command.

Every one of them also gets onto the current `im` before doing anything else,
and then runs again on it, so that whatever was typed is answered by the code
as it is today rather than by code a release has already fixed. That is not
extra work for the student: they type one command and get one command's worth
of output, and what the upgrade wants from them is the one thing it cannot work
out for itself — whether they have the minutes their course folder needs.
"""

from __future__ import annotations

import urllib.error
from pathlib import Path

import click

from . import environment, notebooks, projects, release, retire
from .course import CourseFolderNotFound, course_folder
from .doctor import diagnose

try:                                            # installed metadata, not a constant
    from importlib.metadata import version as _version
    __version__ = _version("im-course-tools")
except Exception:                               # pragma: no cover - source checkout
    __version__ = "0.0.0"


def _offline(error) -> int:
    click.echo(f"Could not reach the course website: {error}")
    click.echo("Check that you are online. Nothing has been changed.")
    return 1


def _confirm(question: str) -> bool:
    """Ask a yes-or-no question, and take silence for no.

    Defaulting to yes, because the only question ever asked here is asked about
    something worth doing. A terminal with nobody at it — a script, a pipe,
    anything that closed stdin — answers no rather than hanging: minutes of
    refreshing that nobody asked for are worse than minutes not spent.
    """
    try:
        return click.confirm(question, default=True)
    except (click.Abort, EOFError, OSError):
        return False


def _upgrade_first(ask=_confirm) -> None:
    """Get onto the current `im` before doing anything, or stop trying.

    Anything other than None means this process has nothing left to do: either
    the upgrade failed, or it worked and the command has already been run again
    on the new code by a process of its own. Carrying on here would mean
    carrying on in the code that has just been replaced.
    """
    stop = release.upgrade_if_newer(click.echo, ask=ask)
    if stop is not None:
        raise SystemExit(stop)


def _folder():
    """The course folder, or a friendly exit explaining that there isn't one."""
    try:
        return course_folder()
    except CourseFolderNotFound as error:
        raise click.ClickException(str(error))


def _catalog(offering) -> tuple[list, Exception | None]:
    """One of the two lists, asked for and forgiven separately.

    A website published before the projects existed has no project list, and
    that should cost a student the projects rather than the whole command.
    """
    try:
        return offering(), None
    except urllib.error.URLError as error:
        return [], error


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version", prog_name="im")
def main() -> None:
    """Tools for the Instructing Machines course."""
    # Asked in the background and said at the end, so that no command waits on
    # it. A fix only reaches a student who knows there is one.
    release.announce_later(click.echo)


@main.command()
@click.option("--report", is_flag=True,
              help="Also write a file to send to your instructor.")
@click.option("--offline", is_flag=True,
              help="Skip the checks that need the internet.")
@click.option("--no-upgrade", is_flag=True,
              help="Do not upgrade `im` itself first.")
@click.option("-v", "--verbose", is_flag=True,
              help="Also show the things that were looked at and were fine.")
@click.option("--ci", is_flag=True,
              help="For a test machine: skip the VS Code checks, never upgrade.")
@click.option("--fix", is_flag=True,
              help="Put back the folder's choice of Python if it has been changed.")
def doctor(report: bool, offline: bool, no_upgrade: bool, verbose: bool,
           ci: bool, fix: bool) -> None:
    """Work out why the course setup is not working.

    Unlike the other commands this one runs anywhere, because not being in the
    course folder is one of the things it is there to notice.

    What it will change is `im` itself, and the course folder if the student
    says yes to it: a stale `im` is the one fault that would otherwise be
    diagnosed by the very code that has the bug, and a stale course folder is
    among the commonest faults it finds. Both are put right before the scan
    rather than reported by it. Everything else it only reads, unless told
    `--fix`, which restores the folder's `python-envs.pythonProjects` entry.

    `--ci` is for the workflow that builds the course folder on a fresh runner.
    There is no VS Code there to check, and an upgrade in the middle of a test
    would test some other version than the one the run is about.
    """
    if not offline and not no_upgrade and not ci:
        _upgrade_first()
    raise SystemExit(diagnose(click.echo, offline=offline, report=report,
                              version=__version__, verbose=verbose,
                              ci=ci, fix=fix))


@main.command()
@click.argument("name", required=False)
@click.option("--no-upgrade", is_flag=True,
              help="Do not upgrade `im` itself first.")
def get(name: str | None, no_upgrade: bool) -> None:
    """Download a chapter notebook, or a whole project, by NAME.

    Upgrades `im` first when there is a newer one, before a word of the
    catalogue is fetched, so that what arrives is read by the code that was
    released alongside it. A chapter published this morning can want a package
    that only this morning's uv.lock knows about, which is why the course
    folder is offered the same fix on the way past.
    """
    if not no_upgrade:
        _upgrade_first()

    chapters, chapter_error = _catalog(notebooks.available)
    project_list, project_error = _catalog(projects.available)

    if not chapters and not project_list:
        error = chapter_error or project_error
        if error is not None:
            raise SystemExit(_offline(error))
        click.echo("The course website is not offering anything right now.")
        click.echo("Use the download buttons on the website instead.")
        raise SystemExit(1)

    if name is None:
        if chapters:
            click.echo("Ask for a chapter, like `im get iteration`:\n")
            for chapter in chapters:
                click.echo(f"    {chapter}")
        if project_list:
            click.echo("\nOr for a project, like `im get alignmentproject`:\n")
            for project in project_list:
                click.echo(f"    {project}")
        return

    chapter = notebooks.resolve(name, chapters)
    project = projects.resolve(name, project_list)

    # Nothing is called both today, but nothing stops a chapter and a project
    # from sharing a name later, and quietly picking one of them would be a bad
    # way to find out. The file extension settles it.
    if chapter and project:
        as_chapter = f"{chapter}.ipynb"
        as_project = f"{project}.zip"
        width = max(len(as_chapter), len(as_project))
        click.echo(f"There is both a chapter and a project called '{name}'.")
        click.echo("")
        click.echo(f"    im get {as_chapter:<{width}}   for the chapter")
        click.echo(f"    im get {as_project:<{width}}   for the project")
        raise SystemExit(1)

    folder = _folder()
    try:
        if chapter:
            raise SystemExit(notebooks.download(folder, chapter, click.echo))
        if project:
            raise SystemExit(projects.download(folder, project, click.echo))
    except urllib.error.URLError as error:
        click.echo(f"\nCould not download it: {error}")
        click.echo("Nothing has been changed.")
        raise SystemExit(1)

    click.echo(f"There is nothing called '{name}'.")
    near = notebooks.suggestions(name, chapters) + projects.suggestions(name, project_list)
    if near:
        click.echo("Did you mean: " + ", ".join(dict.fromkeys(near)) + "?")
    else:
        click.echo("Run `im get` on its own to see the whole list.")
    raise SystemExit(1)


@main.command()
@click.option("--no-upgrade", is_flag=True,
              help="Do not upgrade `im` itself first.")
def update(no_upgrade: bool) -> None:
    """Refresh the course folder's own files and environment.

    The environment's pyproject.toml and uv.lock, VS Code's settings and
    extensions, and the diagnose scripts all live in files the student
    downloaded once and has no reason to maintain, so a fix to any of them
    reaches them the same way: whatever is out of date is replaced with what
    the website is publishing now, their own copy kept beside it, and the
    environment is synced to the lock. VS Code's settings are merged rather
    than replaced, so the student's own are kept.
    """
    folder = _folder()

    # `im update` is the command for putting the environment right, and `im`
    # is part of the environment. Upgrading it first means the refresh that
    # follows is done by the current code rather than by the code being fixed.
    #
    # Nothing is asked here, which is what the other commands pass `_confirm`
    # for. What they ask is whether to run this command; asking it of somebody
    # who has just typed this command would be asking them to say yes twice.
    if not no_upgrade:
        _upgrade_first(ask=None)
    try:
        raise SystemExit(environment.update(folder, click.echo))
    except urllib.error.URLError as error:
        raise SystemExit(_offline(error))


@main.command("retire-pixi")
@click.argument("folders", nargs=-1, type=click.Path(file_okay=False, path_type=Path))
@click.option("--yes", "-y", is_flag=True, help="Do not ask before removing anything.")
@click.option("--shell", is_flag=True,
              help="Also remove the pixi PATH lines the course added to your shell's files.")
def retire_pixi(folders: tuple[Path, ...], yes: bool, shell: bool) -> None:
    """Clear away what the pixi version of the course left on this computer.

    For anyone who took the course before it moved to uv. Run it as:

        uvx --from im-course-tools@latest im retire-pixi

    With no FOLDER it finds old course folders itself. It removes their pixi
    environments and pixi files, never your notebooks or data. It also removes
    the pixi course's VS Code extension and the setting it left behind, and the
    course's `pixi global` copy of im. It lists all of it and asks first.

    It does not look for a newer `im` first: it is meant to be run by uvx with
    @latest, which already is the newest, and from an old course folder's own
    `im` an upgrade would be the pixi one this command is clearing away.
    """
    raise SystemExit(retire.retire(list(folders), click.echo, ask=_confirm_no,
                                   yes=yes, shell=shell))


def _confirm_no(question: str) -> bool:
    """`_confirm`, defaulting to no: for questions about deleting things."""
    try:
        return click.confirm(question, default=False)
    except (click.Abort, EOFError, OSError):
        return False


if __name__ == "__main__":                      # pragma: no cover
    main()
