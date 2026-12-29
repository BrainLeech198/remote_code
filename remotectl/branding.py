"""Shared Windows branding for source and PyInstaller launches."""
from pathlib import Path
import sys

ROOT = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1] / "packaging" / "lan"
ICON = ROOT / "assets" / "lemon-eclipse.ico"


def set_window_icon(root):
    if sys.platform == "win32" and ICON.is_file():
        root.iconbitmap(default=str(ICON))


def tray_icons():
    from PIL import Image, ImageDraw
    with Image.open(ICON) as image:
        base = image.ico.getimage((64, 64)).convert("RGBA")
    icons = [base]
    for color in ("#f59e0b", "#ef3340"):
        marked = base.copy()
        ImageDraw.Draw(marked).ellipse((40, 40, 63, 63), fill=color, outline="white", width=3)
        icons.append(marked)
    return icons
