"""控制端 GUI：会话管理、发起配对、动作执行与结果查看。

AI agent 仍使用 CLI / HTTP API；本界面供人工在控制端发起授权与观察结果。
需要带 Tkinter 的 Python。
"""

import json
import queue
import threading
import tkinter as tk
import uuid
from tkinter import messagebox, ttk

from ..core import envelope, manifest, session
from .client import RemoteClient, request_pair, wait_for_pair


class ControllerGUI:
    def __init__(self, root):
        self.root = root
        self._queue = queue.Queue()
        self._build()
        self._schedule_drain()
        self._refresh_sessions()

    def _build(self):
        self.root.title("remotectl 控制端")
        self.root.geometry("820x720")
        self.root.minsize(760, 620)

        session_frame = ttk.LabelFrame(self.root, text="会话与配对", padding=8)
        session_frame.pack(fill="x", padx=10, pady=6)
        ttk.Label(session_frame, text="会话名:").grid(row=0, column=0, sticky="w")
        self.name_var = tk.StringVar(value="dev")
        ttk.Entry(session_frame, textvariable=self.name_var, width=16).grid(row=0, column=1)
        ttk.Label(session_frame, text="URL:").grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.url_var = tk.StringVar()
        ttk.Entry(session_frame, textvariable=self.url_var, width=42).grid(
            row=0, column=3, sticky="ew")
        ttk.Label(session_frame, text="Token:").grid(row=1, column=0, sticky="w")
        self.token_var = tk.StringVar()
        ttk.Entry(session_frame, textvariable=self.token_var, show="*", width=16).grid(
            row=1, column=1)
        ttk.Label(session_frame, text="显示名:").grid(row=1, column=2, sticky="w", padx=(8, 0))
        self.label_var = tk.StringVar(value="controller-gui")
        ttk.Entry(session_frame, textvariable=self.label_var, width=20).grid(
            row=1, column=3, sticky="w")
        session_frame.columnconfigure(3, weight=1)
        button_bar = ttk.Frame(session_frame)
        button_bar.grid(row=2, column=0, columnspan=4, pady=(8, 0), sticky="w")
        ttk.Button(button_bar, text="发起配对", command=self.start_pair).pack(side="left")
        ttk.Button(button_bar, text="保存当前会话",
                   command=self.save_session).pack(side="left", padx=6)
        ttk.Button(button_bar, text="刷新会话",
                   command=self._refresh_sessions).pack(side="left")
        ttk.Button(button_bar, text="删除会话",
                   command=self.delete_session).pack(side="left", padx=6)

        self.session_list = tk.Listbox(session_frame, height=4)
        self.session_list.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.session_list.bind("<<ListboxSelect>>", self._on_session_select)

        self.pair_var = tk.StringVar(value="尚未配对")
        ttk.Label(session_frame, textvariable=self.pair_var,
                  foreground="#2e7d32").grid(row=4, column=0, columnspan=4, sticky="w")

        action_frame = ttk.LabelFrame(self.root, text="远程动作", padding=8)
        action_frame.pack(fill="x", padx=10, pady=6)
        ttk.Label(action_frame, text="动作:").pack(side="left")
        self.action_var = tk.StringVar(value="health")
        self.action_combo = ttk.Combobox(
            action_frame, textvariable=self.action_var,
            values=manifest.names(), state="readonly", width=16)
        self.action_combo.pack(side="left", padx=(4, 10))
        ttk.Label(action_frame, text="参数 JSON:").pack(side="left")
        self.args_var = tk.StringVar(value="{}")
        ttk.Entry(action_frame, textvariable=self.args_var).pack(
            side="left", fill="x", expand=True)
        ttk.Button(action_frame, text="执行", command=self.execute_action).pack(
            side="left", padx=6)
        quick = ttk.Frame(action_frame)
        quick.pack(side="left", padx=(10, 0))
        for label, action, args in (
            ("health", "health", {}),
            ("windows", "windows", {}),
            ("resolution", "resolution", {}),
            ("screen", "screen", {}),
        ):
            ttk.Button(quick, text=label, command=lambda a=action, p=args: self.execute(a, p)
                       ).pack(side="left", padx=2)

        result_frame = ttk.LabelFrame(self.root, text="结果", padding=8)
        result_frame.pack(fill="both", expand=True, padx=10, pady=6)
        self.result_text = tk.Text(result_frame, wrap="word", height=18)
        scroll = ttk.Scrollbar(result_frame, orient="vertical",
                               command=self.result_text.yview)
        self.result_text.configure(yscrollcommand=scroll.set)
        self.result_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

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
                kind, payload = self._queue.get_nowait()
                if kind == "pair":
                    self._on_pair_message(payload)
                elif kind == "result":
                    self._show_result(payload)
                elif kind == "sessions":
                    self._show_sessions(payload)
        except queue.Empty:
            pass
        finally:
            self._schedule_drain()

    def _post(self, kind, payload):
        self._queue.put((kind, payload))

    def _refresh_sessions(self):
        self._post("sessions", session.list_profiles())

    def _show_sessions(self, payload):
        self.session_list.delete(0, "end")
        for name in sorted(payload.get("profiles", {})):
            self.session_list.insert("end", name)

    def _on_session_select(self, _event=None):
        selected = self.session_list.curselection()
        if not selected:
            return
        name = self.session_list.get(selected[0])
        url, token, _source = session.get_connection(name)
        if url:
            self.name_var.set(name)
            self.url_var.set(url)
            self.token_var.set(token or "")

    def save_session(self):
        name, url, token = (self.name_var.get().strip(), self.url_var.get().strip(),
                            self.token_var.get().strip())
        if not all((name, url, token)):
            messagebox.showerror("remotectl", "会话名、URL、Token 都不能为空")
            return
        session.set_profile(name, url, token)
        self.pair_var.set("已保存会话: " + name)
        self._refresh_sessions()

    def delete_session(self):
        name = self.name_var.get().strip()
        if name and session.delete_profile(name):
            self.pair_var.set("已删除会话: " + name)
            self._refresh_sessions()

    def start_pair(self):
        url = self.url_var.get().strip()
        name = self.name_var.get().strip()
        if not url or not name:
            messagebox.showerror("remotectl", "请先填写 URL 和会话名")
            return
        self.pair_var.set("配对请求已发出，等待被控端授权 ...")
        client_id = uuid.uuid4().hex
        threading.Thread(
            target=self._pair_worker, args=(url, name, client_id), daemon=True
        ).start()

    def _pair_worker(self, url, name, client_id):
        started = request_pair(url, client_id=client_id, label=self.label_var.get())
        if not started.get("ok"):
            self._post("pair", {"status": "error", "message": started.get("error")})
            return
        code = started["data"]["code"]
        self._post("pair", {"status": "pending", "code": code})
        result = wait_for_pair(url, started["data"]["request_id"], timeout=300)
        if not result.get("ok"):
            self._post("pair", {"status": "error", "message": result.get("error")})
            return
        status = (result.get("data") or {}).get("status")
        if status != "approved":
            self._post("pair", {"status": "rejected", "code": code})
            return
        token = (result.get("data") or {}).get("token")
        session.set_profile(name, url, token)
        self._post("pair", {"status": "approved", "code": code, "name": name})
        self._post("sessions", session.list_profiles())

    def _on_pair_message(self, item):
        status = item.get("status")
        if status == "pending":
            self.pair_var.set("配对码 %s — 请在被控端 GUI 核对并点击允许" % item["code"])
        elif status == "approved":
            self.token_var.set(session.get_connection(item["name"])[1] or "")
            self.pair_var.set("配对成功，已保存会话: %s (码 %s)" % (
                item["name"], item["code"]))
        elif status == "rejected":
            self.pair_var.set("配对被拒绝 (码 %s)" % item.get("code"))
        else:
            self.pair_var.set("配对失败: %s" % item.get("message"))

    def call_sync(self, action, args=None):
        url = self.url_var.get().strip()
        token = self.token_var.get().strip()
        if not url or not token:
            return envelope.failure("no_session", "请先配对或选择已有会话")
        return RemoteClient(url, token).call(action, args or {})

    def execute(self, action, args=None):
        threading.Thread(target=self._execute_worker, args=(action, args or {}),
                         daemon=True).start()

    def execute_action(self):
        try:
            args = json.loads(self.args_var.get() or "{}")
        except ValueError as exc:
            self._show_result(envelope.failure("bad_request", str(exc)))
            return
        if not isinstance(args, dict):
            self._show_result(envelope.failure("bad_request", "参数必须是 JSON 对象"))
            return
        self.execute(self.action_var.get(), args)

    def _execute_worker(self, action, args):
        self._post("result", self.call_sync(action, args))

    def _show_result(self, result):
        self.result_text.insert("end", json.dumps(result, ensure_ascii=False, indent=2) + "\n\n")
        self.result_text.see("end")


def run_controller_gui(args):
    from ..branding import set_window_icon
    root = tk.Tk()
    set_window_icon(root)
    app = ControllerGUI(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (app.close(), root.destroy()))
    root.mainloop()
    return 0
