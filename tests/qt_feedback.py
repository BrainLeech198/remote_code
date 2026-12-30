"""Local synthetic input-to-pixel benchmark. No desktop capture or OS input."""
import argparse
import io
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import patch

os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software", QT_SCALE_FACTOR="1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PIL import Image, ImageDraw
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from remotectl.agent import live
from remotectl.agent.accelerated import Capture, Encoder
from remotectl.ui import __main__ as ui
from test_live import LiveTests


def benchmark(samples, hardware):
    case = LiveTests()
    case.setUp()
    encoder = Encoder()
    state = 0
    tick = 0
    elapsed = []
    encode = []
    stats = []
    started = None
    requested = None
    expected = 0
    result = {}
    layout = [dict(display_id="TEST", x=0, y=0, width=1920, height=1080)]
    live.frames.displays.return_value = layout
    background = Image.new("RGB", (1920, 1080), "#11203e")
    draw = ImageDraw.Draw(background)
    for line in range(48):
        draw.text((20, 20+line*21), f"{line:03}   local test  |  render frame   " * 8, fill="white")

    def button(flag, *_):
        nonlocal state
        if flag == 2:
            state ^= 1

    case.state.user.mouse_event.side_effect = button

    def synthetic(options):
        nonlocal tick
        before = time.perf_counter()
        frame = background.copy()
        canvas = ImageDraw.Draw(frame)
        x = tick * 23 % 1800
        canvas.rectangle((x, 100, x+100, 950), fill="#377fe2")
        canvas.rectangle((750, 350, 1170, 740), fill="red" if state else "blue")
        tick += 1
        if hardware:
            import av
            raw = encoder.encode(av.VideoFrame.from_image(frame), 1920, 80)
        else:
            blob = io.BytesIO()
            frame.save(blob, "JPEG", quality=80)
            raw = blob.getvalue()
        encode.append((time.perf_counter()-before)*1000)
        return layout, None, raw

    case.enterContext(patch.object(Capture, "grab", side_effect=synthetic))
    case.enterContext(patch.object(live.frames, "capture", side_effect=AssertionError("unexpected fallback")))
    original = ui.Stream.start

    def start(stream):
        nonlocal started
        window = QGuiApplication.topLevelWindows()[0]
        window.resize(1920,1080)
        stream.stats.connect(lambda fps, mbps, skipped, decode: stats.append((fps,mbps,skipped,decode)))
        original(stream)
        def click():
            nonlocal requested, expected, started
            if not window.property("canInput") or stream.index < 60:
                QTimer.singleShot(50, click)
                return
            window.setProperty("control", True)
            expected = 1-state
            requested = time.perf_counter()
            if started is None:
                started = requested
                result["first"] = stream.index
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, window.contentItem().boundingRect().center().toPoint())
            QTimer.singleShot(5, inspect)

        def inspect():
            image = window.grabWindow()
            c = image.pixelColor(image.width()//2, image.height()//2)
            if (c.red() if expected else c.blue()) < 200:
                QTimer.singleShot(5, inspect)
                return
            elapsed.append((time.perf_counter()-requested)*1000)
            if len(elapsed) == samples:
                result["ui_fps"] = round((stream.index-result.pop("first"))/(time.perf_counter()-started),2)
                QGuiApplication.quit()
            else:
                QTimer.singleShot(120, click)
        QTimer.singleShot(1000, click)
        QTimer.singleShot(15000+samples*500, QGuiApplication.quit)

    try:
        with patch.object(ui.lan,"load_record",return_value=case.record), patch.object(ui.Stream,"start",start):
            assert ui.main(["--session","synthetic","id"]) == 0
        assert len(elapsed) == samples and stats and case.state.user.mouse_event.call_count == 2*samples
        result.update(encoder=encoder.codec.name if hardware else "JPEG", samples=samples,
                      input_pixel_p95_ms=round(sorted(elapsed)[math.ceil(samples*.95)-1],2),
                      input_pixel_median_ms=round(statistics.median(elapsed),2),
                      render_encode_median_ms=round(statistics.median(encode),2),
                      decode_window_median_ms=round(statistics.median(s[3] for s in stats),2),
                      skipped=sum(s[2] for s in stats))
        print(json.dumps(result))
    finally:
        case.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--samples",type=int,default=60)
    args = parser.parse_args()
    benchmark(args.samples,args.hardware)
