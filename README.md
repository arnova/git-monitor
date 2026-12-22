# GitMonitor

A small tray app for Windows and Linux that shows the sync status of all git repositories under one
folder, so you can see at a glance which repos are ahead of or behind their upstream, have local
changes, or have errors, and fetch, pull or switch branches in one go.

![GitMonitor main window](docs/screenshot.png)

## Requirements

- Python 3.10 or newer
- git on the `PATH`
- Python packages PySide6 (or PySide2, PyQt6 or PyQt5: the first one found in that order is used) and PyYAML

**Windows:**

```
pip install pyside6 pyyaml
```

**Linux:** most current distributions (Debian, Ubuntu, Fedora, ...) don't allow `pip install` into the
system Python ("externally-managed-environment"). Either install the distribution's packages
(package names differ per distribution):

- Debian 13 or newer, Ubuntu 25.04 or newer:

  ```
  sudo apt install python3-pyside6.qtwidgets python3-yaml
  ```

- Older releases without a PySide6 package, such as Debian 12, Ubuntu 24.04 and Linux Mint 22: use
  PySide2 (Qt 5) instead; the app picks it up when PySide6 is missing:

  ```
  sudo apt install python3-pyside2.qtwidgets python3-yaml
  ```

- PySide is preferred, but PyQt6 or PyQt5 also works when PySide isn't available (PyQt is GPL licensed,
  PySide LGPL):

  ```
  sudo apt install python3-pyqt6 python3-yaml
  sudo apt install python3-pyqt5 python3-yaml
  ```

Or use a virtual environment:

```
python3 -m venv ~/.venvs/git-monitor
~/.venvs/git-monitor/bin/pip install pyside6 pyyaml
```

## Running

`git-monitor.py` is the program; it needs the `lib` folder next to it (its modules).

**Windows:**

```
pythonw git-monitor.py
```

`pythonw` starts it without a console window.

**Linux:**

```
python3 git-monitor.py &
```

or with a virtual environment: `~/.venvs/git-monitor/bin/python git-monitor.py &`.

On first start GitMonitor asks for the folder that contains your repositories. It then searches
that folder (3 levels deep by default) for git repos. Add `--hidden` to start it without opening
the window (only the tray icon), and `--taskbar` to give the window a taskbar button while it's
open (see [Tray icon](#tray-icon)).

**Windows:** GitMonitor restarts itself as `%LOCALAPPDATA%\GitMonitor\GitMonitor.exe` (when running
from a virtual environment: `GitMonitor.exe` in its `Scripts` folder). That is a copy of Python's
`pythonw.exe` with GitMonitor's name and icon, next to copies of the Python DLLs it needs (about 7 MB),
so that Windows shows *GitMonitor* instead of *Python* in Task Manager, the startup apps and the
taskbar's tray icon settings. It is updated by itself when Python or GitMonitor's version changes.
Add `--no-relaunch` to skip this, eg. to see console output; it is also skipped under a debugger.

### Starting at login

**Windows:** tick **Start with Windows** in the tray icon's right-click menu. That adds GitMonitor to
your user's autostart list (registry: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, no admin
rights needed); unticking removes it. At login it starts with `--hidden`, so it goes straight to the
tray without a console window. It is started through `GitMonitor.exe` (see above), so that the
startup apps list it as *GitMonitor*.

**Linux:** the menu item is called **Start at login**. It writes (or removes)
`~/.config/autostart/git-monitor.desktop`, the freedesktop autostart entry that GNOME, KDE, XFCE,
Cinnamon and most other desktops honor. That also starts GitMonitor with `--hidden`.

When GitMonitor runs with `--taskbar` at the moment autostart is ticked or GitMonitor starts,
autostart gets `--taskbar` as well; starting it without `--taskbar` removes it again.

In both cases autostart uses the Python interpreter GitMonitor is running with at the moment you
tick the option, so start it once with the interpreter (or virtual environment) you want.

### Tray icon on Linux

KDE, XFCE, Cinnamon, MATE and Ubuntu's own desktop show tray icons out of the box. Stock GNOME (for
example on Fedora or Debian) needs an extension for that, such as *AppIndicator and KStatusNotifierItem
Support*. Without a tray GitMonitor still works, but closing the window quits it.

