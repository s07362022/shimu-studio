"""Studio's millisecond timeline. The editor owns edits and playback."""

from math import ceil, floor, log10
from pathlib import Path

from PySide6.QtCore import QPoint, QProcess, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import QScrollBar, QWidget

_FFMPEG = Path(__file__).resolve().parents[1] / "ffmpeg.exe"
_MAGNITUDE = bytes(min(n, 256 - n) for n in range(256))
_TRACKS = [
    ("T1", "原文", "#bea7ff"),
    ("T2", "譯文", "#54cee4"),
    ("V1", "影片", "#86aafb"),
    ("A1", "原音", "#4dddbb"),
]


class Timeline(QWidget):
    seek = Signal(int)
    selected = Signal(int)
    trimmed = Signal(int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(155)
        self.setMouseTracking(True)
        self._rows = []
        self._selected = -1
        self._active = [True] * 4
        self._position = self._duration = self._zoom = 0
        self._span = 1
        self._drag = None
        self._path = ""
        self._images = {}
        self._peaks = bytearray()
        self._wave = None
        self._audio_args = []
        self._audio_label = "原音"
        self._pending = set()
        self._thumb = None
        self._background = None
        self._preview_timer = QTimer(self, singleShot=True, interval=250)
        self._preview_timer.timeout.connect(self._redraw)
        self._refresh = QTimer(self, singleShot=True, interval=150)
        self._refresh.timeout.connect(self._request_thumbnail)
        self._bar = QScrollBar(Qt.Horizontal, self)
        self._bar.setStyleSheet("""
            QScrollBar:horizontal{background:#15151c;border:none}
            QScrollBar::handle:horizontal{background:#646076;border-radius:4px;min-width:25px}
            QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{width:0}
            QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal{background:transparent}
        """)
        self._bar.hide()
        self._bar.valueChanged.connect(self._invalidate)

    def sizeHint(self):
        return QSize(900, 230)

    def set_media(self, path: str, duration: int):
        self.shutdown()
        self._images.clear()
        self._peaks.clear()
        self._path = path
        self._duration = max(0, duration)
        self._position = 0
        self._drag = None
        self._bar.setValue(0)
        self._layout()
        if path and duration > 0 and _FFMPEG.exists():
            self._start_audio()

    def set_rows(self, rows: list[dict], selected: int):
        self._rows = rows
        self._selected = selected
        self._layout()

    def set_tracks(self, original: bool, translated: bool, audio: bool):
        self._active = [original, translated, True, audio]
        self._redraw()

    def set_mix(self, title, args):
        if title == self._audio_label and args == self._audio_args:
            return
        self._audio_label, self._audio_args = title, args
        if self._wave in self._pending:
            self._wave.kill()
            self._wave.waitForFinished(500)
        self._peaks.clear()
        if self._path and self._duration and _FFMPEG.exists():
            self._start_audio()
        self._redraw()

    def set_position(self, ms: int):
        self._position = min(max(ms, 0), self._total())
        offset = self._position - self._bar.value()
        if self._drag is None and (offset < 0 or offset >= self._span):
            self._bar.setValue(self._position - self._span // 5)
        self.update()

    def set_zoom(self, value: int):
        self._zoom = min(100, max(value, 0))
        self._layout()
        self._bar.setValue(self._position - self._span // 2)

    def _total(self):
        return self._duration or getattr(self, "_row_end", 0) or 15000

    def _layout(self):
        self._row_end = max((r["end"] for r in self._rows), default=0)
        total = self._total()
        self._left = min(158, max(94, self.width() // 8))
        self._width = max(1, self.width() - self._left - 22)
        # Log scale keeps both a full film and subsecond edits reachable.
        shortest = min(total, max(500, self._width))
        self._span = round(total * (shortest / total) ** (self._zoom / 100))
        self._bar.setRange(0, total - self._span)
        self._bar.setPageStep(self._span)
        self._bar.setSingleStep(max(1, self._span // 10))
        self._bar.setGeometry(self._left, self.height() - 10, self._width, 9)
        self._bar.setVisible(self._span < total)
        height = self.height() - (12 if self._span < total else 0)
        self._y = [round(height * n / 236) for n in (0, 40, 86, 132, 190, 236)]
        self._invalidate()

    def _redraw(self):
        self._background = None
        self._preview_timer.stop()
        self.update()

    def _invalidate(self):
        self._redraw()
        if self._path and self._duration:
            self._refresh.start()

    def resizeEvent(self, event):
        self._layout()

    def _x(self, ms):
        return self._left + round((ms - self._bar.value()) * self._width / self._span)

    def _ms(self, x):
        ms = self._bar.value() + round((x - self._left) * self._span / self._width)
        return min(self._total(), max(0, ms))

    def wheelEvent(self, event):
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta()
        if self._bar.maximum():
            self._bar.setValue(self._bar.value() - round((delta.x() or delta.y()) * self._span / self._width))
            event.accept()
        else:
            event.ignore()

    def _hit(self, x, y):
        if not self._left <= x < self._left + self._width or not self._y[1] <= y < self._y[3]:
            return -1, ""
        # Later cues are painted on top of earlier overlapping cues.
        for index in reversed(range(len(self._rows))):
            row = self._rows[index]
            left, right = self._x(row["start"]), self._x(row["end"])
            if left <= x < right:
                margin = min(7, (right - left) // 3)
                edge = "start" if x - left < margin else "end" if right - x <= margin else ""
                return index, edge
        return -1, ""

    def mousePressEvent(self, event):
        x, y = event.position().toPoint().toTuple()
        if event.button() != Qt.LeftButton or not self._left <= x < self._left + self._width:
            return
        index, edge = self._hit(x, y)
        if index >= 0:
            if edge:
                row = self._rows[index]
                self._drag = (index, edge, x, row["start"], row["end"])
                self._preview = row["start"], row["end"]
            self.selected.emit(index)
        else:
            self._drag = "seek"
            self.seek.emit(self._ms(x))

    def mouseMoveEvent(self, event):
        x, y = event.position().toPoint().toTuple()
        if self._drag == "seek":
            self.seek.emit(self._ms(x))
        elif self._drag:
            _, edge, origin, start, end = self._drag
            delta = round((x - origin) * self._span / self._width)
            if edge == "start":
                start = max(0, min(start + delta, end - 1))
            else:
                end = min(self._total(), max(end + delta, start + 1))
            self._preview = start, end
            self._redraw()
        else:
            index, edge = self._hit(x, y)
            self.setCursor(
                Qt.SizeHorCursor if edge else Qt.PointingHandCursor if index >= 0 else Qt.ArrowCursor
            )

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        drag = self._drag
        if drag and drag != "seek":
            self.mouseMoveEvent(event)
            self._drag = None
            if self._preview != drag[3:]:
                self.trimmed.emit(drag[0], *self._preview)
            self._redraw()
        self._drag = None

    def _run(self, options, output, consume):
        process = QProcess(self)
        self._pending.add(process)
        process.setStandardErrorFile(QProcess.nullDevice())

        def read():
            if process in self._pending:
                consume(bytes(process.readAllStandardOutput()))

        def done():
            if process not in self._pending:
                return
            read()
            self._pending.remove(process)
            process.deleteLater()
            if process is self._thumb:
                self._thumb = None
                if process.exitCode() == 0 and not self._refresh.isActive():
                    self._request_thumbnail()

        process.readyReadStandardOutput.connect(read)
        process.finished.connect(done)
        process.errorOccurred.connect(done)
        process.start(
            str(_FFMPEG),
            [
                "-nostdin",
                "-loglevel",
                "error",
                "-threads",
                "2",
                *options,
                "-i",
                self._path,
                *output,
                "pipe:1",
            ],
        )
        return process

    def shutdown(self):
        self._refresh.stop()
        self._preview_timer.stop()
        self._path = ""
        self._thumb = None
        for process in tuple(self._pending):
            self._pending.remove(process)
            process.kill()
            process.waitForFinished(500)
            process.deleteLater()

    def _start_audio(self):
        # Keep at most one byte per 10 ms. Never buffer a full PCM stream.
        tail = bytearray()

        def consume(data):
            tail.extend(data.translate(_MAGNITUDE))
            count = len(tail) // 80 * 80
            self._peaks.extend(max(tail[i : i + 80]) for i in range(0, count, 80))
            del tail[:count]
            if count and not self._preview_timer.isActive():
                self._preview_timer.start()

        self._wave = self._run([], [*self._audio_args, "-vn", "-ac", "1", "-ar", "8000", "-f", "s8"], consume)

    def _tiles(self):
        step = max(1, round(self._span * 70 / self._width))
        start = self._bar.value()
        for t in range(start // step * step, min(self._total(), start + self._span), step):
            yield t, self._x(t), self._x(t + step)

    def _request_thumbnail(self):
        # Seek only to visible tiles, even on very long media.
        if self._thumb or not self._path or not _FFMPEG.exists():
            return
        for t, _, _ in self._tiles():
            if t not in self._images:
                break
        else:
            return
        if len(self._images) >= 160:
            del self._images[next(iter(self._images))]
        self._images[t] = None
        pixels = bytearray()

        def consume(data):
            pixels.extend(data)
            if data and len(pixels) == 144 * 100 * 3:
                self._images[t] = QImage(pixels, 144, 100, QImage.Format_RGB888).copy()
                if not self._preview_timer.isActive():
                    self._preview_timer.start()

        self._thumb = self._run(
            ["-ss", str(t / 1000)],
            [
                "-an",
                "-frames:v",
                "1",
                "-vf",
                "scale=144:100:force_original_aspect_ratio=increase,crop=144:100",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
            ],
            consume,
        )

    def _render_background(self, ratio):
        surface = QPixmap(ceil(self.width() * ratio), ceil(self.height() * ratio))
        surface.setDevicePixelRatio(ratio)
        with QPainter(surface) as p:
            p.fillRect(self.rect(), QColor("#1d1d24"))
            p.setRenderHint(QPainter.Antialiasing)
            font = QFont(self.font())
            font.setPixelSize(14 if self.height() >= 200 else 12)
            p.setFont(font)
            p.setPen(QColor("#35343d"))
            p.drawLine(self._left - 10, 0, self._left - 10, self._y[-1])
            for i, (code, label, color) in enumerate(_TRACKS):
                y, height = self._y[i + 1], self._y[i + 2] - self._y[i + 1]
                p.setPen(QColor("#35343d"))
                p.drawLine(0, y, self.width(), y)
                p.setOpacity(1 if self._active[i] else 0.38)
                p.setPen(QColor(color))
                p.drawText(QRect(14, y, 28, height), Qt.AlignVCenter, code)
                p.setPen(QColor("#f1f0fa"))
                p.drawText(
                    QRect(48, y, self._left - 49, height),
                    Qt.AlignVCenter,
                    self._audio_label if code == "A1" else label,
                )
                p.setOpacity(1)
            p.save()
            p.setClipRect(self._left, 0, self._width, self._y[-1])
            self._draw_media(p)
            self._draw_captions(p)
            p.restore()
            self._draw_ruler(p)
        return surface

    def paintEvent(self, event):
        # The playhead moves every frame. Decode progress and edits redraw the tracks.
        ratio = self.devicePixelRatioF()
        if self._background is None or self._background.devicePixelRatio() != ratio:
            self._background = self._render_background(ratio)
        with QPainter(self) as p:
            p.drawPixmap(0, 0, self._background)
            p.setRenderHint(QPainter.Antialiasing)
            x = self._x(self._position)
            if self._left <= x <= self._left + self._width:
                p.setPen(QPen(QColor("#ff896f"), 2))
                p.drawLine(x, 6, x, self._y[-1] - 2)
                p.setBrush(QColor("#ff896f"))
                p.setPen(Qt.NoPen)
                p.drawPolygon(
                    QPolygon(
                        [
                            QPoint(x - 6, 4),
                            QPoint(x + 6, 4),
                            QPoint(x + 6, 11),
                            QPoint(x, 17),
                            QPoint(x - 6, 11),
                        ]
                    )
                )

    def _draw_ruler(self, p):
        font = QFont("Consolas")
        font.setPixelSize(12)
        p.setFont(font)
        start = self._bar.value()
        ideal = 185 * self._span / self._width
        factor = 10 ** floor(log10(ideal))
        step = max(1, next(n * factor for n in (1, 2, 3, 5, 10) if n * factor >= ideal))
        minor = max(1, step // 10)
        y = self._y[1] - 6
        for t in range(ceil(start / minor) * minor, start + self._span + 1, minor):
            x = self._x(t)
            p.setPen(QColor("#373641"))
            p.drawLine(x, y - (10 if t % step == 0 else 5), x, y)
            if t % step:
                continue
            seconds, ms = divmod(t, 1000)
            label = f"{seconds // 60:02}:{seconds % 60:02}"
            if step < 1000:
                label += f".{ms:03}"
            width = p.fontMetrics().horizontalAdvance(label)
            x = max(self._left, min(x - width // 2, self._left + self._width - width))
            p.setPen(QColor("#b0b4ca"))
            p.drawText(x, min(18, y - 8), label)

    def _draw_captions(self, p):
        # Multiple cues can occupy exactly the same pixel in a long film.
        painted_columns = set()
        for i, row in enumerate(self._rows):
            a, b = row["start"], row["end"]
            if self._drag and self._drag != "seek" and self._drag[0] == i:
                a, b = self._preview
            left, right = self._x(a), self._x(b)
            if right <= self._left or left >= self._left + self._width:
                continue
            if right - left <= 1:
                if left in painted_columns and i != self._selected:
                    continue
                painted_columns.add(left)
            left = max(self._left - 3, left)
            right = min(self._left + self._width + 3, right)
            gap = 2 if right - left > 8 else 0
            for j, key in enumerate(("text", "tr")):
                y = self._y[j + 1]
                rect = QRect(left + gap, y + 4, max(1, right - left - 2 * gap), self._y[j + 2] - y - 8)
                highlight = i == self._selected and j == 0
                p.setOpacity(1 if self._active[j] else 0.35)
                p.setBrush(QColor("#bba5fc" if highlight else ("#433856", "#1f4553")[j]))
                p.setPen(QColor("#dbceff") if highlight else Qt.NoPen)
                p.drawRoundedRect(rect, 4, 4)
                if rect.width() > 24:
                    text = " ".join((row.get(key) or "").splitlines())
                    text = p.fontMetrics().elidedText(text, Qt.ElideRight, rect.width() - 16)
                    p.setPen(QColor("#191524" if highlight else "#f2f1ff"))
                    p.drawText(rect.adjusted(10, 0, -4, 0), Qt.AlignVCenter, text)
        p.setOpacity(1)

    def _draw_media(self, p):
        top, bottom = self._y[3] + 4, self._y[4] - 4
        if self._path:
            p.fillRect(self._left, top, self._width, bottom - top, QColor("#292a35"))
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            for t, left, right in self._tiles():
                image = self._images.get(t)
                if image:
                    p.drawImage(QRect(left, top, right - left - 1, bottom - top), image)
        if not self._peaks:
            return
        top, bottom = self._y[4] + 4, self._y[5] - 4
        p.setOpacity(1 if self._active[3] else 0.35)
        p.fillRect(self._left, top, self._width, bottom - top, QColor("#183c36"))
        p.setPen(QPen(QColor("#48dcb7"), 1.65))
        mid = (top + bottom) // 2
        for x in range(self._left + 2, self._left + self._width, 3):
            begin = self._ms(x - 2) // 10
            end = max(begin + 1, self._ms(x + 1) // 10)
            peak = max(self._peaks[begin:end], default=0)
            if peak:
                h = max(1, round((peak / 128) ** 0.55 * (mid - top)))
                p.drawLine(x, mid - h, x, mid + h)
        p.setOpacity(1)
