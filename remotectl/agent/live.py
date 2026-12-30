"""Bound screen and input streams on separate authenticated TLS connections."""
import ctypes
import secrets
import socket
import struct
import time

from . import frames

REQUIRED = {"screen", "click", "drag", "scroll", "key", "type"}
BUTTONS = {1: (2, 4), 2: (8, 16), 4: (32, 64)}
MODES = {"smooth": (1280, 60), "balanced": (1920, 80), "text": (0, 93)}


def configure(pair, token, data):
    with pair.lock:
        if (not pair.permits(token, "screen") or not pair.live
                or pair.live[0] != data.get("stream") or data.get("mode") not in MODES):
            raise ValueError()
        pair.live_mode = data["mode"]
        return {"mode": pair.live_mode}


class Inputs:
    def __init__(self, user):
        self.user = user
        self.keys = set()
        self.buttons = set()

    def release(self):
        for key in self.keys:
            self.user.keybd_event(key, 0, 2, 0)
        for button in self.buttons:
            self.user.mouse_event(BUTTONS[button][1], 0, 0, 0, 0)
        self.keys.clear()
        self.buttons.clear()

    def dispatch(self, display, kind, value, x, y):
        if kind == 0:
            self.release()
        elif kind in (1, 2):
            if not 8 <= value <= 254:
                raise ValueError()
            if kind == 1:
                self.keys.add(value)
            elif value not in self.keys:
                return
            else:
                self.keys.remove(value)
            self.user.keybd_event(value, 0, 2 if kind == 2 else 0, 0)
        elif kind in (3, 4, 5, 6):
            if not self.user.SetCursorPos(display["x"] + x*(display["width"]-1)//65535,
                                          display["y"] + y*(display["height"]-1)//65535):
                raise OSError()
            if kind == 6 and 0 < abs(value) <= 1200:
                self.user.mouse_event(0x800, 0, 0, value, 0)
            elif kind in (4, 5):
                if value not in BUTTONS:
                    raise ValueError()
                if kind == 4:
                    self.buttons.add(value)
                elif value not in self.buttons:
                    return
                else:
                    self.buttons.remove(value)
                self.user.mouse_event(BUTTONS[value][kind-4], 0, 0, 0, 0)
        elif kind != 7:
            raise ValueError()


def start(h):
    h.close_connection = True
    h.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    h.connection.settimeout(2)
    h.live_started = True
    h.send_response(200)
    h.send_header("Content-Type", "application/x-remote-code-v1")
    h.send_header("Connection", "close")
    h.end_headers()


def video(h, pair, token, data):
    if data.get("h264") is True:
        from .accelerated import Capture
        source = Capture()
        try:
            return stream(h, pair, token, data, source.grab)
        finally:
            source.close()
    return stream(h, pair, token, data, lambda options: frames.capture(options, binary=True))


def stream(h, pair, token, data, grab):
    fps = data.get("fps", 30)
    if type(fps) is not int or fps not in (15, 30, 60):
        raise ValueError()
    options = dict(action="capture", max_width=1920, quality=80)
    started = time.monotonic()
    layout, cursor, raw = grab(options)
    ident = secrets.token_hex(16)
    with pair.lock:
        if not pair.permits(token, "screen"):
            raise ValueError()
        pair.live = (ident, layout)
        pair.live_mode = "balanced"
        pair.live_at = time.monotonic()
        allowed = REQUIRED <= pair.actions
    try:
        start(h)
        h.wfile.write(ident.encode() + bytes([allowed]))
        while True:
            with pair.lock:
                if not pair.permits(token, "screen") or pair.live != (ident, layout):
                    break
            x, y = (-1, -1) if not cursor else (
                cursor[0]*65535//max(1,layout[0]["width"]-1),
                cursor[1]*65535//max(1,layout[0]["height"]-1))
            h.wfile.write(struct.pack("!Iii", len(raw), x, y) + raw)
            with pair.lock:
                if pair.live and pair.live[0] == ident:
                    pair.live_at = time.monotonic()
            h.metrics.transfer(12 + len(raw), 0)
            h.live_bytes += 12 + len(raw)
            time.sleep(max(0, started + 1/fps - time.monotonic()))
            started = time.monotonic()
            with pair.lock:
                if not pair.permits(token, "screen") or not pair.live or pair.live[0] != ident:
                    break
                options["max_width"], options["quality"] = MODES[pair.live_mode]
            current, cursor, raw = grab(options)
            if current != layout:
                break
    finally:
        with pair.lock:
            if pair.live and pair.live[0] == ident:
                pair.live = None


def inputs(h, pair, token, data):
    with pair.lock:
        lease = pair.live
        if not lease or data.get("stream") != lease[0] or not REQUIRED <= pair.actions:
            raise ValueError()
    if not pair.live_input.acquire(False):
        raise ValueError()
    try:
        state = Inputs(ctypes.windll.user32)
        try:
            start(h)
            with frames.physical():
                while True:
                    packet = h.rfile.read(7)
                    if not packet:
                        break
                    h.metrics.transfer(0, len(packet))
                    h.live_received += len(packet)
                    event = struct.unpack("!BhHH", packet)
                    with pair.lock:
                        if (pair.live is not lease or time.monotonic() - pair.live_at > 1
                                or not pair.permits(token, "screen")
                                or not REQUIRED <= pair.actions or frames.displays() != lease[1]):
                            break
                        state.dispatch(lease[1][0], *event)
                    h.wfile.write(b"1")
                    h.sent += 1
        finally:
            state.release()
    finally:
        pair.live_input.release()


def serve(h, pair, token, data, ticket):
    h.live_started = False
    h.live_bytes = h.live_received = 0
    try:
        (video if h.path.endswith("/video") else inputs)(h, pair, token, data)
        h.failed = False
    except Exception:
        if not h.live_started:
            h.send_error(403)
    finally:
        pair.journal.finish(ticket, 200 if not h.failed else 403, {},
                            h.sent + h.live_bytes, h.received_bytes + h.live_received)
