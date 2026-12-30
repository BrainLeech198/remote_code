"""Optional DXGI capture and low latency H.264. No capture at import time."""
import ctypes
from ctypes import wintypes
from fractions import Fraction
import threading

from . import frames

_camera = threading.Lock()


class Encoder:
    def __init__(self):
        self.codec = self.size = None
        self.index = 0

    def encode(self, image, cap, quality):
        import av
        w = min(image.width, cap or image.width) & ~1
        h = round(image.height*w/image.width) & ~1
        frame = image.reformat(width=w, height=h, format="nv12")
        frame.pts = self.index
        self.index += 1
        size = (w, h, quality)
        if self.codec and self.size == size:
            return self.packet(self.codec, frame)
        for name, opts in (
            ("h264_nvenc", {"preset":"p2", "tune":"ull", "zerolatency":"1", "delay":"0"}),
            ("h264_qsv", {"async_depth":"1", "look_ahead":"0"}),
            ("h264_amf", {"usage":"ultralowlatency"}),
        ):
            try:
                codec = av.CodecContext.create(name, "w")
                codec.width, codec.height = w, h
                codec.pix_fmt = "nv12"
                codec.time_base = Fraction(1, 60)
                codec.framerate = Fraction(60, 1)
                codec.gop_size = 60
                codec.max_b_frames = 0
                codec.bit_rate = min(45000000, max(2500000, w*h*(8 if quality >= 90 else 5)))
                codec.options = opts
                raw = self.packet(codec, frame)
            except Exception:
                continue
            self.codec, self.size = codec, size
            return raw
        raise RuntimeError("No low-latency hardware encoder")

    @staticmethod
    def packet(codec, frame):
        raw = b"".join(bytes(p) for p in codec.encode(frame))
        if not 0 < len(raw) <= 5*1024**2:
            raise ValueError("invalid video packet")
        return raw


class Capture:
    def __init__(self):
        self.cam = None
        self.encoder = Encoder()
        self.owned = False
        self.disabled = False

    def close(self):
        try:
            if self.cam is not None:
                self.cam.release()
        finally:
            self.cam = None
            if self.owned:
                _camera.release()
                self.owned = False

    def grab(self, options):
        if not self.disabled:
            try:
                return self._gpu(options)
            except Exception:
                self.disabled = True
                self.close()
        return frames.capture(options, binary=True)

    def _gpu(self, options):
        import av
        with frames.physical():
            layout = frames.displays()
            primary = layout[0]
            if self.cam is None:
                self.owned = _camera.acquire(False)
                if not self.owned:
                    raise RuntimeError("busy")
                import dxcam
                self.cam = dxcam.create(output_color="BGRA", max_buffer_len=4, processor_backend="numpy")
            data = self.cam.grab(new_frame_only=False)
            if data is None:
                raise RuntimeError("no fresh frame")
            if data.shape[:2] != (primary["height"], primary["width"]) or layout != frames.displays():
                raise ValueError("display changed")
            point = wintypes.POINT()
            cursor = None
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
                x, y = point.x-primary["x"], point.y-primary["y"]
                if 0 <= x < primary["width"] and 0 <= y < primary["height"]:
                    cursor = [x, y]
            frame = av.VideoFrame.from_ndarray(data, format="bgra")
            raw = self.encoder.encode(frame, options["max_width"], options["quality"])
            return layout, cursor, raw
