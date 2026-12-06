"""Tests for `im doctor`.

Nothing here touches the network, the real home folder, the real VS Code
settings, or the uv installed on the machine running the tests. The checks that
would — the one that opens a connection to every host uv downloads from, the
one that makes uv fetch something itself, the one that runs `uv sync --check`
— are handed made-up answers instead, because the interesting cases, a
certificate signed by an antivirus or one host blocked while the rest work,
are exactly the ones that cannot be arranged on demand.
"""

import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from im_course_tools import checks, doctor, editor, probe
from im_course_tools.checks import FAIL, OK, WARN, Context
from im_course_tools.cli import main
from im_course_tools.security import Survey

PYPROJECT = '[project]\nname = "instructing-machines"\nversion = "2026.1"\n' \
            'requires-python = ">=3.13,<3.14"\ndependencies = ["ipywidgets>=8"]\n'


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    """A home folder of its own for every test, and no VS Code memories.

    Path.home() answers from HOME (USERPROFILE on Windows), so pointing those
    somewhere empty is what keeps uv's installer location, the shell's startup
    files and VS Code's user settings from being the real ones. The variables
    that would say a terminal is VS Code's, or that something is active in it,
    are cleared so that the machine running the tests cannot leak into them.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    for name in ("XDG_BIN_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "TERM_PROGRAM",
                 "IM_COURSE_FOLDER", "UV_PYTHON_INSTALL_DIR", "UV_PYTHON_PREFERENCE",
                 "ZDOTDIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(checks.editor, "opened_folders", lambda data=None: [])
    return home


@pytest.fixture
def course(tmp_path: Path) -> Path:
    """A student's course folder, recognised by the name in its pyproject.toml."""
    folder = tmp_path / "instructing-machines"
    folder.mkdir()
    (folder / "pyproject.toml").write_text(PYPROJECT)
    (folder / "uv.lock").write_text("version = 1\n")
    return folder


@pytest.fixture
def here(tmp_path: Path) -> Context:
    return Context(system=platform.system(), cwd=tmp_path, shell="zsh")


@pytest.fixture
def ordinary_folder() -> Path:
    """A course folder at a path with nothing remarkable about it, length included.

    pytest's tmp_path is ninety-odd characters deep on Windows, which the
    length check is right to have an opinion about, so a test that means
    "ordinary" cannot use it.
    """
    with tempfile.TemporaryDirectory(prefix="im-") as short:
        folder = Path(short) / "im"
        folder.mkdir()
        (folder / "pyproject.toml").write_text(PYPROJECT)
        yield folder


def managed_python(home: Path) -> Path:
    """Where uv keeps the Python it installs, made to exist."""
    place = home / ".local" / "share" / "uv" / "python" / "cpython-3.13-macos-aarch64-none" / "bin"
    place.mkdir(parents=True, exist_ok=True)
    return place


def build(course: Path, built_in: Path | None = None, home: Path | None = None,
          by_uv: bool = True) -> Path:
    """An environment as `uv sync` leaves it: pyvenv.cfg, a python, and an `im`
    whose first line names the Python of the folder it was built in."""
    venv = course / ".venv"
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    python = venv / "bin" / "python"
    python.write_text("")
    home = home if home is not None else managed_python(Path.home())
    lines = [f"home = {home}", "implementation = CPython"]
    if by_uv:
        lines.append("uv = 0.13.0")
    lines += ["version_info = 3.13.16", "prompt = instructing-machines"]
    (venv / "pyvenv.cfg").write_text("\n".join(lines) + "\n")
    origin = (built_in or course) / ".venv" / "bin" / "python"
    (venv / "bin" / "im").write_text(f"#!{origin}\nimport sys\n")
    return python


def statuses(findings) -> list[str]:
    return [finding.status for finding in findings]


def written(findings) -> str:
    """Everything a finding would put on the screen, as one searchable string."""
    parts = []
    for finding in findings:
        parts += [finding.title, *finding.detail, *finding.advice, *finding.fix]
    return "\n".join(parts)


def with_uv(ctx: Context, where: Path | None = None, on_path: Path | None = None,
            version=(0, 13, 0)) -> Context:
    """A context whose uv has already been found, so nothing asks the real one."""
    ctx.uv = where or Path.home() / ".local" / "bin" / "uv"
    ctx.uv_on_path = on_path
    ctx.uv_version = version
    return ctx


# --- reading a certificate -------------------------------------------------- #

@pytest.mark.parametrize("issuer, product", [
    ("Kaspersky Anti-Virus Personal Root Certificate", "Kaspersky"),
    ("ESET SSL Filter CA", "ESET"),
    ("Avast Web/Mail Shield Root", "Avast"),
    ("Bitdefender Personal CA.Net-Defender", "Bitdefender"),
    ("Zscaler Inc.", "Zscaler"),
    ("Fortinet Ltd.", "FortiGate"),
])
def test_a_product_that_signs_its_own_certificates_is_named(issuer, product):
    assert probe.interceptor(issuer) == product


def test_a_real_authority_is_not_mistaken_for_one():
    assert probe.interceptor("DigiCert Inc") is None
    assert probe.interceptor(None) is None


def test_the_authorities_the_course_hosts_actually_use_are_recognised():
    for issuer in ("Let's Encrypt", "GlobalSign nv-sa", "Sectigo Limited",
                   "DigiCert Inc", "Amazon", "Google Trust Services LLC"):
        assert probe.public_authority(issuer), issuer


def test_an_authority_nobody_has_heard_of_is_not_waved_through():
    assert not probe.public_authority("Some Company Root CA")


def test_the_issuer_is_read_off_a_certificate():
    certificate = {"issuer": ((("countryName", "US"),),
                              (("organizationName", "Let's Encrypt"),),
                              (("commonName", "R11"),))}
    assert probe.issuer_of(certificate) == "Let's Encrypt"
    assert probe.issuer_of({"issuer": ((("commonName", "R11"),),)}) == "R11"
    assert probe.issuer_of(None) is None


def test_the_hosts_are_the_ones_uv_downloads_from():
    assert "pypi.org" in probe.HOSTS and "files.pythonhosted.org" in probe.HOSTS
    assert "github.com" in probe.HOSTS
    assert not [host for host in probe.HOSTS if "conda" in host or "prefix.dev" in host]


# --- asking uv itself ------------------------------------------------------- #

UV_REFUSED = """error: Failed to fetch: `https://pypi.org/simple/iniconfig/`
  Caused by: Request failed after 1 retry
  Caused by: error sending request for url (https://pypi.org/simple/iniconfig/)
  Caused by: client error (Connect)
  Caused by: invalid peer certificate: UnknownIssuer
"""


def test_uvs_error_is_read_innermost_cause_last():
    lines = probe.readable(UV_REFUSED)
    assert lines[-1] == "invalid peer certificate: UnknownIssuer"
    assert not any(line.startswith(("error:", "Caused by:", "cause:")) for line in lines)


class Finished:
    """What subprocess.run would have handed back."""

    def __init__(self, returncode, stderr="", stdout=""):
        self.returncode, self.stderr, self.stdout = returncode, stderr, stdout


def fake_uv(monkeypatch, answer):
    """uv answering exactly this, with the command it was given kept."""
    asked = {}

    def run(command, **kwargs):
        asked["command"], asked["kwargs"] = command, kwargs
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(probe.subprocess, "run", run)
    return asked


@pytest.mark.parametrize("said, outcome", [
    ("invalid peer certificate: UnknownIssuer", probe.REFUSED),
    ("“pypi.org” certificate is not trusted", probe.REFUSED),
    ("tcp connect error: Connection refused (os error 61)", probe.STOPPED),
    ("error: unexpected argument '--system-certs' found", probe.PUZZLING),
])
def test_the_way_uv_failed_is_told_apart(monkeypatch, said, outcome):
    fake_uv(monkeypatch, Finished(2, said))
    assert probe.uv_download("/somewhere/uv").outcome == outcome


def test_uv_downloading_is_the_whole_answer(monkeypatch):
    fake_uv(monkeypatch, Finished(0, stdout="iniconfig==2.3.1\n"))
    assert probe.uv_download("/somewhere/uv").ok


def test_uv_is_asked_with_the_system_certificates_and_a_cache_of_its_own(monkeypatch):
    """The same certificates the course folder gives it, and nothing left behind."""
    asked = fake_uv(monkeypatch, Finished(0))
    probe.uv_download("/somewhere/uv", python="/the/python")
    command = asked["command"]
    assert "--system-certs" in command
    assert command[command.index("--python") + 1] == "/the/python"
    cache = command[command.index("--cache-dir") + 1]
    assert not Path(cache).exists()
    assert asked["kwargs"]["input"].strip() == "iniconfig"


def test_an_older_uv_is_asked_with_the_flag_it_knows(monkeypatch):
    asked = fake_uv(monkeypatch, Finished(0))
    probe.uv_download("/somewhere/uv", system_certs=probe.OLD_SYSTEM_CERTS)
    assert "--native-tls" in asked["command"]


def test_uv_still_trying_is_not_uv_succeeding(monkeypatch):
    fake_uv(monkeypatch, subprocess.TimeoutExpired("uv", 45))
    assert probe.uv_download("/somewhere/uv", timeout=45).outcome == probe.SLOW


def test_without_uv_the_question_is_not_asked_rather_than_answered():
    """Not asked and nothing wrong have to stay different answers."""
    result = probe.uv_download(None)
    assert result.outcome == probe.NOT_TRIED
    assert not result.ok and not result.failed


# --- finding the course folder ---------------------------------------------- #

def test_the_course_folder_is_reported_when_it_is_there(here, course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    finding = checks.folder_check(here)
    assert finding.status == OK
    assert here.folder == course


def test_the_course_folder_is_found_from_a_folder_inside_it(course):
    (course / "week1").mkdir()
    here = Context(system=platform.system(), cwd=course / "week1")
    assert checks.folder_check(here).status == OK
    assert here.folder == course.resolve()


def test_being_outside_the_course_folder_is_a_failure(here, monkeypatch):
    monkeypatch.setattr(checks, "search_briefly", lambda *a, **k: [])
    finding = checks.folder_check(here)
    assert finding.status == FAIL
    assert here.folder is None
    assert "VS Code" in written([finding])


def test_a_pyproject_that_is_not_the_course_is_not_the_course_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "search_briefly", lambda *a, **k: [])
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "something-else"\n')
    assert checks.folder_check(Context(system="Darwin", cwd=tmp_path)).status == FAIL


def test_a_lost_course_folder_is_looked_for_where_downloads_land(tmp_path):
    home = tmp_path / "home"
    (home / "Desktop" / "instructing-machines").mkdir(parents=True)
    (home / "Desktop" / "instructing-machines" / "pyproject.toml").write_text(PYPROJECT)
    (home / "Documents" / "unrelated").mkdir(parents=True)
    (home / "Documents" / "unrelated" / "pyproject.toml").write_text('[project]\nname = "x"\n')
    assert checks.likely_course_folders(home=home) == \
        [home / "Desktop" / "instructing-machines"]


def test_the_search_gives_up_rather_than_hanging(tmp_path, monkeypatch):
    def never_finishes(*args, **kwargs):
        import time
        time.sleep(30)
        return ["should not arrive"]

    monkeypatch.setattr(checks, "likely_course_folders", never_finishes)
    assert checks.search_briefly(seconds=0.2) == []


# --- a course folder from the pixi years ------------------------------------ #

