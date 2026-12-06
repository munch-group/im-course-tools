"""Refreshing the course folder's own files and environment from the website.

Refreshing travels with the package: it used to be a loose script in the
student's own folder, which meant a fix could only reach them by asking a
hundred people to download a file again, and releasing im-course-tools updates
it instead.

Checking lives elsewhere, in three layers, because no single check can answer
every way a setup goes wrong. `im doctor`, run from the course .venv in VS
Code's terminal, is the first resort: it is already installed and needs no
network to start. When the environment is the thing that is broken, the same
doctor runs from outside it with `uvx --system-certs --managed-python --from
im-course-tools@latest im doctor`. And when uv itself cannot get that far
(an antivirus intercepting every download, say), diagnose.sh and diagnose.ps1
in the course folder need nothing but the shell the machine came with, and
write one report a student can show a TA. That last pair arrives in the zip,
before uv does, which is why it is the one diagnostic guaranteed to exist; `im
update` keeps it current with everything else.

Refreshing means the whole of the course folder's own setup and not just the
environment: the pyproject.toml and uv.lock the environment is built from, VS
Code's settings and recommended extensions, the diagnose scripts and the
widget-check notebook are all fixed the same way an environment is, and all of
them used to reach a student only by downloading the folder again and moving
their work across by hand. A fix to any of them is worth as little as a fix
nobody receives.

There is no setup step to hand back to afterwards any more. Under pixi the
kernel and the paths telling VS Code where pixi was were made by `pixi run`
tasks, and refreshing the files undid them. Under uv the environment is a .venv
in the folder that VS Code finds by itself, the kernel is VS Code's own, and the
one setting that makes .venv the folder's Python is in the published
settings.json and nowhere else. So `im update` ends with `uv sync`.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from . import editor, uvenv
from .course import env_path, fetch_bytes, url_for

# Where uv builds the environment, inside the course folder. Kept as a tuple of
# parts because that is how the doctor has always asked for it.
ENV_PATH = (uvenv.VENV,)

# What `im doctor` asks for when the course folder's own list cannot be read.
# The pair is (import name, what to call it), so a missing package can be
# reported by the name a student would recognise.
#
# This is a copy of a list that lives somewhere else, the dependencies in the
# course folder's pyproject.toml, and such a copy goes stale. Nothing new
# should be added here: add it to the course's pyproject.toml, which is the
# list uv actually installs and the doctor compares against through the lock.
REQUIRED = [
    ("ipykernel", "ipykernel"),
    ("ipywidgets", "ipywidgets"),
    ("anywidget", "anywidget"),
    ("jupyterlab", "jupyterlab"),
    ("pandas", "pandas"),
    ("seaborn", "seaborn"),
    ("matplotlib", "matplotlib"),
    ("pytest", "pytest"),
    ("steps_widget", "steps-widget"),
    ("sandbox_widget", "sandbox-widget"),
    ("snippet_cast", "snippet-cast"),
    ("iplot_widget", "iplot-widget"),
    ("turtle_widget", "turtle-widget"),
    ("puzzle_widget", "puzzle-widget"),
    ("codelens_widget", "codelens-widget"),
    ("im_pytest", "im-pytest"),
    ("Bio", "biopython"),
    ("cryptography", "cryptography"),
]

# What `im update` reads the current versions out of: the course folder itself,
# exactly as the website publishes it for a student starting today. Taking the
# one download rather than each file loose means the answer cannot be half of
# one version and half of another, and a file added to the course folder next
# term arrives without anything here having to be told about it.
#
# Under uv/ on the site, because the pixi course folder is still published,
# frozen, at the old path for the students whose folders are pixi ones.
ARCHIVE = env_path("instructing-machines.zip")

# Named on their own because each is compared differently from the rest.
SETTINGS = ".vscode/settings.json"
WIDGET_CHECK = "widget-check.ipynb"

# The files inside it that `im update` keeps current. Every one of them is
# course plumbing rather than anybody's work: what the environment is built
# from, the editor's settings and extensions, the list of extensions that
# conflict with the course, the two shell-path scripts (run by nothing today,
# but kept current so they can be switched on), the no-Python diagnose scripts,
# and the notebook that is the day-one test of the whole setup.
#
# The same download also holds the week-one notebooks, the data the chapters
# read, and nothing else a student has written. Those are deliberately not in
# this list. A notebook is worked in, and a command that refreshes work is a
# command that eventually destroys some. widget-check.ipynb is the one
# exception, and only because it is compared without its outputs (see
# `normalise`): it is run, never written in.
FILES = (
    "pyproject.toml",
    "uv.lock",
    ".gitignore",
    SETTINGS,
    ".vscode/extensions.json",
    editor.CONFLICTS_FILE,
    ".pin_shell_path.sh",
    ".pin_shell_path.py",
    "diagnose.sh",
    "diagnose.ps1",
    WIDGET_CHECK,
)

# The data folder gets one thing from `im update` and one thing only: a file
# the website has and the student does not. A data file added to the course
# after the folder was downloaded would otherwise reach nobody who already has
# the folder. One that is already there is never compared, never replaced and
# never backed up, whatever is in it, because a student may have edited it, and
# the files here are ones they work with rather than course plumbing.
DATA = "data"

# The two without which there is no environment at all. A download missing one
# of them is a broken build and worth stopping for. The others are taken
# when they are there and passed over when they are not, so that dropping one
# from the course folder does not stop `im update` working on the day it goes.
ESSENTIAL = ("pyproject.toml", "uv.lock")

# A downloaded file must contain the matching string to be believable: cheap
# insurance against a build that produced something empty or truncated.
SANITY = {"pyproject.toml": "[project]", "uv.lock": "version ="}


def single_root(archive: zipfile.ZipFile) -> str | None:
    """The one folder every entry in the archive lives in, if there is one.

    The course folder is published as a zip that unpacks into a folder of its
    own, and reading the name off the archive rather than knowing it here means
    renaming that folder is the website's business and stays the website's.
    """
    roots = {member.split("/")[0] for member in archive.namelist()
             if member and not member.endswith("/")}
    return roots.pop() if len(roots) == 1 else None


def published(data: bytes) -> dict[str, bytes] | None:
    """The files this command keeps current, read out of the published folder.

    Only the names in FILES are read, and each is later written to the path
    this module names rather than to the one the archive gives it, so nothing
    inside a zip has any say in where a file lands. A name that is not in there
    is left out rather than invented, and the caller decides what is missed.
    """
    # Every zip in the world starts with these four bytes. If these are not
    # them, what came back is a "page not found" page wearing a zip's name.
    if not data.startswith(b"PK\x03\x04"):
        return None
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        root = single_root(archive)
        if root is None:
            return None
        found = {}
        for name in FILES:
            try:
                found[name] = archive.read(f"{root}/{name}")
            except KeyError:                # not in this term's course folder
                continue
    except (zipfile.BadZipFile, OSError, ValueError):
        return None
    return found


def notebook_content(content: bytes) -> bytes:
    """A notebook less everything running it changes: what each cell says, only.

    Running widget-check.ipynb fills in outputs and execution counts, and VS Code
    writes the chosen kernel into the notebook's metadata on every save. None of
    that is the website's business, and compared as it stands, a notebook a
    student had run once would be "out of date" on every `im update` for ever,
    replaced and backed up each time. That is why notebooks were never managed
    before; with this, the one that is the setup test can be.
    """
    try:
        notebook = json.loads(content.decode("utf-8"))
        cells = []
        for cell in notebook.get("cells", []):
            source = cell.get("source", "")
            if isinstance(source, list):
                source = "".join(source)
            cells.append([cell.get("cell_type"), str(source).replace("\r\n", "\n")])
    except (ValueError, AttributeError, TypeError, UnicodeDecodeError):
        return content                      # not a notebook; compare it as it is
    return json.dumps(cells).encode("utf-8")


def safe_data_name(name: str) -> bool:
    """Whether a name read out of the archive may be written under data/.

    The names in FILES are this module's own; these come from the archive, so
    each is checked before it is allowed anywhere near the disk. Only plain
    relative paths below data/ pass: no `..`, no empty or `.` parts, no
    backslashes that Windows would read as separators, no drive letters.
    """
    if "\\" in name or ":" in name:
        return False
    parts = name.split("/")
    return (len(parts) >= 2 and parts[0] == DATA
            and all(part not in ("", ".", "..") for part in parts))


def published_data(data: bytes) -> dict[str, bytes]:
    """The files in the published data folder, by their name in the course folder.

    Read from the same download as `published`, which has already vouched for
    it, so an archive that cannot be read here simply offers no data.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        root = single_root(archive)
        if root is None:
            return {}
        found = {}
        for member in archive.namelist():
            if member.endswith("/") or not member.startswith(f"{root}/"):
                continue
            name = member[len(root) + 1:]
            if safe_data_name(name):
                found[name] = archive.read(member)
    except (zipfile.BadZipFile, OSError, ValueError):
        return {}
    return found


