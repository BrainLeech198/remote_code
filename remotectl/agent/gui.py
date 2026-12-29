"""被控端 GUI：服务控制、URL/token、授权请求处理、活动日志。

配对需同时满足：控制端显示 6 位码，被控端 GUI 人工核对并点击允许。
高风险动作（exec/batch）逐条弹列表，由人工允许或拒绝。
需要带 Tkinter 的 Python；核心 CLI 不依赖 Tkinter。
"""

import queue
import tkinter as tk
from tkinter import messagebox, ttk

from .runtime import AgentRuntime
from ..core import session, ports


class AgentGUI:
    def __init__(self, root, port=8765, token=None, tunnel=False):
        self.root = root
        self.initial_port = int(port)
        self.initial_token = token
        self.initial_tunnel = bool(tunnel)
        self.runtime = None
        self.pair_code_var = tk.StringVar()
        self._ui_queue = queue.Queue()
        self._build()
        self._schedule_drain()

    def _build(self):
        self.root.title("remotectl 被控端")
        self.root.geometry("820x720")
        self.root.minsize(760, 620)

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
        ttk.Label(config, text="端口（0 自动）").pack(side="left")
        self.port_var = tk.StringVar(value=str(self.initial_port))
        self.port_entry = ttk.Entry(config, textvariable=self.port_var, width=8)
        self.port_entry.pack(side="left", padx=(4, 12))
        self.tunnel_var = tk.BooleanVar(value=self.initial_tunnel)
        ttk.Checkbutton(config, text="同时启动 Cloudflare 隧道",
                        variable=self.tunnel_var).pack(side="left")

        url_frame = ttk.Frame(self.root, padding=(10, 8, 10, 0))
        url_frame.pack(fill="x")
        ttk.Label(url_frame, text="URL:", width=6).pack(side="left")
        self.url_var = tk.StringVar()
        ttk.Entry(url_frame, textvariable=self.url_var).pack(side="left", fill="x", expand=True)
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
        ttk.Button(token_frame, text="一键复制两行", command=self._copy_both).pack(side="left")

        self._build_pair_panel()
        self._build_approval_panel()
        self._build_log_panel()

    def _build_pair_panel(self):
        frame = ttk.LabelFrame(self.root, text="待配对请求（核对控制端显示的 6 位码后授权）",
                               padding=8)
        frame.pack(fill="x", padx=10, pady=4)
        self.pair_tree = ttk.Treeview(
            frame, columns=("code", "client", "label", "expires"),
            show="headings", height=3)
        for column, text, width in (
            ("code", "配对码", 90), ("client", "控制端", 140),
            ("label", "名称", 180), ("expires", "剩余秒", 90)):
            self.pair_tree.heading(column, text=text)
            self.pair_tree.column(column, width=width, anchor="w")
        self.pair_tree.pack(fill="x", side="left", expand=True)
        self.pair_tree.bind("<<TreeviewSelect>>", self._on_pair_select)

        buttons = ttk.Frame(frame)
        buttons.pack(side="right", padx=(8, 0))
        ttk.Label(buttons, text="核对码:").pack(anchor="w")
        ttk.Entry(buttons, textvariable=self.pair_code_var, width=10).pack()
        ttk.Button(buttons, text="允许配对", command=lambda: self._decide_pair(True)).pack(
            fill="x", pady=(4, 0))
        ttk.Button(buttons, text="拒绝", command=lambda: self._decide_pair(False)).pack(
            fill="x", pady=(2, 0))

    def _build_approval_panel(self):
        frame = ttk.LabelFrame(self.root, text="待审批高风险动作（exec / batch）", padding=8)
        frame.pack(fill="x", padx=10, pady=4)
        self.approval_tree = ttk.Treeview(
            frame, columns=("action", "args", "client", "expires"),
            show="headings", height=3)
        for column, text, width in (
            ("action", "动作", 110), ("args", "参数", 330),
            ("client", "来源", 110), ("expires", "剩余秒", 90)):
            self.approval_tree.heading(column, text=text)
            self.approval_tree.column(column, width=width, anchor="w")
        self.approval_tree.pack(fill="x", side="left", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(side="right", padx=(8, 0))
        ttk.Button(buttons, text="允许执行", command=lambda: self._decide_approval(True)).pack(
            fill="x")
        ttk.Button(buttons, text="拒绝", command=lambda: self._decide_approval(False)).pack(
            fill="x", pady=(2, 0))

    def _build_log_panel(self):
        frame = ttk.Frame(self.root, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="活动日志:").pack(anchor="w")
        inner = ttk.Frame(frame)
        inner.pack(fill="both", expand=True, pady=(4, 0))
        self.log = tk.Text(inner, height=10, wrap="word")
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

    def _schedule_drain(self):
        self._after_id = self.root.after(100, self._drain_queue)

    def close(self):
        if getattr(self, "_after_id", None):
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _drain_queue(self):
        try:
            while True:
                callback, args = self._ui_queue.get_nowait()
                callback(*args)
        except queue.Empty:
            pass
        finally:
            self._schedule_drain()

    def _ui(self, callback, *args):
        # Tkinter 只允许主线程操作控件；后台线程把回调放入队列。
        self._ui_queue.put((callback, args))

    def _on_pair_request(self, item):
        self._ui(self._append_log, "配对请求: code=%s client=%s label=%s" % (
            item.get("code"), item.get("client_id"), item.get("label")))
        self._ui(self._refresh_pending)

    def _on_approval_request(self, item):
        self._ui(self._append_log, "高风险审批请求: %s %s" % (
            item.get("action"), item.get("args")))
        self._ui(self._refresh_pending)

    def _refresh_pending(self):
        for tree in (self.pair_tree, self.approval_tree):
            for child in tree.get_children():
                tree.delete(child)
        if self.runtime is None or self.runtime.server is None:
            return
        items = self.runtime.server.auth.pending_items()
        import time
        now = time.time()
        for item in items["pairs"]:
            self.pair_tree.insert(
                "", "end", iid=item["request_id"],
                values=(item["code"], item["client_id"], item["label"],
                        max(0, int(item["expires_at"] - now))))
        for item in items["approvals"]:
            args = str(item["args"])
            if len(args) > 80:
                args = args[:77] + "..."
            self.approval_tree.insert(
                "", "end", iid=item["approval_id"],
                values=(item["action"], args, item["client_id"],
                        max(0, int(item["expires_at"] - now))))

    def _on_pair_select(self, _event=None):
        selected = self.pair_tree.selection()
        if not selected:
            return
        values = self.pair_tree.item(selected[0], "values")
        if values:
            self.pair_code_var.set(values[0])

    def _selected_pair_id(self):
        selected = self.pair_tree.selection()
        return selected[0] if selected else None

    def _selected_approval_id(self):
        selected = self.approval_tree.selection()
        return selected[0] if selected else None

    def _decide_pair(self, approve):
        if self.runtime is None or self.runtime.server is None:
            return
        request_id = self._selected_pair_id()
        if not request_id:
            messagebox.showinfo("remotectl", "请先选择一个配对请求")
            return
        ok, status = self.runtime.server.auth.decide_pair(
            request_id, self.pair_code_var.get().strip(), approve)
        if not ok:
            messagebox.showerror("remotectl", status)
            return
        self._append_log("配对决定: %s -> %s" % (request_id[:8], status))
        self.pair_code_var.set("")
        self._refresh_pending()

    def _decide_approval(self, approve):
        if self.runtime is None or self.runtime.server is None:
            return
        approval_id = self._selected_approval_id()
        if not approval_id:
            messagebox.showinfo("remotectl", "请先选择一个审批请求")
            return
        ok, status = self.runtime.server.auth.decide_approval(approval_id, approve)
        if not ok:
            messagebox.showerror("remotectl", status)
            return
        self._append_log("审批决定: %s -> %s" % (approval_id[:8], status))
        self._refresh_pending()

    def start(self):
        if self.runtime is not None and self.runtime.is_running():
            messagebox.showinfo("remotectl", "服务已经在运行")
            return
        try:
            port = int(self.port_var.get())
            if not 0 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("remotectl", "请输入 0–65535 的整数端口")
            return
        token = self.initial_token or session.load_agent_token()
        self.token_var.set(token)
        self.url_var.set("")
        self.runtime = AgentRuntime(
            port=port, token=token, use_tunnel=self.tunnel_var.get(),
            on_log=lambda text: self._ui(self._append_log, text),
            on_status=lambda text: self._ui(self._set_status, text),
            on_url=lambda url: self._ui(self.url_var.set, url),
            on_pair_request=self._on_pair_request,
            on_approval_request=self._on_approval_request,
        )
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        try:
            self.runtime.start(fallback=lambda: messagebox.askyesno(
                "端口不可用", f"端口 {port} 已被占用或受限。是否自动分配？取消后可手动修改。", parent=self.root))
        except OSError as exc:
            self.stop()
            if not ports.conflict(exc) or not port:
                messagebox.showerror("启动失败", str(exc))
            return
        self.port_entry.configure(state="disabled")
        self.port_var.set(str(self.runtime.port))
        self._refresh_pending()

    def stop(self):
        self.port_entry.configure(state="normal")
        if self.runtime is not None:
            try:
                self.runtime.stop()
            except OSError:
                self.url_var.set("")
                self.status_var.set("停止未完成，请重试")
                messagebox.showwarning("停止服务", "无法确认全部资源已关闭，请再次点击停止。", parent=self.root)
                return False
            self.runtime = None
        self.url_var.set("")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self._refresh_pending()

    def on_close(self):
        if self.stop() is False:
            return False
        self.close()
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
    from ..branding import set_window_icon
    root = tk.Tk()
    set_window_icon(root)
    app = AgentGUI(root, port=args.port, token=args.token, tunnel=args.tunnel)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
    return 0