def pixi_folder(tmp_path: Path, named: bool = True) -> Path:
    folder = tmp_path / "instructing-machines"
    folder.mkdir()
    name = "instructing-machines" if named else "something"
    (folder / "pixi.toml").write_text(f"[workspace]\nname = '{name}'\n")
    if named:
        # Every real pixi-era student folder had the course's own scripts.
        (folder / ".check_env.py").write_text("")
    return folder


def test_the_book_repository_is_not_taken_for_a_pixi_era_folder(tmp_path):
    # Cloned to ~/instructing-machines, with an authoring pixi.toml that
    # carries the course name: retire-pixi refuses it, so the doctor must not
    # send anyone there.
    repo = pixi_folder(tmp_path)
    (repo / ".git").mkdir()
    assert not checks.pixi_era(repo)
    (repo / ".git").rmdir()
    (repo / ".check_env.py").unlink()
    assert not checks.pixi_era(repo)


def test_a_pixi_era_folder_gets_one_finding_pointing_at_retire_pixi(tmp_path):
    old = pixi_folder(tmp_path)
    here = Context(system="Darwin", cwd=old)
    finding = checks.folder_check(here)
    assert finding.status == FAIL and finding.stop
    assert checks.RETIRE_PIXI in "\n".join(finding.fix)
    assert "pixi run" not in written([finding])
    assert here.folder is None


def test_a_pixi_era_folder_is_recognised_by_its_environment_and_old_files(tmp_path):
    old = pixi_folder(tmp_path, named=False)
    (old / ".pixi").mkdir()
    (old / ".check_env.py").write_text("")
    assert checks.pixi_era(old)


def test_someone_elses_pixi_project_is_not_the_old_course(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "search_briefly", lambda *a, **k: [])
    other = pixi_folder(tmp_path, named=False)
    (other / ".pixi").mkdir()
    assert not checks.pixi_era(other)
    assert checks.folder_check(Context(system="Darwin", cwd=other)).title == \
        "You are not in your course folder"


def test_a_pixi_folder_named_by_the_override_is_still_recognised(tmp_path, monkeypatch):
    old = pixi_folder(tmp_path)
    monkeypatch.setenv("IM_COURSE_FOLDER", str(old))
    finding = checks.folder_check(Context(system="Darwin", cwd=tmp_path))
    assert "pixi" in finding.title
    assert finding.stop


def test_pixi_files_left_in_a_uv_folder_are_named(here, course):
    (course / "pixi.toml").write_text("[workspace]\n")
    (course / ".pixi").mkdir()
    here.folder = course
    finding = checks.leftovers_check(here)
    assert finding.status == WARN
    assert finding.detail == ["pixi.toml", ".pixi"]
    assert checks.RETIRE_PIXI in "\n".join(finding.fix)


def test_a_clean_uv_folder_has_no_leftovers(here, course):
    here.folder = course
    assert checks.leftovers_check(here) is None


# --- the ways an ordinary-looking path breaks the environment --------------- #

def test_a_course_folder_inside_onedrive_is_flagged(here):
    here.folder = Path("/Users/student/OneDrive - Aarhus universitet/instructing-machines")
    finding = checks.cloud_finding(here, here.folder)
    assert finding.status == WARN
    assert "OneDrive" in finding.title
    said = written([finding])
    assert "pixi" not in said
    assert "sync --directory" in said and ".venv" in said


def test_a_course_folder_inside_icloud_is_flagged(here):
    here.folder = Path("/Users/s/Library/Mobile Documents/com~apple~CloudDocs/course")
    assert checks.cloud_finding(here, here.folder).status == WARN


def test_letters_that_some_tools_mishandle_are_flagged(here):
    finding = checks.letters_finding(here, Path("/Users/Kasper Mønch/kurset"))
    assert finding.status == WARN
    assert "ø" in written([finding])


def test_a_plain_path_has_nothing_said_about_its_letters(here):
    assert checks.letters_finding(here, Path("/Users/kasper/course")) is None


def windows_here(tmp_path, shell="powershell") -> Context:
    return Context(system="Windows", cwd=tmp_path, shell=shell)


def test_a_windows_path_over_sixty_characters_is_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "long_paths_enabled", lambda: True)
    finding = checks.length_finding(windows_here(tmp_path), Path("C:/Users/student/" + "a" * 50))
    assert finding.status == WARN
    assert "260" in written([finding])
    assert r"C:\instructing-machines" in written([finding])


def test_a_very_long_windows_path_without_long_paths_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "long_paths_enabled", lambda: False)
    finding = checks.length_finding(windows_here(tmp_path), Path("C:/Users/student/" + "a" * 120))
    assert finding.status == FAIL


def test_the_chapters_own_windows_path_is_fine(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "long_paths_enabled", lambda: False)
    assert checks.length_finding(windows_here(tmp_path), Path(r"C:\instructing-machines")) is None


def test_the_same_path_is_fine_on_a_mac(here):
    here.system = "Darwin"
    assert checks.length_finding(here, Path("/Users/student/" + "a" * 120)) is None


def test_a_course_folder_on_a_network_share_is_flagged(here):
    here.system = "Windows"
    finding = checks.drive_finding(here, Path(r"\\campus\home\student\course"))
    assert finding.status == WARN
    assert "network share" in finding.title


def test_an_unremarkable_path_says_so(here, ordinary_folder):
    """Ordinary has to mean short too: pytest's own tmp_path is not, on Windows."""
    here.folder = ordinary_folder
    assert statuses(checks.path_checks(here)) == [OK]


def test_the_path_is_not_examined_when_there_is_no_course_folder(here):
    assert checks.path_checks(here) == []


# --- room and permission ---------------------------------------------------- #

def test_a_full_disk_is_a_failure(here, course, monkeypatch):
    here.folder = course
    monkeypatch.setattr(checks.shutil, "disk_usage",
                        lambda _: type("U", (), {"free": 1e9, "total": 500e9})())
    finding = checks.disk_check(here)
    assert finding.status == FAIL
    assert "pixi" not in written([finding])


def test_a_folder_that_cannot_be_written_to_is_a_failure(here, tmp_path):
    here.folder = tmp_path / "not-there"
    finding = checks.writable_check(here)
    assert finding.status == FAIL


def test_writing_leaves_nothing_behind(here, course):
    assert checks.writable_check(Context(system=here.system, cwd=course,
                                         folder=course)).status == OK
    assert list(course.glob(".im-doctor*")) == []


# --- uv itself -------------------------------------------------------------- #

def uv_machine(monkeypatch, installed=(), on_path=None, versions=None):
    """uv where the installer puts it (or not), and on PATH (or not)."""
    monkeypatch.setattr(checks.uvenv, "uv_locations", lambda *a, **k: list(installed))
    monkeypatch.setattr(checks.uvenv, "uv_on_path", lambda: on_path)
    versions = versions or {}
    monkeypatch.setattr(checks.uvenv, "uv_version",
                        lambda path, *a, **k: versions.get(str(path), (0, 13, 0)))


def test_no_uv_at_all_is_a_failure_with_the_installer(here, monkeypatch):
    uv_machine(monkeypatch)
    here.system = "Darwin"
    findings = checks.uv_check(here)
    assert statuses(findings) == [FAIL]
    assert "curl -LsSf https://astral.sh/uv/install.sh | sh" in written(findings)
    assert here.uv is None


def test_windows_is_given_the_windows_installer(tmp_path, monkeypatch):
    uv_machine(monkeypatch)
    findings = checks.uv_check(windows_here(tmp_path))
    assert "irm https://astral.sh/uv/install.ps1 | iex" in written(findings)


def test_the_installers_uv_on_path_is_simply_fine(here, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[uv], on_path=uv)
    findings = checks.uv_check(here)
    assert statuses(findings) == [OK]
    assert findings[0].title == "uv 0.13.0"
    assert here.uv == uv and here.uv_version == (0, 13, 0)


def test_a_uv_too_old_for_the_course_folder_is_a_failure(here, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[uv], on_path=uv, versions={str(uv): (0, 9, 2)})
    findings = checks.uv_check(here)
    assert statuses(findings) == [FAIL]
    assert "self update" in "\n".join(findings[0].fix)


def test_a_uv_that_will_not_say_its_version_is_a_warning(here, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[uv], on_path=uv)
    monkeypatch.setattr(checks.uvenv, "uv_version", lambda *a, **k: None)
    assert statuses(checks.uv_check(here)) == [WARN]


def test_a_second_uv_earlier_on_path_is_named_with_where_it_came_from(here, monkeypatch, tmp_path):
    ours = Path.home() / ".local" / "bin" / "uv"
    ours.parent.mkdir(parents=True)
    ours.write_text("")
    brew = tmp_path / "opt" / "homebrew" / "bin" / "uv"
    brew.parent.mkdir(parents=True)
    brew.write_text("")
    uv_machine(monkeypatch, installed=[ours], on_path=brew)
    findings = checks.uv_check(here)
    assert statuses(findings) == [OK, WARN]
    said = written(findings)
    assert "Homebrew" in said
    assert "brew uninstall uv" in said
    # and what it says to type uses the installer's copy, by its path
    assert "~/.local/bin/uv sync --directory" in said


def test_a_second_uv_too_old_to_build_the_folder_is_a_failure(here, monkeypatch, tmp_path):
    ours = Path.home() / ".local" / "bin" / "uv"
    old = tmp_path / ".cargo" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[ours], on_path=old,
               versions={str(old): (0, 4, 0)})
    findings = checks.uv_check(here)
    assert FAIL in statuses(findings)
    assert "cargo uninstall uv" in written(findings)


def test_a_uv_installed_and_unseen_is_told_to_open_a_new_terminal(here, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[uv], on_path=None)
    (Path.home() / ".zshrc").write_text('. "$HOME/.local/bin/env"\n')
    here.system = "Darwin"
    findings = checks.uv_check(here)
    assert statuses(findings) == [OK, WARN]
    assert "Close this terminal completely" in written(findings)


