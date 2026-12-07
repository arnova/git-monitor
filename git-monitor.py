"""GitMonitor: show sync status of all git repos under a folder.
Settings: %APPDATA%\\git-monitor.yaml (Windows), ~/.config/git-monitor.yaml (Linux)"""
APP = "GitMonitor"
VERSION = "1.02a"
import glob
import hashlib
import itertools
import os
import shutil
import struct
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

if os.name == "nt":
  import ctypes
  import winreg

import yaml  # pip install pyyaml
try:  # pip install pyside6
  from PySide6.QtCore import QBuffer, QByteArray, QEvent, QObject, QSize, Qt, QTimer, Signal
  from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
  from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QLabel,
                                 QMainWindow, QMenu, QMessageBox, QPushButton, QSystemTrayIcon, QTreeWidget,
                                 QTreeWidgetItem, QVBoxLayout, QWidget)
except ImportError:  # PySide2 (Qt 5.15), for distributions without a PySide6 package (Ubuntu 24.04, Mint 22)
  from PySide2.QtCore import QBuffer, QByteArray, QEvent, QObject, QSize, Qt, QTimer, Signal
  from PySide2.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
  from PySide2.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout, QLabel,
                                 QMainWindow, QMenu, QMessageBox, QPushButton, QSystemTrayIcon, QTreeWidget,
                                 QTreeWidgetItem, QVBoxLayout, QWidget)
  for _cls in (QApplication, QMenu, QMessageBox):  # PySide2 only has exec_() (a plain alias crashes)
    _cls.exec = lambda self, *args: self.exec_(*args)

# Settings folder: %APPDATA% on Windows, $XDG_CONFIG_HOME (normally ~/.config) elsewhere
CONFIG_DIR = (os.environ.get("APPDATA") if os.name == "nt" else None) or \
             os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
CONFIG = os.path.join(CONFIG_DIR, "git-monitor.yaml")
HEADER = """\
# GitMonitor settings
#   root:  folder containing your git repos (~ is allowed)
#   depth: folder levels below root to search for repos (default 3)
#   refresh_minutes: re-read the local status of all repos this often (default 5, 0 = off)
#   fetch_minutes:   fetch the ticked repos this often (default 30, 0 = off, also at startup)
#   notify: desktop notification when a background check finds new commits or errors (default true)
# The rest is kept by the app: repos = cached list (refresh with "Rescan folders"),
# selected = repos ticked for syncing, scanned_root = the root that "repos" was built from,
# sort = column the list is sorted on (absent: repos needing attention first).
# The app rewrites this file, so edit it while the app is closed. Comments are not kept.
"""
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
# git must never wait for input nobody sees: fail instead of prompting for credentials
# (git itself and Git Credential Manager's login window)
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
PATH_ROLE = Qt.ItemDataRole.UserRole
SORT_COLS = {1: "repo", 2: "branch", 3: "ahead", 4: "behind", 5: "dirty", 6: "operation", 7: "error"}  # names used in the settings file


class GitError(Exception):
  pass


def git(repo, *args):
  r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                     env=ENV, creationflags=FLAGS)
  if r.returncode:
    msg = "\n".join(l for l in r.stderr.strip().splitlines() if not l.startswith("hint:"))  # advice only
    raise GitError(f"git {args[0]}: " + (msg.strip() or f"exit code {r.returncode}"))
  return r.stdout


def headline(err):
  """The line of a git error message that says what went wrong (git push starts with "To <url>")."""
  lines = err.splitlines()
  cmd = lines[0].split(":")[0] + ": " if lines else ""
  for l in lines:
    l = l[len(cmd):] if l.startswith(cmd) else l
    if l.lstrip().startswith(("fatal:", "error:", "!")):
      return cmd + l.strip()
  return lines[0] if lines else ""


def setup_git():
  """Check that git can be run and finish ENV. Returns an error message, or "" when git works."""
  try:
    r = subprocess.run(["git", "config", "--get", "core.sshCommand"], capture_output=True, text=True,
                       creationflags=FLAGS)
  except OSError as e:
    return f"git could not be started: {e}\n\nInstall Git for Windows and make sure git is on the PATH."
  if r.returncode not in (0, 1):  # 1 = setting not present
    return f"git does not work:\n{r.stderr.strip()}"
  if not (os.environ.get("GIT_SSH_COMMAND") or os.environ.get("GIT_SSH") or r.stdout.strip()):
    # ssh: no password/host-key prompts (BatchMode), and no server banner in the error messages
    # (LogLevel). Skipped when the user configured their own ssh command.
    ENV["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o LogLevel=ERROR"
  return ""


# Start at login. Windows: value in the per-user Run key of the registry (HKEY_CURRENT_USER).
# Linux: freedesktop autostart entry, honored by GNOME, KDE, XFCE, Cinnamon, ...
WINDOWS = os.name == "nt"
AUTOSTART_SUPPORTED = WINDOWS or sys.platform.startswith("linux")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_FILE = os.path.join(CONFIG_DIR, "autostart", "git-monitor.desktop")


def desktop_quote(arg):
  """Quote one argument for the Exec line of a .desktop file (freedesktop Desktop Entry spec)."""
  for c in '\\"`$':
    arg = arg.replace(c, "\\" + c)
  return f'"{arg}"'


# Windows names a program (startup apps, tray icon settings, Task Manager) after the FileDescription and icon
# of its exe, which for pythonw.exe are "Python" and the Python logo. So GitMonitor runs as GitMonitor.exe: a
# copy of pythonw.exe with its version info and icon replaced, plus the Python DLLs it needs. A pyvenv.cfg
# next to it (or one folder up, in a virtual environment) points it to the standard library.
LAUNCHER_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or CONFIG_DIR, APP)


