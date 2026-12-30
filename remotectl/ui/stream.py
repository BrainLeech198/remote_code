"""Decode off the UI thread. The renderer keeps only the newest frame."""
import base64
from io import BytesIO
import os
from pathlib import Path
import threading
import time

from PIL import Image
from PySide6.QtCore import QEvent, QObject, Signal, Slot, Qt
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickImageProvider

from ..controller.live import Queue, channel, frames
from ..core import lan, mcp_sessions


def qt_frame(frame):
    if frame.width * frame.height > 40000000:
        raise ValueError("frame too large")
    pixels = frame.reformat(format="bgra")
    plane = pixels.planes[0]
    return QImage(memoryview(plane), pixels.width, pixels.height,
                  plane.line_size, QImage.Format_RGB32).copy()


class Surface(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.image = QImage()

    def requestImage(self, name, size, requested_size):
        size.setWidth(self.image.width())
        size.setHeight(self.image.height())
        return self.image


class Stream(QObject):
    stats = Signal(float, float, int, float)
    frameAvailable = Signal()
    fallback = Signal()
    disconnected = Signal()
    inputReady = Signal(bool)
    shown = Signal(str, str)
    cursor = Signal(float, float)
    codexResult = Signal(str)
    modeResult = Signal(str)

    def __init__(self, ref):
        super().__init__()
        self.ref = ref
        self.ident = self.display = None
        self.skipped = self.decode_ms = 0
        self.surface = Surface()
        self.events = Queue()
        self.pending = None
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.frameAvailable.connect(self.present, Qt.QueuedConnection)
        self.count = self.index = 0
        self.received = 0
        self.status = "实时画面"
        self.started = time.monotonic()

    def eventFilter(self, window, event):
        if (event.type() in (QEvent.KeyPress, QEvent.KeyRelease)
                and window.property("control") and not window.property("legacy")
                and window.property("shot") and window.activeFocusItem()
                and window.activeFocusItem().objectName() == "desktopSurface"):
            if event.type() == QEvent.KeyPress or not event.isAutoRepeat():
                self.eventPacket(1 if event.type() == QEvent.KeyPress else 2,
                                 event.nativeVirtualKey(), 0, 0)
            return True
        return False

    def start(self):
        threading.Thread(target=self.receive, daemon=True).start()

    @Slot()
    def enroll(self):
        if not self.ref or self.done.is_set():
            self.codexResult.emit("实时会话不可用，请重新打开工作区")
            return
        def configure():
            from ..codex_setup import mcp_command, write_config
            try:
                record = lan.load_record(self.ref)
                status = lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                                     "/lan/status", {}, record["token"], source_ip=record.get("source_ip"))
                if status["paused"]:
                    raise ValueError()
                exe, args, cwd = mcp_command()
                directory = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
                if self.done.is_set():
                    raise ValueError()
                write_config(directory / "config.toml", exe, str(self.ref), args=args, cwd=cwd)
                mcp_sessions.enroll(self.ref)
                message = "已配置，首次请重载 Codex，用 remote_list_sessions 核对设备"
            except Exception:
                message = "未确认接入，请检查会话、Codex 配置与 MCP 安装"
            self.codexResult.emit(message)
        threading.Thread(target=configure, daemon=True).start()

    @Slot(str)
    def quality(self, mode):
        def change():
            try:
                record = lan.load_record(self.ref)
                result = lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                                     "/lan/live/quality", {"stream": self.ident, "mode": mode},
                                     record["token"], source_ip=record.get("source_ip"))
                self.modeResult.emit(result["mode"])
            except Exception:
                self.modeResult.emit("")
        threading.Thread(target=change, daemon=True).start()

    def stop(self):
        self.done.set()
        with self.lock:
            self.pending = None
        self.events.stop()
        self.surface.image = QImage()

    def receive(self):
        connected = False
        try:
            record = lan.load_record(self.ref)
            try:
                import av
                decoder = av.CodecContext.create("h264", "r")
                decoder.thread_count = 1
            except Exception:
                decoder = None
            try:
                jpeg_decoder = av.CodecContext.create("mjpeg", "r") if decoder else None
            except Exception:
                jpeg_decoder = None
            self.codec = "JPEG"
            request = {"fps": 60, "h264": decoder is not None and not self.display}
            if self.display:
                request["display_id"] = self.display
            with channel(record, "video", request) as (_, response):
                if self.display and response.getheader("X-Remote-Display") != self.display:
                    raise ValueError("display not confirmed")
                ident = response.read(32).decode("ascii")
                self.ident = ident
                allow = response.read(1) == b"\x01"
                connected = True
                checked = time.monotonic()
                for raw, x, y in frames(response):
                    if self.done.is_set():
                        return
                    if time.monotonic() - checked >= .5:
                        lan.load_record(self.ref)
                        checked = time.monotonic()
                    decode_start = time.monotonic()
                    if decoder and raw.startswith(b"\x00\x00"):
                        decoded = decoder.decode(av.Packet(raw))
                        if not decoded:
                            continue
                        image = qt_frame(decoded[-1])
                        self.codec = "H.264"
                    else:
                        with Image.open(BytesIO(raw), formats=["JPEG"]) as jpeg:
                            if jpeg.width * jpeg.height > 40000000:
                                raise ValueError()
                        if jpeg_decoder:
                            try:
                                image = qt_frame(jpeg_decoder.decode(av.Packet(raw))[-1])
                            except (av.FFmpegError, IndexError):
                                jpeg_decoder = None
                        if not jpeg_decoder:
                            image = QImage.fromData(raw, "JPEG")
                        self.codec = "JPEG"
                    if image.isNull():
                        raise ValueError()
                    with self.lock:
                        self.received += len(raw) + 12
                        self.decode_ms += (time.monotonic() - decode_start) * 1000
                        self.skipped += int(self.pending is not None)
                        if self.done.is_set():
                            return
                        # Coalesce frames until the UI consumes the latest image.
                        notify = self.pending is None
                        self.pending = (image, x, y)
                    if notify:
                        self.frameAvailable.emit()
                    if allow:
                        threading.Thread(target=self.send, args=(ident,), daemon=True).start()
                        allow = False
        except Exception:
            if not self.done.is_set():
                self.events.stop()
                (self.disconnected if connected else self.fallback).emit()

    def send(self, ident):
        try:
            with channel(lan.load_record(self.ref), "input", {"stream": ident}) as (sock, response):
                self.inputReady.emit(True)
                self.events.pump(sock, response)
        except Exception:
            pass
        finally:
            self.events.stop()
            if not self.done.is_set():
                self.inputReady.emit(False)

    @Slot()
    def present(self):
        with self.lock:
            pending, self.pending = self.pending, None
        if pending is None:
            return
        image, x, y = pending
        self.cursor.emit(x/65535, y/65535)
        self.surface.image = image
        self.count += 1
        self.index += 1
        elapsed = time.monotonic() - self.started
        if elapsed >= 1:
            with self.lock:
                received, self.received = self.received, 0
                skipped, self.skipped = self.skipped, 0
                decode_ms, self.decode_ms = self.decode_ms, 0
            self.stats.emit(self.count / elapsed, received * 8 / elapsed / 1e6,
                            skipped, decode_ms / max(1, self.count + skipped))
            self.status = (f"{self.codec}    {image.width()} × {image.height()}    {self.count/elapsed:.1f} FPS · 界面更新"
                           f"     ↓ {received * 8 / elapsed / 1e6:.1f} Mbps")
            self.count = 0
            self.started = time.monotonic()
        self.shown.emit(f"image://desktop/{self.index}", self.status)

    @Slot(int, int, float, float)
    def eventPacket(self, kind, value, x, y):
        if kind in (1, 2) and not 8 <= value <= 254:
            return
        def normalize(v):
            return round(min(1., max(0., v))*65535)
        self.events.put(kind, min(1200, max(-1200, value)), normalize(x), normalize(y))