def test_a_shell_whose_startup_file_never_heard_of_uv_is_told_which_file(here, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv"
    uv_machine(monkeypatch, installed=[uv], on_path=None)
    (Path.home() / ".zshrc").write_text('. "$HOME/.local/bin/env"\n')
    here.system, here.shell = "Darwin", "bash"
    said = written(checks.uv_check(here))
    assert "Opening a new terminal will" in said
    assert "echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> ~/.bash_profile" in said


def test_windows_is_not_sent_to_edit_a_startup_file(tmp_path, monkeypatch):
    uv = Path.home() / ".local" / "bin" / "uv.exe"
    uv_machine(monkeypatch, installed=[uv], on_path=None)
    assert "Close this terminal completely" in written(checks.uv_check(windows_here(tmp_path)))


def test_uv_is_typed_plainly_when_typing_it_runs_the_right_one(here):
    uv = Path.home() / ".local" / "bin" / "uv"
    with_uv(here, uv, on_path=uv)
    assert checks.uv_typed(here) == "uv"


@pytest.mark.parametrize("shell, expected", [
    ("powershell", '& "$HOME\\.local\\bin\\uv.exe"'),
    ("cmd", '"%USERPROFILE%\\.local\\bin\\uv.exe"'),
    ("bash", '"$HOME/.local/bin/uv.exe"'),
])
def test_uv_by_its_full_path_is_written_for_the_terminal(shell, expected, tmp_path):
    here = with_uv(windows_here(tmp_path, shell), Path.home() / ".local" / "bin" / "uv.exe")
    assert checks.uv_typed(here) == expected


def test_the_sync_command_is_the_chapters_step_five(here, course):
    with_uv(here)
    here.system, here.folder = "Darwin", course
    assert checks.sync_command(here).startswith("~/.local/bin/uv sync --directory ")
    assert checks.sync_command(here).endswith(str(course)) or "instructing-machines" in \
        checks.sync_command(here)


def test_a_folder_with_a_space_in_it_is_quoted(here, tmp_path):
    with_uv(here, on_path=Path.home() / ".local" / "bin" / "uv")
    here.uv_on_path = here.uv
    here.system, here.folder = "Darwin", tmp_path / "my course"
    assert checks.sync_command(here) == f'uv sync --directory "{tmp_path / "my course"}"'


@pytest.mark.parametrize("shell, start", [
    ("powershell", "Remove-Item -Recurse -Force"), ("cmd", "rmdir /s /q"), ("bash", "rm -rf"),
])
def test_deleting_the_environment_is_said_in_the_language_of_the_terminal(shell, start, tmp_path):
    here = windows_here(tmp_path, shell)
    here.folder = Path(r"C:\instructing-machines")
    assert checks.delete_venv_command(here).startswith(start)
    assert ".venv" in checks.delete_venv_command(here)


# --- the environment -------------------------------------------------------- #

def test_an_environment_that_was_never_built_is_a_failure(here, course):
    here.folder = with_uv(here).folder = course
    findings = checks.environment_check(here)
    assert statuses(findings) == [FAIL]
    assert "sync --directory" in written(findings)
    assert "pixi" not in written(findings)


def test_a_half_built_environment_is_rebuilt(here, course):
    (course / ".venv").mkdir()
    here.folder = course
    findings = checks.environment_check(here)
    assert statuses(findings) == [FAIL]
    assert "rm -rf" in written(findings)


def test_an_environment_uv_did_not_make_is_a_failure(here, course):
    build(course, by_uv=False)
    here.folder = course
    findings = checks.environment_check(here)
    assert statuses(findings) == [FAIL]
    assert "Create" in written(findings)


def test_a_built_environment_is_found_and_asked_its_version(here, course, monkeypatch):
    python = build(course)
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: "3.13.16\n")
    here.folder = course
    findings = checks.environment_check(here)
    assert statuses(findings) == [OK]
    assert here.env_python == python
    assert "Python 3.13.16" in written(findings)


def test_an_environment_whose_python_has_gone_is_rebuilt(here, course, tmp_path):
    build(course, home=tmp_path / "gone" / "bin")
    here.folder = course
    findings = checks.environment_check(here)
    assert statuses(findings) == [FAIL]
    assert "is gone" in findings[0].title
    assert here.env_python is None


def test_a_python_uv_did_not_install_is_a_warning(here, course, tmp_path, monkeypatch):
    elsewhere = tmp_path / "usr" / "local" / "bin"
    elsewhere.mkdir(parents=True)
    build(course, home=elsewhere)
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: "3.13.1\n")
    here.folder = course
    assert statuses(checks.environment_check(here)) == [OK, WARN]


def test_a_ta_who_asked_for_the_systems_python_is_not_warned(here, course, tmp_path, monkeypatch):
    elsewhere = tmp_path / "usr" / "local" / "bin"
    elsewhere.mkdir(parents=True)
    build(course, home=elsewhere)
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: "3.13.1\n")
    monkeypatch.setenv("UV_PYTHON_PREFERENCE", "system")
    here.folder = course
    assert statuses(checks.environment_check(here)) == [OK]


def test_a_python_that_will_not_start_is_a_failure(here, course, monkeypatch):
    build(course)
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: None)
    here.folder, here.system = course, "Windows"
    here.shell = "powershell"
    findings = checks.environment_check(here)
    assert FAIL in statuses(findings)
    assert "Smart App Control" in written(findings)


# --- an environment built for a folder that has moved ----------------------- #

def test_an_environment_built_where_it_stands_is_fine(here, course):
    here.env_python = build(course)
    here.folder = course
    assert checks.moved_check(here).status == OK


def test_an_environment_built_for_another_folder_is_a_failure(here, course, tmp_path):
    here.env_python = build(course, built_in=tmp_path / "old-name")
    here.folder = course
    with_uv(here)
    finding = checks.moved_check(here)
    assert finding.status == FAIL
    said = written([finding])
    assert str(tmp_path / "old-name" / ".venv") in said
    assert "rm -rf" in said and "sync --directory" in said


