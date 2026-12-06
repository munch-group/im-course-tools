"""The student's VS Code installation, and the parts of it the course conflicts with.

Two things this package does need to know about the editor rather than about the
course folder. Where its command-line tool is, which is not where a student's
PATH says; and which extensions on this machine break the arrangement the course
folder describes.

The second one is why this module exists. A course folder can say what settings
it wants, and `im update` keeps that file current, so a fault in it reaches
everybody. An extension is not like that: it is installed once, for the whole
editor, by a student who was offered it or who got it inside somebody else's
extension pack, and no file in the course folder can reach it. The first one to
matter was ms-python.vscode-python-envs, which leaves a "Run as Task" entry in
the Run menu whose `when` clause does not check the setting that switches the
extension off. Students who followed the current instructions got a folder that
switches it off, clicked that entry, and were told the command was not found.

What counts as a conflict is published with the course folder rather than
written down here: the next one will be found in a class, and a list that
travels with the download is one Kasper can add to without releasing this
package to a hundred machines. The pixi-era course's own extension,
munch-group.im-pixi-vscode, is the one on that list today; it is also named here,
as PIXI_EXTENSION, because `im retire-pixi` runs where there is no course folder
to read the list from.

A third thing came later: which folders VS Code has been opening. Everything the
course folder arranges for the editor is read from the folder VS Code opens, and
only from there. Open a folder inside it instead, `week1` say, and the settings
are never read and the environment in .venv is never found, because both are one
level up from where VS Code is looking.

A fourth came with the move to uv: the student's own settings, for the whole
editor rather than for the course folder. im-pixi-vscode offered to write
`"python.useEnvironmentsExtension": false` into them ("Set globally"), which
switches off the Python Environments extension that now finds the course's .venv
for every folder on the machine. No file in the course folder can undo a user
setting, so the one key is taken out here, from every profile that has it.

VS Code's settings files are JSON with comments ("JSONC"), and the student's
are theirs. So they are edited as text, one key at a time, with everything
around that key left byte for byte as it was, and a dated copy is kept first.
The small reader and writer for that are at the bottom of this module; they are
here rather than in a module of their own because VS Code's files are the only
JSONC this package touches.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import NamedTuple

# The published list, inside the course folder. `im update` keeps it current
# along with everything else there, and reads the freshly downloaded copy rather
# than the one on disk, so a conflict named this morning is acted on this
# morning.
CONFLICTS_FILE = ".im-conflicts.json"

# The pixi-era course's own extension, and why it has to go. It is on the
# published list too; this copy is for `im retire-pixi`, which runs from uvx with
# no course folder anywhere near it.
PIXI_EXTENSION = "munch-group.im-pixi-vscode"
PIXI_EXTENSION_WHY = (
    "It belonged to the pixi version of the course. It switches off the Python\n"
    "Environments extension, which is what finds the course's .venv now.")

# The user setting im-pixi-vscode could write, which switches the Python
# Environments extension off in every folder on the machine. Only the value
# `false` is the extension's doing, so only that value is removed.
ENVIRONMENTS_SWITCH = "python.useEnvironmentsExtension"

# Two more user settings that beat the folder's automatic choice of .venv when
# there is no `python-envs.pythonProjects` entry to outrank them. They are the
# student's own choices rather than anything the course wrote, so they are
# reported and never removed.
OUTRANKING = ("python.defaultInterpreterPath", "python-envs.defaultEnvManager")

# Where VS Code installs itself, and where inside that its command-line tool
# lives. `code` on PATH is the exception rather than the rule: on macOS it only
# arrives if the student ran "Shell Command: Install 'code' command in PATH"
# from the palette, which nothing in the course asks them to do, and without a
# fallback every one of them would be told to fix this by hand.
APPLICATIONS = (
    ("/Applications/Visual Studio Code.app", "Contents/Resources/app/bin/code"),
    (str(Path.home() / "Applications" / "Visual Studio Code.app"), "Contents/Resources/app/bin/code"),
    (os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code"), r"bin\code.cmd"),
    (os.path.expandvars(r"%PROGRAMFILES%\Microsoft VS Code"), r"bin\code.cmd"),
)


class Opened(NamedTuple):
    """A folder VS Code has had open, and when it was last used."""

    folder: Path
    when: float


def user_data_dir(system: str | None = None, home: Path | None = None,
                  environ=None) -> Path:
    """Where VS Code keeps what it remembers between sessions on this machine."""
    system = system or platform.system()
    home = home or Path.home()
    environ = os.environ if environ is None else environ
    if system == "Darwin":
        return home / "Library" / "Application Support" / "Code"
    if system == "Windows":
        return Path(environ.get("APPDATA") or home / "AppData" / "Roaming") / "Code"
    return Path(environ.get("XDG_CONFIG_HOME") or home / ".config") / "Code"


class Profile(NamedTuple):
    """A VS Code profile other than the default one.

    `name` is what `code --profile` wants. `folder` holds the profile's own
    settings.json, when it has its own. `own_extensions` is False for a profile
    set up to share the default profile's extensions, where uninstalling from
    the default profile is uninstalling from it too.
    """

    name: str
    folder: Path | None
    own_extensions: bool
    own_settings: bool


def profiles(data: Path | None = None) -> list[Profile]:
    """The profiles VS Code has been given on this machine, best effort.

    They are recorded in User/globalStorage/storage.json, under
    "userDataProfiles": one entry each, with the `name` shown in VS Code, the
    `location` of its folder under User/profiles (a short hash, or a path such
    as "builtin/agents" for the ones VS Code makes itself), and
    "useDefaultFlags" saying which parts it shares with the default profile.
    The default profile is not in the list; it is always there.

    Nothing about that file is a promised interface, so anything unexpected in
    it means fewer profiles found rather than an error. The cost of missing one
    is an extension left in a profile the student rarely opens, which `im
    doctor` will still see whenever they run it from there.
    """
    data = data or user_data_dir()
    try:
        stored = json.loads((data / "User" / "globalStorage" / "storage.json")
                            .read_text(encoding="utf-8"))
        entries = stored.get("userDataProfiles") or []
    except (OSError, ValueError, AttributeError, UnicodeDecodeError):
        return []

    found = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            name = str(entry["name"]).strip()
            location = str(entry.get("location", "")).strip()
            shared = entry.get("useDefaultFlags") or {}
        except (TypeError, KeyError, AttributeError):
            continue
        if not name:
            continue
        if "://" in location:
            folder = folder_from_uri(location)
        elif location:
            folder = data / "User" / "profiles" / Path(*location.split("/"))
        else:
            folder = None
        found.append(Profile(name, folder,
                             own_extensions=not shared.get("extensions", False),
                             own_settings=not shared.get("settings", False)))
    return found


def user_settings_files(data: Path | None = None) -> list[Path]:
    """Every user settings.json on this machine: the default profile's and each
    other profile's own, existing ones only.

    The profiles' are found two ways, from storage.json and by looking in
    User/profiles directly, so that a profile storage.json does not describe
    the way `profiles` expects is still repaired. A profile that shares the
    default profile's settings has no file of its own, and needs none.
    """
    data = data or user_data_dir()
    user = data / "User"
    candidates = [user / "settings.json"]
    candidates += [profile.folder / "settings.json" for profile in profiles(data)
                   if profile.folder is not None and profile.own_settings]
    try:
        candidates += sorted((user / "profiles").glob("*/settings.json"))
        candidates += sorted((user / "profiles").glob("*/*/settings.json"))
    except OSError:
        pass

    found, seen = [], set()
    for candidate in candidates:
        key = os.path.normcase(str(candidate))
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                found.append(candidate)
        except OSError:
            continue
    return found


def folder_from_uri(uri: str) -> Path | None:
    """The folder a `file://` URI names, or None for anything else.

    A folder opened over SSH, in WSL or in a container is written with a scheme
    of its own, and is on some other machine as far as this one is concerned.
    Windows writes its drive letter as `/c%3A/Users/...`, and the slash in
    front of it has to go once the colon is back.
    """
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        return None
    path = urllib.parse.unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return Path(path) if path else None


def opened_folders(data: Path | None = None) -> list[Opened]:
    """Every folder VS Code remembers opening, with when it was last used.

    VS Code gives each folder it opens a directory of its own under
    User/workspaceStorage, holding a workspace.json that names the folder and
    the state it keeps for that folder. That state is written as the window is
    used, so the newest file in the directory says when the folder was last
    worked in. This only reads file names, one small JSON file and modification
    times: it opens no database and changes nothing, and a directory it cannot
    read is passed over rather than failed on.
    """
    storage = (data or user_data_dir()) / "User" / "workspaceStorage"
    try:
        entries = list(storage.iterdir())
    except OSError:
        return []

    found: list[Opened] = []
    for entry in entries:
        try:
            described = json.loads((entry / "workspace.json").read_text(encoding="utf-8"))
            folder = folder_from_uri(str(described["folder"]))
            when = max([entry.stat().st_mtime] +
                       [inner.stat().st_mtime for inner in entry.iterdir()])
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if folder is not None:
            found.append(Opened(folder, when))
    return found


class Conflict(NamedTuple):
    """An extension that has to go, and what to tell the student about it."""

    id: str
    why: str


def code_command() -> Path | None:
    """VS Code's command-line tool, wherever this machine keeps it."""
    on_path = shutil.which("code")
    if on_path:
        return Path(on_path)
    for application, relative in APPLICATIONS:
        candidate = Path(application) / relative
        if candidate.is_file():
            return candidate
    return None