### From VS Code or PyCharm

You can also run (and debug) GitMonitor from an IDE:

- **VS Code** (with the Python extension): open the `git-monitor` folder, pick the Python interpreter
  that has PySide6 and PyYAML installed (*Python: Select Interpreter* in the command palette), open
  `git-monitor.py` and press **Ctrl+F5** to run it, or **F5** to debug it. To pass `--hidden`, add
  `"args": ["--hidden"]` to the configuration in `.vscode/launch.json`.
- **PyCharm**: open the `git-monitor` folder, set the project interpreter (*Settings → Project →
  Python Interpreter*) to one with PySide6 and PyYAML, then right-click `git-monitor.py` and choose
  **Run** or **Debug**. Extra arguments such as `--hidden` go in *Run → Edit Configurations → Script
  parameters*.

GitMonitor then runs as a child of the IDE: stopping the run in the IDE (or closing the IDE) quits it,
including its tray icon. If you tick **Start with Windows** / **Start at login** while it runs from
the IDE, autostart uses the IDE's selected interpreter.

## The window

| Column | Meaning |
|--------|---------|
| ✓      | Ticked repos are the ones "Fetch selected", "Pull selected" and the tray icon act on |
| Repo   | Path relative to the root folder |
| Branch | Checked-out branch |
| Ahead / Behind | Commits ahead of / behind the upstream branch (`-` = no upstream) |
| Dirty  | Number of tracked files with uncommitted changes, empty when there are none (untracked files are ignored) |
| Status | While an action runs: what GitMonitor is doing to that repo (`refreshing...`, `fetching...`, `pulling...`, `pushing...`, `resetting...`, `discarding...`, `switching...`, then `done`). Otherwise the git operation left in progress in the repo, if any (`merge`, `rebase 2/5`, `cherry-pick`, `revert`, `bisect` or `am`, with `(conflicts)` when files are unmerged), followed by the first line of the last git error for that repo (e.g. `merge (conflicts): fatal: ...`); hover the row for the full error message |

Row colors:

When more than one applies, the most serious color wins:

- **Red**: a git error, or the branch has diverged (both ahead and behind)
- **Orange**: ahead and/or behind; Sync brings it in line
- **Yellow**: only uncommitted changes to tracked files
- **Green**: in sync with upstream and clean
- **No color**: no upstream branch, or the status is still being read

### Sorting

Click a column header to sort on it: once for ascending, twice for descending, a third time for
the default order (repos needing attention first, then by name). The sort order is remembered.
Clicking the ✓ header ticks or unticks all repos.

### Selecting and the right-click menu

Select several rows with Ctrl+click or Shift+click, then right-click for:

- **Sync**: Pull (below), then push if ahead. A branch with commits of its own that diverged from
  the remote is never merged or rebased: the pull fails, nothing is pushed, and the error is shown.
- **Pull (ff-only)**: fetch, then fast-forward the branch if it is behind. Uncommitted changes are
  fine as long as they don't conflict.
- **Push**: `git push` for selected repos that are ahead
- **Fetch** on all selected rows
- **Switch branch**: lists the branches (local and remote) that all selected repos have. A
  remote-only branch gets a local tracking branch.