def test_the_same_folder_reached_by_a_link_has_not_moved(here, course, tmp_path):
    build(course)
    link = tmp_path / "shortcut"
    try:
        link.symlink_to(course, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this machine does not allow symlinks")
    here.folder = link
    here.env_python = link / ".venv" / "bin" / "python"
    assert checks.moved_check(here).status == OK


def test_a_moved_windows_folder_is_caught_through_its_launcher(course, tmp_path):
    scripts = course / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_text("")
    target = str(tmp_path / "old" / ".venv" / "Scripts" / "python.exe").encode()
    (scripts / "im.exe").write_bytes(b"MZ" + b"\x00" * 100 + target
                                     + len(target).to_bytes(4, "little") + b"UVPY")
    here = Context(system="Windows", cwd=course, folder=course, shell="powershell",
                   env_python=scripts / "python.exe")
    finding = checks.moved_check(here)
    assert finding.status == FAIL
    assert "Remove-Item" in written([finding])


def test_an_environment_with_no_scripts_to_read_is_not_guessed_about(here, course):
    here.env_python = build(course)
    (course / ".venv" / "bin" / "im").unlink()
    here.folder = course
    assert checks.moved_check(here) is None


def test_nothing_is_said_about_an_environment_that_is_not_there(here, course):
    here.folder = course
    assert checks.moved_check(here) is None


# --- the environment against uv.lock ---------------------------------------- #

def synced(here, course, monkeypatch, answer):
    """A built environment whose `uv sync --check` answers exactly this."""
    here.folder, here.env_python = course, build(course)
    with_uv(here)
    asked = {}

    def run(command, *a, **k):
        asked["command"] = [str(part) for part in command]
        return answer
    monkeypatch.setattr(checks, "run_answer", run)
    return asked


def test_an_environment_that_matches_its_lock_is_fine(here, course, monkeypatch):
    asked = synced(here, course, monkeypatch, (0, "Would make no changes\n"))
    assert checks.sync_check(here).status == OK
    command = asked["command"]
    assert command[1:4] == ["sync", "--check", "--inexact"]
    assert "--directory" in command and str(course) in command
    assert "--locked" not in command and "--dry-run" not in command


def test_an_environment_that_has_drifted_is_a_failure(here, course, monkeypatch):
    synced(here, course, monkeypatch,
           (1, "Would install 2 packages\n + numpy==2.3.1\n + steps-widget==0.4\n"))
    here.system = "Darwin"
    finding = checks.sync_check(here)
    assert finding.status == FAIL
    assert "+ numpy==2.3.1" in finding.detail
    assert any("sync --directory" in line for line in finding.fix)


def test_a_half_updated_windows_environment_is_named_as_that(tmp_path, course, monkeypatch):
    here = windows_here(tmp_path)
    synced(here, course, monkeypatch, (1, "Would install 1 package\n + im-course-tools==0.2.1\n"))
    finding = checks.sync_check(here)
    assert finding.status == FAIL
    assert "half-updated" in finding.title
    assert "Quit VS Code" in "\n".join(finding.fix)


def test_a_lock_that_disagrees_with_pyproject_is_sent_to_im_update(here, course, monkeypatch):
    synced(here, course, monkeypatch,
           (2, "error: The lockfile at `uv.lock` needs to be updated, but `--locked` was provided.\n"))
    finding = checks.sync_check(here)
    assert finding.status == WARN
    assert finding.fix == ["    im update"]


def test_uv_failing_to_check_is_a_warning_with_its_words(here, course, monkeypatch):
    synced(here, course, monkeypatch, (2, "error: Failed to fetch\n  Caused by: dns error\n"))
    finding = checks.sync_check(here)
    assert finding.status == WARN
    assert "dns error" in finding.detail


def test_offline_tells_uv_to_stay_offline(here, course, monkeypatch):
    asked = synced(here, course, monkeypatch, (0, ""))
    here.offline = True
    checks.sync_check(here)
    assert "--offline" in asked["command"]


def test_without_uv_the_lock_is_not_compared(here, course):
    here.folder, here.env_python = course, build(course)
    assert checks.sync_check(here) is None


# --- whether the environment is being used ---------------------------------- #

def nothing_active(monkeypatch):
    for name in ("CONDA_PREFIX", "CONDA_DEFAULT_ENV", "VIRTUAL_ENV", "PIXI_PROJECT_ROOT"):
        monkeypatch.delenv(name, raising=False)


def ready(here, course, monkeypatch, python=None, im=None):
    """A built environment, and a terminal whose `python` is `python`."""
    here.folder, here.env_python = course, build(course)
    monkeypatch.setattr(checks, "terminal_python", lambda ctx: python)
    monkeypatch.setattr(checks.shutil, "which", lambda name, *a, **k: im if name == "im" else None)
    return here


def test_a_terminal_using_the_course_environment_is_the_answer_wanted(here, course, monkeypatch):
    nothing_active(monkeypatch)
    ready(here, course, monkeypatch, python=course / ".venv" / "bin" / "python")
    findings = checks.activation_check(here)
    assert statuses(findings) == [OK]


def test_nothing_activated_is_said_plainly_with_how_to_activate(here, course, monkeypatch):
    nothing_active(monkeypatch)
    ready(here, course, monkeypatch, python=Path("/usr/bin/python"))
    here.system = "Darwin"
    findings = checks.activation_check(here)
    assert statuses(findings) == [WARN]
    said = written(findings)
    assert "New Terminal" in said
    assert "/bin/activate" in said
    assert "pixi" not in said
    assert findings[0].alone


def test_powershell_is_given_activate_ps1(tmp_path, course, monkeypatch):
    nothing_active(monkeypatch)
    here = ready(windows_here(tmp_path), course, monkeypatch, python=Path(r"C:\Python\python.exe"))
    assert "Activate.ps1" in written(checks.activation_check(here))


def test_a_conda_environment_in_the_way_names_itself(here, course, monkeypatch):
    nothing_active(monkeypatch)
    monkeypatch.setenv("CONDA_PREFIX", "/opt/anaconda3")
    monkeypatch.setenv("CONDA_DEFAULT_ENV", "base")
    ready(here, course, monkeypatch, python=Path("/opt/anaconda3/bin/python"))
    findings = checks.activation_check(here)
    assert findings[0].status == WARN
    said = written(findings)
    assert "base is active" in findings[0].title
    assert "conda deactivate" in said
    assert "auto_activate_base false" in said


def test_a_pixi_shell_from_another_project_is_left_with_exit(here, course, monkeypatch):
    nothing_active(monkeypatch)
    monkeypatch.setenv("PIXI_PROJECT_ROOT", "/Users/student/bsf")
    monkeypatch.setenv("CONDA_PREFIX", "/Users/student/bsf/.pixi/envs/default")
    ready(here, course, monkeypatch, python=Path("/Users/student/bsf/.pixi/envs/default/bin/python"))
    findings = checks.activation_check(here)
    assert "pixi environment is active" in findings[0].title
    assert findings[0].fix[0] == "    exit"
    assert "conda deactivate" not in written(findings)


def test_another_virtual_environment_is_left_the_way_they_are_left(here, course, monkeypatch):
    nothing_active(monkeypatch)
    monkeypatch.setenv("VIRTUAL_ENV", "/Users/student/venv")
    ready(here, course, monkeypatch, python=Path("/Users/student/venv/bin/python"))
    findings = checks.activation_check(here)
    assert findings[0].status == WARN
    assert "deactivate" in written(findings)


def test_im_from_the_environment_with_another_python_on_path_is_named(here, course, monkeypatch):
    nothing_active(monkeypatch)
    ready(here, course, monkeypatch, python=Path("/usr/bin/python"))
    monkeypatch.setattr(checks.sys, "prefix", str(course / ".venv"))
    findings = checks.activation_check(here)
    assert findings[0].status == WARN
    assert "not the course one" in findings[0].title


def test_the_old_pixi_global_im_found_first_is_named(here, course, monkeypatch):
    nothing_active(monkeypatch)
    ready(here, course, monkeypatch, python=course / ".venv" / "bin" / "python",
          im=str(Path.home() / ".pixi" / "bin" / "im"))
    findings = checks.activation_check(here)
    assert statuses(findings) == [OK, WARN]
    assert checks.RETIRE_PIXI in written(findings)


def test_an_environment_that_is_not_built_is_not_told_to_be_activated(here, course):
    here.folder = course
    assert checks.activation_check(here) == []


# --- the folder VS Code's terminal started in ------------------------------- #

def test_a_vscode_terminal_in_the_course_folder_is_fine(course, monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    here = Context(system="Darwin", cwd=course, folder=course)
    assert checks.workspace_check(here).status == OK


def test_a_vscode_terminal_in_a_subfolder_is_asked_about(course, monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    (course / "week1").mkdir()
    finding = checks.workspace_check(Context(system="Darwin", cwd=course / "week1", folder=course))
    assert finding.status == WARN
    assert "week1" in finding.title
    assert "cd" in "\n".join(finding.fix)


def test_any_other_terminal_may_stand_where_it_likes(course):
    (course / "week1").mkdir()
    assert checks.workspace_check(Context(system="Darwin", cwd=course / "week1",
                                          folder=course)) is None


# --- the terminal the student is typing into -------------------------------- #

def shell_is(here, monkeypatch, name, login=None):
    """A terminal whose own process says it is running `name`."""
    monkeypatch.setattr(checks, "parent_name", lambda system: name)
    if login is None:
        monkeypatch.delenv("SHELL", raising=False)
    else:
        monkeypatch.setenv("SHELL", login)
    here.shell = None
    return here


def test_the_shell_in_use_is_asked_of_the_process_not_of_the_environment(here, monkeypatch):
    shell_is(here, monkeypatch, "bash", login="/bin/zsh")
    assert checks.shell_of(here) == "bash"


def test_a_login_shell_is_not_a_different_shell(here, monkeypatch):
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: "-zsh\n")
    monkeypatch.setattr(checks.os, "getppid", lambda: 1)
    assert checks.parent_name("Darwin") == "zsh"


def test_a_shell_named_by_its_whole_path_is_still_named(monkeypatch):
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: "/bin/zsh\n")
    assert checks.parent_name("Darwin") == "zsh"


def test_what_started_im_is_ignored_when_it_is_not_a_shell(here, monkeypatch):
    """`uvx ... im doctor` makes uv the parent, and uv reads no startup file."""
    shell_is(here, monkeypatch, "uv", login="/bin/zsh")
    assert checks.shell_of(here) == "zsh"


def test_the_shell_is_asked_once_however_many_checks_want_it(here, monkeypatch):
    asked = []
    monkeypatch.setattr(checks, "parent_name", lambda system: asked.append(1) or "zsh")
    here.shell = None
    checks.shell_of(here)
    checks.shell_of(here)
    assert len(asked) == 1


def test_the_shell_this_terminal_runs_is_reported(here, monkeypatch):
    shell_is(here, monkeypatch, "zsh", login="/bin/zsh")
    finding = checks.shell_finding(here)
    assert finding.status == OK
    assert finding.title == "zsh"
    assert finding.detail == []


def test_a_shell_that_is_not_the_login_one_is_worth_a_line(here, monkeypatch):
    here.system = "Darwin"
    shell_is(here, monkeypatch, "bash", login="/bin/zsh")
    assert "SHELL=/bin/zsh" in written([checks.shell_finding(here)])


def test_the_login_shell_is_not_reported_on_windows(here, monkeypatch):
    here.system = "Windows"
    shell_is(here, monkeypatch, "powershell", login="/bin/zsh")
    assert checks.shell_finding(here).detail == []


def test_each_shell_is_looked_for_in_the_files_it_actually_reads(tmp_path):
    assert checks.startup_files("zsh", "Darwin", tmp_path)[0] == tmp_path / ".zshrc"
    assert checks.startup_files("bash", "Darwin", tmp_path)[0] == tmp_path / ".bash_profile"
    assert checks.startup_files("bash", "Linux", tmp_path)[0] == tmp_path / ".bashrc"
    assert checks.startup_files("fish", "Darwin", tmp_path)[0] == \
        tmp_path / ".config" / "fish" / "config.fish"
    assert checks.startup_files("tcsh", "Darwin", tmp_path) == []


def test_the_installers_path_line_is_found_in_either_of_its_forms(tmp_path):
    (tmp_path / ".zshrc").write_text("# nothing here\n")
    (tmp_path / ".zprofile").write_text('. "$HOME/.local/bin/env"\n')
    files = checks.startup_files("zsh", "Darwin", tmp_path)
    assert checks.uv_on_startup(files) == tmp_path / ".zprofile"
    (tmp_path / ".zprofile").write_text('export PATH="$HOME/.local/bin:$PATH"\n')
    assert checks.uv_on_startup(files) == tmp_path / ".zprofile"


def test_no_startup_file_mentioning_uv_is_told_from_one_that_does(tmp_path):
    (tmp_path / ".zshrc").write_text("alias ll='ls -l'\n")
    assert checks.uv_on_startup(checks.startup_files("zsh", "Darwin", tmp_path)) is None


def test_fish_is_given_the_line_fish_understands():
    assert "fish_add_path" in checks.path_line("fish")
    assert checks.path_line("zsh").startswith("export PATH=")


# --- what powershell is allowed to run -------------------------------------- #

def listing(**scopes) -> str:
    """`Get-ExecutionPolicy -List`, with every scope not named left Undefined."""
    return "".join(f"{scope}={scopes.get(scope, 'Undefined')}\n"
                   for scope in checks.POLICY_SCOPES)


def policy(monkeypatch, effective, **scopes):
    """A machine whose PowerShell answers exactly this."""
    said = None if effective is None else f"{effective}\n" + listing(**scopes)
    monkeypatch.setattr(checks.security, "powershell", lambda *a, **k: said)


def test_windows_own_refusal_is_no_longer_a_job_for_the_student(tmp_path, monkeypatch):
    """VS Code's extension sets the Process policy itself before activating.

    So the default Restricted, which was the commonest Windows ticket under
    pixi, costs nobody a line on the screen; the way round it for a plain
    PowerShell window is still in the advice, for whoever reads the report.
    """
    policy(monkeypatch, "Restricted")
    finding = checks.scripts_finding(windows_here(tmp_path))
    assert finding.status == OK
    assert "Set-ExecutionPolicy RemoteSigned -Scope CurrentUser" in written([finding])
    assert "pixi" not in written([finding])


def test_a_policy_that_allows_scripts_is_fine(tmp_path, monkeypatch):
    policy(monkeypatch, "RemoteSigned", CurrentUser="RemoteSigned")
    finding = checks.scripts_finding(windows_here(tmp_path))
    assert finding.status == OK
    assert "set for CurrentUser" in written([finding])


def test_a_bypass_window_over_a_restricted_machine_is_fine_too(tmp_path, monkeypatch):
    policy(monkeypatch, "Bypass", Process="Bypass", LocalMachine="Restricted")
    finding = checks.scripts_finding(windows_here(tmp_path))
    assert finding.status == OK
    assert "A new window would enforce Restricted, set for LocalMachine" in written([finding])


def test_windows_refusing_to_say_is_not_read_as_a_refusal_to_run(tmp_path, monkeypatch):
    policy(monkeypatch, None)
    assert checks.scripts_finding(windows_here(tmp_path)) is None


def test_a_mac_is_not_asked_about_powershell(here, monkeypatch):
    here.system = "Darwin"
    policy(monkeypatch, "Restricted")
    assert checks.scripts_finding(here) is None


def test_the_policy_in_force_and_the_one_that_lasts_are_read_apart(monkeypatch):
    monkeypatch.setattr(checks.security, "powershell",
                        lambda *a, **k: "Bypass\n" + listing(Process="Bypass",
                                                             CurrentUser="AllSigned"))
    answer = checks.execution_policy()
    assert (answer.effective, answer.scope) == ("Bypass", "Process")
    assert (answer.lasting, answer.lasting_scope) == ("AllSigned", "CurrentUser")


@pytest.mark.parametrize("scope", ["MachinePolicy", "UserPolicy"])
def test_a_policy_the_machine_imposes_is_the_case_worth_a_warning(scope, monkeypatch, tmp_path):
    """Group Policy outranks the Process policy VS Code sets, so activation fails.

    Neither Set-ExecutionPolicy nor `-ExecutionPolicy Bypass` gets round it,
    and offering either costs a student on a locked-down laptop the one thing
    they were going to try.
    """
    policy(monkeypatch, "Restricted", **{scope: "Restricted"})
    for shell in ("powershell", "cmd", "bash"):
        finding = checks.scripts_finding(windows_here(tmp_path, shell))
        assert finding.status == WARN
        said = " ".join(finding.fix)
        assert "Set-ExecutionPolicy" not in said
        assert "-ExecutionPolicy Bypass" not in said
        assert "Command Prompt" in said


def test_an_imposed_policy_says_who_can_lift_it(monkeypatch, tmp_path):
    policy(monkeypatch, "AllSigned", MachinePolicy="AllSigned")
    finding = checks.scripts_finding(windows_here(tmp_path))
    said = written([finding])
    assert "IT support" in said
    assert "not digitally signed" in said
    assert "pixi" not in said


def test_a_student_already_out_of_powershell_is_not_sent_anywhere(monkeypatch, tmp_path):
    policy(monkeypatch, "Restricted", MachinePolicy="Restricted")
    said = " ".join(checks.scripts_finding(windows_here(tmp_path, "bash")).fix)
    assert "Git Bash" in said and "VS Code" in said


# --- a zip unpacked one level too deep -------------------------------------- #

def unpacked_twice(tmp_path: Path) -> Path:
    """What "Extract all" leaves behind when its default destination is taken."""
    outer = tmp_path / "instructing-machines"
    inner = outer / "instructing-machines"
    inner.mkdir(parents=True)
    (inner / "pyproject.toml").write_text(PYPROJECT)
    return outer


def test_the_folder_inside_this_one_is_found(tmp_path):
    outer = unpacked_twice(tmp_path)
    assert checks.folder_inside(outer) == outer / "instructing-machines"


def test_a_folder_with_no_course_folder_under_it_is_not_invented(tmp_path):
    (tmp_path / "holiday photos").mkdir()
    assert checks.folder_inside(tmp_path) is None


def test_standing_one_folder_above_the_course_folder_says_which_one_to_go_to(tmp_path):
    outer = unpacked_twice(tmp_path)
    here = Context(system="Windows", cwd=outer)
    finding = checks.folder_check(here)
    assert finding.status == FAIL
    said = written([finding])
    assert "the one inside this one" in finding.title
    assert f'cd "{outer / "instructing-machines"}"' in said
    assert "Extract all" in said
    assert "downloading again" in said


def test_a_mac_is_not_told_about_a_button_it_does_not_have(tmp_path):
    outer = unpacked_twice(tmp_path)
    said = written([checks.folder_check(Context(system="Darwin", cwd=outer))])
    assert "Extract all" not in said
    assert "Finder" in said


def test_a_folder_below_that_is_not_a_doubled_one_is_only_pointed_at(tmp_path):
    (tmp_path / "Downloads" / "the-course").mkdir(parents=True)
    (tmp_path / "Downloads" / "the-course" / "pyproject.toml").write_text(PYPROJECT)
    said = written([checks.folder_check(Context(system="Windows", cwd=tmp_path / "Downloads"))])
    assert "unpacked into a new folder" not in said
    assert f'cd "{tmp_path / "Downloads" / "the-course"}"' in said


def test_the_wider_search_is_still_what_answers_when_nothing_is_below(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "search_briefly", lambda *a, **k: [])
    finding = checks.folder_check(Context(system="Darwin", cwd=tmp_path))
    assert finding.title == "You are not in your course folder"


# --- security software ------------------------------------------------------ #

def installed(here, monkeypatch, products, survey=None):
    """A machine carrying `products`, with the ransomware setting off."""
    monkeypatch.setattr(checks.security, "survey",
                        lambda _: survey or Survey(products=products))
    monkeypatch.setattr(checks.security, "controlled_folder_access", lambda: False)


def answered(here, results=None, download=None):
    """The look at the network, already taken, so that no check takes one.

    Setting both is what makes `looked_at_the_network` believe it has already
    happened, which is the point: none of these tests may touch a socket.
    """
    here.probes = [probe.Probe("pypi.org", probe.REACHED, issuer="DigiCert Inc")] \
        if results is None else results
    here.download = probe.Download(probe.DOWNLOADED) if download is None else download


def test_antivirus_that_is_only_installed_is_not_a_job_to_do(here, monkeypatch):
    """The whole point: nearly every laptop has one and nearly none is at fault."""
    installed(here, monkeypatch, ["Bitdefender Total Security"])
    answered(here)
    findings = checks.security_check(here)
    assert statuses(findings) == [OK]
    assert "Bitdefender" in written(findings)
    assert "exclusions" not in written(findings)


def test_antivirus_that_intercepts_what_uv_accepts_is_not_held_against_it(here, monkeypatch):
    """The verdict inverted: uv trusts the system list the antivirus put itself in."""
    installed(here, monkeypatch, ["Kaspersky Internet Security"])
    answered(here, results=[probe.Probe("pypi.org", probe.INTERCEPTED,
                                        issuer="Kaspersky Web Anti-Virus", vendor="Kaspersky")])
    findings = checks.security_check(here)
    assert statuses(findings) == [OK]
    assert "letting uv through" in findings[0].title


def test_antivirus_that_is_in_the_way_gets_the_whole_paragraph(here, monkeypatch):
    installed(here, monkeypatch, ["Kaspersky Internet Security"])
    answered(here, download=probe.Download(probe.REFUSED, ["invalid peer certificate"]))
    findings = checks.security_check(here)
    assert statuses(findings) == [WARN]
    assert "Kaspersky" in written(findings)
    assert "exclusions" in written(findings)
    assert "pixi" not in written(findings)


def test_a_blocked_host_is_enough_to_ask_about_the_antivirus(here, monkeypatch):
    installed(here, monkeypatch, ["ESET Security", "Little Snitch"])
    answered(here, results=[
        probe.Probe("files.pythonhosted.org", probe.UNREACHABLE, error="timed out"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ])
    findings = checks.security_check(here)
    assert statuses(findings) == [WARN]
    assert "ESET Security" in written(findings)
    assert "Little Snitch" in written(findings)


def test_no_connection_at_all_is_not_blamed_on_the_antivirus(here, monkeypatch):
    installed(here, monkeypatch, ["Norton 360"])
    answered(here, results=[probe.Probe(host, probe.UNREACHABLE, error="timed out")
                            for host in ("pypi.org", "github.com")],
             download=probe.Download(probe.NOT_TRIED))
    findings = checks.security_check(here)
    assert statuses(findings) == [WARN]
    assert "exclusions" not in written(findings)
    assert "was not checked" in written(findings)


def test_offline_says_it_could_not_tell_rather_than_guessing(here, monkeypatch):
    here.offline = True
    installed(here, monkeypatch, ["Norton 360"])
    findings = checks.security_check(here)
    assert statuses(findings) == [WARN]
    assert "--offline" in written(findings)


def test_the_antivirus_windows_comes_with_is_not_worth_one(here, monkeypatch):
    here.system = "Windows"
    installed(here, monkeypatch, ["Windows Defender"])
    answered(here)
    assert statuses(checks.security_check(here)) == [OK]


def test_windows_refusing_to_say_is_not_read_as_nothing_installed(here, monkeypatch):
    here.system = "Windows"
    monkeypatch.setattr(checks.security, "survey", lambda _: Survey(asked=False))
    monkeypatch.setattr(checks.security, "controlled_folder_access", lambda: None)
    answered(here, download=probe.Download(probe.STOPPED, ["tcp connect error"]))
    findings = checks.security_check(here)
    assert statuses(findings) == [WARN]
    assert "could not rule them out" in written(findings)


def test_windows_refusing_to_say_is_let_go_when_uv_is_getting_through(here, monkeypatch):
    here.system = "Windows"
    monkeypatch.setattr(checks.security, "survey", lambda _: Survey(asked=False))
    monkeypatch.setattr(checks.security, "controlled_folder_access", lambda: False)
    answered(here)
    assert statuses(checks.security_check(here)) == [OK]


def test_controlled_folder_access_is_reported_separately(here, monkeypatch):
    here.system = "Windows"
    monkeypatch.setattr(checks.security, "survey", lambda _: Survey(products=[]))
    monkeypatch.setattr(checks.security, "controlled_folder_access", lambda: True)
    answered(here)
    findings = checks.security_check(here)
    assert statuses(findings) == [OK, WARN]
    assert "add uv" in written(findings)


def test_defender_is_told_apart_from_the_rest():
    survey = Survey(products=["Windows Defender", "ESET Security"])
    assert survey.third_party == ["ESET Security"]
    assert survey.built_in == ["Windows Defender"]


# --- the network ------------------------------------------------------------ #

def fake_probes(here, monkeypatch, results, download=None):
    monkeypatch.setattr(checks.probe, "probe_all", lambda hosts, **kw: results)
    monkeypatch.setattr(checks.probe, "clock_offset", lambda *a, **k: 0.0)
    monkeypatch.setattr(checks.probe, "uv_download",
                        lambda *a, **k: download or probe.Download(probe.DOWNLOADED))
    with_uv(here)


def test_offline_skips_the_network_but_says_why(here):
    here.offline = True
    findings = checks.network_check(here)
    assert statuses(findings) == [WARN]
    assert "--offline" in written(findings)


def test_without_uv_it_is_not_asked_to_download(here, monkeypatch):
    monkeypatch.setattr(checks.probe, "probe_all",
                        lambda hosts, **kw: [probe.Probe("pypi.org", probe.REACHED, issuer="DigiCert")])

    def never(*a, **k):
        raise AssertionError("uv was asked although there is none")
    monkeypatch.setattr(checks.probe, "uv_download", never)
    assert checks.looked_at_the_network(here)[1].outcome == probe.NOT_TRIED


def test_an_old_uv_is_asked_with_the_old_flag(here, monkeypatch):
    seen = {}
    monkeypatch.setattr(checks.probe, "probe_all",
                        lambda hosts, **kw: [probe.Probe("pypi.org", probe.REACHED, issuer="DigiCert")])
    monkeypatch.setattr(checks.probe, "uv_download",
                        lambda *a, **k: seen.update(k) or probe.Download(probe.DOWNLOADED))
    with_uv(here, version=(0, 9, 0))
    checks.looked_at_the_network(here)
    assert seen["system_certs"] == "--native-tls"


def test_interception_uv_accepts_is_reported_and_not_a_failure(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.INTERCEPTED,
                    issuer="Kaspersky Web Anti-Virus", vendor="Kaspersky"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ])
    findings = checks.network_check(here)
    assert FAIL not in statuses(findings)
    assert "Kaspersky" in findings[0].title and findings[0].status == OK


def test_interception_uv_refuses_names_the_product(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.INTERCEPTED,
                    issuer="Kaspersky Web Anti-Virus", vendor="Kaspersky"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ], download=probe.Download(probe.REFUSED, ["invalid peer certificate: UnknownIssuer"]))
    findings = checks.network_check(here)
    assert findings[0].status == FAIL
    assert "Kaspersky" in findings[0].title
    assert "HTTPS or SSL scanning" in written(findings)


