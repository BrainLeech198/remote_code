"""Local controls for an active LAN session."""
import tkinter as tk
from tkinter import ttk


class ControlBar:
    def __init__(self, page):
        self.page = page
        self.window = None
        self.position = None
        self.pinned = tk.BooleanVar(master=page.frame, value=True)

    def close(self):
        if self.window is not None:
            self.position = self.window.geometry()
            self.window.destroy()
            self.window = None

    def render(self, pairing):
        if not pairing or not pairing.token or pairing.claim_deadline or not pairing.active:
            self.close()
            return
        if self.window is None:
            win = self.window = tk.Toplevel(self.page.frame)
            win.title("Remote Code · 本机授权")
            win.attributes("-topmost", self.pinned.get())
            win.resizable(False, False)
            if self.position:
                win.geometry(self.position)
            win.protocol("WM_DELETE_WINDOW", self.show_main)
            self.text = ttk.Label(win, padding=6, wraplength=480)
            self.text.pack(anchor="w")
            controls = ttk.Frame(win, padding=(6, 0, 6, 6))
            controls.pack(fill="x")
            ttk.Checkbutton(controls, text="置顶", variable=self.pinned,
                            command=lambda: win.attributes("-topmost", self.pinned.get())).pack(side="left")
            self.pause = ttk.Button(controls, command=self.page.toggle_pause)
            self.pause.pack(side="left")
            for label, command in (("终止受管命令", self.page.cancel_commands),
                                   ("操作记录", self.show_main), ("立即断开", self.page.stop_share)):
                ttk.Button(controls, text=label, command=command).pack(side="left", padx=2)
        self.pause.configure(text="恢复操作" if pairing.paused else "暂停操作")
        self.text.configure(text=self.page.remote_control_status.get() + "\n" +
                            self.page.audit_view.summary.get())

    def show_main(self):
        root = self.page.frame.winfo_toplevel()
        root.deiconify()
        root.lift()
        self.page.tabs.select(self.page.audit_view.page)
