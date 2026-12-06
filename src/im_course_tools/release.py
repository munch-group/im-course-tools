"""Whether the `im` being run is still the current one, and how to get the new one.

The whole reason these commands live in a package rather than as loose files in
the course folder is that a fix can then reach a hundred students through a
release. That only works if the release actually arrives, and a student has no
reason to think of upgrading a tool that has never once asked them to. So `im`
asks on their behalf, at most once a day, in the background, and says a single
line when there is something newer.

What that line says depends on how `im` got here. The package inside a uv
course folder's .venv, a throwaway copy run by `uvx`, the conda package inside
a pixi-era course environment, a `pixi global install` and a `pip install` are
five different things to upgrade, and telling a student the wrong one costs
them an afternoon. So the question of how this copy was installed is answered first,
from the machine rather than from a guess, and the answer decides both which
index is asked and which command is offered.

Nothing here ever upgrades on its own. `im` cannot replace the files it is
running out of while it is running out of them — on Windows it plainly cannot —
so the upgrade is something a command asks for, and what follows it is always a
process of its own running the command again.

A newer `im` is rarely on its own. The course folder's own files — the
pyproject.toml, the lock file, VS Code's settings — are published from the same
build, so a student running any command in the days after a
release is usually a student whose folder is out of date as well. Upgrading the
package and stopping there hands them half of the fix, so the upgrade is
followed by the offer of the other half. That half is asked about and the
upgrade is not, for the reason given at `refresh_folder`.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import uvenv
from .course import CourseFolderNotFound, course_folder, env_path, fetch_bytes

PACKAGE = "im-course-tools"
DEFAULT_OWNER = "munch-group"

# How long an answer stays good. A day is long enough that nobody pays for the
# question twice in a sitting, and short enough that a fix released on the
# Monday is in front of them on the Tuesday. A failed question is retried
# sooner, but not so soon that being offline costs a timeout every command.
GOOD_FOR = 24 * 60 * 60
RETRY_AFTER = 60 * 60

CONDA_INDEX = "https://api.anaconda.org/package/{owner}/{package}"
PYPI_INDEX = "https://pypi.org/pypi/{package}/json"

# How this copy of `im` was installed.
#
# The first is the one every student has from 0.2 on: im-course-tools is one of
# the course folder's dependencies, so it lives in the .venv `uv sync` builds,
# at the version the folder's uv.lock names. Upgrading it means getting the
# course's newer uv.lock, not the newest release on PyPI (see `ask_index`).
#
# The second is `uvx --from im-course-tools@latest im ...`, which is how `im
# doctor` runs when the course environment is the broken thing and how `im
# retire-pixi` runs at all. uvx builds a throwaway environment in uv's cache,
# with no pip in it, and the next `@latest` fetches a fresh one anyway, so it
# never upgrades itself. A third uv kind is any other environment uv made, a
# student's own project say, which is upgraded with `uv pip`.
#
# Then the three conda packages of the pixi-era course, which differ only in
# what upgrades them; pipx; pip; and last a checkout, where the code being run
# is not the code that was installed and upgrading would change nothing
# anybody could see.
UV_PROJECT = "uv-project"           # inside a course folder's .venv
UVX = "uvx"                         # a throwaway copy run by uvx
UV_VENV = "uv-venv"                 # some other environment uv built
CONDA_PROJECT = "conda-project"     # inside a course folder's .pixi/envs
CONDA_GLOBAL = "conda-global"       # pixi global install
CONDA = "conda"                     # some other conda environment
PIPX = "pipx"
PIP = "pip"
SOURCE = "source"

CONDA_KINDS = (CONDA_PROJECT, CONDA_GLOBAL, CONDA)

# Where the course publishes the lock file its folders are built from, under
# the uv part of the site. The version of im-course-tools it names is the
# version every uv course folder is meant to have.
COURSE_LOCK = env_path("uv.lock")
COURSE_PYPROJECT = env_path("pyproject.toml")

# The entry for this package in a uv.lock, which uv always writes as a
# `[[package]]` table opening with its name and then its version.
LOCKED = re.compile(r'^\[\[package\]\]\s*\nname\s*=\s*"' + re.escape(PACKAGE)
                    + r'"\s*\nversion\s*=\s*"([^"]+)"', re.MULTILINE)

# The folder names conda hangs off the end of a channel URL, which are not the
# name of the account that published it.
SUBDIRS = ("noarch", "osx-64", "osx-arm64", "win-64", "linux-64", "linux-aarch64")

# Set by anything that has already told the student about a new version, so
# that the notice at the end of the command does not say it twice.
_said = False


@dataclass
class Install:
    """How this copy of `im` got onto the machine."""

    kind: str
    version: str
    prefix: Path
    owner: str = DEFAULT_OWNER
    project: Path | None = None     # the course folder, when there is one

    @property
    def upgradable(self) -> bool:
        return self.kind not in (SOURCE, UVX)

    @property
    def described(self) -> str:
        return {
            UV_PROJECT: "the package in your course environment (.venv)",
            UVX: "a temporary copy run by uvx",
            UV_VENV: "a package in an environment uv made",
            CONDA_PROJECT: "the conda package in your course environment",
            CONDA_GLOBAL: "a pixi global install",
            CONDA: "a conda package",
            PIPX: "a pipx install",
            PIP: "a pip install",
            SOURCE: "a checkout of the source",
        }[self.kind]


# --- which version is this, and how did it get here ------------------------- #

def installed_now(install: Install) -> str | None:
    """The version on disk now, read afresh rather than out of this process.

    The process running the upgrade read its own version number long before the
    upgrade happened, and would report the old one as the new one without ever
    noticing. A conda install is read back off the record conda just wrote; a
    pip install is asked in a new interpreter, which is the only one that will
    have seen the change.
    """
    if install.kind in CONDA_KINDS:
        return (conda_record(install.prefix) or {}).get("version")
    try:
        finished = subprocess.run(
            [sys.executable, "-c",
             f"import importlib.metadata as m; print(m.version({PACKAGE!r}))"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return finished.stdout.strip() or None if finished.returncode == 0 else None


def installed_version() -> str:
    """The version recorded for the package, which is not the same as the code run."""
    try:
        from importlib.metadata import version
        return version(PACKAGE)
    except Exception:                           # not installed, or no metadata
        return "0.0.0"


def running_from(prefix: Path, code: Path | None = None) -> bool:
    """Whether the code being run is the code installed into this prefix.

    Run from a checkout or an editable install it is not, and upgrading the
    installed copy would leave the running one exactly as it was.
    """
    code = Path(code) if code else Path(__file__)
    try:
        code.resolve().relative_to(prefix.resolve())
    except (ValueError, OSError):
        return False
    return True


def conda_record(prefix: Path) -> dict | None:
    """What conda wrote down when it installed this package here, if it did."""
    try:
        candidates = sorted((prefix / "conda-meta").glob(f"{PACKAGE}-*.json"))
    except OSError:
        return None
    for candidate in candidates:
        try:
            record = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if record.get("name") == PACKAGE:
            return record
    return None


def owner_of(record: dict | None) -> str:
    """The anaconda.org account a conda package came from.

    Written down as a channel URL, sometimes with the platform folder on the
    end and sometimes without, so the last segment is not reliably the account.
    """
    channel = (record or {}).get("channel", "").rstrip("/")
    if not channel:
        return DEFAULT_OWNER
    parts = [part for part in channel.split("/") if part]
    if parts and parts[-1] in SUBDIRS:
        parts.pop()
    return parts[-1] if parts else DEFAULT_OWNER


def pixi_project(prefix: Path) -> Path | None:
    """The pixi project a `<project>/.pixi/envs/<name>` prefix belongs to."""
    parents = prefix.parents
    if len(parents) < 3:
        return None
    if parents[0].name != "envs" or parents[1].name != ".pixi":
        return None
    project = parents[2]
    for marker in ("pixi.toml", "pyproject.toml"):
        try:
            if (project / marker).is_file():
                return project
        except OSError:
            continue
    return None


def uv_course_project(prefix: Path) -> Path | None:
    """The uv course folder a `<folder>/.venv` prefix belongs to, if it is one.

    All three have to hold: the prefix is called .venv, uv made it (its
    pyvenv.cfg says `uv = ...`), and the folder around it is the course folder.
    Before 0.2 none of this was asked, and a uv .venv fell through to the pip
    case, whose upgrade runs `python -m pip` in an environment uv builds without
    pip.
    """
    if prefix.name != uvenv.VENV:
        return None
    try:
        if uvenv.built_by_uv(prefix) and uvenv.is_course_folder(prefix.parent):
            return prefix.parent
    except OSError:
        return None
    return None


def describe(prefix: Path | None = None, home: Path | None = None,
             code: Path | None = None, environ: dict | None = None) -> Install:
    """How this copy of `im` was installed, asked of the machine rather than guessed."""
    prefix = Path(prefix) if prefix else Path(sys.prefix)
    home = Path(home) if home else Path.home()
    version = installed_version()

    if not running_from(prefix, code):
        return Install(SOURCE, version, prefix)

    # Before the conda record and long before the pip fallback, because each of
    # those would also say yes to a uv environment and then offer an upgrade
    # that cannot work in one.
    project = uv_course_project(prefix)
    if project is not None:
        return Install(UV_PROJECT, version, prefix, project=project)
    if uvenv.running_under_uvx(prefix, environ):
        return Install(UVX, version, prefix)

    record = conda_record(prefix)
    if record is not None:
        owner = owner_of(record)
        version = record.get("version") or version
        if prefix.parent == home / ".pixi" / "envs":
            return Install(CONDA_GLOBAL, version, prefix, owner)
        project = pixi_project(prefix)
        if project is not None:
            return Install(CONDA_PROJECT, version, prefix, owner, project)
        return Install(CONDA, version, prefix, owner)

    if "pipx" in prefix.parts:
        return Install(PIPX, version, prefix)
    if uvenv.built_by_uv(prefix):
        return Install(UV_VENV, version, prefix)
    return Install(PIP, version, prefix)


# --- comparing two versions ------------------------------------------------- #

def as_numbers(version: str) -> tuple[int, ...]:
    """The leading numbers of a version, and nothing after the first that is not.

    So 0.1.4 is (0, 1, 4) and 0.1.4.rc1 is (0, 1, 4) as well, which makes a
    release candidate equal to its release rather than newer than it. Erring
    that way means a student is never told to upgrade to something older.
    """
    numbers = []
    for chunk in re.split(r"[._-]", version.strip().lstrip("vV")):
        if not chunk.isdigit():
            break
        numbers.append(int(chunk))
    return tuple(numbers)


def newer(available: str | None, installed: str) -> bool:
    """Whether `available` is a version worth interrupting a student about."""
    if not available:
        return False
    ours = as_numbers(installed)
    theirs = as_numbers(available)
    return bool(ours) and bool(theirs) and theirs > ours


# --- asking, and remembering the answer ------------------------------------- #

def disabled() -> bool:
    """IM_NO_UPDATE_CHECK, for the tests and for anyone teaching without wifi."""
    return bool(os.environ.get("IM_NO_UPDATE_CHECK"))


def cache_file(home: Path | None = None) -> Path:
    """Where the last answer is kept: in the home folder, not the course folder.

    The course folder gets moved, copied and started over. This question is
    about the machine, so the answer belongs somewhere that survives all three.
    """
    home = Path(home) if home else Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    return base / PACKAGE / "latest.json"


def source_of(install: Install | None) -> str | None:
    """Which question an answer in the cache is the answer to.

    Three different questions get asked: the newest conda package, the newest
    release on PyPI, and the version the course's uv.lock names. On a machine
    with two kinds of `im` (a pixi global one left over from last year beside
    the one in this year's course folder, say) one's answer must not be read as
    the other's.
    """
    if install is None:
        return None
    if install.kind in CONDA_KINDS:
        return "conda"
    if install.kind == UV_PROJECT:
        return "course-lock"
    return "pypi"


def read_cache() -> dict | None:
    try:
        return json.loads(cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_cache(available: str | None, source: str | None = None) -> None:
    path = cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"asked": time.time(), "available": available,
                                    "source": source}),
                        encoding="utf-8")
    except OSError:
        pass                                    # a cache that will not be written
                                                # is not worth a word to a student


def fresh(cached: dict | None, source: str | None = None) -> bool:
    """Whether a remembered answer is recent enough to use without asking again.

    With `source`, it also has to be the answer to the same question (see
    `source_of`). An answer written before the cache said which question it was
    for counts as any.
    """
    if not cached:
        return False
    if source and cached.get("source") and cached.get("source") != source:
        return False
    age = time.time() - cached.get("asked", 0)
    return age < (GOOD_FOR if cached.get("available") else RETRY_AFTER)


def fetch_json(url: str, timeout: float) -> dict | None:
    request = urllib.request.Request(url, headers={"User-Agent": "instructing-machines"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:                           # offline is not an error here
        return None


def locked_version(lock: str) -> str | None:
    """The version of im-course-tools a uv.lock names, or None if it names none."""
    match = LOCKED.search(lock.replace("\r\n", "\n"))
    return match.group(1) if match else None


def ask_course_lock(timeout: float = 5.0) -> str | None:
    """The version the course's published uv.lock names, or None if it cannot be had."""
    try:
        return locked_version(fetch_bytes(COURSE_LOCK, timeout=timeout)
                              .decode("utf-8", "replace"))
    except Exception:                           # offline is not an error here
        return None


def ask_index(install: Install, timeout: float = 5.0) -> str | None:
    """The newest version, from whichever index this copy of `im` came from.

    For the copy in a uv course folder that is not an index at all but the
    course's own uv.lock. The folder is pinned by its lock, so a release that
    is on PyPI and not yet in the course's lock is not one this copy can be
    upgraded to: `uv sync` would put the locked version straight back. Asking
    the lock means "newer" only ever means newer than what the course has
    moved to, so there is no upgrade that runs, changes nothing and runs again.
    """
    if install.kind == UV_PROJECT:
        return ask_course_lock(timeout)
    if install.kind in CONDA_KINDS:
        data = fetch_json(CONDA_INDEX.format(owner=install.owner, package=PACKAGE), timeout)
        return (data or {}).get("latest_version")
    data = fetch_json(PYPI_INDEX.format(package=PACKAGE), timeout)
    return ((data or {}).get("info") or {}).get("version")


def known_latest(install: Install | None = None) -> str | None:
    """The remembered answer, with no network and no waiting. None if there is none."""
    cached = read_cache()
    return cached.get("available") if fresh(cached, source_of(install)) else None


def latest(install: Install | None = None, timeout: float = 5.0,
           use_cache: bool = True) -> str | None:
    """The newest version there is, remembered if it was asked for recently."""
    if disabled():
        return None
    install = install or describe()
    source = source_of(install)
    if use_cache:
        cached = read_cache()
        if fresh(cached, source):
            return cached.get("available")
    available = ask_index(install, timeout)
    write_cache(available, source)
    return available


# --- saying so -------------------------------------------------------------- #

def upgrade_command(install: Install) -> tuple[list[str], Path | None] | None:
    """What to run to get the newer one, and the folder to run it in.

    None means this copy cannot be upgraded from here — a checkout, or a conda
    environment with no conda on the PATH to drive it — which is worth saying
    plainly rather than offering a command that will not work.
    """
    # `im update` rather than the `uv sync` it ends in: the sync alone would
    # rebuild from the lock already in the folder, and getting the course's
    # newer lock is the part a student cannot do by hand.
    if install.kind == UV_PROJECT:
        return ["im", "update"], None
    if install.kind == UV_VENV:
        uv = uvenv.find_uv()
        return ([str(uv), "pip", "install", "--upgrade", "--python", sys.executable,
                 PACKAGE], None) if uv else None
    pixi = shutil.which("pixi")
    if install.kind == CONDA_GLOBAL and pixi:
        return [pixi, "global", "update", PACKAGE], None
    if install.kind == CONDA_PROJECT and pixi and install.project:
        return [pixi, "update", PACKAGE], install.project
    if install.kind == CONDA:
        conda = shutil.which("conda") or shutil.which("mamba")
        if conda:
            return [conda, "update", "-y", "-c", install.owner,
                    "-c", "conda-forge", PACKAGE], None
        return None
    if install.kind == PIPX:
        pipx = shutil.which("pipx")
        return ([pipx, "upgrade", PACKAGE], None) if pipx else None
    if install.kind == PIP:
        return [sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE], None
    return None


def follow_up(command: list[str]) -> list[str] | None:
    """What has to run after the upgrade command for it to have any effect.

    `pixi update` in a course folder rewrites pixi.lock and stops there: the
    environment is left exactly as it was until something installs from the
    new lock. Without this, the version read back afterwards is the old one,
    and the student is told the newer im has not reached the channel when it
    is sitting in their own lock file.
    """
    if command[1:] == ["update", PACKAGE]:
        return [command[0], "install"]
    return None


def as_typed(prepared: tuple[list[str], Path | None]) -> list[str]:
    """The upgrade command as a student would type it, cd included when needed."""
    command, folder = prepared
    lines = [f'cd "{folder}"'] if folder else []
    then = follow_up(command)
    return lines + [" ".join(command)] + ([" ".join(then)] if then else [])


def say_if_newer(echo, available: str | None, install: Install) -> bool:
    """One line about a newer version, and how to get it. True if anything was said."""
    global _said
    if _said or not newer(available, install.version):
        return False
    _said = True
    prepared = upgrade_command(install)
    try:
        echo("")
        echo(f"There is a newer im: {install.version} -> {available}")
        if prepared is None:
            echo(f"This one is {install.described}, which `im` cannot upgrade for you.")
        else:
            echo("Upgrade it with:")
            echo("")
            for line in as_typed(prepared):
                echo(f"    {line}")
        echo("")
    except (OSError, ValueError):               # a closed stream at exit
        pass
    return True


def announce_later(echo) -> None:
    """Ask in the background, and say at the end of the command if there is news.

    Asked up front and waited for, this would put a network round-trip in front
    of every `im get`, and several seconds in front of every one run by a
    student whose connection is the thing that is broken. Asked in the
    background, the first run of the day warms the answer and the rest of that
    day's runs read it off disk in no time at all.
    """
    if disabled():
        return
    install = describe()
    if not install.upgradable:
        return

    cached = read_cache()
    answer: list[str | None] = []
    worker = None

    if fresh(cached):
        answer.append(cached.get("available"))
    else:
        def ask() -> None:
            try:
                answer.append(latest(install, use_cache=False))
            except Exception:                   # never worth an error of its own
                pass

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()

    # Said at the end either way, remembered or freshly asked. Said as soon as
    # it is known, a remembered answer would land above the output of the
    # command that was actually asked for, and a student would see the notice
    # in a different place depending on what time of day it was.
    def at_the_end() -> None:
        # A command that upgraded said all of this on its way past, and waiting
        # two seconds at the end of it to find out whether to say it again is
        # two seconds a student spends looking at a finished command.
        if _said:
            return
        if worker is not None:
            worker.join(2.0)
        if answer:
            say_if_newer(echo, answer[0], install)

    atexit.register(at_the_end)


# --- doing it --------------------------------------------------------------- #

def rerun_command(install: Install, argv: list[str]) -> tuple[list[str], Path | None]:
    """What to run the command again with, and the folder to run it in.

    Not `im`, whatever `im` happens to mean on this PATH: the copy just
    installed is the one that has to run, and on a machine carrying two of them
    the name alone would pick the wrong one as often as not.

    A student's `im` lives inside the course environment, so it is reached the
    way everything else in that folder is reached: `uv run`, for the course
    folder's project, quietly, since uv's own progress is not what was asked
    for. `--no-sync` because the environment was synced a moment ago, and
    `--project` rather than `--directory` so that the command runs again in
    the folder the student typed it in, which `im doctor` looks at. A pixi-era
    `im` is reached through pixi in the same way. Anywhere else, the
    interpreter running this one is the interpreter that was upgraded, and the
    console script sitting beside it is the new one.
    """
    if install.kind == UV_PROJECT and install.project:
        uv = uvenv.find_uv()
        if uv is not None:
            return [str(uv), "run", "--quiet", "--no-sync", "--project",
                    str(install.project), "im", *argv], None
    pixi = shutil.which("pixi")
    if install.kind == CONDA_PROJECT and pixi and install.project:
        return [pixi, "--quiet", "run", "im", *argv], install.project
    beside = Path(sys.executable).parent
    for script in (beside / "im", beside / "im.exe", beside / "Scripts" / "im.exe"):
        if script.is_file():
            return [str(script), *argv], None
    return [sys.executable, "-m", "im_course_tools", *argv], None


def rerun(install: Install, echo, argv: list[str] | None = None) -> int:
    """Run the whole command again, on the version that was just installed.

    `im` cannot swap itself out from under itself — the modules it is running
    are the ones already loaded, and on Windows the files are held open besides
    — so the new one runs as a process of its own and this one hands back
    whatever it says. A student typed one command and gets one command's worth
    of output; that the tool stopped to fix itself in the middle is a detail
    they never have to know about.

    The child is told not to look for updates. Nothing should send it round
    this loop a second time, and the only thing worse than an upgrade a student
    did not ask for is two of them.
    """
    argv = sys.argv[1:] if argv is None else argv
    command, folder = rerun_command(install, argv)
    # echo("")
    # echo(f"Running `im {' '.join(argv)}` again on the new one.".rstrip())
    # echo("")
    try:
        finished = subprocess.run(command, cwd=str(folder) if folder else None,
                                  env={**os.environ, "IM_NO_UPDATE_CHECK": "1"})
    except OSError as error:
        echo(f"The new `im` could not be started: {error}")
        echo(f"Please run `im {' '.join(argv)}` again yourself.")
        return 1
    return finished.returncode


def folder_to_refresh(install: Install) -> Path | None:
    """The course folder a refresh would act on, or None if there is not one.

    Asked of where the student is standing first, because that is what being in
    the course folder means to them. Failing that, an `im` living inside a
    course folder's own environment names one by existing: that folder is a
    course folder whether or not the student happens to be standing in it.

    Either answer only decides whether there is anything to offer. Where the
    refresh then runs is left to `rerun_command`, which is also what decides
    where the typed command runs again, so the two cannot end up disagreeing
    about which folder this machine's `im` belongs to.
    """
    try:
        return course_folder()
    except (CourseFolderNotFound, OSError):     # or no working folder at all
        pass
    if install.kind == UV_PROJECT and install.project is not None:
        try:
            if uvenv.is_course_folder(install.project):
                return install.project
        except OSError:
            return None
    if install.kind == CONDA_PROJECT and install.project is not None:
        try:
            if (install.project / "pixi.toml").is_file():
                return install.project
        except OSError:
            return None
    return None


def refresh_folder(install: Install, echo, ask) -> None:
    """Offer the course folder the same fix `im` has just had, and do it if asked.

    The upgrade replaced one package. Everything else the course folder is made
    of comes out of the same build and is just as likely to be stale, and a
    student who upgrades `im` and stops there has taken half of a fix.

    This half is asked about and the upgrade is not, because they cost
    different things. Replacing one package takes seconds, and a student has no
    way to have an opinion about it. A full refresh can take minutes, and somebody
    who typed `im get iteration` between two classes is the only one who knows
    whether they have those minutes to give. Saying no costs them nothing: the
    command they say no to is named in the same breath, for later.

    Run as a process of its own, and as the `im` that was just installed, for
    the same reason the relaunch is — the refresh in this process is the code
    that was replaced a moment ago — and told not to look for updates itself,
    so that nothing can send it round this loop a second time.
    """
    folder = folder_to_refresh(install)
    if folder is None:
        echo("")
        echo("Not in a course folder, so only `im` itself was updated.")
        return

    # Two lines and then the question, rather than the question carrying the
    # warning: click hangs its own "[Y/n]" off the end of whatever it is given,
    # so a prompt that ends in anything but the question reads as a jumble.
    echo("")
    echo("Your course folder may be out of date too, and bringing it")
    echo("up to date takes a few minutes.")
    if not ask("Do that now?"):
        echo("")
        echo("Left alone. Run `im update` when you have a few minutes.")
        return

    command, where = rerun_command(install, ["update", "--no-upgrade"])
    echo("")
    try:
        finished = subprocess.run(command, cwd=str(where) if where else None,
                                  env={**os.environ, "IM_NO_UPDATE_CHECK": "1"})
    except OSError as error:
        echo(f"The refresh could not be started: {error}")
        echo("Please run `im update` yourself.")
        return

    # Not fatal to what the student actually typed. They asked for a notebook
    # or a diagnosis, the refresh was this command's idea rather than theirs,
    # and it has already said for itself what went wrong.
    if finished.returncode != 0:
        echo("")
        echo("That did not finish. `im update` will take it up again.")


def upgrade_course_environment(install: Install, echo) -> int:
    """Upgrade the `im` in a uv course folder: the course's lock, then `uv sync`.

    The folder's uv.lock pins this package like every other, so the newer one
    arrives by fetching the lock the course publishes (and the pyproject.toml
    it was made from, which has to agree with it) and syncing to it. Those two
    files are the same ones `im update` keeps current, written the same way,
    with the old ones kept as .backup.

    `--inexact`, as everywhere `im` syncs, so that a package the student
    installed from one of VS Code's prompts is not taken away again.
    """
    # Imported here rather than at the top: environment imports editor, which
    # has nothing to do with the version check every command starts with.
    from . import environment

    folder = install.project
    echo(f"Upgrading im from {install.version} to the version the course uses now.")
    echo("")
    try:
        lock = fetch_bytes(COURSE_LOCK, timeout=60)
        pyproject = fetch_bytes(COURSE_PYPROJECT, timeout=60)
    except Exception as error:                  # offline, or the site is down
        echo(f"Could not fetch the course's uv.lock: {error}")
        echo("Check that you are online, then try again.")
        return 1
    for name, content in (("uv.lock", lock), ("pyproject.toml", pyproject)):
        if environment.SANITY[name].encode("utf-8") not in content:
            echo(f"What came back for {name} does not look like a {name}.")
            echo("Nothing has been changed. Please tell your instructor.")
            return 1
        target = folder / name
        if environment.differs(target, content, name):
            environment.put(folder, name, content)

    code = environment.sync(folder, echo)
    if code != 0:
        echo("")
        echo("That did not finish cleanly. Bring the message above to class,")
        echo("or run `im doctor` to find out why.")
        return code

    after = installed_now(install)
    if after is not None and not newer(after, install.version):
        echo("")
        echo(f"That ran without complaining, but the version here is still {after}.")
        echo("Running the command again will only say the same thing, so please")
        echo("tell your instructor instead.")
        return 1
    return 0


def upgrade(install: Install, echo) -> int:
    """Run the upgrade for this kind of install, and say plainly what happened."""
    if install.kind == UV_PROJECT and install.project is not None:
        return upgrade_course_environment(install, echo)
    prepared = upgrade_command(install)
    if prepared is None:
        echo(f"There is a newer im, but this one is {install.described},")
        echo("which cannot be upgraded from here.")
        echo(f"It lives in {install.prefix}. Please bring that line to class.")
        return 1

    command, folder = prepared
    echo(f"Upgrading im from {install.version}. This may take a minute.")
    echo("")
    for line in as_typed(prepared):
        echo(f"    {line}")
    echo("")
    try:
        finished = subprocess.run(command, cwd=str(folder) if folder else None)
        then = follow_up(command)
        if then and finished.returncode == 0:
            finished = subprocess.run(then, cwd=str(folder) if folder else None)
    except OSError as error:
        echo(f"That could not be started: {error}")
        return 1

    if finished.returncode != 0:
        echo("")
        echo("That did not finish cleanly. Bring the message above to class.")
        if install.kind == CONDA_PROJECT:
            echo("")
            echo("`im update` may get there instead: it takes the course's own")
            echo("pixi.toml, which names the version everyone else is on.")
        return finished.returncode

    # It can finish perfectly happily and change nothing at all: the new version
    # may not have reached this channel yet, or may not install on this Python.
    # Saying "upgraded, run it again" then sends a student round the same loop
    # for as long as they are willing to go.
    after = installed_now(install)
    if after is not None and not newer(after, install.version):
        echo("")
        echo(f"That ran without complaining, but the version here is still {after}.")
        echo("The newer one has not reached this channel yet, or it will not install")
        echo("on this machine. Running the command again will only say the same")
        echo("thing, so please tell your instructor instead.")
        return 1
    return 0


def upgrade_if_newer(echo, timeout: float = 5.0, ask=None) -> int | None:
    """Upgrade `im` if there is a newer one, run the command again, and stop.

    None means carry on, and there is only one reason for it: nothing newer
    was there. Anything else is an exit code, because carrying on in this
    process is pointless — the code that would carry on is the code that has
    just been replaced.

    Nobody is asked about the upgrade. A question there is one a student cannot
    answer: they do not know what is in the newer one, they are running this
    command because something is already wrong, and the commonest reason for a
    fault reaching a hundred people at once is a fix that reached none of them.
    So it upgrades, then runs what was actually typed and hands back what that
    says.

    `ask` is a yes-or-no question put to the student, and it is how a command
    offers the other half of the fix — the course folder, refreshed by the new
    `im` before the command is run again. Leaving it out is how a command says
    that it is that half already, which only `im update` is.
    """
    global _said
    if disabled():
        return None
    install = describe()
    if not install.upgradable:
        return None

    available = latest(install, timeout=timeout)
    if not newer(available, install.version):
        return None

    _said = True                                # the notice at the end is now noise
    echo(f"There is a newer im: {install.version} -> {available}")
    echo(f"This one is {install.described}.")
    echo("")

    code = upgrade(install, echo)
    if code != 0:
        return code
    if ask is not None:
        refresh_folder(install, echo, ask)
    return rerun(install, echo)
