# im-course-tools

The `im` command for the [Instructing Machines](https://munch-group.org/instructing-machines)
course: a small, pure-Python CLI that students run from their course folder.

```bash
im doctor                # why is my setup not working?
im get iteration         # download a chapter notebook
im get alignmentproject  # download a whole project
im get                   # everything on offer
im update                # refresh the course folder from the website
im retire-pixi           # clear away last year's pixi course folder (run with uvx)
```

From 0.2 the course environment is built by [uv](https://docs.astral.sh/uv/)
rather than pixi: the course folder is a uv project, `uv sync` builds a `.venv`
inside it, and `im` is one of that project's dependencies. 0.2 is published to
PyPI only (see "Release").

## Why it is a package

The course folder students download holds their own work and nothing else. These
commands used to be Python files copied into that folder, which put code students
had no reason to read next to the notebooks they did, and left no way to fix a
bug for a hundred people already holding a copy. Here they travel with the
environment instead: a fix reaches everyone through a release.

"Is my environment working?" is answered in three layers, because a check that
arrives inside the environment cannot say whether installing that environment
worked:

1. `im doctor` from the course `.venv`, in VS Code's terminal. It is already
   installed and needs no network to start.
2. `uvx --system-certs --managed-python --from im-course-tools@latest im
   doctor`, when the environment is broken or missing. The flags are spelled
   out because uvx does not read the course folder's `[tool.uv]` settings, and
   `@latest` stops uvx serving a stale cached `im`.
3. `diagnose.sh` / `diagnose.ps1` in the course folder. The zip arrives before
   uv does, so these are the one diagnostic certain to exist; they need no
   Python and write one report file to show a TA.

There is no `im check`: it would be a fourth layer that answers nothing the
first one does not.

## What the commands guarantee

Nothing ever overwrites a student's work.

- A notebook that already exists is left exactly as it is, and the fresh copy
  lands beside it as `iteration-2.ipynb`.
- A project that already exists stops the command. A project is a folder worked
  in for a week, and unpacking over it would put the empty starting file back on
  top of real code.
- A project zip is checked before it is unpacked: every entry must live inside
  the project's own folder, so an archive naming `../../somewhere` writes
  nothing.
- `im update` replaces only the files in the course folder that belong to the
  course rather than to the student, and only the ones that actually differ
  from what the website is publishing, keeping a `.backup` of each one it does
  replace. `.vscode/settings.json` is merged rather than replaced, so the
  student's own settings and comments survive, and a dated backup is kept.
- `im update` adds a file to `data/` only when nothing of that name is there,
  and only under a plain path inside `data/`; a data file the student already
  has is never compared, replaced or backed up.

Files land in the course folder, found by walking up from wherever the student
happens to be, so `im get` works two subfolders deep.

## Keeping the course folder current

The folder a student downloads in week one is not only their work. It is also
the `pyproject.toml` and `uv.lock` the environment is built from, VS Code's
settings and the extensions it is asked to install, and the scripts a TA reaches
for when something breaks — none of which they have any reason to maintain, and
every one of which is somewhere a fix eventually has to reach. Until `im update`
covered them, the only way to deliver one was to ask a hundred people to
download the folder again and move their work across by hand.

So `im update` fetches the course folder the website publishes at
`uv/instructing-machines.zip` — the same zip a student starting today would
download — and brings these up to date:

| file | what it is |
| --- | --- |
| `pyproject.toml` | the environment: what the course needs, and uv's settings |
| `uv.lock` | the exact versions everyone else has |
| `.gitignore` | what git is to leave out |
| `.vscode/settings.json` | VS Code's settings for the folder (merged, see below) |
| `.vscode/extensions.json` | the extensions the course asks for |
| `.im-conflicts.json` | the extensions that break the course setup |
| `.pin_shell_path.sh`, `.pin_shell_path.py` | put uv on PATH (run by nothing today) |
| `diagnose.sh`, `diagnose.ps1` | the no-Python diagnostic report |
| `widget-check.ipynb` | the day-one test of the whole setup |

Nothing else in that download is replaced: the week-one notebooks and the data
folder arrive in it too, and both are places a student works. The data folder
gets one thing more. A file in the published `data/` that is missing from the
student's is added, so a data file the course publishes in week five reaches
the students who downloaded the folder in week one. A data file that is already
there is left exactly as it is, edited or not. The flip side is that a data
file a student deleted comes back on the next `im update`.

Out of date means *different from what is published*, compared by content
rather than by any timestamp, and a file that already matches is left alone
entirely. Line endings an editor on Windows rewrote do not count, and neither
do a notebook's outputs and metadata: `widget-check.ipynb` is compared on its
cells alone, since running it once would otherwise make it out of date for
ever. What is replaced is kept as `<name>.backup` first.

`.vscode/settings.json` is merged instead. Every key the course publishes is
put into the student's file — added at the end with its comment if it is
missing, its value replaced in place if it differs — and every other key, and
every comment, is left exactly where it was. The file is edited as text (VS Code
settings are JSON with comments), with a dated `settings.json.<date>-<time>.backup`
beside it. The limits: only top-level keys are merged, so a published value
replaces the student's whole value for that key (an object such as
`files.exclude` included); and a file that cannot be read as settings at all is
replaced with the published one, the student's kept in the dated backup.
`im doctor --fix` uses the same editing to put back the one entry that makes
`.venv` the folder's interpreter, `python-envs.pythonProjects`.

`im update` also removes any VS Code extension `.im-conflicts.json` names, from
every VS Code profile that has it, and takes `"python.useEnvironmentsExtension":
false` out of the student's user settings (every profile's), which the pixi
course's extension could write and which switches off the extension that finds
`.venv`.