def missing_data(folder: Path, offered: dict[str, bytes]) -> list[str]:
    """The published data files with nothing at all in their place on disk.

    Anything there counts as there, a folder or a link included, so a student's
    own file of the same name is never written over. A name that would have to
    pass through something that is not a folder cannot be added and is left out.
    """
    missing = []
    for name in sorted(offered):
        target = folder.joinpath(*name.split("/"))
        if target.exists() or target.is_symlink():
            continue
        between = [p for p in target.parents if folder in p.parents]
        if any((p.exists() or p.is_symlink()) and not p.is_dir() for p in between):
            continue
        missing.append(name)
    return missing


def normalise(name: str, content: bytes) -> bytes:
    """What is actually compared: the file, less what is not the website's business.

    Line endings are folded together because an editor on Windows can rewrite
    every line of a file without changing a word of it, and a student whose
    editor did that should not be handed a fresh copy, and a fresh .backup
    beside it, every single time they run this. The notebook is compared on
    its cells alone (see `notebook_content`). settings.json is not compared
    here at all: it is merged, and `merged_settings` says whether that changes
    anything.
    """
    content = content.replace(b"\r\n", b"\n")
    if name == WIDGET_CHECK:
        content = notebook_content(content)
    return content


def differs(mine: Path, theirs: bytes, name: str) -> bool:
    """Whether what is on disk is something other than what was published.

    Raises Unreadable for a settings.json that cannot be read as settings.
    """
    if name == SETTINGS:
        return merged_settings(mine, theirs) is not None
    try:
        return normalise(name, mine.read_bytes()) != normalise(name, theirs)
    except OSError:
        return True


