"""被控端 GUI：启动/停止服务与隧道、显示并复制 URL/token、查看活动日志。

需要带 Tkinter 的 Python（例如 python.org 安装包）。核心 CLI 不依赖 Tkinter。
"""

import tkinter as tk
from tkinter import messagebox, ttk

from .runtime import AgentRuntime
from ..core import session


class AgentGUI:
    def __init__(self, root, port=8765, token=None, tunnel=False):
        self.root = root
        self.initial_port = int(port)
        self.initial_token = token
        self.initial_tunnel = bool(tunnel)
        self.runtime = None
        self._build()

    def _build(self):
        self.root.title("remotectl 被控端")
        self.root.geometry("760x520")
        self.root.minsize(680, 440)

        top = ttk.Frame(self.root, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="状态:").pack(side="left")
        self.status_var = tk.StringVar(value="stopped")
        self.status_label = tk.Label(top, textvariable=self.status_var, fg="#c0392b")
        self.status_label.pack(side="left", padx=(4, 12))
        self.start_button = ttk.Button(top, text="启动", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(top, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        ttk.Button(top, text="清空日志", command=self.clear_log).pack(side="right")

        config = ttk.Frame(self.root, padding=(10, 0))
        config.pack(fill="x")
        ttk.Label(config, text="端口:").pack(side="left")
        self.port_var = tk.StringVar(value=str(self.initial_port))
        ttk.Entry(config, textvariable=self.port_var, width=8).pack(side="left", padx=(4, 12))
        self.tunnel_var = tk.BooleanVar(value=self.initial_tunnel)
        ttk.Checkbutton(config, text="同时启动 Cloudflare 隧道",
                        variable=self.tunnel_var).pack(side="left")

        url_frame = ttk.Frame(self.root, padding=(10, 8, 10, 0))
        url_frame.pack(fill="x")
        ttk.Label(url_frame, text="URL:", width=6).pack(side="left")
        self.url_var = tk.StringVar()
        ttk.Entry(url_frame, textvariable=self.url_var).pack(
            side="left", fill="x", expand=True)
        ttk.Button(url_frame, text="复制 URL",
                   command=lambda: self._copy(self.url_var.get())).pack(side="left", padx=4)

        token_frame = ttk.Frame(self.root, padding=(10, 4, 10, 8))
        token_frame.pack(fill="x")
        ttk.Label(token_frame, text="Token:", width=6).pack(side="left")
        self.token_var = tk.StringVar()
        ttk.Entry(token_frame, textvariable=self.token_var, show="*").pack(
            side="left", fill="x", expand=True)
        ttk.Button(token_frame, text="复制 Token",
                   command=lambda: self._copy(self.token_var.get())).pack(side="left", padx=4)
        ttk.Button(token_frame, text="一键复制两行",
                   command=self._copy_both).pack(side="left")

        log_frame = ttk.Frame(self.root, padding=10)
        log_frame.pack(fill="both", expand=True)
        ttk.Label(log_frame, text="活动日志:").pack(anchor="w")
        inner = ttk.Frame(log_frame)
        inner.pack(fill="both", expand=True, pady=(4, 0))
        self.log = tk.Text(inner, height=14, wrap="word")
        scrollbar = ttk.Scrollbar(inner, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        self.log.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

    def _set_status(self, text):
        self.status_var.set(text)
        color = "#2e7d32" if text == "running" else (
            "#c0392b" if text in ("stopped", "tunnel-error") else "#e67e22")
        self.status_label.configure(fg=color)

    def _append_log(self, text):
        self.log.insert("end", text + "\n")
        self.log.see("end")

    def _ui(self, callback, *args):
        self.root.after(0, lambda: callback(*args))

    def start(self):
        if self.runtime is not None and self.runtime.is_running():
            messagebox.showinfo("remotectl", "服务已经在运行")
            return
        try:
            port = int(self.port_var.get())
        except ValueError:
            messagebox.showerror("remotectl", "端口必须是整数")
            return
        token = self.initial_token or session.load_agent_token()
        self.token_var.set(token)
        self.url_var.set("")
        self.runtime = AgentRuntime(
            port=port, token=token, use_tunnel=self.tunnel_var.get(),
            on_log=lambda text: self._ui(self._append_log, text),
            on_status=lambda text: self._ui(self._set_status, text),
            on_url=lambda url: self._ui(self.url_var.set, url),
        )
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.runtime.start()

    def stop(self):
        if self.runtime is not None:
            self.runtime.stop()
            self.runtime = None
        self.url_var.set("")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def on_close(self):
        self.stop()
        self.root.destroy()

    def _copy(self, text):
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()

    def _copy_both(self):
        self._copy("AGENT_URL=%s\nAGENT_TOKEN=%s" % (
            self.url_var.get(), self.token_var.get()))

    def clear_log(self):
        self.log.delete("1.0", "end")


def run_gui(args):
    root = tk.Tk()
    app = AgentGUI(root, port=args.port, token=args.token, tunnel=args.tunnel)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
    return 0
