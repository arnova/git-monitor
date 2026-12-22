""" QT Compatibility Module: imports the first available QT binding of PySide6, PySide2, PyQt6 and PyQt5.
    Import all QT classes via this module (from qt_compat import QtCore, QtWidgets, ...). With PyQt,
    QtCore.Signal/Slot are aliases of pyqtSignal/pyqtSlot. The .ui loader module is QtUiTools (PySide) or
    uic (PyQt), the other one is None; both are None when it's not installed (only qt_ui_loader needs it) """
# (C) Copyright 2026 Arno van Amersfoort
#
# Written by        : Arno van Amersfoort
# Dependencies      : PySide6, PySide2, PyQt6 or PyQt5
# Python Version    : 3
# Initial date      : December 7, 2026
# Last Modified     : December 22, 2026

__all__ = ["QtCore", "QtGui", "QtWidgets", "QtUiTools", "uic", "QT_BINDING"]

import importlib.util

# Only a missing binding falls back to the next one, a missing sub-module of the chosen binding is an error
QT_BINDING = next((name for name in ("PySide6", "PySide2", "PyQt6", "PyQt5") if importlib.util.find_spec(name=name) is not None), None)

QtUiTools = None
uic = None

if QT_BINDING is None:
  raise ImportError("No QT binding found, install PySide6, PySide2, PyQt6 or PyQt5 (eg. pip install pyside6)")

# The .ui loader module (QtUiTools/uic) is optional: a missing one only gives an error in qt_ui_loader, so programs
# without .ui files don't need it (it's a separate distribution package on Linux)
if QT_BINDING == "PySide6":
  from PySide6 import QtCore, QtGui, QtWidgets
  try:
    from PySide6 import QtUiTools
  except ImportError:
    pass
elif QT_BINDING == "PySide2":
  from PySide2 import QtCore, QtGui, QtWidgets
  try:
    from PySide2 import QtUiTools
  except ImportError:
    pass
elif QT_BINDING == "PyQt6":
  from PyQt6 import QtCore, QtGui, QtWidgets
  try:
    from PyQt6 import uic
  except ImportError:
    pass
else:
  from PyQt5 import QtCore, QtGui, QtWidgets
  try:
    from PyQt5 import uic
  except ImportError:
    pass

if QT_BINDING.startswith("PyQt"):
  # PySide-style names for PyQt's signal/slot classes
  QtCore.Signal = QtCore.pyqtSignal
  QtCore.Slot = QtCore.pyqtSlot

if QT_BINDING in ("PySide2", "PyQt5"):
  # Qt5 bindings may only provide exec_() (exec was a Python 2 keyword); add PySide6-style exec() aliases
  for _cls in (QtCore.QCoreApplication, QtWidgets.QDialog, QtWidgets.QMenu):
    if not hasattr(_cls, "exec"):
      # A wrapper, not a plain alias: a plain alias of exec_ crashes on PySide2, and the wrapper also
      # calls the subclass's own exec_() (eg. QMessageBox.exec_() instead of QDialog.exec_())
      setattr(_cls, "exec", lambda self, *args, **kwargs: self.exec_(*args, **kwargs))
