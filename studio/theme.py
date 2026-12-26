from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

STYLE = """
QWidget {background:#1d1d24;color:#eeeef7;font:14px 'Microsoft JhengHei UI';}
QMainWindow,QWidget#root,QSplitter {background:#101014}
QWidget#bar,QWidget#bar QLabel {background:#25252e}
QLabel,QCheckBox {background:transparent}
QLabel#heading {font-size:16px;font-weight:bold}
QLabel#quiet {color:#aaaabb;font-size:13px}
QLabel#time {color:#d8c8ff;font:16px 'Consolas'}
QLabel#title {font-weight:bold;color:#dfceff;font-size:18px}
QLabel#icon {font:42px 'Segoe MDL2 Assets';color:#b9a0ff}
QLabel#welcome {font-size:22px;font-weight:bold;color:#fff}
QPushButton {background:transparent; border:1px solid transparent; border-radius:5px; padding:5px 9px;min-height:19px}
QPushButton:hover,QMenuBar::item:selected,QMenu::item:selected {background:#383644}
QPushButton:pressed {background:#494258}
QPushButton:checked {color:#dfceff;border-color:#685384;background:#413454;font-weight:bold}
QPushButton#primary {background:#bea5ff;color:#20152f;font-weight:bold;padding:6px 16px}
QPushButton#primary:hover {background:#d2c3ff}
QPushButton#border {background:#292931;border-color:#41414d}
QPushButton#border:hover {background:#383644}
QPushButton#link {color:#ceb4ff;padding:3px 6px}
QPushButton#tool {font:17px 'Segoe MDL2 Assets';padding:4px 5px}
QPushButton#play {font:16px 'Segoe MDL2 Assets';background:#453c56;border-radius:17px;padding:0}
QPushButton#play:hover {background:#695791}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#border:disabled,QPushButton#link:disabled {background:#21212a;color:#838394}
QLineEdit,QPlainTextEdit,QComboBox,QSpinBox {background:#14141b;border:1px solid #3b3b48;border-radius:4px;padding:6px;selection-background-color:#624496}
QLineEdit#clock {font:14px 'Consolas'; padding:5px 2px}
QPlainTextEdit {font-size:17px;padding:7px}
QPlainTextEdit:focus,QLineEdit:focus,QPushButton:focus,QComboBox:focus {border-color:#baa4fa}
QComboBox QAbstractItemView {background:#292934;selection-background-color:#493b60}
QCheckBox {spacing:9px}
QCheckBox::indicator {width:13px;height:13px;border:1px solid #69697b;border-radius:4px;background:#18181e}
QCheckBox::indicator:checked {background:#c5abff;border:2px solid #493c62;width:11px;height:11px}
QCheckBox::indicator:hover {border-color:#c5abff}
QMenuBar {background:#19191f;padding:2px}
QMenuBar::item {padding:4px 12px}
QMenu {border:1px solid #444452;padding:4px}
QMenu::item {padding:7px 32px 7px 14px}
QListWidget {border:0;outline:0;background:#1d1d24;show-decoration-selected:1}
QListWidget::item {padding:9px 6px;margin:2px 0;border-radius:5px}
QListWidget::item:hover {background:#2c2b37}
QListWidget::item:selected {background:#403454;color:#eadfff}
QTabWidget::pane {border:0;border-top:1px solid #383842}
QTabBar::tab {padding:10px 12px;border-bottom:2px solid transparent;color:#b4b3c0}
QTabBar::tab:selected {border-bottom-color:#bea5ff;color:white;font-weight:bold}
QTabBar::tab:hover {background:#2b2b38}
QSplitter::handle {background:#101014}
QSplitter::handle:hover {background:#8876ae}
QSlider::groove:horizontal {background:#50505d;height:4px;border-radius:2px}
QSlider::sub-page:horizontal {background:#bfa7ff;border-radius:2px}
QSlider::handle:horizontal {background:#d7c7ff;width:12px;margin:-4px 0;border-radius:6px}
QScrollArea {border:0}
QScrollBar:vertical {background:#17171f;width:9px}
QScrollBar::handle:vertical {background:#544f65;border-radius:4px;min-height:24px}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent}
QProgressBar {border:0;border-radius:3px;background:#34343d;text-align:center}
QProgressBar::chunk {background:#9f82ed}
QToolTip {background:#302b40;color:white;border:1px solid #645d7d;padding:5px}
QMessageBox QLabel {min-width:230px}
"""


def logo():
    pix = QPixmap(128, 128)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#7954dc"))
    p.drawRoundedRect(2, 2, 124, 124, 27, 27)
    p.setBrush(QColor("white"))
    for x, y, w in [(24, 36, 80), (24, 72, 29), (62, 72, 42)]:
        p.drawRoundedRect(x, y, w, 15, 4, 4)
    p.end()
    return QIcon(pix)


def panel(vertical=False, margin=0, space=6, name=""):
    widget = QWidget()
    widget.setObjectName(name)
    layout = (QVBoxLayout if vertical else QHBoxLayout)(widget)
    layout.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    layout.setSpacing(space)
    return widget


def add(parent, *items):
    for item in items:
        if isinstance(item, int):
            parent.layout().addStretch(item)
        elif isinstance(item, tuple):
            parent.layout().addWidget(*item)
        else:
            parent.layout().addWidget(item)
    return parent


def label(text, name="", align=None):
    q = QLabel(text)
    q.setTextFormat(Qt.PlainText)
    q.setObjectName(name)
    if align:
        q.setAlignment(align)
    return q


def button(text, fn, name="", tip=""):
    b = QPushButton(text)
    b.setObjectName(name)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    b.clicked.connect(lambda checked=False: fn())
    return b


def icon(code, fn, tip):
    b = button(chr(int(code, 16)), fn, "tool", tip)
    b.setFixedWidth(34)
    return b


def combo(items):
    q = QComboBox()
    q.addItems(items)
    return q


def slider(lo, hi, value):
    q = QSlider(Qt.Horizontal)
    q.setRange(lo, hi)
    q.setValue(value)
    return q


def rule():
    q = QFrame()
    q.setFixedHeight(1)
    q.setStyleSheet("background:#383842")
    return q