# --- the folder's VS Code settings, merged ---------------------------------- #

class Unreadable(Exception):
    """The student's settings.json could not be read as settings at all."""


def merged_settings(mine: Path, theirs: bytes) -> str | None:
    """The student's settings.json with the published keys merged in, or None
    when it already has them all.

    The student's file is theirs as well as the course's: VS Code writes into it
    when they change a setting for the folder, and some will have typed into it.
    Replacing it whole, as `im update` used to, threw all of that away on every
    change the website made. Merging keeps their keys and their comments and
    puts the course's back (see `editor.merge_settings` for exactly what is
    kept, and its limits). A file that is missing is simply the published one.

    Raises Unreadable when the file on disk cannot be followed as JSON with
    comments, which `update` answers by putting the published copy in its
    place, with the student's kept beside it. A published copy that cannot be
    followed is a broken build, and changes nothing.
    """
    published_text = theirs.decode("utf-8", "replace")
    try:
        editor.members(published_text)
    except ValueError:
        return None
    try:
        current = mine.read_text(encoding="utf-8")
    except FileNotFoundError:
        return published_text
    except (OSError, UnicodeDecodeError) as error:
        raise Unreadable(str(error))
    try:
        result = editor.merge_settings(current, published_text)
    except ValueError as error:
        raise Unreadable(str(error))
    return None if result == current else result


INTERPRETER_KEY = "python-envs.pythonProjects"
INTERPRETER_ENTRY = [{"path": ".", "envManager": "ms-python.python:venv"}]


