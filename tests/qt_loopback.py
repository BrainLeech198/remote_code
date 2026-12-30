"""Offscreen Qt smoke test with synthetic JPEGs and real loopback TLS."""
import io
import os
import sys
from pathlib import Path
from unittest.mock import patch

os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image
from PySide6.QtCore import QTimer, Qt, QEvent
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtGui import QGuiApplication
from remotectl.ui import __main__ as ui
from test_live import LiveTests


def check():
    case = LiveTests()
    case.setUp()
    buf = io.BytesIO()
    Image.new("RGB", (640, 360), "red").save(buf, "JPEG")
    from remotectl.agent import live
    live.frames.capture.return_value = (live.frames.displays(), None, buf.getvalue())
    from remotectl.agent.accelerated import Capture, Encoder
    encoder = Encoder()
    def synthetic(options):
        if os.getenv("TEST_NVENC"):
            import av
            frame = av.VideoFrame.from_image(Image.new("RGB", (1920, 1080), "red"))
            return live.frames.displays(), None, encoder.encode(frame, 1920, 80)
        return live.frames.capture()
    case.enterContext(patch.object(Capture, "grab", side_effect=synthetic))
    original = ui.Stream.start
    results = []
    def start(stream):
        original(stream)
        def exercise():
            win = QGuiApplication.topLevelWindows()[0]
            win.setProperty("control", True)
            QTest.mouseClick(win, Qt.LeftButton, Qt.NoModifier, win.contentItem().boundingRect().center().toPoint())
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                QGuiApplication.sendEvent(win, QKeyEvent(kind, Qt.Key_A, Qt.NoModifier, 30, 65, 0))
        QTimer.singleShot(900, exercise)
        def finish():
            win = QGuiApplication.topLevelWindows()[0]
            image = win.grabWindow()
            results.append((stream.index, image.pixelColor(image.width()//2, image.height()//2).red(),
                            win.property("canInput")))
            QGuiApplication.quit()
        QTimer.singleShot(1600, finish)
    try:
        with patch.object(ui.lan, "load_record", return_value=case.record), patch.object(
                ui.Stream, "start", start), patch.object(sys, "argv", ["test", "--session", "test", "id"]):
            assert ui.main() == 0
            print(results)
            assert results[0][0] > 5 and results[0][1] > 240 and results[0][2]
            assert case.state.user.mouse_event.call_count == 2
            assert case.state.user.keybd_event.call_count == 2
    finally:
        case.doCleanups()


if __name__ == "__main__":
    check()
