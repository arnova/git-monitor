"""GitMonitor's internal diff viewer: the uncommitted changes of a repo side by side, in Meld's colors."""
import difflib
import re

from appinfo import APP, WINDOWS
from gitops import changed_files, diff_rows, GitError, headline
from qt import (QColor, QFont, QFontDatabase, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPainter,
                QPlainTextEdit, QPushButton, QSplitter, QSyntaxHighlighter, Qt, QTextCharFormat, QTextCursor, QTextEdit,
                QTextFormat, QTextOption, QVBoxLayout, QWidget)


# Internal diff viewer, always in Meld's colors (whatever the system theme): white background, blue = lines
# replaced (darker blue = the characters that differ), green = lines added or removed
DIFF_COLORS = {"change": "#bdddff", "insert": "#d0ffa3"}
DIFF_INLINE = "#8ac2ff"
DIFF_MAP_COLORS = {"change": "#8ac2ff", "insert": "#9fdc5a"}  # stronger than DIFF_COLORS: the map bars are thin
DIFF_STYLE = ("QPlainTextEdit, QListWidget { background-color: #ffffff; color: #000000; "
              "selection-background-color: #0078d7; selection-color: #ffffff; }")
DIFF_WHITESPACE = "#b0b0b0"  # color of the space/tab markers (Show whitespace)
INLINE_MAX = 2000  # longer lines get no character-level highlighting (too slow)


class Gutter(QWidget):
  """Line-number area of a DiffPane."""
  def __init__(self, pane):
    super().__init__(pane)
    self.pane = pane

  def paintEvent(self, e):
    self.pane.paint_gutter(e)


class DiffMap(QWidget):
  """Overview strip next to the diff panes: every change as a bar at its place in the whole file, and the part
  that is visible as a rectangle. Clicking or dragging scrolls there (both panes follow)."""
  def __init__(self, pane):
    super().__init__()
    self.pane = pane
    self.chunks, self.total = [], 0
    self.setFixedWidth(14)
    self.setCursor(Qt.CursorShape.PointingHandCursor)
    self.setToolTip("Overview of the changes: click to scroll there")
    bar = pane.verticalScrollBar()
    bar.valueChanged.connect(self.update)
    bar.rangeChanged.connect(self.update)

  def set_chunks(self, chunks, total):
    """chunks = [(first row, last row, kind)], total = number of rows."""
    self.chunks, self.total = chunks, total
    self.update()

  def paintEvent(self, e):
    p = QPainter(self)
    p.fillRect(self.rect(), QColor("#f0f0f0"))
    h, w = self.height(), self.width()
    if self.total:
      for first, last, kind in self.chunks:
        top, bottom = int(first * h / self.total), int((last + 1) * h / self.total)
        p.fillRect(1, top, w - 2, max(2, bottom - top), QColor(DIFF_MAP_COLORS[kind]))  # at least 2 px: stays visible
      bar = self.pane.verticalScrollBar()
      rows = max(1, bar.maximum() + bar.pageStep())  # QPlainTextEdit scrolls per line
      top, height = int(bar.value() * h / rows), max(4, int(bar.pageStep() * h / rows))
      p.setPen(QColor("#606060"))
      p.setBrush(QColor(0, 0, 0, 30))
      p.drawRect(0, top, w - 1, min(height, h - top) - 1)
    p.end()

  def scroll_to(self, e):
    y = e.position().y() if hasattr(e, "position") else e.y()  # Qt6 / Qt5
    bar = self.pane.verticalScrollBar()
    rows = bar.maximum() + bar.pageStep()
    bar.setValue(int(y * rows / max(1, self.height()) - bar.pageStep() / 2))

  def mousePressEvent(self, e):
    if e.button() == Qt.MouseButton.LeftButton:
      self.scroll_to(e)

  def mouseMoveEvent(self, e):
    if e.buttons() & Qt.MouseButton.LeftButton:
      self.scroll_to(e)


class WhitespaceHighlighter(QSyntaxHighlighter):
  """Grays spaces and tabs, so the markers Qt draws for them (ShowTabsAndSpaces) are gray, not in the text color."""
  def __init__(self):
    super().__init__(None)
    self.fmt = QTextCharFormat()
    self.fmt.setForeground(QColor(DIFF_WHITESPACE))

  def highlightBlock(self, text):
    bmp = utf16_len(text) == len(text)  # Qt positions are in UTF-16 units: only convert when they differ
    for m in re.finditer(r"[ \t]+", text):
      start = m.start() if bmp else utf16_len(text[:m.start()])
      self.setFormat(start, len(m.group()), self.fmt)  # spaces and tabs are 1 unit each