def run(command, timeout: float = 60.0) -> str | None:
    """Run something short, and give up quietly rather than raising."""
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


def installed(command: Path, profile: str | None = None) -> set[str] | None:
    """Every extension id this VS Code has, lower-cased for comparison.

    Extension ids are case-insensitive in the marketplace and are not always
    written the same way twice, so the comparison is made on one casing. With
    `profile`, the extensions of that profile; without, the default profile's.
    """
    listed = run([command, "--list-extensions", *profile_flag(profile)], 60)
    if listed is None:
        return None
    return {line.strip().lower() for line in listed.splitlines() if line.strip()}


def profile_flag(profile: str | None) -> list[str]:
    return ["--profile", profile] if profile else []


def conflicts(published: bytes | None) -> list[Conflict]:
    """The conflicting extensions the course currently names.

    A file that is missing, unreadable or not shaped as expected yields nothing
    at all. This runs in the middle of `im update`, where the environment is the
    thing being repaired: a malformed list is a reason to do nothing about
    extensions, never a reason to fail the repair a student is waiting for.
    """
    if not published:
        return []
    try:
        document = json.loads(published.decode("utf-8"))
        entries = document["extensions"]
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
        return []
    if not isinstance(entries, list):
        return []

    found = []
    for entry in entries:
        try:
            identifier = str(entry["id"]).strip()
            why = str(entry.get("why", "")).strip()
        except (TypeError, KeyError, AttributeError):
            continue
        if identifier:
            found.append(Conflict(identifier, why))
    return found


