"""GitMonitor: show sync status of all git repos under a folder. Settings: %APPDATA%\\git-monitor.yaml"""
APP = "GitMonitor"
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import yaml  # pip install pyyaml
from PySide6.QtCore import QObject, Qt, Signal  # pip install pyside6
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QSystemTrayIcon, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

APPDATA = os.environ.get("APPDATA", os.path.expanduser("~"))
CONFIG = os.path.join(APPDATA, "git-monitor.yaml")
HEADER = """\
# GitMonitor settings
#   root:  folder containing your git repos (~ is allowed)
#   depth: folder levels below root to search for repos (default 3)
# The rest is kept by the app: repos = cached list (refresh with "Rescan folders"),
# selected = repos ticked for syncing, scanned_root = the root that "repos" was built from,
# sort = column the list is sorted on (absent: repos needing attention first).
# The app rewrites this file, so edit it while the app is closed. Comments are not kept.
"""
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # fail instead of prompting
PATH_ROLE = Qt.ItemDataRole.UserRole
SORT_COLS = {1: "repo", 2: "branch", 3: "ahead", 4: "behind", 5: "dirty", 6: "error"}  # names used in the settings file


class GitError(Exception):
  pass


def git(repo, *args):
  r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                     env=ENV, creationflags=FLAGS)
  if r.returncode:
    raise GitError(f"git {args[0]}: " + (r.stderr.strip() or f"exit code {r.returncode}"))
  return r.stdout


def attempt(repo, *args):
  """Run git; return its error message, or "" when it succeeded."""
  try:
    git(repo, *args)
    return ""
  except GitError as e:
    return str(e)


def find_repos(root, depth):
  repos, base = [], root.rstrip("\\/").count(os.sep)
  for d, dirs, _ in os.walk(root):
    if os.path.exists(os.path.join(d, ".git")):
      repos.append(d)
      dirs.clear()
    elif d.count(os.sep) - base >= depth:
      dirs.clear()
  return sorted(repos)


def pos(v):
  return v.isdigit() and v != "0"


def num(v):
  return int(v) if v.isdigit() else -1


def needs(r):  # r = (path, name, branch, ahead, behind, dirty, error)
  return pos(r[3]) or pos(r[4]) or bool(r[5]) or bool(r[6])


def status(repo, err=""):
  """Row for repo; err = error of the git command run just before, shown along with any status error."""
  branch, ahead, behind, dirty = "?", "-", "-", ""
  try:
    out = git(repo, "status", "--porcelain=v2", "--branch")
  except GitError as e:
    return (repo, os.path.basename(repo), branch, ahead, behind, dirty, "\n".join(filter(None, (err, str(e)))))
  for l in out.splitlines():
    if l.startswith("# branch.head"):
      branch = l.split()[2]
    elif l.startswith("# branch.ab"):
      a, b = l.split()[2:]
      ahead, behind = a[1:], b[1:]
    elif not l.startswith("#"):
      dirty = "yes"
  return (repo, os.path.basename(repo), branch, ahead, behind, dirty, err)


def fetch(repo):
  return status(repo, attempt(repo, "fetch", "--quiet"))


def pull(repo):
  s = status(repo)
  if pos(s[4]) and not s[6]:
    s = status(repo, attempt(repo, "pull", "--ff-only", "--quiet"))
  return s


def switcher(branch):
  """Task that switches a repo to branch (a remote-only branch gets a local tracking branch)."""
  return lambda repo: status(repo, attempt(repo, "switch", "--quiet", branch))


def branches(repo):
  """Local branch names plus remote branch names (without the remote prefix)."""
  names = set()
  try:
    out = git(repo, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
  except GitError:
    return names
  for ref in out.split():
    parts = ref.split("/")
    name = "/".join(parts[2:] if parts[1] == "heads" else parts[3:])
    if name and name != "HEAD":
      names.add(name)
  return names


def glyph(color, count=None):
  """Circle, or with a count: rounded square showing that number (legible down to 16 px)."""
  pm = QPixmap(64, 64)
  pm.fill(Qt.GlobalColor.transparent)
  p = QPainter(pm)
  p.setRenderHint(QPainter.RenderHint.Antialiasing)
  p.setPen(Qt.PenStyle.NoPen)
  p.setBrush(QColor(color))
  if count is None:
    p.drawEllipse(6, 6, 52, 52)
  else:
    p.drawRoundedRect(0, 0, 64, 64, 12, 12)
    text = str(count) if count < 100 else "99+"
    font = QFont("Segoe UI")
    font.setBold(True)
    font.setPixelSize({1: 58, 2: 46}.get(len(text), 32))
    p.setFont(font)
    p.setPen(QColor("#ffffff"))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, text)
  p.end()
  return QIcon(pm)


class Relay(QObject):
  done = Signal(object, object)  # (results, callback); emitted from a worker, delivered on the GUI thread


