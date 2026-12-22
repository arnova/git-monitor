#!/usr/bin/env python3

""" GitMonitor - Show The Sync Status Of All Git Repos Under A Folder """
# (C) Copyright 2026 Arno van Amersfoort
#
# Written by        : Arno van Amersfoort
# Dependencies      : lib/ (appinfo, diffviewer, gitops, qt, qt_compat, startup, widgets), git
#                     pip: pyside6 (or pyside2/pyqt6/pyqt5), pyyaml
# Python Version    : 3
# License           : GNU GPL version 2 or later (see LICENSE)
# Initial date      : December 4, 2026
# Last Modified     : December 22, 2026
# NOTES             : Settings are stored in %APPDATA%\git-monitor.yaml (Windows) or
#                     ~/.config/git-monitor.yaml (Linux)

import os
import shutil
import subprocess
import sys
import threading

if os.name == "nt":
  import ctypes

import yaml  # pip install pyyaml

# Library modules are in lib/
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

from appinfo import APP, CONFIG_DIR, VERSION, WINDOWS
import gitops
from diffviewer import DiffWindow
from gitops import (NOTHING_TO_COMPARE, GitError, branches, catch_up, changed_files, committer,
                    content_changed, diff_tool_args, discard_changes, fetch, find_repos, headline, is_repo,
                    needs, num, open_diff, pos, pull, push, refresh, reset_upstream, run_parallel, setup_git,
                    severity, step, switcher, sync)
from qt import (QAbstractItemView, QApplication, QCheckBox, QColor, QDialog, QDialogButtonBox, QFileDialog,
                QHBoxLayout, QLabel, QMenu, QMessageBox, QPalette, QPlainTextEdit, QPushButton, QSize,
                QSystemTrayIcon, QTimer, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget, Qt)
from startup import (APP_ID, AUTOSTART_SUPPORTED, autostart_enabled, register_app_id, relaunch,
                     set_autostart)
from widgets import MessageEdit, Relay, Window, fit_lines, glyph

SCRIPT = os.path.abspath(__file__)  # this program, for the relaunch and autostart
CONFIG = os.path.join(CONFIG_DIR, "git-monitor.yaml")
HEADER = """\
# GitMonitor settings
#   root:  folder containing your git repos (~ is allowed)
#   depth: folder levels below root to search for repos (default 3)
#   refresh_minutes: re-read the local status of all repos this often (default 5, 0 = off)
#   fetch_minutes:   fetch the ticked repos this often (default 30, 0 = off, also at startup)
#   notify: desktop notification when a background check finds new commits or errors (default true)
#   diff_viewer: internal (default) or external (git's diff.tool setting, else WinMerge or Meld)
#   diff_show_whitespace: built-in diff viewer shows spaces as dots and tabs as arrows (default true)
#   commit_push: "Push after commit" ticked in the Commit dialog (default true; the app keeps the last choice)
# The rest is kept by the app: repos = cached list (refresh with "Rescan folders"),
# selected = repos ticked for syncing, scanned_root = the root that "repos" was built from,
# sort = column the list is sorted on (absent: repos needing attention first).
# The app rewrites this file, so edit it while the app is closed. Comments are not kept.
"""
PATH_ROLE = Qt.ItemDataRole.UserRole
SORT_COLS = {1: "repo", 2: "branch", 3: "ahead", 4: "behind", 5: "dirty", 6: "status"}  # names used in the settings file
OLD_SORT_COLS = {"operation": "status", "error": "status"}  # settings files from before the Status column


