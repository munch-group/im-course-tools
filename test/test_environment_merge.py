"""The course folder's settings.json: merged by `im update`, repaired by `im doctor --fix`."""

from __future__ import annotations

import json
from pathlib import Path

from im_course_tools import editor, environment

ENTRY = [{"path": ".", "envManager": "ms-python.python:venv"}]


def settings(folder: Path, text: str) -> Path:
    path = folder / ".vscode" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_the_interpreter_entry_is_added_with_everything_else_kept(tmp_path):
    path = settings(tmp_path, '{\n    // the course settings\n'
                              '    "chat.disableAIFeatures": true,\n}\n')
    assert environment.restore_interpreter_entry(tmp_path) is True
    text = path.read_text()
    assert editor.parse(text)["python-envs.pythonProjects"] == ENTRY
    assert "// the course settings" in text
    assert editor.parse(text)["chat.disableAIFeatures"] is True
    assert len(list(path.parent.glob("settings.json.*.backup"))) == 1


def test_an_entry_the_extension_rewrote_is_put_back(tmp_path):
    """A student's explicit pick of another Python rewrites the entry."""
    path = settings(tmp_path, json.dumps({"python-envs.pythonProjects": [
        {"path": ".", "envManager": "ms-python.python:system"}]}, indent=4))
    assert environment.restore_interpreter_entry(tmp_path) is True
    assert editor.parse(path.read_text())["python-envs.pythonProjects"] == ENTRY


def test_an_entry_that_is_right_is_left_alone(tmp_path):
    path = settings(tmp_path, json.dumps({"python-envs.pythonProjects": ENTRY}))
    before = path.read_text()
    assert environment.restore_interpreter_entry(tmp_path) is False
    assert path.read_text() == before
    assert not list(path.parent.glob("*.backup"))


def test_a_missing_settings_file_is_made(tmp_path):
    assert environment.restore_interpreter_entry(tmp_path) is True
    path = tmp_path / ".vscode" / "settings.json"
    assert editor.parse(path.read_text()) == {"python-envs.pythonProjects": ENTRY}


def test_a_settings_file_that_cannot_be_read_is_not_touched(tmp_path):
    path = settings(tmp_path, '{"oops": ')
    assert environment.restore_interpreter_entry(tmp_path) is False
    assert path.read_text() == '{"oops": '


PUBLISHED = ('{\n'
             '    // Makes .venv this folder\'s Python, above every other setting.\n'
             '    "python-envs.pythonProjects": [\n'
             '        { "path": ".", "envManager": "ms-python.python:venv" }\n'
             '    ],\n'
             '    "jupyter.widgetScriptSources": [],\n'
             '}\n').encode()


def test_merging_into_a_file_the_student_and_vs_code_wrote_into(tmp_path):
    path = settings(tmp_path, '{\n    "workbench.colorTheme": "Monokai",\n'
                              '    "jupyter.widgetScriptSources": ["jsdelivr.com"]\n}\n')
    merged = environment.merged_settings(path, PUBLISHED)
    loaded = editor.parse(merged)
    assert loaded == {"workbench.colorTheme": "Monokai",
                      "jupyter.widgetScriptSources": [],
                      "python-envs.pythonProjects": ENTRY}
    assert "above every other setting" in merged


def test_a_merged_file_has_nothing_left_to_merge(tmp_path):
    path = settings(tmp_path, '{"editor.fontSize": 12}')
    path.write_text(environment.merged_settings(path, PUBLISHED))
    assert environment.merged_settings(path, PUBLISHED) is None


def test_a_missing_file_is_the_published_one(tmp_path):
    assert environment.merged_settings(tmp_path / "nope.json", PUBLISHED) == PUBLISHED.decode()


def test_a_broken_published_file_changes_nothing(tmp_path):
    path = settings(tmp_path, '{"editor.fontSize": 12}')
    assert environment.merged_settings(path, b"<!DOCTYPE html>") is None
