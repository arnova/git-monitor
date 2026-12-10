"""How GitMonitor starts: as GitMonitor.exe on Windows (its own name and icon in the taskbar, Task Manager and
startup apps), its app ID, and autostart at login (Windows registry, Linux autostart entry)."""
import glob
import hashlib
import itertools
import os
import shutil
import struct
import subprocess
import sys

if os.name == "nt":
  import ctypes
  import winreg

from gitmonitor import APP, CONFIG_DIR, VERSION, WINDOWS
from gitmonitor.qt import QBuffer, QByteArray
from gitmonitor.widgets import glyph


# Start at login. Windows: value in the per-user Run key of the registry (HKEY_CURRENT_USER).
# Linux: freedesktop autostart entry, honored by GNOME, KDE, XFCE, Cinnamon, ...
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
    glyph("#3ad13a").pixmap(size, size).save(buf, "PNG")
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


def relaunch(script):
  """script = path of git-monitor.py. Windows: restart this script as GitMonitor.exe when started otherwise (eg. with python.exe), so that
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
    return subprocess.Popen([exe, script, *sys.argv[1:]], close_fds=True)
  except OSError:
    return None


def autostart_command(script):
  """Command run at login: this script with --hidden (no window, only the tray icon), and --taskbar when running
  with it now; on Windows via GitMonitor.exe, else pythonw (no console)."""
  exe = sys.executable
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


def set_autostart(on, script):
  if not WINDOWS:
    if on:
      os.makedirs(os.path.dirname(AUTOSTART_FILE), exist_ok=True)
      with open(AUTOSTART_FILE, "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\n"
                f"Name={APP}\nComment=Sync status of git repositories\n"
                f"Exec={autostart_command(script=script)}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n")
    elif os.path.exists(AUTOSTART_FILE):
      os.remove(AUTOSTART_FILE)
    return
  with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
    if on:
      winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, autostart_command(script=script))
    else:
      try:
        winreg.DeleteValue(k, APP)
      except FileNotFoundError:
        pass