- **Open in diff tool**: show the uncommitted changes (staged and unstaged, against the last
  commit), one window per repo; repos without changes are skipped. By default this opens the
  built-in diff viewer: the changed files on the left (untracked files are not shown), the selected
  file side by side (last commit | working tree) with line numbers, in Meld's colors: blue for
  changed lines (darker blue for the characters that differ), green for added or removed lines.
  A strip to the right of the panes gives an overview of all changes in the file, with the visible
  part as a rectangle; click or drag in it to scroll there.
  Above the panes: which change is selected (`Change 2 of 3`) and the lines added and removed in
  the file (`+12 −4 lines`; a replaced line counts as one of each).
  **Previous change** / **Next change** (Alt+Up / Alt+Down) jump between changes, **Show whitespace**
  (Ctrl+W) shows spaces as dots and tabs as arrows (on by default; `diff_show_whitespace: false` in
  the settings turns it off at the start), **Refresh** (F5) reads them again. The built-in viewer is read-only. With `diff_viewer: external` in the settings,
  it opens a folder compare in an external diff tool instead: git's `diff.tool` setting when set,
  otherwise WinMerge or Meld when installed. Files you change and save there on the working-tree
  side are copied back into the repo when you close the tool. When git lists changes whose content
  is the same as the last commit (e.g. only CRLF line endings), it says so instead of opening an
  empty compare. Double-clicking a repo (outside the ✓ column) first fetches it; when it is behind,
  it asks whether to pull the incoming commits in first (Pull / Don't pull / Cancel), then does the same for
  that repo.
- **Reset to upstream**: fetch, then `git reset --hard` to the upstream branch, discarding local
  commits and uncommitted changes to tracked files (untracked files are kept). Always asks first,
  listing what each repo would lose; if the fetch fails, nothing is reset.
- **Commit...**: commit all changes to tracked files (`git commit -a`; untracked files are not
  added) with the message you type, in each selected repo with uncommitted changes (one message for
  all of them). The dialog lists the files that will be committed. **Push after commit** (on by
  default, the last choice is remembered) pushes each repo whose commit worked. Ctrl+Enter commits.
- **Discard uncommitted changes**: throw away staged and unstaged changes to tracked files. Newly
  added files are unstaged but kept, untracked files are kept, and a merge in progress is ended.
  Always asks first; this can't be undone.

Items that have nothing to do for the selected rows (going by the last status read) are greyed out:
Push when no repo is ahead, Open in diff tool, Commit and Discard when no repo has uncommitted
changes, Reset when no repo has an upstream branch. Sync, Pull and Fetch fetch first, so they are
always available.

Ticking a checkbox on a row that is part of a multi-row selection ticks or unticks all selected rows.

### Buttons

- **Refresh**: re-read the local status of all repos (no network access)
- **Sync selected**: Sync (see above) for the ticked repos
- **Pull selected (ff-only)**: Pull (see above) for the ticked repos
- **Push selected**: `git push` for ticked repos that are ahead

These three first ask whether to fetch the ticked repos (**Fetch first** / **Don't fetch** /
Cancel). **Don't fetch** is the default: it uses the state of the last fetch, so Pull and Sync only
bring in commits that were already fetched (by Fetch or the background fetch). **Fetch first** also
makes Push fetch before it pushes, so the counts are current; a push onto newer remote commits is
rejected by git and its error shown. The tray icon's Sync selected asks the same (it opens the window).
- **Fetch selected**: `git fetch` for the ticked repos
- **Rescan folders**: search the root folder again for added or removed repos. A repo whose folder
  was deleted also drops out of the list by itself at startup and on every refresh.

### Force pushes from another computer

When a branch was force-pushed on the remote (history rewritten), your local branch is both ahead
and behind, so it can't be fast-forwarded. Pull and Sync check whether every local commit was on the
remote before the force push: then nothing local can be lost, and the branch is moved to the new
remote history (`git reset --keep`, which refuses when uncommitted changes would be overwritten).
Sync does not push the old commits back. If you have commits of your own that were never pushed,
GitMonitor leaves the branch alone and shows the error; merging or rebasing is up to you.

## Background checks

At startup GitMonitor fetches the ticked repos and reads the local status of the others. While it
runs (also when it's minimized to the tray), it:

- re-reads the local status of all repos every 5 minutes (no network access), and
- fetches the ticked repos every 30 minutes.

Both intervals can be changed in the settings file (`refresh_minutes`, `fetch_minutes`; 0 turns a
check off; with `fetch_minutes: 0` startup doesn't fetch either). Background checks never pull, push
or switch branches.

When a background check finds new incoming or outgoing commits in a ticked repo (also when it was
already behind or ahead), or a repo that newly fails, you get a desktop notification (a Windows
notification, or a desktop notification on Linux): one for all of them, a line per repo (by name).
When they don't all fit (Windows allows 255 characters), it lists the first ones and "...and N
more". At startup you get one for the ticked repos that are behind or ahead. On Linux without a
system tray, `notify-send` is used for this (package `libnotify-bin` or `libnotify`). Turn notifications off with
`notify: false` in the settings file. Uncommitted changes don't trigger a notification.

On Windows, GitMonitor registers its name and icon for notifications at every start (registry:
`HKCU\Software\Classes\AppUserModelId\GitMonitor.GitMonitor`, icon:
`%LOCALAPPDATA%\GitMonitor\GitMonitor.png`, no admin rights needed); without that, Windows shows
"GitMonitor.GitMonitor" as the sender.

## Tray icon

The tray icon (and the window icon) uses the row colors for the ticked repos:

- **Square with "git" and a number**: that many ticked repos need attention. The color is the most
  serious one among them: **red** (git error or diverged), **orange** (ahead or behind) or
  **yellow** (only uncommitted changes). Shown as soon as a repo with a problem is read, while the
  status of other repos is still being read
- **Green circle with "git"**: all ticked repos are in sync and clean
- **Grey circle with "git"**: status still being read and no problem found yet, or no repos ticked

Hover the icon for a summary per color; click it to show the window. Its right-click menu has Show window, Sync selected, Fetch selected,
Start with Windows (Linux: Start at login) and Quit. On Linux, see
[Tray icon on Linux](#tray-icon-on-linux) if the icon doesn't appear.

GitMonitor has no taskbar button: the window is opened from the tray icon. Minimizing the window
hides it to the tray; closing it asks whether to minimize to the tray or quit. (Without a system
tray the window keeps its taskbar button, and closing it quits.)

Start it with `--taskbar` to give the window a taskbar button while it's open, as well as the tray
icon. Minimizing then keeps it on the taskbar; only closing it (Minimize to tray) hides it.

## Errors

When git reports an error (for example an unreachable remote, a pull that can't fast-forward, or a
branch switch blocked by local changes), GitMonitor shows it in a popup, or in a tray notification
while the window is hidden. The repo's row turns red and its Status column shows the message until
the next fetch, pull, push or branch switch on that repo (Refresh keeps it).

git never prompts: not for passwords, not through Git Credential Manager's login window, and not for
SSH passwords or unknown host keys. A remote that needs a login you haven't stored fails with an
error instead of hanging. Log in once with git itself (or load your SSH key in an agent) to fix that.
GitMonitor also hides SSH server banners, so they don't end up in error messages. If you have set
your own SSH command (`GIT_SSH_COMMAND`, `GIT_SSH` or `core.sshCommand`), it is left alone.

## Settings

Settings are stored in `%APPDATA%\git-monitor.yaml` on Windows and in `~/.config/git-monitor.yaml`
on Linux (or `$XDG_CONFIG_HOME/git-monitor.yaml` when that is set):

```yaml
root: D:\GIT        # folder containing your repos (~ allowed, e.g. ~/git)
depth: 3            # folder levels below root to search
refresh_minutes: 5  # local status check interval (0 = off)
fetch_minutes: 30   # background fetch interval for ticked repos (0 = off, also at startup)
notify: true        # desktop notification for new commits or errors found by background checks
diff_viewer: internal  # internal (built-in viewer) or external (diff.tool, WinMerge or Meld)
diff_show_whitespace: true  # built-in viewer shows spaces as dots and tabs as arrows
commit_push: true   # Push after commit ticked in the Commit dialog (the last choice is kept)
sort:               # remembered sort order (absent = default order)
  column: behind
  descending: true
scanned_root: ...   # kept by the app
repos: [...]        # cached repo list; refreshed by "Rescan folders"
selected: [...]     # ticked repos
```

You can edit `root`, `depth`, the intervals, `notify`, `diff_viewer` and `diff_show_whitespace` by hand, but only while GitMonitor is closed, because it rewrites
the file (comments are not kept).

## License

GitMonitor is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
License as published by the Free Software Foundation, either version 2 of the License, or (at your option) any later
version. See [LICENSE](LICENSE).