def test_interception_that_could_not_be_tested_is_a_warning(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.INTERCEPTED, issuer="ESET SSL Filter CA", vendor="ESET"),
    ], download=probe.Download(probe.NOT_TRIED))
    findings = checks.network_check(here)
    assert findings[0].status == WARN


def test_a_certificate_that_will_not_verify_is_a_failure(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.UNVERIFIED, error="self signed certificate"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ], download=probe.Download(probe.NOT_TRIED))
    findings = checks.network_check(here)
    assert findings[0].status == FAIL
    assert "clock" in written(findings)


def test_a_certificate_only_this_python_cannot_check_is_a_smaller_thing(here, monkeypatch):
    """uv got through with the Keychain; `im` on /etc/ssl/cert.pem did not.

    That is what an antivirus on a Mac looks like now, and it stops `im get`
    and `im update` without stopping `uv sync`.
    """
    here.system = "Darwin"
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.UNVERIFIED, error="unable to get local issuer"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ])
    findings = checks.network_check(here)
    assert FAIL not in statuses(findings)
    said = written(findings)
    assert "im update" in said and "Keychain" in said


def test_an_unfamiliar_authority_is_only_a_warning(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.UNKNOWN_CA, issuer="Acme Corp Root"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ], download=probe.Download(probe.NOT_TRIED))
    findings = checks.network_check(here)
    assert FAIL not in statuses(findings)
    assert WARN in statuses(findings)


def test_nothing_reachable_at_all_is_said_once(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe(host, probe.UNREACHABLE, error="timed out")
        for host in ("pypi.org", "github.com", "files.pythonhosted.org")
    ])
    findings = checks.network_check(here)
    assert len(findings) == 1
    assert "cannot reach the internet at all" in findings[0].title


def test_one_blocked_host_is_told_apart_from_being_offline(here, monkeypatch):
    fake_probes(here, monkeypatch, [
        probe.Probe("release-assets.githubusercontent.com", probe.UNREACHABLE, error="timed out"),
        probe.Probe("pypi.org", probe.REACHED, issuer="DigiCert Inc"),
    ])
    findings = checks.network_check(here)
    assert "the internet itself is fine" in written(findings)
    assert OK in statuses(findings)


