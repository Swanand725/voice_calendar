"""The A.T.L.A.S. widget: a small card in the corner of the screen that opens into the full calendar.

    pythonw -m app.widget        (hidden, like the scheduler; python -m app.widget to see errors)

Ctrl+Alt+Space opens and closes the full calendar, Ctrl+Alt+H hides and shows the corner card,
Ctrl+Alt+M lets you drag the card somewhere else. All three can be changed in data/config.json.
"""
import argparse
import json
import logging
import signal
import sys
import time
from dataclasses import asdict
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QDate, QObject, QPoint, QPropertyAnimation, QRectF, Qt, QThread, QTime, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QDateEdit, QDialog, QFormLayout, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton, QScrollArea, QSpinBox,
                               QSystemTrayIcon, QTimeEdit, QVBoxLayout, QWidget)

from . import config, singleton, storage, sync, theme, widget_data, winutil
from .executor import Assistant
from .hotkey import HotkeyListener
from .logbook import Logbook
from .models import Item
from .parser import ModelUnavailable, ask, build_system_prompt, parse

DATA_DIR = storage.DATA_FILE.parent
STATE_FILE = DATA_DIR / "widget_state.json"
LOG_FILE = DATA_DIR / "widget.log"
HOTKEY_OPEN, HOTKEY_HIDE, HOTKEY_MOVE = 1, 2, 3

log = logging.getLogger("atlas.widget")
ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


# ------------------------------------------------------------------ drawing helpers ---

def _color(hex_color: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_color)
    c.setAlphaF(alpha)
    return c


def _font(px: int, weight=QFont.Weight.Normal, spacing: float = 0.0) -> QFont:
    f = QFont(theme.FONT)
    f.setPixelSize(px)
    f.setWeight(weight)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


def _text(p: QPainter, rect: QRectF, flags, s: str) -> None:
    p.drawText(rect, int(flags), s)


def _make_tray_icon() -> QIcon:
    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(_color(theme.ACCENT), 4))
    p.setBrush(_color(theme.BG))
    p.drawEllipse(QRectF(4, 4, size - 8, size - 8))
    p.setFont(_font(32, QFont.Weight.Bold))
    p.setPen(_color(theme.ACCENT))
    _text(p, QRectF(0, 0, size, size), ALIGN_CENTER, "A")
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------------- collapsed card ---