class Window(QMainWindow):
  hide_on_close = False  # set when there is a tray icon to come back from: closing then asks

  def closeEvent(self, e):
    if self.hide_on_close:
      box = QMessageBox(QMessageBox.Icon.Question, APP,
                        f"Minimize to the tray or quit {APP}?", parent=self)
      tray_btn = box.addButton("Minimize to tray", QMessageBox.ButtonRole.AcceptRole)
      quit_btn = box.addButton("Quit", QMessageBox.ButtonRole.DestructiveRole)
      box.addButton(QMessageBox.StandardButton.Cancel)
      box.setDefaultButton(tray_btn)
      box.exec()
      e.ignore()
      if box.clickedButton() is tray_btn:
        self.hide()
      elif box.clickedButton() is quit_btn:
        self.hide_on_close = False
        QApplication.quit()  # sends a new close event, which is now accepted
    else:
      e.accept()


def main():
  app = QApplication(sys.argv)
  app.setApplicationName(APP)
  cfg = {}
  if os.path.exists(CONFIG):
    with open(CONFIG, encoding="utf-8") as f:
      cfg = yaml.safe_load(f) or {}
  depth = int(cfg.get("depth", 3))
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
    repos = cfg["repos"]  # cached list, no folder scan
  else:
    repos = find_repos(root_dir, depth)
  if "selected" not in cfg:
    selected = set(repos)  # nothing chosen yet: everything selected
  blank = lambda p: (p, os.path.basename(p), "...", "", "", "", "")
  rows = {p: blank(p) for p in repos}
  busy = False
  sort_cfg = cfg.get("sort") if isinstance(cfg.get("sort"), dict) else {}
  sort_col = {v: k for k, v in SORT_COLS.items()}.get(sort_cfg.get("column"))  # None = default order:
  sort_desc = bool(sort_cfg.get("descending")) and sort_col is not None      # needing attention first, then by name
  has_tray = QSystemTrayIcon.isSystemTrayAvailable()

  win = Window()
  win.setWindowTitle(f"{APP} - repos in {root_dir}" + ("" if has_tray else "  (no system tray available)"))
  tree = QTreeWidget()
  tree.setColumnCount(7)
  tree.setHeaderLabels(["✓", "Repo", "Branch", "Ahead", "Behind", "Dirty", "Error"])
  tree.headerItem().setToolTip(0, "Tick / untick all")
  for c in range(1, 7):
    tree.headerItem().setToolTip(c, "Click to sort (ascending, descending, default)")
  tree.setRootIsDecorated(False)
  tree.setUniformRowHeights(True)
  tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
  tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
  # Solid blue selection: the default highlight is a faint overlay that the red/green rows hide
  tree.setStyleSheet("QTreeWidget::item:selected { background-color: #0078d7; color: #ffffff; }")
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
  unsynced_bg, synced_bg, row_fg = QColor("#ff9e9e"), QColor("#9be89b"), QColor("#000000")
  tray = None

  rel = lambda p: os.path.relpath(p, root_dir)
  check = lambda p: Qt.CheckState.Checked if p in selected else Qt.CheckState.Unchecked
  items = lambda: [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
  keys = {1: lambda r: rel(r[0]).lower(), 2: lambda r: r[2].lower(),
          3: lambda r: num(r[3]), 4: lambda r: num(r[4]), 5: lambda r: r[5], 6: lambda r: r[6].lower()}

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
      text += f"\n\n...and {len(errs) - 8} more, see the Error column."
    if win.isVisible() or not tray:
      QMessageBox.warning(win, "git errors", f"{title}\n\n{text}")
    else:
      tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Warning)

  def sorted_rows():
    rs = sorted(rows.values(), key=keys[1])  # by name; the sorts below are stable, so this breaks ties
    if sort_col is None:
      return sorted(rs, key=lambda r: not needs(r))
    return sorted(rs, key=keys[sort_col], reverse=sort_desc)

  def show():
    keep = {it.data(0, PATH_ROLE) for it in tree.selectedItems()}
    scroll = tree.verticalScrollBar().value()
    tree.blockSignals(True)
    tree.clear()
    for r in sorted_rows():
      it = QTreeWidgetItem(["", rel(r[0]), *r[2:6], r[6].split("\n")[0]])
      it.setData(0, PATH_ROLE, r[0])
      it.setCheckState(0, check(r[0]))
      if r[6]:
        for c in range(7):
          it.setToolTip(c, r[6])
      # red = ahead/behind, dirty or error, green = in sync with upstream, uncolored = no upstream or still reading
      bg = unsynced_bg if needs(r) else synced_bg if r[3] == r[4] == "0" else None
      if bg:
        for c in range(7):
          it.setBackground(c, bg)
          it.setForeground(c, row_fg)
      tree.addTopLevelItem(it)
      it.setSelected(r[0] in keep)
    tree.blockSignals(False)
    tree.verticalScrollBar().setValue(scroll)
    header.setSortIndicatorShown(sort_col is not None)
    if sort_col is not None:
      header.setSortIndicator(sort_col, Qt.SortOrder.DescendingOrder if sort_desc else Qt.SortOrder.AscendingOrder)
    summary()

  def save():
    data = {"root": root_cfg, "depth": depth}
    if sort_col is not None:
      data["sort"] = {"column": SORT_COLS[sort_col], "descending": sort_desc}
    data.update({"scanned_root": root_dir, "repos": repos, "selected": sorted(selected)})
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

  def on_context_menu(pt):
    it = tree.itemAt(pt)
    if not it:
      return
    if not it.isSelected():
      tree.setCurrentItem(it)  # right-click outside the selection selects just that row
    targets = [i.data(0, PATH_ROLE) for i in tree.selectedItems()]
    suffix = f" ({len(targets)} repos)" if len(targets) > 1 else ""
    menu = QMenu(tree)
    menu.addAction("Fetch" + suffix, lambda: run(fetch, targets))
    menu.addAction("Pull (ff-only)" + suffix, lambda: run(pull, targets))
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
    menu.addSeparator()
    menu.addAction("Tick" + suffix, lambda: set_ticked(targets, True))
    menu.addAction("Untick" + suffix, lambda: set_ticked(targets, False))
    menu.exec(tree.viewport().mapToGlobal(pt))

  relay = Relay()

  def finished(res, apply):
    nonlocal busy
    busy = False
    apply(res)

  relay.done.connect(finished)

  def run(fn, targets, apply=None):
    nonlocal busy
    if busy:
      return
    if not targets:
      info.setText("No repos selected")
      return
    busy = True
    info.setText("Working...")

    def work():
      try:
        with ThreadPoolExecutor(4) as ex:
          res = list(ex.map(fn, targets))
        relay.done.emit(res, apply or apply_rows)
      except Exception as err:
        relay.done.emit(err, lambda e: info.setText(f"Error: {e}"))
    threading.Thread(target=work, daemon=True).start()

  def apply_rows(res):
    rows.update({r[0]: r for r in res})
    show()
    report([r for r in res if r[6]])

  def apply_scan(res):
    for p in set(rows) - set(res[0]):
      del rows[p]
    for p in set(res[0]) - set(rows):
      rows[p] = blank(p)
    repos[:] = res[0]
    save()
    show()
    if repos:
      run(status, repos)  # local status for the new list

  chosen = lambda: [p for p in repos if p in selected]
  tree.itemChanged.connect(on_item_changed)
  header.sectionClicked.connect(on_header_click)
  tree.customContextMenuRequested.connect(on_context_menu)

  # Tray icon: green circle = selected repos all synced, orange square with a number = that many
  # selected repos are ahead/behind, grey = unknown. (Dirty working trees don't count as unsynced.)
  images = {None: glyph("#888888"), 0: glyph("#2e9e4f")}

  def update_tray():
    sel = [rows[p] for p in repos if p in selected]
    n = sum(1 for r in sel if pos(r[3]) or pos(r[4]))
    state = None if not sel or any(r[2] == "..." for r in sel) else n
    if state not in images:
      images[state] = glyph("#e07b00", state)
    win.setWindowIcon(images[state])
    if not tray:
      return
    tray.setIcon(images[state])
    tray.setToolTip(f"{APP}: " + ("no repos selected" if not sel else
                                  "reading status..." if state is None else
                                  f"{n} of {len(sel)} selected repos unsynced" if n else
                                  f"all {len(sel)} selected repos synced"))

  def show_window():
    win.showNormal()
    win.raise_()
    win.activateWindow()

  def quit_app():
    win.hide_on_close = False  # otherwise the close event Qt sends on quit is ignored
    app.quit()

  if has_tray:
    tray = QSystemTrayIcon(images[None])
    tray_menu = QMenu()
    tray_menu.addAction("Show window", show_window)
    tray_menu.addAction("Fetch selected", lambda: run(fetch, chosen()))
    tray_menu.addSeparator()
    tray_menu.addAction("Quit", quit_app)
    tray.setContextMenu(tray_menu)
    tray.activated.connect(lambda reason: show_window() if reason in (
      QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
    win.hide_on_close = True  # closing the window hides it to the tray
    app.setQuitOnLastWindowClosed(False)

  for text, cmd in (("Refresh", lambda: run(status, repos)),
                    ("Fetch selected", lambda: run(fetch, chosen())),
                    ("Pull selected (ff-only)", lambda: run(pull, chosen())),
                    ("Rescan folders", lambda: run(lambda r: find_repos(r, depth), [root_dir], apply_scan))):
    b = QPushButton(text)
    b.clicked.connect(lambda _=False, cmd=cmd: cmd())
    bar.addWidget(b)
  bar.addStretch()
  show()
  save()
  run(status, repos)  # local only; fetching/pulling/rescanning happen on request
  win.show()
  if tray:
    tray.show()
  sys.exit(app.exec())


if __name__ == "__main__":
  main()
