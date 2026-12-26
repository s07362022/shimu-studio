from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)
from PySide6.QtMultimedia import QVideoSink
from PySide6.QtWidgets import QSizePolicy, QWidget

from .document import lines


class Monitor(QWidget):
    clicked = Signal()
    frameReady = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self.receive)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(215, 138)
        self.setToolTip("按一下播放或暫停")
        self.clear()

    def clear(self):
        self.frame = QImage()
        self.doc = None
        self.row = None
        self.pos = 0
        self.guides = True
        self.update()

    def receive(self, frame):
        if frame.isValid():
            first = self.frame.isNull()
            self.frame = frame.toImage()
            if first:
                self.frameReady.emit()
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()

    def aspect(self):
        return self.frame.width() / max(1, self.frame.height()) if not self.frame.isNull() else 16 / 9

    def show_row(self, c, row, pos):
        self.doc = c
        self.row = row
        self.pos = pos
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#09090d"))
            if self.frame.isNull():
                p.setPen(QColor("#a5a5b7"))
                p.drawText(self.rect(), Qt.AlignCenter, "正在讀取影片…" if self.doc else "")
                return
            c = self.doc
            portrait = c and c["mode"] == 1
            ratio = 9 / 16 if portrait else self.aspect()
            w = min(self.width(), self.height() * ratio)
            h = w / ratio
            dst = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
            src = QRectF(self.frame.rect())
            if portrait:
                center = src.center()
                if self.aspect() > ratio:
                    src.setWidth(src.height() * ratio)
                else:
                    src.setHeight(src.width() / ratio)
                src.moveCenter(center)
            p.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
            p.drawImage(dst, self.frame, src)
            p.setClipRect(dst)
            if portrait and self.guides:
                p.setPen(QPen(QColor(255, 255, 255, 130), 1, Qt.DashLine))
                p.drawRect(dst.adjusted(w * 0.07, h * 0.1, -w * 0.07, -h * 0.12))
            if c and self.row:
                self.captions(p, c, dst)
        finally:
            p.end()

    def captions(self, p, c, box):
        if c["animation"] == 1:
            p.setOpacity(
                max(0, min(1, (self.pos - self.row["start"]) / 130, (self.row["end"] - self.pos) / 130))
            )
        scale = box.height() / 1080
        height = box.bottom() - box.height() * c["margin"] / 100
        for text, tr in reversed(lines(c, self.row)):
            font = QFont(c["font"])
            font.setBold(True)
            font.setPixelSize(
                max(5, round(c["size"] * scale * (0.78 if c["mode"] == 1 else 1) * (0.84 if tr else 1)))
            )
            fg = QColor("#ffe19f" if tr else c["color"])
            for part in reversed(text.splitlines()):
                layout = QTextLayout(part, font)
                options = QTextOption()
                options.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
                layout.setTextOption(options)
                layout.beginLayout()
                wrapped = []
                while True:
                    line = layout.createLine()
                    if not line.isValid():
                        break
                    line.setLineWidth(box.width() * 0.88)
                    wrapped.append(line)
                layout.endLayout()
                for line in reversed(wrapped):
                    # Qt indexes text by UTF-16 code units, including emoji.
                    a = line.textStart() * 2
                    s = part.encode("utf-16-le")[a : a + line.textLength() * 2].decode("utf-16-le").strip()
                    shape = QPainterPath()
                    shape.addText(0, 0, font, s)
                    b = shape.boundingRect()
                    shape.translate(box.center().x() - b.center().x(), height - b.bottom())
                    if c["outline"]:
                        p.strokePath(
                            shape,
                            QPen(
                                QColor("#161112"),
                                max(1, scale * c["outline"] * 2),
                                Qt.SolidLine,
                                Qt.RoundCap,
                                Qt.RoundJoin,
                            ),
                        )
                    p.fillPath(shape, fg)
                    if c["animation"] == 2 and (not tr or not c["original"]):
                        progress = max(
                            0,
                            min(
                                1,
                                (self.pos - self.row["start"]) / max(1, self.row["end"] - self.row["start"]),
                            ),
                        )
                        bounds = shape.boundingRect()
                        bounds.setWidth(bounds.width() * progress)
                        p.save()
                        p.setClipRect(bounds, Qt.IntersectClip)
                        p.fillPath(shape, QColor("#63ffdc"))
                        p.restore()
                    height -= font.pixelSize() * 1.35