class CollapsedCard(QWidget):
    """The little card in the corner. Clicks go straight through it to whatever is underneath."""
    moved = Signal(QPoint)

    FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
             | Qt.WindowType.WindowDoesNotAcceptFocus)

    def __init__(self, hotkey: str, opacity: float):
        super().__init__(None, self.FLAGS | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("A.T.L.A.S.")
        self.setFixedSize(*theme.CARD_SIZE)
        self.setWindowOpacity(opacity)
        self.today = date.today()
        self.lines = []
        self.hotkey_lines = widget_data.hotkey_lines(hotkey)
        self._moving = False
        self._drag = None

    def set_content(self, today: date, lines) -> None:
        self.today, self.lines = today, list(lines)
        self.update()

    def set_move_mode(self, on: bool, show: bool = True) -> None:
        self._moving = on
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, not on)
        if show:
            self.show()
        self.update()

    # dragging (only while in move mode)
    def mousePressEvent(self, e):
        if self._moving and e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._moving and self._drag is not None:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        if self._moving and self._drag is not None:
            self._drag = None
            self.moved.emit(self.pos())

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()

        p.setPen(QPen(_color("#FFFFFF", 0.10), 1))
        p.setBrush(_color(theme.BG, theme.CARD_ALPHA))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 28, 28)
        if self._moving:
            p.setPen(QPen(_color(theme.ACCENT), 2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(3, 3, w - 6, h - 6), 26, 26)

        p.setFont(_font(11, QFont.Weight.DemiBold, 2.4))
        p.setPen(_color(theme.MUTED))
        _text(p, QRectF(16, 10, 200, 18), ALIGN_LEFT, "A.T.L.A.S.")
        if self._moving:
            p.setFont(_font(11))
            p.setPen(_color(theme.ACCENT_SOFT))
            _text(p, QRectF(100, 10, w - 116, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                  "Drag me, then Ctrl+Alt+M")

        # date tile (1.5 icons)
        tile = QRectF(14, 36, 108, 108)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(theme.TILE))
        p.drawRoundedRect(tile, 22, 22)
        p.setFont(_font(12, QFont.Weight.DemiBold, 2.0))
        p.setPen(_color(theme.ACCENT))
        _text(p, QRectF(tile.left(), tile.top() + 10, tile.width(), 18), ALIGN_CENTER, self.today.strftime("%a").upper())
        p.setFont(_font(50, QFont.Weight.Bold))
        p.setPen(_color(theme.TEXT))
        _text(p, QRectF(tile.left(), tile.top() + 26, tile.width(), 58), ALIGN_CENTER, str(self.today.day))
        p.setFont(_font(12))
        p.setPen(_color(theme.MUTED))
        _text(p, QRectF(tile.left(), tile.bottom() - 28, tile.width(), 18), ALIGN_CENTER, self.today.strftime("%B"))

        # hotkey circle (a little larger than the tile)
        cx, cy, r = 198.0, 90.0, 62.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(theme.ACCENT, 0.07))
        p.drawEllipse(QRectF(cx - r - 7, cy - r - 7, 2 * (r + 7), 2 * (r + 7)))
        p.setPen(QPen(_color(theme.ACCENT), 2))
        p.setBrush(_color(theme.ACCENT, 0.10))
        p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
        p.setPen(QPen(_color(theme.ACCENT), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(cx - 6, cy - 32, 12, 22), 6, 6)                      # microphone
        p.drawArc(QRectF(cx - 12, cy - 26, 24, 22), 180 * 16, 180 * 16)
        p.drawLine(QPoint(int(cx), int(cy - 4)), QPoint(int(cx), int(cy + 4)))
        p.setFont(_font(10))
        p.setPen(_color(theme.ACCENT_SOFT))
        _text(p, QRectF(cx - 50, cy + 8, 100, 14), ALIGN_CENTER, self.hotkey_lines[0])
        _text(p, QRectF(cx - 50, cy + 22, 100, 14), ALIGN_CENTER, self.hotkey_lines[1])

        # what is due today
        p.setFont(_font(12))
        p.setPen(_color(theme.MUTED))
        _text(p, QRectF(16, 158, w - 32, 16), ALIGN_LEFT, "Due today")
        p.setFont(_font(12, QFont.Weight.Medium))
        p.setPen(_color(theme.TEXT))
        metrics = QFontMetrics(p.font())
        lines = self.lines or ["Nothing due today."]
        for n, line in enumerate(lines[:2]):
            line = metrics.elidedText(line, Qt.TextElideMode.ElideRight, w - 32)
            _text(p, QRectF(16, 176 + n * 18, w - 32, 18), ALIGN_LEFT, line)


# ------------------------------------------------------------------------- month view ---

class MonthView(QWidget):
    GAP, HEADER = 6, 26
    day_clicked = Signal(object)      # datetime.date
    event_clicked = Signal(str)       # item id
    more_clicked = Signal(object)     # datetime.date

    def __init__(self):
        super().__init__()
        self.weeks = []
        self._pill_rects = []         # [(QRectF, event_id), ...]
        self._more_rects = []         # [(QRectF, date), ...]
        self._day_rects = []          # [(QRectF, date), ...]
        self.setMouseTracking(True)

    def set_weeks(self, weeks) -> None:
        self.weeks = weeks
        self.update()

    def _hit_event(self, pos):
        for rect, eid in reversed(self._pill_rects):
            if eid and rect.contains(pos):
                return eid
        return None

    def _hit_more(self, pos):
        for rect, d in self._more_rects:
            if rect.contains(pos):
                return d
        return None

    def _hit_day(self, pos):
        for rect, d in self._day_rects:
            if rect.contains(pos):
                return d
        return None

    def mouseMoveEvent(self, e):
        pos = e.position()
        over = (self._hit_event(pos) is not None
                or self._hit_more(pos) is not None
                or self._hit_day(pos) is not None)
        self.setCursor(Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        eid = self._hit_event(pos)
        if eid:
            self.event_clicked.emit(eid)
            return
        more_day = self._hit_more(pos)
        if more_day:
            self.more_clicked.emit(more_day)
            return
        d = self._hit_day(pos)
        if d:
            self.day_clicked.emit(d)

    def paintEvent(self, _):
        self._pill_rects = []
        self._more_rects = []
        self._day_rects = []
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rows = max(len(self.weeks), 1)
        cw = (self.width() - self.GAP * 6) / 7
        ch = (self.height() - self.HEADER - self.GAP * rows) / rows

        p.setFont(_font(12, QFont.Weight.Normal, 1.0))
        p.setPen(_color(theme.MUTED))
        for i, name in enumerate(widget_data.DAY_NAMES):
            _text(p, QRectF(i * (cw + self.GAP), 0, cw, self.HEADER), ALIGN_CENTER, name)
        for r, week in enumerate(self.weeks):
            for c, cell in enumerate(week):
                rect = QRectF(c * (cw + self.GAP), self.HEADER + self.GAP + r * (ch + self.GAP), cw, ch)
                self._day_rects.append((rect, cell.day))
                self._paint_cell(p, rect, cell)

    def _paint_cell(self, p: QPainter, rect: QRectF, cell) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(theme.CELL_TODAY if cell.is_today else theme.CELL))
        p.drawRoundedRect(rect, 14, 14)

        number = QRectF(rect.left() + 8, rect.top() + 8, 24, 24)
        if cell.is_today:
            p.setBrush(_color(theme.ACCENT))
            p.drawEllipse(number)
            p.setPen(_color(theme.BG))
            p.setFont(_font(13, QFont.Weight.Bold))
            _text(p, number, ALIGN_CENTER, str(cell.day.day))
        else:
            dim = cell.is_past or not cell.in_month
            p.setPen(_color(theme.DIM if dim else theme.TEXT))
            p.setFont(_font(13, QFont.Weight.DemiBold))
            _text(p, QRectF(rect.left() + 10, rect.top() + 8, 40, 24), ALIGN_LEFT, str(cell.day.day))

        y = rect.top() + 36
        total = len(cell.events)
        for n, event in enumerate(cell.events):
            height = 36 if event.label else 22
            reserve = 18 if n < total - 1 else 0
            if y + height + reserve > rect.bottom() - 4:
                more_rect = QRectF(rect.left() + 8, y, rect.width() - 16, max(16.0, rect.bottom() - 4 - y))
                self._more_rects.append((more_rect, cell.day))
                p.setPen(_color(theme.ACCENT_SOFT))
                p.setFont(_font(11, QFont.Weight.Medium))
                _text(p, more_rect, ALIGN_LEFT, f"+{total - n} more")
                break
            pill_rect = QRectF(rect.left() + 8, y, rect.width() - 16, height)
            if event.id:
                self._pill_rects.append((pill_rect, event.id))
            self._paint_pill(p, pill_rect, event)
            y += height + 4

    @staticmethod
    def _paint_pill(p: QPainter, rect: QRectF, event) -> None:
        if event.kind == "canvas":
            fill = _color(theme.BLUE, 0.18)
            main, sub = theme.BLUE_TEXT, theme.BLUE_SUB
        elif event.kind == "outlook":
            fill = _color(theme.TEAL, 0.18)
            main, sub = theme.TEAL_TEXT, theme.TEAL_SUB
        else:
            fill = _color("#FFFFFF", 0.10)
            main, sub = theme.TEXT, theme.MUTED
        if event.done:
            fill.setAlphaF(fill.alphaF() * 0.6)
            main = sub = theme.DIM
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(rect, 8, 8)

        title_font = _font(11, QFont.Weight.Medium)
        title_font.setStrikeOut(event.done)
        p.setFont(title_font)
        p.setPen(_color(main))
        title = QFontMetrics(title_font).elidedText(event.title, Qt.TextElideMode.ElideRight, int(rect.width() - 14))
        top = rect.top() + (4 if event.label else 0)
        _text(p, QRectF(rect.left() + 7, top, rect.width() - 14, 18 if event.label else rect.height()), ALIGN_LEFT, title)
        if event.label:
            p.setFont(_font(10))
            p.setPen(_color(sub))
            _text(p, QRectF(rect.left() + 7, rect.top() + 19, rect.width() - 14, 14), ALIGN_LEFT, event.label)


# -------------------------------------------------------------------- add event popup ---

class AddEventDialog(QDialog):
    """Google Calendar-style popup card for adding an item straight to storage (no LLM)."""

    def __init__(self, initial_date: date, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.setFixedWidth(340)
        self.result_item = None
        self._build(initial_date)

    def _build(self, initial_date: date) -> None:
        self.setStyleSheet(f"""
            QDialog {{ background: transparent; }}
            QFrame#card {{ background: {theme.TILE}; border: 1px solid rgba(255,255,255,0.14); border-radius: 18px; }}
            QLabel {{ color: {theme.MUTED}; font-family: "{theme.FONT}"; font-size: 12px; }}
            QLabel#heading {{ color: {theme.TEXT}; font-size: 15px; font-weight: 700; }}
            QLabel#error {{ color: {theme.ACCENT_SOFT}; font-size: 11px; }}
            QLineEdit, QDateEdit, QTimeEdit, QSpinBox {{
                background: {theme.BG}; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.10);
                border-radius: 10px; padding: 6px 10px; font-size: 13px; font-family: "{theme.FONT}";
            }}
            QLineEdit:focus, QDateEdit:focus, QTimeEdit:focus, QSpinBox:focus {{
                border: 1px solid {theme.ACCENT};
            }}
            QTimeEdit:disabled {{ color: {theme.DIM}; }}
            QCheckBox {{ color: {theme.TEXT}; font-family: "{theme.FONT}"; font-size: 12px; spacing: 6px; }}
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("card")
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        heading = QLabel("Add Event")
        heading.setObjectName("heading")
        layout.addWidget(heading)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Title (required)")
        form.addRow("Title", self.title_edit)

        self.date_edit = QDateEdit(QDate(initial_date.year, initial_date.month, initial_date.day))
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        form.addRow("Date", self.date_edit)

        time_row = QHBoxLayout()
        time_row.setSpacing(8)
        self.all_day_check = QCheckBox("All day")
        self.all_day_check.setChecked(True)
        self.time_edit = QTimeEdit(QTime(9, 0))
        self.time_edit.setDisplayFormat("h:mm AP")
        self.time_edit.setEnabled(False)
        self.all_day_check.toggled.connect(lambda checked: self.time_edit.setEnabled(not checked))
        time_row.addWidget(self.all_day_check)
        time_row.addWidget(self.time_edit, 1)
        form.addRow("Time", time_row)

        self.location_edit = QLineEdit()
        self.location_edit.setPlaceholderText("Place or room (optional)")
        form.addRow("Place", self.location_edit)

        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("Notes (optional)")
        form.addRow("Notes", self.notes_edit)

        self.remind_spin = QSpinBox()
        self.remind_spin.setRange(0, 1440)
        self.remind_spin.setValue(30)
        self.remind_spin.setSuffix(" min before")
        form.addRow("Remind", self.remind_spin)

        layout.addLayout(form)

        self.error_label = QLabel("")
        self.error_label.setObjectName("error")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.14);"
            f" border-radius: 17px; padding: 0 18px; font-size: 13px; font-family: '{theme.FONT}'; }}"
            f" QPushButton:hover {{ background: rgba(255,255,255,0.06); }}"
        )
        cancel_btn.clicked.connect(self.reject)

        add_btn = QPushButton("Add")
        add_btn.setDefault(True)
        add_btn.setFixedHeight(34)
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.ACCENT}; color: {theme.BG}; border: none; border-radius: 17px;"
            f" padding: 0 22px; font-size: 13px; font-weight: 700; font-family: '{theme.FONT}'; }}"
            f" QPushButton:hover {{ background: {theme.ACCENT_SOFT}; }}"
        )
        add_btn.clicked.connect(self._save)

        buttons.addWidget(cancel_btn)
        buttons.addWidget(add_btn)
        layout.addLayout(buttons)

        self.title_edit.returnPressed.connect(self._save)
        self.location_edit.returnPressed.connect(self._save)
        self.notes_edit.returnPressed.connect(self._save)
        self.title_edit.setFocus()

    def place_near(self, global_pos: QPoint) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        x = max(screen.left() + 8, min(global_pos.x() + 8, screen.right() - self.width() - 8))
        y = max(screen.top() + 8, min(global_pos.y() + 8, screen.bottom() - self.height() - 8))
        self.move(x, y)

    def _save(self) -> None:
        title = self.title_edit.text().strip()
        if not title:
            self.error_label.setText("Please enter a title.")
            self.error_label.show()
            self.title_edit.setFocus()
            self.adjustSize()
            return
        d = self.date_edit.date()
        iso_date = f"{d.year():04d}-{d.month():02d}-{d.day():02d}"
        if self.all_day_check.isChecked():
            time_str = None
            reminders = []
        else:
            t = self.time_edit.time()
            time_str = f"{t.hour():02d}:{t.minute():02d}"
            mins = self.remind_spin.value()
            reminders = [mins] if mins > 0 else []
        self.result_item = Item(
            title=title,
            date=iso_date,
            time=time_str,
            reminders_min_before=reminders,
            location=self.location_edit.text().strip(),
            notes=self.notes_edit.text().strip(),
        )
        self.accept()


# ------------------------------------------------------------------ all events popup ---

class DayEventsDialog(QDialog):
    """Scrollable popup showing every task for a day when clicking '+N more'."""

    def __init__(self, day: date, items, on_toggle, on_delete, on_add, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Popup)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self.setFixedWidth(380)
        self.day = day
        self.on_toggle = on_toggle
        self.on_delete = on_delete
        self.on_add = on_add
        self._build(items)

    def _build(self, items) -> None:
        self.setStyleSheet(f"""
            QDialog {{ background: transparent; }}
            QFrame#card {{ background: {theme.TILE}; border: 1px solid rgba(255,255,255,0.14); border-radius: 18px; }}
            QLabel {{ color: {theme.TEXT}; font-family: "{theme.FONT}"; }}
            QLabel#heading {{ font-size: 15px; font-weight: 700; }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 6px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.18); border-radius: 3px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("card")
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        head_row = QHBoxLayout()
        heading = QLabel(f"{self.day:%A, %B} {self.day.day}")
        heading.setObjectName("heading")
        count = QLabel(f"{len(items)} item{'s' if len(items) != 1 else ''}")
        count.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px;")
        head_row.addWidget(heading)
        head_row.addStretch()
        head_row.addWidget(count)
        layout.addLayout(head_row)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setMaximumHeight(320)
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 4, 0)
        rows.setSpacing(6)

        day_items = sorted(items, key=lambda i: (i.time is not None, i.time or ""))
        for item in day_items:
            row_card = QFrame()
            row_card.setStyleSheet(f"background: {theme.CELL}; border-radius: 10px;")
            rl = QHBoxLayout(row_card)
            rl.setContentsMargins(10, 8, 8, 8)
            rl.setSpacing(8)

            src = getattr(item, "source", None) or "yours"
            dot_color = theme.BLUE if src == "canvas" else (theme.TEAL if src == "outlook" else theme.TEXT)
            if item.status == "done":
                dot_color = theme.DIM
            dot = QLabel("\u25CF")
            dot.setStyleSheet(f"color: {dot_color}; font-size: 10px;")
            rl.addWidget(dot)

            info = QVBoxLayout()
            info.setSpacing(1)
            title = QLabel(item.title)
            title_font = _font(12, QFont.Weight.Medium)
            title_font.setStrikeOut(item.status == "done")
            title.setFont(title_font)
            title.setWordWrap(True)
            title.setStyleSheet(f"color: {theme.DIM if item.status == 'done' else theme.TEXT};")
            when = item.time or "All day"
            meta_parts = [when]
            if getattr(item, "location", ""):
                meta_parts.append(item.location)
            meta = QLabel(" \u00B7 ".join(meta_parts))
            meta.setStyleSheet(f"color: {theme.MUTED}; font-size: 11px;")
            info.addWidget(title)
            info.addWidget(meta)
            rl.addLayout(info, 1)

            btn_style = (f"QPushButton {{ background: transparent; color: {theme.MUTED};"
                         f" border: 1px solid rgba(255,255,255,0.12); border-radius: 10px;"
                         f" padding: 3px 8px; font-size: 11px; font-family: '{theme.FONT}'; }}"
                         f" QPushButton:hover {{ color: {theme.TEXT}; border-color: {theme.ACCENT}; }}")
            toggle_btn = QPushButton("Undo" if item.status == "done" else "Done")
            toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            toggle_btn.setStyleSheet(btn_style)
            toggle_btn.clicked.connect(lambda _=False, it=item: self._do_and_close(lambda: self.on_toggle(it)))
            del_btn = QPushButton("Del")
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(btn_style)
            del_btn.clicked.connect(lambda _=False, it=item: self._do_and_close(lambda: self.on_delete(it)))
            rl.addWidget(toggle_btn)
            rl.addWidget(del_btn)
            rows.addWidget(row_card)

        rows.addStretch()
        area.setWidget(inner)
        layout.addWidget(area)

        foot = QHBoxLayout()
        add_btn = QPushButton("+ Add event")
        add_btn.setFixedHeight(32)
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.ACCENT}; color: {theme.BG}; border: none; border-radius: 16px;"
            f" padding: 0 16px; font-size: 12px; font-weight: 700; font-family: '{theme.FONT}'; }}"
            f" QPushButton:hover {{ background: {theme.ACCENT_SOFT}; }}"
        )
        add_btn.clicked.connect(lambda: self._do_and_close(lambda: self.on_add(self.day)))
        close_btn = QPushButton("Close")
        close_btn.setFixedHeight(32)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme.MUTED}; border: 1px solid rgba(255,255,255,0.14);"
            f" border-radius: 16px; padding: 0 14px; font-size: 12px; font-family: '{theme.FONT}'; }}"
            f" QPushButton:hover {{ color: {theme.TEXT}; }}"
        )
        close_btn.clicked.connect(self.reject)
        foot.addWidget(add_btn)
        foot.addStretch()
        foot.addWidget(close_btn)
        layout.addLayout(foot)

    def _do_and_close(self, fn) -> None:
        self.accept()
        fn()

    def place_near(self, global_pos: QPoint) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        x = max(screen.left() + 8, min(global_pos.x() + 8, screen.right() - self.width() - 8))
        y = max(screen.top() + 8, min(global_pos.y() + 8, screen.bottom() - self.height() - 8))
        self.move(x, y)