# Own app ID (AppUserModelID), so Windows shows GitMonitor's icon in the taskbar instead of pythonw.exe's.
# Registered with a name and icon: otherwise notifications show the bare ID ("GitMonitor.GitMonitor") as sender.
APP_ID = f"{APP}.{APP}"
APP_ID_KEY = rf"Software\Classes\AppUserModelId\{APP_ID}"


def register_app_id(icon):
  """Register the app ID's display name and icon (as a PNG next to the launcher) for Windows notifications."""
  png = os.path.join(LAUNCHER_DIR, APP + ".png")
  try:
    os.makedirs(LAUNCHER_DIR, exist_ok=True)
    icon.pixmap(64, 64).save(png, "PNG")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APP_ID_KEY, 0, winreg.KEY_SET_VALUE) as k:
      winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP)
      winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, png)
  except OSError:
    pass


def launcher_path():
  """(GitMonitor.exe path, pyvenv.cfg text to put next to it, or None when an existing one is used)."""
  exe = os.path.join(LAUNCHER_DIR, APP + ".exe")
  own = os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(exe)  # started with it
  if sys.prefix != sys.base_prefix and not own:  # virtual environment: its Scripts folder, its pyvenv.cfg
    return os.path.join(sys.prefix, "Scripts", APP + ".exe"), None
  return exe, f"home = {sys.base_prefix}\ninclude-system-site-packages = true\n"


def launcher_dlls():
  """The DLLs pythonw.exe needs from its own folder (python3XX.dll, python3.dll, vcruntime140*.dll)."""
  return [p for pattern in ("python3*.dll", "vcruntime140*.dll") for p in glob.glob(os.path.join(sys.base_prefix, pattern))]


def version_resource():
  """VS_VERSIONINFO resource that names the program GitMonitor."""
  def block(key, value=b"", text=False, children=()):
    k = (key + "\0").encode("utf-16-le")
    data = k + b"\0" * (-(6 + len(k)) % 4) + value  # header and value start on 32-bit boundaries
    for c in children:
      data += b"\0" * (-(6 + len(data)) % 4) + c
    return struct.pack("<3H", 6 + len(data), len(value) // 2 if text else len(value), int(text)) + data

  # leading digits of the first two parts: "1.02a" is 1.2
  major, minor = (int("0" + "".join(itertools.takewhile(str.isdigit, x))) for x in (VERSION + ".0").split(".")[:2])
  ver = major << 16 | minor
  # VS_FIXEDFILEINFO: signature, struct version, file and product version, flags mask, flags,
  # OS (VOS_NT_WINDOWS32), type (VFT_APP), subtype, date
  fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, ver, 0, ver, 0, 0x3F, 0, 0x40004, 1, 0, 0, 0)
  strings = [block(name, (value + "\0").encode("utf-16-le"), True)
             for name, value in (("FileDescription", APP), ("ProductName", APP), ("FileVersion", VERSION),
                                 ("ProductVersion", VERSION), ("InternalName", APP),
                                 ("OriginalFilename", APP + ".exe"))]
  return block("VS_VERSION_INFO", fixed, children=[
    block("StringFileInfo", text=True, children=[block("040904B0", text=True, children=strings)]),
    block("VarFileInfo", text=True, children=[block("Translation", struct.pack("<2H", 0x409, 1200))])])


def icon_images():
  """GitMonitor's icon as PNG images (Windows accepts PNG in icon resources), smallest first."""
  images = []
  for size in (16, 24, 32, 48, 64):
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    glyph("#2e9e4f").pixmap(size, size).save(buf, "PNG")
    images.append((size, bytes(data)))
  return images


