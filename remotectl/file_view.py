"""Two-pane desktop file workspace. Disk and LAN jobs never access Tk."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from queue import SimpleQueue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from .agent.transfer import Folder
from .controller.transfer import Copy, RemoteFolder
from .core import mcp_sessions


def child(base, name):
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name:
        raise ValueError("invalid_path")
    return name if base == "." else base + "/" + name


def entries(folder, path):
    offset = 0
    while True:
        page = folder.listing(path, offset)
        for item in page["entries"]:
            child(path, item["name"])
            if item["type"] in ("file", "directory"):
                yield item
        nxt = page["next_offset"]
        if nxt is None:
            return
        if type(nxt) is not int or not offset < nxt <= 5000:
            raise ValueError("invalid_page")
        offset = nxt


class Pane:
    def __init__(self, view, parent, title):
        self.view = view
        self.folder = None
        self.path = "."
        self.history, self.future = [], []
        self.items = []
        self.sequence = 0
        frame = ttk.Frame(parent, padding=3)
        frame.pack(side="left", fill="both", expand=True)
        self.title = ttk.Label(frame, text=title, wraplength=270)
        self.title.pack(anchor="w")
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        for label, callback in (("‹", lambda: self.move(self.history, self.future)),
                                ("›", lambda: self.move(self.future, self.history)),
                                ("↑", lambda: self.browse(str(PurePosixPath(self.path).parent)))):
            ttk.Button(bar, text=label, width=3, command=callback).pack(side="left")
        self.address = tk.StringVar(value=".")
        field = ttk.Entry(bar, textvariable=self.address, width=12)
        field.pack(side="left", fill="x", expand=True)
        field.bind("<Return>", lambda _: self.browse(self.address.get()))
        ttk.Button(bar, text="打开", width=5, command=lambda: self.browse(self.address.get())).pack(side="right")
        self.table = ttk.Treeview(frame, show="headings", columns=("name", "size"), height=5)
        for col, label, width in (("name", "名称", 156), ("size", "大小 B", 90)):
            self.table.heading(col, text=label)
            self.table.column(col, width=width)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<Double-1>", self.open)
        self.table.bind("<Return>", self.open)
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        ttk.Label(bar, text="筛选").pack(side="left")
        self.query = tk.StringVar()
        self.query.trace_add("write", lambda *_: self.draw())
        ttk.Entry(bar, width=9, textvariable=self.query).pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="新建目录", width=8, command=self.mkdir).pack(side="left")
        ttk.Button(bar, text="SHA-256", width=8, command=self.info).pack(side="left")

    def attach(self, folder, title):
        self.folder = folder
        self.title.configure(text=title)
        self.history.clear()
        self.future.clear()
        self.items = []
        self.draw()
        self.path = "."
        self.sequence += 1
        self.address.set(".")
        if folder:
            self.browse(".")

    def browse(self, path, remember=True):
        if not self.folder:
            self.view.notice.set("请先选择本地目录和远程会话")
            return
        folder = self.folder
        self.sequence += 1
        sequence = self.sequence

        def done(items):
            if sequence != self.sequence:
                return
            if remember and path != self.path:
                self.history.append(self.path)
                self.future.clear()
            self.items = items
            self.path = path
            self.address.set(path)
            self.draw()

        self.view.submit(lambda: list(entries(folder, path)), done)

    def draw(self):
        self.table.delete(*self.table.get_children())
        for i, item in enumerate(self.items):
            if self.query.get().casefold() in item["name"].casefold():
                self.table.insert("", "end", iid=str(i), values=(item["name"], item.get("size", "目录")))

    def move(self, src, dst):
        if src:
            dst.append(self.path)
            self.browse(src.pop(), False)

    def selected(self):
        return [self.items[int(index)] for index in self.table.selection()]

    def open(self, event):
        items = self.selected()
        if len(items) == 1 and items[0]["type"] == "directory":
            self.browse(child(self.path, items[0]["name"]))

    def mkdir(self):
        if not self.folder:
            return
        name = simpledialog.askstring("新建目录", "目录名称", parent=self.table)
        if name:
            folder, base = self.folder, self.path
            self.view.submit(lambda: folder.mkdir(child(base, name)), lambda _: self.browse(self.path))

    def info(self):
        for item in self.selected():
            if item["type"] == "file":
                folder, path = self.folder, child(self.path, item["name"])
                self.view.submit(lambda p=path: folder.info(p),
                                 lambda result, p=path: self.view.notice.set(f"{p} · {result['sha256']}"))
                break


class FileView:
    def __init__(self, page):
        self.page = page
        self.pool = ThreadPoolExecutor(max_workers=page.prefs["workers"], thread_name_prefix="files")
        self.events = SimpleQueue()
        self.jobs = {}
        self.profile = None
        self.enrolled = None
        frame = ttk.Frame(page.tabs, padding=6)
        page.tabs.add(frame, text="文件管理")
        self.shared = tk.StringVar()
        self.notice = tk.StringVar(value="被控端先授权专用目录。控制端选择本地目录，再连接已配对会话。")
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        for text, handler in (("授权本机目录", self.share), ("撤销目录", self.unshare),
                              ("选择本地目录", self.choose), ("连接所选会话", self.connect)):
            ttk.Button(bar, text=text, command=handler).pack(side="left", padx=2)
        self.access = ttk.Button(bar, text="授权 MCP 目录", command=self.allow_mcp)
        self.access.pack(side="left")
        ttk.Label(frame, textvariable=self.notice, wraplength=585).pack(anchor="w", pady=2)
        ttk.Label(frame, textvariable=self.shared, wraplength=590).pack(anchor="w")
        panels = ttk.Frame(frame)
        panels.pack(fill="both", expand=True)
        self.local = Pane(self, panels, "本地电脑")
        self.remote = Pane(self, panels, "远程电脑")
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=3)
        ttk.Button(bar, text="上传 →", command=lambda: self.copy(self.local, self.remote)).pack(side="left")
        ttk.Button(bar, text="← 下载", command=lambda: self.copy(self.remote, self.local)).pack(side="left")
        self.overwrite = tk.BooleanVar()
        ttk.Checkbutton(bar, text="允许覆盖", variable=self.overwrite).pack(side="left")
        for label, op in (("暂停", "pause"), ("恢复", "resume"), ("取消", "cancel")):
            ttk.Button(bar, text=label, width=6, command=lambda action=op: self.control(action)).pack(side="right")
        self.queue = ttk.Treeview(frame, show="headings", columns=("name", "state", "progress", "speed"), height=3)
        for col, label, width in zip(self.queue["columns"], ("传输队列", "状态", "进度", "速度 B/s"),
                                     (194, 142, 94, 92)):
            self.queue.heading(col, text=label)
            self.queue.column(col, width=width)
        self.queue.pack(fill="x")

    def submit(self, work, done):
        future = self.pool.submit(work)
        future.add_done_callback(lambda result: self.events.put((result, done)))

    def tick(self):
        server = self.page.service.server
        folder = server.pairing.folder if server else None
        if folder:
            info = ("读写" if folder.writable else "只读") + f" · {folder.project.root}"
            if folder.progress:
                direction, path, offset, total = folder.progress
                progress = f"{100*offset/total:.1f}%" if type(total) is int and 0 < total < 2**63 else f"{offset} B"
                info += f" · 最近{direction} {path[:60]} {progress}"
            self.shared.set(info)
        else:
            self.shared.set("当前未共享传输目录")
        while not self.events.empty():
            future, done = self.events.get()
            try:
                done(future.result())
            except Exception as exc:
                code = getattr(exc, "code", "请检查会话、路径、文件冲突和目录权限")
                self.notice.set("操作失败 · " + code)
        for key, (job, name) in self.jobs.items():
            percent = f"{100*job.offset/job.size:.1f}%" if job.size else ("100%" if job.result else "—")
            state = "已暂停" if job.paused.is_set() and not job.error and not job.result else job.status
            self.queue.item(key, values=(name, state, percent, job.speed))

    def share(self):
        server = self.page.service.server
        if not server or not server.pairing.authorized(server.pairing.token):
            self.notice.set("请先在共享与授权页完成配对")
            return
        pair, token = server.pairing, server.pairing.token
        path = filedialog.askdirectory(title="只选择用于交换文件的专用目录")
        if not path:
            return
        choice = messagebox.askyesnocancel("确认文件权限", f"{pair.partner_name} 将可读取目录内文件。\n{path}\n"
                                            "是否同时允许写入和覆盖？选择否仅允许读取。")
        if choice is None:
            return

        def grant(folder):
            if server is self.page.service.server and pair.authorized(token):
                pair.share_folder(folder)
                self.notice.set(("已授权读写 · " if choice else "已授权只读 · ") + path)
            else:
                folder.retire()
                self.notice.set("会话已变化，未授权")

        self.submit(lambda: Folder(path, writable=choice), grant)

    def unshare(self):
        server = self.page.service.server
        if server:
            server.pairing.share_folder(None)
        self.notice.set("已撤销本机目录权限")

    def revoke_mcp(self):
        if self.enrolled:
            mcp_sessions.folder_access(self.enrolled)
            self.enrolled = None
            self.access.configure(text="授权 MCP 目录")

    def allow_mcp(self):
        if self.enrolled:
            self.revoke_mcp()
            self.notice.set("已撤销本机 MCP 目录权限")
            return
        if not self.local.folder or not self.remote.folder:
            self.notice.set("请先选择本地目录、接入 Codex 并连接远程目录")
            return
        ref = self.remote.folder.profile
        folder = self.local.folder
        if messagebox.askyesno("确认本地文件授权",
                f"允许已接入 Codex 的会话 {ref} 读取、上传、下载和覆盖以下目录中的文件？"
                f"\n{folder.project.root}\n请选择专用交换目录。"):
            try:
                mcp_sessions.folder_access(ref, folder, self.remote.folder.grant)
            except (OSError, ValueError):
                self.notice.set("请先接入 Codex 并重新检查会话")
                return
            self.enrolled = ref
            self.access.configure(text="撤销 MCP 目录")
            self.notice.set(f"已允许 {ref} 在本地目录中交换文件")

    def choose(self):
        path = filedialog.askdirectory(title="选择本地交换目录")
        if path:
            def attach(folder):
                self.revoke_mcp()
                if self.local.folder:
                    self.local.folder.retire()
                self.local.attach(folder, "本地 · " + path)
            self.submit(lambda: Folder(path, writable=True), attach)

    def connect(self):
        name = self.page.sessions.get(self.page.session_picker.get())
        if not name:
            self.notice.set("请在连接设备页选择配对会话")
            return
        self.revoke_mcp()
        self.profile = name
        self.remote.attach(None, "连接中 · " + name)
        self.submit(lambda: RemoteFolder(mcp_sessions.bind(name)[0]),
                    lambda folder: self.remote.attach(folder, "远程 · " + name) if self.profile == name else None)

    def copy(self, source, destination):
        if not source.folder or not destination.folder or not source.selected():
            self.notice.set("请连接双方目录并选择文件")
            return
        overwrite = self.overwrite.get()
        if overwrite and not messagebox.askyesno("确认覆盖", "校验成功后替换同名文件？"):
            return
        for item in source.selected():
            if item["type"] != "file":
                self.notice.set("请进入目录后选择文件")
                continue
            path = child(source.path, item["name"])
            dest = child(destination.path, item["name"])
            job = Copy(rate=self.page.prefs["rate"] * 1024)
            key = self.queue.insert("", "end", values=(dest, "等待执行"))
            self.jobs[key] = (job, dest)
            self.submit(lambda j=job, a=source.folder, b=destination.folder, p=path, d=dest:
                        j.run(a, b, p, d, overwrite=overwrite),
                        lambda result: destination.browse(destination.path))

    def control(self, action):
        for key in self.queue.selection():
            job = self.jobs[key][0]
            if action == "pause":
                job.paused.set()
            elif action == "resume":
                job.paused.clear()
            else:
                job.cancelled.set()

    def close(self):
        self.revoke_mcp()
        for job, _ in self.jobs.values():
            job.cancelled.set()
        if self.local.folder:
            self.local.folder.retire()
        self.pool.shutdown(wait=False, cancel_futures=True)
