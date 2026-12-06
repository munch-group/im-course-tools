"""Where uv is, which folder is a uv course folder, and where its Python lives.

Every part of the package that touches the environment needs these answers:
`im update` to run `uv sync`, `im doctor` to check what it built, `im
retire-pixi` to tell a uv folder from a pixi one. They live in one module so
there is one answer to each question rather than one per caller.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# The `[project] name` in the course folder's pyproject.toml. A bare
# pyproject.toml is far too common to mark a folder as *the* course folder, so
# the name has to match as well.
COURSE_NAME = "instructing-machines"

# The environment `uv sync` builds, inside the course folder.
VENV = ".venv"

# The oldest uv the course folder's `required-version` allows. `system-certs`
# arrived in 0.11; an older uv fails on the setting rather than ignoring it.
MIN_UV = (0, 11)

UV_EXE = "uv.exe" if sys.platform == "win32" else "uv"


def uv_locations(home: Path | None = None, environ: dict | None = None) -> list[Path]:
    """Where the uv installer puts uv, in the order the installer itself tries.

    The installer prefers $XDG_BIN_HOME, then $XDG_DATA_HOME/../bin, then
    ~/.local/bin (and on Windows %USERPROFILE%\\.local\\bin). Only the ones that
    exist are returned. A student who has just installed uv and has not opened a
    new terminal has uv here and not on PATH, which is why this is asked
    before PATH rather than after it.
    """
    home = home or Path.home()
    environ = os.environ if environ is None else environ
    directories = []
    if environ.get("XDG_BIN_HOME"):
        directories.append(Path(environ["XDG_BIN_HOME"]))
    if environ.get("XDG_DATA_HOME"):
        directories.append(Path(environ["XDG_DATA_HOME"]).parent / "bin")
    directories.append(home / ".local" / "bin")
    candidates = [directory / name for directory in directories for name in ("uv", "uv.exe")]
    return [path for path in candidates if path.is_file()]


def find_uv(home: Path | None = None) -> Path | None:
    """The uv to run: the installer's copy first, then whatever PATH offers.

    The installer's copy wins because another uv earlier on PATH -- Homebrew,
    pip, winget, an old ~/.cargo/bin -- may be too old for the course folder's
    `required-version`. `im doctor` reports a uv on PATH that differs from this
    one; everything else just uses this one.
    """
    installed = uv_locations(home)
    if installed:
        return installed[0]
    found = shutil.which("uv")
    return Path(found) if found else None


def uv_on_path() -> Path | None:
    """The uv a terminal would run if a student typed `uv`."""
    found = shutil.which("uv")
    return Path(found) if found else None


VERSION = re.compile(r"\buv\s+(\d+)\.(\d+)(?:\.(\d+))?")


def uv_version(uv: Path, timeout: float = 10.0) -> tuple[int, int, int] | None:
    """The version of the uv at `uv`, or None when it cannot be asked."""
    try:
        result = subprocess.run([str(uv), "--version"], capture_output=True,
                                text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    match = VERSION.search(result.stdout)
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def recent_enough(version: tuple[int, int, int] | None) -> bool:
    return version is not None and version[:2] >= MIN_UV


def project_name(pyproject: Path) -> str | None:
    """The `[project] name` in a pyproject.toml, or None when there is none.

    Parsed with tomllib where the running Python has it (3.11 and later) and
    with a small pattern otherwise, so the check works under any Python `im` is
    installed on. The pattern only has to find one key in one table.
    """
    try:
        text = pyproject.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        try:
            return (tomllib.loads(text).get("project") or {}).get("name")
        except tomllib.TOMLDecodeError:
            return None
    table = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    if not table:
        return None
    name = re.search(r"""^name\s*=\s*["']([^"']+)["']""", table.group(1), re.M)
    return name.group(1) if name else None


def is_course_folder(folder: Path) -> bool:
    """Whether `folder` is a uv course folder: its pyproject names the course."""
    return project_name(folder / "pyproject.toml") == COURSE_NAME


def venv_dir(folder: Path) -> Path:
    return folder / VENV


def venv_python(folder: Path, windows: bool | None = None) -> Path:
    """The course Python inside `folder`'s .venv, written for this platform."""
    windows = sys.platform == "win32" if windows is None else windows
    venv = venv_dir(folder)
    return venv / "Scripts" / "python.exe" if windows else venv / "bin" / "python"


def venv_script(folder: Path, name: str, windows: bool | None = None) -> Path:
    """A console script, such as `im`, inside `folder`'s .venv."""
    windows = sys.platform == "win32" if windows is None else windows
    venv = venv_dir(folder)
    return venv / "Scripts" / f"{name}.exe" if windows else venv / "bin" / name


def built_by_uv(venv: Path) -> bool:
    """Whether a virtual environment was made by uv: pyvenv.cfg says `uv = ...`."""
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return re.search(r"^uv\s*=", text, re.M) is not None


def running_under_uvx(prefix: Path | None = None, environ: dict | None = None) -> bool:
    """Whether this `im` is a throwaway copy run by `uvx`.

    uvx builds its environments inside uv's cache, so a prefix with a path
    component named like uv's cache folder (`uv` under a cache directory, or
    `archive-v0`/`environments-v2` inside it) is one. Such a copy must never try
    to upgrade itself: it has no pip, and the next `uvx ... @latest` fetches a
    new one anyway.
    """
    prefix = Path(sys.prefix if prefix is None else prefix)
    environ = os.environ if environ is None else environ
    cache = environ.get("UV_CACHE_DIR")
    if cache:
        try:
            prefix.resolve().relative_to(Path(cache).resolve())
            return True
        except ValueError:
            pass
    parts = [part.lower() for part in prefix.parts]
    return any(part.startswith(("archive-v", "environments-v")) for part in parts) and "uv" in parts
