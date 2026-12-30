"""Synthetic host UI, including the toolbar, without binding network interfaces."""
import os
from pathlib import Path
import sys
from unittest.mock import patch

os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from remotectl.ui import __main__ as ui


def check():
    results = []
    def start(home):
        def simulate():
            win = next(w for w in QApplication.topLevelWindows() if w.title() == "Remote Code")
            win.resize(1040, 640)
            home.access.emit(True, False, True, "完全控制 · 剩余 15 分钟")
            home.state.emit("192.0.2.1:8765", "授权中 · 测试设备", True, [])
            QApplication.processEvents()
            results.append(win.property("folderShared") and home.bar.isVisible())
            home.bar.hide()
            home.access.emit(True, True, True, "完全控制 · 剩余 15 分钟")
            results.append(win.property("paused") and not home.bar.isVisible())
            home.access.emit(False, False, False, "")
            results.append(not win.property("assisting"))
            QApplication.quit()
        QTimer.singleShot(100, simulate)
        QTimer.singleShot(5000, QApplication.quit)
    with patch.object(ui.Home, "start", start):
        assert ui.main([]) == 0
    assert results == [True, True, True], results
    print("Qt host status, pause, hidden toolbar and disconnect: OK")


if __name__ == "__main__":
    check()
