# Changelog

## 0.2.0 (unreleased)

The course environment moves from pixi to uv. Published to PyPI only; the conda
workflow skips 0.2 tags so that pixi-era folders are not sent round a failing
upgrade.

### Added

- `im retire-pixi [FOLDER...] [--yes] [--shell]`: clears away what the pixi
  course left behind — `.pixi/`, `pixi.toml`, `pixi.lock`, `.pin_pixi_path.py`
  and their backups in old course folders (never notebooks, data, week or
  project folders), the `munch-group.im-pixi-vscode` extension in every VS Code
  profile, the `python.useEnvironmentsExtension: false` user setting, the
  course's `pixi global` im, and with `--shell` the course's pixi PATH lines.
  Run it with `uvx --from im-course-tools@latest im retire-pixi`.
- `im doctor --ci` (skip the VS Code checks, never upgrade) and `im doctor
  --fix` (restore the folder's `python-envs.pythonProjects` entry).
- Two new install kinds: the course folder's uv `.venv`, which upgrades by
  fetching the course's published `uv.lock` and running `uv sync --inexact`,
  and a throwaway uvx copy, which never upgrades itself. Any other uv
  environment upgrades with `uv pip`.

### Changed

- The course folder is the nearest folder whose `pyproject.toml` names
  `instructing-machines`.
- The course folder zip, its `pyproject.toml`/`uv.lock` and the projects are
  read from the `uv/` part of the site (`uv/instructing-machines.zip`,
  `uv/projects/`). Chapter notebooks stay where they were.
- `im update` manages `pyproject.toml`, `uv.lock`, `.gitignore`, `.vscode/*`,
  `.im-conflicts.json`, `.pin_shell_path.*`, `diagnose.*` and
  `widget-check.ipynb` (compared without outputs or metadata), and ends with
  `uv sync --inexact`. On Windows the running `im.exe` is renamed aside first,
  and an "Access is denied" sync is retried once.
- `.vscode/settings.json` is merged rather than replaced: the student's own
  keys and comments are kept, with a dated backup.
- Conflicting VS Code extensions are removed from every profile, not only the
  default one.

### Removed

- Everything that ran pixi: `pixi install`, the `pixi run check` handback, the
  `.check_env.py`/`.check_vscode.py`/`.pin_pixi_path.py` management and the
  pinned-path handling of settings.json.
- The stray `get/latest.json` and `update/latest.json` caches.
