"""Qt Quick preview. Render mode never opens a network session."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import secrets
import time

from PySide6.QtCore import QObject, Signal, Slot, QTimer
from PySide6.QtQuick import QQuickWindow
from PySide6.QtWidgets import QApplication
from .home import Home
from .tools import Tools
from PySide6.QtQml import QQmlApplicationEngine

from ..controller.frame_client import fetch
from ..controller.task_client import call
from ..core import lan, mcp_sessions
from .stream import Stream


class Preview(QObject):
    frame = Signal(str, str)
    ready = Signal(object)

    def __init__(self, ref):
        super().__init__()
        self.ref = ref
        self.meta = None
        self.busy = False
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.ready.connect(self.finish)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.capture)

    def capture(self):
        self.submit(None)

    @Slot(float, float, int)
    def pointer(self, x, y, delta):
        if not self.meta or not (0 <= x < 1 and 0 <= y < 1):
            return
        if self.busy:
            self.parent_window.setProperty("note", "画面更新中，本次输入未发送")
            return
        m = self.meta
        args = dict(frame=m["frame"], x=int(x*m["image_width"]), y=int(y*m["image_height"]))
        if delta:
            args["delta"] = max(-1200, min(1200, delta))
        self.timer.stop()
        self.submit(args)

    def submit(self, args):
        self.busy = True
        def work():
            record = lan.load_record(self.ref)
            if args:
                action = "remote_scroll" if "delta" in args else "remote_click"
                if call(record, action, args, secrets.token_hex(12)).get("state") != "completed":
                    raise ValueError("unconfirmed")
                record = lan.load_record(self.ref)
            started = time.monotonic()
            meta, raw = fetch(record, "capture", {"max_width": 1920, "quality": 85})
            lan.load_record(self.ref)
            return meta, base64.b64encode(raw).decode(), round((time.monotonic()-started)*1000)
        self.pool.submit(work).add_done_callback(self.ready.emit)

    @Slot(object)
    def finish(self, future):
        self.busy = False
        try:
            self.meta, encoded, ms = future.result()
        except Exception:
            self.meta = None
            self.frame.emit("", "请求未确认，已停止预览。请检查授权和操作记录后重新打开。")
            return
        self.frame.emit("data:image/jpeg;base64," + encoded, f"截图耗时  {ms} ms")
        self.timer.start(250)


def main(argv=None):
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument("--render", type=Path)
    mode.add_argument("--session", nargs=2)
    mode.add_argument("--classic", action="store_true")
    parser.add_argument("--diagnose", action="store_true")
    parser.add_argument("--display")
    parser.add_argument("--preview-size", choices=["1280x720", "1920x1080"], default="1280x720")
    parser.add_argument("--preview-scale", choices=["1", "1.5", "2"], default="1")
    args = parser.parse_args(argv)
    if args.classic:
        from ..lan_app import run_gui
        return run_gui()
    ref = None
    target = ""
    if args.render:
        os.environ.update(QT_QPA_PLATFORM="offscreen", QSG_RHI_BACKEND="software",
                          QT_QUICK_BACKEND="software", QT_SCALE_FACTOR=args.preview_scale)
    elif args.session:
        ref = mcp_sessions.BoundSession(*args.session)
        record = lan.load_record(ref)
        target = f"{record['ip']}:{record['port']}"
    app = QApplication([])
    home = Home()
    if args.render:
        from PySide6.QtGui import QFontDatabase
        for font in ("msyh.ttc", "msyhbd.ttc", "segmdl2.ttf", "consola.ttf", "segoeui.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / font))
    engine = QQmlApplicationEngine()
    backend = Preview(ref)
    stream = Stream(ref)
    stream.display = args.display
    tools = Tools(ref)
    engine.addImageProvider("desktop", stream.surface)
    ctx = engine.rootContext()
    ctx.setContextProperty("tools", tools)
    ctx.setContextProperty("home", home)
    ctx.setContextProperty("live", stream)
    ctx.setContextProperty("backend", backend)
    ctx.setContextProperty("initialPage", 0 if args.render else (-1 if ref else -2))
    ctx.setContextProperty("targetName", target)
    ctx.setContextProperty("diagnosis", bool(ref and args.diagnose))
    engine.load(str(Path(__file__).with_name("Main.qml")))
    if not engine.rootObjects():
        return 1
    win = engine.rootObjects()[0]
    backend.parent_window = win
    tools.switch.connect(app.quit)
    if args.render:
        win.resize(*map(int, args.preview_size.split("x")))
        args.render.mkdir(exist_ok=True, parents=True)
        for i, name in enumerate(("home", "workspace", "permission")):
            win.setProperty("page", i)
            for _ in range(5):
                app.processEvents()
            if not win.grabWindow().save(str(args.render / (name+".png"))):
                return 2
        return 0
    if not ref:
        home.attach(win)
        home.start()
        try:
            return app.exec()
        finally:
            home.close()

    def fallback():
        stream.stop()
        if args.display:
            backend.frame.emit("", "对端未确认所选显示器，请重新连接主屏")
            return
        win.setProperty("legacy", True)
        backend.capture()

    def ended():
        stream.stop()
        backend.frame.emit("", "实时连接已结束，请检查授权或显示器布局后重新打开")

    stream.fallback.connect(fallback)
    stream.disconnected.connect(ended)
    win.installEventFilter(stream)
    if not args.diagnose:
        stream.start()
    try:
        return app.exec()
    finally:
        stream.stop()
        tools.close()
        backend.timer.stop()
        backend.pool.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    raise SystemExit(main())
