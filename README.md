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

To start it with Windows, tick **Start with Windows** in the tray icon's right-click menu. That
adds GitMonitor to your user's autostart list (registry: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`,
no admin rights needed); unticking removes it. At login it starts with `pythonw` and `--tray`, so it
goes straight to the tray without a console window. You can also start it that way yourself:
`pythonw git-monitor.py --tray`.

On Linux the menu item is called **Start at login**. It writes (or removes)
`~/.config/autostart/git-monitor.desktop`, the freedesktop autostart entry that GNOME, KDE, XFCE,
Cinnamon and most other desktops honor. That also starts GitMonitor with `--tray`.

## The window

| Column | Meaning |
|--------|---------|
| ✓      | Ticked repos are the ones "Fetch selected", "Pull selected" and the tray icon act on |
| Repo   | Path relative to the root folder |
| Branch | Checked-out branch |
| Ahead / Behind | Commits ahead of / behind the upstream branch (`-` = no upstream) |
| Dirty  | `yes` when tracked files have uncommitted changes (untracked files are ignored) |
| Error  | First line of the last git error for that repo; hover the row for the full message |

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
- **Tick** / **Untick** the selected rows

Ticking a checkbox on a row that is part of a multi-row selection ticks or unticks all selected rows.

### Buttons

- **Refresh**: re-read the local status of all repos (no network access)
- **Sync selected**: Sync (see above) for the ticked repos
- **Pull selected (ff-only)**: Pull (see above) for the ticked repos
- **Push selected**: `git push` for ticked repos that are ahead
- **Fetch selected**: `git fetch` for the ticked repos
- **Rescan folders**: search the root folder again for added or removed repos

### Force pushes from another computer

When a branch was force-pushed on the remote (history rewritten), your local branch is both ahead
and behind, so it can't be fast-forwarded. Pull and Sync check whether every local commit was on the
remote before the force push: then nothing local can be lost, and the branch is moved to the new
remote history (`git reset --keep`, which refuses when uncommitted changes would be overwritten).
Sync does not push the old commits back. If you have commits of your own that were never pushed,
GitMonitor leaves the branch alone and shows the error; merging or rebasing is up to you.

## Background checks

While GitMonitor runs (also when it's minimized to the tray), it:

- re-reads the local status of all repos every 5 minutes (no network access), and
- fetches the ticked repos every 30 minutes.

Both intervals can be changed in the settings file (`refresh_minutes`, `fetch_minutes`; 0 turns a
check off). When a background check finds a ticked repo that became unsynced, or a repo that newly
fails, you get a tray notification. Background checks never pull, push or switch branches.

## Tray icon

- **Green circle with "git"**: all ticked repos are in sync
- **Orange square with "git" and a number**: that many ticked repos are ahead or behind
- **Grey circle with "git"**: status still being read, or no repos ticked

Uncommitted changes don't count as unsynced for the tray icon. Hover the icon for a summary;
click it to show the window. Its right-click menu has Show window, Sync selected, Fetch selected, Start with Windows (Linux: Start at login) and Quit.

Closing the window asks whether to minimize to the tray or quit.

## Errors

When git reports an error (for example an unreachable remote, a pull that can't fast-forward, or a
branch switch blocked by local changes), GitMonitor shows it in a popup, or in a tray notification
while the window is hidden. The repo's row turns red and its Error column shows the message until
the next fetch, pull, push or branch switch on that repo (Refresh keeps it).

git never prompts: not for passwords, not through Git Credential Manager's login window, and not for
SSH passwords or unknown host keys. A remote that needs a login you haven't stored fails with an
error instead of hanging. Log in once with git itself (or load your SSH key in an agent) to fix that.
GitMonitor also hides SSH server banners, so they don't end up in error messages. If you have set
your own SSH command (`GIT_SSH_COMMAND`, `GIT_SSH` or `core.sshCommand`), it is left alone.

## Settings

Settings are stored in `%APPDATA%\git-monitor.yaml`:

```yaml
root: D:\GIT        # folder containing your repos (~ allowed)
depth: 3            # folder levels below root to search
refresh_minutes: 5  # local status check interval (0 = off)
fetch_minutes: 30   # background fetch interval for ticked repos (0 = off)
sort:               # remembered sort order (absent = default order)
  column: behind
  descending: true
scanned_root: ...   # kept by the app
repos: [...]        # cached repo list; refreshed by "Rescan folders"
selected: [...]     # ticked repos
```

You can edit `root`, `depth` and the intervals by hand, but only while GitMonitor is closed, because it rewrites
the file (comments are not kept).
