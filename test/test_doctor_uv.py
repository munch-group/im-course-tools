"""Tests for the parts of `im doctor` that read files uv wrote, without a machine.

These need no course folder and no isolation: each is handed bytes or a path
and asked what it says. They are kept apart from test_doctor.py so that the
formats they pin down (uv's shell-wrapped shebang, the Windows launcher's
target in both the old trailing form and the current resource form) are easy
to find when uv changes one of them.
"""

from pathlib import Path

import pytest

from im_course_tools import checks


def test_a_long_path_shebang_is_read_through_its_shell_wrapper(tmp_path):
    """Past 127 characters, or with a space, uv writes `#!/bin/sh` and an exec line."""
    script = tmp_path / "im"
    script.write_text("#!/bin/sh\n'''exec' '/a path with spaces/x/.venv/bin/python' \"$0\" \"$@\"\n"
                      "' '''\nimport sys\n")
    assert checks.script_target(script) == Path("/a path with spaces/x/.venv/bin/python")


def test_a_windows_launcher_from_an_older_uv_is_read_from_its_tail(tmp_path):
    target = rb"C:\Users\s\old-place\.venv\Scripts\python.exe"
    script = tmp_path / "im.exe"
    script.write_bytes(b"MZ" + b"\x00" * 300 + b"PK-zip-of-script" + target
                       + len(target).to_bytes(4, "little") + b"UVSC")
    found = checks.script_target(script)
    assert str(found).replace("\\", "/").endswith("old-place/.venv/Scripts/python.exe")


def test_a_windows_launcher_from_a_current_uv_is_read_from_its_resources(tmp_path):
    """The path sits as UTF-8 in an RT_RCDATA resource, with nothing marking it."""
    target = rb"C:\Users\s\old-place\.venv\Scripts\python.exe"
    script = tmp_path / "im.exe"
    script.write_bytes(b"MZ\x90\x00" + b"\x00\x01" * 2000 + b"U\x00V\x00_\x00P\x00"
                       + b"\x00" * 16 + target + b"\x00" * 64 + b"\x02")
    found = checks.script_target(script)
    assert str(found).replace("\\", "/") == "C:/Users/s/old-place/.venv/Scripts/python.exe"


def test_a_relative_launcher_target_is_taken_from_the_scripts_folder(tmp_path):
    target = rb"python.exe"
    script = tmp_path / "Scripts" / "im.exe"
    script.parent.mkdir()
    script.write_bytes(b"MZ" + b"\x00" * 50 + target + len(target).to_bytes(4, "little") + b"UVPY")
    assert checks.script_target(script) == tmp_path / "Scripts" / "python.exe"


def test_uvs_python_folder_is_recognised_wherever_it_is(tmp_path):
    assert checks.uv_managed(Path("/Users/s/.local/share/uv/python/cpython-3.13/bin"))
    assert checks.uv_managed(Path(r"C:/Users/s/AppData/Roaming/uv/python/cpython-3.13"))
    assert not checks.uv_managed(Path("/opt/homebrew/bin"))
    assert checks.uv_managed(tmp_path / "py" / "cpython", {"UV_PYTHON_INSTALL_DIR": str(tmp_path / "py")})


@pytest.mark.parametrize("path, source", [
    ("/Users/s/.pixi/bin/uv", "pixi global"),
    ("/opt/homebrew/bin/uv", "Homebrew"),
    (r"C:\Users\s\AppData\Local\Microsoft\WinGet\Links\uv.exe", "winget"),
    (r"C:\Users\s\AppData\Roaming\Python\Python313\Scripts\uv.exe", "pip"),
    ("/Users/s/.cargo/bin/uv", "cargo"),
])
def test_where_a_shadowing_uv_came_from_is_read_off_its_path(path, source):
    assert checks.shadowing_source(Path(path))[0] == source