def conflicting_here(published: bytes | None, command: Path | None = None) -> list[Conflict]:
    """The named conflicts that are actually installed on this machine.

    The default profile only, which is what `im doctor` reports on; `repair`
    is the one that goes through every profile.
    """
    named = conflicts(published)
    if not named:
        return []
    command = command or code_command()
    if command is None:
        return []
    present = installed(command)
    if not present:
        return []
    return [conflict for conflict in named if conflict.id.lower() in present]


def remove(command: Path, identifier: str, profile: str | None = None) -> bool:
    """Uninstall one extension from one profile. True when VS Code says it is gone."""
    return run([command, "--uninstall-extension", identifier, *profile_flag(profile)],
               120) is not None


def where_installed(named: list[Conflict], command: Path,
                    data: Path | None = None) -> list[tuple[str | None, Conflict]]:
    """Each named conflict, with every profile it is installed in.

    `code --uninstall-extension` acts on one profile at a time, the default one
    unless told otherwise, so an extension a student installed while working in
    a profile of their own would survive a repair that only asked the default.
    The profiles come from `profiles`, best effort; the default profile is
    always asked. A profile that shares the default's extensions is not asked
    separately, because its answer is the default's.

    The profile is None for the default one.
    """
    found = []
    for profile in [None] + [p.name for p in profiles(data) if p.own_extensions]:
        present = installed(command, profile)
        if not present:
            continue
        found += [(profile, conflict) for conflict in named
                  if conflict.id.lower() in present]
    return found


