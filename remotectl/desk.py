"""Desktop navigation, local preferences and selected-session diagnostics."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from . import __version__
from .controller.diagnostics import inspect_target
from .core import lan
from .setup_help import open_setup_help
from .task_view import TaskView
from .preview import Preview
from .local_controls import KEYS

VIRTUAL = re.compile("vmware|virtual|hyper-v|vethernet|vpn|wsl|wireguard|tailscale|tap-|zerotier|虚拟", re.I)
DEFAULTS = dict(theme="跟随系统", name="我的电脑", port=8765, nic="", heartbeat=3, timeout=4,
                shortcut="Ctrl+Alt+F10", notify=True, to_tray=False, retry=True, rate=0, workers=2, recent=[], favorites=[])


def config_path():
    return Path.home() / ".remotectl" / "desktop.json"


def load_settings():
    defaults = {**DEFAULTS, "recent": [], "favorites": []}
    try:
        values = json.loads(config_path().read_text(encoding="utf8"))
        if not isinstance(values, dict):
            return defaults
        for key in defaults:
            if type(values.get(key)) is type(defaults[key]):
                defaults[key] = values[key]
        validate(defaults)
        for key in ("recent", "favorites"):
            defaults[key] = [address for address in defaults[key] if isinstance(address, str)][:32]
        return defaults
    except (ValueError, OSError, TypeError):
        return {**DEFAULTS, "recent": [], "favorites": []}


def validate(values):
    if values["shortcut"] not in KEYS:
        raise ValueError()
    limits = dict(port=(0, 65535), heartbeat=(1, 60), timeout=(1, 60), workers=(1, 4), rate=(0, 1000000))
    for key, (low, high) in limits.items():
        if not low <= values[key] <= high:
            raise ValueError()
    if not values["name"].isprintable() or not 1 <= len(values["name"]) <= 64:
        raise ValueError()


def save_settings(values):
    validate(values)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False) as f:
        json.dump(values, f, ensure_ascii=False, indent=2)
        tmp = Path(f.name)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def theme(root, choice):
    dark = choice == "深色"
    if choice == "跟随系统" and os.name == "nt":
        import winreg
        try:
            key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                dark = not winreg.QueryValueEx(handle, "AppsUseLightTheme")[0]
        except OSError:
            pass
    bg, card, fg, muted, edge, hover = (
        ("#17212e", "#202e3e", "#ebf2fa", "#aabed2", "#384a60", "#32465d") if dark else
        ("#f2f5fa", "#ffffff", "#192b40", "#50647c", "#d5deea", "#e2ebf8"))
    style = ttk.Style(root)
    if style.theme_use() != "clam":
        style.theme_use("clam")
    root.configure(background=bg)
    style.configure(".", background=bg, foreground=fg, fieldbackground=card, bordercolor=edge,
                    lightcolor=edge, darkcolor=edge, troughcolor=bg, font=("Microsoft YaHei UI", 10))
    style.configure("Title.TLabel", font=("Microsoft YaHei UI", 14, "bold"))
    style.configure("Muted.TLabel", foreground=muted)
    style.configure("TButton", padding=(8, 5), background=card)
    style.map("TButton", background=[("active", hover)], foreground=[("disabled", "#8795a5")])
    style.configure("Accent.TButton", background="#1462bd", foreground="white", bordercolor="#1462bd")
    style.map("Accent.TButton", background=[("active", "#084eaa")])
    style.configure("Danger.TButton", foreground="#ffffff", background="#b52d36")
    style.map("Danger.TButton", background=[("active", "#911622")])
    for widget in ("TCombobox", "TEntry", "TSpinbox"):
        style.map(widget, fieldbackground=[("readonly", card)], foreground=[("readonly", fg)])
    for widget in ("TCheckbutton", "TRadiobutton"):
        style.map(widget, background=[("active", hover)])
    style.configure("Treeview", rowheight=max(26, int(root.winfo_fpixels("19p"))), background=card)
    style.map("Treeview", background=[("selected", "#195fb0")], foreground=[("selected", "white")])
    style.configure("Treeview.Heading", background=hover, padding=4)
    style.layout("Work.TNotebook", [("Notebook.client", {"sticky": "nsew"})])
    style.layout("Work.TNotebook.Tab", [])
    root.option_add("*TCombobox*Listbox.background", card)
    root.option_add("*TCombobox*Listbox.foreground", fg)
    root.option_add("*Text.background", card)
    root.option_add("*Text.foreground", fg)
    root.option_add("*Text.insertBackground", fg)


class Desk:
    def __init__(self, page):
        self.page = page
        self.writer = ThreadPoolExecutor(max_workers=1)
        self.jobs = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workspace")
        self.events = queue.SimpleQueue()
        self.report = {}
        self.buttons = {}
        self.active = ""
        self.summary = tk.StringVar(value="未连接")
        self.route = tk.StringVar()
        self.diagnosing = False
        self.overview = self.new("总览")
        self.diag = self.new("网络诊断")
        self.options = self.new("设置")
        self.mcp = self.new("MCP 接入")
        self.tasks = TaskView(self)
        self.preview = Preview(self)
        self.home()
        self.diagnostics()
        self.preferences()
        self.codex()

    def new(self, text):
        frame = ttk.Frame(self.page.tabs, padding=(14, 10))
        self.page.tabs.add(frame, text=text)
        return frame

    def submit(self, work, done):
        future = self.jobs.submit(work)
        future.add_done_callback(lambda f: self.events.put((f, done)))

    def poll(self):
        if self.page.closing:
            return
        while not self.events.empty():
            task, done = self.events.get()
            try:
                done(task.result())
            except Exception:
                self.diagnosing = False
                self.page.status.set("操作未完成，请检查本机设置或所选会话")
        self.timer = self.page.frame.after(120, self.poll)

    def mount(self, side):
        page = self.page
        self.side = side

        tk.Label(side, text="Remote Code", anchor="w", bg="#13263d", fg="#eef6ff",
                 font=("Segoe UI", 14, "bold"), padx=14, pady=12).pack(fill="x")
        tk.Label(side, text=f"Windows   /   v{__version__}", bg="#13263d", fg="#92afcb",
                 padx=10, pady=6).pack(side="bottom")
        nav = tk.Frame(side, bg="#13263d")
        nav.pack(fill="both", expand=True, padx=6)
        nav.columnconfigure(0, weight=1)
        tabs = page.tabs
        pages = {tabs.tab(k,"text"): k for k in tabs.tabs()}
        for label in ("总览", "连接设备", "共享与授权", "远程桌面", "文件管理", "远程任务", "操作记录",
                      "连接质量", "网络诊断", "MCP 接入", "开发工具", "设置"):
            if label not in pages:
                continue
            key = pages[label]
            btn = tk.Button(nav, text=label, anchor="w", bg="#13263d", fg="#c9daed", padx=17, pady=5,
                            font=("Microsoft YaHei UI", 10), relief="flat", bd=0, activebackground="#254565",
                            activeforeground="white", command=lambda k=key: tabs.select(k))
            nav.rowconfigure(len(self.buttons), weight=1, uniform="nav")
            btn.grid(row=len(self.buttons), column=0, sticky="nsew", pady=1)
            self.buttons[key] = btn
        tabs.bind("<<NotebookTabChanged>>", self.navigate, add="+")
        tabs.select(self.overview)
        self.navigate()
        self.poll()

    def navigate(self, event=None):
        key = self.page.tabs.select()
        for name, button in self.buttons.items():
            button.configure(bg="#215ca4" if name == key else "#13263d",
                             fg="white" if name == key else "#c9daed")
        self.active = key
        if key != str(self.preview.page):
            self.preview.control.set(False)
        if key == str(self.tasks.page):
            self.tasks.refresh()

    def home(self):
        page = self.page
        box = self.overview
        ttk.Label(box, text="设备工作台", style="Title.TLabel").pack(anchor="w")
        ttk.Label(box, textvariable=self.summary, wraplength=760, style="Muted.TLabel").pack(anchor="w", pady=8)
        choices = ttk.Frame(box)
        choices.pack(fill="x")
        for index, (title, hint, dest) in enumerate((
                ("控制其他设备", "搜索局域网或手动输入地址", page.devices),
                ("允许控制本机", "选择网卡，启动共享并逐次核对授权", page.sharing))):
            choices.columnconfigure(index, weight=1, uniform="role")
            card = ttk.Frame(choices, padding=10, relief="solid")
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 8))
            ttk.Button(card, text=title, style="Accent.TButton",
                       command=lambda d=dest: page.tabs.select(d)).pack(fill="x")
            ttk.Label(card, text=hint, style="Muted.TLabel", wraplength=300).pack(anchor="w", pady=(6,0))
        ttk.Label(box, text="最近设备与收藏", style="Title.TLabel").pack(anchor="w", pady=(14, 6))
        self.recent = ttk.Treeview(box, show="headings", columns=("address", "favorite"), height=4)
        for key, title in (("address", "地址 · 每次重新核对证书"), ("favorite", "收藏")):
            self.recent.heading(key, text=title)
        self.recent.pack(fill="both", expand=True)
        self.recent.bind("<Double-1>", lambda _: self.reopen())
        row = ttk.Frame(box)
        row.pack(fill="x", pady=6)
        for label, callback in (("重新申请", self.reopen), ("收藏 / 取消", self.favorite),
                                ("移除", self.forget), ("接入 Codex", page.connect_selected)):
            ttk.Button(row, text=label, command=callback).pack(side="left", padx=(0,5))
        ttk.Button(row, text="实时桌面", command=self.qt_preview).pack(side="left")
        ttk.Button(row, text="断开所选会话", command=page.disconnect).pack(side="right")
        self.show_recent()

    def show_recent(self):
        prefs = self.page.prefs
        self.recent.delete(*self.recent.get_children())
        for address in dict.fromkeys(prefs["favorites"] + prefs["recent"]):
            if address:
                self.recent.insert("", "end", iid=address, values=(
                    address, "★" if address in prefs["favorites"] else "—"))

    def persist(self):
        prefs = self.page.prefs
        future = self.writer.submit(save_settings, json.loads(json.dumps(prefs)))
        future.add_done_callback(lambda f: self.events.put((f, lambda _: None)))
        self.show_recent()

    def remember(self, target):
        address = "%s:%s" % target
        prefs = self.page.prefs
        prefs["recent"] = [address] + [a for a in prefs["recent"] if a != address][:15]
        self.persist()
        self.page.tabs.select(self.overview)
        self.run_checks()

    def favorite(self):
        values = self.page.prefs["favorites"]
        for address in self.recent.selection():
            values.remove(address) if address in values else values.append(address)
        self.persist()

    def forget(self):
        for address in self.recent.selection():
            for key in ("recent", "favorites"):
                if address in self.page.prefs[key]:
                    self.page.prefs[key].remove(address)
        self.persist()

    def open_workspace(self):
        from importlib.util import find_spec
        if find_spec("PySide6"):
            self.qt_preview()
        else:
            self.page.tabs.select(self.preview.page)
            self.preview.update()
            self.preview.auto.set(True)
            self.preview.capture()

    def qt_preview(self):
        from importlib.util import find_spec
        from .core import mcp_sessions
        name = self.page.sessions.get(self.page.session_picker.get())
        if not name:
            return messagebox.showinfo("Qt 预览", "请先选择已配对的会话")
        if not find_spec("PySide6"):
            return messagebox.showinfo("Qt 预览", "请先安装 requirements-qt.txt 中的依赖")
        try:
            ref, _ = mcp_sessions.bind(name)
            command = [sys.executable]
            if not getattr(sys, "frozen", False):
                command.extend(["-m", "remotectl.ui"])
            subprocess.Popen([*command, "--session", name, ref.session_id],
                             cwd=Path(__file__).resolve().parents[1])
        except (OSError, ValueError, KeyError):
            messagebox.showerror("Qt 预览", "无法打开会话，请检查配对和授权")

    def reopen(self):
        for address in self.recent.selection()[:1]:
            try:
                ip, port = address.split(":")
                self.page.open_pair(lan.private_ip(ip), int(port))
            except ValueError:
                self.page.status.set("地址无效，请移除这条记录")

    def diagnostics(self):
        row = ttk.Frame(self.diag)
        row.pack(fill="x")
        ttk.Button(row, text="检查所选会话", style="Accent.TButton", command=self.run_checks).pack(side="left")
        ttk.Button(row, text="导出脱敏报告", command=self.export).pack(side="left", padx=6)
        ttk.Label(self.diag, textvariable=self.route, wraplength=760).pack(anchor="w", pady=6)
        self.details = ttk.Treeview(self.diag, columns=("item", "result"), show="headings", height=8)
        self.details.heading("item", text="检查项")
        self.details.heading("result", text="结果与处理建议")
        self.details.column("item", width=170, stretch=False)
        self.details.column("result", width=360)
        scroll = ttk.Scrollbar(self.diag, command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.details.pack(fill="both", expand=True)

    def run_checks(self):
        page = self.page
        if self.diagnosing:
            return
        self.diagnosing = True
        name = page.sessions.get(page.session_picker.get())
        try:
            interface = page.selected_interface()
        except ValueError:
            interface = None
        self.route.set("正在检查本机和当前目标…")
        listening = bool(page.service.server)
        timeout = page.prefs["timeout"]

        def display(result):
            self.diagnosing = False
            if name != page.sessions.get(page.session_picker.get()):
                self.route.set("会话已变化，请重新检查")
                return
            self.report, route = result
            monitor = page.network.monitor
            if monitor and monitor.name == name:
                self.report["心跳恢复次数"] = monitor.recoveries
                last = monitor.last_error
                if last:
                    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last[0]))
                    self.report["最近心跳异常"] = f"{when} · {last[1]}"
                else:
                    self.report["最近心跳异常"] = "本次监测暂无异常记录"
            self.route.set(route or "暂无实际路由信息")
            self.details.delete(*self.details.get_children())
            for key, value in self.report.items():
                self.details.insert("", "end", values=(key, value))
            self.mcp_status.set("  ·  ".join(str(self.report.get(k, "")) for k in
                                ("MCP 配置", "MCP 进程", "MCP 会话", "远程会话")))
        self.submit(lambda: inspect_target(name, interface, listening, timeout), display)

    def export(self):
        if not self.report:
            self.route.set("请先执行一次检查")
            return
        path = filedialog.asksaveasfilename(parent=self.diag, defaultextension=".json",
                                            initialfile="RemoteCode-diagnostics.json")
        if path:
            raw = json.dumps(self.report, ensure_ascii=False, indent=2)
            self.submit(lambda: Path(path).write_text(raw, encoding="utf8"),
                        lambda _: self.route.set("已导出检查结果，不包含地址、会话编号或凭据"))

    def codex(self):
        page = self.page
        ttk.Label(self.mcp, text="Codex · 动态会话", style="Title.TLabel").pack(anchor="w")
        self.mcp_status = tk.StringVar(value="尚未检查")
        ttk.Label(self.mcp, textvariable=self.mcp_status, wraplength=660).pack(anchor="w", pady=10)
        ttk.Label(self.mcp, text="1   在连接设备中配对并选择会话。\n\n"
                  "2   接入后，首次配置或从固定入口升级时重新加载 MCP。\n\n"
                  "3   调用 remote_list_sessions 核对设备，再指定 session_id 查询 remote_connection_status。\n\n"
                  "4   需要交换文件时，在文件管理中单独授权目录。", wraplength=640).pack(anchor="w")
        row = ttk.Frame(self.mcp)
        row.pack(fill="x", pady=16)
        for text, fn in (("接入所选会话",page.connect_selected), ("刷新状态",self.run_checks),
                         ("使用说明", lambda: open_setup_help(page.frame))):
            ttk.Button(row, text=text, command=fn).pack(side="left", padx=3)

    def preferences(self):
        page = self.page
        form = self.options
        self.fields = {}
        for i, (key, label) in enumerate((("theme", "主题"), ("name", "默认设备名称"),
                                        ("port", "默认共享端口 · 0 自动"), ("nic", "默认网卡名称"),
                                        ("heartbeat", "心跳间隔 · 1–60 秒"), ("timeout", "连接超时 · 1–60 秒"),
                                        ("workers", "并发传输 · 1–4"), ("rate", "单文件限速 KiB/s · 0 不限"),
                                        ("shortcut", "停止共享快捷键"))):
            ttk.Label(form, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=5)
            var = self.fields[key] = tk.StringVar(value=page.prefs[key])
            if key == "shortcut":
                field = ttk.Combobox(form, textvariable=var, state="readonly", values=tuple(KEYS))
            elif key == "theme":
                field = ttk.Combobox(form, textvariable=var, state="readonly", values=("跟随系统","浅色","深色"))
            else:
                field = ttk.Entry(form, textvariable=var)
            field.grid(row=i, column=1, sticky="ew", padx=8, pady=4)
        self.flags = {}
        for i, (key, label) in enumerate((("retry","心跳中断后有限重连"), ("notify","托盘状态通知"),
                                          ("to_tray","关闭窗口时收至托盘")), 9):
            flag = self.flags[key] = tk.BooleanVar(value=page.prefs[key])
            ttk.Checkbutton(form, text=label, variable=flag).grid(row=i, column=0, sticky="w")
        ttk.Button(form, text="保存设置", command=self.save).grid(row=11, column=1, sticky="ew", pady=8)
        ttk.Label(form, text="网络和传输偏好在下次进入工作台后生效。启动程序不会自动共享或授权。",
                  wraplength=560).grid(row=12, column=0, columnspan=2, sticky="w")

    def save(self):
        prefs = self.page.prefs.copy()
        try:
            for key, var in self.fields.items():
                prefs[key] = type(DEFAULTS[key])(var.get().strip())
            prefs.update({key: flag.get() for key, flag in self.flags.items()})
            validate(prefs)
        except ValueError:
            return messagebox.showerror("设置", "请按标示范围填写，名称为 1–64 个可显示字符。")
        self.page.prefs = prefs
        theme(self.page.frame.winfo_toplevel(), prefs["theme"])
        self.persist()
        self.page.status.set("设置已更新")

    def update(self):
        page = self.page
        self.preview.update()
        if self.tasks.session != self.tasks.selected():
            self.tasks.reset()
        monitor = page.network.monitor
        current = page.session_picker.get()
        self.summary.set(f"{current}   ·   {page.network.client.cget('text')}" if current and monitor
                         else "选择工作方式。搜索设备不会开放本机控制权限。")
        count = len(page.pending_requests)
        self.buttons[str(page.sharing)].configure(text=f"共享与授权  {count}" if count else "共享与授权")

    def close(self):
        self.page.frame.after_cancel(self.timer)
        self.writer.shutdown(wait=False)
        self.jobs.shutdown(wait=False, cancel_futures=True)

class Viewport(ttk.Frame):
    """Only scroll when the selected workspace cannot fit at the current DPI."""
    def __init__(self, parent):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, width=1, height=1, bd=0, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.x = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.y = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=self.x.set, yscrollcommand=self.y.set)
        self.tabs = ttk.Notebook(self.canvas, style="Work.TNotebook")
        self.window = self.canvas.create_window(0, 0, anchor="nw", window=self.tabs)
        self.bind("<Configure>", self.layout)
        self.tabs.bind("<<NotebookTabChanged>>", self.reset)

    def reset(self, event):
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self.after_idle(self.layout)

    def layout(self, event=None):
        if not self.tabs.select():
            return
        page = self.nametowidget(self.tabs.select())
        w, h = self.winfo_width(), self.winfo_height()
        rw, rh = page.winfo_reqwidth()+6, page.winfo_reqheight()+6
        if rh > h:
            w -= self.y.winfo_reqwidth()
        if rw > w:
            h -= self.x.winfo_reqheight()
            self.x.grid(row=1, column=0, sticky="ew")
        else:
            self.x.grid_remove()
        if rh > h:
            if rh <= self.winfo_height():
                w -= self.y.winfo_reqwidth()
            self.y.grid(row=0, column=1, sticky="ns")
        else:
            self.y.grid_remove()
        width, height = max(rw,w), max(rh,h)
        self.canvas.itemconfigure(self.window, width=width, height=height)
        self.canvas.configure(scrollregion=(0,0,width,height))
