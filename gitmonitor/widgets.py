"""Small GUI pieces of GitMonitor: tray/window icons, notification text, the main window class, the signal
relay from the worker threads and the commit message box."""
from gitmonitor import APP, WINDOWS
from gitmonitor.qt import (QApplication, QColor, QEvent, QFont, QIcon, QMainWindow, QMessageBox, QObject, QPainter,
                           QPixmap, QPlainTextEdit, Qt, QTimer, Signal)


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
  row_done = Signal(object, bool)  # (new row, keep_errors) of a repo the running action is done with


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


class MessageEdit(QPlainTextEdit):
  """Commit message box; Ctrl+Enter calls submit (a button shortcut doesn't work: the text box takes the key)."""
  def __init__(self, submit):
    super().__init__()
    self.submit = submit

  def keyPressEvent(self, e):
    if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
      self.submit()
    else:
      super().keyPressEvent(e)
