"""Read and cancel already-authorized jobs on the explicitly selected session."""
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText
from .core import mcp_sessions
from .controller.task_client import call

LABELS = {"completed":"成功","cancelled":"已取消","running":"执行中","queued":"等待执行",
          "timeout":"超时","failed":"失败","unknown":"结果未知"}


class TaskView:
    def __init__(self, desk):
        self.desk = desk
        self.page = desk.new("远程任务")
        self.session = self.bound = None
        self.loading = False
        self.offset = 0
        bar = ttk.Frame(self.page)
        bar.pack(fill="x")
        for text, fn in (("刷新任务", self.refresh), ("查看输出", self.output),
                         ("下一页",self.next_page), ("取消任务",self.cancel)):
            ttk.Button(bar, text=text, command=fn).pack(side="left", padx=3)
        self.note = tk.StringVar(value="先选择一个已配对会话，点击刷新任务。")
        ttk.Label(self.page, textvariable=self.note, wraplength=680).pack(anchor="w", pady=4)
        self.table = ttk.Treeview(self.page, columns=("id","action","status","elapsed","exit"),
                                  show="headings", height=5, selectmode="browse")
        for col, label, width in zip(self.table["columns"],("任务编号","类型","状态","执行 ms","返回码"),
                                     (240,90,90,110,85)):
            self.table.heading(col,text=label)
            self.table.column(col,width=width)
        self.table.pack(fill="both",expand=True)
        self.table.bind("<<TreeviewSelect>>",lambda _: self.clear())
        self.view = ScrolledText(self.page, height=6, width=60, wrap="word",state="disabled")
        self.view.pack(fill="both",expand=True,pady=6)

    def selected(self):
        page = self.desk.page
        return page.sessions.get(page.session_picker.get())

    def clear(self, text=""):
        self.offset = 0
        self.view.configure(state="normal")
        self.view.delete("1.0","end")
        self.view.insert("end",text)
        self.view.configure(state="disabled")

    def reset(self):
        self.session = self.selected()
        self.bound = None
        self.table.delete(*self.table.get_children())
        self.clear()
        self.note.set("当前目标已变化，请刷新任务。")

    def request(self, name, done, **args):
        selected = self.selected()
        if self.loading or not selected:
            return
        if self.session != selected:
            self.reset()
        ref = self.bound
        if args and not ref:
            return
        self.loading = True
        self.note.set("正在查询所选会话…")

        def work():
            try:
                current, record = mcp_sessions.bind(selected)
                if ref and current.session_id != ref.session_id:
                    return None
                return current, call(record, name, args, "")
            except Exception:
                return None

        def finish(response):
            self.loading = False
            if self.selected() != selected:
                self.reset()
                return
            if not response:
                self.note.set("查询未完成，请检查会话、权限和对端版本。")
                return
            self.bound, result = response
            self.note.set(f"{selected}  ·  仅显示当前权限下的任务")
            if not args or self.table.selection() == (args["task_id"],):
                done(result)

        self.desk.submit(work, finish)

    def refresh(self):
        def display(result):
            self.table.delete(*self.table.get_children())
            self.clear()
            for row in reversed(result["tasks"]):
                self.table.insert("", "end", iid=row["task_id"],values=(
                    row["task_id"],row["action"],LABELS.get(row["state"],"未知"),
                    row["execution_ms"] if row["execution_ms"] is not None else "—",
                    row["exit_code"] if row["exit_code"] is not None else "—"))
        self.request("remote_list_tasks",display)

    def output(self, offset=0):
        if self.table.selection():
            def display(result):
                self.clear("stdout\n" + result["stdout"] + "\n\nstderr\n" + result["stderr"])
                self.offset = result["next_offset"]
                self.note.set(f"偏移 {offset} · " + ("输出已截断" if result["truncated"] else "输出可能包含敏感内容"))
            self.request("remote_task_output",display,task_id=self.table.selection()[0],offset=offset)

    def next_page(self):
        if self.offset:
            self.output(self.offset)

    def cancel(self):
        if self.table.selection() and messagebox.askyesno("取消任务", "请求终止所选受管任务？已完成的操作无法撤回。"):
            self.request("remote_cancel_task", lambda _: self.refresh(),task_id=self.table.selection()[0])
