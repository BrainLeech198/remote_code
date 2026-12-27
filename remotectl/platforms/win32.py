"""Windows 桌面 provider。

只用标准库：窗口/截图/按键通过 PowerShell + .NET，鼠标通过 ctypes/user32。
不依赖 pywin32、pyautogui 或 Pillow，便于在远程电脑上零配置启动。
"""

import ctypes
import json
import time

from .base import DesktopProvider, PlatformError

_WINDOW_TYPE = r"""
Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class RemotectlWin {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
}
"@
"""


def _ps_quote(value):
    """把文本转成 PowerShell 单引号字面量内容。"""
    return str(value).replace("'", "''")


def _decode(data):
    if isinstance(data, str):
        return data
    if not data:
        return ""
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _powershell(script, timeout=30):
    try:
        process = subprocess_run_powershell(script, timeout)
    except Exception as exc:
        raise PlatformError("internal_error", "PowerShell execution failed: %s" % exc)
    if process.returncode != 0:
        detail = _decode(process.stderr).strip() or _decode(process.stdout).strip()
        raise PlatformError("internal_error", detail or "PowerShell failed")
    return _decode(process.stdout).strip()


def subprocess_run_powershell(script, timeout):
    import subprocess
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-NonInteractive", "-Command", script],
        capture_output=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _sendkeys_escape(text):
    special = set("+^%~(){}[]")
    output = []
    for char in str(text):
        if char == "\n":
            output.append("{ENTER}")
        elif char in special:
            output.append("{" + char + "}")
        else:
            output.append(char)
    return "".join(output)


def _key_expression(keys):
    parts = [part.strip() for part in str(keys).split("+") if part.strip()]
    if not parts:
        raise PlatformError("bad_request", "keys must not be empty")
    modifiers = {"CTRL": "^", "ALT": "%", "SHIFT": "+"}
    prefix = ""
    for part in parts[:-1]:
        token = part.upper()
        if token not in modifiers:
            raise PlatformError("bad_request", "modifier not supported: %s" % part)
        prefix += modifiers[token]
    last = parts[-1].upper()
    named = {
        "ENTER": "{ENTER}", "ESC": "{ESC}", "ESCAPE": "{ESC}",
        "TAB": "{TAB}", "SPACE": " ", "BACKSPACE": "{BACKSPACE}",
        "DELETE": "{DELETE}", "HOME": "{HOME}", "END": "{END}",
        "PGUP": "{PGUP}", "PGDN": "{PGDN}",
        "LEFT": "{LEFT}", "RIGHT": "{RIGHT}", "UP": "{UP}", "DOWN": "{DOWN}",
    }
    if last in named:
        body = named[last]
    elif last.startswith("F") and last[1:].isdigit() and 1 <= int(last[1:]) <= 12:
        body = "{%s}" % last
    elif len(last) == 1 and last.isascii() and (last.isalnum() or not last.isalpha()):
        body = last.lower() if last.isalpha() else _sendkeys_escape(last)
    else:
        body = _sendkeys_escape(parts[-1])
    return prefix + body


class Win32Provider(DesktopProvider):
    platform = "windows"

    def capabilities(self):
        return {
            "exec": True, "windows": True, "resolution": True,
            "screen": True, "focus": True, "click": True,
            "double-click": True, "drag": True, "scroll": True,
            "key": True, "type": True,
        }

    def list_windows(self):
        script = _WINDOW_TYPE + r"""
$items = New-Object System.Collections.ArrayList
$callback = [RemotectlWin+EnumWindowsProc]{
    param($handle, $param)
    if ([RemotectlWin]::IsWindowVisible($handle)) {
        $text = New-Object System.Text.StringBuilder 512
        [void][RemotectlWin]::GetWindowText($handle, $text, 512)
        $title = $text.ToString()
        if ($title.Length -gt 0) {
            $rect = New-Object RemotectlWin+RECT
            [void][RemotectlWin]::GetWindowRect($handle, [ref]$rect)
            [void]$items.Add([pscustomobject]@{
                title = $title
                handle = [int64]$handle
                x = $rect.Left
                y = $rect.Top
                width = ($rect.Right - $rect.Left)
                height = ($rect.Bottom - $rect.Top)
            })
        }
    }
    return $true
}
[void][RemotectlWin]::EnumWindows($callback, [IntPtr]::Zero)
$items | ConvertTo-Json -Compress -Depth 3
"""
        output = _powershell(script)
        if not output:
            return []
        try:
            parsed = json.loads(output)
        except ValueError as exc:
            raise PlatformError("internal_error", "invalid window JSON: %s" % exc)
        return parsed if isinstance(parsed, list) else [parsed]

    def resolution(self):
        script = r"""
Add-Type -AssemblyName System.Windows.Forms
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
@{ width = $b.Width; height = $b.Height; x = $b.X; y = $b.Y } | ConvertTo-Json -Compress
"""
        output = _powershell(script)
        try:
            return json.loads(output)
        except ValueError as exc:
            raise PlatformError("internal_error", "invalid resolution JSON: %s" % exc)

    def screen(self, max_width=None):
        width_cap = int(max_width) if max_width else 0
        script = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.X, $b.Y, 0, 0, $b.Size)