def make_launcher():
  """Create or update GitMonitor.exe, its DLLs (and its pyvenv.cfg) when needed; returns its path.
  Raises OSError on failure, eg. when the files are in use by a running GitMonitor.exe."""
  exe, cfg = launcher_path()
  folder = os.path.dirname(exe)
  os.makedirs(folder, exist_ok=True)
  if cfg is not None:
    cfg_file = os.path.join(folder, "pyvenv.cfg")
    try:
      with open(cfg_file, encoding="utf-8") as f:
        current = f.read()
    except OSError:
      current = None
    if current != cfg:
      with open(cfg_file, "w", encoding="utf-8") as f:
        f.write(cfg)
  dlls = launcher_dlls()
  if cfg is not None:  # own folder: drop DLLs of an earlier Python version
    names = {os.path.basename(p).lower() for p in dlls}
    for p in glob.glob(os.path.join(folder, "python3*.dll")) + glob.glob(os.path.join(folder, "vcruntime140*.dll")):
      if os.path.basename(p).lower() not in names:
        os.remove(p)
  for src in dlls:  # copied with their timestamps: a changed size or time means Python was updated
    dst = os.path.join(folder, os.path.basename(src))
    st = os.stat(src)
    try:
      dt = os.stat(dst)
      if (dt.st_size, dt.st_mtime_ns) == (st.st_size, st.st_mtime_ns):
        continue
    except OSError:
      pass
    shutil.copy2(src, dst)
  # The exe is changed after copying: a stamp file records what it was made from
  src = os.path.join(sys.base_prefix, "pythonw.exe")
  st = os.stat(src)
  data = version_resource()
  icons = icon_images()
  stamp = (f"{src}|{st.st_size}|{st.st_mtime_ns}|{VERSION}|"
           f"{hashlib.sha1(b''.join(png for _, png in icons)).hexdigest()}\n")
  stamp_file = os.path.join(folder, APP + ".stamp")
  try:
    with open(stamp_file, encoding="utf-8") as f:
      if f.read() == stamp and os.path.exists(exe):
        return exe
  except OSError:
    pass
  tmp = exe + ".tmp"
  shutil.copyfile(src, tmp)
  try:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.BeginUpdateResourceW.restype = ctypes.c_void_p
    kernel32.BeginUpdateResourceW.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    kernel32.UpdateResourceW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ushort,
                                         ctypes.c_char_p, ctypes.c_uint]
    kernel32.EndUpdateResourceW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    h = kernel32.BeginUpdateResourceW(tmp, False)
    if not h:
      raise ctypes.WinError(ctypes.get_last_error())
    # Resources in English (US), as in pythonw.exe: RT_VERSION (16) 1 replaces its version info;
    # RT_GROUP_ICON (14) 1 (the program icon) lists the RT_ICON (3) images 1..n, which replace Python's.
    # Python's other images (pythonw.exe has 12) stay unused: deleting a resource that isn't there would
    # make the whole update fail, and their IDs differ between Python versions.
    ok = kernel32.UpdateResourceW(h, 16, 1, 0x409, data, len(data))
    group = struct.pack("<3H", 0, 1, len(icons))
    for i, (size, png) in enumerate(icons, 1):
      ok = ok and kernel32.UpdateResourceW(h, 3, i, 0x409, png, len(png))
      group += struct.pack("<4B2HIH", size % 256, size % 256, 0, 0, 1, 32, len(png), i)
    ok = ok and kernel32.UpdateResourceW(h, 14, 1, 0x409, group, len(group))
    if not (kernel32.EndUpdateResourceW(h, not ok) and ok):
      raise ctypes.WinError(ctypes.get_last_error())
    os.replace(tmp, exe)
  except BaseException:
    os.remove(tmp)
    raise
  with open(stamp_file, "w", encoding="utf-8") as f:
    f.write(stamp)
  return exe


def relaunch():
  """Windows: restart this script as GitMonitor.exe when started otherwise (eg. with python.exe), so that
  Windows shows it as GitMonitor. Returns the new process (this one should wait for it and exit), or None.
  Skipped with --no-relaunch, under a debugger (the new process would run without it), or when GitMonitor.exe
  can't be made."""
  if (not WINDOWS or "--no-relaunch" in sys.argv[1:] or sys.gettrace()
      or any(m in sys.modules for m in ("debugpy", "pydevd"))):
    return None
  try:
    exe = make_launcher()
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(exe):
      return None
    return subprocess.Popen([exe, os.path.abspath(__file__), *sys.argv[1:]], close_fds=True)
  except OSError:
    return None


def autostart_command():
  """Command run at login: this script with --hidden (no window, only the tray icon), and --taskbar when running
  with it now; on Windows via GitMonitor.exe, else pythonw (no console)."""
  exe, script = sys.executable, os.path.abspath(__file__)
  args = "--hidden --taskbar" if "--taskbar" in sys.argv[1:] else "--hidden"
  if WINDOWS:
    try:
      exe = make_launcher()
    except OSError:
      pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
      if os.path.exists(pythonw):
        exe = pythonw
    return f'"{exe}" "{script}" {args}'
  return f"{desktop_quote(exe)} {desktop_quote(script)} {args}"


def autostart_enabled():
  if not WINDOWS:
    return os.path.exists(AUTOSTART_FILE)
  try:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
      winreg.QueryValueEx(k, APP)
    return True
  except OSError:
    return False


