"""Windows local controls. Register one shortcut without observing other input."""
import ctypes
from ctypes import wintypes
import queue
import threading

KEYS = {"Ctrl+Alt+F10": 0x79, "Ctrl+Alt+F11": 0x7A, "Ctrl+Alt+F9": 0x78}


class LocalControls:
    def __init__(self, root, page, quit_app):
        self.root, self.page, self.quit = root, page, quit_app
        self.events = queue.SimpleQueue()
        self.stop = threading.Event()
        self.icon = None
        self.state = None
        self.worker = threading.Thread(target=self.listen, daemon=True)
        self.worker.start()
        self.tray = threading.Thread(target=self.run_tray, daemon=True)
        self.tray.start()
        self.poll()

    def emergency(self):
        page = self.page()
        server = page.service.server if page else None
        if server:
            try:
                server.pairing.revoke()
            finally:
                self.events.put(("stop", server))

    def listen(self):
        api = ctypes.WinDLL("user32", use_last_error=True)
        msg = wintypes.MSG()
        key = None
        try:
            while not self.stop.wait(.05):
                page = self.page()
                wanted = page.prefs["shortcut"] if page else None
                if wanted != key:
                    if key:
                        api.UnregisterHotKey(None, 1)
                    key = wanted
                    if key and not api.RegisterHotKey(None, 1, 0x4003, KEYS[key]):
                        self.events.put(("busy", key))
                while api.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):
                    if msg.wParam == 1:
                        self.emergency()
        finally:
            if key:
                api.UnregisterHotKey(None, 1)

    def run_tray(self):
        import pystray
        from PIL import Image, ImageDraw

        def badge(color):
            icon = Image.new("RGBA", (64, 64))
            draw = ImageDraw.Draw(icon)
            draw.rounded_rectangle((2, 5, 61, 49), radius=9, fill=color)
            draw.rectangle((15, 53, 49, 58), fill=color)
            draw.ellipse((22, 17, 42, 37), fill="white")
            return icon

        self.badges = [badge(c) for c in ("#2874bf", "#ce740b", "#c93340")]
        def ready(icon):
            icon.visible = True
            self.icon = icon
            if self.stop.is_set():
                icon.stop()

        pystray.Icon("Remote Code", self.badges[0], "Remote Code", menu=pystray.Menu(
            pystray.MenuItem("打开工作台", lambda: self.events.put(("show", None)), default=True),
            pystray.MenuItem("暂停 / 恢复本机授权", lambda: self.events.put(("pause", self.page()))),
            pystray.MenuItem("立即停止本机共享", self.emergency),
            pystray.MenuItem("退出", lambda: self.events.put(("quit", None))))).run(ready)

    def close_window(self):
        page = self.page()
        if page and page.prefs["to_tray"] and self.icon and self.tray.is_alive():
            self.root.withdraw()
        else:
            self.quit()

    def poll(self):
        page = self.page()
        while not self.events.empty():
            action, target = self.events.get()
            if action == "quit":
                self.quit()
                if self.stop.is_set():
                    return
            elif action == "show":
                self.root.deiconify()
                self.root.lift()
            elif page and action == "stop" and page.service.server is target:
                page.stop_share()
            elif page and action == "pause" and page is target:
                page.toggle_pause()
            elif page and action == "busy":
                page.status.set(f"{target} 注册失败，请在设置中更换紧急停止快捷键")
        self.timer = self.root.after(250, self.poll)
        if not self.icon or not self.tray.is_alive():
            if self.root.state() == "withdrawn":
                self.root.deiconify()
            return
        server = page.service.server if page else None
        pair = server.pairing if server else None
        active = bool(pair and pair.active and pair.token and not pair.claim_deadline)
        index = 2 if active else int(bool(server))
        state = ("未共享", "正在共享", "已暂停" if active and pair.paused else "已连接控制端")[index]
        if state != self.state:
            previous = self.state
            self.state = state
            self.icon.title = "Remote Code · " + state
            self.icon.icon = self.badges[index]
            if previous and page and page.prefs["notify"]:
                self.icon.notify(state, "Remote Code")

    def close(self):
        self.stop.set()
        if self.icon:
            self.icon.stop()
        self.worker.join(timeout=1)