def test_a_wrong_clock_is_noticed(here, monkeypatch):
    fake_probes(here, monkeypatch,
                [probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc")])
    monkeypatch.setattr(checks.probe, "clock_offset", lambda *a, **k: 7200.0)
    assert "clock is wrong" in written(checks.network_check(here))


def test_uv_downloading_for_itself_is_the_line_that_settles_it(here, monkeypatch):
    fake_probes(here, monkeypatch,
                [probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc")])
    findings = checks.network_check(here)
    assert "uv downloaded from PyPI itself" in written(findings)
    assert FAIL not in statuses(findings)


def test_a_certificate_uv_will_not_accept_is_a_failure(here, monkeypatch):
    fake_probes(here, monkeypatch,
                [probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc")],
                download=probe.Download(probe.REFUSED,
                                        ["invalid peer certificate: UnknownIssuer"]))
    findings = checks.network_check(here)
    assert FAIL in statuses(findings)
    assert "invalid peer certificate: UnknownIssuer" in written(findings)
    assert "HTTPS or SSL scanning" in written(findings)


def test_uv_failing_for_a_reason_nobody_listed_is_only_a_warning(here, monkeypatch):
    fake_probes(here, monkeypatch,
                [probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc")],
                download=probe.Download(probe.PUZZLING, ["error: something new"]))
    findings = checks.network_check(here)
    assert FAIL not in statuses(findings)
    assert "error: something new" in written(findings)


def test_the_long_paragraph_is_written_out_once_and_pointed_at_after(here, monkeypatch):
    """Two checks, both right, and one explanation between them."""
    installed(here, monkeypatch, ["Kaspersky Internet Security"])
    fake_probes(here, monkeypatch, [
        probe.Probe("pypi.org", probe.INTERCEPTED,
                    issuer="Kaspersky Web Anti-Virus", vendor="Kaspersky"),
        probe.Probe("github.com", probe.REACHED, issuer="DigiCert Inc"),
    ], download=probe.Download(probe.REFUSED, ["invalid peer certificate"]))

    first = checks.security_check(here)
    second = checks.network_check(here)
    everything = "\n".join(line for f in first + second for line in f.advice)
    assert everything.count("add your course folder, and uv, to whatever") == 1
    assert everything.count("This is the same thing as") == 2


# --- putting it together ---------------------------------------------------- #

def quiet(*findings):
    """A check list that produces exactly what a test asks it to."""
    return [lambda ctx, made=list(findings): made]


def test_a_clean_run_says_so_and_succeeds():
    lines = []
    code = doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(OK, checks.MACHINE, "macOS")))
    assert code == 0
    assert "Nothing here looks wrong" in "\n".join(lines)


def test_ci_and_fix_reach_the_checks():
    seen = []
    doctor.diagnose(lambda _: None, ci=True, fix=True,
                    checks=[lambda ctx: seen.append((ctx.ci, ctx.fix))])
    assert seen == [(True, True)]


def test_only_what_can_be_acted_on_reaches_the_screen():
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(OK, checks.MACHINE, "macOS"),
        checks.Finding(WARN, checks.UV, "something to fix",
                       detail=["seen at /somewhere"],
                       advice=["The long way round, which is why this is wrong."],
                       fix=["    do this"])))
    printed = "\n".join(lines)
    assert "something to fix" in printed
    assert "    do this" in printed
    assert "macOS" not in printed
    assert "The long way round" not in printed
    assert "seen at /somewhere" not in printed


def test_a_finding_with_no_short_answer_falls_back_to_its_long_one():
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(FAIL, checks.UV, "something is wrong",
                       advice=["Here is the long way round."])))
    assert "Here is the long way round." in "\n".join(lines)


def test_every_block_has_a_blank_line_on_each_side_and_never_two():
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(FAIL, checks.UV, "one", fix=["    do this"]),
        checks.Finding(WARN, checks.FOLDER, "two", fix=["", "    and this", ""])))
    assert lines[0] == ""
    assert lines[-1] == ""
    assert "\n\n\n" not in "\n".join(lines)
    for number, line in enumerate(lines):
        if line.startswith(("✓", "!", "✗", "+", "x")) and number:
            assert lines[number - 1] == "", f"no blank line before {line!r}"
            assert lines[number + 1] == "", f"no blank line after {line!r}"


# --- one step of the staircase at a time ------------------------------------ #

def not_activated(**extra):
    """The environment, built and standing unused."""
    return checks.Finding(WARN, checks.ENVIRONMENT,
                          "The course environment is not active in this terminal",
                          fix=["Open a notebook, then a new terminal.", "",
                               "Then run `im doctor` again."],
                          alone=["Everything looks fine, but the course environment is",
                                 "not active in this terminal.", "", "Open a notebook."],
                          **extra)


def test_an_unused_environment_on_a_machine_where_all_else_is_fine():
    lines = []
    code = doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(OK, checks.MACHINE, "macOS"), not_activated()))
    printed = "\n".join(lines)
    assert code == 0
    assert "Everything looks fine" in printed
    assert "im doctor" not in printed


def test_an_unused_environment_comes_before_whatever_else_is_wrong():
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        not_activated(),
        checks.Finding(FAIL, checks.INTERNET, "a blocked host", fix=["    do this"])))
    printed = "\n".join(lines)
    assert "Then run `im doctor` again" in printed
    assert "a blocked host" not in printed
    assert "Everything looks fine" not in printed


def test_the_thing_that_is_wrong_wins_when_activating_could_not_work():
    """Activation is not a step a student can climb without uv."""
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        not_activated(),
        checks.Finding(FAIL, checks.UV, "uv is not installed", fix=["    install uv"])))
    printed = "\n".join(lines)
    assert "uv is not installed" in printed
    assert "    install uv" in printed
    assert "Everything looks fine" not in printed


def test_a_terminal_that_cannot_run_scripts_wins_for_the_same_reason():
    lines = []
    doctor.diagnose(lines.append, checks=quiet(
        not_activated(),
        checks.Finding(WARN, checks.SHELL, "PowerShell is not allowed to run scripts",
                       fix=["    use Command Prompt"])))
    assert "use Command Prompt" in "\n".join(lines)


def test_being_outside_the_folder_ends_the_command_there():
    looked = []
    lines = []
    doctor.diagnose(lines.append, checks=[
        lambda ctx: checks.Finding(FAIL, checks.FOLDER, "not in it",
                                   fix=["Please navigate to it."], stop=True),
        lambda ctx: looked.append(1) or checks.Finding(OK, checks.UV, "uv"),
    ])
    assert looked == []
    assert "\n".join(lines).strip() == "Please navigate to it."


def test_the_reasoning_is_kept_for_whoever_wants_it(tmp_path, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(tmp_path))
    finding = checks.Finding(FAIL, checks.UV, "something is wrong",
                             advice=["The long way round."], fix=["    do this"])
    lines = []
    doctor.diagnose(lines.append, verbose=True, checks=quiet(finding))
    assert "The long way round." in "\n".join(lines)

    doctor.diagnose(lambda _: None, report=True, cwd=tmp_path, checks=quiet(finding))
    assert "The long way round." in (tmp_path / doctor.REPORT_NAME).read_text()


def test_verbose_shows_everything_that_was_looked_at():
    lines = []
    doctor.diagnose(lines.append, verbose=True, checks=quiet(
        checks.Finding(OK, checks.MACHINE, "macOS"),
        checks.Finding(WARN, checks.UV, "something to fix", advice=["fix it"])))
    assert "macOS" in "\n".join(lines)


def test_the_report_holds_the_lines_the_screen_left_out(tmp_path, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(tmp_path))
    doctor.diagnose(lambda _: None, report=True, cwd=tmp_path, checks=quiet(
        checks.Finding(OK, checks.MACHINE, "macOS"),
        checks.Finding(FAIL, checks.UV, "uv is not installed", advice=["install it"])))
    assert "macOS" in (tmp_path / doctor.REPORT_NAME).read_text()


def test_the_report_names_uv_and_its_settings_and_not_pixis(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_PYTHON_PREFERENCE", "system")
    monkeypatch.setenv("PIXI_PROJECT_ROOT", "/old")

    def found_uv(ctx):
        with_uv(ctx)
        return checks.Finding(OK, checks.UV, "uv 0.13.0")
    doctor.diagnose(lambda _: None, report=True, cwd=tmp_path, checks=[found_uv])
    text = (tmp_path / doctor.REPORT_NAME).read_text()
    assert "UV_PYTHON_PREFERENCE=system" in text
    assert "uv           0.13.0" in text
    assert "PIXI_PROJECT_ROOT" not in text


def test_a_warning_on_its_own_does_not_fail_the_command():
    lines = []
    code = doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(WARN, checks.FOLDER, "inside OneDrive", advice=["move it"])))
    assert code == 0
    assert "move it" in "\n".join(lines)


def test_a_failure_fails_the_command_and_is_listed_first():
    lines = []
    code = doctor.diagnose(lines.append, checks=quiet(
        checks.Finding(WARN, checks.FOLDER, "a warning", advice=["later"]),
        checks.Finding(FAIL, checks.UV, "a failure", advice=["first"])))
    assert code == 1
    printed = "\n".join(lines)
    assert printed.index("a failure") < printed.index("a warning")


def test_a_check_that_crashes_costs_only_itself():
    def explodes(ctx):
        raise RuntimeError("a corner nobody foresaw")

    lines = []
    code = doctor.diagnose(lines.append, verbose=True, checks=[
        explodes, lambda ctx: checks.Finding(OK, checks.UV, "uv 0.13.0")])
    assert code == 0
    printed = "\n".join(lines)
    assert "could not be run" in printed
    assert "uv 0.13.0" in printed


def test_the_report_holds_the_findings_and_no_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(tmp_path))
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_not_for_sharing")
    doctor.diagnose(lambda _: None, report=True, cwd=tmp_path, checks=quiet(
        checks.Finding(FAIL, checks.UV, "uv is not installed", advice=["install it"])))
    written_out = (tmp_path / doctor.REPORT_NAME).read_text()
    assert "uv is not installed" in written_out
    assert "install it" in written_out
    assert "ghp_not_for_sharing" not in written_out


def test_the_symbols_fall_back_when_the_terminal_cannot_print_them():
    class Ancient:
        encoding = "cp437"

    assert doctor.marks(Ancient())[OK] == "+"

    class Modern:
        encoding = "utf-8"

    assert doctor.marks(Modern())[OK] == "✓"


def nothing_on_the_machine(monkeypatch):
    """The real uv, VS Code and security software, all kept out of an end-to-end run."""
    monkeypatch.setattr(checks.security, "survey", lambda _: Survey(products=[]))
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: None)
    monkeypatch.setattr(checks.uvenv, "uv_locations", lambda *a, **k: [])
    monkeypatch.setattr(checks.uvenv, "uv_on_path", lambda: None)
    monkeypatch.setattr(checks.editor, "code_command", lambda: None)


