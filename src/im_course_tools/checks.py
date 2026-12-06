"""Everything `im doctor` looks at, and the plain sentence each answer deserves.

A check reads one thing about the machine and returns a Finding: what it saw,
and, when what it saw is a problem, what to do about it. Nothing here changes
anything, with one exception a student has to ask for by name. That is
deliberate. `im doctor` is what a stuck student runs before anyone knows what
is wrong, often with an instructor reading over their shoulder, and a command
that repairs things while it is looking at them is a command nobody can safely
be told to run. The exception is `im doctor --fix`, which puts back the one
line in the course folder's own .vscode/settings.json that makes .venv the
folder's interpreter (see `interpreter_entry_findings`). It never touches the
student's user settings, their extensions or their shell's startup files; those
belong to `im update` and `im retire-pixi`, which say what they changed.

The advice is written out in full rather than pointing at a page, because a
student reading it is by definition having trouble reaching the website.

What is being looked at, since the course moved from pixi to uv: a course
folder recognised by the `[project] name` in its pyproject.toml; uv, found
where its installer puts it before PATH is asked; the environment uv builds in
`<folder>/.venv` from uv.lock; VS Code's terminal using that environment; and
the folder's .vscode/settings.json naming it as the interpreter. A folder still
set up for pixi is recognised too, and gets one finding that sends the student
to `im retire-pixi` rather than a page of advice about a tool the course no
longer uses.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import editor, probe, release, security, uvenv
from .course import MARKER, CourseFolderNotFound, base_url, course_folder

OK, WARN, FAIL = "ok", "warn", "fail"

# The headings a student reads down. A finding names the one it belongs under,
# and the doctor prints them in the order the checks produce them.
MACHINE = "This machine"
TOOL = "The im command"
FOLDER = "Your course folder"
UV = "uv"
SHELL = "Your terminal"
ENVIRONMENT = "The course environment"
SECURITY = "Security software"
INTERNET = "Internet access"
EDITOR = "VS Code"

# The commands a student is sent to when `im` itself cannot help, written once
# because they appear in several findings and must not drift apart.
#
# `uvx` does not read the course folder's [tool.uv] settings, so the two that
# matter are passed by hand: --system-certs, without which an antivirus that
# inspects traffic stops uvx where it does not stop `uv sync`, and
# --managed-python, without which uvx may run `im` on whatever Python happens
# to be on PATH. `@latest` stops uvx serving a copy it cached last month.
RETIRE_PIXI = "uvx --from im-course-tools@latest im retire-pixi"
UVX_DOCTOR = "uvx --system-certs --managed-python --from im-course-tools@latest im doctor"

# The no-Python diagnosis scripts the course folder ships, for when neither of
# the above can run. They arrive in the zip, before uv does.
DIAGNOSE = {"Windows": r"powershell -ExecutionPolicy Bypass -File .\diagnose.ps1",
            "other": "sh diagnose.sh"}

# How uv is installed, with the official one-liners the chapter uses.
UV_INSTALL = {
    "Windows": 'powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"',
    "other": "curl -LsSf https://astral.sh/uv/install.sh | sh",
}

# Where the chapter tells students to put the course folder. Short, outside
# anything that syncs, and with nothing but plain letters in it: every one of
# the path checks below is a reason for one of those three properties.
HOME_FOLDER = {"Windows": r"C:\instructing-machines", "other": "~/instructing-machines"}

# The marks of a course folder from the pixi years. Either the manifest, which
# names the course, or pixi's environment folder beside one of the files only
# the course folder had. A pixi project that is not the course is neither, and
# is left alone.
PIXI_MANIFEST = "pixi.toml"
PIXI_ENV = ".pixi"
PIXI_ERA_FILES = (".check_env.py", ".check_vscode.py", ".pin_pixi_path.py")
NAMED_COURSE = re.compile(r"""^\s*name\s*=\s*["']%s["']""" % re.escape(uvenv.COURSE_NAME),
                          re.MULTILINE)

# Variables that quietly send downloads somewhere else, or point TLS at a
# different set of certificate authorities. A student has almost never set one
# of these on purpose, and any of them can explain a failure on its own. uv
# reads the proxy ones and SSL_CERT_FILE and SSL_CERT_DIR itself, and a
# certificate bundle set this way replaces the system's list it was told to
# trust, which undoes `system-certs` without anything saying so.
PROXY_VARIABLES = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_INDEX", "UV_EXTRA_INDEX_URL",
    "PIP_INDEX_URL",
)
CERTIFICATE_VARIABLES = (
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT",
)

# Except when a conda environment set one itself. The openssl conda package
# ships an activation script that points SSL_CERT_FILE and SSL_CERT_DIR at the
# certificates inside the environment, and leaves a marker behind saying it was
# the one that did it. Every student with Anaconda's `base` switched on would
# otherwise be told about it on every run, and the activation check already
# tells them to switch `base` off, which takes these with it. A warning that
# fires for everybody is one that nobody reads.
CONDA_SET_MARKERS = {
    "SSL_CERT_FILE": "__CONDA_OPENSSL_CERT_FILE_SET",
    "SSL_CERT_DIR": "__CONDA_OPENSSL_CERT_DIR_SET",
}

# Folders that sync. An environment is thousands of small files and belongs in
# none of them.
CLOUD_FOLDERS = (
    ("OneDrive", ("onedrive",)),
    ("iCloud Drive", ("mobile documents", "com~apple~clouddocs")),
    ("Dropbox", ("dropbox",)),
    ("Google Drive", ("google drive", "googledrive", "cloudstorage")),
)

# How long a Windows path to the course folder can be before it is worth a
# word. Python packages bury files well over a hundred characters deep inside
# .venv\Lib\site-packages, and Windows refuses a whole path over 260 unless
# long paths have been switched on. The chapter's C:\instructing-machines is 23.
LONG_PATH = 60
TOO_LONG_PATH = 120

# Not worth walking into when looking for a lost course folder: large, slow, or
# certain not to hold one.
SKIP_WHEN_LOOKING = frozenset({
    "Library", "Applications", "AppData", "Music", "Pictures", "Movies",
    "node_modules", "Public", "Windows", "Program Files", "Program Files (x86)",
    "Creative Cloud Files", "envs",
})

# What VS Code should have. The folder's .vscode/extensions.json recommends the
# same three, and VS Code offers to install them when the folder is opened.
#
# This list used to start with munch-group.im-pixi-vscode, which pulled the
# other three in as dependencies. That extension now does harm: it switches off
# the Python Environments extension, which is what finds .venv. So it moved to
# the other side of the ledger, as a conflict (see `vscode_check`).
EXTENSIONS = (
    ("ms-python.python", "Python"),
    ("ms-toolsai.jupyter", "Jupyter"),
    ("quarto.quarto", "Quarto"),
)
PIXI_EXTENSION = editor.PIXI_EXTENSION

# The folder's editor settings, and the copy the book is written in, which is
# undotted and only becomes .vscode in the download.
SETTINGS_FILE = (".vscode", "settings.json")
AUTHORING_SETTINGS = ("vscode", "settings.json")

# The setting that makes .venv the folder's interpreter, and the entry it must
# hold. The Python Environments extension resolves a folder's interpreter by
# priority, and a `pythonProjects` entry for the folder comes first, above the
# user-level `python-envs.defaultEnvManager` and `python.defaultInterpreterPath`
# that would otherwise beat its automatic pick of .venv. `path` is resolved
# against the workspace folder, so "." is the folder itself; the manager named
# is the one whose answer for a project is the project's own .venv. If a student
# picks another interpreter, the extension rewrites this entry, which is how the
# check below can tell "never there" from "changed".
PROJECTS_SETTING = "python-envs.pythonProjects"
VENV_MANAGER = "ms-python.python:venv"
PROJECT_PATHS = (".", "./", "", "${workspaceFolder}")

# The setting that says where VS Code may fetch the code that draws a widget.
# The folder ships it empty, which means "only out of the environment". That
# carries a precondition: everything a notebook here asks for has to actually
# be in the environment, because an empty list leaves no second place to look.
# A widget added later whose JavaScript is not installed alongside it breaks
# that silently, which is why it is checked rather than assumed.
WIDGET_SOURCES = "jupyter.widgetScriptSources"

# How VS Code finds the widget code inside an environment: every nbextension
# there has an extension.js, and each one announces the modules it can serve in
# a require config near the top. These are the spellings the editor looks for,
# taken from the extension itself. The two with a question mark matter: the
# anywidget one is written that way, and a reader that knows only the plain
# spelling concludes the file offers nothing and that anywidget is missing.
REQUIRE_PATTERNS = (
    "require.config({", "requirejs.config({", "requirejs?.config({",
    "window.requirejs?.config({", '["require"].config({', "['require'].config({",
)

# Run inside the course environment's own Python, so the answer is about that
# environment and not about whichever Python is running `im`. It imports every
# package the folder's pyproject.toml depends on and reports, for each widget
# module any of them asks the front end for, which packages ask. JSON on the
# last line, or `null` when ipywidgets is not there to ask.
WIDGET_PROBE = r"""
import importlib, json, re, sys, warnings
try:
    import tomllib
    with open(sys.argv[1], "rb") as handle:
        wanted = tomllib.load(handle)["project"]["dependencies"]
except Exception:
    print("null"); sys.exit()
try:
    import ipywidgets
except Exception:
    print("null"); sys.exit()
renamed = {"biopython": "Bio"}
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    for requirement in wanted:
        name = re.split(r"[\s<>=!~;\[(@]", requirement.strip(), 1)[0]
        try:
            importlib.import_module(renamed.get(name.lower(), name.replace("-", "_")))
        except BaseException:
            continue
def descendants(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from descendants(sub)
asked = {}
for widget in descendants(ipywidgets.Widget):
    trait = widget.class_traits().get("_model_module")
    if trait is not None and trait.default_value:
        asked.setdefault(trait.default_value, set()).add(widget.__module__.split(".")[0])
print(json.dumps({k: sorted(v) for k, v in asked.items()}))
"""

# The files each shell reads when it starts, the one to write to first. uv's
# installer appends its PATH line to most of these, but not all of them and not
# for every shell, so a student whose terminal runs a shell the installer did
# not think of ends up with the line in a file nothing reads.
STARTUP_FILES = {
    "zsh": (".zshrc", ".zprofile", ".zshenv"),
    "bash": (".bash_profile", ".bashrc", ".profile"),
    "sh": (".profile",),
    "dash": (".profile",),
    "ksh": (".kshrc", ".profile"),
    "fish": (".config/fish/config.fish", ".config/fish/conf.d/uv.env.fish"),
}

# Where the installer puts uv, as it is written inside a startup file. The
# installer writes either an `export PATH` with this in it or a line sourcing
# the `env` script it leaves in the same folder; both contain this.
UV_ON_PATH = ".local/bin"

# Shells worth believing when the process that started `im` names one. Anything
# else — uv, VS Code, python — means `im` was not typed into a shell directly,
# and $SHELL is the better answer.
KNOWN_SHELLS = frozenset(STARTUP_FILES) | {"tcsh", "csh", "powershell", "pwsh", "cmd"}

# What to call them in a sentence a student reads.
SHELL_NAMES = {"powershell": "Windows PowerShell", "pwsh": "PowerShell",
               "cmd": "Command Prompt"}

# On Windows only. A bash there is the one that arrived with Git, and calling
# it that is how a student recognises the window they are sitting in; a bash on
# a Mac is just bash, and this must not reach it.
WINDOWS_SHELL_NAMES = {**SHELL_NAMES, "bash": "Git Bash", "sh": "Git Bash"}

# Asked of PowerShell: what it is enforcing, and then every scope, so that a
# policy set by the university can be told from one the student can change.
# Only single quotes, which survive being passed through Windows' own quoting.
POLICY_QUERY = ("Get-ExecutionPolicy; Get-ExecutionPolicy -List | ForEach-Object "
                "{ $_.Scope.ToString() + '=' + $_.ExecutionPolicy.ToString() }")

# The order PowerShell reads them in: the first that is not Undefined wins.
POLICY_SCOPES = ("MachinePolicy", "UserPolicy", "Process", "CurrentUser", "LocalMachine")

# The scope a window is started with, which `powershell -ExecutionPolicy Bypass`
# sets and which dies with the window. Every other scope outlives it. It is also
# the scope VS Code's Python Environments extension sets, to RemoteSigned, in
# every terminal it activates, before it runs .venv\Scripts\Activate.ps1.
TEMPORARY_SCOPE = "Process"

# Where a rule comes from when it is not the student's to change. These two
# outrank the Process scope, so they are also the only policies that can stop
# VS Code's terminal from activating the environment.
IMPOSED_SCOPES = ("MachinePolicy", "UserPolicy")

# What Windows enforces when no scope has been set at all. Taken as read rather
# than asked, because there is no way to ask it of a window that is carrying a
# Process scope of its own.
WINDOWS_DEFAULT = "Restricted"

# The two that stop Activate.ps1 from running at all.
POLICY_TITLES = {"restricted": "PowerShell is not allowed to run scripts",
                 "allsigned": "PowerShell only runs scripts that are signed"}

DRIVE_REMOVABLE, DRIVE_REMOTE = 2, 4


@dataclass
class Finding:
    """One thing looked at: what it is, what was seen, and what to do.

    `fix` is what a stuck student reads: the commands to paste, and at most a
    line saying which to paste. `advice` is the same answer explained, for
    `--verbose` and for the file `--report` writes, where the person reading
    has time to spend and is usually an instructor. A finding with no `fix`
    falls back to its `advice`, so the worst that a missing one costs is the
    long way round rather than nothing at all.
    """

    status: str
    group: str
    title: str
    detail: list[str] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    fix: list[str] = field(default_factory=list)
    # Whether there is any point looking at the rest. Set by the one finding
    # that makes every check after it meaningless: a student who is not in
    # their course folder has nothing there for those checks to look at, and
    # handing them a page about an environment they are standing outside of
    # buries the one line that gets them back to it.
    stop: bool = False
    # What to say when this is the only thing wrong. Having one at all marks a
    # finding as something to be dealt with before the rest of the list means
    # anything: the screen then holds this and nothing else, `fix` when there
    # is a queue behind it and `alone` when there is not. There is a queue
    # behind it more often than not, and "here is one thing to do" is a
    # different message from "here is the first of five".
    alone: list[str] = field(default_factory=list)


@dataclass
class Context:
    """What the checks know about the run, and what they learn for each other."""

    system: str
    cwd: Path
    offline: bool = False
    # `im doctor --ci`: a CI runner has no VS Code, so nothing that asks the
    # editor itself (its extensions, the folders it opened, the user's
    # settings) is looked at. The course folder's own .vscode files still are:
    # they are files in the zip, and CI is where a broken one should be caught.
    ci: bool = False
    # `im doctor --fix`: put back the folder's interpreter entry if it is wrong.
    fix: bool = False
    folder: Path | None = None
    env_python: Path | None = None
    # The uv `im` uses (the installer's copy first), the one a student gets by
    # typing `uv`, and the version of the first. Found once by `uv_check`.
    uv: Path | None = None
    uv_on_path: Path | None = None
    uv_version: tuple[int, int, int] | None = None
    # Where VS Code keeps its user data (settings, profiles). None means the
    # platform's usual place; tests point it somewhere harmless.
    vscode_data: Path | None = None
    # What the folder's settings.json says about the interpreter: "ok",
    # "missing", "changed", or None when it was not read. The user-settings
    # check reads it, because a user-level interpreter choice only matters
    # when the folder's entry is not there to outrank it.
    projects_entry: str | None = None
    # The look at the network, kept because two checks read it. None until it
    # has been taken, which is not the same as taken and found nothing.
    probes: list[probe.Probe] | None = None
    download: probe.Download | None = None
    # The title of the finding that has already explained inspected traffic, so
    # that the next one to want that paragraph points at it instead.
    explained: str | None = None
    # The shell this was typed into. Asking costs a process, several checks
    # want the answer, and "" means it was asked and could not be told.
    shell: str | None = None


def chosen(table: dict[str, str], system: str) -> str:
    """The Windows entry of a two-entry table on Windows, the other one elsewhere."""
    return table["Windows"] if system == "Windows" else table["other"]


# --- small things the checks need ------------------------------------------ #


