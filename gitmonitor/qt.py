"""Qt for GitMonitor: the Qt classes the modules use, from the first available QT binding of PySide6, PySide2,
PyQt6 and PyQt5 (see qt_compat)."""
from gitmonitor.qt_compat import QtCore, QtGui, QtWidgets

QBuffer, QByteArray, QEvent, QObject = QtCore.QBuffer, QtCore.QByteArray, QtCore.QEvent, QtCore.QObject
QSize, Qt, QTimer, Signal = QtCore.QSize, QtCore.Qt, QtCore.QTimer, QtCore.Signal

QColor, QFont, QFontDatabase, QIcon = QtGui.QColor, QtGui.QFont, QtGui.QFontDatabase, QtGui.QIcon
QPainter, QPalette, QPixmap = QtGui.QPainter, QtGui.QPalette, QtGui.QPixmap
QSyntaxHighlighter, QTextCharFormat, QTextCursor = QtGui.QSyntaxHighlighter, QtGui.QTextCharFormat, QtGui.QTextCursor
QTextFormat, QTextOption = QtGui.QTextFormat, QtGui.QTextOption

QAbstractItemView, QApplication, QCheckBox = QtWidgets.QAbstractItemView, QtWidgets.QApplication, QtWidgets.QCheckBox
QDialog, QDialogButtonBox, QFileDialog = QtWidgets.QDialog, QtWidgets.QDialogButtonBox, QtWidgets.QFileDialog
QHBoxLayout, QLabel, QListWidget = QtWidgets.QHBoxLayout, QtWidgets.QLabel, QtWidgets.QListWidget
QListWidgetItem, QMainWindow, QMenu = QtWidgets.QListWidgetItem, QtWidgets.QMainWindow, QtWidgets.QMenu
QMessageBox, QPlainTextEdit, QPushButton = QtWidgets.QMessageBox, QtWidgets.QPlainTextEdit, QtWidgets.QPushButton
QSplitter, QSystemTrayIcon, QTextEdit = QtWidgets.QSplitter, QtWidgets.QSystemTrayIcon, QtWidgets.QTextEdit
QTreeWidget, QTreeWidgetItem = QtWidgets.QTreeWidget, QtWidgets.QTreeWidgetItem
QVBoxLayout, QWidget = QtWidgets.QVBoxLayout, QtWidgets.QWidget
