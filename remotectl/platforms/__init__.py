"""平台 provider 选择入口。

接口层只依赖 DesktopProvider 抽象；Windows 先实现 win32 provider，
Linux/macOS 后续新增 provider 即可，不需要改 AI agent 侧的动作名。
"""

import sys

from .base import DesktopProvider, PlatformError, UnsupportedProvider


def get_provider():
    """返回当前平台的桌面 provider。"""
    if sys.platform.startswith("win"):
        from .win32 import Win32Provider
        return Win32Provider()
    return UnsupportedProvider(platform=sys.platform)


__all__ = ["DesktopProvider", "PlatformError", "UnsupportedProvider", "get_provider"]