# ---------------------------------------------------------------------- expanded window ---

class ExpandedWindow(QWidget):
    submitted = Signal(str)       # a command typed or clicked
    month_step = Signal(int)      # -1 previous, +1 next, 0 today
    dismissed = Signal()          # Esc
    quit_requested = Signal()

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("A.T.L.A.S.")
        self._build()
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(120)

    # ---- layout
    def _build(self) -> None:
        self.setStyleSheet(f"""
            QLabel {{ color: {theme.TEXT}; font-family: "{theme.FONT}"; }}
            QPushButton {{ font-family: "{theme.FONT}"; color: {theme.TEXT}; }}
            QLineEdit {{ background: {theme.TILE}; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.08);
                         border-radius: 14px; padding: 0 14px; font-size: 13px; font-family: "{theme.FONT}"; }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 6px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.18); border-radius: 3px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(76)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(28, 0, 28, 0)
        title = QLabel("A.T.L.A.S.")
        title.setFont(_font(20, QFont.Weight.Bold, 4.0))
        hl.addWidget(title)
        hl.addStretch()
        round_button = (f"QPushButton {{ background: {theme.TILE}; border: 1px solid rgba(255,255,255,0.08);"
                        f" border-radius: 17px; font-size: 16px; }} QPushButton:hover {{ background: #272C35; }}")
        self.prev_button = QPushButton("\u2039")
        self.next_button = QPushButton("\u203A")
        for button, name, step in ((self.prev_button, "Previous month", -1), (self.next_button, "Next month", 1)):
            button.setFixedSize(34, 34)
            button.setAccessibleName(name)
            button.setStyleSheet(round_button)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, s=step: self.month_step.emit(s))
        self.month_label = QLabel("")
        self.month_label.setFont(_font(18, QFont.Weight.DemiBold))
        self.month_label.setMinimumWidth(170)
        self.month_label.setAlignment(ALIGN_CENTER)
        today_button = QPushButton("Today")
        today_button.setFixedHeight(34)
        today_button.setCursor(Qt.CursorShape.PointingHandCursor)
        today_button.setStyleSheet(f"QPushButton {{ border: 1px solid {theme.ACCENT}; border-radius: 17px; padding: 0 16px;"
                                   f" color: {theme.ACCENT}; font-size: 13px; font-weight: 600; background: transparent; }}")
        today_button.clicked.connect(lambda: self.month_step.emit(0))
        quit_button = QPushButton("Quit A.T.L.A.S.")
        quit_button.setFixedHeight(34)
        quit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        quit_button.setStyleSheet(
            f"QPushButton {{ border: 1px solid rgba(255,255,255,0.14); border-radius: 17px; padding: 0 16px;"
            f" color: {theme.MUTED}; font-size: 13px; font-weight: 600; background: transparent; margin-left: 10px; }}"
            f" QPushButton:hover {{ border-color: {theme.ACCENT}; color: {theme.ACCENT}; }}"
        )
        quit_button.clicked.connect(self.quit_requested.emit)
        for widget in (self.prev_button, self.month_label, self.next_button, today_button, quit_button):
            hl.addWidget(widget)
        root.addWidget(header)
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet("background: rgba(255,255,255,0.08);")
        root.addWidget(rule)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.month = MonthView()
        month_box = QVBoxLayout()
        month_box.setContentsMargins(28, 18, 28, 18)
        month_box.addWidget(self.month)
        body.addLayout(month_box, 1)
        body.addWidget(self._build_side())
        root.addLayout(body, 1)

    def _build_side(self) -> QWidget:
        side = QFrame()
        side.setFixedWidth(theme.SIDE_PANEL_WIDTH)
        side.setStyleSheet("QFrame#side { border-left: 1px solid rgba(255,255,255,0.08); }")
        side.setObjectName("side")
        layout = QVBoxLayout(side)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(14)

        layout.addWidget(self._caption("ASK A.T.L.A.S."))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Type what you want to do\u2026")
        self.input.setFixedHeight(44)
        self.input.setAccessibleName("Command")
        self.input.returnPressed.connect(self._submit)
        self.mic = QPushButton()
        self.mic.setFixedSize(44, 44)
        self.mic.setEnabled(False)
        self.mic.setToolTip("Voice is coming later")
        self.mic.setAccessibleName("Speak (coming later)")
        self.mic.setText("\U0001F3A4")
        self.mic.setStyleSheet(f"QPushButton {{ border: 2px solid {theme.ACCENT}; border-radius: 22px;"
                               f" background: rgba(255,107,94,0.10); font-size: 15px; }}"
                               f" QPushButton:disabled {{ color: {theme.ACCENT}; }}")
        row.addWidget(self.input, 1)
        row.addWidget(self.mic)
        layout.addLayout(row)

        self.talk_area = QScrollArea()
        self.talk_area.setWidgetResizable(True)
        self.talk_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        self.talk = QVBoxLayout(inner)
        self.talk.setContentsMargins(0, 0, 6, 0)
        self.talk.setSpacing(8)
        self.talk.addStretch()
        self.talk_area.setWidget(inner)
        layout.addWidget(self.talk_area, 1)
        self._hint = self._bubble("Try: \u201Cadd dentist next Friday at 2\u201D or \u201Cwhat\u2019s on tomorrow?\u201D", user=False, muted=True)
        self._choices = None
        self._thinking = None

        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setStyleSheet("background: rgba(255,255,255,0.08);")
        layout.addWidget(rule)
        layout.addWidget(self._caption("COMING UP"))
        self.upcoming = QVBoxLayout()
        self.upcoming.setSpacing(12)
        layout.addLayout(self.upcoming)
        return side

    @staticmethod
    def _caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setFont(_font(11, QFont.Weight.Normal, 2.2))
        label.setStyleSheet(f"color: {theme.MUTED};")
        return label

    # ---- conversation
    def _bubble(self, text: str, user: bool, muted: bool = False) -> QWidget:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setMaximumWidth(250 if user else 270)
        colour = theme.MUTED if muted else theme.TEXT
        if user:
            style = f"background: #262B33; border-radius: 14px; padding: 9px 13px; color: {colour}; font-size: 13px;"
        else:
            style = f"background: {theme.CELL_TODAY}; border-radius: 14px; padding: 10px 13px; color: {colour}; font-size: 13px;"
        label.setStyleSheet(style)
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        if user:
            row.addStretch()
        row.addWidget(label)
        if not user:
            row.addStretch()
        self.talk.insertWidget(0, container)
        QTimer.singleShot(0, lambda: self.talk_area.verticalScrollBar().setValue(0))
        return container

    def add_message(self, text: str, user: bool) -> None:
        if self._hint is not None:
            self._hint.deleteLater()
            self._hint = None
        self.clear_choices()
        self._bubble(text, user)

    def set_busy(self, busy: bool) -> None:
        self.input.setEnabled(not busy)
        if busy and self._thinking is None:
            self._thinking = self._bubble("thinking\u2026", user=False, muted=True)
        elif not busy and self._thinking is not None:
            self._thinking.deleteLater()
            self._thinking = None
        if not busy:
            self.input.setFocus()

    def show_choices(self, options) -> None:
        """options: [(label, text_to_send), ...] shown as buttons under the last reply."""
        self.clear_choices()
        if not options:
            return
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for i, (label, send) in enumerate(options):
            button = QPushButton(label)
            button.setFixedHeight(34)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if i == 0:
                style = (f"QPushButton {{ background: {theme.ACCENT}; color: {theme.BG}; border: none; border-radius: 17px;"
                         f" padding: 0 20px; font-size: 13px; font-weight: 700; }}")
            else:
                style = (f"QPushButton {{ background: transparent; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.12);"
                         f" border-radius: 17px; padding: 0 18px; font-size: 13px; }}")
            button.setStyleSheet(style)
            button.clicked.connect(lambda _=False, s=send: self.submitted.emit(s))
            row.addWidget(button)
        row.addStretch()
        self.talk.insertWidget(1, box)
        self._choices = box
        QTimer.singleShot(0, lambda: self.talk_area.verticalScrollBar().setValue(0))

    def clear_choices(self) -> None:
        if self._choices is not None:
            self._choices.deleteLater()
            self._choices = None

    def _submit(self) -> None:
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.submitted.emit(text)

    # ---- data
    def set_month(self, year: int, month: int, weeks) -> None:
        self.month_label.setText(f"{date(year, month, 1):%B %Y}")
        self.month.set_weeks(weeks)

    def set_upcoming(self, rows) -> None:
        while self.upcoming.count():
            item = self.upcoming.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not rows:
            empty = QLabel("Nothing coming up.")
            empty.setStyleSheet(f"color: {theme.MUTED}; font-size: 13px;")
            self.upcoming.addWidget(empty)
        for title, when, kind in rows:
            if kind == "canvas":
                colour = theme.BLUE
            elif kind == "outlook":
                colour = theme.TEAL
            else:
                colour = theme.TEXT
            label = QLabel(f'<span style="color:{colour}">\u25CF</span>&nbsp; <span style="font-size:13px">{_escape(title)}</span>'
                           f'<br><span style="color:{theme.MUTED}; font-size:12px">&nbsp;&nbsp;&nbsp;&nbsp;{_escape(when)}</span>')
            label.setTextFormat(Qt.TextFormat.RichText)
            self.upcoming.addWidget(label)

    # ---- window behaviour
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(_color("#FFFFFF", 0.08), 1))
        p.setBrush(_color(theme.BG))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 24, 24)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.dismissed.emit()
        elif e.key() == Qt.Key.Key_PageUp:
            self.month_step.emit(-1)
        elif e.key() == Qt.Key.Key_PageDown:
            self.month_step.emit(1)
        elif e.key() == Qt.Key.Key_Q and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.quit_requested.emit()
        else:
            super().keyPressEvent(e)

    def fit_to_screen(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        w = min(theme.EXPANDED_SIZE[0], int(screen.width() * 0.94))
        h = min(theme.EXPANDED_SIZE[1], int(screen.height() * 0.94))
        self.resize(w, h)
        self.move(screen.left() + (screen.width() - w) // 2, screen.top() + (screen.height() - h) // 2)

    def fade_in(self) -> None:
        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self.setWindowOpacity(0.0)
        self.show()
        self._fade.start()


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------- workers ---

class CommandWorker(QThread):
    done = Signal(str)

    def __init__(self, assistant, text: str):
        super().__init__()
        self.assistant, self.text = assistant, text

    def run(self) -> None:
        try:
            reply = self.assistant.handle(self.text)
        except ModelUnavailable as e:
            reply = str(e)
        except Exception:
            log.exception("A command failed: %r", self.text)
            reply = "Something went wrong. The details are in data/widget.log."
        self.done.emit(reply)


class Warmer(QThread):
    """Loads the model in the background so it is ready by the time you finish typing."""

    def __init__(self, model: str, system: str):
        super().__init__()
        self.model, self.system = model, system

    def run(self) -> None:
        try:
            ask(self.model, self.system, "what do I have today")
            log.info("Model warmed up")
        except Exception as e:
            log.info("Could not warm up the model: %s", e)


class SyncWorker(QThread):
    """Fetches configured Canvas/Outlook .ics feeds in the background."""
    done = Signal(list)

    def __init__(self, settings: dict, data_path: Path):
        super().__init__()
        self.settings, self.data_path = settings, data_path

    def run(self) -> None:
        self.done.emit(sync.sync_all(self.settings, path=self.data_path))


# -------------------------------------------------------------------------- controller ---

class Controller(QObject):
    hotkey_pressed = Signal(int)

    def __init__(self, assistant, settings: dict, data_path=storage.DATA_FILE, state_path=STATE_FILE,
                 hotkeys: bool = True, model_system=None):
        super().__init__()
        self.assistant, self.settings = assistant, settings
        self.data_path, self.state_path = Path(data_path), Path(state_path)
        self.use_hotkeys, self.model_system = hotkeys, model_system
        self.state = self._load_state()
        self.items, self._mtime = [], None
        self.view_month = (date.today().year, date.today().month)
        self.hidden_by_user = bool(self.state.get("hidden"))
        self.fullscreen = False
        self.moving = False
        self.last_model_use = 0.0
        self.worker = self.warmer = self.sync_worker = None
        self.keep_alive = config.keep_alive_seconds()

        self.card = CollapsedCard(settings["hotkey_open"], float(settings["widget_opacity"]))
        self.card.moved.connect(self._card_moved)
        self.window = ExpandedWindow()
        self.window.submitted.connect(self.submit)
        self.window.month_step.connect(self._month_step)
        self.window.dismissed.connect(self.close_window)
        self.window.quit_requested.connect(QApplication.quit)
        self.window.month.event_clicked.connect(self._on_event_clicked)
        self.window.month.more_clicked.connect(self._on_more_clicked)
        self.window.month.day_clicked.connect(self._on_day_clicked)
        self.hotkey_pressed.connect(self._on_hotkey)
        self.listener = None
        self.tray = self._build_tray()

        self.files_timer = QTimer(self, interval=1500, timeout=self.refresh)
        self.clock_timer = QTimer(self, interval=20000, timeout=lambda: self.refresh(force=True))
        self.screen_timer = QTimer(self, interval=2000, timeout=self._check_fullscreen)
        sync_min = max(1, int(settings.get("sync_interval_min", 30)))
        self.sync_timer = QTimer(self, interval=sync_min * 60_000, timeout=self.sync_feeds)

    # ---- start up
    def start(self) -> None:
        self.refresh(force=True)
        self.place_card()
        self._update_card_visibility()
        for timer in (self.files_timer, self.clock_timer, self.screen_timer):
            timer.start()
        if sync.configured_feeds(self.settings):
            self.sync_timer.start()
            QTimer.singleShot(2000, self.sync_feeds)
        if self.use_hotkeys:
            bindings = {HOTKEY_OPEN: self.settings["hotkey_open"], HOTKEY_HIDE: self.settings["hotkey_hide"],
                        HOTKEY_MOVE: self.settings["hotkey_move"]}
            self.listener = HotkeyListener(bindings, self.hotkey_pressed.emit, on_error=lambda m: log.warning(m))
            self.listener.start()
        if self.tray:
            self.tray.show()

    def stop(self) -> None:
        if self.listener:
            self.listener.stop()
        if self.tray:
            self.tray.hide()

    # ---- tray icon
    def _build_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        tray = QSystemTrayIcon(_make_tray_icon(), self)
        tray.setToolTip("A.T.L.A.S.")
        menu = QMenu()
        menu.setStyleSheet(
            f"QMenu {{ background: {theme.TILE}; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.12);"
            f" padding: 6px; font-family: '{theme.FONT}'; font-size: 12px; }}"
            f"QMenu::item {{ padding: 6px 18px; border-radius: 6px; }}"
            f"QMenu::item:selected {{ background: {theme.ACCENT}; color: {theme.BG}; }}"
        )
        act_open = QAction("Open Calendar", menu)
        act_hide = QAction("Hide Corner Card", menu)
        act_move = QAction("Move Card Mode", menu)
        act_move.setCheckable(True)
        act_sync = QAction("Sync Feeds Now", menu)
        act_quit = QAction("Quit A.T.L.A.S.", menu)
        act_open.triggered.connect(self.toggle_window)
        act_hide.triggered.connect(self.toggle_hidden)
        act_move.triggered.connect(self.toggle_move)
        act_sync.triggered.connect(self.sync_feeds)
        act_quit.triggered.connect(QApplication.quit)
        menu.addAction(act_open)
        menu.addAction(act_hide)
        menu.addAction(act_move)
        menu.addAction(act_sync)
        menu.addSeparator()
        menu.addAction(act_quit)

        def sync_labels():
            act_open.setText(f"Close Calendar\t{self.settings['hotkey_open']}" if self.window.isVisible()
                             else f"Open Calendar\t{self.settings['hotkey_open']}")
            act_hide.setText(f"Show Corner Card\t{self.settings['hotkey_hide']}" if self.hidden_by_user
                             else f"Hide Corner Card\t{self.settings['hotkey_hide']}")
            act_move.setChecked(self.moving)
            act_sync.setVisible(bool(sync.configured_feeds(self.settings)))

        menu.aboutToShow.connect(sync_labels)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self.toggle_window()
                               if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                             QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        return tray

    # ---- external .ics feed sync
    def sync_feeds(self) -> None:
        if not sync.configured_feeds(self.settings):
            return
        if self.sync_worker and self.sync_worker.isRunning():
            return
        self.sync_worker = SyncWorker(self.settings, self.data_path)
        self.sync_worker.done.connect(lambda _results: self.refresh(force=True))
        self.sync_worker.start()

    # ---- direct clicks in month view
    def _calendar_menu(self) -> QMenu:
        menu = QMenu(self.window)
        menu.setStyleSheet(
            f"QMenu {{ background: {theme.TILE}; color: {theme.TEXT}; border: 1px solid rgba(255,255,255,0.12);"
            f" padding: 6px; font-family: '{theme.FONT}'; font-size: 12px; }}"
            f"QMenu::item {{ padding: 6px 16px; border-radius: 6px; }}"
            f"QMenu::item:disabled {{ color: {theme.MUTED}; }}"
            f"QMenu::item:selected {{ background: {theme.ACCENT}; color: {theme.BG}; }}"
        )
        return menu

    def _toggle_item_status(self, item) -> None:
        new_status = "pending" if item.status == "done" else "done"
        self.assistant._backup()
        storage.update_item(item.id, path=self.data_path, status=new_status)
        self.assistant._push_undo({"op": "restore", "id": item.id, "old": {"status": item.status},
                                   "title": item.title})
        self.refresh(force=True)

    def _delete_item_direct(self, item) -> None:
        self.assistant._backup()
        if storage.delete_item(item.id, path=self.data_path):
            self.assistant._push_undo({"op": "readd", "items": [asdict(item)]})
            self.refresh(force=True)

    def _on_event_clicked(self, item_id: str) -> None:
        item = next((i for i in self.items if i.id == item_id), None)
        if not item:
            return
        menu = self._calendar_menu()
        when = item.time or "all day"
        header = menu.addAction(f"{item.title}  ({when})")
        header.setEnabled(False)
        if getattr(item, "location", ""):
            loc = menu.addAction(f"Place: {item.location}")
            loc.setEnabled(False)
        if getattr(item, "notes", ""):
            note = menu.addAction(f"Notes: {item.notes}")
            note.setEnabled(False)
        menu.addSeparator()

        toggle_label = "Mark pending" if item.status == "done" else "Mark done"
        toggle_act = menu.addAction(toggle_label)
        delete_act = menu.addAction("Delete")

        chosen = menu.exec(QCursor.pos())
        if chosen == toggle_act:
            self._toggle_item_status(item)
        elif chosen == delete_act:
            self._delete_item_direct(item)

    def _on_more_clicked(self, day: date) -> None:
        day_items = [i for i in self.items if i.date == day.isoformat()]
        dialog = DayEventsDialog(
            day, day_items,
            on_toggle=self._toggle_item_status,
            on_delete=self._delete_item_direct,
            on_add=self._on_day_clicked,
            parent=self.window,
        )
        dialog.place_near(QCursor.pos())
        dialog.exec()

    def _on_day_clicked(self, day: date) -> None:
        dialog = AddEventDialog(day, parent=self.window)
        dialog.place_near(QCursor.pos())
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result_item is not None:
            item = dialog.result_item
            self.assistant._backup()
            storage.add_item(item, path=self.data_path)
            self.assistant._push_undo({"op": "remove", "id": item.id, "title": item.title})
            self.refresh(force=True)

    # ---- state file
    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(self.state), encoding="utf-8")
        except OSError:
            log.exception("Could not save the widget state")

    # ---- data
    def refresh(self, force: bool = False) -> None:
        try:
            mtime = self.data_path.stat().st_mtime if self.data_path.exists() else None
        except OSError:
            mtime = None
        if force or mtime != self._mtime:
            self._mtime = mtime
            try:
                self.items = storage.list_items(path=self.data_path)
            except Exception:
                log.exception("Could not read the calendar")
                return
            force = True
        if force:
            now = datetime.now()
            lines = widget_data.card_lines(widget_data.due_today_lines(self.items, now.date()))
            self.card.set_content(now.date(), lines)
            self._refresh_window(now)

    def _refresh_window(self, now: datetime) -> None:
        year, month = self.view_month
        self.window.set_month(year, month, widget_data.month_weeks(self.items, year, month, now.date()))
        self.window.set_upcoming(widget_data.coming_up(self.items, now))

    def _month_step(self, step: int) -> None:
        if step == 0:
            today = date.today()
            self.view_month = (today.year, today.month)
        else:
            year, month = self.view_month
            month += step
            year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
            self.view_month = (year, month)
        self._refresh_window(datetime.now())

    # ---- the corner card
    def place_card(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        w, h = self.card.width(), self.card.height()
        if "x" in self.state and "y" in self.state:
            x, y = int(self.state["x"]), int(self.state["y"])
        else:
            m, corner = int(self.settings["widget_margin"]), self.settings["widget_corner"]
            x = screen.left() + m if "left" in corner else screen.right() - w - m + 1
            y = screen.top() + m if "top" in corner else screen.bottom() - h - m + 1
        x = max(screen.left(), min(x, screen.right() - w + 1))        # never off the screen
        y = max(screen.top(), min(y, screen.bottom() - h + 1))
        self.card.move(x, y)

    def _should_show_card(self) -> bool:
        return self.moving or not (self.window.isVisible() or self.hidden_by_user or self.fullscreen)

    def _update_card_visibility(self) -> None:
        show = self._should_show_card()
        if show and not self.card.isVisible():
            self.card.show()
        elif not show and self.card.isVisible():
            self.card.hide()

    def _check_fullscreen(self) -> None:
        full = winutil.foreground_is_fullscreen()
        if full != self.fullscreen:
            self.fullscreen = full
            self._update_card_visibility()

    def _card_moved(self, pos: QPoint) -> None:
        self.state.update(x=pos.x(), y=pos.y())
        self._save_state()

    # ---- hotkeys
    def _on_hotkey(self, ident: int) -> None:
        if ident == HOTKEY_OPEN:
            self.toggle_window()
        elif ident == HOTKEY_HIDE:
            self.toggle_hidden()
        elif ident == HOTKEY_MOVE:
            self.toggle_move()

    def toggle_window(self) -> None:
        self.close_window() if self.window.isVisible() else self.open_window()

    def open_window(self) -> None:
        today = date.today()
        self.view_month = (today.year, today.month)
        self.refresh(force=True)
        self.window.fit_to_screen()
        self.window.fade_in()
        self.window.raise_()
        self.window.activateWindow()
        winutil.force_foreground(int(self.window.winId()))
        self.window.input.setFocus()
        self._update_card_visibility()
        self._maybe_warm()

    def close_window(self) -> None:
        self.window.hide()
        self._update_card_visibility()

    def toggle_hidden(self) -> None:
        self.hidden_by_user = not self.hidden_by_user
        self.state["hidden"] = self.hidden_by_user
        self._save_state()
        self._update_card_visibility()

    def toggle_move(self) -> None:
        self.moving = not self.moving
        if self.moving and self.window.isVisible():
            self.close_window()
        self.card.set_move_mode(self.moving, show=self._should_show_card())
        self._update_card_visibility()

    # ---- commands
    def _maybe_warm(self) -> None:
        if not self.model_system or (self.warmer and self.warmer.isRunning()):
            return
        if time.monotonic() - self.last_model_use > self.keep_alive:
            self.warmer = Warmer(self.settings["model"], self.model_system)
            self.warmer.finished.connect(lambda: setattr(self, "last_model_use", time.monotonic()))
            self.warmer.start()

    def submit(self, text: str) -> None:
        if self.worker and self.worker.isRunning():
            return
        self.window.add_message(text, user=True)
        self.window.set_busy(True)
        self.worker = CommandWorker(self.assistant, text)
        self.worker.done.connect(self._on_reply)
        self.worker.start()

    def _on_reply(self, reply: str) -> None:
        self.last_model_use = time.monotonic()
        self.window.set_busy(False)
        if reply:
            self.window.add_message(reply, user=False)
        pending = getattr(self.assistant, "pending", None)
        if pending and pending.get("kind") == "confirm":
            self.window.show_choices([("Yes", "yes"), ("No", "no")])
        elif pending and pending.get("kind") == "choose":
            options = [(str(n), str(n)) for n in range(1, len(pending["items"]) + 1)]
            self.window.show_choices(options + [("Cancel", "no")])
        self.refresh(force=True)


# ------------------------------------------------------------------------------ main ---

def setup_logging(path=LOG_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=200_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    if sys.stderr is not None:
        log.addHandler(logging.StreamHandler())


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="A.T.L.A.S. corner widget")
    ap.add_argument("--no-hotkeys", action="store_true", help="don't register the global hotkeys")
    args = ap.parse_args(argv)

    setup_logging()
    lock = singleton.acquire(singleton.WIDGET_PORT)
    if lock is None:
        log.info("The widget is already running; this copy will exit.")
        return

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("A.T.L.A.S.")
    signal.signal(signal.SIGINT, lambda *_: app.quit())

    settings = config.load()
    system = build_system_prompt()

    def parse_fn(phrase, today):
        return parse(phrase, today, model=settings["model"], system=system)

    assistant = Assistant(parse_fn, logbook=Logbook(DATA_DIR / "command_log.jsonl"))
    controller = Controller(assistant, settings, hotkeys=not args.no_hotkeys, model_system=system)
    controller.start()
    log.info("Widget started")
    code = app.exec()
    controller.stop()
    sys.exit(code)


if __name__ == "__main__":
    main()