def test_the_command_runs_from_outside_a_course_folder(tmp_path, monkeypatch):
    """`im doctor` is the one command that must work where the others refuse."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(checks, "search_briefly", lambda *a, **k: [])
    nothing_on_the_machine(monkeypatch)
    result = CliRunner().invoke(main, ["doctor", "--offline"])
    assert result.exit_code == 1
    assert result.output.strip() == (
        "Please navigate to your instructing-machines folder using the cd\n"
        "command, and run `im doctor` again once you are there.")


def test_the_command_runs_inside_one(course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    nothing_on_the_machine(monkeypatch)
    result = CliRunner().invoke(main, ["doctor", "--offline"])
    assert "uv is not installed" in result.output
    assert "im doctor --report" in result.output


def test_verbose_is_where_the_whole_scan_still_lives(course, monkeypatch):
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    nothing_on_the_machine(monkeypatch)
    result = CliRunner().invoke(main, ["doctor", "--offline", "-v"])
    assert str(course) in result.output
    assert "Internet access" in result.output


def test_a_whole_run_on_a_working_folder_says_nothing_about_pixi(course, monkeypatch):
    """End to end, every check, on a folder as `uv sync` leaves it."""
    monkeypatch.setenv("IM_COURSE_FOLDER", str(course))
    nothing_on_the_machine(monkeypatch)
    build(course)
    uv = Path.home() / ".local" / "bin" / "uv"
    monkeypatch.setattr(checks.uvenv, "uv_locations", lambda *a, **k: [uv])
    monkeypatch.setattr(checks.uvenv, "uv_on_path", lambda: uv)
    monkeypatch.setattr(checks.uvenv, "uv_version", lambda *a, **k: (0, 13, 0))
    monkeypatch.setattr(checks, "run_answer", lambda *a, **k: (0, ""))
    monkeypatch.setattr(checks, "terminal_python", lambda ctx: course / ".venv" / "bin" / "python")
    lines = []
    doctor.diagnose(lines.append, offline=True, verbose=True, ci=True, cwd=course)
    printed = "\n".join(lines)
    assert "pixi" not in printed.lower()
    assert "The environment matches uv.lock" in printed


# --- settings in the terminal that redirect downloads ----------------------- #

@pytest.fixture
def clean_terminal(monkeypatch):
    """A terminal with none of these set, which is the case being departed from."""
    for name in checks.PROXY_VARIABLES + checks.CERTIFICATE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    for name in checks.CONDA_SET_MARKERS.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    return monkeypatch


def test_a_clean_terminal_says_nothing(here, clean_terminal):
    assert checks.proxy_check(here) is None


def test_condas_own_certificates_are_not_somebody_elses(here, clean_terminal, tmp_path):
    clean_terminal.setenv("SSL_CERT_FILE", str(tmp_path / "ssl" / "cacert.pem"))
    clean_terminal.setenv("__CONDA_OPENSSL_CERT_FILE_SET", "1")
    assert checks.proxy_check(here) is None


def test_certificates_inside_the_active_conda_environment_are_its_own(here, clean_terminal, tmp_path):
    bundle = tmp_path / "env" / "cacert.pem"
    bundle.parent.mkdir()
    bundle.write_text("")
    clean_terminal.setenv("CONDA_PREFIX", str(tmp_path / "env"))
    clean_terminal.setenv("SSL_CERT_FILE", str(bundle))
    assert checks.proxy_check(here) is None


def test_a_bundle_from_elsewhere_is_named_along_with_the_way_to_clear_it(
        here, clean_terminal, tmp_path):
    bundle = tmp_path / "corporate.pem"
    bundle.write_text("")
    clean_terminal.setenv("SSL_CERT_FILE", str(bundle))
    finding = checks.proxy_check(here)
    assert finding.status == WARN
    assert "SSL_CERT_FILE" in finding.title
    assert any("SSL_CERT_FILE" in line for line in finding.fix)
    assert "pixi" not in written([finding]).lower()


def test_a_proxy_is_named_in_the_line_a_student_reads(here, clean_terminal):
    clean_terminal.setenv("HTTPS_PROXY", "http://proxy.example.edu:8080")
    finding = checks.proxy_check(here)
    assert finding.status == WARN
    assert "HTTPS_PROXY" in finding.title
    assert "HTTPS_PROXY=http://proxy.example.edu:8080" in finding.detail


def test_an_index_uv_is_sent_to_is_named(here, clean_terminal):
    clean_terminal.setenv("UV_INDEX_URL", "https://mirror.example.edu/simple")
    assert "UV_INDEX_URL" in checks.proxy_check(here).title


def test_addresses_to_skip_are_not_a_redirection(here, clean_terminal):
    clean_terminal.setenv("NO_PROXY", "localhost,127.0.0.1")
    assert checks.proxy_check(here) is None


def test_a_certificate_file_that_is_not_there_is_still_a_failure(here, clean_terminal, tmp_path):
    clean_terminal.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "gone.pem"))
    finding = checks.proxy_check(here)
    assert finding.status == FAIL
    assert any("REQUESTS_CA_BUNDLE" in line for line in finding.fix)


def test_one_windows_variable_is_not_reported_as_two(monkeypatch, tmp_path):
    windows = Context(system="Windows", cwd=tmp_path, shell="powershell")
    for name in checks.PROXY_VARIABLES + checks.CERTIFICATE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.edu:8080")
    monkeypatch.setenv("https_proxy", "http://proxy.example.edu:8080")
    finding = checks.proxy_check(windows)
    assert len([line for line in finding.fix if "Remove-Item" in line]) == 1


# --- fixes written for the terminal they will be pasted into ---------------- #

@pytest.mark.parametrize("value, expected", [
    (r"C:\Program Files\Git\bin\bash.exe", "bash"),   # $SHELL, as Git sets it
    ("powershell.exe", "powershell"),
    ("-zsh", "zsh"),                                  # a login shell names itself so
    ("/bin/zsh", "zsh"),
    ("PWSH.EXE", "pwsh"),
    (None, ""),
])
def test_a_shell_is_recognised_however_its_name_arrives(value, expected):
    assert checks.shell_named(value) == expected


def test_the_program_that_ran_im_is_not_reported_as_a_shell(monkeypatch, tmp_path):
    monkeypatch.setattr(checks, "parent_name", lambda _: "uv")
    monkeypatch.delenv("SHELL", raising=False)
    here = Context(system="Windows", cwd=tmp_path)
    assert checks.shell_of(here) is None
    assert checks.shell_finding(here).title == "Could not tell what this terminal is running"


def test_an_unknown_windows_terminal_is_written_for_powershell(monkeypatch, tmp_path):
    monkeypatch.setattr(checks, "parent_name", lambda _: "uv")
    monkeypatch.delenv("SHELL", raising=False)
    assert checks.windows_dialect(Context(system="Windows", cwd=tmp_path)) == "powershell"


@pytest.mark.parametrize("shell, expected", [
    ("powershell", "    Remove-Item Env:HTTPS_PROXY"),
    ("pwsh", "    Remove-Item Env:HTTPS_PROXY"),
    ("cmd", "    set HTTPS_PROXY="),
    ("bash", "    unset HTTPS_PROXY"),
])
def test_clearing_a_variable_is_said_in_the_language_of_the_terminal(shell, expected, tmp_path):
    assert checks.unset_lines(windows_here(tmp_path, shell), ["HTTPS_PROXY"]) == [expected]


@pytest.mark.parametrize("shell, verb", [
    ("powershell", "move"), ("cmd", "move"), ("pwsh", "move"), ("bash", "mv"),
])
def test_moving_a_folder_is_said_in_the_language_of_the_terminal(shell, verb, tmp_path):
    said = checks.move_command(windows_here(tmp_path, shell), Path(r"C:\a"), r"C:\b")
    assert said == verb + r' "C:\a" "C:\b"'


def test_a_mac_is_always_told_mv(tmp_path):
    here = Context(system="Darwin", cwd=tmp_path, shell="zsh")
    assert checks.move_command(here, Path("/a"), "/b").startswith("mv ")


# --- a terminal that cannot print what the answer is written in ------------- #

class Narrow:
    """A stream on a code page with neither a tick nor an em dash in it."""

    encoding = "cp437"

    def __init__(self):
        self.lines = []

    def write(self, text):
        text.encode(self.encoding)          # what click.echo would do, and it raises
        self.lines.append(text)


def test_a_narrow_terminal_gets_letters_it_can_print():
    assert doctor.marks(Narrow()) == {OK: "+", WARN: "!", FAIL: "x"}
    assert doctor.marks()[OK] in ("+", "✓")


def test_the_punctuation_goes_too_not_only_the_ticks():
    said = doctor.sayable("a university guide — or another course — often does",
                          plain=True)
    assert said == "a university guide -- or another course -- often does"
    said.encode("cp437")


def test_nothing_is_taken_out_of_a_terminal_that_can_print_it():
    line = "a university guide — often does"
    assert doctor.sayable(line, plain=False) == line


def test_the_whole_answer_survives_a_narrow_terminal(tmp_path, monkeypatch):
    """End to end, through a stream that raises on the em dash the answer uses."""
    folder = tmp_path / "OneDrive" / "instructing-machines"
    folder.mkdir(parents=True)
    (folder / "pyproject.toml").write_text(PYPROJECT)
    monkeypatch.setenv("IM_COURSE_FOLDER", str(folder))
    nothing_on_the_machine(monkeypatch)
    narrow = Narrow()
    doctor.diagnose(narrow.write, offline=True, stream=narrow, verbose=True)
    printed = "".join(narrow.lines)
    assert "OneDrive" in printed
    assert "--" in printed and "—" not in printed


def test_a_windows_bash_is_called_what_a_student_sees_on_the_window(here, monkeypatch):
    here.system = "Windows"
    shell_is(here, monkeypatch, "bash")
    assert checks.shell_finding(here).title == "Git Bash"


def test_a_mac_bash_is_just_bash(here, monkeypatch):
    here.system = "Darwin"
    shell_is(here, monkeypatch, "bash")
    assert checks.shell_finding(here).title == "bash"


# --- the VS Code side: the folder's own settings ---------------------------- #

SETTINGS = """{
    // The comment above a setting is the reason it is there, which is why this
    // file cannot be read with json.loads.
    "jupyter.widgetScriptSources": [],
    // Makes .venv this folder's interpreter, above anything chosen elsewhere.
    "python-envs.pythonProjects": [
        { "path": ".", "envManager": "ms-python.python:venv" },
    ],
}
"""


def settings_file(course: Path, text: str = SETTINGS) -> Path:
    path = course / ".vscode" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def settings_findings(course: Path, **context) -> list:
    ctx = Context(system=platform.system(), cwd=course, folder=course, **context)
    return checks.vscode_settings_check(ctx)


def test_a_folder_as_the_course_ships_it_is_reported_as_set_up(course):
    settings_file(course)
    findings = settings_findings(course)
    assert statuses(findings) == [OK]
    assert ".venv" in written(findings)


def test_the_entry_is_read_out_of_a_file_full_of_comments():
    status, entry = checks.projects_entry(editor.parse(SETTINGS))
    assert status == "ok" and entry["envManager"] == checks.VENV_MANAGER


def test_a_missing_interpreter_entry_offers_the_fix(course):
    settings_file(course, '{\n    "jupyter.widgetScriptSources": [],\n}\n')
    warned = [f for f in settings_findings(course) if f.status == WARN]
    assert len(warned) == 1
    assert "not told to use .venv" in warned[0].title
    assert "    im doctor --fix" in warned[0].fix
    assert "Reload Window" in "\n".join(warned[0].fix)


def test_an_interpreter_picked_by_hand_is_told_from_a_missing_one(course):
    settings_file(course, SETTINGS.replace("ms-python.python:venv", "ms-python.python:system"))
    warned = [f for f in settings_findings(course) if f.status == WARN]
    assert "switched to another Python" in warned[0].title
    assert "ms-python.python:system" in written(warned)


def test_fix_puts_the_entry_back_and_says_to_reload(course, monkeypatch):
    settings_file(course, '{\n    "jupyter.widgetScriptSources": [],\n}\n')
    restored = []
    monkeypatch.setattr("im_course_tools.environment.restore_interpreter_entry",
                        lambda folder: restored.append(folder) or True, raising=False)
    findings = settings_findings(course, fix=True)
    assert restored == [course]
    assert "is .venv again" in findings[0].title
    assert "Reload Window" in "\n".join(findings[0].fix)


def test_a_fix_that_fails_is_reported_and_not_fatal(course, monkeypatch):
    settings_file(course, '{\n    "jupyter.widgetScriptSources": [],\n}\n')

    def broken(folder):
        raise PermissionError("settings.json is read-only")
    monkeypatch.setattr("im_course_tools.environment.restore_interpreter_entry",
                        broken, raising=False)
    findings = settings_findings(course, fix=True)
    assert "read-only" in written(findings)
    assert "    im update" in findings[0].fix


def test_without_fix_nothing_is_changed(course, monkeypatch):
    settings_file(course, '{\n    "jupyter.widgetScriptSources": [],\n}\n')

    def never(folder):
        raise AssertionError("changed without being asked")
    monkeypatch.setattr("im_course_tools.environment.restore_interpreter_entry",
                        never, raising=False)
    settings_findings(course)


def test_a_folder_with_no_settings_file_at_all_is_sent_to_im_update(course):
    warned = [f for f in settings_findings(course) if f.status == WARN]
    assert any("im update" in "\n".join(f.fix) for f in warned)


def test_a_settings_file_that_will_not_parse_is_said_so(course):
    settings_file(course, '{\n    "jupyter.widgetScriptSources": [\n')
    findings = settings_findings(course)
    assert statuses(findings) == [WARN]
    assert "could not be read" in findings[0].title


def test_the_book_s_own_copy_is_left_alone(course):
    authoring = course.joinpath(*checks.AUTHORING_SETTINGS)
    authoring.parent.mkdir(parents=True, exist_ok=True)
    authoring.write_text("{}")
    assert settings_findings(course) == []


def test_a_folder_that_no_longer_sets_widget_sources_is_named(course):
    settings_file(course, SETTINGS.replace('"jupyter.widgetScriptSources": [],', ""))
    warned = [f for f in settings_findings(course) if f.status == WARN]
    assert checks.WIDGET_SOURCES in warned[0].title


def test_a_folder_that_lets_vscode_download_widget_code_is_named(course):
    settings_file(course, SETTINGS.replace('"jupyter.widgetScriptSources": []',
                                           '"jupyter.widgetScriptSources": ["jsdelivr.com"]'))
    warned = [f for f in settings_findings(course) if f.status == WARN]
    assert "download widget code" in warned[0].title


def extension_js(venv: Path, name: str, modules: dict[str, str]) -> None:
    """An nbextension announcing the modules it serves, and the files it names."""
    share = venv / "share" / "jupyter"
    folder = share / "nbextensions" / name
    folder.mkdir(parents=True)
    pairs = ",\n".join(f'      "{module}": "{target}"' for module, target in modules.items())
    (folder / "extension.js").write_text(
        "define(function() {\n  window.requirejs?.config({\n    map: {\n      '*': {\n"
        f"{pairs}\n      }}\n    }}\n  }});\n}});\n")
    for target in modules.values():
        path = share / (target + ".js")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")


def test_widget_code_the_environment_serves_is_found_the_way_vscode_finds_it(course):
    venv = course / ".venv"
    extension_js(venv, "anywidget", {"anywidget": "nbextensions/anywidget/index"})
    assert list(checks.servable(venv)) == ["anywidget"]


def test_a_widget_whose_code_is_not_in_the_environment_is_named(course, monkeypatch):
    settings_file(course)
    build(course)
    extension_js(course / ".venv", "anywidget", {"anywidget": "nbextensions/anywidget/index"})
    monkeypatch.setattr(checks, "widget_requests", lambda *a: {
        "anywidget": ["steps_widget"], "@jupyter-widgets/controls": ["ipywidgets"]})
    findings = settings_findings(course, env_python=course / ".venv" / "bin" / "python")
    warned = [f for f in findings if f.status == WARN]
    assert "will not draw" in warned[0].title
    assert any("@jupyter-widgets/controls" in line for line in warned[0].detail)


def test_widgets_that_will_draw_say_so(course, monkeypatch):
    settings_file(course)
    build(course)
    extension_js(course / ".venv", "anywidget", {"anywidget": "nbextensions/anywidget/index"})
    monkeypatch.setattr(checks, "widget_requests", lambda *a: {"anywidget": ["steps_widget"]})
    findings = settings_findings(course, env_python=course / ".venv" / "bin" / "python")
    assert statuses(findings) == [OK, OK]


def test_the_widget_probe_runs_in_a_real_python(tmp_path):
    """It is source code handed to another interpreter, so it is run once for real."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\ndependencies = ["not-a-real-package>=1"]\n')
    output = subprocess.run([sys.executable, "-c", checks.WIDGET_PROBE, str(pyproject)],
                            capture_output=True, text=True)
    assert output.returncode == 0, output.stderr
    answer = json.loads(output.stdout.strip().splitlines()[-1])
    assert answer is None or isinstance(answer, dict)