$final = $bmp
if (%d -gt 0 -and %d -lt $b.Width) {
    $w = [int]($b.Width * %d / $b.Width)
    $h = [int]($b.Height * %d / $b.Width)
    $final = New-Object System.Drawing.Bitmap($w, $h)
    $g2 = [System.Drawing.Graphics]::FromImage($final)
    $g2.DrawImage($bmp, 0, 0, $w, $h)
    $g2.Dispose()
}
$ms = New-Object System.IO.MemoryStream
$final.Save($ms, [System.Drawing.Imaging.ImageFormat]::Jpeg)
$base64 = [Convert]::ToBase64String($ms.ToArray())
$w2 = $final.Width
$h2 = $final.Height
$ms.Dispose()
$final.Dispose()
$bmp.Dispose()
$g.Dispose()
Write-Output ("WIDTH=" + $w2)
Write-Output ("HEIGHT=" + $h2)
Write-Output ("BASE64=" + $base64)
""" % (width_cap, width_cap, width_cap, width_cap)
        output = _powershell(script, timeout=60)
        width = height = None
        payload = []
        for line in output.splitlines():
            if line.startswith("WIDTH="):
                width = int(line.split("=", 1)[1])
            elif line.startswith("HEIGHT="):
                height = int(line.split("=", 1)[1])
            elif line.startswith("BASE64="):
                payload.append(line.split("=", 1)[1])
        data = "".join(payload)
        if not data:
            raise PlatformError("internal_error", "screen capture returned empty image")
        import base64
        raw = base64.b64decode(data)
        return {
            "mime": "image/jpeg", "width": width, "height": height,
            "base64": data, "bytes": len(raw),
        }

    def focus(self, title):
        keyword = str(title)
        script = _WINDOW_TYPE + """
$keyword = '%s'
$found = New-Object System.Collections.ArrayList
$callback = [RemotectlWin+EnumWindowsProc]{
    param($handle, $param)
    if ([RemotectlWin]::IsWindowVisible($handle)) {
        $text = New-Object System.Text.StringBuilder 512
        [void][RemotectlWin]::GetWindowText($handle, $text, 512)
        $title = $text.ToString()
        if ($title.Contains($keyword)) {
            [void]$found.Add([pscustomobject]@{ handle = $handle; title = $title })
        }
    }
    return $true
}
[void][RemotectlWin]::EnumWindows($callback, [IntPtr]::Zero)
if ($found.Count -eq 0) { throw "focus: no window matching '$keyword'" }
if ($found.Count -gt 1) { throw "focus: multiple windows matching '$keyword' ($($found.Count))" }
$target = $found[0]
[void][RemotectlWin]::SetForegroundWindow($target.handle)
Write-Output $target.title
""" % _ps_quote(keyword)
        matched = _powershell(script)
        return {"title": matched, "focused": True}

    def click(self, x, y, count=1):
        x, y, count = int(x), int(y), int(count)
        user32 = ctypes.windll.user32
        if not user32.SetCursorPos(x, y):
            raise PlatformError("action_failed", "could not position cursor")
        times = 2 if count > 1 else 1
        for _ in range(times):
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            time.sleep(0.05)
        return {"x": x, "y": y, "clicks": times}

    def drag(self, x1, y1, x2, y2):
        x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
        user32 = ctypes.windll.user32
        user32.SetCursorPos(x1, y1)
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        steps = 12
        for index in range(1, steps + 1):
            x = x1 + (x2 - x1) * index // steps
            y = y1 + (y2 - y1) * index // steps
            user32.SetCursorPos(x, y)
            time.sleep(0.02)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        return {"from": {"x": x1, "y": y1}, "to": {"x": x2, "y": y2}}

    def scroll(self, x, y, delta):
        x, y, delta = int(x), int(y), int(delta)
        user32 = ctypes.windll.user32
        user32.SetCursorPos(x, y)
        user32.mouse_event(0x0800, 0, 0, delta & 0xFFFFFFFF, 0)
        return {"x": x, "y": y, "delta": delta}

    def key(self, keys):
        expression = _key_expression(keys)
        script = """
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.SendKeys]::SendWait('%s')
""" % _ps_quote(expression)
        _powershell(script)
        return {"sendkeys": expression}

    def type_text(self, text):
        # Send UTF-16 units directly. Never read or replace the user's clipboard.
        from ctypes import wintypes as wt

        class KeyboardInput(ctypes.Structure):
            _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                        ("time", wt.DWORD), ("extra", ctypes.c_size_t)]

        class MouseInput(ctypes.Structure):
            _fields_ = [("x", wt.LONG), ("y", wt.LONG), ("data", wt.DWORD),
                        ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ctypes.c_size_t)]

        class Payload(ctypes.Union):
            _fields_ = [("keyboard", KeyboardInput), ("mouse", MouseInput)]

        class Input(ctypes.Structure):
            _fields_ = [("kind", wt.DWORD), ("payload", Payload)]

        encoded = text.replace("\r\n", "\n").replace("\n", "\r").encode("utf-16-le")
        units = (wt.WORD * (len(encoded) // 2)).from_buffer_copy(encoded)
        events = (Input * (2 * len(units)))()
        for i, unit in enumerate(units):
            for release in (0, 1):
                event = events[2 * i + release]
                event.kind = 1  # INPUT_KEYBOARD
                event.payload.keyboard.scan = unit
                event.payload.keyboard.flags = 0x04 | (release * 0x02)  # UNICODE, KEYUP
        send = ctypes.WinDLL("user32", use_last_error=True).SendInput
        send.argtypes = [wt.UINT, ctypes.POINTER(Input), ctypes.c_int]
        send.restype = wt.UINT
        if send(len(events), events, ctypes.sizeof(Input)) != len(events):
            raise PlatformError("action_failed", "Windows rejected text input")
        return {"characters": len(text), "method": "unicode"}