def in_profile(profile: str | None) -> str:
    return f" from the VS Code profile '{profile}'" if profile else ""


def repair(published: bytes | None, echo, data: Path | None = None,
           command: Path | None = None) -> int:
    """Remove the extensions the course conflicts with. Returns how many went.

    Uninstalling is the only lever there is. VS Code can disable an extension
    for one folder, but only a person clicking in the Extensions view can do it;
    there is no setting for it and no command-line switch, so a course folder
    cannot ask for it and neither can this. What can be done from here is
    uninstalling, which is why each one is announced with its reason rather than
    done quietly: it is the student's editor, not ours, and they should be able
    to disagree with it afterwards.
    """
    return remove_conflicts(conflicts(published), echo, data, command)


def remove_conflicts(named: list[Conflict], echo, data: Path | None = None,
                     command: Path | None = None) -> int:
    """`repair`, for a list already in hand: every profile, each one announced.

    VS Code is found on PATH and failing that where it installs itself; when it
    is in neither place this does nothing and says nothing, and `im doctor` is
    what tells the student their VS Code could not be found.
    """
    if not named:
        return 0
    command = command or code_command()
    if command is None:
        return 0

    here = where_installed(named, command, data)
    if not here:
        return 0

    echo("")
    removed = 0
    explained = set()
    for profile, conflict in here:
        if remove(command, conflict.id, profile):
            removed += 1
            echo(f"Removed the VS Code extension {conflict.id}{in_profile(profile)}.")
        else:
            echo(f"Could not remove the VS Code extension {conflict.id}{in_profile(profile)}.")
            echo("  Remove it yourself in VS Code's Extensions view (the blocks in the")
            echo("  sidebar), or bring this message to class.")
        if conflict.why and conflict.id not in explained:
            explained.add(conflict.id)
            for line in conflict.why.splitlines():
                echo(f"  {line}")
    if removed:
        # An extension uninstalled while VS Code is running stays loaded in
        # every open window until that window is reloaded.
        echo(RELOAD)
    return removed


RELOAD = ("If VS Code is open, reload its window for that to take effect: open the\n"
          "Command Palette (Cmd/Ctrl+Shift+P) and run \"Developer: Reload Window\".")


# --- the student's own settings, for the whole editor ----------------------- #

def switched_off_here(data: Path | None = None) -> list[Path]:
    """The user settings files that switch the Python Environments extension off."""
    found = []
    for path in user_settings_files(data):
        try:
            value = setting(path.read_text(encoding="utf-8"), ENVIRONMENTS_SWITCH)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if value is False:
            found.append(path)
    return found


def outranking_here(data: Path | None = None) -> list[tuple[Path, str]]:
    """The user settings that would beat the folder's automatic pick of .venv.

    Reported, never changed: they are the student's own choices, and the course
    folder's `python-envs.pythonProjects` entry outranks both of them anyway.
    """
    found = []
    for path in user_settings_files(data):
        try:
            text = path.read_text(encoding="utf-8")
            keys = {member.key for member in members(text)[2]}
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        found += [(path, key) for key in OUTRANKING if key in keys]
    return found


