# GitMonitor

A small Windows tray app that shows the sync status of all git repositories under one folder,
so you can see at a glance which repos are ahead of or behind their upstream, have local changes,
or have errors, and fetch, pull or switch branches in one go.

## Requirements

- Python 3.10 or newer
- git on the `PATH`
- Python packages:

  ```
  pip install pyside6 pyyaml
  ```

## Running

```
pythonw git-monitor.py
```

`pythonw` starts it without a console window. On first start GitMonitor asks for the folder that
contains your repositories. It then searches that folder (3 levels deep by default) for git repos.

To start it with Windows, put a shortcut to `pythonw.exe git-monitor.py` in the folder that
`Win+R` → `shell:startup` opens.

## The window

| Column | Meaning |
|--------|---------|
| ✓      | Ticked repos are the ones "Fetch selected", "Pull selected" and the tray icon act on |
| Repo   | Path relative to the root folder |
| Branch | Checked-out branch |
| Ahead / Behind | Commits ahead of / behind the upstream branch (`-` = no upstream) |
| Dirty  | `yes` when the working tree has uncommitted changes |
| Error  | First line of the last git error for that repo; hover the row for the full message |

Row colors:

- **Red**: ahead, behind, dirty, or a git error. These repos need attention.
- **Green**: in sync with upstream and clean.
- **No color**: no upstream branch, or the status is still being read.

### Sorting

Click a column header to sort on it: once for ascending, twice for descending, a third time for
the default order (repos needing attention first, then by name). The sort order is remembered.
Clicking the ✓ header ticks or unticks all repos.

### Selecting and the right-click menu

Select several rows with Ctrl+click or Shift+click, then right-click for:

- **Fetch** and **Pull (ff-only)** on all selected rows
- **Switch branch**: lists the branches (local and remote) that all selected repos have. A
  remote-only branch gets a local tracking branch.
- **Tick** / **Untick** the selected rows

Ticking a checkbox on a row that is part of a multi-row selection ticks or unticks all selected rows.

### Buttons

- **Refresh**: re-read the local status of all repos (no network access)
- **Fetch selected**: `git fetch` for the ticked repos
- **Pull selected (ff-only)**: `git pull --ff-only` for ticked repos that are behind
- **Rescan folders**: search the root folder again for added or removed repos

GitMonitor only reads the local status at start-up; fetching and pulling happen only when you ask.

## Tray icon

- **Green circle**: all ticked repos are in sync
- **Orange square with a number**: that many ticked repos are ahead or behind
- **Grey circle**: status still being read, or no repos ticked

Uncommitted changes don't count as unsynced for the tray icon. Hover the icon for a summary;
click it to show the window. Its right-click menu has Show window, Fetch selected and Quit.

Closing the window asks whether to minimize to the tray or quit.

## Errors

When git reports an error (for example an unreachable remote, a pull that can't fast-forward, or a
branch switch blocked by local changes), GitMonitor shows it in a popup, or in a tray notification
while the window is hidden. The repo's row turns red and its Error column shows the message until
the next action on that repo.

git never prompts for credentials (`GIT_TERMINAL_PROMPT=0`), so a remote that needs a password
fails with an error instead of hanging. Use a credential manager or SSH keys for those remotes.

## Settings

Settings are stored in `%APPDATA%\git-monitor.yaml`:

```yaml
root: D:\GIT        # folder containing your repos (~ allowed)
depth: 3            # folder levels below root to search
sort:               # remembered sort order (absent = default order)
  column: behind
  descending: true
scanned_root: ...   # kept by the app
repos: [...]        # cached repo list; refreshed by "Rescan folders"
selected: [...]     # ticked repos
```

You can edit `root` and `depth` by hand, but only while GitMonitor is closed, because it rewrites
the file (comments are not kept).
