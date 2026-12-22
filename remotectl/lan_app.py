"""Unified desktop entry for LAN and existing cross-network tools."""

import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

from .agent.lan import Service
from .controller.lan import Controller
from .core import lan
from .core.lan_discovery import Discovery


class PairDialog:
    def __init__(self, parent, ip, port, display_name):
        self.window = tk.Toplevel(parent)
        self.window.title("请求控制这台电脑")
        self.controller = Controller()
        self.timer = None
        self.display_name = display_name
        frame = ttk.Frame(self.window, padding=16)
        frame.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="请与对方现场核对完整指纹")
        self.alias = tk.StringVar(value=display_name + "-LAN")
        ttk.Label(frame, text=f"目标 {ip}:{port}").pack(anchor="w")
        ttk.Label(frame, text="证书 SHA-256").pack(anchor="w", pady=(10, 0))
        self.digest = tk.StringVar()
        ttk.Label(frame, textvariable=self.digest, wraplength=440).pack(anchor="w")
        ttk.Label(frame, text="本机临时会话名").pack(anchor="w", pady=(10, 0))
        ttk.Entry(frame, textvariable=self.alias).pack(fill="x")
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="已与对方核对完整指纹", variable=self.confirmed).pack(anchor="w")
        ttk.Label(frame, textvariable=self.status, wraplength=440).pack(anchor="w", pady=8)
        self.button = ttk.Button(frame, text="申请控制", command=self.begin)
        self.button.pack(fill="x")
        ttk.Button(frame, text="关闭", command=self.close).pack(fill="x")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.digest.set(self.controller.inspect(ip, port))
        except (OSError, ValueError):
            self.status.set("无法获取证书，请检查地址和端口")
            self.button.configure(state="disabled")

    def begin(self):
        if not self.confirmed.get():
            self.status.set("请先现场核对指纹")
            return
        try:
            from .core.lan import record_path
            if record_path(self.alias.get()).exists():
                self.status.set("同名 LAN 会话已存在，请换一个名称")
                return
            self.controller.confirm(self.digest.get())
            code = self.controller.begin(self.display_name)
            self.button.configure(state="disabled")
            self.status.set(f"核对码 {code}，等待对方批准。权限仅查询电脑状态")
            self.session_name = self.alias.get()
            self.timer = self.window.after(1500, self.poll)
        except (OSError, ValueError):
            self.status.set("申请失败，请关闭窗口后重新核对")
            self.button.configure(state="disabled")

    def poll(self):
        self.timer = None
        try:
            state = self.controller.claim(self.session_name)
            if state == "pending":
                self.timer = self.window.after(1500, self.poll)
            elif state == "已保存":
                self.status.set("已连接，仅查询电脑状态。会话名 " + self.session_name)
            else:
                self.status.set("申请已拒绝或失效")
        except (OSError, ValueError):
            self.status.set("领取失败或申请已超时，请检查对方状态")

    def close(self):
        if self.timer:
            self.window.after_cancel(self.timer)
        self.window.destroy()


