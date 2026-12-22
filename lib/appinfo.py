"""GitMonitor's name, version, platform and settings folder (used by git-monitor.py and the modules in lib/)."""
import os

APP = "GitMonitor"
VERSION = "1.04"
WINDOWS = os.name == "nt"

# Settings folder: %APPDATA% on Windows, $XDG_CONFIG_HOME (normally ~/.config) elsewhere
CONFIG_DIR = (os.environ.get("APPDATA") if os.name == "nt" else None) or \
             os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