def restore_interpreter_entry(folder: Path) -> bool:
    """Make sure the folder's settings name .venv as its Python. True if changed.

    The entry is `"python-envs.pythonProjects": [{"path": ".", "envManager":
    "ms-python.python:venv"}]`, the top of the Python Environments extension's
    priority chain for choosing a folder's interpreter. The extension rewrites
    it when a student explicitly picks some other Python, which is how a folder
    ends up running notebooks in a system Python while everything looks right.
    `im doctor --fix` calls this to put it back.

    Added if missing, its value replaced if different, everything else in the
    file left as it was, and a dated copy kept first. A settings.json that
    cannot be read as settings is left alone (False), since an edit made
    without understanding the file could break the rest of it; `im update`
    is what replaces such a file.
    """
    path = Path(folder) / ".vscode" / "settings.json"
    try:
        current = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{\n    " + json.dumps(INTERPRETER_KEY) + ": "
                        + editor.format_value(INTERPRETER_ENTRY, "    ") + "\n}\n",
                        encoding="utf-8")
        return True
    except (OSError, UnicodeDecodeError):
        return False
    try:
        if editor.setting(current, INTERPRETER_KEY) == INTERPRETER_ENTRY:
            return False
        _, _, found = editor.members(current)
        indent = (editor.indent_of(current, found[0].start) if found else "") or "    "
        edited = editor.set_setting(current, INTERPRETER_KEY,
                                    editor.format_value(INTERPRETER_ENTRY, indent))
    except ValueError:
        return False
    try:
        editor.timestamped_backup(path)
        path.write_text(edited, encoding="utf-8")
    except OSError:
        return False
    return True


# --- writing ---------------------------------------------------------------- #

def put(folder: Path, name: str, content: bytes) -> bool:
    """Write one file, keeping whatever was there. True if something was kept.

    Written as it was published, byte for byte, so that the next run compares
    equal and leaves it alone.
    """
    target = folder.joinpath(*name.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    kept = target.exists()
    if kept:
        shutil.copy2(target, target.with_name(target.name + ".backup"))
    target.write_bytes(content)
    return kept


def put_settings(folder: Path, theirs: bytes, echo) -> None:
    """Merge the published settings into the folder's, and say what happened."""
    target = folder.joinpath(*SETTINGS.split("/"))
    try:
        merged = merged_settings(target, theirs)
    except Unreadable:
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = editor.timestamped_backup(target)
        target.write_bytes(theirs)
        echo(f"Replaced {SETTINGS}: yours could not be read as settings, so it")
        echo(f"was put aside as .vscode/{backup.name}. Copy anything of yours")
        echo("back from there.")
        return
    if merged is None:
        return
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(merged, encoding="utf-8")
        echo(f"Added {SETTINGS}")
        return
    backup = editor.timestamped_backup(target)
    target.write_text(merged, encoding="utf-8")
    echo(f"Updated {SETTINGS}, keeping your own settings in it and your old")
    echo(f"copy as .vscode/{backup.name}")


# --- running uv sync, on Windows too ---------------------------------------- #

# What uv prints when Windows refuses to let it replace a file that something is
# running: os error 5 is ERROR_ACCESS_DENIED.
ACCESS_DENIED = ("os error 5", "access is denied")

# What a renamed-aside im.exe is called: `im.exe.old-<process id>`.
ASIDE = "im.exe.old-"


def access_denied(output: str) -> bool:
    lowered = (output or "").lower()
    return any(phrase in lowered for phrase in ACCESS_DENIED)


def clean_aside(folder: Path, pid: int | None = None) -> None:
    """Delete the im.exe copies earlier runs put aside, where Windows lets us.

    One belonging to a process still running is still locked, and the delete
    fails quietly; it goes on a later run instead.
    """
    pid = os.getpid() if pid is None else pid
    scripts = uvenv.venv_dir(folder) / "Scripts"
    try:
        leftovers = list(scripts.glob(ASIDE + "*"))
    except OSError:
        return
    for leftover in leftovers:
        if leftover.name == f"{ASIDE}{pid}":
            continue
        try:
            leftover.unlink()
        except OSError:
            pass


def move_aside(folder: Path, echo, pid: int | None = None,
               sleep=time.sleep, rename=os.replace) -> Path | None:
    """Rename the course's im.exe out of uv's way, before uv tries to replace it.

    On Windows a running program's file cannot be overwritten or deleted, and
    `im update` is a running im.exe (so is the `im get` that may have started
    it). uv deletes and rewrites the console scripts of a package it upgrades,
    and on im.exe that fails with "Access is denied", which can leave uv.lock
    and .venv out of step. A running program's file *can* be renamed, though,
    so it is moved to `im.exe.old-<pid>`, and uv finds the name free. The old
    file is deleted by a later run, once nothing is running it.

    Renaming is retried once, after a moment, because an antivirus scanning the
    file holds it the same way for a second or two. Returns where it went, or
    None when there was nothing to move or it would not move.
    """
    pid = os.getpid() if pid is None else pid
    target = uvenv.venv_script(folder, "im", windows=True)
    if not target.is_file():
        return None
    aside = target.with_name(f"{ASIDE}{pid}")
    for attempt in (1, 2):
        try:
            rename(target, aside)
            return aside
        except OSError:
            if attempt == 1:
                sleep(1.0)
    echo("Windows would not let me move im.exe out of the way; trying anyway.")
    return None


def put_back(folder: Path, aside: Path | None) -> None:
    """Put im.exe back if uv did not write a new one.

    uv only rewrites im.exe when it reinstalls im-course-tools. When the lock
    did not move it, the renamed copy is still the right program, and without
    this the folder would be left with no `im` at all.
    """
    if aside is None:
        return
    target = uvenv.venv_script(folder, "im", windows=True)
    if target.exists():
        return
    try:
        shutil.copy2(aside, target)
    except OSError:
        pass


def run_teed(command: list[str]) -> tuple[int, str]:
    """Run uv with its messages shown as they come and also kept, to read after."""
    try:
        process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True,
                                   encoding="utf-8", errors="replace")
    except OSError as error:
        return 1, str(error)
    kept = []
    assert process.stderr is not None
    for line in process.stderr:
        kept.append(line)
        sys.stderr.write(line)
        sys.stderr.flush()
    return process.wait(), "".join(kept)