# --- the VS Code side: the student's own settings --------------------------- #

def user_settings(data: Path, text: str, profile: str | None = None) -> Path:
    folder = data / "User" if profile is None else data / "User" / "profiles" / profile
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(text)
    return folder / "settings.json"


def user_findings(data: Path, **context) -> list:
    return checks.user_settings_check(Context(system="Darwin", cwd=data, vscode_data=data,
                                              **context))


def test_the_pixi_extensions_global_switch_is_a_failure_pointing_at_retire_pixi(tmp_path):
    data = tmp_path / "Code"
    path = user_settings(data, '{\n  // mine\n  "python.useEnvironmentsExtension": false,\n}\n')
    findings = user_findings(data)
    assert statuses(findings) == [FAIL]
    assert str(path) in findings[0].detail[0]
    assert checks.RETIRE_PIXI in "\n".join(findings[0].fix)


def test_the_switch_is_found_in_another_profile_too(tmp_path):
    data = tmp_path / "Code"
    user_settings(data, "{}\n")
    user_settings(data, '{ "python.useEnvironmentsExtension": false }', profile="-5a2b1c")
    assert statuses(user_findings(data)) == [FAIL]


def test_a_default_python_outranked_by_the_folder_is_only_noted(tmp_path):
    data = tmp_path / "Code"
    user_settings(data, '{ "python.defaultInterpreterPath": "/usr/bin/python3" }')
    findings = user_findings(data, projects_entry="ok")
    assert statuses(findings) == [OK]
    assert "python.defaultInterpreterPath" in findings[0].detail[0]


def test_a_default_python_with_nothing_to_outrank_it_is_a_warning(tmp_path):
    data = tmp_path / "Code"
    user_settings(data, '{ "python-envs.defaultEnvManager": "ms-python.python:conda" }')
    findings = user_findings(data, projects_entry="missing")
    assert statuses(findings) == [WARN]
    assert "    im doctor --fix" in findings[0].fix


def test_settings_that_leave_the_python_alone_say_so(tmp_path):
    data = tmp_path / "Code"
    user_settings(data, '{ "editor.fontSize": 14 }')
    assert statuses(user_findings(data, projects_entry="ok")) == [OK]


def test_no_user_settings_at_all_says_nothing(tmp_path):
    assert user_findings(tmp_path / "Code") == []


def test_ci_does_not_look_at_anybodys_vscode(tmp_path):
    data = tmp_path / "Code"
    user_settings(data, '{ "python.useEnvironmentsExtension": false }')
    assert user_findings(data, ci=True) == []


# --- the VS Code side: the editor and its extensions ------------------------ #

def test_extensions_are_reported_with_their_versions():
    listed = "ms-python.python@2026.4.0\nmunch-group.im-pixi-vscode@0.1.8\n\n"
    assert checks.installed_extensions(listed) == {
        "ms-python.python": "2026.4.0",
        "munch-group.im-pixi-vscode": "0.1.8",
    }


def with_extensions(monkeypatch, course, listed: str, **context):
    monkeypatch.setattr(checks.editor, "code_command", lambda: "code")
    monkeypatch.setattr(checks, "run_briefly", lambda *a, **k: listed)
    return checks.vscode_check(Context(system=platform.system(), cwd=course, folder=course,
                                       **context))


def test_the_three_extensions_are_looked_for_and_shown(monkeypatch, course):
    listed = "\n".join(f"{key}@1.0.0" for key, _ in checks.EXTENSIONS)
    findings = with_extensions(monkeypatch, course, listed)
    assert statuses(findings) == [OK]
    for key, _ in checks.EXTENSIONS:
        assert any(key in line for line in findings[0].detail)


def test_the_pixi_extension_is_no_longer_asked_for(monkeypatch, course):
    assert checks.PIXI_EXTENSION not in [key for key, _ in checks.EXTENSIONS]
    findings = with_extensions(monkeypatch, course, "")
    assert "code --install-extension munch-group.im-pixi-vscode" not in written(findings)


def test_each_missing_extension_is_named_itself(monkeypatch, course):
    listed = "\n".join(f"{key}@1.0.0" for key, _ in checks.EXTENSIONS if key != "quarto.quarto")
    warned = [f for f in with_extensions(monkeypatch, course, listed) if f.status == WARN]
    assert warned[0].fix == ["    code --install-extension quarto.quarto"]


def test_the_pixi_extension_still_installed_is_a_conflict_sent_to_retire_pixi(monkeypatch, course):
    listed = "\n".join(f"{key}@1.0.0" for key, _ in checks.EXTENSIONS)
    listed += "\nmunch-group.im-pixi-vscode@0.1.11\n"
    findings = with_extensions(monkeypatch, course, listed)
    assert statuses(findings) == [WARN, OK]
    assert findings[0].fix == [f"    {checks.RETIRE_PIXI}"]


def test_ci_does_not_ask_for_an_editor(monkeypatch, course):
    assert with_extensions(monkeypatch, course, "", ci=True) == []


def folder_findings(monkeypatch, course: Path, opened: list, **context):
    """The folder check, with VS Code remembering exactly `opened`."""
    monkeypatch.setattr(checks.editor, "opened_folders",
                        lambda data=None: [checks.editor.Opened(folder, when)
                                           for folder, when in opened])
    return checks.vscode_folder_check(
        Context(system=platform.system(), cwd=course, folder=course, **context))


def test_a_subfolder_opened_in_vscode_is_named(monkeypatch, course):
    (course / "week1").mkdir()
    found = folder_findings(monkeypatch, course, [(course / "week1", 2000)])
    assert found.status == WARN
    assert any("week1" in line for line in found.detail)
    assert str(course) in "\n".join(found.fix)
    assert "pixi" not in written([found])


def test_a_subfolder_used_since_the_course_folder_is_still_named(monkeypatch, course):
    (course / "week1").mkdir()
    found = folder_findings(monkeypatch, course, [(course, 1000), (course / "week1", 2000)])
    assert found.status == WARN


def test_a_mistake_already_put_right_is_not_brought_up(monkeypatch, course):
    (course / "week1").mkdir()
    found = folder_findings(monkeypatch, course, [(course / "week1", 1000), (course, 2000)])
    assert found.status == OK


def test_a_folder_with_its_own_pyproject_is_a_project_of_its_own(monkeypatch, course):
    nested = course / "student-folder"
    nested.mkdir()
    (nested / "pyproject.toml").write_text('[project]\nname = "other"\n')
    (nested / "week1").mkdir()
    found = folder_findings(monkeypatch, course, [(nested, 2000), (nested / "week1", 3000)])
    assert found is None


def test_folders_outside_the_course_or_gone_are_not_its_business(monkeypatch, course, tmp_path):
    elsewhere = tmp_path / "another-project"
    elsewhere.mkdir()
    found = folder_findings(monkeypatch, course, [(elsewhere, 2000),
                                                  (course / "deleted-since", 3000)])
    assert found is None


def test_ci_does_not_ask_what_vscode_opened(monkeypatch, course):
    (course / "week1").mkdir()
    assert folder_findings(monkeypatch, course, [(course / "week1", 2000)], ci=True) is None


def test_nothing_is_said_without_a_course_folder(tmp_path):
    assert checks.vscode_folder_check(Context(system=platform.system(), cwd=tmp_path)) is None