class LanPage:
    def __init__(self, parent):
        self.frame = ttk.Frame(parent, padding=14)
        self.service = Service()
        self.discovery = Discovery()
        self.ip = tk.StringVar()
        self.name = tk.StringVar(value="我的电脑")
        self.port = tk.StringVar(value="8765")
        self.status = tk.StringVar(value="未监听，未广播")
        self.interfaces = []
        self.rows = {}
        self.dialogs = []
        self.entries = []
        self.requested = False
        self.bound_ip = None
        self.closing = False
        ttk.Label(self.frame, text="局域网", font=("", 16)).pack(anchor="w")
        ttk.Label(self.frame, text="选择私网接口与本机显示名。设备名称仅供定位。").pack(anchor="w")
        self.nic = ttk.Combobox(self.frame, textvariable=self.ip, state="readonly")
        self.nic.pack(fill="x", pady=4)
        ttk.Button(self.frame, text="刷新接口", command=self.refresh_nics).pack(anchor="w")
        for title, var in (("本机显示名", self.name), ("共享端口", self.port)):
            ttk.Label(self.frame, text=title).pack(anchor="w")
            entry = ttk.Entry(self.frame, textvariable=var)
            entry.pack(fill="x")
            self.entries.append(entry)
        controls = ttk.Frame(self.frame)
        controls.pack(fill="x", pady=6)
        ttk.Button(controls, text="启动共享", command=self.start_share).pack(side="left")
        ttk.Button(controls, text="停止共享", command=self.stop_share).pack(side="left", padx=4)
        self.discover = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="允许本机被发现并浏览", variable=self.discover,
                        command=self.toggle_discovery).pack(side="left")
        ttk.Label(self.frame, textvariable=self.status, wraplength=640).pack(anchor="w")
        ttk.Label(self.frame, text="本机证书指纹").pack(anchor="w")
        self.fingerprint = tk.StringVar(value="共享启动后显示")
        ttk.Label(self.frame, textvariable=self.fingerprint, wraplength=640).pack(anchor="w")
        ttk.Label(self.frame, text="待批准请求 · 仅查询电脑状态").pack(anchor="w", pady=(8, 0))
        self.pending = ttk.Combobox(self.frame, state="readonly")
        self.pending.pack(fill="x")
        ttk.Label(self.frame, text="输入对方显示的六位核对码").pack(anchor="w")
        self.code = tk.StringVar()
        ttk.Entry(self.frame, textvariable=self.code).pack(fill="x")
        approvals = ttk.Frame(self.frame)
        approvals.pack(fill="x")
        ttk.Button(approvals, text="允许", command=lambda: self.decide(True)).pack(side="left")
        ttk.Button(approvals, text="拒绝", command=lambda: self.decide(False)).pack(side="left")
        ttk.Label(self.frame, text="附近设备").pack(anchor="w", pady=(8, 0))
        self.tree = ttk.Treeview(self.frame, columns=("name", "address"), show="headings", height=5)
        self.tree.heading("name", text="显示名")
        self.tree.heading("address", text="地址")
        self.tree.pack(fill="both", expand=True)
        self.menu = tk.Menu(self.tree, tearoff=False)
        self.menu.add_command(label="请求控制这台电脑", command=self.request_selected)
        self.tree.bind("<Button-3>", self.context_menu)
        actions = ttk.Frame(self.frame)
        actions.pack(fill="x", pady=6)
        ttk.Button(actions, text="请求控制这台电脑", command=self.request_selected).pack(side="left")
        ttk.Button(actions, text="更多", command=self.more).pack(side="left", padx=4)
        ttk.Button(actions, text="手动地址", command=self.manual).pack(side="left")
        ttk.Button(actions, text="断开会话", command=self.disconnect).pack(side="left", padx=4)
        self.refresh_nics()
        self.timer = self.frame.after(1000, self.tick)

    def refresh_nics(self):
        if self.service.server or self.discovery.zc:
            return
        self.interfaces = lan.interfaces()
        self.nic["values"] = [f"{name} | {ip}" for name, ip in self.interfaces]
        self.ip.set("")

    def selected_interface(self):
        index = self.nic.current()
        if index < 0 or index >= len(self.interfaces):
            raise ValueError("请选择私网接口")
        return self.interfaces[index]

    def start_share(self):
        started = False
        try:
            interface, ip = self.selected_interface()
            port = int(self.port.get())
            if not 1 <= port <= 65535 or not self.valid_name():
                raise ValueError("请输入有效端口和显示名")
            self.service.start(interface, ip, port)
            started = True
            self.bound_ip = ip
            self.fingerprint.set(lan.fingerprint(self.service.der))
            if self.discover.get():
                self.restart_discovery()
            self.status.set("共享已启动" + ("，发现已开启" if self.discover.get() else "，未广播"))
        except Exception as exc:
            if started:
                stopped = self.stop_share()
                message = "发现注册失败，共享已回滚" if stopped else "回滚未确认，请重试停止共享"
                if self.cleanup_warning:
                    message += "；清理发生异常"
                self.status.set(message)
            else:
                self.status.set("启动失败，共享仍在监听" if self.service.server else "启动失败")
            messagebox.showerror("共享", str(exc))

    def valid_name(self):
        name = self.name.get()
        return bool(name and len(name) <= 64 and name.isprintable())

    def restart_discovery(self):
        self.discovery.stop()
        interface, ip = self.selected_interface()
        port = self.service.server.server_address[1] if self.service.server else None
        try:
            self.discovery.start(ip, self.name.get(), port)
        except Exception:
            self.discover.set(False)
            raise

    def toggle_discovery(self):
        try:
            if self.discover.get():
                self.restart_discovery()
                self.status.set("发现已开启" + ("，共享已启动" if self.service.server else "，仅浏览"))
            else:
                self.discovery.stop()
                self.status.set("发现已关闭" + ("，共享仍在监听" if self.service.server else ""))
        except Exception as exc:
            self.discover.set(False)
            self.status.set("发现失败，共享仍在监听，请使用停止共享" if self.service.server
                            else "发现失败，未启动共享")
            messagebox.showerror("发现失败", str(exc))

    def stop_share(self):
        def update(variable, value):
            try:
                variable.set(value)
            except Exception:
                pass

        update(self.status, "正在停止共享")
        errors = []
        server, thread = self.service.server, self.service.thread
        saved = (server, thread, self.service.der, self.service.binding)
        try:
            self.service.stop()
        except Exception as exc:
            errors.append(exc)
        if server:
            confirmed = (not server.pairing.active and server.socket.fileno() == -1
                         and not server.connections and (not thread or not thread.is_alive()))
            if confirmed:
                self.service.server = self.service.thread = self.service.der = self.service.binding = None
            else:
                self.service.server, self.service.thread, self.service.der, self.service.binding = saved
        try:
            self.discovery.stop()
        except Exception as exc:
            errors.append(exc)
        self.cleanup_warning = bool(errors)
        update(self.discover, False)
        if self.service.server is not None:
            update(self.status, "无法确认共享已停止，请重试停止共享")
            return False
        self.bound_ip = None
        update(self.fingerprint, "共享启动后显示")
        update(self.status, "共享已停止，授权已撤销；部分资源清理失败" if errors
               else "共享已停止，授权已撤销")
        return True

    def decide(self, allow):
        try:
            if not self.service.server or not self.pending.get():
                raise ValueError("请选择请求")
            ident = self.pending_ids[self.pending.current()]
            self.service.server.pairing.decide(ident, self.code.get(), allow)
            self.code.set("")
        except (ValueError, IndexError) as exc:
            messagebox.showerror("配对", str(exc))

    def tick(self):
        if self.closing:
            return
        selected = self.nic.current()
        locked = bool(self.service.server or self.discovery.zc)
        self.nic.configure(state="disabled" if locked else "readonly")
        for entry in self.entries:
            entry.configure(state="disabled" if locked else "normal")
        if self.service.server and self.service.binding not in lan.interfaces():
            if self.stop_share():
                self.status.set("接口已变化，共享已停止")
        elif self.discovery.zc and selected >= 0 and self.interfaces[selected] not in lan.interfaces():
            self.discovery.stop()
            self.discover.set(False)
            self.status.set("接口已变化，发现已停止")
        details = self.service.server.pairing.details() if self.service.server else []
        self.pending_ids = [ident for ident, _, _ in details]
        values = [f"{name} → {self.name.get()} | 仅查询状态 | {code}" for _, code, name in details]
        previous = self.pending.get()
        self.pending["values"] = values
        if previous not in values:
            self.pending.set("")
        devices = self.discovery.snapshot()
        selection = self.tree.selection()
        current = selection[0] if selection else None
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for device in devices:
            key = device.key
            self.rows[key] = device
            self.tree.insert("", "end", iid=key, values=(device.name, f"{device.ip}:{device.port}"))
        if current in self.rows:
            self.tree.selection_set(current)
        self.timer = self.frame.after(1000, self.tick)

    def context_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def more(self):
        x, y = self.tree.winfo_rootx(), self.tree.winfo_rooty()
        self.menu.tk_popup(x, y)

    def request_selected(self):
        selection = self.tree.selection()
        if selection and selection[0] in self.rows:
            device = self.rows[selection[0]]
            self.open_pair(device.ip, device.port)

    def open_pair(self, ip, port):
        if not self.valid_name():
            messagebox.showerror("配对", "请先填写有效本机显示名")
            return
        self.dialogs = [d for d in self.dialogs if d.window.winfo_exists()]
        self.dialogs.append(PairDialog(self.frame, ip, port, self.name.get()))

    def manual(self):
        ip = simpledialog.askstring("手动地址", "请输入对方私网 IPv4", parent=self.frame)
        if not ip:
            return
        port = simpledialog.askinteger("手动地址", "对方端口", initialvalue=8765,
                                       minvalue=1, maxvalue=65535, parent=self.frame)
        if port is not None:
            try:
                self.open_pair(lan.private_ip(ip), port)
            except ValueError as exc:
                messagebox.showerror("地址", str(exc))

    def disconnect(self):
        name = simpledialog.askstring("断开会话", "输入临时会话名", parent=self.frame)
        if name:
            try:
                Controller().disconnect(name)
                self.status.set("已断开并撤销")
            except (OSError, ValueError, KeyError):
                self.status.set("本地记录已清除，请在对方停止共享确认撤销")

    def close(self):
        if not self.stop_share():
            return False
        if self.discovery.zc is not None or self.discovery.worker is not None:
            try:
                self.status.set("共享已停止，发现资源清理未确认，请重试")
            except Exception:
                pass
            return False
        self.closing = True
        try:
            self.frame.after_cancel(self.timer)
        except Exception:
            pass
        for dialog in self.dialogs:
            try:
                if dialog.window.winfo_exists():
                    dialog.close()
            except Exception:
                try:
                    dialog.window.destroy()
                except Exception:
                    pass
        return True


