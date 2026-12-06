"""`im retire-pixi`: clearing away what the pixi version of the course left behind.

Until 2026 the course environment was built by pixi, and a student who took the
course then and is taking it again (a retake, a re-exam, a TA) has a pixi-era
course folder, a VS Code extension written for it, a user setting that
extension wrote, possibly a `pixi global` copy of `im`, and a line in their
shell's startup files. None of it breaks the new uv folder on its own, but two
pieces of it get in the way:

The extension, munch-group.im-pixi-vscode, and the setting it offered to write
"globally", `"python.useEnvironmentsExtension": false`, switch off the Python
Environments extension for every folder on the machine, and that extension is
what finds the new folder's .venv. And an old 0.1 `im` in ~/.pixi/bin wins in
any terminal that has not activated the new folder, where it asks the conda
channel for a newer version, finds the 0.2 release, cannot install it into a
pixi folder capped below 0.2, and stops every command the student types.

So this command removes exactly those traces and nothing else. It is a command
of its own, run once, rather than something `im update` does on the side,
because it deletes things, and a student should see the list and say yes.

It never converts an old folder into a new one. Step 3 of the setup chapter
always gives a fresh uv folder, and the old one has been moved aside to
`instructing-machines-old-<time>`; converting that would only build a second
.venv inside an archive. The student copies their notebooks across by hand. So
in an old folder this removes the pixi environment and the pixi files, and
leaves every notebook, the data, the week folders and the projects exactly as
they were.

~/.pixi itself is never touched, apart from asking pixi to uninstall the
course's own global `im`: BSF and other courses use pixi too.

It runs as `uvx --from im-course-tools@latest im retire-pixi`, with no course
environment at all, so it needs nothing from one: everything here is plain
Python and the `code` and `pixi` commands, each of which may be missing.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import editor

# What the pixi course left inside a course folder, every one of it rebuilt or
# replaced by the uv folder and none of it anybody's work. The .backup copies
# are the ones `im update` made of these.
PIXI_FILES = (".pixi", "pixi.toml", "pixi.lock", ".pin_pixi_path.py")
BACKUPS = tuple(f"{name}.backup" for name in PIXI_FILES[1:])
CACHE = "__pycache__"

# What `.pixi` is renamed to on Windows before it is deleted (see `remove`).
RETIRED = ".pixi-retired-"

# Files that only a course folder has, used to recognise one whose pixi.toml is
# gone but whose .pixi environment is still there (a half-finished earlier run,
# or a student who deleted the manifest by hand).
COURSE_FILES = (".check_env.py", ".check_vscode.py", ".pin_pixi_path.py",
                ".pin_shell_path.py", ".im-conflicts.json", "widget-check.ipynb")

COURSE_NAME = "instructing-machines"

# The `pixi global` environment `pixi global install im-course-tools` made.
GLOBAL_ENV = "im-course-tools"

# The line .pin_shell_path.sh and .pin_shell_path.py wrote above each block
# they added to a shell startup file. The block after it is one of three: the
# PATH line for ~/.pixi/bin (a `case ... esac` for sh-like shells, a single
# `fish_add_path` for fish), or a "bridge" making a login file read the rc
# file. Only the first kind is about pixi, so only blocks that mention
# .pixi/bin are removed; a bridge is useful for anything else in the rc file
# and is left alone.
SHELL_MARKER = "# Added for the Instructing Machines course by `pixi run check`."


# --- which folders --------------------------------------------------------- #

def pixi_workspace_name(manifest: Path) -> str | None:
    """The `name` in a pixi.toml's [workspace] (or older [project]) table."""
    try:
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        try:
            loaded = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return None
        for table in ("workspace", "project"):
            name = (loaded.get(table) or {}).get("name")
            if name:
                return name
        return None
    for table in ("workspace", "project"):
        found = re.search(rf"^\[{table}\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
        if found:
            name = re.search(r"""^name\s*=\s*["']([^"']+)["']""", found.group(1), re.M)
            if name:
                return name.group(1)
    return None


def is_pixi_course_folder(folder: Path, home: Path | None = None,
                          environ: dict | None = None) -> bool:
    """Whether `folder` is a course folder from the pixi years.

    Either its pixi.toml names the course, or it has a .pixi environment beside
    files only a course folder has or under a course folder's name, or it holds
    what an earlier run of this command renamed a .pixi to.
    Never the home folder or anything above it, and never a folder whose .pixi
    is pixi's own home: that .pixi holds every global tool pixi has installed,
    and deleting it is not this command's business.
    """
    try:
        folder = folder.resolve()
        if not folder.is_dir():
            return False
    except OSError:
        return False
    home = (home or Path.home()).resolve()
    if folder == home or folder in home.parents:
        return False
    if (folder / ".pixi").resolve() == pixi_home(home, environ).resolve():
        return False
    # Never a git working tree. A student's course folder is unpacked from a
    # zip and has no .git; a folder that has one is somebody's repository. The
    # case this is here for is the book's own repository, which is cloned to
    # ~/instructing-machines -- exactly where find_folders looks -- and whose
    # authoring pixi.toml carries the course's name too.
    if (folder / ".git").exists():
        return False
    has_course_file = any((folder / name).exists() for name in COURSE_FILES)
    # A pixi.toml naming some other project is some other project, whatever the
    # folder is called. One naming the course still needs a file only a
    # student's course folder has, because the name alone is shared with the
    # book repository's authoring manifest.
    if (folder / "pixi.toml").is_file():
        return pixi_workspace_name(folder / "pixi.toml") == COURSE_NAME and has_course_file
    # A .pixi-retired-* folder is this command's own handiwork from a run that
    # was stopped part way, so it is a course folder by definition.
    try:
        if any(folder.glob(RETIRED + "*")):
            return True
    except OSError:
        return False
    # Otherwise a .pixi beside something only a course folder has, or in a
    # folder named the way the setup chapter names course folders.
    return (folder / ".pixi").is_dir() and (
        folder.name.startswith(COURSE_NAME) or has_course_file)


def find_folders(home: Path | None = None, windows: bool | None = None,
                 roots: list[Path] | None = None,
                 environ: dict | None = None) -> list[Path]:
    """The old course folders in the places the setup chapter puts them.

    ~/instructing-machines-old-* is where step 3 moves an old folder aside;
    ~/instructing-machines is where the course folder lives, and is a pixi one
    only for a student who has not done step 3 yet. On Windows the same two
    names directly under C:\\. Only pixi-era course folders are returned.
    """
    home = home or Path.home()
    windows = sys.platform == "win32" if windows is None else windows
    if roots is None:
        roots = [Path("C:\\")] if windows else []
    found = []
    for base in [home, *roots]:
        try:
            candidates = sorted(base.glob(f"{COURSE_NAME}-old-*"))
        except OSError:
            candidates = []
        candidates.append(base / COURSE_NAME)
        for candidate in candidates:
            if candidate not in found and is_pixi_course_folder(candidate, home, environ):
                found.append(candidate)
    return found


def removable(folder: Path) -> list[Path]:
    """What there is left to remove in one old folder, in the order it goes."""
    names = [*PIXI_FILES, *BACKUPS, CACHE]
    found = []
    try:
        found += sorted(folder.glob(RETIRED + "*"))
    except OSError:
        pass
    for name in names:
        path = folder / name
        if path.exists() or path.is_symlink():
            found.append(path)
    return found


# --- removing ---------------------------------------------------------------- #

def _rmtree(path: Path) -> None:
    """shutil.rmtree, making read-only files writable when Windows refuses them.

    conda packages unpack some files read-only, and Windows will not delete a
    read-only file. A file that still will not go raises, naming itself.
    """
    def writable_and_again(function, target, *_):
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        function(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=writable_and_again)
    else:                                        # pragma: no cover - older Pythons
        shutil.rmtree(path, onerror=writable_and_again)


def remove(path: Path, windows: bool, pid: int | None = None) -> str | None:
    """Remove one file or folder. None when it is gone, or what stopped it.

    On Windows a .pixi folder is renamed aside first, to `.pixi-retired-<pid>`.
    Deleting tens of thousands of files takes a while and stops at the first one
    something has open, and a folder half deleted under its own name looks to
    VS Code and to pixi like a broken environment rather than no environment.
    Renamed, it is out of their sight at once; whatever is left of it after a
    failure is found by name and finished on the next run.

    A symbolic link is removed as a link, and what it points to is left alone.
    """
    pid = os.getpid() if pid is None else pid
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
            return None
        if windows and path.name == ".pixi":
            aside = path.with_name(f"{RETIRED}{pid}")
            os.replace(path, aside)
            path = aside
        _rmtree(path)
    except FileNotFoundError:
        return None
    except OSError as error:
        where = getattr(error, "filename", None) or path
        return f"{where}: {error.strerror or error}"
    return None


# --- the machine ------------------------------------------------------------- #

def pixi_home(home: Path | None = None, environ: dict | None = None) -> Path:
    """Where pixi keeps its global tools: $PIXI_HOME, or ~/.pixi."""
    environ = os.environ if environ is None else environ
    home = home or Path.home()
    return Path(environ["PIXI_HOME"]) if environ.get("PIXI_HOME") else home / ".pixi"


def global_install(home: Path | None = None, environ: dict | None = None,
                   which=shutil.which) -> tuple[bool, Path | None]:
    """Whether the course's `pixi global` im is installed, and the pixi to remove it with.

    `pixi global install im-course-tools` makes an environment called
    im-course-tools under the pixi home's envs/ folder, so that folder is the
    question asked. Asking `pixi global list` would mean running pixi just to
    find out whether to run pixi.
    """
    base = pixi_home(home, environ)
    exists = (base / "envs" / GLOBAL_ENV).is_dir()
    found = which("pixi")
    if found:
        return exists, Path(found)
    for name in ("pixi", "pixi.exe"):
        candidate = base / "bin" / name
        if candidate.is_file():
            return exists, candidate
    return exists, None


def shell_files(home: Path | None = None, environ: dict | None = None) -> list[Path]:
    """Every shell startup file .pin_shell_path could have written to, that exists."""
    home = home or Path.home()
    environ = os.environ if environ is None else environ
    zdot = Path(environ["ZDOTDIR"]).expanduser() if environ.get("ZDOTDIR") else home
    candidates = [zdot / ".zshenv", zdot / ".zprofile", zdot / ".zshrc",
                  home / ".bash_profile", home / ".bash_login", home / ".profile",
                  home / ".bashrc", home / ".config" / "fish" / "config.fish"]
    found = []
    for candidate in dict.fromkeys(candidates):
        try:
            if candidate.is_file():
                found.append(candidate)
        except OSError:
            continue
    return found


def without_pixi_lines(text: str) -> tuple[str, int]:
    """The text less every pixi PATH block the course added, and how many went.

    A block is the marker line and what follows it: a `case ... esac` or a
    `fish_add_path`, and only when it mentions .pixi/bin. The blank line the
    script put above the marker goes with it. Anything else under the marker
    (the login-file bridge) stays.
    """
    lines = text.split("\n")
    kept: list[str] = []
    removed = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() != SHELL_MARKER or index + 1 >= len(lines):
            kept.append(line)
            index += 1
            continue
        following = lines[index + 1].strip()
        end = None
        if following.startswith("case ") and ":$PATH:" in following:
            for later in range(index + 1, len(lines)):
                if lines[later].strip() == "esac":
                    end = later
                    break
        elif following.startswith("fish_add_path"):
            end = index + 1
        if end is None or not any(".pixi/bin" in lines[at].replace("\\", "/")
                                  for at in range(index + 1, end + 1)):
            kept.append(line)
            index += 1
            continue
        if kept and not kept[-1].strip():
            kept.pop()
        removed += 1
        index = end + 1
    return "\n".join(kept), removed


def pixi_lines_in(paths: list[Path]) -> list[Path]:
    found = []
    for path in paths:
        try:
            if without_pixi_lines(path.read_text(encoding="utf-8"))[1]:
                found.append(path)
        except (OSError, UnicodeDecodeError):
            continue
    return found


def tilde(path: Path, home: Path) -> str:
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def run_quietly(command: list[str]) -> tuple[int, str]:
    try:
        finished = subprocess.run([str(part) for part in command], capture_output=True,
                                  text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as error:
        return 1, str(error)
    return finished.returncode, (finished.stdout or "") + (finished.stderr or "")


# --- the whole command ------------------------------------------------------- #

LOCKED_ADVICE = ("Something still has it open. Close VS Code (every window), then run\n"
                 "this again from a plain Terminal or PowerShell window.")


def retire(folders: list[Path], echo, ask, yes: bool = False, shell: bool = False,
           home: Path | None = None, windows: bool | None = None,
           environ: dict | None = None, data: Path | None = None,
           code: Path | None = None, which=shutil.which, runner=run_quietly,
           roots: list[Path] | None = None, pid: int | None = None) -> int:
    """Find what is left of the pixi course, list it, ask, and remove it.

    Every step looks before it acts, so a run after a partial failure picks up
    where that one stopped, and a run with nothing left to do says so and
    changes nothing. Returns 1 if anything could not be removed.

    Everything outside this machine's own home folder and VS Code is injectable
    for the tests: where home is, which platform, the environment variables,
    VS Code's data folder and command, and what runs pixi.
    """
    home = home or Path.home()
    windows = sys.platform == "win32" if windows is None else windows
    environ = os.environ if environ is None else environ

    # Which folders. Named ones are checked and a wrong one stops everything,
    # because somebody who names a folder this does not recognise has mistaken
    # something, and guessing which half of the request they meant is worse
    # than doing neither.
    if folders:
        chosen = []
        for folder in folders:
            folder = Path(folder).expanduser()
            if not is_pixi_course_folder(folder, home, environ):
                echo(f"{folder} does not look like a course folder from the pixi")
                echo("version of the course, so I will not touch it. Nothing has been changed.")
                return 1
            chosen.append(folder.resolve())
    else:
        chosen = find_folders(home, windows, roots, environ)
    in_folders = {folder: removable(folder) for folder in chosen}
    in_folders = {folder: paths for folder, paths in in_folders.items() if paths}

    # The machine.
    extension = [editor.Conflict(editor.PIXI_EXTENSION, editor.PIXI_EXTENSION_WHY)]
    code = code or editor.code_command()
    profiles_with_it = editor.where_installed(extension, code, data) if code else []
    switched_off = editor.switched_off_here(data)
    has_global, pixi = global_install(home, environ, which)
    startup = [] if windows else pixi_lines_in(shell_files(home, environ))
    outranking = editor.outranking_here(data)

    work = (in_folders or profiles_with_it or switched_off or has_global
            or (shell and startup))
    if not work:
        echo("Nothing from the pixi version of the course is left on this computer.")
        if startup:
            echo("")
            echo("Apart from the line that put pixi on your PATH, in:")
            for path in startup:
                echo(f"    {tilde(path, home)}")
            echo("It is harmless. Run this again with --shell to remove it too.")
        say_outranking(outranking, echo)
        return 0

    echo("This will remove:")
    for folder, paths in in_folders.items():
        echo("")
        echo(f"  In {folder}:")
        for path in paths:
            echo(f"    {path.name}{'/' if path.is_dir() and not path.is_symlink() else ''}")
    if profiles_with_it or switched_off or has_global or (shell and startup):
        echo("")
        echo("  On this computer:")
    for profile, _ in profiles_with_it:
        where = f"the VS Code profile '{profile}'" if profile else "VS Code"
        echo(f"    the VS Code extension {editor.PIXI_EXTENSION}, from {where}")
    for path in switched_off:
        echo(f'    "{editor.ENVIRONMENTS_SWITCH}": false, from {tilde(path, home)}')
    if has_global:
        echo(f"    the `pixi global` copy of im ({GLOBAL_ENV}); the rest of pixi stays")
    if shell:
        for path in startup:
            echo(f"    the pixi PATH line the course added to {tilde(path, home)}")
    echo("")
    if in_folders:
        echo("Your notebooks, data, week folders and projects are not touched.")
    if startup and not shell:
        echo("The line that put pixi on your PATH is left alone (it is harmless);")
        echo("run this again with --shell to remove it too.")
    echo("")
    if not yes and not ask("Go ahead?"):
        echo("Nothing has been changed.")
        return 0

    failed = False
    for folder, paths in in_folders.items():
        problems = [problem for problem in (remove(path, windows, pid) for path in paths)
                    if problem]
        if problems:
            failed = True
            echo("")
            echo(f"Could not finish in {folder}:")
            for problem in problems:
                echo(f"    {problem}")
            echo(LOCKED_ADVICE)
        else:
            echo(f"Cleared the pixi files out of {folder}.")

    if profiles_with_it:
        editor.remove_conflicts(extension, echo, data, code)
        if editor.where_installed(extension, code, data):
            failed = True
    if switched_off:
        editor.repair_user_settings(echo, data)
        if editor.switched_off_here(data):
            failed = True

    if has_global:
        echo("")
        if pixi is None:
            failed = True
            echo("The `pixi global` copy of im is installed, but I could not find pixi")
            echo(f"to remove it with. Delete {pixi_home(home, environ) / 'envs' / GLOBAL_ENV}")
            echo("yourself, or bring this message to class.")
        else:
            status, output = runner([str(pixi), "global", "uninstall", GLOBAL_ENV])
            if status == 0:
                echo("Removed the `pixi global` copy of im.")
            else:
                failed = True
                echo("Could not remove the `pixi global` copy of im:")
                for line in output.strip().splitlines()[-5:]:
                    echo(f"    {line}")

    if shell:
        for path in startup:
            try:
                text = path.read_text(encoding="utf-8")
                edited, _ = without_pixi_lines(text)
                backup = editor.timestamped_backup(path)
                path.write_text(edited, encoding="utf-8")
            except (OSError, UnicodeDecodeError) as error:
                failed = True
                echo(f"Could not edit {tilde(path, home)}: {error}")
                continue
            echo(f"Removed the pixi PATH line from {tilde(path, home)} "
                 f"(your old copy is {backup.name}).")

    say_outranking(outranking, echo)
    echo("")
    if failed:
        echo("Some of that could not be done; see above. Running this again is safe.")
        return 1
    echo("Done. Copy your own notebooks and week folders across from the old")
    echo("folder in Finder or Explorer. Do not open the old folder in VS Code.")
    return 0


def say_outranking(found: list[tuple[Path, str]], echo) -> None:
    """Name the user settings that would beat the folder's .venv, without changing them."""
    if not found:
        return
    echo("")
    echo("Your own VS Code settings also choose a Python for every folder:")
    for path, key in found:
        echo(f'    "{key}" in {path}')
    echo("The course folder overrides these, so they are left alone. If VS Code")
    echo("ever shows the wrong Python in the course folder, delete them.")