def main():
  if WINDOWS:
    # Own app ID: otherwise Windows groups the window under pythonw.exe and shows the Python icon in the
    # taskbar instead of the window icon. Must be set before any window is created.
    try:
      ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
      pass
  app = QApplication(sys.argv)
  app.setApplicationName(APP)
  # Fusion on every platform: the same look on Windows and Linux, and the windows11 style hides scrollbars until
  # hovered, gives list rows double height and marks a selected list row only with a small bar
  # Always light, also with a dark system theme: the row colors and the diff viewer are light, and Fusion's dark
  # palette makes checkbox ticks and scrollbars barely visible. Qt 6 bases Fusion's standard palette on the
  # system color scheme, so ask for the light one first (Qt 6.8+); older versions get Fusion's light colors set here.
  app.setStyle("Fusion")
  if hasattr(app.styleHints(), "setColorScheme"):
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    light = app.style().standardPalette()
  else:
    light = QPalette(QColor("#efefef"))  # derives a full light palette (white base, black text) from the window color
    light.setColor(QPalette.ColorRole.Highlight, QColor("#308cc6"))
  app.setPalette(light)
  if WINDOWS:
    register_app_id(glyph("#3ad13a"))
    proc = relaunch(script=SCRIPT)
    if proc:
      # Wait for it instead of exiting: whoever started this process (eg. VS Code) may kill all its child
      # processes when it ends, and keeps its stop button and the exit code this way
      try:
        sys.exit(proc.wait())
      except KeyboardInterrupt:
        proc.terminate()
        sys.exit(1)
  err = setup_git()
  if err:
    QMessageBox.critical(None, APP, err)
    return
  cfg = {}
  if os.path.exists(CONFIG):
    with open(CONFIG, encoding="utf-8") as f:
      cfg = yaml.safe_load(f) or {}
  depth = int(cfg.get("depth", 3))
  minutes = lambda key, default: (lambda v: int(v) if v.is_integer() else v)(float(cfg.get(key, default)))
  refresh_minutes, fetch_minutes = minutes("refresh_minutes", 5), minutes("fetch_minutes", 30)
  notify_on = cfg.get("notify", True) is not False
  commit_push = cfg.get("commit_push", True) is not False
  diff_viewer = str(cfg.get("diff_viewer", "internal")).strip().lower()
  external_diff = diff_viewer == "external"
  diff_whitespace = cfg.get("diff_show_whitespace", True) is not False
  root_cfg = cfg.get("root")
  if not root_cfg:  # nothing configured yet: ask once
    root_cfg = QFileDialog.getExistingDirectory(None, "Folder containing your git repos")
    if not root_cfg:
      return
  norm = lambda p: os.path.abspath(os.path.expanduser(p))
  root_dir = norm(root_cfg)
  selected = set(cfg.get("selected", []))
  scanned = cfg.get("scanned_root") or cfg.get("root")
  if cfg.get("repos") is not None and scanned and norm(scanned) == root_dir:
    repos = [p for p in cfg["repos"] if is_repo(p)]  # cached list, no folder scan; repos removed since are dropped
    selected -= set(cfg["repos"]) - set(repos)
  else:
    repos = find_repos(root_dir, depth)
  if "selected" not in cfg:
    selected = set(repos)  # nothing chosen yet: everything selected
  blank = lambda p: (p, os.path.basename(p), "...", "", "", "", "", "")
  rows = {p: blank(p) for p in repos}
  active = {}   # repo -> what the running action is doing to it ("pulling...", "done"), shown in the Status column
  item_of = {}  # repo -> its row in the tree
  busy = False
  rows_before = {}  # rows from before the running action (apply_rows compares the new rows with these)
  fitted = False  # window sized to its contents once the first status is in (before that: to the repo names)
  sort_cfg = cfg.get("sort") if isinstance(cfg.get("sort"), dict) else {}
  sort_name = OLD_SORT_COLS.get(sort_cfg.get("column"), sort_cfg.get("column"))
  sort_col = {v: k for k, v in SORT_COLS.items()}.get(sort_name)  # None = default order:
  sort_desc = bool(sort_cfg.get("descending")) and sort_col is not None      # needing attention first, then by name
  has_tray = QSystemTrayIcon.isSystemTrayAvailable()

  # With a tray, no taskbar button: Windows gives one to every window without an owner, so the window
  # gets a hidden one. Without a tray the taskbar button is the only way back, so it stays.
  # --taskbar: keep the taskbar button while the window is open (minimizing then keeps it too).
  owner = None
  if has_tray and "--taskbar" not in sys.argv[1:]:
    owner = QWidget()
    owner.winId()  # create its native window (never shown), which Windows then uses as the owner
  win = Window(owner, Qt.WindowType.Window)
  win.hide_on_minimize = owner is not None
  win.setWindowTitle(f"{APP} v{VERSION} by Arno van Amersfoort - Repos in {root_dir}" + ("" if has_tray else "  (no system tray available)"))
  tree = QTreeWidget()
  tree.setColumnCount(7)
  tree.setHeaderLabels(["✓", "Repo", "Branch", "Ahead", "Behind", "Dirty", "Status"])
  tree.headerItem().setToolTip(0, "Tick / untick all")
  for c in range(1, 7):
    tree.headerItem().setToolTip(c, "Click to sort (ascending, descending, default)")
  tree.setRootIsDecorated(False)
  tree.setUniformRowHeights(True)
  tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)  # scrollbar range in pixels (fit_window)
  tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
  tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
  # Blue selection with white text, also when the window is not active. Set in the palette, not with a stylesheet
  # color: that would also draw the checkbox tick of selected rows in white, in a white box.
  pal = tree.palette()
  for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
    pal.setColor(group, QPalette.ColorRole.Highlight, QColor("#0078d7"))
    pal.setColor(group, QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
  tree.setPalette(pal)
  for c, w in enumerate((40, 320, 120, 60, 60, 50)):
    tree.setColumnWidth(c, w)
  header = tree.header()
  header.setSectionsClickable(True)
  header.setStretchLastSection(True)
  info = QLabel()
  bar = QHBoxLayout()
  lay = QVBoxLayout()
  lay.addWidget(tree)
  lay.addWidget(info)
  lay.addLayout(bar)
  central = QWidget()
  central.setLayout(lay)
  win.setCentralWidget(central)
  win.resize(980, 520)
  error_bg, unsynced_bg, dirty_bg, synced_bg = (QColor(c) for c in ("#ff9e9e", "#ffc27a", "#fff08a", "#9be89b"))
  row_fg = QColor("#000000")
  tray = None

  rel = lambda p: os.path.relpath(p, root_dir)
  check = lambda p: Qt.CheckState.Checked if p in selected else Qt.CheckState.Unchecked
  items = lambda: [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
  keys = {1: lambda r: rel(r[0]).lower(), 2: lambda r: r[2].lower(),
          3: lambda r: num(r[3]), 4: lambda r: num(r[4]), 5: lambda r: num(r[5]), 6: lambda r: status(r).lower()}
  # Status column: GitMonitor's own step while an action runs, else git's operation in progress and/or the error
  status = lambda r: active.get(r[0]) or ": ".join(t for t in (r[7], headline(r[6])) if t)

  def summary():
    n = sum(1 for r in rows.values() if needs(r))
    e = sum(1 for r in rows.values() if r[6])
    info.setText(f"{len(rows)} repos, {n} need attention, {len(selected & set(repos))} selected"
                 + (f", {e} with git errors (hover a row for details)" if e else ""))
    update_tray()

  def report(errs):
    """Pop up the git errors of the last run (a tray balloon while the window is hidden)."""
    if not errs:
      return
    title = f"git reported {len(errs)} error{'s' if len(errs) > 1 else ''}"
    text = "\n\n".join(f"{rel(r[0])}:\n{r[6]}" for r in errs[:8])
    if len(errs) > 8:
      text += f"\n\n...and {len(errs) - 8} more, see the Status column."
    if win.isVisible() or not tray:
      QMessageBox.warning(win, "git errors", f"{title}\n\n{text}")
    else:
      tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Warning)

  def notify(title, text):
    """Desktop notification: a tray message (a toast on Windows, a freedesktop notification on Linux), or
    notify-send on Linux when there is no tray (e.g. GNOME without the AppIndicator extension)."""
    if tray:
      tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information)
    elif not WINDOWS and shutil.which("notify-send"):
      try:
        subprocess.Popen(["notify-send", "--app-name", APP, title, text],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      except OSError:
        pass

  def sorted_rows():
    rs = sorted(rows.values(), key=keys[1])  # by name; the sorts below are stable, so this breaks ties
    if sort_col is None:
      return sorted(rs, key=lambda r: not needs(r))
    return sorted(rs, key=keys[sort_col], reverse=sort_desc)

  def fill(it, r):
    """Text, tooltip and color of a row's cells (also to update a row in place while an action runs)."""
    for c, text in enumerate(["", rel(r[0]), *r[2:6], status(r)]):
      it.setText(c, text)
      it.setToolTip(c, r[6])  # the full error message ("" = no tooltip)
    # Most serious first: red = error or diverged (ahead and behind), orange = ahead or behind (Sync fixes it),
    # yellow = only uncommitted changes, green = in sync and clean, uncolored = no upstream or still reading
    bg = {3: error_bg, 2: unsynced_bg, 1: dirty_bg}.get(severity(r), synced_bg if r[3] == r[4] == "0" else None)
    for c in range(7):
      it.setData(c, Qt.ItemDataRole.BackgroundRole, bg)  # None = the default color
      it.setData(c, Qt.ItemDataRole.ForegroundRole, row_fg if bg else None)

  def show():
    keep = {it.data(0, PATH_ROLE) for it in tree.selectedItems()}
    scroll = tree.verticalScrollBar().value()
    tree.blockSignals(True)
    tree.clear()
    item_of.clear()
    for r in sorted_rows():
      it = QTreeWidgetItem()
      it.setData(0, PATH_ROLE, r[0])
      item_of[r[0]] = it
      it.setCheckState(0, check(r[0]))
      fill(it=it, r=r)
      tree.addTopLevelItem(it)
      it.setSelected(r[0] in keep)
    tree.blockSignals(False)
    tree.verticalScrollBar().setValue(scroll)
    header.setSortIndicatorShown(sort_col is not None)
    if sort_col is not None:
      header.setSortIndicator(sort_col, Qt.SortOrder.DescendingOrder if sort_desc else Qt.SortOrder.AscendingOrder)
    summary()

  def save():
    data = {"root": root_cfg, "depth": depth, "refresh_minutes": refresh_minutes, "fetch_minutes": fetch_minutes,
            "notify": notify_on, "diff_viewer": "external" if external_diff else "internal",
            "diff_show_whitespace": diff_whitespace, "commit_push": commit_push}
    if sort_col is not None:
      data["sort"] = {"column": SORT_COLS[sort_col], "descending": sort_desc}
    data.update({"scanned_root": root_dir, "repos": repos, "selected": sorted(selected)})
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
      f.write(HEADER)
      yaml.safe_dump(data, f, sort_keys=False, default_flow_style=False, allow_unicode=True)

  def selection_changed():
    save()
    tree.blockSignals(True)
    for it in items():
      it.setCheckState(0, check(it.data(0, PATH_ROLE)))
    tree.blockSignals(False)
    summary()

  def set_ticked(paths, on):
    if on:
      selected.update(paths)
    else:
      selected.difference_update(paths)
    selection_changed()

  def on_item_changed(it, col):
    if col != 0:
      return
    # Ticking a row that is part of a multi-row selection ticks/unticks all selected rows
    group = tree.selectedItems() if it.isSelected() else [it]
    set_ticked([i.data(0, PATH_ROLE) for i in group], it.checkState(0) == Qt.CheckState.Checked)

  def on_header_click(col):
    nonlocal sort_col, sort_desc
    if col == 0:
      set_ticked(repos, not selected.issuperset(repos))
      return
    if sort_col != col:
      sort_col, sort_desc = col, False
    elif not sort_desc:
      sort_desc = True
    else:
      sort_col, sort_desc = None, False  # third click: back to the default order
    save()
    show()

  def confirm(title, text, action):
    """Ask before a destructive action; returns True when the action button was clicked. Cancel is the default
    button, so Enter or Escape does nothing harmful."""
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=win)
    ok = box.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is ok

  def losses(p):
    """What resetting repo p to its upstream throws away, from its row."""
    r = rows[p]
    if r[2] == "...":
      return "status not read yet"
    if not r[3].isdigit():
      return "no upstream branch, can't be reset"
    lost = [f"{r[3]} local commit{'' if r[3] == '1' else 's'}"] if pos(r[3]) else []
    lost += ["uncommitted changes"] if r[5] else []
    return ", ".join(lost) or "nothing to lose"

  def ask_reset(targets):
    lines = [f"{rel(p)}: {losses(p)}" for p in targets[:15]]
    if len(targets) > 15:
      lines.append(f"...and {len(targets) - 15} more")
    text = ("Fetch, then make the branch match its upstream branch. This discards:\n\n" + "\n".join(lines) +
            "\n\nUntracked files are kept. Discarded commits can usually be recovered with git reflog for a "
            "while; uncommitted changes can't.")
    if not confirm("Reset to upstream", text, "Reset"):
      return
    if busy:  # a background refresh started while the dialog was open
      info.setText("Not reset: another action was still running, please try again")
      return
    run(reset_upstream, targets)

  def show_diffs(targets):
    """Open the diff tool for each target with uncommitted changes, one window each. Runs outside run(): the
    tool stays open as long as you like, and the app (and its timers) keep working meanwhile."""
    dirty = [p for p in targets if rows[p][5]]
    if not dirty:
      info.setText("No uncommitted changes to compare")
      return
    skipped = len(targets) - len(dirty)
    if not external_diff:
      for p in dirty:
        if content_changed(p):
          DiffWindow(p, rel(p), show_whitespace=diff_whitespace).show()
        else:
          QMessageBox.warning(win, "Diff", f"{rel(p)}:\n{NOTHING_TO_COMPARE}")
      info.setText(f"Opened the diff viewer for {len(dirty)} repo{'' if len(dirty) == 1 else 's'}" +
                   (f" ({skipped} without uncommitted changes skipped)" if skipped else ""))
      return
    tool_args = diff_tool_args(dirty[0])
    if tool_args is None:
      QMessageBox.warning(win, APP, "No diff tool found.\n\nInstall WinMerge or Meld, or tell git which tool to "
                          "use, for example:\n  git config --global diff.tool winmerge\n"
                          "  git config --global difftool.winmerge.path \"C:\\path\\to\\WinMergeU.exe\"")
      return
    def work(p):
      err = open_diff(p, tool_args)
      if err:
        relay.diff_failed.emit(f"{rel(p)}:\n{err}")
    for p in dirty:
      threading.Thread(target=work, args=(p,), daemon=True).start()
    info.setText(f"Opening the diff tool for {len(dirty)} repo{'' if len(dirty) == 1 else 's'}" +
                 (f" ({skipped} without uncommitted changes skipped)" if skipped else ""))

  def ask_commit(targets):
    """Commit dialog: one message for all targets with uncommitted changes; commits all changes to tracked files."""
    nonlocal commit_push
    dirty = [p for p in targets if rows[p][5]]
    if not dirty:
      info.setText("No uncommitted changes to commit")
      return
    dlg = QDialog(win)
    dlg.setWindowTitle("Commit" + (f" ({len(dirty)} repos)" if len(dirty) > 1 else f" - {rel(dirty[0])}"))
    lines = []
    for p in dirty:
      try:
        changes = changed_files(p)
      except GitError as e:
        changes = [("!", headline(str(e)), headline(str(e)))]
      for st, old, new in changes:
        name = f"{old} -> {new}" if old != new else new
        lines.append(f"{rel(p)}:  {st}  {name}" if len(dirty) > 1 else f"{st}  {name}")
    files = QPlainTextEdit("\n".join(lines))  # a text box, not a list: the file names can be selected and copied
    files.setReadOnly(True)
    files.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    message = MessageEdit(lambda: commit_btn.isEnabled() and dlg.accept())
    message.setTabChangesFocus(True)
    push_box = QCheckBox("Push after commit")
    push_box.setChecked(commit_push)
    buttons = QDialogButtonBox()
    commit_btn = buttons.addButton("Commit", QDialogButtonBox.ButtonRole.AcceptRole)
    commit_btn.setToolTip("Ctrl+Enter")
    commit_btn.setEnabled(False)
    buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
    message.textChanged.connect(lambda: commit_btn.setEnabled(bool(message.toPlainText().strip())))
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout = QVBoxLayout(dlg)
    layout.addWidget(QLabel("All changes to these tracked files are committed (untracked files are not added):"))
    layout.addWidget(files, 1)
    layout.addWidget(QLabel("Commit message:"))
    layout.addWidget(message, 1)
    layout.addWidget(push_box)
    layout.addWidget(buttons)
    dlg.resize(700, 500)
    message.setFocus()
    if dlg.exec() != QDialog.DialogCode.Accepted:
      return
    commit_push = push_box.isChecked()
    save()
    if busy:  # a background refresh started while the dialog was open
      info.setText("Not committed: another action was still running, please try again")
      return
    run(committer(message.toPlainText(), commit_push), dirty)

  def ask_discard(targets):
    lines = [f"{rel(p)}: " + ("status not read yet" if rows[p][2] == "..." else
                             "uncommitted changes" if rows[p][5] else "nothing to discard") for p in targets[:15]]
    if len(targets) > 15:
      lines.append(f"...and {len(targets) - 15} more")
    text = ("Discard all uncommitted changes to tracked files (staged and unstaged) in:\n\n" + "\n".join(lines) +
            "\n\nThis can't be undone. Newly added and untracked files are kept; a merge in progress is ended.")
    if not confirm("Discard uncommitted changes", text, "Discard"):
      return
    if busy:  # a background refresh started while the dialog was open
      info.setText("Nothing discarded: another action was still running, please try again")
      return
    run(discard_changes, targets)

  def on_context_menu(pt):
    it = tree.itemAt(pt)
    if not it:
      return
    if not it.isSelected():
      tree.setCurrentItem(it)  # right-click outside the selection selects just that row
    targets = [i.data(0, PATH_ROLE) for i in tree.selectedItems()]
    suffix = f" ({len(targets)} repos)" if len(targets) > 1 else ""
    # Greyed out when no selected repo has anything for it (from the last status read): Push needs a repo
    # ahead, the diff tool, Commit and Discard need uncommitted changes, Reset an upstream branch.
    # Sync, Pull and Fetch fetch first, so they can find something new and stay available.
    ahead = any(pos(rows[p][3]) for p in targets)
    dirty = any(rows[p][5] for p in targets)
    upstream = any(rows[p][3].isdigit() for p in targets)
    menu = QMenu(tree)
    menu.addAction("Sync (fetch, pull ff-only, push)" + suffix, lambda: run(sync, targets))
    menu.addAction("Pull (ff-only)" + suffix, lambda: run(pull, targets))
    menu.addAction("Push" + suffix, lambda: run(push, targets)).setEnabled(ahead)
    menu.addAction("Fetch" + suffix, lambda: run(fetch, targets))
    branch_menu = menu.addMenu("Switch branch" + suffix)

    def fill_branches():  # on first open only: reading branches of many repos takes a moment
      if branch_menu.actions():
        return
      common = set.intersection(*(branches(p) for p in targets))  # with several repos: branches all of them have
      current = {rows[p][2] for p in targets}
      for b in sorted(common, key=str.lower):
        a = branch_menu.addAction(b, lambda _=False, b=b: run(switcher(b), targets))
        if current == {b}:
          a.setCheckable(True)
          a.setChecked(True)
          a.setEnabled(False)
      if not common:
        branch_menu.addAction("(no branch common to all selected repos)").setEnabled(False)
    branch_menu.aboutToShow.connect(fill_branches)
    menu.addAction("Open in diff tool" + suffix, lambda: show_diffs(targets)).setEnabled(dirty)
    menu.addAction("Commit..." + suffix, lambda: ask_commit(targets)).setEnabled(dirty and not busy)
    menu.addSeparator()
    menu.addAction("Reset to upstream..." + suffix, lambda: ask_reset(targets)).setEnabled(upstream and not busy)
    menu.addAction("Discard uncommitted changes..." + suffix,
                   lambda: ask_discard(targets)).setEnabled(dirty and not busy)
    menu.exec(tree.viewport().mapToGlobal(pt))

  relay = Relay()

  def finished(res, apply):
    nonlocal busy
    busy = False
    active.clear()  # the redraw by apply shows git's own operation and the error again
    apply(res)

  def on_progress(p, text):
    """A step of the running action (from a worker thread): update that row's Status cell only."""
    if not text and p not in active:  # done with a repo that needed no step (e.g. push with nothing to push)
      return
    active[p] = text or "done"
    if p in item_of:
      item_of[p].setText(6, active[p])

  def on_row_done(r, keep_errors):
    """A repo the running action is done with (from a worker thread): show its new status in place right away,
    without re-sorting (rows would jump); apply_rows sorts, reports and notifies when the whole action is done."""
    rows[r[0]] = merged(r=r, keep_errors=keep_errors)
    if r[0] in item_of:
      tree.blockSignals(True)  # no itemChanged handling for this (the check state stays the same)
      fill(it=item_of[r[0]], r=rows[r[0]])
      tree.blockSignals(False)
    summary()

  gitops.on_step = relay.progress.emit
  relay.progress.connect(on_progress)
  relay.row_done.connect(on_row_done)
  relay.done.connect(finished)
  relay.diff_failed.connect(lambda e: QMessageBox.warning(win, "Diff tool", e))

  def run(fn, targets, apply=None, quiet=False, live=True, keep_errors=False):
    """Run fn on targets in the background; quiet = timer run: no messages, skipped when there's nothing to do.
    live: fn returns a status row, shown as soon as that repo is done (not for the folder scan).
    keep_errors: a local status refresh keeps the error of the last fetch/pull/push/switch."""
    nonlocal busy, rows_before
    if busy:
      return
    if not targets:
      if not quiet:
        info.setText("No repos selected")
      return
    busy = True
    rows_before = dict(rows)  # apply_rows compares with these (the rows themselves change while the action runs)
    info.setText("Working...")

    def task(p):
      r = fn(p)
      if live:
        relay.row_done.emit(r, keep_errors)
      step(repo=p, text="")  # "done" until the whole action is finished and the rows are redrawn
      return r

    def work():
      try:
        res = run_parallel(fn=task, items=targets)
        relay.done.emit(res, apply or apply_rows)
      except Exception as err:
        relay.done.emit(err, lambda e: (show(), info.setText(f"Error: {e}")))
    threading.Thread(target=work, daemon=True).start()

  def fit_window(grow_only=False):
    """Size columns to their contents and the window so that all columns and rows fit (within the screen).
    grow_only: never make the window smaller (keeps a size the user chose while the first status was read)."""
    for c in range(6):
      tree.resizeColumnToContents(c)
    # Status column: as wide as its longest text, but long error messages are cut (the tooltip shows them in full);
    # also room for the steps an action shows later (its cells change without a resize)
    status_w = min(max(tree.sizeHintForColumn(6), header.sectionSizeHint(6),
                       tree.fontMetrics().horizontalAdvance("discarding...") + 16), 400)
    want = QSize(sum(tree.columnWidth(c) for c in range(6)) + status_w + tree.verticalScrollBar().sizeHint().width()
                 + 2 * tree.frameWidth(),
                 header.height() + tree.topLevelItemCount() * max(tree.sizeHintForRow(0), 1)
                 + 2 * tree.frameWidth())
    # Status column at its target width before the resize: it stretches to the window's width, and when the window
    # shrinks it would still have the old width when Qt picks the scrollbars. A horizontal one then hides the last
    # row, so a vertical one appears too, and each keeps the other (with smaller fonts the window shrinks from its
    # start size)
    tree.setColumnWidth(6, status_w)
    screen = (win.screen() or app.primaryScreen()).availableGeometry()
    frame = win.frameGeometry().size() - win.size()  # title bar and borders
    largest = screen.size() - frame
    size = win.size() + want - tree.size()
    win.resize((size.expandedTo(win.size()) if grow_only else size).boundedTo(largest))
    for _ in range(3):  # the estimate can be a few pixels off: grow by what the scrollbars still scroll
      app.processEvents()
      hsb, vsb = tree.horizontalScrollBar(), tree.verticalScrollBar()
      extra = QSize(hsb.maximum() if hsb.isVisible() else 0, vsb.maximum() if vsb.isVisible() else 0)
      new = (win.size() + extra).boundedTo(largest)
      if extra.isNull() or new == win.size():
        break
      win.resize(new)
    geo = win.frameGeometry()  # keep the whole window on the screen (move() positions the frame)
    win.move(max(screen.left(), min(geo.left(), screen.right() + 1 - geo.width())),
             max(screen.top(), min(geo.top(), screen.bottom() + 1 - geo.height())))

  def merged(r, keep_errors):
    """Row r as shown: with keep_errors (a local status refresh) it keeps the error of the last
    fetch/pull/push/switch."""
    old = rows.get(r[0])
    if keep_errors and old and old[6] and not r[6]:
      return r[:6] + (old[6],) + r[7:]
    return r

  def apply_rows(res, keep_errors=False, quiet=False, startup=False):
    """Runs when the whole action is done (each row was already shown when its repo was done).
    keep_errors: see merged().
    quiet: timer run; instead of an error popup, a notification (setting notify) for ticked repos with new
    incoming or outgoing commits and for repos that newly fail.
    startup: first status run; errors pop up as usual, plus a notification for ticked repos behind or ahead."""
    nonlocal fitted
    before = rows_before  # the rows from before the action
    failed_before = {p for p, r in before.items() if r[6]}
    for r in res:
      rows[r[0]] = merged(r=r, keep_errors=keep_errors)
    show()
    if not fitted and win.isVisible():  # hidden in the tray: show_window() sizes it later
      fitted = True
      fit_window(grow_only=True)  # already sized to the repo names when it was shown
    if not quiet:
      report([r for r in res if r[6]])
      if not startup:
        return
      res = [r for r in res if not r[6]]  # errors were just reported
    if not notify_on:
      return
    # new commits since the last check; an unknown count ("..." at start, "-" after an error) counts as 0
    known = lambda r, i: max(num(r[i]), 0) if r else 0
    news = []
    for p in chosen():
      old, new = before.get(p), rows[p]
      counts = [(known(new, i) - known(old, i), what) for i, what in ((4, "incoming"), (3, "outgoing"))]
      parts = [f"{n} {'' if startup else 'new '}{what}" for n, what in counts if n > 0]
      if parts:
        news.append(f"{new[1]}: {', '.join(parts)}")
    news += [f"{r[1]}: {headline(r[6])}" for r in res if r[6] and r[0] not in failed_before]
    if news:
      title = f"{len(news)} repo{'s' if len(news) > 1 else ''} with {'changes' if startup else 'new changes'}"
      notify(title, fit_lines(news))

  def drop_removed():
    """Forget repos whose folder was deleted while the app runs."""
    gone = [p for p in repos if not is_repo(p)]
    if gone:
      for p in gone:
        repos.remove(p)
        rows.pop(p, None)
        selected.discard(p)
      save()
      show()

  def refresh_status(quiet=False):
    if busy:  # run() skips it anyway; don't change the list under a running job
      return
    drop_removed()
    run(fn=refresh, targets=repos, apply=lambda res: apply_rows(res, keep_errors=True, quiet=quiet), quiet=quiet,
        keep_errors=True)

  def apply_scan(res):
    nonlocal fitted
    for p in set(rows) - set(res[0]):
      del rows[p]
    added = set(res[0]) - set(rows)
    for p in added:
      rows[p] = blank(p)
    repos[:] = res[0]
    save()
    show()
    if added:  # grow the window so the new repos fit: to their names now, to their status once it is in
      fitted = False  # apply_rows() of the refresh below fits again (hidden in the tray: show_window() does)
      if win.isVisible():
        fit_window(grow_only=True)
    if repos:
      run(refresh, repos)  # local status for the new list

  chosen = lambda: [p for p in repos if p in selected]
  tree.itemChanged.connect(on_item_changed)
  header.sectionClicked.connect(on_header_click)
  tree.customContextMenuRequested.connect(on_context_menu)
  def ask_pull_then_diff(p):
    """After the double-click's fetch: when the repo is behind, ask whether to pull the incoming commits in
    first, then open the diff (Cancel opens nothing)."""
    r = rows[p]
    if not pos(r[4]) or r[6]:
      show_diffs([p])
      return
    n = num(r[4])
    box = QMessageBox(QMessageBox.Icon.Question, "Diff",
                      f"{rel(p)}:\n{n} incoming commit{'' if n == 1 else 's'} on the upstream branch.\n\n"
                      "Pull them in before showing the diff?", parent=win)
    pull_btn = box.addButton("Pull", QMessageBox.ButtonRole.YesRole)
    skip_btn = box.addButton("Don't pull", QMessageBox.ButtonRole.NoRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(pull_btn)
    box.setEscapeButton(cancel)
    box.exec()
    if box.clickedButton() is skip_btn:
      show_diffs([p])
    elif box.clickedButton() is pull_btn:
      if busy:  # a background refresh started while the dialog was open
        info.setText("Not pulled: another action was still running, please try again")
        return
      # already fetched: only catch up (catch_up only reads the ahead count of the row)
      run(lambda q: catch_up(repo=q, s=rows[q]), [p], apply=lambda res: (apply_rows(res), show_diffs([p])))

  def fetch_and_diff(p):
    """Double-click: fetch the repo first, offer to pull incoming commits, then open the diff (or "no uncommitted
    changes"), on the status as it is then."""
    if busy:
      info.setText("No diff: another action was still running, please try again")
      return
    run(fetch, [p], apply=lambda res: (apply_rows(res), ask_pull_then_diff(p)))

  def ask_fetch_first(fn, what):
    """Sync/Pull/Push selected: ask whether to fetch the ticked repos first, then run fn on them (Don't fetch,
    the default, uses the state of the last fetch; Cancel does nothing)."""
    targets = chosen()
    if busy or not targets:
      run(fn=fn, targets=targets)  # shows "No repos selected", or does nothing while another action runs
      return
    if not win.isVisible():  # from the tray
      show_window()
    n = len(targets)
    box = QMessageBox(QMessageBox.Icon.Question, what,
                      f"Fetch the {n} selected repo{'' if n == 1 else 's'} first?\n\n"
                      "Without a fetch, the state of the last fetch is used.", parent=win)
    fetch_btn = box.addButton("Fetch first", QMessageBox.ButtonRole.YesRole)
    skip_btn = box.addButton("Don't fetch", QMessageBox.ButtonRole.NoRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(skip_btn)
    box.setEscapeButton(cancel)
    box.exec()
    if box.clickedButton() not in (fetch_btn, skip_btn):
      return
    if busy:  # a background refresh started while the dialog was open
      info.setText(f"No {what.lower()}: another action was still running, please try again")
      return
    fetch_first = box.clickedButton() is fetch_btn
    run(fn=lambda p: fn(repo=p, fetch_first=fetch_first), targets=targets)

  # double-click on a repo = fetch it, offer to pull, then "Open in diff tool"; not on the ✓ column, where fast
  # clicking toggles the tick
  tree.itemDoubleClicked.connect(lambda it, col: fetch_and_diff(it.data(0, PATH_ROLE)) if col else None)

  # Tray and window icon, colored like the rows: a square in the color of the most serious problem among the
  # selected repos (red = error/diverged, orange = ahead/behind, yellow = only uncommitted changes) with the
  # number of selected repos that have a problem; green circle = all synced and clean, grey = unknown.
  icon_colors = {3: ("#d93636", "#ffffff"), 2: ("#e07b00", "#ffffff"), 1: ("#f0c000", "#000000")}
  images = {None: glyph("#888888"), 0: glyph("#3ad13a")}

  def update_tray():
    sel = [rows[p] for p in repos if p in selected]
    # Repos whose status is not read yet ("...") don't count: the icon shows the problems found so far as soon as
    # each repo is read; green only once all are read and clean, grey while none has a problem but some are unread
    unread = sum(1 for r in sel if r[2] == "...")
    levels = [severity(r) for r in sel if r[2] != "..."]
    n = sum(1 for v in levels if v)
    state = (max(levels), n) if n else None if not sel or unread else 0
    if state not in images:
      color, fg = icon_colors[state[0]]
      images[state] = glyph(color, n, fg)
    win.setWindowIcon(images[state])
    if not tray:
      return
    tray.setIcon(images[state])
    parts = [f"{c} {what}" for c, what in ((levels.count(3), "with errors or diverged"),
                                           (levels.count(2), "unsynced"),
                                           (levels.count(1), "with uncommitted changes")) if c]
    tray.setToolTip(f"{APP}: " + ("no repos selected" if not sel else
                                  "reading status..." if state is None else
                                  f"{n} of {len(sel)} selected repos need attention: " + ", ".join(parts) if n else
                                  f"all {len(sel)} selected repos synced and clean")
                    + (f" (status of {unread} not read yet)" if n and unread else ""))

  def show_window():
    nonlocal fitted
    win.showNormal()
    win.raise_()
    win.activateWindow()
    if not fitted:  # started in the tray: size it on first show (to the repo names while the status is read)
      fitted = any(r[2] != "..." for r in rows.values())
      fit_window()

  def toggle_autostart(on):
    try:
      set_autostart(on=on, script=SCRIPT)
    except OSError as e:
      QMessageBox.warning(win, APP, f"Could not change the autostart setting:\n{e}")
    autostart_action.setChecked(autostart_enabled())  # show the real state, also after a failure

  def quit_app():
    win.hide_on_close = False  # otherwise the close event Qt sends on quit is ignored
    app.quit()

  # Logout/shutdown: the session manager first asks the app to save its state, then closes its windows
  # (Qt 5) or tells it to quit (Qt 6). Without this, closeEvent would ask "Minimize to the tray or quit?"
  # and ignore the close, which the session manager reports as the app refusing to quit.
  def session_ending(_manager):
    win.hide_on_close = False
  app.commitDataRequest.connect(session_ending)

  if has_tray:
    tray = QSystemTrayIcon(images[None])
    tray_menu = QMenu()
    tray_menu.addAction("Show window", show_window)
    tray_menu.addAction("Sync selected", lambda: ask_fetch_first(fn=sync, what="Sync"))
    tray_menu.addAction("Fetch selected", lambda: run(fetch, chosen()))
    tray_menu.addSeparator()
    if AUTOSTART_SUPPORTED:
      autostart_action = tray_menu.addAction("Start with Windows" if WINDOWS else "Start at login")
      autostart_action.setCheckable(True)
      autostart_action.setChecked(autostart_enabled())
      autostart_action.triggered.connect(toggle_autostart)
      if autostart_enabled():
        try:
          set_autostart(on=True, script=SCRIPT)  # keep the command current when the script or Python has moved
        except OSError:
          pass
    tray_menu.addAction("Quit", quit_app)
    tray.setContextMenu(tray_menu)
    tray.activated.connect(lambda reason: show_window() if reason in (
      QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
    win.hide_on_close = True  # closing the window hides it to the tray
    app.setQuitOnLastWindowClosed(False)

  # Background checks (only status and fetch: never pull or push on its own). A tick while another
  # action is running is skipped; the next one catches up.
  timers = []
  for minutes, tick in ((refresh_minutes, lambda: refresh_status(quiet=True)),
                        (fetch_minutes, lambda: run(fetch, chosen(), lambda res: apply_rows(res, quiet=True), True))):
    if minutes > 0:
      t = QTimer(win)
      t.timeout.connect(tick)
      t.start(int(minutes * 60_000))
      timers.append(t)

  for text, cmd in (("Refresh", refresh_status),
                    ("Sync selected", lambda: ask_fetch_first(fn=sync, what="Sync")),
                    ("Pull selected (ff-only)", lambda: ask_fetch_first(fn=pull, what="Pull")),
                    ("Push selected", lambda: ask_fetch_first(fn=push, what="Push")),
                    ("Fetch selected", lambda: run(fetch, chosen())),
                    ("Rescan folders", lambda: run(fn=lambda r: find_repos(r, depth), targets=[root_dir],
                                                   apply=apply_scan, live=False))):
    b = QPushButton(text)
    b.clicked.connect(lambda _=False, cmd=cmd: cmd())
    bar.addWidget(b)
  bar.addStretch()
  show()
  save()
  # fetch the ticked repos (unless fetch_minutes is 0), read the local status of the others; notifies about
  # ticked repos behind or ahead
  ticked = set(chosen()) if fetch_minutes > 0 else set()
  run(lambda p: fetch(p) if p in ticked else refresh(p), repos, lambda res: apply_rows(res, startup=True))
  if not (tray and "--hidden" in sys.argv[1:]):  # --hidden (used by autostart): no window, only the tray icon
    win.show()
    fit_window()  # to the repo names right away; refitted once the startup status (and fetch) is in
  if tray:
    tray.show()
    # Remove the icon when quitting (every way of quitting passes here): left to Python's cleanup at exit,
    # Windows can keep showing the icon of the ended program for a while
    app.aboutToQuit.connect(tray.hide)
  sys.exit(app.exec())


if __name__ == "__main__":
  main()
