"""Session-bound Qt workspace actions. All remote calls run off the GUI thread."""
import base64
from pathlib import Path
import secrets
import threading
import time

from PySide6.QtCore import QObject, Signal, Slot, QTimer
from PySide6.QtWidgets import QFileDialog, QInputDialog

from ..agent.transfer import Folder
from ..controller.frame_client import fetch
from ..controller.task_client import call
from ..controller.transfer import Copy, RemoteFolder, entries
from ..core import lan, mcp_sessions
from .home import ask, launch


def query(ref, path):
    record = lan.load_record(ref)
    return lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                       path, {}, record["token"], source_ip=record.get("source_ip"))


def copy_one(job, remote, local_path, remote_name, upload):
    local = Folder(local_path.parent, writable=not upload)
    try:
        if upload:
            return job.run(local, remote, local_path.name, remote_name)
        return job.run(remote, local, remote_name, local_path.name)
    finally:
        local.close()


class Tools(QObject):
    completed = Signal(object, object)
    message = Signal(str)
    switch = Signal()

    def __init__(self, ref):
        super().__init__()
        self.ref = ref
        self.opened = time.time()
        self.closed = self.busy = False
        self.job = None
        self.completed.connect(self.finish)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.progress)

    def run(self, work, done):
        if self.busy or self.closed:
            return
        self.busy = True
        self.message.emit("正在请求…")
        def worker():
            try:
                result = work()
            except Exception:
                result = None
            if not self.closed:
                self.completed.emit(result, done)
        threading.Thread(target=worker, daemon=True).start()

    @Slot(object, object)
    def finish(self, result, done):
        self.busy = False
        self.timer.stop()
        job, self.job = self.job, None
        if self.closed:
            return
        if result is None:
            self.message.emit(("传输" + job.status + " · " + str(job.error)) if job else
                              "请求未确认，请核对权限与连接。操作不会自动重试")
            return
        self.message.emit("")
        try:
            done(result)
        except (KeyError, ValueError, TypeError, OSError):
            self.message.emit("无法处理此设备的响应")

    def progress(self):
        job = self.job
        if job:
            self.message.emit(f"{job.status} · {job.offset/1048576:.1f}/{job.size/1048576:.1f} MiB · {job.speed/1048576:.1f} MiB/s")

    def close(self):
        self.closed = True
        self.timer.stop()
        if self.job:
            self.job.cancelled.set()

    @Slot(str)
    def action(self, key):
        if key == "cancel" and self.job:
            self.job.cancelled.set()
            return
        if self.busy or self.closed or not self.ref:
            return
        if key == "readiness":
            def verify():
                status = query(self.ref, "/lan/status")
                return status, mcp_sessions.recently_checked(self.ref, self.opened)
            def show(result):
                status, checked = result
                if status["paused"]:
                    self.message.emit("对端已暂停授权")
                    return
                permissions = status["permissions"]
                scope = "、".join(title for flag, title in (("project_read","只读项目"), ("screen","观看"), ("desktop","键鼠"),
                                  ("shell","命令"), ("file_read","读文件"), ("file_write","写文件"))
                                  if permissions.get(flag) is True)
                self.report("当前目标 · MCP 接入检查",
                            f"会话编号  {self.ref.session_id}\n当前权限  {scope or '状态查询'}\n\n" +
                            ("本窗口打开后，MCP 客户端已在最近 60 秒核验此会话。" if checked else
                             "尚未确认客户端加载。请在 Codex 中调用 remote_list_sessions，核对目标后对该编号调用 remote_connection_status，再重新检查。"))
            self.run(verify, show)
        elif key == "display":
            self.run(lambda: fetch(lan.load_record(self.ref), "displays", {}), self.display)
        elif key == "history":
            self.run(lambda: query(self.ref, "/lan/operations"), self.history)
        elif key == "tasks":
            self.run(lambda: call(lan.load_record(self.ref), "remote_list_tasks", {}, None), self.tasks)
        elif key == "terminal":
            self.run(lambda: query(self.ref, "/lan/status"), self.command)
        elif key in ("upload", "download"):
            def open_folder():
                remote = RemoteFolder(self.ref)
                names = [] if key == "upload" else [i["name"] for i in entries(remote, ".") if i["type"] == "file"]
                return remote, names
            self.run(open_folder, lambda result: self.transfer(*result, key == "upload"))

    def transfer(self, remote, names, upload):
        if upload:
            if not remote.writable:
                self.message.emit("对方仅允许读取")
                return
            filename, _ = QFileDialog.getOpenFileName(None, "选择上传到对方共享目录的文件")
            if not filename:
                return
            name = Path(filename).name
        else:
            if not names:
                self.message.emit("对方共享目录下没有可下载的文件")
                return
            name, ok = QInputDialog.getItem(None, "下载", "共享目录中的文件", names, 0, False)
            if not ok:
                return
            filename, _ = QFileDialog.getSaveFileName(None, "另存为新文件", name)
            if not filename or Path(filename).exists():
                self.message.emit("未下载，请选择不存在的新文件名")
                return
        job = self.job = Copy()
        self.timer.start(300)
        self.run(lambda: copy_one(job, remote, Path(filename), name, upload),
                 lambda r: self.message.emit(f"传输完成 · SHA-256 {r['sha256'][:12]}…"))

    def display(self, result):
        options = {f"{d['display_id']} · {d['width']} × {d['height']}": d for d in result["displays"]}
        label, ok = QInputDialog.getItem(None, "切换显示器", "将重新连接画面并释放键鼠", list(options), 0, False)
        if ok:
            display = options[label]
            args = [] if display["primary"] else ["--display", display["display_id"]]
            launch("--session", str(self.ref), self.ref.session_id, *args)
            self.switch.emit()

    def history(self, result):
        rows = [time.strftime("%H:%M:%S", time.localtime(r["received"])) +
                f"    {r['kind']}    {r['state']}" for r in result["events"][:50]]
        self.report("本次会话 · 最近操作", "\n".join(rows) or "暂无记录")

    def report(self, title, text):
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QPlainTextEdit
        dialog = QDialog()
        dialog.setWindowTitle(title)
        dialog.resize(620, 420)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        QVBoxLayout(dialog).addWidget(view)
        dialog.exec()

    def command(self, status):
        if not status["permissions"].get("shell") or status["paused"]:
            self.message.emit("当前会话没有命令权限")
            return
        command, ok = QInputDialog.getMultiLineText(None, "远程 PowerShell", "以对方当前账号执行一次")
        if not ok or not command.strip() or not ask("确认执行", command):
            return
        ident = secrets.token_hex(12)
        self.run(lambda: call(lan.load_record(self.ref), "remote_exec_async", {"command":command}, ident),
                 lambda result: self.message.emit(f"{result['state']} · {ident} · 请在任务中查看"))

    def tasks(self, result):
        rows = {f"{r['task_id']} · {r['action']} · {r['state']}": r for r in reversed(result["tasks"])}
        if not rows:
            self.message.emit("当前权限下暂无任务")
            return
        label, ok = QInputDialog.getItem(None, "任务", "选择任务查看输出或请求取消", list(rows), 0, False)
        if not ok:
            return
        ident = rows[label]["task_id"]
        if rows[label]["state"] in ("running", "queued") and ask("取消任务", f"请求取消 {ident}？选择否查看当前输出。"):
            self.run(lambda: call(lan.load_record(self.ref), "remote_cancel_task", {"task_id":ident}, None),
                     lambda result: self.message.emit("取消请求返回 · " + result["state"]))
            return
        def output():
            out, err = [], []
            for offset in range(0, 65536, 4096):
                page = call(lan.load_record(self.ref), "remote_task_output", {"task_id":ident, "offset":offset}, None)
                out.append(page["stdout"])
                err.append(page["stderr"])
                if page.get("next_offset") is None:
                    break
            return f"{page['state']} · exit {page.get('exit_code')}\n" + "".join(out) + "\n" + "".join(err)
        self.run(output, lambda text: self.report(ident, text))