def run_gui():
    root = tk.Tk()
    root.title("RemoteCtl")
    root.geometry("720x800")
    root.minsize(650, 680)
    container = ttk.Frame(root)
    container.pack(fill="both", expand=True)
    page = None
    windows = {}

    def home():
        nonlocal page
        if page:
            if not page.close():
                return
            page = None
        for child in container.winfo_children():
            child.destroy()
        frame = ttk.Frame(container, padding=24)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="RemoteCtl", font=("", 20)).pack(anchor="w", pady=16)
        ttk.Button(frame, text="局域网", command=local).pack(fill="x", pady=6)
        ttk.Button(frame, text="跨网络连接", command=cross).pack(fill="x", pady=6)

    def local():
        nonlocal page
        for child in container.winfo_children():
            child.destroy()
        ttk.Button(container, text="返回首页并停止共享", command=home).pack(anchor="w")
        page = LanPage(container)
        page.frame.pack(fill="both", expand=True)

    def cross():
        for child in container.winfo_children():
            child.destroy()
        frame = ttk.Frame(container, padding=24)
        frame.pack(fill="both", expand=True)
        ttk.Button(frame, text="返回首页", command=home).pack(anchor="w")
        ttk.Label(frame, text="跨网络连接", font=("", 16)).pack(anchor="w", pady=12)
        ttk.Button(frame, text="打开被控端", command=open_agent).pack(fill="x", pady=4)
        ttk.Button(frame, text="打开控制端", command=open_controller).pack(fill="x", pady=4)

    def open_agent():
        from .agent.gui import AgentGUI
        window = tk.Toplevel(root)
        app = AgentGUI(window)
        def close_window():
            windows.pop(window, None)
            app.on_close()
        windows[window] = close_window
        window.protocol("WM_DELETE_WINDOW", close_window)

    def open_controller():
        from .controller.gui import ControllerGUI
        window = tk.Toplevel(root)
        app = ControllerGUI(window)
        def close_window():
            windows.pop(window, None)
            app.close()
            window.destroy()
        windows[window] = close_window
        window.protocol("WM_DELETE_WINDOW", close_window)

    def close():
        if page and not page.close():
            return
        for close_window in list(windows.values()):
            close_window()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    home()
    root.mainloop()
    return 0
