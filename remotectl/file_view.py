"""Two-pane desktop file workspace. Disk and LAN jobs never access Tk."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from tkinter.scrolledtext import ScrolledText
from queue import SimpleQueue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from .agent.transfer import Folder
from .controller.transfer import Copy, RemoteFolder, child, entries
from .core import mcp_sessions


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
        self.table = ttk.Treeview(frame, show="headings", columns=("name", "size", "time"), height=4)
        for col, label, width in (("name", "名称", 125), ("size", "大小 B", 80), ("time", "修改时间", 129)):
            self.table.heading(col, text=label)
            self.table.column(col, width=width)
        self.table.pack(fill="both", expand=True)
        tools = ttk.Frame(frame)
        tools.pack(fill="x")
        for label, handler in (("预览文本",self.preview),("重命名",lambda:self.edit(False)),
                               ("删除",lambda:self.edit(True))):
            ttk.Button(tools,text=label,width=8,command=handler).pack(side="left")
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
                try:
                    stamp = datetime.fromtimestamp(item["modified_ns"]/1e9).strftime("%y-%m-%d %H:%M")
                except (KeyError, ValueError, TypeError, OSError, OverflowError):
                    stamp = "—"
                size = item["size"] if item["type"]=="file" else "目录"
                self.table.insert("", "end", iid=str(i), values=(item["name"], size, stamp))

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

    def preview(self):
        items = self.selected()
        if len(items) != 1 or items[0]["type"] != "file":
            return
        path, folder = child(self.path, items[0]["name"]), self.folder

        def read():
            raw = folder.read(path,0)
            if b"\0" in raw[:65536]:
                raise ValueError()
            return raw[:65536].decode("utf-8-sig",errors="replace")

        def show(text):
            win = tk.Toplevel(self.table)
            win.title(f"只读预览 · 前 64 KiB · {path}")
            box = ScrolledText(win,width=75,height=24,wrap="word")
            box.pack(fill="both",expand=True)
            box.insert("end",text)
            box.configure(state="disabled")

        self.view.submit(read,show)

    def edit(self, delete):
        items = self.selected()
        if len(items)!=1 or not self.folder:
            return
        if not self.folder.manage:
            self.view.notice.set("需要目录所有者另行允许重命名和删除")
            return
        item = items[0]
        folder, path = self.folder, child(self.path,item["name"])
        new = None
        if delete:
            if not messagebox.askyesno("永久删除", f"删除 {path}？仅支持文件或空目录，无法撤销。"):
                return
        else:
            new = simpledialog.askstring("重命名","新名称",initialvalue=item["name"],parent=self.table)
            if not new:
                return
        self.view.submit(lambda:folder.manage_entry(path,item["type"]=="directory",new),
                         lambda _:self.browse(self.path))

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
        self.policy = ttk.Combobox(bar, width=9, state="readonly",
                                   values=("跳过","覆盖","保留两份","比较差异","仅变化"))
        self.policy.current(0)
        self.policy.pack(side="left",padx=4)
        self.compress = tk.BooleanVar()
        ttk.Checkbutton(bar,text="压缩",variable=self.compress).pack(side="left")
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
            eta = f" · {max(0,round((job.size-job.offset)/job.speed))} s" if job.speed and job.offset<job.size else ""
            if job.current_file:
                name = f"{len(job.manifest)}/{job.total_files} · {job.current_file}"
            self.queue.item(key, values=(name, state, percent+eta, job.speed))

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

        manage = bool(choice and messagebox.askyesno("目录管理权限",
                       "是否额外允许对方重命名和永久删除文件及空目录？", default="no"))

        def grant(folder):
            if server is self.page.service.server and pair.authorized(token):
                pair.share_folder(folder)
                self.notice.set(("已授权读写 · " if choice else "已授权只读 · ") + path)
            else:
                folder.retire()
                self.notice.set("会话已变化，未授权")

        self.submit(lambda: Folder(path, writable=choice, manage=manage), grant)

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
            self.submit(lambda: Folder(path, writable=True, manage=True), attach)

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
        policy = self.policy.get()
        if policy in ("覆盖","仅变化") and not messagebox.askyesno("确认覆盖", "校验成功后替换同名文件？"):
            return
        for item in source.selected():
            path = child(source.path, item["name"])
            dest = child(destination.path, item["name"])
            job = Copy(rate=self.page.prefs["rate"] * 1024, compressed=self.compress.get())
            key = self.queue.insert("", "end", values=(dest, "等待执行"))
            self.jobs[key] = (job, dest)
            def done(result, j=job):
                if policy == "比较差异":
                    comparisons = j.manifest or [result]
                    changed = sum(not v.get("equal",False) for v in comparisons)
                    self.notice.set(f"对比 {len(comparisons)} 个文件，{changed} 个缺失或不同。"
                                    "选择文件点 SHA-256 查看校验值。")
                else:
                    destination.browse(destination.path)

            self.submit(lambda j=job, a=source.folder, b=destination.folder, p=path,
                        d=dest, is_dir=item["type"]=="directory":
                        j.run(a,b,p,d,directory=is_dir,policy=policy), done)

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