`uv sync --inexact` runs afterwards either way, including when nothing needed
changing: `im update` is where a student is sent when the environment is
broken. `--inexact`, because a package the student installed from one of VS
Code's prompts would otherwise be removed again. uv is looked for where its
installer puts it first and then on PATH, and its version is checked against
what the course folder requires.

On Windows a running `im.exe` cannot be replaced, and `im update` is one. So it
is renamed aside to `im.exe.old-<pid>` before the sync (and put back if uv did
not write a new one; old copies are deleted on a later run), a sync that still
fails with "Access is denied" (os error 5) is retried once, and if that fails
too the student is told to close their notebooks, whose kernels hold the
environment's files open.

There is no setup step after the sync any more. Under pixi the kernel and the
paths telling VS Code where pixi was were `pixi run` tasks that a refresh undid;
under uv, VS Code finds `.venv` itself and the kernel is VS Code's own.

## Last year's pixi folder: `im retire-pixi`

A student who took the pixi version of the course has traces of it that get in
the way of the uv one: the `munch-group.im-pixi-vscode` extension and the user
setting it wrote, which switch off the extension that finds `.venv`, and a
`pixi global` copy of `im` 0.1 that wins in any unactivated terminal. Run once,
from uvx, since it needs no course environment:

```bash
uvx --from im-course-tools@latest im retire-pixi            # finds old folders itself
uvx --from im-course-tools@latest im retire-pixi FOLDER...  # or names them
```