class DiffPane(QPlainTextEdit):
  """One read-only side of the diff viewer, with line numbers: numbers[row], None for a filler row (no number)."""
  def __init__(self, font):
    super().__init__()
    self.setReadOnly(True)
    self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)  # one row per line: both sides scroll in step
    self.setFont(font)
    self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
    self.numbers = []
    self.gutter = Gutter(self)
    self.gutter_width = 0
    self.highlighter = WhitespaceHighlighter()
    self.updateRequest.connect(self.on_update_request)

  def set_show_whitespace(self, on):
    """Draw spaces as dots and tabs as arrows (the text itself is unchanged; kept across setPlainText)."""
    doc = self.document()
    opt = doc.defaultTextOption()
    flags = opt.flags()
    opt.setFlags(flags | QTextOption.Flag.ShowTabsAndSpaces if on else flags & ~QTextOption.Flag.ShowTabsAndSpaces)
    doc.setDefaultTextOption(opt)
    self.highlighter.setDocument(doc if on else None)

  def show_rows(self, texts, numbers, chunks, inline):
    """texts/numbers per row; chunks = [(first row, last row, kind)]; inline = [(row, start, end)] in characters."""
    self.numbers = numbers
    self.setPlainText("\n".join(texts))
    digits = len(str(max((n for n in numbers if n), default=1)))
    self.gutter_width = (digits + 1) * self.fontMetrics().horizontalAdvance("9") + 8
    self.setViewportMargins(self.gutter_width, 0, 0, 0)
    self.resizeEvent(None)
    doc, sels = self.document(), []

    def selection(cursor, color, full):
      sel = QTextEdit.ExtraSelection()
      fmt = QTextCharFormat()
      fmt.setBackground(QColor(color))
      if full:
        fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
      sel.cursor, sel.format = cursor, fmt
      sels.append(sel)

    for first, last, kind in chunks:  # one selection per chunk: painting cost grows with the number of selections
      cursor = QTextCursor(doc.findBlockByNumber(first))
      cursor.setPosition(doc.findBlockByNumber(last).position(), QTextCursor.MoveMode.KeepAnchor)
      selection(cursor, DIFF_COLORS[kind], True)
    for row, start, end in inline:  # after the chunks, so they're painted on top
      pos = doc.findBlockByNumber(row).position()
      cursor = QTextCursor(doc)
      cursor.setPosition(pos + start)
      cursor.setPosition(pos + end, QTextCursor.MoveMode.KeepAnchor)
      selection(cursor, DIFF_INLINE, False)
    self.setExtraSelections(sels)
    self.gutter.update()

  def resizeEvent(self, e):
    if e is not None:
      super().resizeEvent(e)
    r = self.contentsRect()
    self.gutter.setGeometry(r.left(), r.top(), self.gutter_width, r.height())

  def on_update_request(self, rect, dy):
    if dy:
      self.gutter.scroll(0, dy)
    else:
      self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

  def paint_gutter(self, e):
    p = QPainter(self.gutter)
    p.fillRect(e.rect(), QColor("#f0f0f0"))
    p.setPen(QColor("#808080"))
    p.setFont(self.font())
    block = self.firstVisibleBlock()
    top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
    height = self.fontMetrics().height()
    while block.isValid() and top <= e.rect().bottom():
      n = block.blockNumber()
      if n < len(self.numbers) and self.numbers[n] is not None:
        p.drawText(0, int(top), self.gutter_width - 6, height, Qt.AlignmentFlag.AlignRight, str(self.numbers[n]))
      top += self.blockBoundingRect(block).height()
      block = block.next()
    p.end()


def utf16_len(s):
  """Length of s in UTF-16 code units, the positions Qt counts in (characters outside the BMP count twice)."""
  return len(s.encode("utf-16-le")) // 2