def repair_user_settings(echo, data: Path | None = None, now: float | None = None) -> int:
    """Take `"python.useEnvironmentsExtension": false` out of every user
    settings file that has it. Returns how many files were changed.

    Only that key, only with that value, and as a text edit: everything else in
    the file, comments included, stays exactly as it was, and a dated copy of
    the whole file is kept beside it first. A file that cannot be read as
    settings is left alone and named, rather than guessed at.
    """
    changed = 0
    for path in switched_off_here(data):
        try:
            text = path.read_text(encoding="utf-8")
            edited = remove_setting(text, ENVIRONMENTS_SWITCH)
            backup = timestamped_backup(path, now)
            path.write_text(edited, encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as error:
            echo("")
            echo(f"Could not edit {path}: {error}")
            echo(f'  Open it and delete the line "{ENVIRONMENTS_SWITCH}": false')
            echo("  yourself, or bring this message to class.")
            continue
        changed += 1
        echo("")
        echo(f'Removed "{ENVIRONMENTS_SWITCH}": false from your VS Code settings,')
        echo(f"  {path}")
        echo(f"  (your old copy is {backup.name}). It switched off the Python")
        echo("  Environments extension, which is what finds the course's .venv.")
    if changed:
        echo(RELOAD)
    return changed


def timestamped_backup(path: Path, now: float | None = None) -> Path:
    """Copy `path` to `<name>.<date>-<time>.backup` beside it, and return the copy.

    Dated rather than a single `.backup`, because a file that is backed up more
    than once would otherwise lose the older copy, and the older copy is the
    one that held what the student had before any of this. Still ending in
    .backup, so that whatever already hides or ignores those hides this too.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() if now is None else now))
    target = path.with_name(f"{path.name}.{stamp}.backup")
    number = 2
    while target.exists():
        target = path.with_name(f"{path.name}.{stamp}-{number}.backup")
        number += 1
    shutil.copy2(path, target)
    return target


# --- reading and editing JSON with comments ------------------------------------ #
#
# VS Code's settings files allow // and /* */ comments and a comma after the
# last entry, which Python's json module refuses. Rather than parse the file
# into a dictionary and write a new one (which would throw away every comment,
# and the student's layout with them), these find where each top-level key and
# its value sit in the text, so that one key can be changed, added or removed
# with everything else left as it was.
#
# The limits, deliberately: only the top level of the object is edited. A
# value is replaced whole, so a comment *inside* a value that is replaced is
# lost with it (the dated backup still has it). A file that is not a single
# JSON object, or that this reader cannot follow, raises ValueError and is never
# written to. Duplicate keys are allowed, as VS Code allows them, and the last
# one is the one that counts, for VS Code and here.

class Member(NamedTuple):
    """One top-level `"key": value` in a settings file, as positions in its text."""

    key: str
    start: int          # the opening quote of the key
    value_start: int
    value_end: int      # one past the last character of the value
    comma: int | None   # the comma after the value, when there is one


def _skip(text: str, at: int) -> int:
    """Past whitespace and comments, to the next thing that means something."""
    length = len(text)
    while at < length:
        char = text[at]
        if char in " \t\r\n\ufeff":
            at += 1
        elif text.startswith("//", at):
            end = text.find("\n", at)
            at = length if end < 0 else end + 1
        elif text.startswith("/*", at):
            end = text.find("*/", at + 2)
            if end < 0:
                raise ValueError("a /* comment that is never closed")
            at = end + 2
        else:
            break
    return at


def _string_end(text: str, at: int) -> int:
    """One past the closing quote of the string whose opening quote is at `at`."""
    at += 1
    while at < len(text):
        if text[at] == "\\":
            at += 2
        elif text[at] == '"':
            return at + 1
        elif text[at] == "\n":
            raise ValueError("a string that runs past the end of its line")
        else:
            at += 1
    raise ValueError("a string that is never closed")


def _value_end(text: str, at: int) -> int:
    """One past the end of the value starting at `at`, nested ones included."""
    if at >= len(text):
        raise ValueError("a key with no value")
    char = text[at]
    if char == '"':
        return _string_end(text, at)
    if char in "{[":
        depth = 0
        while at < len(text):
            at = _skip(text, at)
            if at >= len(text):
                break
            char = text[at]
            if char == '"':
                at = _string_end(text, at)
                continue
            if char in "{[":
                depth += 1
            elif char in "}]":
                depth -= 1
                if depth == 0:
                    return at + 1
            at += 1
        raise ValueError("a { or [ that is never closed")
    end = at
    while end < len(text) and text[end] not in ",}] \t\r\n/":
        end += 1
    if end == at:
        raise ValueError(f"no value at position {at}")
    return end


def members(text: str) -> tuple[int, int, list[Member]]:
    """Where the top-level object opens and closes, and every key in it.

    Raises ValueError for anything that is not one JSON object with comments.
    """
    at = _skip(text, 0)
    if at >= len(text) or text[at] != "{":
        raise ValueError("the file is not a { ... } object")
    opening = at
    found: list[Member] = []
    at = _skip(text, at + 1)
    while True:
        if at >= len(text):
            raise ValueError("the object is never closed")
        if text[at] == "}":
            closing = at
            break
        if text[at] != '"':
            raise ValueError(f"expected a key at position {at}")
        key_end = _string_end(text, at)
        key = json.loads(text[at:key_end])
        colon = _skip(text, key_end)
        if colon >= len(text) or text[colon] != ":":
            raise ValueError(f"expected a colon after {key!r}")
        value_start = _skip(text, colon + 1)
        value_end = _value_end(text, value_start)
        after = _skip(text, value_end)
        comma = None
        if after < len(text) and text[after] == ",":
            comma = after
            after = _skip(text, after + 1)
        elif after < len(text) and text[after] != "}":
            raise ValueError(f"expected a comma after {key!r}")
        found.append(Member(key, at, value_start, value_end, comma))
        at = after
    if _skip(text, closing + 1) != len(text):
        raise ValueError("something after the end of the object")
    return opening, closing, found


def without_comments(text: str) -> str:
    """The same JSON with its comments and trailing commas taken out."""
    out = []
    at = 0
    while at < len(text):
        char = text[at]
        if char == '"':
            end = _string_end(text, at)
            out.append(text[at:end])
            at = end
        elif text.startswith("//", at) or text.startswith("/*", at):
            end = _skip(text, at)
            out.append(" ")
            at = end
        elif char == ",":
            following = _skip(text, at + 1)
            if following < len(text) and text[following] in "}]":
                out.append(" ")
            else:
                out.append(",")
            at += 1
        else:
            out.append(char)
            at += 1
    return "".join(out)


def value_of(text: str, member: Member):
    """What one member's value means, as Python."""
    return json.loads(without_comments(text[member.value_start:member.value_end]))


def parse(text: str) -> dict:
    """The whole file as a dictionary, the way VS Code reads it."""
    members(text)                               # the same errors as the editors
    loaded = json.loads(without_comments(text))
    if not isinstance(loaded, dict):
        raise ValueError("the file is not a { ... } object")
    return loaded


_MISSING = object()


def setting(text: str, key: str, default=None):
    """The value of one top-level key, or `default` when it is not there."""
    value = _MISSING
    for member in members(text)[2]:
        if member.key == key:
            value = value_of(text, member)
    return default if value is _MISSING else value


def _line_start(text: str, at: int) -> int:
    return text.rfind("\n", 0, at) + 1


def indent_of(text: str, at: int) -> str:
    start = _line_start(text, at)
    before = text[start:at]
    return before if not before.strip() else ""


def remove_setting(text: str, key: str) -> str:
    """The text with every top-level `key` taken out, and nothing else changed.

    The whole line goes when the key had a line to itself, so no blank line is
    left where it was, and with it a // comment on the end of that line. When it was the last key, the comma before it goes too,
    so the file does not end up with a trailing comma it did not have.
    """
    _, _, found = members(text)
    for index in range(len(found) - 1, -1, -1):      # from the end, so the
        member = found[index]                        # positions stay true
        if member.key != key:
            continue
        start = member.start
        line_start = _line_start(text, start)
        if not text[line_start:start].strip():
            start = line_start
        end = member.comma + 1 if member.comma is not None else member.value_end
        # The rest of its line goes too when that is nothing, or a // comment,
        # which on the same line as a key is about that key.
        rest = text.find("\n", end)
        tail = text[end:rest].strip() if rest >= 0 else None
        if tail is not None and start == line_start and (not tail or tail.startswith("//")):
            end = rest + 1
        text = text[:start] + text[end:]
        if member.comma is None and index > 0 and found[index - 1].comma is not None:
            before = found[index - 1].comma
            text = text[:before] + text[before + 1:]
        found = members(text)[2]
    return text


def format_value(value, indent: str) -> str:
    """A value written the way VS Code writes one, continuation lines indented."""
    lines = json.dumps(value, indent=4, ensure_ascii=False).split("\n")
    return "\n".join([lines[0]] + [indent + line for line in lines[1:]])


def set_setting(text: str, key: str, value_text: str, comment: str = "") -> str:
    """The text with top-level `key` set to `value_text`, which is written as given.

    An existing key keeps its place, its comments and its line; only its value
    is replaced (the last one, when the key is there twice). A new key goes at
    the end of the object, indented like the keys already there, with `comment`
    (whole // lines, already indented) above it.
    """
    opening, closing, found = members(text)
    for member in reversed(found):
        if member.key == key:
            return text[:member.value_start] + value_text + text[member.value_end:]

    indent = indent_of(text, found[0].start) if found else "    "
    indent = indent or "    "
    entry = f"{indent}{json.dumps(key, ensure_ascii=False)}: {value_text}"
    if comment:
        entry = "\n" + comment.rstrip("\n") + "\n" + entry

    # After the last thing in the object that is not whitespace: the last
    # value, its comma, or a comment that follows it.
    at = closing
    while at > opening + 1 and text[at - 1] in " \t\r\n":
        at -= 1
    insertion = "\n" + entry
    if "\n" not in text[at:closing]:
        insertion += "\n"
    if found and found[-1].comma is None:
        last = found[-1].value_end
        text = text[:last] + "," + text[last:]
        at += 1
    return text[:at] + insertion + text[at:]


def comment_above(text: str, member: Member) -> str:
    """The // lines directly above a member, up to the first line that is not one."""
    lines = text[:_line_start(text, member.start)].split("\n")[:-1]
    taken = []
    for line in reversed(lines):
        if line.strip().startswith("//"):
            taken.append(line)
        else:
            break
    return "\n".join(reversed(taken))


def merge_settings(mine: str, theirs: str) -> str:
    """The student's settings with every key the course publishes put into them.

    A published key the student does not have is added at the end, with the
    published comment above it. One they have with a different value gets the
    published value, in place, its own comments kept. Keys only the student has
    are left alone, and so is everything between the keys. What comes back is
    `mine` unchanged, character for character, when there was nothing to do,
    which is how `im update` tells that the file is already current.

    The published value wins because these are the settings the course folder
    exists to carry: the one that makes .venv the folder's Python above all, and
    a student who changed one did so by clicking something that also changed it
    back for everyone else. Their old file is kept in the dated backup.

    Raises ValueError if either file cannot be read as settings.
    """
    _, _, published = members(theirs)
    result = mine
    for member in published:
        wanted = value_of(theirs, member)
        current = setting(result, member.key, _MISSING)
        if current is not _MISSING and current == wanted:
            continue
        raw = theirs[member.value_start:member.value_end]
        comment = "" if current is not _MISSING else comment_above(theirs, member)
        result = set_setting(result, member.key, raw, comment)
    return result