def run_plain(command: list[str]) -> tuple[int, str]:
    try:
        return subprocess.run(command).returncode, ""
    except OSError as error:
        return 1, str(error)


def sync_command(uv: Path, folder: Path) -> list[str]:
    """`uv sync --inexact`, so a package a student installed through one of VS
    Code's prompts is left in place rather than pruned. `--directory` reads the
    folder's own pyproject.toml, `[tool.uv]` settings included, from anywhere."""
    return [str(uv), "sync", "--inexact", "--directory", str(folder)]


def sync(folder: Path, echo, uv: Path | None = None, windows: bool | None = None,
         runner=None, pid: int | None = None, sleep=time.sleep) -> int:
    """Build the course environment from the folder's uv.lock. Returns uv's exit code.

    Everything Windows needs is here, in one place, because both `im update` and
    the self-upgrade of an `im` living in the course .venv end in this: im.exe
    moved aside first, one retry when Windows still says "Access is denied"
    (a notebook's kernel holding a file is the usual cause), and advice that
    names that cause when the retry fails too. Elsewhere uv's output simply
    goes to the terminal as it comes.
    """
    windows = sys.platform == "win32" if windows is None else windows
    uv = uv or uvenv.find_uv()
    if uv is None:
        echo("Could not find uv, on PATH or where its installer puts it.")
        echo("Install it again (step 4 of the Getting set up chapter), then run")
        echo("`im update` again.")
        return 1
    version = uvenv.uv_version(uv)
    if version is not None and not uvenv.recent_enough(version):
        wanted = ".".join(str(part) for part in uvenv.MIN_UV)
        echo(f"The uv at {uv} is version {'.'.join(map(str, version))}, and the course")
        echo(f"needs {wanted} or newer. Update it with:")
        echo("")
        echo(f'    "{uv}" self update')
        echo("")
        echo("and then run `im update` again.")
        return 1

    runner = runner or (run_teed if windows else run_plain)
    command = sync_command(uv, folder)
    aside = None
    if windows:
        clean_aside(folder, pid)
        aside = move_aside(folder, echo, pid, sleep)
    try:
        code, output = runner(command)
        if code != 0 and windows and access_denied(output):
            echo("")
            echo("Windows would not let uv replace a file that is in use. Trying once more.")
            echo("")
            sleep(3.0)
            code, output = runner(command)
    finally:
        if windows:
            put_back(folder, aside)

    if code != 0 and windows and access_denied(output):
        echo("")
        echo("A file in the course environment is still in use. The usual cause is")
        echo("an open notebook, whose kernel runs from that environment.")
        echo("Close every notebook (or close VS Code), then run `im update` again.")
        echo("If `im` will not start at all, run this in PowerShell instead:")
        echo("")
        echo("    & " + " ".join(f'"{part}"' if " " in part else part for part in command))
    return code


