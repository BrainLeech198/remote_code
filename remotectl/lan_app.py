"""Unified desktop entry for LAN and existing cross-network tools."""

import tkinter as tk
import secrets
import time
from tkinter import ttk, messagebox, simpledialog, filedialog
from tkinter.scrolledtext import ScrolledText

from .agent.shared_file import SharedFile
from .agent.project_task import ProjectTask
from .agent.project_readonly import ProjectReadOnly
from .setup_help import open_setup_help
from .codex_setup import connect_codex
from pathlib import Path
from .agent.test_window import render, screenshot, WIDTH, HEIGHT

from .agent.lan import Service, DURATIONS, CONTROL_ACTIONS
from .control_bar import ControlBar
from .audit_view import AuditView
from .network_view import NetworkView
from .file_view import FileView
from .controller.lan import Controller
from .core import lan, ports
from .core.lan_discovery import Discovery


ACTION_LABELS = {"screen": "截图", "click": "点击", "key": "快捷键", "type": "输入", "exec": "Shell"}
PRESETS = {"status": frozenset(), "control": CONTROL_ACTIONS, "observe": {"screen"},
           "desktop": CONTROL_ACTIONS - {"exec"}}


class PairDialog:
    def __init__(self, parent, ip, port, display_name, on_connected=None):
        self.on_connected = on_connected
        self.target = (ip, port)
        self.window = tk.Toplevel(parent)
        self.window.title("请求控制这台电脑")
        self.controller = Controller()
        self.timer = None
        self.display_name = display_name
        frame = ttk.Frame(self.window, padding=16)
        frame.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="请与对方现场核对完整指纹")
        self.alias = tk.StringVar(value="LAN-" + secrets.token_hex(6))
        ttk.Label(frame, text=f"目标 {ip}:{port}").pack(anchor="w")
        ttk.Label(frame, text="证书 SHA-256").pack(anchor="w", pady=(10, 0))
        self.digest = tk.StringVar()
        ttk.Label(frame, textvariable=self.digest, wraplength=440).pack(anchor="w")
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="已与对方核对完整指纹", variable=self.confirmed).pack(anchor="w")
        ttk.Label(frame, textvariable=self.status, wraplength=440).pack(anchor="w", pady=8)
        self.button = ttk.Button(frame, text="申请控制", command=self.begin)
        self.button.pack(fill="x")
        self.codex_button = ttk.Button(frame, text="接入 Codex", state="disabled",
                                       command=lambda: connect_codex(self.window, self.session_name))
        self.codex_button.pack(fill="x")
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
            self.status.set(f"核对码 {code}，等待对方批准（有效期 120 秒）。权限由对方选择")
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
                scope = ("连续远程操作" if self.controller.granted_control is True else
                         "仅查询状态" if self.controller.granted_control is False else "请在对方设备核对权限")
                self.status.set(f"配对成功 · {scope}\n会话 {self.session_name} · 点击「接入 Codex」开始使用")
                self.codex_button.configure(state="normal")
                if self.on_connected:
                    self.on_connected(self)
            else:
                self.status.set("申请已拒绝或失效")
        except (OSError, ValueError):
            self.status.set("领取失败或申请已超时，请检查对方状态")

    def close(self):
        if self.timer:
            self.window.after_cancel(self.timer)
        self.window.destroy()