def run_briefly(command, timeout: float = 20.0) -> str | None:
    """Run something that should answer at once, and give up quietly if it does not."""
    try:
        finished = subprocess.run(
            [str(part) for part in command], capture_output=True, text=True,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if finished.returncode != 0:
        return None
    return finished.stdout


def is_dir(path: Path) -> bool:
    """Whether this is a folder, with "the question timed out" counting as no.

    A path inside OneDrive, iCloud or a network share can answer a question as
    ordinary as this one with an error, or after half a minute, because
    answering it means asking a server. Every look at an unfamiliar folder here
    goes through this.
    """
    try:
        return path.is_dir()
    except OSError:
        return False


def is_file(path: Path) -> bool:
    """The same, for files."""
    try:
        return path.is_file()
    except OSError:
        return False


def under_rosetta() -> bool:
    """Whether this terminal is the Intel one, emulated on an Apple Silicon Mac."""
    if sys.platform != "darwin" or platform.machine() != "x86_64":
        return False
    return (run_briefly(["sysctl", "-n", "sysctl.proc_translated"], 5) or "").strip() == "1"


def long_paths_enabled() -> bool:
    """Whether Windows has been told to allow paths longer than 260 characters."""
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            value, _ = winreg.QueryValueEx(key, "LongPathsEnabled")
    except OSError:
        return False
    return bool(value)


def drive_type(path: Path) -> int | None:
    """What kind of drive a Windows path is on: local, removable or network."""
    try:
        import ctypes
    except ImportError:
        return None
    drive = path.drive
    if not drive:
        return None
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\"))
    except (AttributeError, OSError, ValueError):
        return None


def syncing_desktop(path: Path, home: Path | None = None) -> bool:
    """Whether this path is under a Desktop or Documents that iCloud is syncing.

    macOS does not put those two inside the iCloud folder when it syncs them;
    it leaves them where they were and moves the storage underneath. So the
    path gives nothing away, and the only way to tell is to look for the copy
    iCloud keeps.
    """
    home = home or Path.home()
    cloud = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    for name in ("Desktop", "Documents"):
        try:
            path.relative_to(home / name)
        except ValueError:
            continue
        if is_dir(cloud / name):
            return True
    return False


def run_answer(command, timeout: float = 120.0, env: dict | None = None
               ) -> tuple[int, str] | None:
    """Run something whose exit code is part of the answer, and keep both.

    `run_briefly` throws a failing command's output away, which is right for a
    question like "which version are you" and wrong for `uv sync --check`,
    whose whole answer is in how it failed. None still means it could not be
    run at all.
    """
    try:
        finished = subprocess.run(
            [str(part) for part in command], capture_output=True, text=True,
            timeout=timeout, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return finished.returncode, f"{finished.stdout or ''}\n{finished.stderr or ''}"


def course_folder_here(place: Path) -> bool:
    """Whether this folder is a course folder, asked as cheaply as possible.

    The pyproject.toml has to be read to be sure, because a bare one is far too
    common to mean anything, so the cheap question of whether it exists at all
    comes first.
    """
    return is_file(place / MARKER) and uvenv.is_course_folder(place)


def likely_course_folders(home: Path | None = None, depth: int = 2,
                          budget: int = 800, seconds: float = 5.0,
                          limit: int = 4) -> list[Path]:
    """Folders that look like the course folder, for a student who has lost theirs.

    Told "this is not your course folder", a student's next question is always
    "where is it, then". A bounded look through the few places a download
    actually lands answers it far more often than not, and costs a fraction of
    a second when it does not.

    Bounded twice over, by folders looked at and by the clock, because the
    folders most worth looking in are the synced ones, and a synced folder can
    take a server's worth of time to answer. Coming back with nothing after a
    few seconds is a much better failure than appearing to hang.
    """
    home = Path(home) if home else Path.home()
    deadline = time.monotonic() + seconds

    roots = [home]
    try:
        roots += [p for p in sorted(home.glob("OneDrive*")) if is_dir(p)]
    except OSError:
        pass
    for base in list(roots):
        for name in ("Desktop", "Documents", "Downloads"):
            if is_dir(base / name):
                roots.append(base / name)

    found: list[Path] = []
    seen: set[Path] = set()
    queue = [(root, 0) for root in roots]
    while queue and budget > 0 and time.monotonic() < deadline:
        place, level = queue.pop(0)
        try:
            resolved = place.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        budget -= 1
        try:
            entries = sorted(place.iterdir())
        except OSError:
            continue
        if any(e.name == MARKER for e in entries) and course_folder_here(place):
            found.append(place)
            continue                    # a course folder does not hold another
        if level < depth:
            for entry in entries:
                if entry.name.startswith(".") or entry.name in SKIP_WHEN_LOOKING:
                    continue
                if is_dir(entry):
                    queue.append((entry, level + 1))

    def looks_like_it(place: Path) -> int:
        lowered = place.name.lower()
        return 0 if any(w in lowered for w in ("instructing", "machines", "course")) else 1

    found.sort(key=lambda p: (looks_like_it(p), len(str(p))))
    return found[:limit]


def folder_inside(cwd: Path, depth: int = 2, budget: int = 60) -> Path | None:
    """A course folder sitting just below this one, for a zip unpacked twice over.

    Windows' "Extract all" offers a destination folder named after the zip, and
    the zip already holds a folder of that name, so accepting the default —
    which everybody does — leaves the course folder one level further down than
    anyone expects: instructing-machines inside instructing-machines. What the
    student then opens in VS Code is a folder with nothing in it but another
    folder, and every command they are told to run is run in the wrong one of
    the two, where there is no pyproject.toml and nothing works.

    Nothing is wrong with the copy itself, which is why this is worth telling
    apart from a course folder that is missing: the fix is one `cd` and not a
    download.
    """
    queue = [(cwd, 0)]
    while queue and budget > 0:
        place, level = queue.pop(0)
        budget -= 1
        try:
            entries = sorted(place.iterdir())
        except OSError:
            continue
        if place != cwd and any(e.name == MARKER for e in entries) \
                and course_folder_here(place):
            return place
        if level < depth:
            for entry in entries:
                if entry.name.startswith(".") or entry.name in SKIP_WHEN_LOOKING:
                    continue
                if is_dir(entry):
                    queue.append((entry, level + 1))
    return None


def pixi_era(folder: Path) -> bool:
    """Whether this is a course folder set up for the pixi version of the course.

    Its pixi.toml names the course, or there is a .pixi environment beside one
    of the files only that course folder had. Anything else with a pixi.toml in
    it is somebody's own pixi project, BSF's for one, and none of the course's
    business.
    """
    manifest = folder / PIXI_MANIFEST
    if not is_file(manifest):
        return False
    # Never a git working tree, and the course name alone is not enough: the
    # book's own repository is cloned to ~/instructing-machines and its
    # authoring pixi.toml carries the course name too. retire.py applies the
    # same two rules, so the doctor never sends anyone to retire a folder that
    # retire-pixi would then refuse.
    if os.path.exists(folder / ".git"):
        return False
    course_file = any(is_file(folder / name) for name in PIXI_ERA_FILES)
    try:
        if NAMED_COURSE.search(manifest.read_text(encoding="utf-8", errors="replace")):
            return course_file
    except OSError:
        pass
    return is_dir(folder / PIXI_ENV) and course_file


def pixi_era_folder(cwd: Path) -> Path | None:
    """The pixi-era course folder at or above `cwd`, if that is where this is."""
    try:
        here = cwd.resolve()
    except OSError:
        here = cwd
    for folder in [here, *here.parents]:
        if pixi_era(folder):
            return folder
    return None


def only_thing_in(cwd: Path, entry: Path) -> bool:
    """Whether that folder is all this one holds, ignoring what unpacking leaves."""
    try:
        return not [e for e in cwd.iterdir()
                    if e != entry and e.name != "__MACOSX" and not e.name.startswith(".")]
    except OSError:
        return False


def search_briefly(seconds: float = 4.0) -> list[Path]:
    """`likely_course_folders`, abandoned if it takes longer than it is worth.

    The folders most worth looking in are the synced ones, and a single
    question about a synced folder can block for a long time while it asks a
    server. A deadline the search checks between folders cannot help with
    that, because the search is not running while it waits. So the search goes
    on a thread of its own and the answer is collected when it is ready, or
    given up on when it is not. Coming back with nothing after four seconds is
    a far better failure than appearing to hang.
    """
    answer: list[Path] = []

    def look() -> None:
        try:
            answer.extend(likely_course_folders(seconds=seconds))
        except Exception:               # a guess is never worth an exception
            pass

    worker = threading.Thread(target=look, daemon=True)
    worker.start()
    worker.join(seconds + 1)
    return list(answer)


def parent_name(system: str) -> str | None:
    """The name of the program `im` was started by, or None if it would not say."""
    if system == "Windows":
        said = security.powershell(f"(Get-Process -Id {os.getppid()}).ProcessName", 15)
    else:
        said = run_briefly(["ps", "-o", "comm=", "-p", str(os.getppid())], 5)
    lines = [line.strip() for line in (said or "").splitlines() if line.strip()]
    return (shell_named(lines[0]) or None) if lines else None


def shell_named(value: str | None) -> str:
    """A shell's name out of a path or a process name, however it was written.

    A login shell lists itself as -zsh, macOS answers with a whole path, and
    Windows answers with one that ends in .exe — including $SHELL, which Git
    for Windows sets to the bash.exe inside its own installation. Left on,
    that suffix makes "bash.exe" a shell nothing here has heard of.
    """
    # Split on both separators by hand: a Windows path read on any other
    # system is one long file name to pathlib, and a report is read anywhere.
    name = re.split(r"[\\/]", (value or "").strip().lstrip("-"))[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def shell_of(ctx: Context) -> str | None:
    """The shell this terminal is running, asked once and remembered.

    $SHELL is the login shell, which is a different question with a different
    answer often enough to matter: the terminal VS Code opens, and a student
    who once followed an instruction to use bash, both leave $SHELL naming a
    shell nobody is typing into — and the startup file that has to hold uv's
    PATH line is the one the shell actually running reads.

    So the process that started `im` is asked first, and $SHELL is the fallback
    for when that answer is not a shell at all, which it is not when `im` was
    run through `uvx` or `uv run`, or from inside VS Code. When neither says,
    the answer is that nobody knows: `im` run through `uvx` on Windows is
    started by uv and has no $SHELL to fall back on, and reporting "this
    terminal is running uv" would be a plain untruth on which three fixes then
    depend.
    """
    if ctx.shell is None:
        found = shell_named(parent_name(ctx.system))
        if found not in KNOWN_SHELLS:
            found = shell_named(os.environ.get("SHELL"))
        ctx.shell = found
    return ctx.shell or None


def windows_dialect(ctx: Context) -> str:
    """Which of Windows' three terminals to write the fix commands for.

    They do not share a language. PowerShell's own `Remove-Item Env:X` and
    `Set-ExecutionPolicy` are errors in Command Prompt, and neither `move` nor
    either of those exists in the Git Bash that arrives with Git. A command
    written for the wrong one is a second dead end handed to somebody who is
    already stuck, and it reads to them as the fix being wrong rather than as
    being typed in the wrong window.

    Unknown counts as PowerShell. It is what VS Code opens on Windows, what the
    Start menu offers, and what the course asks students to use, so it is the
    one to be wrong about least often — and `im` run through `uvx` leaves the
    shell unknown while very probably standing in it.
    """
    shell = shell_of(ctx) or ""
    if shell == "cmd":
        return "cmd"
    if shell in STARTUP_FILES or shell in ("tcsh", "csh"):
        return "posix"                          # Git Bash, or an MSYS/Cygwin shell
    return "powershell"


def unset_lines(ctx: Context, names: list[str]) -> list[str]:
    """The commands that clear these variables, in the shell being typed into."""
    dialect = windows_dialect(ctx) if ctx.system == "Windows" else "posix"
    if dialect == "cmd":
        return [f"    set {name}=" for name in names]
    if dialect == "powershell":
        return [f"    Remove-Item Env:{name}" for name in names]
    return [f"    unset {name}" for name in names]


def move_command(ctx: Context, source: Path, target: Path | str) -> str:
    """Moving a folder, in the shell being typed into.

    `move` is Command Prompt's and an alias PowerShell keeps for it; Git Bash
    has neither, and takes a Windows path with drive letter and backslashes
    quite happily as long as the command is `mv`.
    """
    if ctx.system == "Windows" and windows_dialect(ctx) != "posix":
        return f'move "{source}" "{target}"'
    return f'mv "{source}" "{target}"'


def in_powershell(ctx: Context, command: str) -> list[str]:
    """One PowerShell command, written to be pasted where the student is standing.

    From Command Prompt or Git Bash it has to be handed to PowerShell, and the
    line says where it is going so that a student who is about to be told to
    work in PowerShell afterwards can see that this is the same place.

    -NoProfile because the PowerShell this starts would otherwise read the
    student's profile on the way in, and a profile is a script: under the very
    policy being fixed here, the fix prints "running scripts is disabled on
    this system" — the exact sentence it was pasted in to get rid of — and then
    quietly succeeds underneath it. Nobody reads that as having worked.
    """
    if ctx.system != "Windows" or windows_dialect(ctx) == "powershell":
        return [f"    {command}"]
    named = WINDOWS_SHELL_NAMES.get(shell_of(ctx) or "", "this terminal")
    return [f"You are in {named}, and this is PowerShell's own setting, so",
            "hand the command to PowerShell:",
            "",
            f'    powershell -NoProfile -Command "{command}"']


def startup_files(shell: str | None, system: str = "", home: Path | None = None) -> list[Path]:
    """The files that shell reads when it starts, the one to write to first.

    macOS opens bash as a login shell, which reads .bash_profile and stops;
    everywhere else it is .bashrc. Getting that the wrong way round is a line
    added to a file the shell never opens, which looks exactly like having
    done nothing.
    """
    home = home or Path.home()
    shell = (shell or "").lower()
    names = STARTUP_FILES.get(shell, ())
    if shell == "bash" and system != "Darwin":
        names = (".bashrc", ".bash_profile", ".profile")
    base = home
    if shell == "zsh" and os.environ.get("ZDOTDIR"):
        base = Path(os.environ["ZDOTDIR"]).expanduser()
    return [base.joinpath(*name.split("/")) for name in names]


def uv_on_startup(files: list[Path]) -> Path | None:
    """The first of those files that puts uv's own folder on PATH, if any does."""
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if UV_ON_PATH in text.replace("\\", "/"):
            return path
    return None


def path_line(shell: str | None) -> str:
    """The line that puts uv's folder on PATH, written the way that shell writes it."""
    if (shell or "").lower() == "fish":
        return 'fish_add_path "$HOME/.local/bin"'
    return 'export PATH="$HOME/.local/bin:$PATH"'


def tilde(path: Path, home: Path | None = None) -> str:
    """A path in the home folder as a student would type it."""
    home = home or Path.home()
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def append_command(shell: str | None, target: Path) -> str:
    """The one line that adds uv's folder to that shell's PATH for good."""
    return f"echo '{path_line(shell)}' >> {tilde(target)}"


def same_folder(one: Path, other: Path) -> bool:
    """Whether two paths are the same folder, however differently they are written.

    Asking the filesystem is the only answer that survives a symlinked home
    folder or a drive letter in the other case; it only works while both paths
    exist, and when one of them no longer does, the folder has moved, which is
    the answer anyway.
    """
    try:
        return os.path.samefile(one, other)
    except OSError:
        return os.path.normcase(str(one)) == os.path.normcase(str(other))


def program(ctx: Context, path: Path) -> str:
    """A program given by its full path, written to be pasted where the student is.

    PowerShell will not run a quoted path without `&` in front of it, Command
    Prompt has no $HOME, and a Mac student reads ~ more easily than
    /Users/name. Under the home folder it is written relative to it, which is
    also what the chapter does, so the line looks like the one they typed in
    step 5.
    """
    home = Path.home()
    try:
        relative = path.relative_to(home)
    except ValueError:
        relative = None
    if ctx.system == "Windows":
        dialect = windows_dialect(ctx)
        if dialect == "powershell":
            shown = "$HOME\\" + "\\".join(relative.parts) if relative else str(path)
            return f'& "{shown}"'
        if dialect == "cmd":
            shown = "%USERPROFILE%\\" + "\\".join(relative.parts) if relative else str(path)
            return f'"{shown}"'
        shown = "$HOME/" + "/".join(relative.parts) if relative else str(path).replace("\\", "/")
        return f'"{shown}"'
    shown = tilde(path, home)
    return shown if " " not in shown else f'"{path}"'


def uv_typed(ctx: Context) -> str:
    """uv as the student should type it in this terminal.

    Plain `uv` when typing that would run the very uv `im` found. Otherwise its
    full path: either this terminal cannot see uv yet, which is every terminal
    opened before the installer ran, or `uv` here is somebody else's copy,
    which may be too old to read the course folder at all.
    """
    if ctx.uv is None:
        return "uv"
    if ctx.uv_on_path is not None and same_folder(ctx.uv_on_path, ctx.uv):
        return "uv"
    return program(ctx, ctx.uv)


def folder_typed(ctx: Context, folder: Path) -> str:
    """The course folder as an argument, quoted only when it has to be."""
    if ctx.system != "Windows":
        shown = tilde(folder)
        return shown if " " not in shown else f'"{folder}"'
    return f'"{folder}"' if " " in str(folder) else str(folder)


def sync_command(ctx: Context) -> str:
    """The command that builds the course environment, exactly as the chapter's step 5.

    `--directory` rather than a `cd` first, so that it works from wherever the
    student is standing, and so that it reads the folder's own [tool.uv]
    settings: the certificates, the Python, the version of uv it needs.
    """
    folder = ctx.folder or Path(chosen(HOME_FOLDER, ctx.system)).expanduser()
    return f"{uv_typed(ctx)} sync --directory {folder_typed(ctx, folder)}"


def delete_venv_command(ctx: Context) -> str:
    """Deleting the course environment, in the shell being typed into."""
    folder = ctx.folder or Path(chosen(HOME_FOLDER, ctx.system)).expanduser()
    venv = uvenv.venv_dir(folder)
    if ctx.system == "Windows":
        dialect = windows_dialect(ctx)
        if dialect == "powershell":
            return f'Remove-Item -Recurse -Force "{venv}"'
        if dialect == "cmd":
            return f'rmdir /s /q "{venv}"'
        return f'rm -rf "{str(venv).replace(chr(92), "/")}"'
    shown = tilde(venv)
    return f"rm -rf {shown}" if " " not in shown else f'rm -rf "{venv}"'


def rebuild_lines(ctx: Context) -> list[str]:
    """Throwing the environment away and building it again, as two pasteable lines.

    The environment holds none of the student's own work, so this is always
    safe, and it is the one repair that works whatever went wrong inside it:
    uv builds a fresh one from uv.lock, mostly out of its cache.
    """
    return [f"    {delete_venv_command(ctx)}", f"    {sync_command(ctx)}"]


def shadowing_source(path: Path) -> tuple[str, str] | None:
    """Where a uv on PATH probably came from, and the command that removes it.

    Read off the path alone, which is enough for the handful of ways a second
    uv usually arrives. Each of these was installed on purpose by someone, so
    the advice offers the removal rather than insisting on it.
    """
    lowered = str(path).lower().replace("\\", "/")
    if "/.pixi/" in lowered:
        return "pixi global", "pixi global uninstall uv"
    if "homebrew" in lowered or "/cellar/" in lowered or lowered.startswith("/usr/local/bin/"):
        return "Homebrew", "brew uninstall uv"
    if "/.cargo/" in lowered:
        return "cargo", "cargo uninstall uv"
    if "winget" in lowered:
        return "winget", "winget uninstall --id astral-sh.uv"
    if "conda" in lowered:
        return "conda", "conda remove uv"
    if "site-packages" in lowered or "/scripts/" in lowered or "/python" in lowered:
        return "pip", "pip uninstall uv"
    return None


@dataclass
class Policy:
    """What PowerShell allows, and whether it will still allow it tomorrow."""

    effective: str              # what this window is enforcing
    scope: str | None           # the scope that decides that, where one is set
    lasting: str                # what a window opened later would enforce
    lasting_scope: str | None   # and the scope that would decide that


def execution_policy() -> Policy | None:
    """What PowerShell allows scripts to do, where it comes from, and how long.

    The scope matters as much as the answer, twice over. A policy a student
    set, or one Windows came with, is theirs to change in a single command; one
    arriving through MachinePolicy or UserPolicy is the university's, and
    telling them to run Set-ExecutionPolicy against that wastes the one thing
    they will try.

    And a policy in the Process scope is the one `powershell -ExecutionPolicy
    Bypass` puts there, which lasts exactly as long as the window it was typed
    in. Reading only what is in force here would tell a student who has just
    been given that very advice that all is well — truthfully, in the window
    they are standing in, and uselessly, because every window they open
    tomorrow will refuse a script again.
    """
    output = security.powershell(POLICY_QUERY)
    if output is None:
        return None
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return None
    scopes = {}
    for line in lines[1:]:
        scope, _, value = line.partition("=")
        scopes[scope.strip()] = value.strip()

    def decided_by(considering) -> tuple[str, str] | None:
        for scope in considering:
            value = scopes.get(scope, "")
            if value and value.lower() != "undefined":
                return value, scope
        return None

    here = decided_by(POLICY_SCOPES)
    outlasting = decided_by([s for s in POLICY_SCOPES if s != TEMPORARY_SCOPE])
    if outlasting is not None:
        lasting, lasting_scope = outlasting
    elif scopes.get(TEMPORARY_SCOPE, "Undefined").lower() == "undefined":
        # Nothing is set anywhere, so what is in force is the default itself.
        lasting, lasting_scope = lines[0], None
    else:
        lasting, lasting_scope = WINDOWS_DEFAULT, None
    return Policy(lines[0], here[1] if here else None, lasting, lasting_scope)


def venv_config(venv: Path) -> dict[str, str]:
    """What pyvenv.cfg says, key by key, or nothing when it cannot be read.

    uv writes `home` (the folder of the Python the environment runs on),
    `version_info`, `uv` (its own version, which is how an environment uv made
    is told from one `python -m venv` made) and `prompt`.
    """
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found = {}
    for line in text.splitlines():
        key, equals, value = line.partition("=")
        if equals:
            found[key.strip().lower()] = value.strip()
    return found


def uv_managed(home: Path, environ=None) -> bool:
    """Whether a Python's folder is one uv installed.

    uv keeps the Pythons it installs in a folder of its own, ~/.local/share/uv/
    python on a Mac and %APPDATA%\\uv\\python on Windows, unless
    UV_PYTHON_INSTALL_DIR moves it. Either way the path says so.
    """
    environ = os.environ if environ is None else environ
    moved = environ.get("UV_PYTHON_INSTALL_DIR")
    if moved and within(home, Path(moved)):
        return True
    parts = [part.lower() for part in home.parts]
    return any(first == "uv" and second == "python"
               for first, second in zip(parts, parts[1:]))


# The end of a console script from uv releases before the target moved into
# the .exe's resources: the target's path, its length as four bytes, and one of
# these two.
TRAMPOLINE_MAGIC = (b"UVPY", b"UVSC")

# A Windows Python's path, inside the bytes of an .exe. Current uv keeps it as
# UTF-8 in a resource of its own (`UV_PYTHON_PATH`, of type RT_RCDATA), with no
# marker beside it. Looking for the shape of the path itself works for that, and
# for whatever uv does next, as long as it keeps writing the path down.
WINDOWS_PYTHON = re.compile(
    rb"(?:[A-Za-z]:[\\/]|\\\\)[^\x00-\x1f\"<>|*?]{0,400}?[\\/]pythonw?\.exe", re.IGNORECASE)


def trampoline_target(data: bytes, where: Path) -> Path | None:
    """The Python a Windows console script made by uv starts, read out of the .exe.

    Best effort, and None rather than a guess when the file does not say. A
    path that is not absolute is taken relative to the script's own folder,
    which is how the launcher itself would read it.
    """
    found: str | None = None
    if data[-4:] in TRAMPOLINE_MAGIC and len(data) > 8:
        length = int.from_bytes(data[-8:-4], "little")
        if 0 < length < min(len(data) - 8, 32768):
            try:
                found = data[-8 - length:-8].decode("utf-8")
            except UnicodeDecodeError:
                found = None
    if found is None:
        matches = WINDOWS_PYTHON.findall(data)
        if matches:
            try:
                found = matches[-1].decode("utf-8")
            except UnicodeDecodeError:
                return None
    if not found:
        return None
    target = Path(found)
    windows_absolute = re.match(r"^(?:[A-Za-z]:[\\/]|\\\\)", found) is not None
    return target if target.is_absolute() or windows_absolute else where / target


# A shebang too long, or with a space in it, cannot be a plain `#!` line, so uv
# writes a two-line trick instead: `#!/bin/sh` and then a line in which the
# shell sees `exec '<python>' "$0" "$@"` and Python sees a string.
SH_EXEC = re.compile(r"""^'''exec' '(.+?)' "\$0" "\$@"\s*$""", re.MULTILINE)


def script_target(script: Path) -> Path | None:
    """The Python a console script in .venv starts, as written into the script."""
    try:
        with script.open("rb") as handle:
            data = handle.read(16 * 1024 * 1024)
    except OSError:
        return None
    if data.startswith(b"#!"):
        text = data[:2048].decode("utf-8", "replace")
        first = text.splitlines()[0][2:].strip()
        if first in ("/bin/sh", "/usr/bin/env sh") or first.endswith("/sh"):
            wrapped = SH_EXEC.search(text)
            return Path(wrapped.group(1)) if wrapped else None
        return Path(first.strip('"')) if first else None
    if data[:2] == b"MZ":
        return trampoline_target(data, script.parent)
    return None


# Console scripts every course environment has, asked in this order. `im` is
# first because it is the one a student types; the others are there for a
# folder whose `im` has gone missing.
SCRIPTS = ("im", "jupyter", "pytest", "ipython")


def built_where(folder: Path, windows: bool) -> tuple[Path, Path] | None:
    """The .venv a console script was written for, and the script that says so.

    A virtual environment is not portable: every command installed into it
    names the environment's Python by its whole path. That path is the one
    record of where the environment was built which survives a move, and it is
    read here rather than pyvenv.cfg's `home`, which names the uv-managed
    Python somewhere else entirely and so stays right however far the course
    folder travels.
    """
    for name in SCRIPTS:
        script = uvenv.venv_script(folder, name, windows=windows)
        if not is_file(script):
            continue
        target = script_target(script)
        if target is None:
            continue
        parent = target.parent
        if parent.name.lower() not in ("bin", "scripts"):
            continue
        return parent.parent, script
    return None


# What the two checks that care about the network make of it between them.
CLEAR = "clear"       # uv's downloads arrive, signed by authorities uv trusts
TROUBLE = "trouble"   # something is refusing them, blocking them, or losing them
UNSEEN = "unseen"     # nobody looked, so neither of those can be claimed


def looked_at_the_network(ctx: Context):
    """The one look at the network, taken once and read by two checks.

    The security check cannot say whether what is installed is in the way until
    somebody has looked, and the internet check has to look anyway. Asking
    twice would both double the slowest part of the command and leave two
    answers free to disagree with each other.
    """
    if ctx.probes is None:
        if ctx.offline:
            ctx.probes, ctx.download = [], probe.Download(probe.NOT_TRIED)
        else:
            hosts = list(probe.HOSTS)
            site = urllib.parse.urlsplit(base_url()).hostname
            if site:
                hosts.append(site)
            ctx.probes = probe.probe_all(hosts)
            # If not one host answered there is nothing for uv to download
            # from either, and asking it anyway costs a retry and most of a
            # minute to be told what is already on the screen.
            silent = all(result.outcome in (probe.UNRESOLVED, probe.UNREACHABLE)
                         for result in ctx.probes)
            old = ctx.uv_version is not None and not uvenv.recent_enough(ctx.uv_version)
            flag = probe.OLD_SYSTEM_CERTS if old else probe.SYSTEM_CERTS
            ctx.download = (probe.Download(probe.NOT_TRIED) if silent or ctx.uv is None
                            else probe.uv_download(ctx.uv, sys.executable,
                                                   system_certs=flag))
    return ctx.probes, ctx.download


def network_verdict(probes, download) -> str:
    """Whether anything is standing between uv and the internet.

    Being installed is not evidence of anything. Most laptops in a lecture
    theatre carry security software and most of them build the course
    environment without it ever mattering, so what turns "you have
    Bitdefender" into something worth doing is a download of uv's own that
    is refused or does not arrive, or a host that never answers.

    A certificate signed by an antivirus is no longer that evidence on its
    own. uv trusts the operating system's list, and an antivirus that signs
    traffic installs itself into exactly that list, so when uv's own download
    went through, interception is reported by the internet check and not
    counted against the security software here.
    """
    # A machine with no connection at all says nothing about what would happen
    # to a connection it had, and blaming the antivirus for switched-off wifi
    # is exactly the kind of confident wrong answer this is trying to avoid.
    if probes and all(result.outcome in (probe.UNRESOLVED, probe.UNREACHABLE)
                      for result in probes):
        return UNSEEN

    blocked = any(result.outcome in (probe.UNRESOLVED, probe.UNREACHABLE)
                  for result in probes)
    if download.ok:
        # uv got through, which settles the certificate question in uv's own
        # terms. A host that never answered is still worth asking about.
        return TROUBLE if blocked else CLEAR
    if download.failed or any(not result.ok for result in probes):
        return TROUBLE
    return CLEAR if probes else UNSEEN


def interception_title(vendors) -> str:
    """The line the internet check prints when a certificate names a product.

    Known here as well as there because a check that decides not to explain
    something has to be able to say where the explanation went instead.
    """
    return f"{' and '.join(vendors)} is opening encrypted downloads on the way in"


def scanning_briefly(products) -> list[str]:
    """The same job of work, as the three lines somebody will actually do."""
    named = products[0] if len(products) == 1 else "your antivirus"
    return [f"In {named}, turn off HTTPS or SSL scanning (also called encrypted",
            "connection scanning, web shield or web protection). Or pause",
            "protection for ten minutes, run `uv sync` again, and turn it back on."]


def scanning_advice(ctx: Context, products, title: str) -> list[str]:
    """The paragraph that explains inspected traffic, named after what is here.

    Written out once per run and pointed at after that. The security check and
    the internet checks reach this advice from different evidence and are
    frequently both right at the same time, and a student who meets the same
    twenty lines twice in one numbered list learns nothing the second time.

    Which of them writes it out is settled by `ctx.explained`, holding the
    title of the finding it belongs to. A check that knows another finding will
    make the point better can name that one there before asking for its own
    advice, and gets the pointer instead.
    """
    named = " and ".join(products) if products else "your antivirus"
    if ctx.explained and ctx.explained != title:
        return textwrap.wrap(f'This is the same thing as "{ctx.explained}" in this '
                             "list, and what to change is listed there.", 70)
    ctx.explained = title
    return [
        "Security software that inspects encrypted traffic opens each connection",
        "to read what is inside and signs it again with a certificate of its own.",
        "uv is set up to accept that: it trusts the same list of authorities as",
        "your browser, and the product added itself to that list when it was",
        "installed. When uv refuses it anyway, the product's certificate usually",
        "never made it into the list, or the command was a `uvx` one typed",
        "without --system-certs. The same software can also lock or quarantine",
        "files while uv is unpacking them, which is why a failing install can",
        "fail somewhere different every time.",
        "",
        f"If `uv sync` is failing, in {named}:",
        "",
        "  - add your course folder, and uv, to whatever it calls exclusions,",
        "    exceptions or allowed apps",
        "  - turn off HTTPS or SSL scanning (also called encrypted connection",
        "    scanning, web shield, web protection or network protection)",
        "  - or pause protection for ten minutes, run this, and turn it back on",
        "    afterwards:",
        "",
        f"    {sync_command(ctx)}",
    ]


def diagnose_lines(ctx: Context) -> list[str]:
    """The last resort, for a download problem nobody here could name.

    The course folder's diagnosis script needs no Python and no uv download,
    and writes down the certificate issuer of each host as the operating system
    sees it, which names an intercepting product when this cannot.
    """
    return ["",
            "If none of that helps, run the diagnosis script in the course folder",
            "and send the report it writes to your instructor:",
            "",
            f"    {chosen(DIAGNOSE, ctx.system)}"]


def read_settings(path: Path):
    """A VS Code settings file as a dictionary, or an error message saying why not.

    The files are JSON with comments and trailing commas, which json.loads will
    not read, so they go through the same reader `im update` edits them with.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return None, str(error)
    try:
        return editor.parse(text), None
    except ValueError as error:
        return None, str(error)


# --- the checks themselves -------------------------------------------------- #

def machine_check(ctx: Context) -> Finding:
    """Which operating system this is, and which Python is running the command."""
    detail = [f"Python {platform.python_version()} at {sys.executable}"]

    if ctx.system == "Darwin":
        title = f"macOS {platform.mac_ver()[0] or 'unknown'} on {platform.machine()}"
        if under_rosetta():
            return Finding(WARN, MACHINE, title, detail, [
                "This terminal is the Intel one, being emulated on an Apple Silicon",
                "Mac. uv believes it is on an Intel Mac and installs the Intel",
                "build of Python and of everything else, which is slower and",
                "occasionally incomplete.",
                "",
                "Find Terminal (or VS Code) in Applications, right-click it, choose",
                "Get Info and untick 'Open using Rosetta'. Quit it, open it again,",
                "and build the environment again in the new window:",
                "",
                f"    rm -rf {HOME_FOLDER['other']}/.venv",
                f"    uv sync --directory {HOME_FOLDER['other']}",
            ], fix=[
                "Applications -> right-click Terminal (or VS Code) -> Get Info,",
                "untick 'Open using Rosetta', quit it and open it again. Then:",
                "",
                f"    rm -rf {HOME_FOLDER['other']}/.venv",
                f"    uv sync --directory {HOME_FOLDER['other']}",
            ])
        return Finding(OK, MACHINE, title, detail)

    if ctx.system == "Windows":
        release, version = platform.win32_ver()[:2]
        title = f"Windows {release} {version} on {platform.machine()}".replace("  ", " ")
        return Finding(OK, MACHINE, title, detail)

    return Finding(WARN, MACHINE,
                   f"{platform.system()} {platform.release()} on {platform.machine()}",
                   detail, [
                       "The course is taught on macOS and Windows, and this is neither,",
                       "so the checks below know less about this machine than they",
                       "would about one of those. Everything may well be fine. Bring",
                       "anything that looks odd to class.",
                   ], fix=["Nothing to do. The course is taught on macOS and Windows, so",
                          "these checks know less about this machine than about one of",
                          "those."])


def version_check(ctx: Context) -> Finding:
    """Which `im` this is, how it got onto the machine, and whether it is current.

    Only ever the answer already remembered from an earlier run, never a fresh
    question: the command has one deliberate reason to touch the network and
    this is not it, and by the time the checks run `im doctor` has asked
    already.
    """
    install = release.describe()
    detail = [f"{install.described}, in {install.prefix}"]
    available = release.known_latest()

    if release.newer(available, install.version):
        advice = ["A fix to `im` itself reaches you through a release, and this",
                  "one has not arrived here yet."]
        prepared = release.upgrade_command(install)
        if prepared is None:
            advice.append(f"This copy is {install.described}, which cannot be upgraded")
            advice.append("from here. Please bring that to class.")
        else:
            advice += ["", "Upgrade it with:", ""]
            advice += [f"    {line}" for line in release.as_typed(prepared)]
        short = ["Bring this line to class: `im` cannot upgrade itself here."] \
            if prepared is None else [f"    {line}" for line in release.as_typed(prepared)]
        return Finding(WARN, TOOL, f"im {install.version}, and {available} is out",
                       detail, advice, fix=short)

    if install.kind == release.SOURCE:
        return Finding(WARN, TOOL, f"im {install.version}, run from a checkout", detail, [
            "The code being run is not the code that was installed, so nothing",
            "would change if it were upgraded. That is right for whoever is",
            "working on `im` and wrong for a student.",
        ], fix=["Nothing to do, unless you are a student, in which case bring",
               "this line to class."])

    return Finding(OK, TOOL, f"im {install.version}", detail)


def folder_check(ctx: Context) -> Finding:
    """Whether this is the course folder, and where it is instead if it is not."""
    try:
        ctx.folder = course_folder(ctx.cwd)
    except CourseFolderNotFound:
        ctx.folder = None

    # IM_COURSE_FOLDER is taken at its word by course_folder, so a pixi-era
    # folder named there arrives here looking like a course folder.
    if ctx.folder is not None and not uvenv.is_course_folder(ctx.folder) \
            and pixi_era(ctx.folder):
        old, ctx.folder = ctx.folder, None
        return pixi_era_finding(ctx, old)

    if ctx.folder is not None:
        return Finding(OK, FOLDER, str(ctx.folder))

    # Before looking anywhere else: a student standing in their course folder
    # from last year, or from before the move to uv, is standing in a course
    # folder, just not one this `im` can do anything with.
    old = pixi_era_folder(ctx.cwd)
    if old is not None:
        return pixi_era_finding(ctx, old)

    inside = folder_inside(ctx.cwd)
    if inside is not None:
        return nested_finding(ctx, inside)

    advice = [
        f"Nothing here, and nothing in any folder above it, has a {MARKER} naming",
        f"{uvenv.COURSE_NAME} in it. `im get` and `im update` have nowhere to put",
        "anything from here, and none of the checks after this one have anything",
        "to look at, which is why they were not run.",
        "",
    ]
    # Where it probably is, since "where is it, then" is the next question. One
    # guess and not four: a list to choose from is a decision to make, and a
    # student who is lost enough to be here has had enough of those.
    guesses = search_briefly()
    short = ["Please navigate to your instructing-machines folder using the cd",
             "command, and run `im doctor` again once you are there."]
    if guesses:
        advice.append("Your course folder looks like it is one of these. Change into")
        advice.append("it and run `im doctor` again:")
        advice.append("")
        advice.extend(f'    cd "{guess}"' for guess in guesses)
        short = ["Please navigate to your instructing-machines folder, and run",
                 "`im doctor` again once you are there:",
                 "", f'    cd "{guesses[0]}"', "    im doctor"]
    else:
        advice.append("Open your course folder in VS Code and use the terminal there")
        advice.append("(Terminal -> New Terminal). It always starts in the right place.")
    return Finding(FAIL, FOLDER, "You are not in your course folder",
                   [f"You are in {ctx.cwd}"], advice, fix=short, stop=True)


def pixi_era_finding(ctx: Context, old: Path) -> Finding:
    """What to say to someone standing in a course folder from the pixi years.

    One finding and nothing after it. Every check that follows would be about
    an environment this folder does not have, and each of them would be right
    and none of them would help: the answer is a fresh course folder, not a
    repair of this one.
    """
    return Finding(FAIL, FOLDER, "This course folder is from the old, pixi version of the course",
                   [str(old)], [
                       "The course used to build its environment with pixi, and this",
                       "folder was set up that way. It now uses uv, which needs a fresh",
                       "course folder; converting this one in place is not supported.",
                       "",
                       "Follow \"Getting set up\" in the book from the start: download the",
                       "new course folder, install uv, and build the environment. Then",
                       "remove what the pixi version left behind, on this machine and in",
                       "this folder, with:",
                       "",
                       f"    {RETIRE_PIXI}",
                       "",
                       "It lists what it will remove and asks first. Your notebooks and",
                       "week folders are never touched; copy them across into the new",
                       "folder yourself.",
                   ], fix=["This folder belongs to the old version of the course, which used",
                           "pixi. Set up a new course folder by following \"Getting set up\"",
                           "in the book, then clean up the old one with:",
                           "",
                           f"    {RETIRE_PIXI}"], stop=True)


def nested_finding(ctx: Context, inside: Path) -> Finding:
    """What to say to someone standing one folder above their own course folder."""
    windows = ctx.system == "Windows"
    separator, browser = ("\\", "File Explorer") if windows else ("/", "Finder")
    doubled = inside.parent == ctx.cwd and inside.name == ctx.cwd.name
    alone = inside.parent == ctx.cwd and only_thing_in(ctx.cwd, inside)

    detail = [f"You are in {ctx.cwd}", f"and your course folder is {inside}"]
    if alone:
        detail.append("which is the only thing in it")

    advice = []
    if doubled:
        advice += [
            "The zip was unpacked into a new folder named after itself, and it",
            "already held a folder of that name, so everything ended up one level",
            f"further down than it looks: {ctx.cwd.name}{separator}{inside.name}.",
        ]
        if windows:
            advice.append('That is what the "Extract all" button offers by default.')
        advice.append("")
    advice += [
        "Nothing is broken and nothing needs downloading again. The folder you",
        "are in is not the one your work is in; the one inside it is.",
        "",
        "Change into it, and run this again from there:",
        "",
        f'    cd "{inside}"',
        "    im doctor",
        "",
        "In VS Code, File -> Open Folder and pick that one, so that the terminal",
        "it opens starts in the right place every time.",
    ]
    if doubled and alone:
        advice += [
            "",
            f"If the extra folder is confusing, drag the inner one out in {browser} to",
            "where the outer one is, and delete the empty one left behind.",
        ]
    return Finding(FAIL, FOLDER, "Your course folder is the one inside this one",
                   detail, advice, stop=True,
                   fix=["Please navigate to your instructing-machines folder, and run",
                        "`im doctor` again once you are there:", "",
                        f'    cd "{inside}"',
                        "    im doctor"])


def leftovers_check(ctx: Context) -> Finding | None:
    """Whether the pixi version of the course has left files in this uv folder.

    It happens when a new course folder is unpacked on top of an old one rather
    than beside it. Harmless to uv, which never reads them, and not to VS Code,
    whose extensions see a pixi.toml and a .pixi environment and offer them.
    """
    if ctx.folder is None:
        return None
    left = [name for name in (PIXI_MANIFEST, "pixi.lock", PIXI_ENV, ".pin_pixi_path.py")
            if (ctx.folder / name).exists()]
    if not left:
        return None
    return Finding(WARN, FOLDER, "Files from the old, pixi version of the course are still here",
                   left, [
                       "These belong to the version of the course that used pixi. uv does",
                       "not read them, but VS Code sees them and may offer the old pixi",
                       "environment as a Python to use. This removes them, and what the",
                       "pixi version left elsewhere on the machine, after listing it all",
                       "and asking:",
                       "",
                       f"    {RETIRE_PIXI}",
                   ], fix=[f"    {RETIRE_PIXI}"])


def cloud_finding(ctx: Context, path: Path) -> Finding | None:
    """Whether the course folder is inside something that syncs it to the cloud."""
    parts = [part.lower() for part in path.parts]
    service = None
    for name, fragments in CLOUD_FOLDERS:
        if any(fragment in part for part in parts for fragment in fragments):
            service = name
            break
    if service is None and ctx.system == "Darwin" and syncing_desktop(path):
        service = "iCloud Drive"
    if service is None:
        return None

    elsewhere = Path(chosen(HOME_FOLDER, ctx.system)).expanduser()
    move = move_command(ctx, path, elsewhere)
    moved = Context(system=ctx.system, cwd=ctx.cwd, folder=elsewhere, shell=ctx.shell,
                    uv=ctx.uv, uv_on_path=ctx.uv_on_path)
    return Finding(WARN, FOLDER, f"Your course folder is inside {service}", [str(path)], [
        "The course environment in .venv is thousands of small files, and a",
        "folder that syncs will try to upload every one of them. That fills up",
        f"{service}, makes everything slow, and now and then holds a file open at",
        "the moment uv is writing it — which is why a build can fail differently",
        "each time it is run. OneDrive also replaces files it has uploaded with",
        "placeholders, and a Python that is a placeholder does not start.",
        "",
        "Move the whole course folder somewhere that does not sync, then build",
        "the environment again in its new home. Close VS Code first:",
        "",
        f"    {move}",
        *rebuild_lines(moved),
    ], fix=["Close VS Code, move the folder somewhere that does not sync, and",
            "build the environment again there:",
            "",
            f"    {move}",
            *rebuild_lines(moved)])


def letters_finding(ctx: Context, path: Path) -> Finding | None:
    """Whether the path has letters in it that some of the tools underneath mishandle."""
    odd = sorted({character for character in str(path) if ord(character) > 127})
    if not odd:
        return None
    elsewhere = chosen(HOME_FOLDER, ctx.system)
    if ctx.system != "Windows":
        elsewhere = "/Users/Shared/instructing-machines"
    move = move_command(ctx, path, elsewhere)
    return Finding(WARN, FOLDER, "The path has letters in it that some tools mishandle",
                   [str(path), "The letters are: " + " ".join(odd)], [
                       "Some of the tools underneath Python and Jupyter still assume plain",
                       "English letters in a path. This one has " + " ".join(odd) + " in it,",
                       "usually because the user name does. Most of the time it works;",
                       "when it does not, the error says nothing about letters at all.",
                       "",
                       "If things keep failing, move the course folder somewhere plainer,",
                       "and then delete its .venv folder and build it again:",
                       "",
                       f"    {move}",
                   ], fix=["Nothing to do unless something keeps failing. If it does, move",
                           "the course folder somewhere with plain English letters in the",
                           "path, and build the environment again there:",
                           "",
                           f"    {move}"])


def length_finding(ctx: Context, path: Path) -> Finding | None:
    """Whether Windows will run out of path before Python runs out of folders.

    Windows only. A Mac has no such limit, and the length of a path there costs
    nothing but typing.
    """
    if ctx.system != "Windows":
        return None
    length = len(str(path))
    enabled = long_paths_enabled()
    if length <= LONG_PATH:
        return None
    status = FAIL if length > TOO_LONG_PATH and not enabled else WARN

    target = chosen(HOME_FOLDER, "Windows")
    move = move_command(ctx, path, target)
    moved = Context(system=ctx.system, cwd=ctx.cwd, folder=Path(target), shell=ctx.shell,
                    uv=ctx.uv, uv_on_path=ctx.uv_on_path)
    return Finding(status, FOLDER, "The path to your course folder is long",
                   [f"{length} characters: {path}",
                    f"Long path support is {'on' if enabled else 'off'}"], [
                       "Unless it is told otherwise, Windows refuses to open a file whose",
                       "whole path is longer than 260 characters. The course environment",
                       "buries files well over a hundred characters deep inside .venv, and",
                       f"this folder is already {length} characters in. The chapter puts the",
                       f"course folder at {target}, which is {len(target)}.",
                       "",
                       "Close VS Code, move the course folder there, and build the",
                       "environment again:",
                       "",
                       f"    {move}",
                       *rebuild_lines(moved),
                   ], fix=["Close VS Code, move the course folder near the top of the drive,",
                           "and build the environment again there:",
                           "",
                           f"    {move}",
                           *rebuild_lines(moved)])


def drive_finding(ctx: Context, path: Path) -> Finding | None:
    """Whether the course folder is on a drive the environment should not be built on."""
    if ctx.system != "Windows":
        return None
    if str(path).startswith("\\\\"):
        kind = "a network share"
    else:
        types = {DRIVE_REMOTE: "a network drive", DRIVE_REMOVABLE: "a removable drive"}
        kind = types.get(drive_type(path))
    if kind is None:
        return None
    return Finding(WARN, FOLDER, f"Your course folder is on {kind}", [str(path)], [
        f"The course environment is very many small files, and {kind} is slow",
        "enough at that to look like a hang, and it disappears when the drive",
        "does. Copy the course folder onto this computer's own disk, to",
        f"{HOME_FOLDER['Windows']}, and build the environment there.",
    ], fix=["Copy the course folder onto this computer's own disk, to",
            f"{HOME_FOLDER['Windows']}, and build the environment there."])


def path_checks(ctx: Context) -> list[Finding]:
    """The ways a perfectly ordinary-looking folder path breaks the environment."""
    if ctx.folder is None:
        return []
    found = [finding for finding in (
        cloud_finding(ctx, ctx.folder),
        letters_finding(ctx, ctx.folder),
        length_finding(ctx, ctx.folder),
        drive_finding(ctx, ctx.folder),
    ) if finding is not None]
    if found:
        return found
    return [Finding(OK, FOLDER, "Its path has nothing in it that trips anything up")]


def writable_check(ctx: Context) -> Finding | None:
    """Whether a file can actually be created in the course folder."""
    if ctx.folder is None:
        return None
    probe_file = ctx.folder / ".im-doctor-write-test"
    try:
        probe_file.write_text("checking", encoding="utf-8")
    except OSError as error:
        if ctx.system == "Windows":
            short = [
                "Windows Security -> Virus & threat protection -> Ransomware",
                "protection -> Allow an app through controlled folder access, and",
                "add uv. Or move the course folder to C:\\instructing-machines.",
            ]
            advice = [
                "Something is refusing writes into this folder. On Windows that is",
                "almost always one of two things:",
                "",
                "  - Controlled folder access, which protects Documents and Desktop.",
                "    Windows Security -> Virus & threat protection -> Ransomware",
                "    protection -> Allow an app through controlled folder access.",
                "  - Third-party antivirus with the folder under protection.",
                "",
                "Failing that, move the course folder to C:\\instructing-machines,",
                "where the chapter puts it.",
            ]
        else:
            short = [
                "System Settings -> Privacy & Security -> Files and Folders, and",
                "give Terminal (or VS Code) access to the folder it is in. Or move",
                "the course folder into your home folder.",
            ]
            advice = [
                "Something is refusing writes into this folder. On a Mac that is",
                "usually the privacy permission for the app you are typing in:",
                "System Settings -> Privacy & Security -> Files and Folders, and",
                "give Terminal (or VS Code) access to the folder it is in.",
                "",
                "Failing that, move the course folder into your home folder.",
            ]
        return Finding(FAIL, FOLDER, "Nothing can be written into your course folder",
                       [str(error)], advice, fix=short)
    finally:
        try:
            probe_file.unlink()
        except OSError:
            pass
    return Finding(OK, FOLDER, "It can be written to")


def disk_check(ctx: Context) -> Finding | None:
    """Whether there is room for an environment that is measured in gigabytes."""
    place = ctx.folder or ctx.cwd
    try:
        usage = shutil.disk_usage(place)
    except OSError as error:
        return Finding(WARN, FOLDER, "Could not work out how much disk space is left",
                       [str(error)])
    free = usage.free / 1_000_000_000
    detail = [f"{free:.1f} GB free of {usage.total / 1_000_000_000:.0f} GB"]
    room = [
        "The course environment is a gigabyte or two on its own, and uv keeps a",
        "download cache in your home folder that is about as much again. Empty",
        "the Downloads folder and the Trash. `uv cache prune` shrinks uv's cache",
        "without breaking anything.",
    ]
    briefly = ["Empty the Downloads folder and the Trash. The environment needs a",
               "gigabyte or two, and uv's download cache about as much again."]
    if free < 3:
        return Finding(FAIL, FOLDER, "There is not enough disk space left", detail,
                       room, fix=briefly)
    if free < 8:
        return Finding(WARN, FOLDER, "Disk space is getting tight", detail,
                       room, fix=briefly)
    return Finding(OK, FOLDER, "There is room for the environment", detail)


def uv_check(ctx: Context) -> list[Finding]:
    """Whether uv is installed, recent enough, and the one a student gets by typing `uv`.

    The installer's copy is the one `im` uses, and it is looked for where the
    installer puts it before PATH is asked, because a terminal opened before the
    installer ran has uv on disk and not on PATH. A second uv earlier on PATH,
    from Homebrew or pip or an old `pixi global install uv`, is the one a
    student gets when they type `uv` themselves, and it may be too old to read
    the course folder's settings at all.
    """
    installed = uvenv.uv_locations()
    ctx.uv_on_path = uvenv.uv_on_path()
    ctx.uv = installed[0] if installed else ctx.uv_on_path
    install = chosen(UV_INSTALL, ctx.system)

    if ctx.uv is None:
        return [Finding(FAIL, UV, "uv is not installed", [], [
            "uv is what builds the course environment, and what `im update` uses",
            "to bring it up to date, so nothing else can be repaired until it is",
            "there. Install it with:",
            "",
            f"    {install}",
            "",
            "Then build the environment, in the same window:",
            "",
            f"    {sync_command(ctx)}",
        ], fix=["Install it, then close this terminal and open a new one:",
                "",
                f"    {install}"])]

    findings: list[Finding] = []
    ctx.uv_version = uvenv.uv_version(ctx.uv)
    shown = ".".join(str(part) for part in ctx.uv_version) if ctx.uv_version else None
    if ctx.uv_version is None:
        findings.append(Finding(WARN, UV, "uv is installed, but would not say which version it is",
                                [str(ctx.uv)], [
                                    "Asking `uv --version` got no answer. On Windows that is",
                                    "usually antivirus or Smart App Control holding the file",
                                    "back; elsewhere a damaged download. Installing it again",
                                    "replaces it:",
                                    "",
                                    f"    {install}",
                                ], fix=["Install it again, which replaces it:", "",
                                        f"    {install}"]))
    elif not uvenv.recent_enough(ctx.uv_version):
        needed = ".".join(str(part) for part in uvenv.MIN_UV)
        upgrade = (f"{program(ctx, ctx.uv)} self update" if installed else install)
        findings.append(Finding(FAIL, UV, f"uv {shown} is too old for the course folder",
                                [str(ctx.uv), f"The course folder needs uv {needed} or newer"], [
                                    "The course folder's pyproject.toml asks for a newer uv,",
                                    "and an older one refuses to build the environment rather",
                                    "than build it wrongly. Bring it up to date:",
                                    "",
                                    f"    {upgrade}",
                                ], fix=[f"    {upgrade}"]))
    else:
        findings.append(Finding(OK, UV, f"uv {shown}", [str(ctx.uv)]))

    if installed and ctx.uv_on_path is not None and not same_folder(ctx.uv_on_path, installed[0]):
        theirs = uvenv.uv_version(ctx.uv_on_path)
        source = shadowing_source(ctx.uv_on_path)
        old = theirs is not None and not uvenv.recent_enough(theirs)
        named = f"the one from {source[0]}" if source else "another one"
        lines = [f"`uv` typed here runs {ctx.uv_on_path}"
                 + (f" (uv {'.'.join(map(str, theirs))})" if theirs else ""),
                 f"`im` uses {installed[0]}" + (f" (uv {shown})" if shown else "")]
        removal = [f"    {source[1]}"] if source else []
        findings.append(Finding(FAIL if old else WARN, UV,
                                "Typing `uv` runs a different uv from the one `im` uses",
                                lines, [
                                    "There are two copies of uv on this machine, and the one",
                                    f"earlier on PATH, {named}, wins whenever you type `uv`.",
                                    "`im` always uses the installer's copy, so `im update` is",
                                    "unaffected, but a `uv sync` typed by hand is run by the",
                                    "other one" + (", which is too old to build the course folder."
                                                   if old else "."),
                                    "",
                                    *(["If you did not install it on purpose, remove it:", "",
                                       *removal, ""] if removal else []),
                                    "Or type the installer's copy by its full path:",
                                    "",
                                    f"    {sync_command(ctx)}",
                                ], fix=[*(["If you did not install it on purpose, remove it:", "",
                                           *removal, ""] if removal else []),
                                        "Or use the full path, as in:", "",
                                        f"    {sync_command(ctx)}"]))

    if installed and ctx.uv_on_path is None:
        findings.append(unseen_uv_finding(ctx, installed[0]))
    return findings


def unseen_uv_finding(ctx: Context, where: Path) -> Finding:
    """uv on disk where the installer put it, and not on this terminal's PATH.

    Not a failure: `im` finds it anyway, and every command it hands out names
    it by its full path. It is still worth a line, because `uv` typed on its
    own will say "command not found" in this terminal.
    """
    shell = shell_of(ctx)
    files = startup_files(shell, ctx.system) if ctx.system != "Windows" else []
    if files and uv_on_startup(files) is None:
        named = SHELL_NAMES.get(shell, shell)
        return Finding(WARN, UV, "uv is installed, but this terminal cannot see it",
                       [f"It is at {where}",
                        f"and nothing {named} reads when it starts puts it on PATH"], [
                           "The installer adds uv's folder to the startup files of the",
                           f"shells it knows about, and this terminal runs {named}, which",
                           "reads a file it did not write to. Opening a new terminal will",
                           "not help: the line has to be in a file this shell reads.",
                           "",
                           "Put it there, then open a new terminal:",
                           "",
                           f"    {append_command(shell, files[0])}",
                       ], fix=["Run this, then open a new terminal:",
                               "",
                               f"    {append_command(shell, files[0])}"])
    return Finding(WARN, UV, "uv is installed, but this terminal cannot see it",
                   [f"It is at {where}"], [
                       "The installer adds uv to your PATH, and a terminal only reads its",
                       "PATH when it starts. This one started before that happened. `im`",
                       "finds uv anyway, so nothing is broken; only `uv` typed on its own",
                       "will say it is not found.",
                       "",
                       "Close this terminal completely and open a new one. In VS Code,",
                       "close the terminal panel with the bin icon and open a new terminal",
                       "rather than reusing this one; if that is not enough, quit VS Code",
                       "and open it again.",
                   ], fix=["Close this terminal and open a new one. In VS Code use the bin",
                           "icon rather than reusing this terminal."])


def shell_finding(ctx: Context) -> Finding:
    """Which shell this terminal is running, since the two below depend on it."""
    shell = shell_of(ctx)
    if shell is None:
        return Finding(OK, SHELL, "Could not tell what this terminal is running")
    # $SHELL is a POSIX idea; on Windows it is either absent or left over from
    # something else, and either way it says nothing about this terminal.
    login = os.environ.get("SHELL") if ctx.system != "Windows" else None
    detail = []
    if login and shell_named(login) != shell:
        detail.append(f"SHELL={login}, which is not what this terminal is running")
    names = WINDOWS_SHELL_NAMES if ctx.system == "Windows" else SHELL_NAMES
    return Finding(OK, SHELL, names.get(shell, shell), detail)


def enforcing(value: str, scope: str | None, lead: str) -> str:
    """One line naming a policy and where it comes from."""
    return f"{lead} {value}" + (f", set for {scope}" if scope
                                else ", which is Windows' own default")


def scripts_finding(ctx: Context) -> Finding | None:
    """Whether PowerShell's execution policy can stop VS Code activating .venv.

    Windows ships refusing to run any script at all, and activating a virtual
    environment in PowerShell means running one, .venv\\Scripts\\Activate.ps1.
    Under pixi that made this the commonest Windows ticket of all. It mostly
    went away with the move to uv: VS Code's Python Environments extension sets
    the policy for its own terminals, in the Process scope and only for that
    window, before it runs Activate.ps1, and uv, uvx and `im` are programs, not
    scripts, which the policy never applies to.

    What is left is Group Policy. MachinePolicy and UserPolicy outrank the
    Process scope, so a rule set by the university wins over the extension and
    the terminal opens without the environment. That is the case worth a
    warning. A policy the student could change themselves is recorded and
    explained for whoever reads the report, and costs nobody a line on the
    screen.
    """
    if ctx.system != "Windows":
        return None
    policy = execution_policy()
    if policy is None:
        return None

    here = policy.effective.lower() in POLICY_TITLES
    later = policy.lasting.lower() in POLICY_TITLES
    detail = [enforcing(policy.effective, policy.scope, "This window is enforcing")]
    if (policy.lasting, policy.lasting_scope) != (policy.effective, policy.scope):
        detail.append(enforcing(policy.lasting, policy.lasting_scope,
                                "A new window would enforce"))

    if not here and not later:
        return Finding(OK, SHELL, "PowerShell is allowed to run scripts", detail)

    blocking = policy.effective if here else policy.lasting
    imposed = policy.lasting_scope in IMPOSED_SCOPES or policy.scope in IMPOSED_SCOPES
    if not imposed:
        allow = in_powershell(ctx, "Set-ExecutionPolicy RemoteSigned -Scope CurrentUser")
        return Finding(OK, SHELL, "PowerShell refuses scripts, which VS Code works around",
                       detail + ["VS Code's terminals set their own policy before activating .venv"], [
                           "Windows' own rule is to run no scripts, and activating the",
                           "environment in PowerShell runs one. VS Code's Python Environments",
                           "extension sets the policy for each terminal it opens before it",
                           "activates the environment, so VS Code's terminal is not affected,",
                           "and uv and `im` are programs that the rule does not apply to.",
                           "",
                           "Only a PowerShell window opened outside VS Code, in which",
                           ".venv\\Scripts\\Activate.ps1 is typed by hand, would refuse. If you",
                           "need that, allow scripts for your own account:",
                           "",
                           *allow,
                       ])

    # Nothing typed at a prompt gets round this one. MachinePolicy and
    # UserPolicy sit above every other scope, so `Set-ExecutionPolicy` is
    # refused, and both `powershell -ExecutionPolicy Bypass` and the Process
    # policy VS Code's extension sets are accepted and then overruled.
    #
    # What does work is leaving PowerShell. The execution policy is
    # PowerShell's own and binds nothing else: in Command Prompt the extension
    # activates the environment with activate.bat, which is not a PowerShell
    # script, and an imposed AllSigned never sees it.
    if blocking.lower() == "restricted":
        told = ["PowerShell will not run a script file, and says",
                '"running scripts is disabled on this system".']
    else:
        told = ["PowerShell will not run a script file unless somebody has",
                'signed it, and says a script "is not digitally signed".']
    told += ["Activating the course environment in VS Code's terminal means running",
             "one, so the terminal opens without the environment: `python` there is",
             "not the course's, and `im` is not found."]
    already = windows_dialect(ctx) != "powershell"
    shown = WINDOWS_SHELL_NAMES.get(shell_of(ctx) or "", "This terminal")
    scope = policy.lasting_scope if policy.lasting_scope in IMPOSED_SCOPES else policy.scope
    elsewhere = ([f"{shown} is not bound by it, so what you are typing into now is",
                  "already a terminal that works. It is VS Code's own terminal that will",
                  "fail, if it is a PowerShell."]
                 if already else
                 ["Command Prompt is not bound by it. Make it VS Code's terminal:"])
    vscode = ["In VS Code, open the dropdown beside the + on the terminal panel,",
              "choose Select Default Profile and pick Command Prompt, then open a",
              "new terminal. VS Code activates the environment there without any",
              "PowerShell script."]
    advice = told + [
        "",
        f"It is set by {scope}, which is a rule on the machine rather than a",
        "setting of yours. Nothing you can type gets round it: `Set-ExecutionPolicy`",
        "is refused, and `powershell -ExecutionPolicy Bypass` and VS Code's own",
        "per-window setting are both overruled by it.",
        "",
        "The rule is PowerShell's own, though, and binds nothing else.",
        *elsewhere,
        "",
        *vscode,
        "",
        "uv and `im` are programs rather than scripts, so they work from anywhere,",
        "PowerShell included. If this is a university laptop, its IT support can",
        "lift the rule.",
    ]
    short = ([f"This is set by the machine and only PowerShell obeys it, so {shown}",
              "is fine. Set VS Code's terminal to Command Prompt: the dropdown",
              "beside the + on the terminal panel -> Select Default Profile."]
             if already else
             ["This is set by the machine, and only PowerShell obeys it. In VS Code,",
              "use Command Prompt instead: the dropdown beside the + on the terminal",
              "panel -> Select Default Profile -> Command Prompt, then open a new",
              "terminal."])
    title = POLICY_TITLES[blocking.lower()] if here else \
        "PowerShell will refuse scripts in the next window you open"
    return Finding(WARN, SHELL, title, detail, advice, fix=short)


def shell_checks(ctx: Context) -> list[Finding]:
    """The terminal itself: which shell, and whether it may activate the environment."""
    return [finding for finding in (shell_finding(ctx), scripts_finding(ctx))
            if finding is not None]


def environment_check(ctx: Context) -> list[Finding]:
    """Whether the environment uv builds in .venv is there, uv's, and able to start."""
    if ctx.folder is None:
        return []
    venv = uvenv.venv_dir(ctx.folder)
    python = next((candidate for candidate in (venv / "bin" / "python",
                                                venv / "Scripts" / "python.exe")
                   if is_file(candidate)), None)

    if not is_dir(venv):
        return [Finding(FAIL, ENVIRONMENT, "The course environment has not been built yet",
                        [f"There is no {venv}"], [
                            "uv builds it from the folder's uv.lock. Run:",
                            "",
                            f"    {sync_command(ctx)}",
                            "",
                            "The first time it downloads Python and a few hundred megabytes",
                            "of packages, so leave it a few minutes before deciding it has",
                            "stopped. It has finished when the last line says it installed",
                            "some number of packages and nothing on the screen is red.",
                        ], fix=["Build it. The first time takes a few minutes:",
                                "",
                                f"    {sync_command(ctx)}"])]

    if python is None:
        return [Finding(FAIL, ENVIRONMENT, "The course environment is only half there",
                        [f"{venv} has no Python in it"], [
                            "Something stopped uv part-way through building it, or deleted",
                            "part of it afterwards. Throw it away and build it again; none of",
                            "your own work is in it:",
                            "",
                            *rebuild_lines(ctx),
                        ], fix=["Throw it away and build it again. None of your own work is in it:",
                                "", *rebuild_lines(ctx)])]

    config = venv_config(venv)
    if not uvenv.built_by_uv(venv):
        return [Finding(FAIL, ENVIRONMENT, "The .venv in your course folder was not made by uv",
                        [str(venv)], [
                            "Something other than uv made it: usually VS Code's \"Create",
                            "Environment\" button, or `python -m venv`. Either way it was",
                            "not built from the folder's uv.lock, so it does not have the",
                            "course's packages at the course's versions. Throw it away and",
                            "let uv build it:",
                            "",
                            *rebuild_lines(ctx),
                        ], fix=["Throw it away and let uv build it:", "", *rebuild_lines(ctx)])]

    findings: list[Finding] = []
    home = config.get("home")
    detail = [str(venv)]
    if home:
        detail.append(f"built on the Python in {home}")
        if not is_dir(Path(home)):
            return [Finding(FAIL, ENVIRONMENT,
                            "The Python the course environment was built on is gone",
                            detail, [
                                "The environment does not carry a Python of its own: it uses",
                                "one uv installed elsewhere on the machine, and that one has",
                                "been removed (`uv python uninstall`, or a cleanup tool).",
                                "Build the environment again, which installs one:",
                                "",
                                *rebuild_lines(ctx),
                            ], fix=["Build the environment again, which installs a Python for it:",
                                    "", *rebuild_lines(ctx)])]
        if not uv_managed(Path(home)):
            preference = os.environ.get("UV_PYTHON_PREFERENCE", "")
            if preference.lower() in ("system", "only-system"):
                detail.append(f"UV_PYTHON_PREFERENCE={preference}, so that is intended")
            else:
                findings.append(Finding(WARN, ENVIRONMENT,
                                        "The course environment runs on a Python uv did not install",
                                        detail, [
                                            "The course folder asks uv to use only Pythons it",
                                            "installed itself, so that everyone has the same one.",
                                            "This environment was built on another, usually because",
                                            "it was built by an older uv or by hand. It may work",
                                            "perfectly; if anything is odd, build it again:",
                                            "",
                                            *rebuild_lines(ctx),
                                        ], fix=["Nothing to do unless something is odd. If it is,",
                                                "build the environment again:", "",
                                                *rebuild_lines(ctx)]))

    ctx.env_python = python
    said = run_briefly([python, "-c", "import sys; print(sys.version.split()[0])"], 60)
    if said is None:
        why = ([
            "On Windows that is almost always security software: Smart App Control,",
            "or an antivirus that has quarantined or is holding back python.exe",
            "because it was downloaded a moment ago. Allow it in the security",
            "software, then build the environment again:",
        ] if ctx.system == "Windows" else [
            "Build the environment again. If it still will not start, security",
            "software is the likeliest reason; bring this to class:",
        ])
        findings.append(Finding(FAIL, ENVIRONMENT, "The course Python will not start",
                                [str(python)], [
                                    "It is there, but asking it for its version got no answer.",
                                    *why,
                                    "",
                                    *rebuild_lines(ctx),
                                    "",
                                    "If the rebuild fails too, run the diagnosis script in the",
                                    "course folder, which needs no Python, and send the report",
                                    "it writes to your instructor:",
                                    "",
                                    f"    {chosen(DIAGNOSE, ctx.system)}",
                                ], fix=[*why[-1:], "", *rebuild_lines(ctx)]))
        return [Finding(OK, ENVIRONMENT, "The course environment is built", detail), *findings]

    detail.append(f"Python {said.strip()}")
    return [Finding(OK, ENVIRONMENT, "The course environment is built", detail), *findings]


def moved_check(ctx: Context) -> Finding | None:
    """Whether the environment was built where the course folder now stands.

    A virtual environment is not portable: every command installed into it
    names the environment's Python by its whole path. Moving, renaming or
    copying the course folder leaves all of them pointing at a place that is
    not there, and the error that follows ("bad interpreter", or on Windows
    "Unable to create process") names a file the student has never heard of
    rather than the folder they dragged last week.

    It cannot be asked of uv. After a move, `uv sync` reports everything
    installed and `uv sync --check` says all is well, because the packages are
    all there; only the scripts are wrong. So the script itself is read.
    """
    if ctx.folder is None or ctx.env_python is None:
        return None
    venv = uvenv.venv_dir(ctx.folder)
    found = built_where(ctx.folder, windows=ctx.system == "Windows") \
        or built_where(ctx.folder, windows=ctx.system != "Windows")
    if found is None:
        return None
    origin, script = found
    if same_folder(origin, venv):
        return Finding(OK, ENVIRONMENT, "The environment was built for this folder",
                       [f"{script.name} starts {origin}"])
    return Finding(FAIL, ENVIRONMENT, "The environment was built for a different folder",
                   [f"It was built in {origin}", f"but the course folder is {ctx.folder}"], [
                       "The course folder has been moved, renamed, or copied since the",
                       "environment was built, and the environment cannot come with it:",
                       "every command in it, `im` among them, still names the Python in",
                       "the old place, so they fail saying an interpreter is not there.",
                       "`uv sync` does not notice, because every package is still present.",
                       "",
                       "Throw the environment away and build it again where the folder is",
                       "now. None of your own work is in it, so none of it is touched:",
                       "",
                       *rebuild_lines(ctx),
                       "",
                       "Most of it comes out of uv's cache, so it takes a minute rather",
                       "than the few the first build took. Until then `im` in this folder",
                       "will not start; if you need `im doctor` before that, this runs a",
                       "copy of it from outside the folder:",
                       "",
                       f"    {UVX_DOCTOR}",
                   ], fix=["The folder has been moved or renamed. Build the environment",
                           "again where it is now. None of your own work is touched:",
                           "",
                           *rebuild_lines(ctx)])


def sync_check(ctx: Context) -> Finding | None:
    """Whether the environment holds what uv.lock says, at the versions it says.

    `uv sync --check` answers exactly that, and exits 1 when it does not hold.
    `--inexact` because a package a student installed through one of VS Code's
    prompts is extra rather than wrong, and the course does not want it pruned
    or reported. `--locked --dry-run`, which looks as if it asks the same, exits
    0 whatever it finds and is no use here.
    """
    if ctx.folder is None or ctx.env_python is None or ctx.uv is None:
        return None
    command = [ctx.uv, "sync", "--check", "--inexact", "--directory", ctx.folder]
    if ctx.offline:
        command.append("--offline")
    answer = run_answer(command, 120,
                        env=dict(os.environ, UV_NO_PROGRESS="1", NO_COLOR="1"))
    if answer is None:
        return Finding(WARN, ENVIRONMENT, "uv could not be asked whether the environment is complete",
                       [str(ctx.uv)], [
                           "uv would not run. The uv findings above say why, if anything",
                           "there is wrong; otherwise bring this to class.",
                       ], fix=["Bring this line to class."])
    code, said = answer
    if code == 0:
        return Finding(OK, ENVIRONMENT, "The environment matches uv.lock")

    lowered = said.lower()
    if code == 1:
        changes = [line.strip() for line in said.splitlines()
                   if line.strip().startswith(("+ ", "- ", "~ ", "Would "))][:10]
        if ctx.system == "Windows":
            return Finding(FAIL, ENVIRONMENT, "The course environment was left half-updated",
                           changes, [
                               "Some packages in .venv are not the ones uv.lock names. On",
                               "Windows the usual reason is an update that stopped half-way",
                               "because a file was in use: a notebook that was running, or an",
                               "`im` in another terminal, holds files open, and Windows will not",
                               "let uv replace a file that is open.",
                               "",
                               "Close every notebook, or simply quit VS Code, and in a",
                               "PowerShell window of its own run:",
                               "",
                               f"    {sync_command(ctx)}",
                               "",
                               "If it stops on \"Access is denied\" (os error 5), something",
                               "still has a file open; restart the computer and run it again.",
                           ], fix=["Quit VS Code (so that nothing holds a file open), open",
                                   "PowerShell, and run:",
                                   "",
                                   f"    {sync_command(ctx)}"])
        return Finding(FAIL, ENVIRONMENT, "The course environment does not match uv.lock",
                       changes, [
                           "Some packages in .venv are missing, or at other versions than",
                           "uv.lock names: an update that did not finish, or packages",
                           "removed by hand. uv puts it right, mostly out of its cache:",
                           "",
                           f"    {sync_command(ctx)}",
                       ], fix=[f"    {sync_command(ctx)}"])

    if "lockfile" in lowered and ("update" in lowered or "out of date" in lowered):
        return Finding(WARN, ENVIRONMENT, "uv.lock does not match pyproject.toml",
                       probe.readable(said), [
                           "The folder's two environment files disagree with each other,",
                           "which happens when one of them has been edited by hand. `im",
                           "update` puts both back to the course's current copies:",
                           "",
                           "    im update",
                       ], fix=["    im update"])

    lines = probe.readable(said)
    return Finding(WARN, ENVIRONMENT, "uv could not check the environment against uv.lock",
                   lines, [
                       "uv was asked whether the environment is complete and stopped with",
                       "an error instead. The lines above are its own words; the internet",
                       "and security findings below are the likeliest explanation if they",
                       "mention a download or a certificate.",
                   ], fix=["If `uv sync` works, ignore this. If it does not, bring this to",
                           "class."])


def activation_lines(ctx: Context) -> list[str]:
    """Activating .venv by hand, in the shell being typed into."""
    folder = ctx.folder or Path(chosen(HOME_FOLDER, ctx.system)).expanduser()
    venv = uvenv.venv_dir(folder)
    if ctx.system == "Windows":
        dialect = windows_dialect(ctx)
        if dialect == "powershell":
            return [f'    & "{venv}\\Scripts\\Activate.ps1"']
        if dialect == "cmd":
            return [f'    "{venv}\\Scripts\\activate.bat"']
        return [f'    source "{str(venv).replace(chr(92), "/")}/Scripts/activate"']
    if (shell_of(ctx) or "") == "fish":
        return [f"    source {folder_typed(ctx, venv)}/bin/activate.fish"]
    return [f"    source {folder_typed(ctx, venv)}/bin/activate"]


def terminal_python(ctx: Context) -> Path | None:
    """The `python` this terminal runs when one is typed."""
    found = shutil.which("python")
    return Path(found) if found else None


def in_venv(path: Path | None, venv: Path) -> bool:
    """Whether a program on PATH is one of the environment's own.

    Its folder is compared rather than the program itself, because .venv's
    `python` is a link to the uv-managed Python elsewhere, and following it
    would always answer no.
    """
    if path is None:
        return False
    return any(same_folder(path.parent, venv / sub) for sub in ("bin", "Scripts"))


def activation_check(ctx: Context) -> list[Finding]:
    """Whether this terminal is using the course environment.

    Built is not the same as in use. Until the environment is activated,
    `python` and `pytest` typed into a terminal are whichever ones the machine
    already had, and the import error that follows names a package the student
    can see plainly installed a folder away. In VS Code's terminal the Python
    Environments extension activates .venv itself, once it is awake, which it
    is as soon as a notebook or a .py file has been opened. Which environment is
    active matters just as much when it is the wrong one: an Anaconda that
    activates `base` in every new terminal shadows the course's Python.

    Only asked once the environment exists, because telling someone to step
    into what has not been built yet is two instructions in the wrong order.
    """
    if ctx.folder is None or ctx.env_python is None:
        return []
    venv = uvenv.venv_dir(ctx.folder)
    findings: list[Finding] = []
    running_here = same_folder(Path(sys.prefix), venv)
    python = terminal_python(ctx)
    other_venv = os.environ.get("VIRTUAL_ENV")
    conda = os.environ.get("CONDA_PREFIX")

    who = ("`im` is running from the course environment" if running_here else
           "`im` is a temporary copy run by uvx" if uvenv.running_under_uvx() else
           f"`im` is running on {sys.executable}")

    # The old `im` that `pixi global install` put in ~/.pixi/bin, found first on
    # PATH. It is version 0.1, it walks into the release-safety trap described
    # in the uv migration, and every `im` typed in an unactivated terminal runs
    # it rather than the course's.
    typed_im = shutil.which("im")
    if typed_im and ".pixi" in Path(typed_im).parts:
        findings.append(Finding(WARN, ENVIRONMENT,
                                "Typing `im` runs the old one from the pixi version of the course",
                                [f"`im` here is {typed_im}"], [
                                    "`pixi global install` put a copy of `im` in ~/.pixi/bin for",
                                    "the old version of the course. It is found before the course",
                                    "environment's own whenever the environment is not active,",
                                    "and it cannot work with a uv course folder. This removes it,",
                                    "and nothing else of pixi's:",
                                    "",
                                    f"    {RETIRE_PIXI}",
                                ], fix=[f"    {RETIRE_PIXI}"]))

    if in_venv(python, venv) or (running_here and python is None):
        findings.insert(0, Finding(OK, ENVIRONMENT, "This terminal is using the course environment",
                                   [f"`python` is {python or sys.executable}", who]))
        return findings

    def into(opening: str, *first: str) -> list[str]:
        """The way out of whatever is active here, and the way into the course's."""
        return [opening,
                "",
                *(f"    {command}" for command in first),
                *activation_lines(ctx),
                "",
                "The prompt starts with (instructing-machines) while it is active."]

    vscode = ["In VS Code, open any notebook or .py file in the course folder, then",
              "close this terminal with the bin icon and open a new one (Terminal ->",
              "New Terminal). VS Code activates the course environment in it."]
    detail = [f"`python` here is {python}" if python else "There is no `python` on PATH here",
              f"The course environment is {venv}", who]

    if running_here and not in_venv(python, venv) and python is not None \
            and not other_venv and not conda:
        findings.insert(0, Finding(WARN, ENVIRONMENT,
                                   "`python` in this terminal is not the course one",
                                   detail, [
                                       "`im` was found in the course environment, but `python`",
                                       "typed here runs another one, so a `python hello.py`",
                                       "here does not see the course's packages. Usually the",
                                       "environment was not activated and `im` was typed by its",
                                       "path.",
                                       "",
                                       *vscode,
                                       "",
                                       *into("Or activate it by hand:"),
                                   ], fix=[*vscode]))
        return findings

    if other_venv and not same_folder(Path(other_venv), venv):
        findings.insert(0, Finding(WARN, ENVIRONMENT, "Another Python environment is active here",
                                   [f"VIRTUAL_ENV={other_venv}", *detail], [
                                       "`python` and `pip` in this terminal are that",
                                       "environment's, not the course's, and a package the",
                                       "course installed will look missing here.",
                                       "",
                                       *into("Leave it and step into the course one:", "deactivate"),
                                   ], fix=["    deactivate", *activation_lines(ctx)]))
        return findings

    # A `pixi shell` from another project, BSF's say, or from the old course.
    # It sets CONDA_PREFIX too, so it has to be asked first, and it is left
    # with `exit` rather than `conda deactivate`, which it does not answer to.
    pixi_root = os.environ.get("PIXI_PROJECT_ROOT")
    if pixi_root:
        findings.insert(0, Finding(WARN, ENVIRONMENT, "A pixi environment is active in this terminal",
                                   [f"PIXI_PROJECT_ROOT={pixi_root}", *detail], [
                                       "This terminal is inside `pixi shell` for another project,",
                                       "so its Python and packages are the ones you get here, and",
                                       "the course's are not.",
                                       "",
                                       *into("Leave it and step into the course one:", "exit"),
                                   ], fix=["    exit", *activation_lines(ctx)]))
        return findings

    if conda:
        named = os.environ.get("CONDA_DEFAULT_ENV") or "A conda environment"
        findings.insert(0, Finding(WARN, ENVIRONMENT,
                                   f"{named} is active in this terminal, not the course one",
                                   [f"CONDA_PREFIX={conda}", *detail], [
                                       "`python`, `pip` and `jupyter` in this terminal are that",
                                       "environment's, so a package the course installed will",
                                       "look missing and one it never installed will appear to",
                                       "be there.",
                                       "",
                                       *into("Leave it and step into the course one:",
                                             "conda deactivate"),
                                       "",
                                       "If a conda environment activates itself in every new",
                                       "terminal, that is Anaconda doing it, and this turns it",
                                       "off for good:",
                                       "",
                                       "    conda config --set auto_activate_base false",
                                   ], fix=["    conda deactivate",
                                           *activation_lines(ctx),
                                           "",
                                           "If conda activates itself in every new terminal, also run:",
                                           "",
                                           "    conda config --set auto_activate_base false"]))
        return findings

    findings.insert(0, Finding(
        WARN, ENVIRONMENT, "The course environment is not active in this terminal", detail, [
            "It is built, but nothing in this terminal is using it, so `python` and",
            "`pytest` typed here are whichever ones the machine already had rather",
            "than the ones the course installed. That is why an import can fail in",
            "the terminal and work in a notebook.",
            "",
            *vscode,
            "",
            "VS Code only activates terminals once its Python support is awake,",
            "which it is after the first notebook or .py file has been opened.",
            "",
            *into("Outside VS Code, or if that does not do it, activate it by hand:"),
        ], fix=[*vscode, "", "Then run `im doctor` again."],
        alone=["Everything looks fine, but the course environment is not active in",
               "this terminal.", "", *vscode]))
    return findings


def workspace_check(ctx: Context) -> Finding | None:
    """Whether VS Code's terminal opened in the course folder itself.

    VS Code starts a terminal in the folder it has open, so a fresh terminal
    standing in `week1` is a VS Code that opened `week1`, and then nothing the
    course folder arranges for the editor applies. Asked only of VS Code's own
    terminal: anywhere else, a student who has typed `cd week1` is exactly
    where they meant to be, and so may be one in VS Code, which is why the
    advice says so.
    """
    if ctx.folder is None or os.environ.get("TERM_PROGRAM") != "vscode":
        return None
    if same_folder(ctx.cwd, ctx.folder):
        return Finding(OK, FOLDER, "This terminal is in the course folder itself")
    if not within(ctx.cwd, ctx.folder):
        return Finding(WARN, FOLDER, "This terminal is outside the course folder",
                       [f"It is in {ctx.cwd}", f"The course folder is {ctx.folder}"], [
                           "VS Code's terminal starts in the folder VS Code has open, and the",
                           "course folder is not it. In VS Code, choose File -> Open Folder and",
                           "pick the course folder itself:",
                           "",
                           f"    {ctx.folder}",
                       ], fix=["In VS Code, choose File -> Open Folder and pick your course",
                               "folder itself:", "", f"    {ctx.folder}"])
    try:
        shown = str(ctx.cwd.resolve().relative_to(ctx.folder.resolve()))
    except (OSError, ValueError):
        shown = str(ctx.cwd)
    return Finding(WARN, FOLDER, f"This terminal is in {shown}, not in the course folder itself",
                   [f"It is in {ctx.cwd}", f"The course folder is {ctx.folder}"], [
                       "If you changed into it yourself with `cd`, ignore this.",
                       "",
                       "If this is where a new VS Code terminal starts, VS Code has opened",
                       f"{shown} rather than the course folder, and then the course's",
                       "settings, and its .venv, are not found by the editor. Choose File ->",
                       "Open Folder and pick the course folder itself:",
                       "",
                       f"    {ctx.folder}",
                   ], fix=["If you changed into it yourself with `cd`, ignore this. If a new",
                           "VS Code terminal starts here, choose File -> Open Folder and pick",
                           "your course folder itself:", "", f"    {ctx.folder}"])


def security_check(ctx: Context) -> list[Finding]:
    """What security software is installed, and whether it is actually in the way.

    Installed is not the same as guilty, and this check used to treat it as if
    it were: every student carrying Bitdefender was handed a job of work —
    exclusions, scanning turned off, protection paused — including the large
    majority whose install had failed for some entirely unrelated reason, and a
    numbered list that tells a hundred people to do something only three of
    them need is a list nobody reads to the bottom of.

    So the paragraph waits for evidence, which is what the internet checks
    collect: a download of uv's own that is refused or never arrives, or a host
    that does not answer. Until then what is installed is a line in the scan
    and nothing more.
    """
    findings: list[Finding] = []
    result = security.survey(ctx.system)
    probes, download = looked_at_the_network(ctx)
    verdict = network_verdict(probes, download)

    if not result.asked:
        if ctx.system == "Windows" and verdict == CLEAR:
            findings.append(Finding(OK, SECURITY, "Windows would not say what is running",
                                    ["Whatever is here, uv's downloads are getting past it"]))
        elif ctx.system == "Windows":
            findings.append(Finding(WARN, SECURITY, "Windows would not say what is running",
                                    ["The Security Center could not be asked"], [
                                        "If `uv sync` is failing with a certificate or network",
                                        "error, or with \"Access is denied\", look at your antivirus",
                                        "settings first: they are the most common cause and this",
                                        "check could not rule them out.",
                                    ], fix=["Nothing to do unless `uv sync` is failing. If it is,",
                                            "look at your antivirus settings first."]))
    elif result.third_party:
        # One product is worth naming in the line a student reads; three are a
        # list, and the list belongs underneath it.
        named = (result.third_party[0] if len(result.third_party) == 1
                 else "Third-party security software")
        listed = result.third_party if len(result.third_party) > 1 else []

        if verdict == TROUBLE:
            title = f"{named} may be why uv cannot get through"
            # A certificate that names the product outright is better evidence
            # than a folder on disk, and the internet check is about to present
            # it. Where there is one, and uv refused it, that finding does the
            # explaining and this line points at it rather than saying the same
            # thing first.
            vendors = sorted({seen.vendor for seen in probes
                              if seen.outcome == probe.INTERCEPTED and seen.vendor})
            if vendors and download.outcome == probe.REFUSED:
                ctx.explained = interception_title(vendors)
            findings.append(Finding(WARN, SECURITY, title, listed,
                                    scanning_advice(ctx, result.third_party, title),
                                    fix=scanning_briefly(result.third_party)))
        elif verdict == CLEAR:
            # Only one of these two is evidence about uv itself, so only one of
            # them gets to say so.
            settled = (f"{named} is installed, and is letting uv through",
                       "uv's own download went through") if download.ok else \
                      (f"{named} is installed, and nothing suggests it is in the way",
                       "Every certificate came from a public authority")
            findings.append(Finding(OK, SECURITY, settled[0], listed + [settled[1]]))
        else:
            why = ("--offline was asked for" if ctx.offline
                   else "nothing could be reached to test it against")
            findings.append(Finding(WARN, SECURITY, f"{named} is installed", listed, [
                *textwrap.wrap(f"Whether it is in uv's way was not checked, "
                               f"because {why}.", 70),
                "",
                "Run `im doctor` again with a working connection and without",
                "--offline. It looks at who signed the connections and makes uv",
                "fetch something itself, which is what tells apart security",
                "software that is interfering from security software that is",
                "merely installed.",
            ], fix=["Nothing to do yet. Run `im doctor` again with a connection and",
                    "without --offline, which is what tells security software that is",
                    "in the way from security software that is merely installed."]))
    elif result.built_in:
        findings.append(Finding(OK, SECURITY,
                                f"{result.built_in[0]} only, which does not get in the way"))
    else:
        findings.append(Finding(OK, SECURITY, "Nothing found that inspects uv's traffic"))

    if ctx.system == "Windows" and security.controlled_folder_access():
        findings.append(Finding(WARN, SECURITY, "Controlled folder access is turned on", [], [
            "Windows is refusing writes into Documents, Desktop and a few other",
            "folders by any program it does not recognise, and it does not",
            "recognise uv. If your course folder is in one of those, building the",
            "environment will fail with \"Access is denied\".",
            "",
            "Windows Security -> Virus & threat protection -> Ransomware",
            "protection -> Allow an app through controlled folder access, and add",
            "uv. Or keep the course folder at C:\\instructing-machines, which is",
            "outside those folders.",
        ], fix=["Windows Security -> Virus & threat protection -> Ransomware",
                "protection -> Allow an app through controlled folder access, and",
                "add uv. Or keep the course folder out of Documents and Desktop."]))
    return findings


def set_by_conda(name: str, value: str) -> bool:
    """Whether a certificate setting is a conda environment's own doing.

    Two ways of telling, because the second outlives the first: the marker
    conda's activation leaves behind, and the value pointing inside the conda
    environment that is active. Either one means the setting arrived with conda
    rather than from whoever is being asked about it, and goes away with
    `conda deactivate`, which the activation check is already asking for.
    """
    if os.environ.get(CONDA_SET_MARKERS.get(name, "")):
        return True
    prefix = os.environ.get("CONDA_PREFIX")
    if not prefix:
        return False
    try:
        return Path(value).resolve().is_relative_to(Path(prefix).resolve())
    except (OSError, ValueError):
        return False


def named_once(ctx: Context, names: tuple[str, ...]) -> list[str]:
    """The ones actually set, without saying the same variable twice.

    Windows has no case in its environment, so HTTP_PROXY and http_proxy are
    one variable wearing two names there, and listing both would ask a student
    to clear something twice.
    """
    found: list[str] = []
    for name in names:
        if not os.environ.get(name):
            continue
        if ctx.system == "Windows" and any(seen.lower() == name.lower() for seen in found):
            continue
        found.append(name)
    return found


def proxy_check(ctx: Context) -> Finding | None:
    """Settings in this terminal that send downloads somewhere else."""
    proxies = [(name, os.environ[name]) for name in named_once(ctx, PROXY_VARIABLES)]
    bundles = [(name, os.environ[name]) for name in named_once(ctx, CERTIFICATE_VARIABLES)
               if not set_by_conda(name, os.environ[name])]
    # NO_PROXY on its own is a list of addresses to send straight out, which
    # only means anything when something else is doing the redirecting.
    if all(name.upper() == "NO_PROXY" for name, _ in proxies):
        proxies = []
    if not proxies and not bundles:
        return None

    detail = [f"{name}={value}" for name, value in proxies + bundles]
    broken = [name for name, value in bundles if not Path(value).exists()]
    if broken:
        return Finding(FAIL, INTERNET, "A certificate file is set that does not exist",
                       detail, [
                           f"{', '.join(broken)} points at a file that is not there, and every",
                           "download that checks a certificate will fail because of it.",
                           "",
                           "Unset it in this terminal and try again:",
                           "",
                           *unset_lines(ctx, broken),
                       ], fix=["Unset it in this terminal and try again:",
                               "",
                               *unset_lines(ctx, broken)])

    names = [name for name, _ in proxies + bundles]
    named = ", ".join(names)
    many = len(names) > 1
    it, them, verb = ("they", "them", "") if many else ("it", "it", "s")
    what = (f"send{verb} downloads through somewhere else" if proxies
            else f"point{verb} downloads at a different list of certificate authorities")
    return Finding(WARN, INTERNET,
                   f"These are set in this terminal: {named}" if many
                   else f"{named} is set in this terminal", detail, [
        *textwrap.wrap(f"{named} {what}. The course did not set that; something "
                       f"else did, and a university network guide, a VPN client "
                       f"or another course is usually the something. uv reads "
                       f"it, and a setting like this can break uv on its own "
                       f"while a browser carries on working, which is what makes "
                       f"it worth naming.", 70),
        "",
        f"If you did not set {them} on purpose, clear {them} and try again:",
        "",
        *unset_lines(ctx, names),
    ], fix=[*textwrap.wrap(f"Something set {named} in this terminal, and {it} "
                           f"{what}. That can break uv on its own while a "
                           f"browser stays happy.", 70),
            "",
            f"If you did not set {them} on purpose, clear {them} and try again:",
            "",
            *unset_lines(ctx, names)])


def network_check(ctx: Context) -> list[Finding]:
    """Whether uv's downloads can arrive, and whether `im`'s own can.

    The certificate question reads the other way round from the pixi years.
    Then, a certificate signed by an antivirus was the failure: pixi trusted
    only its own list. uv trusts the operating system's list, which is where an
    antivirus that signs traffic puts its own authority, so interception that
    uv's own download got through is reported and not held against anybody.
    What is still a failure is uv refusing a certificate even so, and what is
    still worth a warning is this Python refusing one, because `im get` and
    `im update` use this Python. On a Mac a uv-managed Python checks against
    the fixed file /etc/ssl/cert.pem, not the Keychain, so there an antivirus
    that uv accepts can still stop `im`.
    """
    if ctx.offline:
        return [Finding(WARN, INTERNET, "The internet was not checked, because --offline was asked for", [], [
            "The internet checks are the ones that find downloads being blocked",
            "or opened on the way in, which is what most broken installs turn out",
            "to be. Run `im doctor` without --offline once you have a connection.",
        ], fix=["Run `im doctor` again without --offline once you have a",
                "connection. These are the checks that find most broken installs."])]

    results, download = looked_at_the_network(ctx)
    if not results:
        return []

    grouped: dict[str, list] = {}
    for result in results:
        grouped.setdefault(result.outcome, []).append(result)
    reached = grouped.get(probe.REACHED, [])
    unresolved = grouped.get(probe.UNRESOLVED, [])
    unreachable = grouped.get(probe.UNREACHABLE, [])

    if len(unresolved) + len(unreachable) == len(results):
        return [Finding(FAIL, INTERNET, "This machine cannot reach the internet at all",
                        [f"None of {len(results)} hosts answered"], [
                            "Nothing uv does will work until this does. Check wifi, and if",
                            "you are on a university network that asks you to sign in through",
                            "a web page, open a browser and sign in first.",
                            "",
                            "If the browser works and this does not, something on this",
                            "machine is blocking programs other than the browser — a firewall",
                            "or the network protection part of an antivirus.",
                        ], fix=["Check wifi. If your network signs you in through a web page,",
                                "open a browser and sign in first. If the browser works and",
                                "this does not, a firewall or antivirus is blocking uv."])]

    findings: list[Finding] = []

    intercepted = grouped.get(probe.INTERCEPTED, [])
    vendors = sorted({result.vendor for result in intercepted if result.vendor})
    if intercepted:
        title = interception_title(vendors)
        seen = [f"{result.host}: the certificate says it was issued by {result.issuer}"
                for result in intercepted]
        if download.outcome == probe.REFUSED:
            findings.append(Finding(FAIL, INTERNET, title, seen,
                                    scanning_advice(ctx, vendors, title),
                                    fix=scanning_briefly(vendors)))
        elif download.ok:
            findings.append(Finding(OK, INTERNET, f"{title}, and uv accepts it", seen + [
                "uv trusts this machine's own certificates, which is where it put its own"]))
        else:
            findings.append(Finding(WARN, INTERNET, title, seen, [
                "Something on this machine opens encrypted connections to read them",
                "and signs them again with a certificate of its own. uv is set up to",
                "trust this machine's own list of authorities, which is where such a",
                "product puts its certificate, so it usually accepts this. Whether it",
                "does here could not be tested.",
                "",
                "If `uv sync` fails with a certificate error, turn off HTTPS or SSL",
                "scanning in it, or pause it for ten minutes while you run the sync.",
            ], fix=["Nothing to do unless `uv sync` fails with a certificate error. If it",
                    "does, turn off HTTPS or SSL scanning in it."]))

    unverified = grouped.get(probe.UNVERIFIED, [])
    if unverified and download.ok:
        # uv fetched from one of these same hosts while this was being checked,
        # so nothing is sitting between the machine and the internet that uv
        # minds. What cannot check a certificate is the Python running `im`.
        cause = ([
            "On a Mac that is usually security software inspecting encrypted",
            "traffic: it added its certificate to the Keychain, which uv reads",
            "and this Python does not. Turning off HTTPS or SSL scanning in it",
            "fixes `im`.",
        ] if ctx.system == "Darwin" else [
            "It is this Python looking for the list of certificate authorities",
            "somewhere it is not, or something on the network that only this",
            "Python's list does not know.",
        ])
        findings.append(Finding(
            WARN, INTERNET, "The Python running `im` cannot verify certificates",
            [f"{result.host}: {result.error}" for result in unverified], [
                "uv downloaded from one of these hosts while this was being",
                "checked, so building the environment is unaffected. `im get` and",
                "`im update` use this Python rather than uv, and will fail.",
                "",
                *cause,
            ], fix=["`uv sync` is unaffected; `im get` and `im update` will fail.",
                    *(["Turn off HTTPS or SSL scanning in your antivirus to fix them."]
                      if ctx.system == "Darwin" else ["Bring this line to class."])]))
    elif unverified:
        findings.append(Finding(
            FAIL, INTERNET, "The certificates for some hosts could not be verified",
            [f"{result.host}: {result.error}" for result in unverified], [
                "This is what antivirus that inspects encrypted traffic looks like",
                "from the outside, and it is also what a university proxy and a",
                "badly wrong clock look like. In that order of likelihood:",
                "",
                "  - pause your antivirus for ten minutes and run `im doctor` again",
                "  - check the clock and time zone on this machine",
                "  - if you are on a network that signs you in through a web page,",
                "    open a browser and sign in first",
            ], fix=["In this order: pause your antivirus for ten minutes and run",
                    "`im doctor` again; check this machine's clock and time zone; if",
                    "your network signs you in through a web page, sign in first."]))

    unknown = grouped.get(probe.UNKNOWN_CA, [])
    if unknown:
        findings.append(Finding(
            WARN if not download.ok else OK, INTERNET,
            "Some certificates were signed by an unfamiliar authority",
            [f"{result.host}: issued by {result.issuer}" for result in unknown], [
                "The connection worked, but the name that vouched for it is not one",
                "of the public authorities. Usually that means something on this",
                "machine or this network is inspecting encrypted traffic. This",
                "machine trusts it, and uv uses the machine's own list, so uv will",
                "usually accept it too.",
                "",
                "If `uv sync` is failing, pause your antivirus for ten minutes and",
                "run `im doctor` again to see whether this line changes.",
            ], fix=["Nothing to do unless `uv sync` is failing. If it is, pause your",
                    "antivirus for ten minutes and run `im doctor` again."]))

    if unresolved:
        findings.append(Finding(
            FAIL, INTERNET, "Some of the names uv needs could not be looked up",
            [f"{result.host}: {result.error}" for result in unresolved], [
                "Other hosts answered, so this is not the internet being down. It is",
                "either a DNS setting or something blocking these names in",
                "particular. Try another network — a phone hotspot is the quickest",
                "test — and if it works there, the block is on this one.",
            ], fix=["Try a phone hotspot. If it works there, the block is on this",
                    "network."]))

    if unreachable:
        findings.append(Finding(
            FAIL, INTERNET, "Some of the hosts uv needs did not answer",
            [f"{result.host}: {result.error}" for result in unreachable], [
                "Other hosts answered, so the internet itself is fine and these are",
                "being blocked. A firewall, the network protection part of an",
                "antivirus, or a university network that only allows web browsing",
                "will each do this. GitHub is where uv downloads Python from, and",
                "PyPI where it downloads everything else.",
                "",
                "Try a phone hotspot. If it works there, the block is on this",
                "network; if it fails there too, it is on this machine.",
            ], fix=["Try a phone hotspot. If it works there, the block is on this",
                    "network; if it fails there too, it is on this machine."]))

    # Everything above this line was asked with Python. This is uv being asked
    # the same question in its own words, with the certificates the course
    # folder tells it to use, and it is the answer that decides whether a
    # build can work.
    if download.outcome == probe.REFUSED:
        title = "uv's own download was refused over a certificate"
        findings.append(Finding(FAIL, INTERNET, title, download.lines,
                                scanning_advice(ctx, vendors, title) + diagnose_lines(ctx),
                                fix=scanning_briefly(vendors)))
    elif download.outcome in (probe.STOPPED, probe.SLOW):
        findings.append(Finding(
            FAIL, INTERNET, "uv's own download did not get through",
            download.lines, [
                "This is the program that builds the environment, failing here in",
                "the same way, so whatever is stopping it is stopping `uv sync` too.",
                "",
                "A firewall, the network protection part of an antivirus, or a",
                "university network that only allows web browsing will each do",
                "this. Try a phone hotspot: if it works there, the block is on this",
                "network, and if it fails there too, it is on this machine.",
                *diagnose_lines(ctx),
            ], fix=["This is the program that builds the environment, failing here the",
                    "same way. Try a phone hotspot: if it works there, the block is on",
                    "this network; if it fails there too, it is on this machine."]))
    elif download.outcome == probe.PUZZLING:
        findings.append(Finding(
            WARN, INTERNET, "uv could not finish a test download",
            download.lines, [
                "uv was asked to look up one small package on PyPI and did not",
                "manage it, for a reason this check does not recognise. If `uv sync`",
                "works, ignore this; if it does not, bring these lines to class.",
            ], fix=["If `uv sync` works, ignore this. If it does not, bring this line",
                    "to class."]))
    elif download.ok:
        findings.append(Finding(
            OK, INTERNET, "uv downloaded from PyPI itself without trouble",
            ["using this machine's own certificates, into a cache thrown away afterwards"]))

    if reached:
        findings.append(Finding(
            OK, INTERNET, f"{len(reached)} of {len(results)} hosts answered properly",
            [f"{result.host} ({result.issuer})" for result in reached]))

        offset = probe.clock_offset(reached[0].host)
        if offset is not None and abs(offset) > 300:
            findings.append(Finding(
                WARN, INTERNET, "This machine's clock is wrong",
                [f"It is {abs(offset) / 60:.0f} minutes "
                 f"{'ahead of' if offset > 0 else 'behind'} {reached[0].host}"], [
                    "A clock that is far out makes valid certificates look expired or",
                    "not yet valid, and the error talks about certificates rather than",
                    "about the clock. Set the date and time to update automatically,",
                    "and check the time zone while you are there.",
                ], fix=["Set this machine's date and time to update automatically, and",
                        "check the time zone while you are there. A clock this far out",
                        "makes valid certificates look expired."]))
    return findings


def within(candidate: Path, parent: Path) -> bool:
    """Whether one path lies inside another, symlinks and drive letters allowed for."""
    try:
        return candidate.resolve().is_relative_to(parent.resolve())
    except (OSError, ValueError):
        return os.path.normcase(str(candidate)).startswith(os.path.normcase(str(parent)))


def installed_extensions(listed: str) -> dict[str, str]:
    """What `code --list-extensions --show-versions` reported, id to version.

    One line each, `publisher.name@1.2.3`. The version is kept because "which
    extensions are installed" is only half of what someone helping a stuck
    student needs; an id with no version does not answer the other half.
    """
    found: dict[str, str] = {}
    for line in listed.splitlines():
        line = line.strip()
        if not line:
            continue
        name, _, version = line.partition("@")
        found[name.strip().lower()] = version.strip()
    return found


def vscode_check(ctx: Context) -> list[Finding]:
    """Whether the editor the course is taught in is here, with what it needs."""
    if ctx.ci:
        return []
    places = [Path(p) for p in (
        "/Applications/Visual Studio Code.app",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        os.path.expandvars(r"%PROGRAMFILES%\Microsoft VS Code\Code.exe"),
        str(Path.home() / "Applications" / "Visual Studio Code.app"),
    )]
    found = [place for place in places if place.exists()]

    # Not shutil.which alone. On macOS `code` is on PATH only for a student who
    # ran "Shell Command: Install 'code' command in PATH" from the palette, and
    # nothing in this course asks anyone to do that. editor.code_command falls
    # back to the copy inside the application itself.
    command = editor.code_command()

    if command is None and not found:
        return [Finding(WARN, EDITOR, "VS Code was not found where it usually installs", [], [
            "The course is taught in VS Code, and the notebooks are opened in it.",
            "If you are using something else on purpose, ignore this. Otherwise",
            "install it from https://code.visualstudio.com and open your course",
            "folder with File -> Open Folder. On a Mac, drag it into Applications",
            "and open it from there.",
        ], fix=["Unless you are using something else on purpose, install VS Code",
                "from https://code.visualstudio.com and open your course folder",
                "with File -> Open Folder."])]

    if command is None:
        return [Finding(OK, EDITOR, "VS Code is installed",
                        [str(found[0]) if found else "somewhere this check cannot see",
                         "Its command-line tool was not found, so its extensions were "
                         "not checked"])]

    listed = run_briefly([command, "--list-extensions", "--show-versions"], 30)
    if listed is None:
        return [Finding(OK, EDITOR, "VS Code is installed", [str(command)])]

    installed = installed_extensions(listed)
    findings = []

    # The pixi version's own extension first, and on its own. It is the one
    # conflict whose cure is not `im update` but `im retire-pixi`, which also
    # undoes the user setting it may have written, and it is the one most
    # likely to be here.
    if PIXI_EXTENSION in installed:
        findings.append(Finding(
            WARN, EDITOR, "VS Code still has the extension from the pixi version of the course",
            [f"{PIXI_EXTENSION}  {installed[PIXI_EXTENSION] or 'version not reported'}"], [
                *editor.PIXI_EXTENSION_WHY.splitlines(),
                "",
                "This uninstalls it from every VS Code profile that has it, and",
                "takes out the setting it may have written, after asking:",
                "",
                f"    {RETIRE_PIXI}",
            ], fix=[f"    {RETIRE_PIXI}"]))

    # An extension that breaks the course arrangement is worth saying before an
    # extension that is merely missing: this one is already doing damage.
    clashing = [c for c in editor.conflicts(_published_conflicts(ctx))
                if c.id.lower() in installed and c.id.lower() != PIXI_EXTENSION]
    if clashing:
        findings.append(Finding(
            WARN, EDITOR, "VS Code has an extension that conflicts with the course setup",
            [conflict.id for conflict in clashing],
            [line for conflict in clashing for line in conflict.why.splitlines()] + [
                "", "`im update` removes these and says what it did.",
            ], fix=["Run `im update`, which removes it and says what it did."]))

    missing = [(key, name) for key, name in EXTENSIONS if key not in installed]
    if not missing:
        findings.append(Finding(
            OK, EDITOR, "VS Code has the extensions the course uses",
            [f"{key}  {installed[key] or 'version not reported'}" for key, _ in EXTENSIONS]))
        return findings

    findings.append(Finding(WARN, EDITOR, "VS Code is missing an extension the course needs",
                    [f"{key}  ({name})" for key, name in missing], [
                        "Without these, VS Code opens a notebook but cannot run it, and the",
                        "kernel picker stays empty. With the course folder open in VS Code,",
                        "open the Extensions panel on the left, search '@recommended' and",
                        "install what it lists. Or from a terminal:",
                        "",
                        *(f"    code --install-extension {key}" for key, _ in missing),
                        "",
                        "Close the Get Started pages they open, and do not click \"Create",
                        "Environment\" there: the course environment is already built.",
                    ], fix=[*(f"    code --install-extension {key}" for key, _ in missing)]))
    return findings


def course_of(folder: Path, course: Path) -> bool:
    """Whether `folder`, inside `course`, belongs to it and not to a course of its own.

    A folder with its own pyproject.toml between it and the course folder is
    a project in its own right, which is what the book's repository looks like
    from the inside: opening that is opening the right folder.
    """
    for step in [folder, *folder.parents]:
        if same_folder(step, course):
            return True
        if (step / MARKER).is_file():
            return False
    return False


def vscode_folder_check(ctx: Context) -> Finding | None:
    """Whether VS Code has been opening the course folder, or a folder inside it.

    Everything the course folder does for VS Code starts from the folder VS
    Code has open. The settings are read from .vscode in that folder and no
    other, and the environment is looked for from there downward and never
    upward. Open `week1` instead of the course folder and .venv is one level
    above the search, so it never appears in the kernel picker, the
    folder's interpreter entry is never read, and none of the course
    settings apply.

    The terminal cannot see this. `im` finds the course folder by walking up
    from wherever it is run, so every command works in that window, which makes
    this one worth saying from here: the student is told everything is fine
    by the terminal while the editor next to it is not.

    Only the most recent use counts. A student who opened `week1` once, was
    told, and has opened the course folder since has nothing left to fix.
    """
    if ctx.folder is None or ctx.ci:
        return None

    opened = [o for o in editor.opened_folders(ctx.vscode_data) if is_dir(o.folder)]
    course_used = max((o.when for o in opened if same_folder(o.folder, ctx.folder)),
                      default=None)
    inside = [o for o in opened
              if not same_folder(o.folder, ctx.folder)
              and within(o.folder, ctx.folder) and course_of(o.folder, ctx.folder)
              and (course_used is None or o.when > course_used)]

    if not inside:
        if course_used is None:
            return None
        return Finding(OK, EDITOR, "VS Code opens the course folder itself",
                       [str(ctx.folder)])

    def shown(folder: Path) -> str:
        try:
            return str(folder.resolve().relative_to(ctx.folder.resolve()))
        except (OSError, ValueError):
            return str(folder)

    inside.sort(key=lambda o: o.when, reverse=True)
    return Finding(
        WARN, EDITOR, "VS Code has been opening a folder inside your course folder",
        [f"opened       {shown(o.folder)}" for o in inside] +
        [f"instead of   {ctx.folder}"], [
            "VS Code reads the course settings, and looks for the course Python,",
            "only from the folder it has open. Opened on a folder inside the",
            "course folder, it finds neither: .venv is one level up from where it",
            "looks, so the kernel picker never offers the course environment and",
            "VS Code falls back to whatever other Python it can find.",
            "",
            "The terminal does not notice, because `im` and `uv` look for the",
            "course folder upward from wherever they are run.",
            "",
            "In VS Code, choose File -> Open Folder and pick the course folder",
            "itself, the one with pyproject.toml and .venv in it:",
            "",
            f"    {ctx.folder}",
            "",
            "Then open notebooks from the Explorer on the left, where the folders",
            "inside it are still there to click on.",
        ], fix=["In VS Code, choose File -> Open Folder and pick your course folder",
                "itself, not a folder inside it:",
                "",
                f"    {ctx.folder}"])


def projects_entry(settings: dict) -> tuple[str, object]:
    """What the folder's settings say about its interpreter, and the entry that says it.

    "ok" when `python-envs.pythonProjects` has an entry for the folder itself
    that names the venv manager; "changed" when it has an entry for the folder
    naming something else, which is what the extension writes when a student
    picks another interpreter; "missing" otherwise.
    """
    listed = settings.get(PROJECTS_SETTING)
    if not isinstance(listed, list):
        return "missing", None
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path", "")).strip().replace("\\", "/")
        if path not in PROJECT_PATHS:
            continue
        return ("ok" if entry.get("envManager") == VENV_MANAGER else "changed"), entry
    return "missing", None


def reload_lines() -> list[str]:
    """What has to follow any change to the interpreter, in VS Code itself."""
    return ["Then, in VS Code, open the Command Palette (Cmd/Ctrl+Shift+P) and run",
            "\"Developer: Reload Window\"."]


def interpreter_entry_findings(ctx: Context, settings: dict) -> list[Finding]:
    """Whether the folder's settings still make .venv its interpreter, and `--fix`.

    The entry is shipped in the zip and merged back by `im update`. It goes
    missing when a student's own settings.json predates it, and it changes
    when a student picks another interpreter from the status bar, which the
    Python Environments extension records by rewriting it. Either way VS Code
    then runs notebooks and files on some other Python.
    """
    status, entry = projects_entry(settings)
    ctx.projects_entry = status
    if status == "ok":
        return []

    if status == "missing":
        title = "VS Code is not told to use .venv for this folder"
        detail = [f"{PROJECTS_SETTING} has no entry for the folder"]
        why = ["The folder's settings.json should name .venv as the folder's",
               "interpreter, above anything chosen elsewhere. Without it VS Code",
               "usually still finds .venv by itself, unless a Python has been chosen",
               "in your own settings or picked by hand, and then it uses that."]
    else:
        title = "VS Code has been switched to another Python for this folder"
        detail = [f"{PROJECTS_SETTING} says {json.dumps(entry)}"]
        why = ["The folder's settings.json named .venv as its interpreter, and the",
               "entry now names something else. That is what VS Code writes when",
               "another interpreter is picked by hand, from the status bar or from",
               "\"Python: Select Interpreter\". Notebooks and files then run on that",
               "Python, which does not have the course's packages."]

    if ctx.fix:
        try:
            from .environment import restore_interpreter_entry
            changed = restore_interpreter_entry(ctx.folder)
        except Exception as error:                  # noqa: BLE001 - reported, never fatal
            return [Finding(WARN, EDITOR, title, detail + [f"--fix failed: {error}"], why + [
                "", "`im doctor --fix` could not put it back. `im update` merges it in",
                "with the rest of the course's settings:", "", "    im update",
            ], fix=["`im doctor --fix` could not put it back. Try:", "", "    im update"])]
        if changed:
            return [Finding(WARN, EDITOR, "The folder's interpreter is .venv again",
                            detail + [f"{PROJECTS_SETTING} was put back in .vscode/settings.json"], [
                                *why, "",
                                "`im doctor --fix` has put the entry back. VS Code only reads it",
                                "when the window is reloaded:", "", *reload_lines(),
                            ], fix=["The entry is back in .vscode/settings.json.", *reload_lines()])]

    return [Finding(WARN, EDITOR, title, detail, [
        *why,
        "",
        "Put the entry back, which changes nothing else in the file:",
        "",
        "    im doctor --fix",
        "",
        *reload_lines(),
        "",
        "Or, in VS Code, click the Python version in the status bar and choose",
        "the starred .venv.",
    ], fix=["    im doctor --fix", "", *reload_lines()])]


def servable(venv: Path) -> dict[str, Path]:
    """Widget modules the environment can serve out of itself, by name, found
    the way VS Code finds them."""
    found: dict[str, Path] = {}
    share = venv / "share" / "jupyter"
    try:
        entries = sorted(share.glob("nbextensions/*/extension.js"))
    except OSError:
        entries = []
    for entry in entries:
        try:
            text = entry.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for pattern in REQUIRE_PATTERNS:
            start = text.find(pattern)
            if start == -1:
                continue
            # The require config is one object; take it whole, then the
            # innermost group in it, which is where the names are.
            opening = text.index("{", start + len(pattern) - 1)
            depth, cursor = 0, opening
            while cursor < len(text):
                depth += (text[cursor] == "{") - (text[cursor] == "}")
                if depth == 0:
                    break
                cursor += 1
            groups = text[opening:cursor + 1].split("{")
            for line in groups[len(groups) - 1].split("}")[0].split(","):
                name, _, target = line.partition(":")
                name, target = name.strip().strip("\"'"), target.strip().strip("\"'")
                if name and target:
                    found[name] = share / (target + ".js")
            break
    return {name: path for name, path in found.items() if is_file(path)}


def widget_requests(python: Path, pyproject: Path) -> dict[str, list[str]] | None:
    """Widget modules the folder's packages ask the front end for, each with who asks.

    Asked of the environment's own Python, because only it has the packages;
    None when it would not answer or has no ipywidgets to ask.
    """
    said = run_briefly([python, "-c", WIDGET_PROBE, pyproject], 120)
    if said is None:
        return None
    lines = [line for line in said.splitlines() if line.strip()]
    try:
        answer = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def widget_findings(ctx: Context, settings: dict) -> list[Finding]:
    """Whether the folder's instruction to fetch no widget code still holds.

    Ported from the pixi-era folder's .check_vscode.py, which a student had to
    remember to run. The folder ships `jupyter.widgetScriptSources` empty, to
    override any user-level answer to VS Code's one-time offer to download
    widget code from a CDN: a download that is neither answered nor refused,
    which is what a VPN, a firewall or a content blocker produces, leaves a
    widget waiting forever. Empty means every widget's code has to be in .venv,
    and this checks that it is.
    """
    sources = settings.get(WIDGET_SOURCES)
    if sources is None:
        return [Finding(WARN, EDITOR, f"The folder no longer sets {WIDGET_SOURCES}", [], [
            "So VS Code uses whatever this machine once answered to its offer to",
            "download widget code, and a widget can then wait for ever for a",
            "download that never arrives. `im update` puts the course's setting",
            "back.",
        ], fix=["    im update"])]
    if not isinstance(sources, list) or sources:
        return [Finding(WARN, EDITOR, "The folder lets VS Code download widget code",
                        [f"{WIDGET_SOURCES} is {json.dumps(sources)}"], [
                            "That is not what the course ships. A download that is refused",
                            "fails quickly, but one that is neither answered nor refused —",
                            "what a VPN, an outbound firewall or a content blocker produces",
                            "— leaves a widget waiting for an answer that never comes. `im",
                            "update` puts the setting back.",
                        ], fix=["    im update"])]
    if ctx.env_python is None:
        return []

    venv = uvenv.venv_dir(ctx.folder)
    here = servable(venv)
    asked = widget_requests(ctx.env_python, ctx.folder / MARKER)
    if asked is None:
        return [Finding(OK, EDITOR, "Widget code is served out of the environment",
                        sorted(here) or ["(no widget code found in it)"])]
    missing = {name: who for name, who in asked.items() if name not in here}
    if not missing:
        return [Finding(OK, EDITOR, "Widgets will draw without downloading anything",
                        sorted(asked))]
    return [Finding(WARN, EDITOR, "A widget in this folder will not draw, and will not say why",
                    [f"{name}  (asked for by {', '.join(sorted(who))})"
                     for name, who in sorted(missing.items())], [
                        f"The folder sets {WIDGET_SOURCES} to nothing, which tells VS Code",
                        "to draw widgets using only the code in .venv, and .venv does not",
                        "have all of it. Building the environment again usually fixes it:",
                        "",
                        *rebuild_lines(ctx),
                        "",
                        "If it does not, a package is missing its front-end code; bring",
                        "this to class.",
                    ], fix=["Build the environment again:", "", *rebuild_lines(ctx),
                            "", "If that does not fix it, bring this to class."])]


def vscode_settings_check(ctx: Context) -> list[Finding]:
    """Whether the folder's .vscode/settings.json still says what the course ships.

    Two things in it matter enough to check: the entry that makes .venv the
    folder's interpreter, and the instruction to draw widgets from .venv only.
    Both are files in the folder rather than anything VS Code keeps, so this
    runs under --ci too, where it checks what the zip ships.
    """
    if ctx.folder is None:
        return []

    path = ctx.folder.joinpath(*SETTINGS_FILE)

    # The copy the book is built from keeps this folder under its undotted name
    # and only becomes .vscode in the download. Saying it is missing on every
    # run in the one place the course is written would teach whoever reads it
    # to ignore this.
    if not path.exists() and ctx.folder.joinpath(*AUTHORING_SETTINGS).is_file():
        return []

    if not path.exists():
        return [Finding(WARN, EDITOR, "Your course folder has no .vscode/settings.json",
                        [str(path)], [
                            "VS Code reads that file the moment you open the folder, and",
                            "everything the course arranges for the editor is in it: that",
                            "the folder's Python is .venv, where a notebook runs from, where",
                            "widget code comes from. Without it VS Code falls back to its",
                            "own guesses.",
                            "",
                            "`im update` puts the folder's own files back.",
                        ], fix=["Run `im update`, which puts the folder's own files back."])]

    settings, error = read_settings(path)
    if settings is None:
        return [Finding(WARN, EDITOR, "Your .vscode/settings.json could not be read",
                        [str(path), error or ""], [
                            "It is not valid settings, usually after an edit that lost a",
                            "comma or a quote. VS Code ignores a file it cannot read, so",
                            "none of the course's settings apply. `im update` merges the",
                            "course's settings back into it and keeps a copy of yours.",
                        ], fix=["    im update"])]

    findings = interpreter_entry_findings(ctx, settings) + widget_findings(ctx, settings)
    if not [finding for finding in findings if finding.status != OK]:
        findings.insert(0, Finding(OK, EDITOR, "This folder is set up for VS Code",
                                   [f"interpreter  .venv ({PROJECTS_SETTING})",
                                    f"widgets      from .venv only ({WIDGET_SOURCES} is empty)"]))
    return findings


def user_settings_check(ctx: Context) -> list[Finding]:
    """What the student's own VS Code settings say about which Python to use.

    Three user settings can beat the folder's choice of .venv. The first is
    serious: `python.useEnvironmentsExtension: false`, which im-pixi-vscode
    offered to write "globally", switches off the extension that finds .venv at
    all, in every folder on the machine. The other two, a default interpreter
    path and a default environment manager, would beat VS Code's automatic pick
    of .venv, and are outranked by the folder's pythonProjects entry, so they
    only matter when that entry is missing.

    Read and reported, never changed: the student's settings are theirs, and
    the repair belongs to `im retire-pixi`, which keeps a copy and says what it
    did. Every profile's settings are read, since the pixi extension's write
    lands in whichever profile was open.
    """
    if ctx.ci:
        return []
    data = ctx.vscode_data or editor.user_data_dir(ctx.system)
    try:
        files = editor.user_settings_files(data)
    except OSError:
        return []
    if not files:
        return []

    off: list[Path] = []
    outranking: list[str] = []
    for path in files:
        settings, _ = read_settings(path)
        if settings is None:
            continue
        if settings.get(editor.ENVIRONMENTS_SWITCH) is False:
            off.append(path)
        for key in editor.OUTRANKING:
            if key in settings:
                outranking.append(f"{key} = {json.dumps(settings[key])}  ({path})")

    findings: list[Finding] = []
    if off:
        findings.append(Finding(
            FAIL, EDITOR, "Your VS Code settings switch off the Python Environments extension",
            [f'"{editor.ENVIRONMENTS_SWITCH}": false in {path}' for path in off], [
                "That extension is what finds the course's .venv and activates it in",
                "VS Code's terminal. The pixi version of the course offered to switch",
                "it off for the whole editor, and that setting is still here, so no",
                "folder on this machine gets its environment found.",
                "",
                "This takes the setting out, keeping a copy of the file, along with",
                "whatever else the pixi version left behind, after asking:",
                "",
                f"    {RETIRE_PIXI}",
                "",
                "Or by hand: Command Palette -> \"Preferences: Open User Settings",
                f"(JSON)\", and delete the line with {editor.ENVIRONMENTS_SWITCH} in it.",
                "",
                *reload_lines(),
            ], fix=[f"    {RETIRE_PIXI}", "", *reload_lines()]))

    if outranking:
        if ctx.projects_entry == "ok":
            findings.append(Finding(OK, EDITOR,
                                    "Your VS Code settings name a default Python, which this folder overrides",
                                    outranking))
        else:
            findings.append(Finding(
                WARN, EDITOR, "Your VS Code settings choose a Python that beats .venv here",
                outranking, [
                    "These are your own settings, for every folder. Normally the course",
                    "folder's own settings outrank them, but the entry that does that is",
                    "missing or changed (see the finding about it above), so VS Code",
                    "uses these instead of .venv.",
                    "",
                    "Putting the folder's entry back is enough:",
                    "",
                    "    im doctor --fix",
                    "",
                    *reload_lines(),
                ], fix=["    im doctor --fix", "", *reload_lines()]))

    if not findings:
        findings.append(Finding(OK, EDITOR, "Your VS Code settings leave the Python to the folder",
                                [str(path) for path in files]))
    return findings


def _published_conflicts(ctx: Context) -> bytes | None:
    """The course folder's own list of conflicting extensions, if it is there.

    `im doctor` reads the copy on disk rather than fetching one: it is the
    command for a machine that may have no working network, and `im update`
    keeps this file current whenever there is one.
    """
    folder = getattr(ctx, "folder", None)
    if folder is None:
        return None
    try:
        return (Path(folder) / editor.CONFLICTS_FILE).read_bytes()
    except OSError:
        return None


# In the order a student should read them, which is also the order they run in:
# what this machine is, where they are, what is installed, and only then the
# two things that are somebody else's fault, and the editor last.
CHECKS = (
    machine_check,
    version_check,
    folder_check,
    leftovers_check,
    path_checks,
    writable_check,
    disk_check,
    uv_check,
    shell_checks,
    environment_check,
    moved_check,
    sync_check,
    activation_check,
    workspace_check,
    security_check,
    proxy_check,
    network_check,
    vscode_check,
    vscode_folder_check,
    vscode_settings_check,
    user_settings_check,
)
