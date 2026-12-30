"""Physical-pixel frame metadata and pointer mapping for Windows display captures."""
import base64
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from datetime import datetime
import io
import secrets
import time


@contextmanager
def physical():
    user = ctypes.WinDLL("user32", use_last_error=True)
    switch = user.SetThreadDpiAwarenessContext
    switch.argtypes = [ctypes.c_void_p]
    switch.restype = ctypes.c_void_p
    old = switch(-4)
    if not old:
        raise OSError("dpi_context_unavailable")
    try:
        yield
    finally:
        switch(old)


class MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("bounds", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD), ("device", wintypes.WCHAR*32)]


def displays():
    user = ctypes.WinDLL("user32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore")
    entries = []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                  ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    @callback
    def visit(handle, dc, rect, arg):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        if not user.GetMonitorInfoW(wintypes.HANDLE(handle), ctypes.byref(info)):
            return False
        x, y = wintypes.UINT(), wintypes.UINT()
        dpi = shcore.GetDpiForMonitor(wintypes.HANDLE(handle), 0, ctypes.byref(x), ctypes.byref(y))
        bounds = info.bounds
        entries.append(dict(display_id=info.device.split(chr(92))[-1], primary=bool(info.flags & 1),
                            x=bounds.left, y=bounds.top, width=bounds.right-bounds.left,
                            height=bounds.bottom-bounds.top, scale_factor=x.value/96 if dpi == 0 else None))
        return True
    if not user.EnumDisplayMonitors(None, None, visit, 0) or not entries:
        raise OSError("display_enumeration_failed")
    return sorted(entries, key=lambda d: (not d["primary"],d["display_id"]))


def capture(data, *, binary=False):
    from PIL import ImageGrab, Image
    with physical():
        monitors = displays()
        if data["action"] == "displays":
            return {"displays": monitors}
        target = data.get("display_id", monitors[0]["display_id"])
        display = next((m for m in monitors if m["display_id"] == target), None)
        if not display:
            raise ValueError("frame_expired")
        quality, cap = data.get("quality",80), data.get("max_width",1280)
        if type(quality) is not int or not 30 <= quality <= 95 or type(cap) is not int or not 0 <= cap <= 8192:
            raise ValueError("bad_request")
        region = data.get("region", [0,0,display["width"],display["height"]])
        if not isinstance(region,list) or len(region)!=4 or not all(type(n) is int for n in region):
            raise ValueError("bad_request")
        x,y,w,h = region
        if min(x,y)<0 or min(w,h)<1 or x+w>display["width"] or y+h>display["height"] or w*h>40000000:
            raise ValueError("bad_request")
        x += display["x"]
        y += display["y"]
        captured = datetime.now().astimezone().isoformat(timespec="milliseconds")
        image = ImageGrab.grab(bbox=(x,y,x+w,y+h), all_screens=True)
        if image.size != (w,h) or displays()!=monitors:
            raise ValueError("frame_expired")
        point = wintypes.POINT()
        cursor = None
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)) and x<=point.x<x+w and y<=point.y<y+h:
            cursor = [point.x-x,point.y-y]
        if cap and image.width>cap:
            image = image.resize((cap,max(1,round(h*cap/w))),Image.Resampling.LANCZOS)
        out = io.BytesIO()
        (image if image.mode == "RGB" else image.convert("RGB")).save(out, "JPEG", quality=quality)
        if out.tell()>5*1024**2:
            raise ValueError("response_too_large")
        if binary:
            return monitors, cursor, out.getvalue()
        frame = secrets.token_urlsafe(18)
        return dict(frame=frame, frame_id=frame, at=time.monotonic(), captured_at=captured,
                    display_id=target, scale_factor=display["scale_factor"], cursor=cursor,
                    image_width=image.width, image_height=image.height, screen_x=x, screen_y=y,
                    screen_width=w, screen_height=h, mime="image/jpeg",
                    base64=base64.b64encode(out.getvalue()).decode("ascii"), layout=monitors)


def coordinate(frame, x, y):
    if (type(x) is not int or type(y) is not int or not 0<=x<frame["image_width"]
            or not 0<=y<frame["image_height"]):
        raise ValueError("bad_request")
    return (frame["screen_x"] + x*frame["screen_width"]//frame["image_width"],
            frame["screen_y"] + y*frame["screen_height"]//frame["image_height"])


def pointer(provider, frame, data):
    with physical():
        if frame["layout"] != displays():
            raise ValueError("frame_expired")
        x,y = coordinate(frame, data.get("x"), data.get("y"))
        if data["action"] == "drag":
            end = coordinate(frame, data.get("x2"),data.get("y2"))
            return provider.drag(x,y,*end)
        if data["action"] == "scroll":
            delta = data.get("delta")
            if type(delta) is not int or not 0<abs(delta)<=1200:
                raise ValueError("bad_request")
            return provider.scroll(x,y,delta)
        return provider.click(x,y,count=1)