def inline_ranges(a, b):
  """The character ranges that differ between replaced line a and its replacement b: ([(start, end)] in a, in b)."""
  if len(a) > INLINE_MAX or len(b) > INLINE_MAX:
    return [], []
  ra, rb = [], []
  for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
    if tag != "equal":
      if a2 > a1:
        ra.append((utf16_len(a[:a1]), utf16_len(a[:a2])))
      if b2 > b1:
        rb.append((utf16_len(b[:b1]), utf16_len(b[:b2])))
  return ra, rb


class DiffWindow(QWidget):
  """Internal diff viewer for one repo: its uncommitted changes to tracked files (staged and unstaged, against
  HEAD). Changed files on the left; the selected file side by side (HEAD | working tree) on the right."""
  windows = set()  # the open ones, so they aren't garbage collected

  def __init__(self, repo, name, show_whitespace=True):
    super().__init__(None, Qt.WindowType.Window)
    self.repo = repo
    self.files = []
    self.chunks = []  # first row of each change, for Previous/Next change
    self.chunk = -1
    self.added = self.removed = 0  # lines of the selected file, for the counts label
    self.setWindowTitle(f"{APP} - Diff - {name}")
    self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    self.setStyleSheet(DIFF_STYLE)
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    if WINDOWS:
      font = QFont("Consolas", 10)
    self.file_list = QListWidget()
    self.file_list.currentRowChanged.connect(self.show_file)
    self.left, self.right = DiffPane(font), DiffPane(font)
    self.map = DiffMap(self.left)
    for a, b in ((self.left, self.right), (self.right, self.left)):  # scroll both sides together
      a.verticalScrollBar().valueChanged.connect(b.verticalScrollBar().setValue)
      a.horizontalScrollBar().valueChanged.connect(b.horizontalScrollBar().setValue)
    self.left_name, self.right_name, self.note = QLabel(), QLabel(), QLabel()
    self.prev_btn, self.next_btn = QPushButton("Previous change"), QPushButton("Next change")
    self.prev_btn.setShortcut("Alt+Up")
    self.next_btn.setShortcut("Alt+Down")
    self.prev_btn.setToolTip("Alt+Up")
    self.next_btn.setToolTip("Alt+Down")
    self.prev_btn.clicked.connect(lambda: self.go_chunk(self.chunk - 1))
    self.next_btn.clicked.connect(lambda: self.go_chunk(self.chunk + 1))
    ws_btn = QPushButton("Show whitespace")
    ws_btn.setCheckable(True)
    ws_btn.setShortcut("Ctrl+W")
    ws_btn.setToolTip("Show spaces as dots and tabs as arrows (Ctrl+W)")
    ws_btn.toggled.connect(self.set_show_whitespace)
    ws_btn.setChecked(show_whitespace)
    self.set_show_whitespace(show_whitespace)
    refresh_btn = QPushButton("Refresh")
    refresh_btn.setShortcut("F5")
    refresh_btn.setToolTip("Read the changes again (F5)")
    refresh_btn.clicked.connect(self.reload)
    buttons = QHBoxLayout()
    buttons.addWidget(QLabel(repo))
    buttons.addStretch()
    self.counts = QLabel()
    self.counts.setStyleSheet("QLabel { background-color: #e8f0fe; color: #000000; border: 1px solid #a8c0e8; "
                              "border-radius: 4px; padding: 2px 8px; }")
    self.counts.setToolTip("The selected change, and the lines added (+) and removed (−) in this file;\n"
                           "a replaced line counts as one of each")
    buttons.addWidget(self.counts)
    buttons.addSpacing(12)
    for b in (self.prev_btn, self.next_btn, ws_btn, refresh_btn):
      buttons.addWidget(b)
    names = QHBoxLayout()
    names.addWidget(self.left_name, 1)
    names.addWidget(self.right_name, 1)
    panes = QSplitter()
    panes.addWidget(self.left)
    panes.addWidget(self.right)
    side = QWidget()
    side_layout = QVBoxLayout(side)
    side_layout.setContentsMargins(0, 0, 0, 0)
    side_layout.addLayout(names)
    side_layout.addWidget(self.note)
    panes_row = QHBoxLayout()
    panes_row.setSpacing(2)
    panes_row.addWidget(panes, 1)
    panes_row.addWidget(self.map)
    side_layout.addLayout(panes_row, 1)
    split = QSplitter()
    split.addWidget(self.file_list)
    split.addWidget(side)
    split.setStretchFactor(1, 1)
    split.setSizes([250, 1150])
    layout = QVBoxLayout(self)
    layout.addLayout(buttons)
    layout.addWidget(split, 1)
    self.resize(1400, 850)
    DiffWindow.windows.add(self)
    self.reload()

  def set_show_whitespace(self, on):
    for pane in (self.left, self.right):
      pane.set_show_whitespace(on)

  def closeEvent(self, e):
    DiffWindow.windows.discard(self)
    super().closeEvent(e)

  def reload(self):
    """(Re)read the changed files; keeps the selected file when it is still changed."""
    current = self.file_list.currentItem().text() if self.file_list.currentItem() else None
    try:
      self.files = changed_files(self.repo)
    except GitError as e:
      self.files = []
      self.file_list.clear()
      self.show_file(-1, headline(str(e)))
      return
    self.file_list.blockSignals(True)
    self.file_list.clear()
    for status, old, new in self.files:
      it = QListWidgetItem(f"{status}  {old} -> {new}" if old != new else f"{status}  {new}")
      it.setForeground(QColor({"A": "#007000", "D": "#c00000"}.get(status, "#000000")))
      it.setToolTip({"M": "Modified", "A": "Added", "D": "Deleted", "R": "Renamed", "C": "Copied",
                     "T": "Type changed"}.get(status, status))
      self.file_list.addItem(it)
    self.file_list.blockSignals(False)
    texts = [self.file_list.item(i).text() for i in range(self.file_list.count())]
    row = texts.index(current) if current in texts else 0 if texts else -1
    self.file_list.setCurrentRow(row)
    self.show_file(row, "" if texts else "No uncommitted changes to tracked files")

  def show_file(self, row, note=""):
    rows = []
    if 0 <= row < len(self.files):
      status, old, new = self.files[row]
      self.left_name.setText("HEAD: " + ("(new file)" if status == "A" else old))
      self.right_name.setText("Working tree: " + ("(deleted)" if status == "D" else new))
      try:
        rows, note = diff_rows(self.repo, old, new)
      except GitError as e:
        note = headline(str(e))
    else:
      self.left_name.setText("")
      self.right_name.setText("")
    self.note.setText(note)
    self.note.setVisible(bool(note))
    chunks, inline_left, inline_right = [], [], []
    self.added = sum(1 for kind, ln, lt, rn, rt in rows if kind != "same" and rn is not None)
    self.removed = sum(1 for kind, ln, lt, rn, rt in rows if kind != "same" and ln is not None)
    for i, (kind, ln, lt, rn, rt) in enumerate(rows):
      if kind == "same":
        continue
      if chunks and chunks[-1][1] == i - 1 and chunks[-1][2] == kind:
        chunks[-1][1] = i
      else:
        chunks.append([i, i, kind])
      if kind == "change" and ln is not None and rn is not None:
        ra, rb = inline_ranges(lt, rt)
        inline_left += [(i, s, e) for s, e in ra]
        inline_right += [(i, s, e) for s, e in rb]
    self.left.show_rows([r[2] for r in rows], [r[1] for r in rows], chunks, inline_left)
    self.right.show_rows([r[4] for r in rows], [r[3] for r in rows], chunks, inline_right)
    self.map.set_chunks(chunks, len(rows))
    self.chunks = [c[0] for c in chunks]
    self.chunk = -1
    self.go_chunk(0)

  def showEvent(self, e):
    super().showEvent(e)
    self.go_chunk(self.chunk)  # the first change was scrolled to before the window had its real height

  def go_chunk(self, n):
    """Scroll change n (index into self.chunks) to a third of the window height."""
    if 0 <= n < len(self.chunks):
      self.chunk = n
      visible = self.left.viewport().height() // max(1, self.left.fontMetrics().height())
      self.left.verticalScrollBar().setValue(max(0, self.chunks[n] - visible // 3))
    self.prev_btn.setEnabled(self.chunk > 0)
    self.next_btn.setEnabled(self.chunk < len(self.chunks) - 1)
    n = len(self.chunks)
    self.counts.setText(f"Change {self.chunk + 1} of {n}, <b style='color:#1a7f1a'>+{self.added}</b> "
                        f"<b style='color:#c02020'>−{self.removed}</b> lines" if n else "")
    self.counts.setVisible(bool(n))
