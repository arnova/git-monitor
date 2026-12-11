"""Qt for GitMonitor: PySide6, or PySide2 (Qt 5.15) on distributions without a PySide6 package."""
try:  # pip install pyside6
  from PySide6.QtCore import QBuffer, QByteArray, QEvent, QObject, QSize, Qt, QTimer, Signal
  from PySide6.QtGui import (QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap, QSyntaxHighlighter,
                              QTextCharFormat, QTextCursor, QTextFormat, QTextOption)
  from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox,
                                 QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                                 QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QSystemTrayIcon, QTextEdit,
                                 QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
except ImportError:  # PySide2 (Qt 5.15), for distributions without a PySide6 package (Ubuntu 24.04, Mint 22)
  from PySide2.QtCore import QBuffer, QByteArray, QEvent, QObject, QSize, Qt, QTimer, Signal
  from PySide2.QtGui import (QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap, QSyntaxHighlighter,
                              QTextCharFormat, QTextCursor, QTextFormat, QTextOption)
  from PySide2.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox,
                                 QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                                 QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QSystemTrayIcon, QTextEdit,
                                 QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
  for _cls in (QApplication, QDialog, QMenu, QMessageBox):  # PySide2 only has exec_() (a plain alias crashes)
    _cls.exec = lambda self, *args: self.exec_(*args)