# --- the whole refresh ------------------------------------------------------ #

def update(folder: Path, echo) -> int:
    """Bring the course folder's own files up to date, then build the environment."""
    echo(f"Fetching {url_for(ARCHIVE)}")
    download = fetch_bytes(ARCHIVE, timeout=180)
    theirs = published(download)
    if theirs is None:
        echo("\nWhat came back does not look like the course folder.")
        echo("Nothing has been changed. Please tell your instructor.")
        return 1

    for name in ESSENTIAL:
        if name not in theirs:
            echo(f"\nThat download has no {name} in it.")
            echo("Nothing has been changed. Please tell your instructor.")
            return 1
    for name, marker in SANITY.items():
        if name in theirs and marker.encode("utf-8") not in theirs[name]:
            echo(f"\nWhat came back for {name} does not look like a {name}.")
            echo("Nothing has been changed. Please tell your instructor.")
            return 1

    # Which files are actually out of date is settled before a single one is
    # written, so a download that goes wrong halfway cannot leave the folder
    # half updated, and a file that already matches is left alone entirely,
    # rather than being replaced by an identical copy of itself and leaving a
    # .backup behind to say so.
    stale = []
    for name in FILES:
        if name not in theirs:
            continue
        try:
            if differs(folder.joinpath(*name.split("/")), theirs[name], name):
                stale.append(name)
        except Unreadable:
            stale.append(name)

    echo("")
    for name in stale:
        if name == SETTINGS:
            put_settings(folder, theirs[name], echo)
        elif put(folder, name, theirs[name]):
            echo(f"Updated {name}, keeping your old one as {name}.backup")
        else:
            echo(f"Added {name}")

    current = len(theirs) - len(stale)
    if current and stale:
        echo(f"The other {current} {'file was' if current == 1 else 'files were'} "
             f"already up to date.")
    elif current:
        echo(f"All {current} of your course folder's files were already up to date.")

    # After the count, which is about the files above and only those: a data
    # file is added when it is missing and otherwise never looked at, so it is
    # neither up to date nor out of it.
    offered = published_data(download)
    for name in missing_data(folder, offered):
        put(folder, name, offered[name])
        echo(f"Added {name}, a new data file")

    # Extensions, and the one user setting the pixi course's extension left
    # behind, before the sync rather than after it: a message printed on the far
    # side of a long install is a message read by fewer people. The list comes
    # from the archive just downloaded rather than from the copy on disk, so a
    # conflict named this morning is acted on this morning.
    editor.repair(theirs.get(editor.CONFLICTS_FILE), echo)
    editor.repair_user_settings(echo)

    # Always, even when nothing above changed. `im update` is the command a
    # student is sent to when the environment is broken, and a sync that is
    # skipped because the files were already right would turn it away at the
    # door in exactly the case it exists for.
    echo("\nInstalling. This may take a minute.\n")
    code = sync(folder, echo)
    if code != 0:
        echo("\n`uv sync` did not finish cleanly. Bring the message above to class,")
        echo("or run `im doctor` to find out why.")
        return code

    echo("\nDone. If something still does not work, run `im doctor`.")
    return 0