class LanPage:
    def __init__(self, parent, journal=None):
        self.frame = ttk.Frame(parent, padding=14)
        self.service = Service()
        if journal is not None:
            self.service.journal = journal
        self.discovery = Discovery()
        self.ip = tk.StringVar()
        self.name = tk.StringVar(value="我的电脑")
        self.port = tk.StringVar(value="8765")
        self.status = tk.StringVar(value="未监听，未广播")
        self.interfaces = []
        self.rows = {}
        self.dialogs = []
        self.sessions = {}
        self.entries = []
        self.requested = False
        self.bound_ip = None
        self.closing = False
        self.project_history = []
        settings = ttk.Frame(self.frame)
        settings.pack(fill="x")
        settings.columnconfigure(0, weight=1)
        self.nic = ttk.Combobox(settings, textvariable=self.ip, state="readonly")
        self.nic.grid(row=0, column=0, sticky="ew")
        ttk.Button(settings, text="刷新接口", command=self.refresh_nics).grid(row=0, column=1)
        for column, (title, var, width) in enumerate(
                (("显示名", self.name, 14), ("端口（0 自动）", self.port, 6)), start=1):
            ttk.Label(settings, text=title).grid(row=0, column=column * 2, padx=5)
            entry = ttk.Entry(settings, textvariable=var, width=width)
            entry.grid(row=0, column=column * 2 + 1)
            self.entries.append(entry)
        controls = ttk.Frame(self.frame)
        controls.pack(fill="x", pady=6)
        ttk.Button(controls, text="启动共享", command=self.start_share).pack(side="left")
        ttk.Button(controls, text="停止共享", command=self.stop_share).pack(side="left", padx=4)
        self.discover = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="允许本机被发现并浏览", variable=self.discover,
                        command=self.toggle_discovery).pack(side="left")
        ttk.Label(self.frame, textvariable=self.status, wraplength=640).pack(anchor="w")
        session = ttk.Frame(self.frame)
        session.pack(fill="x", pady=4)
        self.remote_control_status = tk.StringVar(value="尚未配对")
        self.stop_control_button = ttk.Button(session, text="停止远程操作",
                                              command=self.stop_remote_control, state="disabled")
        self.stop_control_button.pack(side="right")
        self.pause_button = ttk.Button(session, text="暂停操作", command=self.toggle_pause, state="disabled")
        self.pause_button.pack(side="right", padx=4)
        self.bar = ControlBar(self)
        ttk.Label(session, textvariable=self.remote_control_status, wraplength=430).pack(side="left")
        self.tabs = ttk.Notebook(self.frame)
        self.tabs.pack(fill="both", expand=True)
        self.sharing = ttk.Frame(self.tabs, padding=10)
        devices = ttk.Frame(self.tabs, padding=10)
        tools = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.sharing, text="共享与授权")
        self.tabs.add(devices, text="连接设备")
        self.tabs.add(tools, text="开发工具")

        self.request_status = tk.StringVar(value="启动共享后，对方的配对请求会显示在这里")
        ttk.Label(self.sharing, textvariable=self.request_status, font=("", 12, "bold")).pack(anchor="w")
        self.pending = ttk.Treeview(self.sharing, columns=("code", "name"), show="headings",
                                    height=2, selectmode="browse")
        self.pending.heading("code", text="六位核对码")
        self.pending.column("code", width=130, stretch=False, anchor="center")
        self.pending.heading("name", text="请求方（显示名由对方提供）")
        self.pending.pack(fill="x", pady=6)
        self.pending_requests = {}
        self.selected_request = None
        self.pairing_scope = tk.StringVar(value="status")
        self.pending.bind("<<TreeviewSelect>>", self.update_decision_buttons)
        ttk.Label(self.sharing, text="先与对方核对六位码，再选择权限并允许。多条请求时请先选中对应请求。",
                  wraplength=560).pack(anchor="w")
        scopes = ttk.Frame(self.sharing)
        scopes.pack(fill="x", pady=(5, 0))
        self.scope_buttons = []
        for label, value in (("仅状态", "status"), ("完全控制", "control"), ("观察", "observe"),
                             ("桌面协作", "desktop"), ("自定义", "custom")):
            button = ttk.Radiobutton(scopes, text=label, value=value, variable=self.pairing_scope,
                                     state="disabled")
            button.pack(side="left", padx=3)
            self.scope_buttons.append(button)
        self.duration = ttk.Combobox(scopes, values=list(DURATIONS), width=13, state="readonly")
        self.duration.set("1 小时")
        self.duration.pack(side="right")
        custom = ttk.Frame(self.sharing)
        custom.pack(fill="x")
        ttk.Label(custom, text="自定义范围").pack(side="left")
        self.custom = {}
        for action, label in ACTION_LABELS.items():
            self.custom[action] = tk.BooleanVar()
            ttk.Checkbutton(custom, text=label, variable=self.custom[action],
                            command=lambda: self.pairing_scope.set("custom")).pack(side="left")
        control_buttons = ttk.Frame(self.sharing)
        control_buttons.pack(fill="x", pady=8)
        self.decision_buttons = []
        for label, command in (("允许配对", lambda: self.decide(True)),
                               ("拒绝", lambda: self.decide(False))):
            button = ttk.Button(control_buttons, text=label, command=command, state="disabled")
            button.pack(side="left", padx=3)
            self.decision_buttons.append(button)
        ttk.Label(self.sharing, text="本机证书指纹").pack(anchor="w")
        self.fingerprint = tk.StringVar(value="共享启动后显示")
        ttk.Label(self.sharing, textvariable=self.fingerprint, wraplength=540).pack(anchor="w")
        self.audit_view = AuditView(self.tabs, self.sharing, self.service.journal)
        approvals = ttk.Frame(tools)
        approvals.pack(fill="x")
        ttk.Button(approvals, text="分享单个文件", command=self.share_file).pack(side="left", padx=6)
        ttk.Button(approvals, text="结束文件分享", command=self.unshare_file).pack(side="left")
        self.review = ttk.Button(approvals, text="暂无修改", command=self.review_file)
        self.review.pack(side="left", padx=6)
        self.file_label = ttk.Label(tools)
        self.file_label.pack(anchor="w")
        diagnostics = ttk.Frame(tools)
        diagnostics.pack(fill="x")
        ttk.Button(diagnostics, text="登记应用诊断", command=self.register_app).pack(side="left")
        ttk.Button(diagnostics, text="取消诊断", command=self.unregister_app).pack(side="left")
        self.app_label = ttk.Label(diagnostics, text="未登记应用")
        self.app_label.pack(side="left", padx=8)
        ttk.Button(diagnostics, text="开启远程点击测试", command=self.open_control_test).pack(side="left")
        commands = ttk.Frame(tools)
        commands.pack(fill="x")
        ttk.Button(commands, text="允许命令自检", command=self.enable_shell_checks).pack(side="left")
        ttk.Button(commands, text="撤销命令自检", command=self.disable_shell_checks).pack(side="left")
        ttk.Button(commands, text="登记项目任务", command=self.register_project_task).pack(side="left")
        ttk.Button(commands, text="撤销项目任务", command=self.remove_project_task).pack(side="left")
        project_controls = ttk.Frame(tools)
        project_controls.pack(fill="x", pady=(6, 0))
        ttk.Button(project_controls, text="开启开发只读协助", command=self.enable_project_access).pack(side="left")
        ttk.Button(project_controls, text="暂停协助", command=lambda: self.pause_project_access(True)).pack(side="left", padx=4)
        ttk.Button(project_controls, text="恢复协助", command=lambda: self.pause_project_access(False)).pack(side="left")
        ttk.Button(project_controls, text="结束协助", command=self.end_project_access).pack(side="left", padx=4)
        self.project_label = tk.StringVar(value="未开启开发只读协助")
        ttk.Label(tools, textvariable=self.project_label, wraplength=640).pack(anchor="w")
        self.project_audit = tk.StringVar(value="")
        ttk.Label(tools, textvariable=self.project_audit, wraplength=640).pack(anchor="w")
        ttk.Label(devices, text="附近设备").pack(anchor="w", pady=(8, 0))
        self.tree = ttk.Treeview(devices, columns=("name", "address"), show="headings", height=5)
        self.tree.heading("name", text="显示名")
        self.tree.heading("address", text="地址")
        self.tree.pack(fill="both", expand=True)
        self.menu = tk.Menu(self.tree, tearoff=False)
        self.menu.add_command(label="请求控制这台电脑", command=self.request_selected)
        self.tree.bind("<Button-3>", self.context_menu)
        self.tree.bind("<Double-1>", self.open_device_row)
        self.tree.bind("<Return>", lambda event: self.request_selected())
        actions = ttk.Frame(devices)
        actions.pack(fill="x", pady=6)
        ttk.Button(actions, text="请求控制这台电脑", command=self.request_selected).pack(side="left")
        ttk.Button(actions, text="手动地址", command=self.manual).pack(side="left")
        connections = ttk.Frame(devices)
        connections.pack(fill="x", pady=4)
        ttk.Label(connections, text="本次连接").pack(side="left")
        self.session_picker = ttk.Combobox(connections, state="readonly")
        self.session_picker.pack(side="left", fill="x", expand=True, padx=6)
        self.session_picker.bind("<<ComboboxSelected>>",
                                 lambda event: self.reconnect_codex.configure(state="normal"))
        self.reconnect_codex = ttk.Button(connections, text="接入 Codex", state="disabled",
                                          command=self.connect_selected)
        self.reconnect_codex.pack(side="left")
        ttk.Button(connections, text="断开会话", command=self.disconnect).pack(side="left", padx=4)
        self.files = FileView(self)
        self.network = NetworkView(self.tabs, devices, self.sharing)
        self.refresh_nics()
        self.timer = self.frame.after(1000, self.tick)

    def refresh_nics(self):
        if self.service.server or self.discovery.zc:
            return
        self.interfaces = lan.interfaces()
        self.nic["values"] = [f"{name} | {ip}" for name, ip in self.interfaces]
        if len(self.interfaces) == 1:
            self.nic.current(0)
        else:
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
            port_text = self.port.get().strip()
            if not port_text.isdecimal() or len(port_text) > 5 or int(port_text) > 65535:
                raise ValueError("请输入 1–65535 的端口，或输入 0 自动分配")
            if not self.valid_name():
                raise ValueError("请输入有效显示名")
            port = int(port_text)
            try:
                self.service.start(interface, ip, port)
            except OSError as exc:
                if not port or not ports.conflict(exc):
                    raise
                if not messagebox.askyesno("端口不可用",
                        f"{ip}:{port} 已被占用或受限。是否自动分配可用端口？取消后可手动修改。"):
                    self.status.set("未启动共享，请修改端口后重试")
                    return
                self.service.start(interface, ip, 0)
            started = True
            actual = self.service.server.server_address[1]
            self.port.set(str(actual))
            self.bound_ip = ip
            self.fingerprint.set(lan.fingerprint(self.service.der))
            if self.discover.get():
                self.restart_discovery()
            self.status.set(f"共享已启动 {ip}:{actual}" + ("，发现已开启" if self.discover.get() else "，未广播"))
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
        if server and server.pairing.project_access:
            self.project_history = server.pairing.project_access.audit()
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
        if hasattr(self, "bar"):
            self.bar.close()
        update(self.fingerprint, "共享启动后显示")
        update(self.status, "共享已停止，授权已撤销；部分资源清理失败" if errors
               else "共享已停止，授权已撤销")
        return True

    def get_selected_request(self):
        selection = self.pending.selection()
        return self.pending_requests.get(selection[0]) if selection else None

    def update_decision_buttons(self, event=None):
        request = self.get_selected_request()
        if self.selected_request != request:
            self.selected_request = request
            self.pairing_scope.set("status")
            self.duration.set("1 小时")
            for value in self.custom.values():
                value.set(False)
        state = "normal" if request else "disabled"
        for button in self.decision_buttons + self.scope_buttons:
            button.configure(state=state)

    def refresh_requests(self):
        server = self.service.server
        details = server.pairing.details() if server else []
        requests = {ident: (server, ident, code) for ident, code, name in details}
        for ident, request in self.pending_requests.items():
            if requests.get(ident) != request:
                self.pending.delete(ident)
        for ident, code, name in details:
            if not self.pending.exists(ident):
                self.pending.insert("", "end", iid=ident, values=(code, name))
        self.pending_requests = requests
        count = len(details)
        if count == 1 and not self.pending.selection():
            self.pending.selection_set(details[0][0])
        self.tabs.tab(self.sharing, text=f"共享与授权（{count} 条待批准）" if count else "共享与授权")
        if count:
            status = f"{count} 条待批准请求 · 请在发起后 120 秒内处理"
        elif not server:
            status = "启动共享后，对方的配对请求会显示在这里"
        elif not server.pairing.active:
            status = "对方已断开，正在停止共享"
        elif server.pairing.claim_deadline is not None:
            status = "已批准，正在等待对方领取会话"
        elif server.pairing.token:
            status = "已配对 · 停止共享可撤销本次授权"
        else:
            status = "正在等待配对请求 · 如请求已过期，请对方重新发起"
        self.request_status.set(status)
        self.update_decision_buttons()

    def grant_selection(self):
        mode = self.pairing_scope.get()
        duration = self.duration.get() if hasattr(self, "duration") else "1 小时"
        actions = PRESETS.get(mode)
        if actions is None:
            actions = {action for action, enabled in self.custom.items() if enabled.get()}
            if not actions:
                raise ValueError("请选择至少一项权限")
        return frozenset(actions), duration

    def confirm_remote_control(self, code, actions, duration):
        names = "、".join(label for key, label in ACTION_LABELS.items() if key in actions)
        return messagebox.askyesno(
            "确认本次授权",
            f"核对码 {code} · {duration}\n允许 {names}。\n"
            "Shell 能以当前账号访问项目以外的内容。键鼠操作也可能启动程序。\n"
            "暂停只阻止新操作。断开连接不能保证停止硬件，请保留独立急停措施。")

    def toggle_pause(self):
        server = self.service.server
        if server:
            pairing = server.pairing
            try:
                pairing.set_paused(not pairing.paused)
            except ValueError as exc:
                self.status.set(str(exc))
                return
            self.status.set("已暂停新操作，正在执行的任务可能继续" if pairing.paused else "已恢复原有权限")
            self.pause_button.configure(text="恢复操作" if pairing.paused else "暂停操作")

    def cancel_commands(self):
        if self.service.server:
            count = self.service.server.pairing.cancel_commands()
            self.status.set(f"已请求终止 {count} 个受管命令。外部程序和硬件可能继续运行。")

    def decide(self, allow):
        try:
            request = self.get_selected_request()
            if request is None:
                raise ValueError("请选择请求")
            if request != self.selected_request:
                self.update_decision_buttons()
                raise ValueError("请求已更新，请重新选择")
            server, ident, code = request
            if server is not self.service.server:
                raise ValueError("共享已更新，请重新选择")
            actions, duration = self.grant_selection() if allow else (frozenset(), "1 小时")
            remote_control = bool(actions)
            if remote_control:
                if not self.confirm_remote_control(code, actions, duration):
                    return
                if (request != self.get_selected_request() or server is not self.service.server
                        or self.grant_selection() != (actions, duration)):
                    messagebox.showinfo("配对", "请求已变化或过期，请重新核对")
                    return
            server.pairing.decide(ident, code, allow, remote_control=remote_control,
                                  actions=actions, duration=DURATIONS[duration])
            self.refresh_requests()
        except ValueError as exc:
            messagebox.showerror("配对", str(exc))

    def stop_remote_control(self):
        server = self.service.server
        pairing = server.pairing if server else None
        if not pairing or not pairing.remote_control:
            return
        pairing.stop_remote_control()
        self.status.set("连续远程操作已停止；配对会话仍可查询状态")

    def share_file(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            return messagebox.showinfo("分享", "请先在本机批准配对")
        path = filedialog.askopenfilename(title="选择分享给当前会话的 UTF-8 文件（最大 32 KiB）")
        if not path or not messagebox.askyesno("确认分享", f"允许当前配对方读取以下文件并提出修改？\n{path}\n将替换原分享及待审建议。"):
            return
        try:
            shared = SharedFile(path)
            with server.pairing.lock:
                if server is not self.service.server or not server.pairing.authorized(server.pairing.token):
                    raise ValueError()
                server.pairing.shared_file = shared
        except (OSError, ValueError):
            messagebox.showerror("分享失败", "请检查会话和文件。仅支持 32 KiB 以内 UTF-8 文本。")

    def unshare_file(self):
        if self.service.server:
            pairing = self.service.server.pairing
            with pairing.lock:
                pairing.shared_file = None

    def review_file(self):
        if not self.service.server:
            return
        pairing = self.service.server.pairing
        shared = pairing.shared_file
        if not shared or shared.pending is None:
            return
        proposal = shared.pending
        dialog = tk.Toplevel(self.frame)
        dialog.title("审阅修改 · " + str(shared.path))
        buttons = ttk.Frame(dialog)
        buttons.pack(fill="x")
        view = ScrolledText(dialog, wrap="none")
        view.pack(fill="both", expand=True)
        view.insert("1.0", shared.diff())
        view.configure(state="disabled")

        def decide_edit(apply):
            dialog.destroy()
            try:
                with pairing.lock:
                    if (not pairing.authorized(pairing.token) or pairing.shared_file is not shared
                            or shared.pending is not proposal):
                        raise ValueError()
                    if apply:
                        shared.apply()
                        pairing.event("文件修改", "本机已批准", path=str(shared.path))
                    else:
                        shared.pending = None
                        pairing.event("文件修改", "本机拒绝", "已拒绝", str(shared.path))
            except (OSError, ValueError):
                messagebox.showerror("无法处理", "请检查授权和文件变化，必要时重新分享。")

        ttk.Button(buttons, text="应用到原文件", command=lambda: decide_edit(True)).pack(side="left")
        ttk.Button(buttons, text="拒绝", command=lambda: decide_edit(False)).pack(side="left")

    def register_app(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            return messagebox.showinfo("应用诊断", "请先在本机批准配对")
        name = simpledialog.askstring("应用诊断", "输入应用显示名（当前配对方可见）", parent=self.frame)
        if not name or not name.strip():
            return
        name = name.strip()
        if len(name) > 64 or not name.isprintable():
            return messagebox.showerror("应用诊断", "请输入 1 至 64 个可显示字符")
        port = simpledialog.askinteger(
            "应用诊断", "允许当前配对方查看这个应用的健康状态。请输入本机 /api/health 的端口。",
            minvalue=1, maxvalue=65535, parent=self.frame)
        if port is None:
            return
        with server.pairing.lock:
            if server is self.service.server and server.pairing.authorized(server.pairing.token):
                server.pairing.diagnostic_app = (name, port)

    def unregister_app(self):
        if self.service.server:
            pairing = self.service.server.pairing
            with pairing.lock:
                pairing.diagnostic_app = None

    def register_project_task(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            return messagebox.showinfo("项目任务", "请先批准配对")
        directory = filedialog.askdirectory(parent=self.frame, title="选择任务工作目录", mustexist=True)
        if not directory:
            return
        name = simpledialog.askstring("项目任务", "输入任务名称（最多 40 字）", parent=self.frame)
        if not name or not name.strip():
            return
        name = name.strip()
        if len(name) > 40 or not name.isprintable():
            return messagebox.showerror("项目任务", "任务名称需要 1 至 40 个可显示字符")
        use_powershell = messagebox.askyesnocancel(
            "项目任务", "选择命令环境。是 = PowerShell，否 = CMD。", parent=self.frame)
        if use_powershell is None:
            return
        shell = "powershell" if use_powershell else "cmd"
        command = simpledialog.askstring("项目任务", f"输入本机确认的 {shell} 命令（单行）", parent=self.frame)
        if not command or not command.strip():
            return
        if len(command) > 1024 or not command.isprintable():
            return messagebox.showerror("项目任务", "命令需要是 1024 字符以内的单行文本")
        try:
            directory = Path(directory).resolve(strict=True)
        except OSError:
            return messagebox.showerror("项目任务", "工作目录不可用")
        if not messagebox.askyesno(
            "允许项目任务",
            f"允许当前会话重复执行以下任务？\n\n{name} ({shell})\n{directory}\n{command}\n\n"
            "命令以当前 Windows 用户权限运行，工作目录不限制命令的文件访问。",
            parent=self.frame,
        ):
            return
        pairing = server.pairing
        with pairing.lock:
            if server is self.service.server and pairing.authorized(pairing.token):
                pairing.project_task = ProjectTask(name, directory, shell, command)
                self.status.set("已登记项目任务 · " + name)

    def remove_project_task(self):
        if self.service.server:
            pairing = self.service.server.pairing
            with pairing.lock:
                pairing.project_task = None
                self.status.set("已撤销项目任务")

    def enable_shell_checks(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            return messagebox.showinfo("命令自检", "请先批准配对")
        if not messagebox.askyesno("命令自检", "允许当前协助方运行 CMD、PowerShell 和 Git Bash 的固定版本查询？"):
            return
        with server.pairing.lock:
            if server is self.service.server and server.pairing.authorized(server.pairing.token):
                server.pairing.shell_checks = object()
                self.status.set("已允许当前会话运行命令自检")

    def disable_shell_checks(self):
        if self.service.server:
            pairing = self.service.server.pairing
            with pairing.lock:
                pairing.shell_checks = None
            self.status.set("已撤销当前会话的命令自检")

    def enable_project_access(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            messagebox.showerror("开发协助", "请先完成并批准本次 LAN 配对")
            return
        pairing = server.pairing
        if pairing.project_access is not None:
            messagebox.showerror("开发协助", "请先结束当前项目协助")
            return
        directory = filedialog.askdirectory(title="选择只读共享的项目目录", mustexist=True)
        if not directory:
            return
        try:
            grant = ProjectReadOnly(directory)
        except (OSError, ValueError) as exc:
            messagebox.showerror("开发协助", f"无法授权该目录：{exc}")
            return
        remaining = max(0, int(pairing.expires - time.time()))
        app = None
        if messagebox.askyesno(
            "应用健康诊断",
            "是否同时授权查询一体机本机上的指定应用健康接口？\n"
            "只向 127.0.0.1 发送固定 GET /api/health 请求。"
        ):
            app_name = simpledialog.askstring("应用健康诊断", "应用显示名（最多 64 字）")
            app_port = simpledialog.askinteger("应用健康诊断", "一体机本地健康端口",
                                               minvalue=1, maxvalue=65535)
            if not app_name or len(app_name) > 64 or not app_name.isprintable() or app_port is None:
                grant.close()
                return
            app = (app_name, app_port)
            grant.diagnostic_app = app
        consent = (f"协助方：{pairing.partner_name or '已配对设备'}\n"
                   f"项目：{grant.root}\n"
                   "权限：浏览项目、读取 UTF-8 文本尾部、固定 shell 版本检查、查看最近操作记录\n"
                   "默认排除 Git/虚拟环境/凭据目录、密钥和 .env 文件\n"
                   f"应用健康检查：{app[0] if app else '不包含'}\n"
                   f"有效期：不超过当前 LAN 会话剩余 {remaining} 秒\n"
                   "不允许写入、自定义命令或操作硬件。现在授权吗？")
        if not messagebox.askyesno("确认开发只读协助", consent):
            grant.close()
            return
        with pairing.lock:
            if not pairing.authorized(pairing.token) or pairing.project_access is not None:
                grant.close()
                messagebox.showerror("开发协助", "配对状态已变化，请重新检查后再授权")
                return
            # All grant operations and the final HTTP response write share the
            # pairing lock, giving pause an explicit response commit order.
            grant.lock = pairing.lock
            pairing.project_access = grant
            grant._record("grant", ".", "approved")

    def pause_project_access(self, paused):
        pairing = self.service.server.pairing if self.service.server else None
        if pairing is None or pairing.project_access is None:
            return
        # The same lock covers the final response write in Handler: a pause
        # takes effect after an already committed response, before the next.
        with pairing.lock:
            if pairing.project_access is not None:
                pairing.project_access.set_paused(paused)

    def end_project_access(self):
        pairing = self.service.server.pairing if self.service.server else None
        if pairing is None or pairing.project_access is None:
            return
        with pairing.lock:
            grant = pairing.project_access
            if grant:
                grant._record("end", ".", "revoked")
                self.project_history = grant.audit()
                grant.close()
            pairing.project_access = None

    def open_control_test(self):
        server = self.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            return messagebox.showinfo("远程点击测试", "请先批准配对")
        pairing = server.pairing
        if pairing.test_window is not None:
            return
        win = tk.Toplevel(self.frame)
        win.title("Remote Code · 可远程点击的测试窗口")
        win.resizable(False, False)
        ttk.Label(win, text="点下方计数按钮。关闭本窗口即可撤销点击权限。").pack()
        canvas = tk.Canvas(win, width=WIDTH, height=HEIGHT, highlightthickness=0, bg="#f1f5f9")
        canvas.pack()
        image = tk.PhotoImage(master=win, width=WIDTH, height=HEIGHT)
        canvas.create_image(0, 0, image=image, anchor="nw")
        render(image, 0)
        count = 0
        frame_id = None

        def clicked(event):
            nonlocal count, frame_id
            if 65 <= event.x < 255 and 55 <= event.y < 120:
                count += 1
                frame_id = None
                render(image, count)

        canvas.bind("<Button-1>", clicked)

        def operate(data):
            nonlocal frame_id
            if not win.winfo_viewable() or canvas.winfo_width() != WIDTH or canvas.winfo_height() != HEIGHT:
                raise ValueError()
            if not data:
                png = screenshot(image)
                frame_id = secrets.token_hex(12)
                return {"png": png, "frame": frame_id, "width": WIDTH, "height": HEIGHT}
            if (set(data) != {"x", "y", "frame"} or not frame_id or data["frame"] != frame_id
                    or type(data["x"]) is not int or type(data["y"]) is not int
                    or not 0 <= data["x"] < WIDTH or not 0 <= data["y"] < HEIGHT):
                raise ValueError()
            frame_id = None
            canvas.event_generate("<Button-1>", x=data["x"], y=data["y"], when="now")
            return {"click_count": count}

        def close():
            with pairing.lock:
                if pairing.test_window is operate:
                    pairing.test_window = None
            win.destroy()

        def poll():
            with pairing.lock:
                if pairing.test_window is not operate or not pairing.authorized(pairing.token):
                    close()
                    return
                job = pairing.window_request
                if job:
                    token, target, data, future = job
                    if not future.done():
                        try:
                            if target is not operate or not pairing.authorized(token):
                                raise ValueError()
                            future.set_result(operate(data))
                        except (ValueError, OSError, tk.TclError):
                            future.set_exception(ValueError())
            win.after(50, poll)

        win.protocol("WM_DELETE_WINDOW", close)
        with pairing.lock:
            pairing.test_window = operate
        win.after(50, poll)

    def tick(self):
        if self.closing:
            return
        self.audit_view.refresh()
        self.files.tick()
        selected = self.nic.current()
        locked = bool(self.service.server or self.discovery.zc)
        self.nic.configure(state="disabled" if locked else "readonly")
        for entry in self.entries:
            entry.configure(state="disabled" if locked else "normal")
        if self.service.server and not self.service.server.pairing.active:
            if self.stop_share() and not self.cleanup_warning:
                self.status.set("对方已断开，共享已停止。重新连接请点「启动共享」")
        elif self.service.server and self.service.binding not in lan.interfaces():
            if self.stop_share():
                self.status.set("接口已变化，共享已停止")
        elif self.discovery.zc and selected >= 0 and self.interfaces[selected] not in lan.interfaces():
            self.discovery.stop()
            self.discover.set(False)
            self.status.set("接口已变化，发现已停止")
        pairing = self.service.server.pairing if self.service.server else None
        self.network.update(self.sessions.get(self.session_picker.get()), pairing)
        control_active = bool(pairing and pairing.authorized(pairing.token)
                              and pairing.remote_control)
        if pairing and pairing.claim_deadline is not None:
            self.remote_control_status.set("已批准 · 等待对方领取会话")
        elif pairing and pairing.paused:
            self.remote_control_status.set(f"已暂停新操作 · {pairing.partner_name}")
        elif control_active:
            remaining = ("直到停止共享" if pairing.expires > 10**11 else
                         f"剩余 {max(0, int(pairing.expires - time.time()))} 秒")
            names = "、".join(v for k, v in ACTION_LABELS.items() if k in pairing.actions)
            self.remote_control_status.set(
                f"已授权 {names} · {pairing.partner_name} · {remaining}")
        else:
            if pairing and pairing.authorized(pairing.token):
                self.remote_control_status.set(f"已配对 · {pairing.partner_name or '未提供名称'} · 未开启连续远程操作")
            else:
                self.remote_control_status.set("尚未配对")
        self.stop_control_button.configure(state="normal" if control_active else "disabled")
        self.pause_button.configure(text="恢复操作" if pairing and pairing.paused else "暂停操作",
                                    state="normal" if pairing and pairing.token and not pairing.claim_deadline
                                    else "disabled")
        self.bar.render(pairing)
        app = pairing.diagnostic_app if pairing and pairing.authorized(pairing.token) else None
        self.app_label.configure(text="诊断已共享 · " + app[0] if app else "未登记应用")
        shared = pairing.shared_file if pairing and pairing.authorized(pairing.token) else None
        self.file_label.configure(text="正在分享快照 · " + shared.path.name if shared else "未分享文件")
        pending = shared and shared.pending is not None
        self.review.configure(text="审阅修改" if pending else "暂无修改",
                              state="normal" if pending else "disabled")
        grant = pairing.project_access if pairing and pairing.authorized(pairing.token) else None
        if grant:
            self.project_history = grant.audit()
            remaining = max(0, int(pairing.expires - time.time()))
            self.project_label.set(
                f"开发只读协助 · {pairing.partner_name or '已配对设备'} · "
                f"{grant.root.name} · {'已暂停' if grant.paused else '进行中'} · "
                f"剩余 {remaining} 秒"
            )
            self.project_audit.set("最近操作 · " + "；".join(
                f"{event['action']} {event['target']} {event['result']}"
                for event in grant.audit()[-5:]
            ))
        else:
            ended = bool(self.project_history or (pairing and pairing.project_access_history))
            history = self.project_history or (pairing.project_access_history if pairing else [])
            self.project_label.set("未开启开发只读协助" if not ended else "开发只读协助已结束或会话已撤销")
            self.project_audit.set("最近操作 · " + "；".join(
                f"{event['action']} {event['target']} {event['result']}"
                for event in history[-5:]
            ) if ended else "")
        self.refresh_requests()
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

    def open_device_row(self, event):
        row = self.tree.identify_row(event.y)
        if row in self.rows:
            self.tree.selection_set(row)
            self.request_selected()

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
        for dialog in self.dialogs:
            if dialog.target == (ip, port) and dialog.timer is not None:
                dialog.window.lift()
                return
        self.dialogs.append(PairDialog(self.frame, ip, port, self.name.get(), self.remember_session))

    def manual(self):
        address = simpledialog.askstring("手动地址", "输入私网 IPv4 或 IPv4:端口（默认 8765）", parent=self.frame)
        if not address:
            return
        host, sep, port_text = address.strip().partition(":")
        try:
            ip = lan.private_ip(host.strip())
            port = int(port_text) if sep else 8765
            if not 1 <= port <= 65535:
                raise ValueError()
        except ValueError:
            messagebox.showerror("地址", "请输入有效的私网 IPv4 和 1–65535 之间的端口")
            return
        self.open_pair(ip, port)

    def remember_session(self, dialog):
        ip, port = dialog.target
        label = f"{ip}:{port} · {dialog.session_name}"
        self.sessions[label] = dialog.session_name
        self.session_picker.configure(values=list(self.sessions))
        self.session_picker.set(label)
        self.reconnect_codex.configure(state="normal")

    def connect_selected(self):
        name = self.sessions.get(self.session_picker.get())
        if name:
            connect_codex(self.frame, name)

    def disconnect(self):
        label = self.session_picker.get()
        name = self.sessions.get(label)
        if not name:
            name = simpledialog.askstring("断开会话", "输入其他临时会话名", parent=self.frame)
        if not name:
            return
        try:
            Controller().disconnect(name)
            self.status.set("会话已断开并撤销")
        except (OSError, ValueError, KeyError):
            self.status.set("无法确认撤销，请对方在本机停止共享")
        if label in self.sessions:
            del self.sessions[label]
            self.session_picker.configure(values=list(self.sessions))
            self.session_picker.set("")
            self.reconnect_codex.configure(state="disabled")
            for dialog in self.dialogs:
                if getattr(dialog, "session_name", None) == name and dialog.window.winfo_exists():
                    dialog.codex_button.configure(state="disabled")
                    dialog.status.set(self.status.get())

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
        if hasattr(self, 'files'):
            self.files.close()
        if hasattr(self, 'network'):
            self.network.stop()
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
    from .agent.audit_store import DesktopJournal
    root = tk.Tk()
    journal = DesktopJournal(Path.home() / ".remotectl" / "audit" / "events.db")
    root.title("Remote Code")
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
        ttk.Label(frame, text="Remote Code", font=("", 20)).pack(anchor="w", pady=16)
        ttk.Button(frame, text="局域网", command=local).pack(fill="x", pady=6)
        ttk.Button(frame, text="跨网络连接", command=cross).pack(fill="x", pady=6)
        ttk.Button(frame, text="使用说明 / Codex 接入",
                   command=lambda: open_setup_help(root)).pack(fill="x", pady=6)

    def local():
        nonlocal page
        for child in container.winfo_children():
            child.destroy()
        ttk.Button(container, text="返回首页并停止共享", command=home).pack(anchor="w")
        page = LanPage(container, journal)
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
    try:
        root.mainloop()
    finally:
        journal.close()
    return 0
