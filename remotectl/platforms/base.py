"""平台无关的桌面 provider 接口。"""

import subprocess


class PlatformError(Exception):
    """平台实现层错误，携带稳定错误码。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class DesktopProvider:
    """桌面操作抽象基类。

    子类实现实际平台动作；不支持的动作应抛出 PlatformError("unsupported", ...)。
    """

    platform = "unknown"

    def capabilities(self):
        return {}

    def list_windows(self):
        raise PlatformError("unsupported", "list_windows not implemented")

    def resolution(self):
        raise PlatformError("unsupported", "resolution not implemented")

    def screen(self, max_width=None):
        raise PlatformError("unsupported", "screen not implemented")

    def focus(self, title):
        raise PlatformError("unsupported", "focus not implemented")

    def click(self, x, y, count=1):
        raise PlatformError("unsupported", "click not implemented")

    def drag(self, x1, y1, x2, y2):
        raise PlatformError("unsupported", "drag not implemented")

    def scroll(self, x, y, delta):
        raise PlatformError("unsupported", "scroll not implemented")

    def key(self, keys):
        raise PlatformError("unsupported", "key not implemented")

    def type_text(self, text):
        raise PlatformError("unsupported", "type not implemented")

    @staticmethod
    def exec_command(cmd, cwd=None, timeout=300):
        """执行命令是跨平台通用能力，放在基类。"""
        import time
        started = time.time()
        try:
            process = subprocess.run(
                cmd, shell=True, cwd=cwd, capture_output=True, timeout=timeout
            )
            stdout, stderr, exit_code = process.stdout, process.stderr, process.returncode
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or b""
            stderr = (exc.stderr or b"") + ("\n<timeout %ss>" % timeout).encode("utf-8")
            exit_code = None
        return {
            "cmd": cmd,
            "exit": exit_code,
            "stdout": _decode(stdout),
            "stderr": _decode(stderr),
            "elapsed": round(time.time() - started, 2),
        }


class UnsupportedProvider(DesktopProvider):
    """未实现平台：只保留 exec/manifest 类能力。"""

    def __init__(self, platform=None):
        self.platform = platform or "unknown"

    def capabilities(self):
        return {
            "exec": True,
            "windows": False,
            "resolution": False,
            "screen": False,
            "focus": False,
            "click": False,
            "double-click": False,
            "drag": False,
            "scroll": False,
            "key": False,
            "type": False,
        }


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
