"""The conflicting-extension repair, exercised against a stand-in for VS Code.

Nothing here runs the real `code`: an extension a student installed is not this
test suite's to uninstall, and a test that only passes on a machine with VS Code
on it is a test that fails in CI. The stub records the arguments it was called
with, which is what these assertions are actually about.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from im_course_tools import editor

# The real one, before the fixture below swaps it for a temporary folder.
REAL_USER_DATA_DIR = editor.user_data_dir

@pytest.fixture(autouse=True)
def no_real_vscode(tmp_path, monkeypatch):
    """Profiles and user settings are looked for in a temporary folder, never the real one."""
    data = tmp_path / "vscode-data"
    monkeypatch.setattr(editor, "user_data_dir", lambda *a, **k: data)
    return data


CONFLICTS = json.dumps({
    "extensions": [
        {"id": "ms-python.vscode-python-envs", "why": "It has no pixi support."},
        {"id": "some.other-extension", "why": ""},
    ]
}).encode("utf-8")


@pytest.fixture
def fake_code(tmp_path: Path):
    """A `code` that lists two extensions and logs every call."""
    log = tmp_path / "calls.log"
    script = tmp_path / "code"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = "--list-extensions" ]; then\n'
        "  echo ms-python.python\n"
        "  echo MS-Python.VSCode-Python-Envs\n"      # marketplace casing differs
        "  echo ms-toolsai.jupyter\n"
        "fi\n"
        "exit 0\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


def test_conflicts_reads_the_published_list():
    named = editor.conflicts(CONFLICTS)
    assert [c.id for c in named] == ["ms-python.vscode-python-envs", "some.other-extension"]
    assert named[0].why == "It has no pixi support."


@pytest.mark.parametrize("published", [None, b"", b"not json", b"{}", b'{"extensions": 3}',
                                       b'{"extensions": [{"no-id": 1}]}'])
def test_a_list_that_is_not_a_list_yields_nothing(published):
    """`im update` repairs a broken environment; a broken list must not stop it."""
    assert editor.conflicts(published) == []


def test_installed_is_compared_without_case(fake_code):
    script, _ = fake_code
    assert "ms-python.vscode-python-envs" in editor.installed(script)


def test_only_what_is_installed_is_reported(fake_code):
    script, _ = fake_code
    here = editor.conflicting_here(CONFLICTS, script)
    assert [c.id for c in here] == ["ms-python.vscode-python-envs"]


def test_repair_uninstalls_the_conflict_and_says_why(fake_code, monkeypatch):
    script, log = fake_code
    monkeypatch.setattr(editor, "code_command", lambda: script)

    said: list[str] = []
    removed = editor.repair(CONFLICTS, said.append)

    assert removed == 1
    calls = log.read_text()
    assert "--uninstall-extension ms-python.vscode-python-envs" in calls
    assert "some.other-extension" not in calls          # not installed, left alone
    printed = "\n".join(said)
    assert "Removed the VS Code extension ms-python.vscode-python-envs." in printed
    assert "It has no pixi support." in printed
    assert "Developer: Reload Window" in printed


def test_repair_does_nothing_without_vs_code(monkeypatch):
    monkeypatch.setattr(editor, "code_command", lambda: None)
    said: list[str] = []
    assert editor.repair(CONFLICTS, said.append) == 0
    assert said == []


def test_repair_is_quiet_when_there_is_nothing_to_remove(tmp_path, monkeypatch):
    script = tmp_path / "code"
    script.write_text('#!/bin/sh\nif [ "$1" = "--list-extensions" ]; then echo ms-python.python; fi\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(editor, "code_command", lambda: script)

    said: list[str] = []
    assert editor.repair(CONFLICTS, said.append) == 0
    assert said == []


def test_a_failed_uninstall_tells_the_student_what_to_do(tmp_path, monkeypatch):
    script = tmp_path / "code"
    script.write_text(
        '#!/bin/sh\n'
        'if [ "$1" = "--list-extensions" ]; then echo ms-python.vscode-python-envs; exit 0; fi\n'
        'exit 1\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(editor, "code_command", lambda: script)

    said: list[str] = []
    assert editor.repair(CONFLICTS, said.append) == 0
    printed = "\n".join(said)
    assert "Could not remove" in printed
    assert "Extensions view" in printed
    assert "Reload Window" not in printed


def test_code_command_finds_the_one_inside_the_application(tmp_path, monkeypatch):
    """The macOS case: no `code` on PATH, but VS Code is installed."""
    application = tmp_path / "Visual Studio Code.app"
    inside = application / "Contents/Resources/app/bin/code"
    inside.parent.mkdir(parents=True)
    inside.write_text("#!/bin/sh\n")

    monkeypatch.setattr(editor.shutil, "which", lambda _name: None)
    monkeypatch.setattr(editor, "APPLICATIONS", ((str(application), "Contents/Resources/app/bin/code"),))
    assert editor.code_command() == inside


def test_code_command_prefers_the_one_on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(editor.shutil, "which", lambda _name: str(tmp_path / "code"))
    assert editor.code_command() == tmp_path / "code"


def remember(data: Path, key: str, uri: str, when: float) -> Path:
    """One folder as VS Code records it, last used at `when`."""
    entry = data / "User" / "workspaceStorage" / key
    entry.mkdir(parents=True)
    (entry / "workspace.json").write_text(json.dumps({"folder": uri}))
    (entry / "state.vscdb").write_bytes(b"")
    for path in (entry / "workspace.json", entry / "state.vscdb", entry):
        os.utime(path, (when, when))
    return entry


def test_opened_folders_are_read_with_when_they_were_last_used(tmp_path):
    course = tmp_path / "course folder"
    remember(tmp_path, "a", course.as_uri(), 1000)
    remember(tmp_path, "b", (course / "week1").as_uri(), 2000)

    found = sorted(editor.opened_folders(tmp_path), key=lambda o: o.when)
    assert [(o.folder, o.when) for o in found] == [(course, 1000), (course / "week1", 2000)]


def test_the_newest_file_in_a_folder_s_storage_is_when_it_was_used(tmp_path):
    entry = remember(tmp_path, "a", (tmp_path / "x").as_uri(), 1000)
    os.utime(entry / "state.vscdb", (5000, 5000))
    assert editor.opened_folders(tmp_path)[0].when == 5000


def test_what_is_not_a_local_folder_is_passed_over(tmp_path):
    remember(tmp_path, "remote", "vscode-remote://ssh-remote%2Bhost/home/a", 1)
    entry = tmp_path / "User" / "workspaceStorage" / "multi-root"
    entry.mkdir(parents=True)
    (entry / "workspace.json").write_text('{"workspace": "file:///a/b.code-workspace"}')
    broken = tmp_path / "User" / "workspaceStorage" / "broken"
    broken.mkdir()
    (broken / "workspace.json").write_text("not json")
    assert editor.opened_folders(tmp_path) == []


def test_no_vscode_at_all_is_no_folders(tmp_path):
    assert editor.opened_folders(tmp_path / "nothing here") == []


@pytest.mark.parametrize("uri, expected", [
    ("file:///Users/a/instructing-machines", "/Users/a/instructing-machines"),
    ("file:///Users/a/my%20course/week1", "/Users/a/my course/week1"),
    ("file:///c%3A/Users/a/instructing-machines", "c:/Users/a/instructing-machines"),
    ("vscode-remote://wsl%2Bubuntu/home/a", None),
    ("file://server/share/course", None),
])
def test_a_folder_uri_becomes_the_path_it_names(uri, expected):
    found = editor.folder_from_uri(uri)
    assert found == (None if expected is None else Path(expected))


def test_vscode_keeps_its_memory_somewhere_different_on_each_system(tmp_path):
    home = tmp_path
    assert REAL_USER_DATA_DIR("Darwin", home, {}) == \
        home / "Library" / "Application Support" / "Code"
    assert REAL_USER_DATA_DIR("Windows", home, {"APPDATA": str(tmp_path / "Roaming")}) == \
        tmp_path / "Roaming" / "Code"
    assert REAL_USER_DATA_DIR("Linux", home, {}) == home / ".config" / "Code"


# --- profiles ------------------------------------------------------------------ #

def write_profiles(data: Path, entries: list) -> None:
    storage = data / "User" / "globalStorage" / "storage.json"
    storage.parent.mkdir(parents=True, exist_ok=True)
    storage.write_text(json.dumps({"userDataProfiles": entries, "other": 1}))


def test_profiles_are_read_from_vs_codes_storage(no_real_vscode):
    write_profiles(no_real_vscode, [
        {"location": "-6a1b2c3d", "name": "Python course"},
        {"location": "builtin/agents", "name": "Agents",
         "useDefaultFlags": {"settings": True, "extensions": True}},
        {"name": ""},
        "nonsense",
    ])
    found = editor.profiles()
    assert [p.name for p in found] == ["Python course", "Agents"]
    assert found[0].folder == no_real_vscode / "User" / "profiles" / "-6a1b2c3d"
    assert found[0].own_extensions and found[0].own_settings
    assert found[1].folder == no_real_vscode / "User" / "profiles" / "builtin" / "agents"
    assert not found[1].own_extensions and not found[1].own_settings


@pytest.mark.parametrize("content", ["", "not json", "[]", '{"userDataProfiles": 3}'])
def test_a_storage_file_that_is_not_as_expected_is_no_profiles(no_real_vscode, content):
    storage = no_real_vscode / "User" / "globalStorage" / "storage.json"
    storage.parent.mkdir(parents=True)
    storage.write_text(content)
    assert editor.profiles() == []


@pytest.fixture
def profiled_code(tmp_path: Path):
    """A `code` with the conflict in the default profile and in 'Work', not in 'Home'."""
    log = tmp_path / "calls.log"
    script = tmp_path / "code"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        'if [ "$1" = "--list-extensions" ]; then\n'
        '  if [ "$3" = "Home" ]; then echo ms-python.python; exit 0; fi\n'
        "  echo munch-group.im-pixi-vscode\n"
        "fi\n"
        "exit 0\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script, log


def test_a_conflict_is_removed_from_every_profile_that_has_it(no_real_vscode,
                                                              profiled_code):
    write_profiles(no_real_vscode, [
        {"location": "a", "name": "Work"},
        {"location": "b", "name": "Home"},
        {"location": "c", "name": "Shared", "useDefaultFlags": {"extensions": True}},
    ])
    script, log = profiled_code
    said: list[str] = []
    named = [editor.Conflict(editor.PIXI_EXTENSION, "It is the pixi one.")]
    assert editor.remove_conflicts(named, said.append, command=script) == 2
    calls = log.read_text().splitlines()
    assert f"--uninstall-extension {editor.PIXI_EXTENSION}" in calls
    assert f"--uninstall-extension {editor.PIXI_EXTENSION} --profile Work" in calls
    assert not any("Home" in c and "uninstall" in c for c in calls)
    # A profile sharing the default's extensions is not asked separately.
    assert not any("Shared" in c for c in calls)
    printed = "\n".join(said)
    assert "from the VS Code profile 'Work'" in printed
    assert printed.count("It is the pixi one.") == 1          # said once, not per profile


# --- the student's user settings ---------------------------------------------- #

USER = ('{\n'
        '    // my editor\n'
        '    "editor.fontSize": 14,\n'
        '    "python.useEnvironmentsExtension": false,\n'
        '    "workbench.colorTheme": "Solarized Light"\n'
        '}\n')


def user_file(data: Path, text: str, profile: str | None = None) -> Path:
    base = data / "User" if profile is None else data / "User" / "profiles" / profile
    base.mkdir(parents=True, exist_ok=True)
    (base / "settings.json").write_text(text)
    return base / "settings.json"


def test_the_switch_is_removed_from_every_user_settings_file(no_real_vscode):
    default = user_file(no_real_vscode, USER)
    profile = user_file(no_real_vscode, '{"python.useEnvironmentsExtension": false}',
                        profile="abc123")
    untouched = user_file(no_real_vscode, '{"python.useEnvironmentsExtension": true}',
                          profile="def456")
    said: list[str] = []
    assert editor.repair_user_settings(said.append, now=0) == 2
    assert default.read_text() == USER.replace(
        '    "python.useEnvironmentsExtension": false,\n', "")
    assert profile.read_text() == "{}"
    assert "true" in untouched.read_text()                      # not the extension's doing
    assert len(list(default.parent.glob("settings.json.*.backup"))) == 1
    assert "Developer: Reload Window" in "\n".join(said)


def test_repairing_twice_changes_nothing_the_second_time(no_real_vscode):
    user_file(no_real_vscode, USER)
    editor.repair_user_settings(lambda line: None)
    said: list[str] = []
    assert editor.repair_user_settings(said.append) == 0
    assert said == []


def test_a_user_settings_file_that_cannot_be_read_is_left_alone(no_real_vscode):
    broken = user_file(no_real_vscode, '{"python.useEnvironmentsExtension": false')
    assert editor.repair_user_settings(lambda line: None) == 0
    assert broken.read_text() == '{"python.useEnvironmentsExtension": false'


def test_the_settings_that_outrank_the_venv_are_reported_not_removed(no_real_vscode):
    path = user_file(no_real_vscode,
                     '{"python.defaultInterpreterPath": "/usr/bin/python3"}')
    assert editor.outranking_here() == [(path, "python.defaultInterpreterPath")]
    editor.repair_user_settings(lambda line: None)
    assert "defaultInterpreterPath" in path.read_text()


def test_a_dated_backup_never_overwrites_an_earlier_one(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text("first")
    one = editor.timestamped_backup(target, now=1000)
    target.write_text("second")
    two = editor.timestamped_backup(target, now=1000)
    assert one != two
    assert one.read_text() == "first" and two.read_text() == "second"
    assert one.name.endswith(".backup") and two.name.endswith(".backup")


# --- reading and editing JSON with comments ------------------------------------ #

def test_comments_and_trailing_commas_are_read_as_vs_code_reads_them():
    text = ('{\n  // a comment with "quotes" and a , comma\n'
            '  "url": "https://example.org/a//b", /* inline */\n'
            '  "list": [1, 2, ],\n  "nested": {"x": "/* not a comment */"},\n}\n')
    assert editor.parse(text) == {"url": "https://example.org/a//b", "list": [1, 2],
                                  "nested": {"x": "/* not a comment */"}}


@pytest.mark.parametrize("text", ["", "[]", '{"a": 1', '{"a" 1}', '{"a": 1} extra',
                                  '{"a": "unclosed}', "{/* never closed }"])
def test_what_is_not_one_object_raises(text):
    with pytest.raises(ValueError):
        editor.members(text)


@pytest.mark.parametrize("before, after", [
    ('{\n    "a": 1,\n    "x": false\n}\n', '{\n    "a": 1\n}\n'),
    ('{\n    "x": false,\n    "a": 1\n}\n', '{\n    "a": 1\n}\n'),
    ('{"x": false}', '{}'),
    ('{\n    "a": 1,\n    "x": false,\n}\n', '{\n    "a": 1,\n}\n'),
    ('{\n    "x": false, // why\n    "a": 1\n}\n', '{\n    "a": 1\n}\n'),
])
def test_a_key_is_removed_with_its_line_and_nothing_else(before, after):
    assert editor.remove_setting(before, "x") == after


def test_setting_an_existing_key_changes_only_its_value():
    text = '{\n    // keep me\n    "a": 1, // and me\n    "b": 2\n}\n'
    assert editor.set_setting(text, "a", "5") == \
        '{\n    // keep me\n    "a": 5, // and me\n    "b": 2\n}\n'


@pytest.mark.parametrize("text", ['{}', '{\n}\n', '{\n    "a": 1\n}\n',
                                  '{\n    "a": 1,\n}\n', '{\n    "a": 1 // c\n}\n'])
def test_a_new_key_goes_at_the_end_and_the_file_still_reads(text):
    edited = editor.set_setting(text, "new", '"value"', comment="    // why")
    assert editor.parse(edited)["new"] == "value"
    assert "// why" in edited
    if '"a"' in text:
        assert editor.parse(edited)["a"] == 1


def test_merging_adds_and_replaces_and_keeps_the_rest():
    mine = '{\n    // mine\n    "mine.only": true,\n    "shared": "old"\n}\n'
    theirs = ('{\n    // why shared\n    "shared": "new",\n\n'
              '    // why added\n    "added": [1, 2]\n}\n')
    merged = editor.merge_settings(mine, theirs)
    assert editor.parse(merged) == {"mine.only": True, "shared": "new", "added": [1, 2]}
    assert "// mine" in merged and "// why added" in merged
    assert "// why shared" not in merged          # their key's comment stays theirs
    assert editor.merge_settings(merged, theirs) == merged


def test_merging_what_is_already_there_returns_it_character_for_character():
    mine = '{\n  "a":   1,   // odd spacing\n  "b": [ 1,2 ]\n}'
    assert editor.merge_settings(mine, '{"a": 1, "b": [1, 2]}') == mine