With no argument it looks at `~/instructing-machines-old-*` and
`~/instructing-machines` (and the same under `C:\` on Windows), and takes only
folders it recognises as pixi-era course folders: a `pixi.toml` whose workspace
is `instructing-machines`, or a `.pixi` beside the course's own files. A named
folder that is not one is refused, and nothing is changed. It lists what it will
do and asks (`--yes` skips the question). Then:

- in each old folder it removes `.pixi/`, `pixi.toml`, `pixi.lock`,
  `.pin_pixi_path.py`, their `.backup` copies and the top-level `__pycache__`.
  Notebooks, data, `week*/` and project folders are never touched. On Windows
  `.pixi` is renamed aside before it is deleted, and a locked file is named
  with the advice to close VS Code;
- it uninstalls `munch-group.im-pixi-vscode` from every VS Code profile that has
  it, and removes `"python.useEnvironmentsExtension": false` from every user
  settings file (as text, with a dated backup). `python.defaultInterpreterPath`
  and `python-envs.defaultEnvManager` are reported but left alone;
- it runs `pixi global uninstall im-course-tools` if that global environment
  exists (`$PIXI_HOME/envs/im-course-tools`, `~/.pixi` by default). Nothing else
  in `~/.pixi` is touched; other courses use pixi;
- with `--shell` only, it removes the PATH blocks `pixi run check` added to the
  shell startup files under the line `# Added for the Instructing Machines
  course by \`pixi run check\`.`. They are harmless and left alone otherwise.

It does not convert an old folder: the setup chapter always gives a fresh uv
folder, and the student copies their work across. Every step looks before it
acts, so running it again after a partial failure finishes the job, and running
it with nothing left to do says so.

## When something is wrong

`pixi run check` answers one question: are the packages there. `im doctor`
answers the question a student actually has, which is why they are not, and it is
the one command that runs anywhere rather than only in the course folder —
because being in the wrong folder is one of the things it is there to notice.

It reads the machine and changes nothing on it, so it is always safe to tell a
hundred people to run it. The one thing it downloads goes into a temporary
cache that is thrown away again. It looks at, in this order:

- **This machine** — which OS and Python, and on a Mac whether the terminal is
  the Intel one being emulated, which quietly gets the wrong build of everything.
- **The course folder** — whether there is one, and where it probably is if not,
  including the case where it is the folder immediately inside this one, which
  is what Windows' "Extract all" leaves behind when its offered destination is
  accepted: the zip is unpacked into a new folder named after itself and already
  holds one of that name, so everything lands a level deeper than it looks and
  every command is then run in the empty half of the pair; whether it is inside
  OneDrive or iCloud, which will fight pixi over tens of thousands of small
  files; letters in the path that the tools underneath pixi mishandle; the Windows 260-character path limit; a network or removable drive;
  whether anything can be written there at all; and whether there is room.
- **pixi** — installed, and whether *this terminal* can see it, which is a
  different question and a much shorter fix.
- **Your terminal** — which shell is actually running it, asked of the process
  rather than read off `$SHELL`, because those two disagree often enough to
  matter. pixi's installer writes its PATH line into the startup file of the
  shell it was run from, and a student working in the other one can open new
  terminals all afternoon without ever seeing pixi, so "open a new terminal" is
  advice that has to be checked before it is given. Then whether that shell's
  own startup file is what puts pixi on PATH or whether it merely happens to be
  there this once, and on Windows whether PowerShell is allowed to run a script
  at all — it ships refusing to, and says so in a sentence that mentions neither
  pixi nor the course, while `pixi shell` and VS Code's own terminal activation
  are both scripts. That last one is asked of this window and of the next one
  separately: a window started with `-ExecutionPolicy Bypass` runs everything
  until it is closed, so reading only what is in force here would call a
  machine fixed on the strength of a setting that dies with the terminal.
- **The environment** — built or not, its lock file current, whether it was
  built for the folder it is now sitting in, because a pixi environment holds
  that folder's path in hundreds of places and a moved or renamed course folder
  breaks every one of them — read from pixi's own stamp, and failing that from
  the kernel every notebook starts and the scripts pixi wrote, so that an
  environment carrying no stamp is not quietly given the benefit of the doubt;
  every course package importable *in that environment* rather than in whichever
  Python is running `im`; whether the `im` being run is the one inside it; and
  whether it is the environment this terminal is in at all, since one that is
  installed but not activated leaves `python` and `pytest` meaning whichever
  ones the machine came with — as does an Anaconda `base` that activates itself
  in every new terminal.
- **Security software** — on Windows by asking Windows' own Security Center,
  on macOS by looking where the dozen products a university laptop carries
  install themselves. Installed is not the same as at fault: nearly every
  laptop in the room carries something and nearly none of it is why an install
  failed, so what is there stays a line in the scan until the internet checks
  turn up evidence — a certificate pixi refuses, a download of pixi's own that
  never arrives — and only then does it become something to go and do.
- **Internet access** — a TLS connection to every host pixi downloads from, and
  then the part that matters: who signed each certificate. Antivirus that
  inspects encrypted traffic substitutes its own, which pixi refuses and a
  browser accepts, and that gap is the single most common reason an install
  fails on a laptop that browses the web perfectly well. Then the same question
  in pixi's own words: pixi is made to fetch one small file itself. Those
  connections above are opened by Python, which trusts a different list on every
  operating system — a conda environment that has been moved loses its list
  entirely and then makes every host on the internet look tampered with — and
  pixi getting through is what tells that apart from a machine where something
  really is in the way. Also proxy and certificate variables set in the
  terminal, and a clock wrong enough to make valid certificates look expired.
- **VS Code** — installed, with the Python and Jupyter extensions; and
  whether it has been opening the course folder itself or a folder inside it,
  read from what VS Code remembers about the folders it has opened. A folder
  inside the course folder is the quiet version of being in the wrong folder:
  the course settings are read only from the folder VS Code has open, and the
  .pixi environment is looked for only below it, so the notebooks lose their
  kernel while every command in the terminal still works.

It answers one step of a staircase at a time. A student who is not in their
course folder is told to `cd` there and run it again, and nothing else is
looked at — every check after that one has nothing to look at anyway. A
student who is in the folder but has not activated the environment is told to
do that, and if anything else is wrong they are told to come back afterwards
rather than handed a list they cannot act on from where they stand. Only from
inside the folder, inside the environment, does the full list appear. The
exception is pixi itself and the terminal: if either of those is what is
wrong, `pixi shell` is not a step anybody can climb, so those are said
straight out.

What reaches the screen is then only what can be acted on: for each thing that
is wrong, the one line naming it and the commands to paste, failures before
warnings, with a blank line around each. Nothing else — not the reasoning, not
what it was read off, not the forty things that were fine. A student running
`im doctor` is stuck, and every line they have to read past is a line hiding
the command underneath it, which is how a paragraph explaining a fix ends up
preventing one.

The explanations are not gone, they are moved. `--verbose` prints the whole
scan with the reasoning in full, and so does the file `--report` writes, where
the reader is an instructor with the time to spend and brevity is the wrong
goal. Every finding carries both, and one that was never given the short form
falls back to the long one rather than saying nothing.

```bash
im doctor                # the whole thing
im doctor -v             # also show what was looked at and was fine
im doctor --offline      # skip the network checks
im doctor --report       # also write im-doctor-report.txt to send to an instructor
im doctor --no-upgrade   # do not upgrade `im` itself first
im doctor --fix          # put back the folder's .venv interpreter entry
im doctor --ci           # on a CI runner: skip the VS Code checks, never upgrade
```

(The descriptions of the individual checks above still describe the pixi
version in places; the uv checks are being rewritten for 0.2.)

`--no-upgrade` is on `im get` and `im update` too.

Warnings do not set the exit code; only failures do.

## Keeping itself current

A fix only reaches a hundred students if it arrives, and no student thinks of
upgrading a tool that has never asked them to. So `im` asks on their behalf, at
most once a day, with the answer cached in the home folder rather than the
course folder, which gets moved and copied and started over. One command a day
waits on that answer and the rest of the day's commands read it off disk. A
command told not to upgrade — `--no-upgrade`, or `im doctor --offline` — asks
on a background thread instead and prints one line at the end, after its own
output rather than in front of it.

Which index it asks depends on how this copy was installed, read off the machine
rather than guessed — a `.venv` uv made inside the course folder, uv's cache, the
conda record in the prefix, the shape of the path around it, or the absence of
all of them. That same answer decides what is offered. For the course `.venv`
the "index" is the course's own published `uv.lock`: the folder is pinned by its
lock, so a release on PyPI that the course has not moved its lock to yet is not
an upgrade at all, and nothing is said about it.

| how it was installed | what upgrades it |
| --- | --- |
| the course folder's `.venv` (uv) | the course's published `uv/uv.lock` and `uv/pyproject.toml`, then `uv sync --inexact` (offered to a student as `im update`) |
| run by `uvx` | nothing — the next `uvx ... @latest` is already the newest |
| some other environment uv made | `uv pip install --upgrade --python <that interpreter> im-course-tools` |
| conda package in a pixi-era course environment | `pixi update im-course-tools` in the course folder |
| `pixi global install` | `pixi global update im-course-tools` |
| some other conda environment | `conda update -c <its own channel> -c conda-forge im-course-tools` |
| pip | `<that interpreter> -m pip install --upgrade im-course-tools` |
| pipx | `pipx upgrade im-course-tools` |
| a checkout | nothing — the code being run is not the code installed |

Every command upgrades `im` before doing anything else — `im get` as much as
`im doctor` and `im update` — so that whatever was typed is answered by the
code as it is today. A stale `im` is one of the faults these commands exist to
repair, and it is the one fault that would otherwise be diagnosed by the very
code that has the bug.

Nobody is asked. The question is one a student cannot answer — they do not know
what is in the newer one, and they are running the command because something is
already wrong — and a fix that a hundred people decline is a fix that did not
happen. So it upgrades, and then **runs what was actually typed**, as a process
of its own:

```
There is a newer im: 0.1.12 -> 0.1.13
This one is the conda package in your course environment.

Upgrading im from 0.1.12. This may take a minute.
...
Running `im doctor --report` again on the new one.
```

### The other half

A newer `im` is rarely on its own. The manifest, the lock file and the scripts
that put VS Code and the kernel right are published from the same build, so a
student running any command in the days after a release usually has a stale
course folder as well, and upgrading the package alone hands them half of a
fix. So the upgrade is followed by the offer of the other half — `im update`,
run by the `im` that was just installed — before the typed command is run
again:

```
Upgrading im from 0.1.12. This may take a minute.
...

Your course folder may be out of date too, and bringing it
up to date takes a few minutes.
Do that now? [Y/n]: n

Left alone. Run `im update` when you have a few minutes.

Running `im get iteration` again on the new one.
```

This half *is* asked about, and the upgrade is not, because the two cost
different things. Replacing one package takes seconds, and a student has no way
to have an opinion about it. `pixi install` takes minutes, and somebody who
typed `im get iteration` between two classes is the only one who knows whether
they have those minutes. Saying no costs them nothing: the command they say no
to is named in the same breath, for later. A terminal with nobody at it — a
script, a pipe — answers no, rather than hanging or spending those minutes
unasked.

`im update` is the one command that does not ask, because it is the question,
already answered by whoever typed it: it upgrades `im` and then runs itself
again on the new one. Outside a course folder there is nothing to offer, and it
says so in a line rather than silently:

```
Not in a course folder, so only `im` itself was updated.
```

A refresh that fails does not take the typed command down with it. It was this
command's idea rather than the student's, and it has already said for itself
what went wrong.

A second process is what makes that possible at all: `im` cannot swap itself
out from under itself, because the modules it is running are already loaded and
on Windows the files are held open besides. The child gets the version just
installed, and this one exits with whatever the child says — so a student types
one command and gets one command's worth of output, and never has to know the
tool stopped to fix itself in the middle.

Which copy the child is is decided rather than guessed. Inside a uv course
environment it is `uv run --quiet --no-sync --project <folder> im …`, run from
where the student typed the command; inside a pixi-era one, `pixi --quiet run im
…` in the folder; anywhere else it is the console script
sitting beside the interpreter that was just upgraded, and failing that the
same interpreter asked by name with `-m im_course_tools`. Never plain `im`,
which on a machine carrying two of them picks the wrong one as often as not.
The child is also told not to check for updates, so nothing can send it round
the loop twice.

An upgrade that finishes cleanly is checked to have actually changed the
version, read fresh off disk, before any of that happens: one that runs,
succeeds and changes nothing would otherwise send a student round the same loop
indefinitely. `--no-upgrade` on any of the commands skips the whole thing.

Set `IM_NO_UPDATE_CHECK=1` to switch the whole thing off.

### Running it outside the course environment

`im doctor` is most useful on a machine where the course environment is exactly
what is broken, so it can run without one, from uvx:

```bash
uvx --system-certs --managed-python --from im-course-tools@latest im doctor
```

A uvx copy notices that it is one, never tries to upgrade itself, and records
which `im` answered in the report. There is no global install any more: a
second `im` on the machine, outside the course lock, is one of the things that
used to go wrong (`im retire-pixi` removes the old `pixi global` one).

## Development

```bash
pixi run install-dev     # install the working tree into the pixi environment
                         # (a plain install, not editable: rerun it after
                         # every source edit or the tests run the old copy)
pixi run test            # the test suite
```

The tests run against a fake course website on disk, reached through a `file://`
URL, so they never touch the real site, and a suite-wide fixture sets
`IM_NO_UPDATE_CHECK` so no test asks a package index anything. `IM_COURSE_URL`
and `IM_COURSE_FOLDER` are the two overrides they use, and they work by hand
too:

```bash
IM_COURSE_URL=file:///path/to/_book im get iteration
```

## Release

```bash
pixi run release         # bump, tag, and push; CI builds the packages
```

0.2.x is published to PyPI only. `conda-release.yml` skips every tag that does
not start with `v0.1.`, because a pixi-era `im` asks the conda channel for a
newer version on every command and upgrades without asking; its folder caps
the package below 0.2, so a 0.2 on the channel would make that upgrade fail and
stop every command a pixi student types. The guard stays until the last pixi
folder is retired. A PyPI release cannot be withdrawn and reused, so a broken
0.2.x is fixed forward with the next patch.

## License

MIT