def set_autostart(on):
  if not WINDOWS:
    if on:
      os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
      with open(AUTOSTART_FILE, "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\n"
                f"Name={APP}\nComment=Sync status of git repositories\n"
                f"Exec={autostart_command()}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
    elif os.path.exists(AUTOSTART_FILE):
      os.remove(AUTOSTART_FILE)
    return
  with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
    if on:
      winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, autostart_command())
    else:
      try:
        winreg.DeleteValue(k, APP)
      except FileNotFoundError:
        pass


def attempt(repo, *args):
  """Run git; return its error message, or "" when it succeeded."""
  try:
    git(repo, *args)
    return ""
  except GitError as e:
    return str(e)


on_step = None  # set by the GUI; called from the worker threads as on_step(repo, text)


def step(repo, text):
  """Tell the GUI what is being done to repo now (shown in the Operation column while the action runs)."""
  if on_step:
    on_step(repo, text)


def git_state(repo):
  """Git operation left in progress in the work tree, as git status reports it: "rebase 2/5", "merge",
  "cherry-pick", ...; "" when there is none. Read from the files git keeps in the .git folder (no git run)."""
  d = os.path.join(repo, ".git")
  try:
    if os.path.isfile(d):  # worktree or submodule: .git is a file pointing to the real folder
      with open(d, encoding="utf-8") as f:
        line = f.read().strip()
      if line.startswith("gitdir:"):
        d = os.path.join(repo, line[len("gitdir:"):].strip())  # relative to the repo, or absolute
  except OSError:
    return ""
  has = lambda name: os.path.exists(os.path.join(d, name))

  def progress(folder, current, last):  # " 2/5" from the step files of a rebase or am, or ""
    try:
      with open(os.path.join(d, folder, current)) as f1, open(os.path.join(d, folder, last)) as f2:
        return f" {f1.read().strip()}/{f2.read().strip()}"
    except OSError:
      return ""
  if has("rebase-merge"):
    return "rebase" + progress(folder="rebase-merge", current="msgnum", last="end")
  if has("rebase-apply"):
    what = "rebase" if has("rebase-apply/rebasing") else "am" if has("rebase-apply/applying") else "am/rebase"
    return what + progress(folder="rebase-apply", current="next", last="last")
  for name, what in (("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
                     ("BISECT_LOG", "bisect")):
    if has(name):
      return what
  return ""


def is_repo(path):
  return os.path.exists(os.path.join(path, ".git"))


def find_repos(root, depth):
  repos, base = [], root.rstrip("\\/").count(os.sep)
  for d, dirs, _ in os.walk(root):
    if is_repo(d):
      repos.append(d)
      dirs.clear()
    elif d.count(os.sep) - base >= depth:
      dirs.clear()
  return sorted(repos)


def pos(v):
  return v.isdigit() and v != "0"


def num(v):
  return int(v) if v.isdigit() else -1


def needs(r):  # r = (path, name, branch, ahead, behind, dirty, error, operation)
  return pos(r[3]) or pos(r[4]) or bool(r[5]) or bool(r[6])


def severity(r):
  """Most serious problem of a row: 3 = error or diverged (ahead and behind), 2 = ahead or behind (Sync fixes it),
  1 = only uncommitted changes, 0 = none."""
  ahead, behind = pos(r[3]), pos(r[4])
  return 3 if r[6] or (ahead and behind) else 2 if ahead or behind else 1 if r[5] else 0


def status(repo, err=""):
  """Row for repo; err = error of the git command run just before, shown along with any status error.
  The last field is the git operation in progress (merge, rebase, ...), with "(conflicts)" for unmerged files."""
  branch, ahead, behind, dirty, conflicts = "?", "-", "-", "", False
  op = git_state(repo=repo)
  try:
    out = git(repo, "status", "--porcelain=v2", "--branch", "--untracked-files=no")  # untracked files don't count
  except GitError as e:
    return (repo, os.path.basename(repo), branch, ahead, behind, dirty, "\n".join(filter(None, (err, str(e)))), op)
  for l in out.splitlines():
    if l.startswith("# branch.head"):
      branch = l.split()[2]
    elif l.startswith("# branch.ab"):
      a, b = l.split()[2:]
      ahead, behind = a[1:], b[1:]
    elif not l.startswith("#"):  # changed tracked file (staged, unstaged, renamed, conflict)
      dirty = "yes"
      conflicts = conflicts or l.startswith("u ")
  if conflicts:
    op = f"{op} (conflicts)" if op else "conflicts"
  return (repo, os.path.basename(repo), branch, ahead, behind, dirty, err, op)


def refresh(repo):
  """Re-read the local status (a status run of its own; status() itself is also the last part of every action)."""
  step(repo=repo, text="refreshing...")
  return status(repo)


def fetch(repo):
  step(repo=repo, text="fetching...")
  return status(repo, attempt(repo, "fetch", "--quiet"))


def remote_rewritten(repo):
  """True when the upstream branch was force-pushed and every local commit was on it before: moving the local
  branch to the new upstream then loses nothing. Uses the reflog of the remote-tracking branch (its earlier tips).
  The reflog file is read directly: each line holds the old and the new tip, and `git reflog` only shows the new
  one, which misses the tip from before the first fetch after a clone."""
  try:
    ref = git(repo, "rev-parse", "--symbolic-full-name", "@{u}").strip()
    current = git(repo, "rev-parse", "@{u}").strip()
    log = os.path.join(repo, git(repo, "rev-parse", "--git-path", "logs/" + ref).strip())
    with open(log, encoding="utf-8", errors="replace") as f:
      lines = f.readlines()[-100:]
  except (GitError, OSError):
    return False
  tips = {sha for l in lines for sha in l.split()[:2]} - {current, "0" * 40}
  return any(not attempt(repo, "merge-base", "--is-ancestor", "HEAD", sha) for sha in tips)


def catch_up(repo, s):
  """Update a branch that is behind: fast-forward, or after a force push on the remote, move to the new upstream
  (reset --keep refuses when uncommitted changes would be overwritten). Branches with commits of their own that
  were never on the remote are left alone: the pull fails and the error is shown."""
  step(repo=repo, text="pulling...")
  if pos(s[3]) and remote_rewritten(repo):
    return status(repo, attempt(repo, "reset", "--keep", "--quiet", "@{u}"))
  # merge --ff-only instead of pull --ff-only: a pull.rebase setting would make pull refuse whenever there are
  # uncommitted changes, even when they don't conflict
  return status(repo, attempt(repo, "merge", "--ff-only", "--quiet", "@{u}"))


def pull(repo):
  """Fetch, then catch up if behind."""
  s = fetch(repo)
  if pos(s[4]) and not s[6]:
    s = catch_up(repo, s)
  return s


def reset_upstream(repo):
  """Fetch, then make the branch match its upstream: local commits and changes to tracked files are discarded,
  untracked files are kept. Nothing is reset when the fetch fails."""
  s = fetch(repo)
  if not s[6]:
    step(repo=repo, text="resetting...")
    s = status(repo, attempt(repo, "reset", "--hard", "--quiet", "@{u}"))
  return s


def discard_changes(repo):
  """Discard staged and unstaged changes to tracked files. Newly added files are unstaged, not deleted, and
  untracked files are kept. Also ends a merge in progress."""
  step(repo=repo, text="discarding...")
  err = attempt(repo, "reset", "--quiet") or attempt(repo, "checkout", "--quiet", "--", ".")
  return status(repo, err)


def push(repo):
  s = status(repo)
  if pos(s[3]) and not s[6]:
    step(repo=repo, text="pushing...")
    s = status(repo, attempt(repo, "push", "--quiet"))
  return s


def sync(repo):
  """Fetch, catch up if behind, then push if ahead. Diverged branches stop at the (failing) pull; after a force
  push on the remote the branch is no longer ahead, so the old commits are not pushed back."""
  s = fetch(repo)
  if pos(s[4]) and not s[6]:
    s = catch_up(repo, s)
  if pos(s[3]) and not s[6]:
    step(repo=repo, text="pushing...")
    s = status(repo, attempt(repo, "push", "--quiet"))
  return s


def switcher(branch):
  """Task that switches a repo to branch (a remote-only branch gets a local tracking branch)."""
  def task(repo):
    step(repo=repo, text="switching...")
    return status(repo, attempt(repo, "switch", "--quiet", branch))
  return task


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


def diff_tool_args(repo):
  """git arguments that pick the diff tool: [] when git has its own diff.tool (or merge.tool) setting, else
  WinMerge or Meld when found, with its path; None when there is no diff tool."""
  for key in ("diff.tool", "merge.tool"):
    try:
      if git(repo, "config", "--get", key).strip():
        return []
    except GitError:  # setting not present
      pass
  pf, pf86, local = (os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"))
  candidates = (("winmerge", [shutil.which("WinMergeU"), os.path.join(pf, "WinMerge", "WinMergeU.exe"),
                              os.path.join(pf86, "WinMerge", "WinMergeU.exe"),
                              os.path.join(local, "Programs", "WinMerge", "WinMergeU.exe")]),
                ("meld", [shutil.which("meld"), os.path.join(pf, "Meld", "Meld.exe"),
                          os.path.join(pf86, "Meld", "Meld.exe")]))
  for tool, paths in candidates:
    for path in paths:
      if path and os.path.isfile(path):
        return ["-c", f"difftool.{tool}.path={path}", "-c", f"diff.tool={tool}"]
  return None


def open_diff(repo, tool_args):
  """Show the uncommitted changes (staged and unstaged, against HEAD) of repo as a folder compare in the diff tool.
  Waits until the tool is closed; files changed and saved on the working-tree side are copied back by git.
  Returns an error message, or "" when it worked."""
  # git status can list files whose content git sees as unchanged (e.g. only CRLF line endings with
  # core.autocrlf): difftool then has nothing to show and exits silently
  r = subprocess.run(["git", "-C", repo, "diff", "--quiet", "HEAD"],
                     capture_output=True, text=True, env=ENV, creationflags=FLAGS)
  if r.returncode == 0:
    return ("Nothing to compare: git lists uncommitted changes, but their content is the same as the last commit "
            "(e.g. only line endings or file timestamps differ).\n\"git add --renormalize .\" or reverting the "
            "files clears them.")
  r = subprocess.run(["git", "-C", repo, *tool_args, "difftool", "--dir-diff", "--no-prompt", "HEAD"],
                     capture_output=True, text=True, env=ENV, creationflags=FLAGS)
  err = "\n".join(l for l in r.stderr.strip().splitlines() if not l.startswith("hint:"))
  return f"git difftool: {err}" if r.returncode and err else ""  # some tools exit non-zero when files differ


# Windows cuts the text of a tray notification off at 255 characters
NOTIFY_CHARS = 255 if WINDOWS else 1000
NOTIFY_LINES = 8


def fit_lines(lines):
  """Notification text: as many lines as fit (at most NOTIFY_LINES and NOTIFY_CHARS characters), then
  "...and N more" for the rest. A single line that is too long by itself is cut off."""
  for n in range(min(len(lines), NOTIFY_LINES), 0, -1):
    more = len(lines) - n
    text = "\n".join(lines[:n] + ([f"...and {more} more"] if more else []))
    if len(text) <= NOTIFY_CHARS:
      return text
  return text[:NOTIFY_CHARS - 3] + "..."


def glyph(color, count=None, fg="#ffffff"):
  """Circle with "git", or with a count: rounded square with a small "git" above that number; fg = text color."""
  pm = QPixmap(64, 64)
  pm.fill(Qt.GlobalColor.transparent)
  p = QPainter(pm)
  p.setRenderHint(QPainter.RenderHint.Antialiasing)
  p.setPen(Qt.PenStyle.NoPen)
  p.setBrush(QColor(color))
  font = QFont("Segoe UI")
  font.setBold(True)

  def text(rect, size, s):
    font.setPixelSize(size)
    p.setFont(font)
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, s)

  if count is None:
    p.drawEllipse(0, 0, 64, 64)
    p.setPen(QColor(fg))
    text(pm.rect().adjusted(0, -4, 0, 0), 30, "git")
  else:
    p.drawRoundedRect(0, 0, 64, 64, 12, 12)
    p.setPen(QColor(fg))
    number = str(count) if count < 100 else "99+"
    text(pm.rect().adjusted(0, -4, 0, -38), 24, "git")
    text(pm.rect().adjusted(0, 18, 0, 0), {1: 46, 2: 40}.get(len(number), 28), number)
  p.end()
  return QIcon(pm)


class Relay(QObject):
  done = Signal(object, object)  # (results, callback); emitted from a worker, delivered on the GUI thread
  diff_failed = Signal(str)      # error of a diff tool run (these run outside the busy mechanism)
  progress = Signal(str, str)    # (repo, step) of a running action; "" = done with that repo


class Window(QMainWindow):
  hide_on_close = False     # set when there is a tray icon to come back from: closing then asks
  hide_on_minimize = False  # set when the window has no taskbar button: minimizing hides it to the tray

  def changeEvent(self, e):
    super().changeEvent(e)
    # Minimizing goes to the tray: without a taskbar button, a minimized window would end up as a small
    # bar above the taskbar. Hidden once the state change is done; show_window() restores it.
    if self.hide_on_minimize and e.type() == QEvent.Type.WindowStateChange and self.isMinimized():
      QTimer.singleShot(0, self.hide)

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
  if WINDOWS:
    # Own app ID: otherwise Windows groups the window under pythonw.exe and shows the Python icon in the
    # taskbar instead of the window icon. Must be set before any window is created.
    try:
      ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
      pass
  app = QApplication(sys.argv)
  app.setApplicationName(APP)
  if WINDOWS:
    register_app_id(glyph("#2e9e4f"))
    proc = relaunch()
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
  active = {}   # repo -> what the running action is doing to it ("pulling...", "done"), shown in the Operation column
  item_of = {}  # repo -> its row in the tree
  busy = False
  fitted = False  # window sized to its contents once the first status is in
  sort_cfg = cfg.get("sort") if isinstance(cfg.get("sort"), dict) else {}
  sort_col = {v: k for k, v in SORT_COLS.items()}.get(sort_cfg.get("column"))  # None = default order:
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
  tree.setColumnCount(8)
  tree.setHeaderLabels(["✓", "Repo", "Branch", "Ahead", "Behind", "Dirty", "Operation", "Error"])
  tree.headerItem().setToolTip(0, "Tick / untick all")
  for c in range(1, 8):
    tree.headerItem().setToolTip(c, "Click to sort (ascending, descending, default)")
  tree.setRootIsDecorated(False)
  tree.setUniformRowHeights(True)
  tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)  # scrollbar range in pixels (fit_window)
  tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
  tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
  # Solid blue selection: the default highlight is a faint overlay that the red/green rows hide
  tree.setStyleSheet("QTreeWidget::item:selected { background-color: #0078d7; color: #ffffff; }")
  for c, w in enumerate((40, 320, 120, 60, 60, 50, 90)):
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
          3: lambda r: num(r[3]), 4: lambda r: num(r[4]), 5: lambda r: r[5], 6: lambda r: operation(r).lower(),
          7: lambda r: r[6].lower()}
  operation = lambda r: active.get(r[0]) or r[7]  # GitMonitor's own step while it runs, else git's operation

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

  def show():
    keep = {it.data(0, PATH_ROLE) for it in tree.selectedItems()}
    scroll = tree.verticalScrollBar().value()
    tree.blockSignals(True)
    tree.clear()
    item_of.clear()
    for r in sorted_rows():
      it = QTreeWidgetItem(["", rel(r[0]), *r[2:6], operation(r), headline(r[6])])
      it.setData(0, PATH_ROLE, r[0])
      item_of[r[0]] = it
      it.setCheckState(0, check(r[0]))
      if r[6]:
        for c in range(8):
          it.setToolTip(c, r[6])
      # Most serious first: red = error or diverged (ahead and behind), orange = ahead or behind (Sync fixes it),
      # yellow = only uncommitted changes, green = in sync and clean, uncolored = no upstream or still reading
      bg = {3: error_bg, 2: unsynced_bg, 1: dirty_bg}.get(severity(r), synced_bg if r[3] == r[4] == "0" else None)
      if bg:
        for c in range(8):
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
    data = {"root": root_cfg, "depth": depth, "refresh_minutes": refresh_minutes, "fetch_minutes": fetch_minutes,
            "notify": notify_on}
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
    skipped = len(targets) - len(dirty)
    info.setText(f"Opening the diff tool for {len(dirty)} repo{'' if len(dirty) == 1 else 's'}" +
                 (f" ({skipped} without uncommitted changes skipped)" if skipped else ""))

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
    menu = QMenu(tree)
    menu.addAction("Sync (fetch, pull ff-only, push)" + suffix, lambda: run(sync, targets))
    menu.addAction("Pull (ff-only)" + suffix, lambda: run(pull, targets))
    menu.addAction("Push" + suffix, lambda: run(push, targets))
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
    menu.addAction("Open in diff tool" + suffix, lambda: show_diffs(targets))
    menu.addSeparator()
    menu.addAction("Reset to upstream..." + suffix, lambda: ask_reset(targets)).setEnabled(not busy)
    menu.addAction("Discard uncommitted changes..." + suffix, lambda: ask_discard(targets)).setEnabled(not busy)
    menu.addSeparator()
    menu.addAction("Tick" + suffix, lambda: set_ticked(targets, True))
    menu.addAction("Untick" + suffix, lambda: set_ticked(targets, False))
    menu.exec(tree.viewport().mapToGlobal(pt))

  relay = Relay()

  def finished(res, apply):
    nonlocal busy
    busy = False
    active.clear()  # the redraw by apply shows git's own operation again
    apply(res)

  def on_progress(p, text):
    """A step of the running action (from a worker thread): update that row's Operation cell only."""
    if not text and p not in active:  # done with a repo that needed no step (e.g. push with nothing to push)
      return
    active[p] = text or "done"
    if p in item_of:
      item_of[p].setText(6, active[p])

  global on_step
  on_step = relay.progress.emit
  relay.progress.connect(on_progress)
  relay.done.connect(finished)
  relay.diff_failed.connect(lambda e: QMessageBox.warning(win, "Diff tool", e))

  def run(fn, targets, apply=None, quiet=False):
    """Run fn on targets in the background; quiet = timer run: no messages, skipped when there's nothing to do."""
    nonlocal busy
    if busy:
      return
    if not targets:
      if not quiet:
        info.setText("No repos selected")
      return
    busy = True
    info.setText("Working...")

    def task(p):
      r = fn(p)
      step(repo=p, text="")  # "done" until the whole action is finished and the rows are redrawn
      return r

    def work():
      try:
        with ThreadPoolExecutor(4) as ex:
          res = list(ex.map(task, targets))
        relay.done.emit(res, apply or apply_rows)
      except Exception as err:
        relay.done.emit(err, lambda e: (show(), info.setText(f"Error: {e}")))
    threading.Thread(target=work, daemon=True).start()

  def fit_window():
    """Size columns to their contents and the window so that all columns and rows fit (within the screen)."""
    for c in range(7):
      tree.resizeColumnToContents(c)
    # Operation column: also room for the steps an action shows later (its cells change without a resize)
    tree.setColumnWidth(6, max(tree.columnWidth(6), tree.fontMetrics().horizontalAdvance("discarding...") + 16))
    # Error column: as wide as its longest line, but long messages are cut (the tooltip shows them in full)
    err_w = min(max(tree.sizeHintForColumn(7), header.sectionSizeHint(7)), 400)
    want = QSize(sum(tree.columnWidth(c) for c in range(7)) + err_w + tree.verticalScrollBar().sizeHint().width()
                 + 2 * tree.frameWidth(),
                 header.height() + tree.topLevelItemCount() * max(tree.sizeHintForRow(0), 1)
                 + 2 * tree.frameWidth())
    screen = (win.screen() or app.primaryScreen()).availableGeometry()
    frame = win.frameGeometry().size() - win.size()  # title bar and borders
    largest = screen.size() - frame
    win.resize((win.size() + want - tree.size()).boundedTo(largest))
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

  def apply_rows(res, keep_errors=False, quiet=False, startup=False):
    """keep_errors: a local status refresh keeps the error of the last fetch/pull/push/switch.
    quiet: timer run; instead of an error popup, a notification (setting notify) for ticked repos with new
    incoming or outgoing commits and for repos that newly fail.
    startup: first status run; errors pop up as usual, plus a notification for ticked repos behind or ahead."""
    nonlocal fitted
    before, failed_before = dict(rows), {p for p, r in rows.items() if r[6]}
    for r in res:
      old = rows.get(r[0])
      if keep_errors and old and old[6] and not r[6]:
        r = r[:6] + (old[6],) + r[7:]
      rows[r[0]] = r
    show()
    if not fitted and win.isVisible():  # hidden in the tray: show_window() sizes it later
      fitted = True
      fit_window()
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
    run(refresh, repos, lambda res: apply_rows(res, keep_errors=True, quiet=quiet), quiet)

  def apply_scan(res):
    for p in set(rows) - set(res[0]):
      del rows[p]
    for p in set(res[0]) - set(rows):
      rows[p] = blank(p)
    repos[:] = res[0]
    save()
    show()
    if repos:
      run(refresh, repos)  # local status for the new list

  chosen = lambda: [p for p in repos if p in selected]
  tree.itemChanged.connect(on_item_changed)
  header.sectionClicked.connect(on_header_click)
  tree.customContextMenuRequested.connect(on_context_menu)
  # double-click on a repo = "Open in diff tool"; not on the ✓ column, where fast clicking toggles the tick
  tree.itemDoubleClicked.connect(lambda it, col: show_diffs([it.data(0, PATH_ROLE)]) if col else None)

  # Tray and window icon, colored like the rows: a square in the color of the most serious problem among the
  # selected repos (red = error/diverged, orange = ahead/behind, yellow = only uncommitted changes) with the
  # number of selected repos that have a problem; green circle = all synced and clean, grey = unknown.
  icon_colors = {3: ("#d93636", "#ffffff"), 2: ("#e07b00", "#ffffff"), 1: ("#f0c000", "#000000")}
  images = {None: glyph("#888888"), 0: glyph("#2e9e4f")}

  def update_tray():
    sel = [rows[p] for p in repos if p in selected]
    levels = [severity(r) for r in sel]
    n = sum(1 for v in levels if v)
    state = None if not sel or any(r[2] == "..." for r in sel) else (max(levels), n) if n else 0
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
                                  f"all {len(sel)} selected repos synced and clean"))

  def show_window():
    nonlocal fitted
    win.showNormal()
    win.raise_()
    win.activateWindow()
    if not fitted and any(r[2] != "..." for r in rows.values()):  # started in the tray: size it on first show
      fitted = True
      fit_window()

  def toggle_autostart(on):
    try:
      set_autostart(on)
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
    tray_menu.addAction("Sync selected", lambda: run(sync, chosen()))
    tray_menu.addAction("Fetch selected", lambda: run(fetch, chosen()))
    tray_menu.addSeparator()
    if AUTOSTART_SUPPORTED:
      autostart_action = tray_menu.addAction("Start with Windows" if WINDOWS else "Start at login")
      autostart_action.setCheckable(True)
      autostart_action.setChecked(autostart_enabled())
      autostart_action.triggered.connect(toggle_autostart)
      if autostart_enabled():
        try:
          set_autostart(True)  # keep the command current when the script or Python has moved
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
                    ("Sync selected", lambda: run(sync, chosen())),
                    ("Pull selected (ff-only)", lambda: run(pull, chosen())),
                    ("Push selected", lambda: run(push, chosen())),
                    ("Fetch selected", lambda: run(fetch, chosen())),
                    ("Rescan folders", lambda: run(lambda r: find_repos(r, depth), [root_dir], apply_scan))):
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
  if tray:
    tray.show()
  sys.exit(app.exec())


if __name__ == "__main__":
  main()
