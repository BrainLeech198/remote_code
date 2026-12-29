"""Live LAN journal and a preview of exactly the rows selected for export."""
from datetime import datetime
import json
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from .agent.audit import RISK


def select(rows, query, mode, since):
    for row in rows:
        if row["received"] < since:
            continue
        if mode == "仅失败" and row["state"] not in ("失败", "超时", "已拒绝", "结果未知"):
            continue
        if mode == "高风险" and row["kind"] not in RISK:
            continue
        if mode == "文件变更" and row["kind"] not in ("修改建议", "文件修改", "文件重命名", "文件删除", "新建目录"):
            continue
        content = " ".join(str(row.get(k, "")) for k in (
            "kind", "state", "source", "device", "session", "path", "detail", "id", "request_id", "cwd"))
        if all(word in content.casefold() for word in query.casefold().split()):
            yield row


def grouped(rows):
    buckets = {}
    for row in rows:
        if row["kind"] in ("连接心跳", "健康检查", "屏幕截图", "鼠标移动", "任务查询", "任务输出", "文件下载", "文件上传") and row["state"] == "成功":
            key = (row["session"], row["source"], row["kind"], row.get("path"), int(row["received"] // 10))
        else:
            key = row["id"]
        buckets.setdefault(key, []).append(row)
    return list(buckets.values())


def summary_text(row):
    text = row.get("path") or row.get("detail") or row.get("error") or ""
    return " ".join(text.split())[:120]


def describe_row(row):
    fields = [
        ("操作", "kind"), ("状态", "state"), ("操作编号", "id"), ("请求编号", "request_id"),
        ("会话", "session"), ("设备", "device"), ("来源", "source"),
        ("收到", "received"), ("开始", "started"), ("完成", "finished"),
        ("排队 ms", "queue_ms"), ("执行 ms", "elapsed_ms"), ("工作目录", "cwd"),
        ("文件", "path"), ("内容", "detail"), ("退出码", "exit_code"),
        ("标准输出字符数", "stdout_chars"), ("错误输出字符数", "stderr_chars"),
        ("错误", "error"), ("发送字节", "sent"), ("接收字节", "received_bytes"),
        ("重试", "retry"), ("取消", "cancelled"), ("过程", "history")]
    lines = []
    for label, key in fields:
        value = row.get(key)
        if value is None or value == "":
            continue
        if key in ("received", "started", "finished"):
            value = datetime.fromtimestamp(value).isoformat(" ", timespec="milliseconds")
        elif isinstance(value, bool):
            value = "是" if value else "否"
        elif key == "history":
            value = " → ".join(value)
        lines.append(f"{label}  {value}")
    return "\n".join(lines)


def stamp(seconds):
    return datetime.fromtimestamp(seconds).strftime("%H:%M:%S")


class AuditView:
    def __init__(self, tabs, sharing, journal):
        self.journal = journal
        self.version = None
        self.groups = {}
        self.rendered = {}
        self.shown = None
        page = ttk.Frame(tabs, padding=8)
        tabs.add(page, text="操作记录")
        self.summary = tk.StringVar(value="实时操作记录 · 暂无请求")
        ttk.Button(sharing, textvariable=self.summary,
                   command=lambda: tabs.select(page)).pack(fill="x", pady=6)
        bar = ttk.Frame(page)
        bar.pack(fill="x")
        ttk.Label(bar, text="搜索").pack(side="left")
        self.query = ttk.Entry(bar, width=14)
        self.query.pack(side="left", fill="x", expand=True, padx=4)
        self.mode = ttk.Combobox(bar, state="readonly", width=9,
                                 values=("全部", "仅失败", "高风险", "文件变更"))
        self.mode.current(0)
        self.mode.pack(side="left")
        self.period = ttk.Combobox(bar, state="readonly", width=8,
                                   values=("全部时间", "1 分钟", "5 分钟", "30 分钟"))
        self.period.current(0)
        self.period.pack(side="left")
        self.pause = tk.BooleanVar()
        ttk.Checkbutton(bar, text="暂停滚动", variable=self.pause).pack(side="left")
        ttk.Button(bar, text="导出预览", command=self.preview).pack(side="right")
        if hasattr(journal, "configure"):
            ttk.Button(bar, text="留存", width=5, command=self.retention).pack(side="right")
        self.note = ttk.Label(page, text="搜索设备、会话、操作、状态、路径或命令，空格分隔关键词")
        self.note.pack(anchor="w", pady=4)
        pane = ttk.Panedwindow(page, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane)
        pane.add(left, weight=3)
        self.table = ttk.Treeview(left, columns=("time", "kind", "content", "state", "ms"),
                                  show="headings", selectmode="browse", height=7)
        for col, label, width in zip(self.table["columns"], ("时间", "操作", "内容", "状态", "耗时 ms"),
                                     (76, 118, 190, 78, 76)):
            self.table.heading(col, text=label)
            self.table.column(col, width=width, minwidth=52)
        scroll = ttk.Scrollbar(left, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        right = ttk.Frame(pane)
        pane.add(right, weight=2)
        ttk.Label(right, text="详情 · 可选择复制").pack(anchor="w")
        self.detail = ScrolledText(right, width=25, height=8, wrap="char", state="disabled")
        self.detail.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.show)
        self.rows = []
        self.page = page

    def show(self, event=None):
        ids = self.table.selection()
        group = self.groups.get(ids[0], []) if ids else []
        if self.shown == group:
            return
        self.shown = group
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        for row in group:
            self.detail.insert("end", describe_row(row) + "\n\n")
        self.detail.configure(state="disabled")

    def refresh(self):
        minutes = (0, 1, 5, 30)[self.period.current()]
        version = (self.journal.revision, self.query.get(), self.mode.get(), minutes,
                   int(time.time()) if minutes else 0, self.pause.get())
        if self.version == version:
            return
        self.version = version
        rows = self.journal.snapshot()
        if rows:
            latest = next((r for r in rows if r["finished"] is None), rows[0])
            self.summary.set(f"实时操作记录  ·  {stamp(latest['received'])}  {latest['kind']}  "
                             f"{latest['state']}    查看详情 ›")
        else:
            self.summary.set("实时操作记录 · 暂无请求")
        if self.pause.get():
            return
        self.rows = list(select(rows, version[1], version[2], time.time() - minutes * 60 if minutes else 0))
        self.note.configure(text=getattr(self.journal, "warning", "") + f"匹配 {len(self.rows)} 条 · 内存已轮换 {self.journal.evicted} 条 · "
                            "可搜索设备、会话、操作、状态、路径和命令")
        visible = grouped(self.rows)
        self.groups = {group[0]["id"]: group for group in visible}
        for key in self.table.get_children():
            if key not in self.groups:
                self.table.delete(key)
                self.rendered.pop(key, None)
        for index, (key, group) in enumerate(self.groups.items()):
            row = group[0]
            kind = row["kind"] + (f" ×{len(group)}" if len(group) > 1 else "")
            ms = row["elapsed_ms"]
            values = (stamp(row["received"]), kind, summary_text(row), row["state"], "—" if ms is None else ms)
            if self.rendered.get(key) == values:
                continue
            if key in self.rendered:
                self.table.item(key, values=values)
            else:
                self.table.insert("", index, iid=key, values=values)
            self.rendered[key] = values
        self.show()

    def retention(self):
        win = tk.Toplevel(self.page)
        win.title("仅本机保存 · Windows 用户加密")
        journal = self.journal
        fields = []
        for label, value in (("保存天数（1–365）", journal.days), ("数据库上限 MiB（1–512）", journal.megabytes)):
            ttk.Label(win, text=label).pack(anchor="w", padx=12, pady=4)
            field = ttk.Entry(win)
            field.insert(0, str(value))
            field.pack(fill="x", padx=12)
            fields.append(field)

        def save():
            try:
                journal.configure(*(int(field.get()) for field in fields))
                win.destroy()
            except ValueError:
                messagebox.showerror("无法保存", "请按范围填写整数", parent=win)

        def clear():
            if messagebox.askyesno("清除历史", "删除全部已结束的操作记录？此操作无法撤销。", parent=win):
                journal.clear()
                self.pause.set(False)
                self.refresh()
                win.destroy()

        ttk.Button(win, text="保存并按上限清理", command=save).pack(pady=8)
        def open_directory():
            import os
            if journal.path.parent.is_dir():
                os.startfile(str(journal.path.parent))

        ttk.Button(win, text="打开日志目录", command=open_directory).pack(pady=4)
        ttk.Button(win, text="清除历史记录", command=clear).pack(pady=4)

    def preview(self):
        self.refresh()
        raw = json.dumps(self.rows, ensure_ascii=False, indent=2)
        win = tk.Toplevel(self.page)
        win.title("导出前核对 · 可能包含设备名、命令和文件路径")
        view = ScrolledText(win, width=75, height=24)
        view.pack(fill="both", expand=True)
        view.insert("end", raw)
        view.configure(state="disabled")

        def save():
            name = filedialog.asksaveasfilename(parent=win, defaultextension=".json")
            if not name:
                return
            result = []

            def write():
                try:
                    Path(name).write_text(raw, encoding="utf8")
                    result.append("导出完成")
                except OSError:
                    result.append("导出失败，请检查路径和权限")

            def check():
                if result:
                    win.title(result[0])
                else:
                    win.after(100, check)

            threading.Thread(target=write, daemon=True).start()
            check()

        ttk.Button(win, text="保存以上明文记录", command=save).pack(pady=6)
