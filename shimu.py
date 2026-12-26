"""Windows desktop entry point. No web runtime or local server."""

import os
import sys
import traceback
from pathlib import Path


def main(argv):
    os.environ.setdefault("PYTHONUTF8", "1")
    from PySide6.QtCore import QLockFile, QStandardPaths, Qt, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from studio.document import ROOT
    from studio.theme import logo
    from studio.window import Studio

    app = QApplication([sys.argv[0]])
    app.setApplicationName("Shimu Studio")
    app.setApplicationDisplayName("拾幕 Studio")
    app.setWindowIcon(logo())
    app.setStyle("Fusion")
    home = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    home.mkdir(parents=True, exist_ok=True)
    (ROOT / "output").mkdir(exist_ok=True)
    if argv == ["--self-test"]:
        import importlib.util

        assert (ROOT / "ffmpeg.exe").is_file()
        assert importlib.util.find_spec("faster_whisper")
        win = Studio(home)
        win.setAttribute(Qt.WA_DontShowOnScreen)
        win.show()
        app.processEvents()
        assert win.monitor and win.stack.currentIndex() == 1 and win.timeline and not win.grab().isNull()
        win.close()
        return 0
    lock = QLockFile(str(home / "editor.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        QMessageBox.information(None, "拾幕 Studio", "已有編輯視窗開啟。請切回原視窗，從「檔案」開啟專案。")
        return 0
    win = Studio(home)

    def on_error(kind, error, tb):
        report = "".join(traceback.format_exception(kind, error, tb))
        try:
            (home / "last-error.txt").write_text(report, encoding="utf-8")
        except OSError:
            pass
        QMessageBox.warning(win, "拾幕 Studio", "操作失敗，請先另存專案。\n" + str(error)[:350])

    sys.excepthook = on_error
    win.showMaximized()
    if argv:
        QTimer.singleShot(0, lambda: win.import_files(argv))
    return app.exec()


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
    except Exception:  # noqa: BLE001 - surface launch failures when pythonw has no console
        msg = traceback.format_exc()
        if sys.stderr:
            print(msg, file=sys.stderr)
        if sys.platform == "win32" and "--self-test" not in sys.argv:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, msg[-1200:], "拾幕 Studio 啟動失敗", 16)
        result = 1
    sys.exit(result)
