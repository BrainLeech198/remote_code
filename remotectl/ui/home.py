"""Qt controller for the LAN landing page and explicitly approved sessions."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import threading
from .. import updater

from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt
from PySide6.QtWidgets import QMessageBox, QInputDialog, QFileDialog, QSystemTrayIcon, QMenu

from ..agent.lan import Service, CONTROL_ACTIONS, DURATIONS
from ..controller.lan import Controller
from ..core import lan, mcp_sessions
from ..core.lan_discovery import Discovery


def ask(title, text):
    box = QMessageBox()
    box.setWindowTitle(title)
    box.setTextFormat(Qt.PlainText)
    box.setText(text)
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def launch(*args):
    root = Path(__file__).resolve().parents[2]
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd.extend(["-m", "remotectl.ui"])
    subprocess.Popen([*cmd, *args], cwd=root)


class Home(QObject):
    state = Signal(str, str, bool, list)
    result = Signal(object, object)
    message = Signal(str)
    downloading = Signal(bool)
    access = Signal(bool, bool, bool, str)

    def __init__(self):
        super().__init__()
        self.service = Service()
        self.discovery = Discovery()
        self.name = socket.gethostname()[:64]
        self.interface = None
        self.busy = False
        self.closed = False
        self.cancelled = threading.Event()
        self.updating = False
        self.prompt = False
        self.sessions = {}
        self.port = 0
        self.tray = None
        self.pool = ThreadPoolExecutor(1)
        self.result.connect(self.finish)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)

    def attach(self, window):
        from PySide6.QtWidgets import QWidget, QLabel, QPushButton, QHBoxLayout
        bar = self.bar = QWidget(None, Qt.Tool | Qt.WindowStaysOnTopHint)
        bar.setAttribute(Qt.WA_QuitOnClose, False)
        bar.setWindowTitle("Remote Code · 本机正在接受协助")
        layout = QHBoxLayout(bar)
        status = QLabel()
        status.setTextFormat(Qt.PlainText)
        layout.addWidget(status)
        pin = QPushButton("置顶")
        pin.setCheckable(True)
        pin.setChecked(True)
        def change_pin(enabled):
            bar.setWindowFlag(Qt.WindowStaysOnTopHint, enabled)
            bar.show()
        pin.toggled.connect(change_pin)
        layout.addWidget(pin)
        toggle = QPushButton()
        toggle.clicked.connect(self.details)
        layout.addWidget(toggle)
        restrict = QPushButton("改为仅观看")
        restrict.clicked.connect(self.restrict)
        layout.addWidget(restrict)
        stop = QPushButton("立即断开")
        stop.setStyleSheet("background:#b52332;color:white;padding:6px 12px")
        stop.clicked.connect(self.stopSharing)
        layout.addWidget(stop)
        previous = False
        def update(active, paused, folder, scope):
            nonlocal previous
            restrict.setEnabled(not scope.startswith(("只读诊断", "仅观看")))
            status.setText(("已暂停 · " if paused else "协助中 · ") + scope)
            toggle.setText("恢复" if paused else "暂停")
            if active != previous:
                previous = active
                bar.setVisible(active)
        self.access.connect(update)
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        from PySide6.QtWidgets import QApplication, QStyle
        icon = QApplication.style().standardIcon(QStyle.SP_ComputerIcon)
        self.tray = QSystemTrayIcon(icon, self)
        self.menu = QMenu()
        self.menu.addAction("打开 Remote Code", window.showNormal)
        self.toggle = self.menu.addAction("暂停协助", self.details)
        self.menu.addAction("显示控制条", bar.showNormal)
        self.menu.addAction("立即停止共享", self.stopSharing)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda reason: window.showNormal()
                                    if reason == QSystemTrayIcon.DoubleClick else None)

    @Slot()
    def restrict(self):
        server = self.service.server
        if not server:
            return
        pair = server.pairing
        token = pair.token
        if ask("降低权限", "撤销键鼠、命令和共享目录权限？重新授权需要重新配对。已启动的外部程序可能继续运行。"):
            try:
                pair.restrict_to_view(token)
                self.refresh()
            except ValueError:
                self.message.emit("会话已变化")

    @Slot()
    def audit(self):
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QPlainTextEdit
        dialog = QDialog()
        dialog.setWindowTitle("本机协助记录 · 最近 200 条")
        dialog.resize(680, 420)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        rows = self.service.journal.snapshot()[:200]
        view.setPlainText("\n".join(time.strftime("%m-%d %H:%M:%S", time.localtime(row["received"])) +
                         f"   {row['device']}   {row['kind']}   {row['state']}" for row in rows) or "暂无记录")
        QVBoxLayout(dialog).addWidget(view)
        dialog.exec()

    @Slot()
    def stopSharing(self):
        if self.service.server:
            self.share()

    @Slot()
    def folder(self):
        from ..agent.transfer import Folder
        server = self.service.server
        if not server:
            return
        pair = server.pairing
        token = pair.token
        if pair.folder:
            pair.share_folder(None)
            self.refresh()
            return
        if pair.project_access:
            self.message.emit("只读项目诊断不开放额外共享目录")
            return
        if not token or pair.paused or pair.claim_deadline:
            self.message.emit("请先完成配对并恢复协助")
            return
        path = QFileDialog.getExistingDirectory(None, "选择本次共享的文件夹")
        if not path:
            return
        choice, ok = QInputDialog.getItem(None, "目录权限", f"仅本次会话共享 {path}",
                                         ["只读", "允许读取与写入"], 0, False)
        if not ok:
            return
        folder = None
        try:
            folder = Folder(Path(path), writable=choice == "允许读取与写入")
            with pair.lock:
                if self.service.server is not server or not pair.authorized(token) or pair.paused:
                    raise ValueError()
                pair.share_folder(folder)
                folder = None
            self.refresh()
        except (OSError, ValueError, RuntimeError):
            self.message.emit("目录不可用或会话已变化")
        finally:
            if folder:
                folder.close()

    def start(self):
        items = lan.interfaces()
        if items:
            self.interface = min(items, key=lambda row: any(k in row[0].lower()
                                 for k in ("virtual", "vmware", "wsl", "vpn")))
            self.browse()
        self.refresh()
        self.timer.start(1000)
        if updater.windows_install_dir():
            QTimer.singleShot(4000, lambda: self.check_update(True))

    def browse(self):
        self.discovery.stop()
        server = self.service.server
        try:
            self.discovery.start(self.interface[1], self.name, server.server_address[1] if server else None)
        except Exception:
            self.message.emit("附近设备搜索失败，仍可手动输入地址")

    @Slot()
    def network(self):
        if self.service.server or self.busy:
            self.message.emit("请先停止共享或等待连接完成")
            return
        choices = {f"{n}  ·  {ip}": (n, ip) for n, ip in lan.interfaces()}
        if choices:
            key, ok = QInputDialog.getItem(None, "选择网卡", "本机网络", list(choices), 0, False)
            if ok:
                port, ok = QInputDialog.getInt(None, "监听端口", "0 为自动分配", self.port, 0, 65535)
                if not ok:
                    return
                self.port = port
                self.interface = choices[key]
                self.browse()
                self.refresh()

    @Slot()
    def share(self):
        if self.service.server:
            try:
                self.service.stop()
            except Exception:
                self.message.emit("共享服务清理未完成，请再次停止")
                return
        elif self.interface:
            try:
                self.service.start(*self.interface, self.port)
            except Exception:
                self.message.emit("共享失败，请检查网卡与端口")
                return
        else:
            self.message.emit("未检测到局域网地址")
            return
        self.browse()
        self.refresh()

    @Slot()
    def refresh(self):
        if self.closed or self.prompt:
            return
        server = self.service.server
        if server and not server.pairing.active:
            self.service.stop()
            self.browse()
            self.message.emit("对方已断开，共享已停止")
            server = None
        if server and not self.service.check_binding():
            self.discovery.stop()
            server = None
        ip = self.interface[1] if self.interface else "无可用网卡"
        label = "未共享"
        if server:
            ip += ":" + str(server.server_address[1])
            pair = server.pairing
            pending = pair.details()
            label = "共享中 · 等待授权"
            if pair.token:
                label = "已暂停" if pair.paused else "授权中 · " + (pair.partner_name or "远程设备")
            if pending:
                self.prompt = True
                try:
                    self.decide(pair, *pending[0])
                finally:
                    self.prompt = False
        active = bool(server and pair.token and pair.claim_deadline is None)
        paused = bool(active and pair.paused)
        scope = ""
        if active:
            remaining = "直到停止共享" if pair.expires > 1e11 else f"剩余 {max(0, int(pair.expires-time.time())) // 60} 分钟"
            role = "只读诊断" if pair.project_access else "完全控制" if "exec" in pair.actions else "桌面协作" if "click" in pair.actions else "仅观看"
            scope = f"{role} · {remaining}"
        self.access.emit(active, paused, bool(active and pair.folder), scope)
        if self.tray:
            self.tray.setToolTip("Remote Code · " + label + " " + scope)
            self.toggle.setEnabled(active)
            self.toggle.setText("恢复协助" if paused else "暂停协助")
            self.tray.setVisible(bool(server))
        rows = [dict(name=d.name, address=f"{d.ip}:{d.port}") for d in self.discovery.snapshot()]
        self.state.emit(ip, label, bool(server), rows)

    def decide(self, pair, ident, code, name):
        options = {"仅观看": {"screen"}, "AI 诊断（只读项目）": set(), "桌面协作": CONTROL_ACTIONS - {"exec"},
                   "完全控制（允许 AI 托管）": CONTROL_ACTIONS}
        choice, ok = QInputDialog.getItem(None, "远程协助申请",
            f"请与对方核对六位码 {code}，选择本次权限", list(options), 0, False)
        duration = "1 小时"
        if ok:
            duration, ok = QInputDialog.getItem(None, "授权时长", "到期自动结束本次协助",
                                                list(DURATIONS), 0, False)
        actions = options.get(choice, set())
        warning = "对方及其 AI 可查看所有显示器、使用键鼠、连续执行命令、读写当前账号下的文件，无需逐项确认。" if "exec" in actions else (
            "对方可查看并切换显示器。键鼠操作也可启动程序、修改文件。" if "click" in actions else "对方可查看本机屏幕，并可切换显示器。")
        grant = None
        if ok and not actions:
            from ..agent.project_readonly import ProjectReadOnly
            directory = QFileDialog.getExistingDirectory(None, "仅允许诊断此项目")
            ok = bool(directory)
            if ok:
                try:
                    grant = ProjectReadOnly(directory)
                    warning = (f"只读项目 {grant.root}\n允许浏览目录、读取文本尾部、查看审计及固定 Shell 版本检查。"
                               "不授予屏幕、键鼠、任意命令或文件写入。")
                except (ValueError, OSError):
                    ok = False
                    self.message.emit("项目目录不可用，已拒绝")
        allow = ok and ask("确认授权", f"{name} · {code}\n{choice} · {duration}\n{warning}\n确认身份和权限后允许连接？")
        try:
            with pair.lock:
                pair.decide(ident, code, allow, allow and bool(actions), actions=actions,
                            duration=DURATIONS.get(duration, 900))
                if allow and grant:
                    grant.lock = pair.lock
                    pair.project_access = grant
                    grant._record("grant", ".", "approved")
                    grant = None
        except ValueError:
            self.message.emit("申请已失效，请重新连接")
        finally:
            if grant:
                grant.close()

    @Slot()
    def details(self):
        if not self.service.server:
            return
        pair = self.service.server.pairing
        if pair.token and pair.claim_deadline is None:
            try:
                pair.set_paused(not pair.paused)
            except ValueError:
                self.message.emit("会话已结束")
            self.refresh()
        else:
            QMessageBox.information(None, "本机证书指纹", lan.fingerprint(self.service.der))

    def submit(self, work, callback):
        self.pool.submit(work).add_done_callback(lambda f: self.result.emit(f, callback))

    @Slot(object, object)
    def finish(self, future, callback):
        if self.closed:
            return
        try:
            callback(future.result())
        except Exception:
            self.busy = False
            self.message.emit("无法连接，请检查地址、对方授权和防火墙")

    @Slot(str)
    def connectTo(self, value):
        if self.busy:
            return
        self.busy = True
        self.message.emit("正在检查设备…")
        ip, _, port = value.strip().partition(":")
        client = Controller(self.interface[1] if self.interface else None)
        def inspected(fp):
            if not ask("核对设备", f"{value}\n{fp}\n请对方点击「核对指纹」核对完整指纹。确认一致？"):
                self.busy = False
                self.message.emit("已取消")
                return
            client.confirm(fp)
            self.submit(lambda: client.begin(self.name), wait)
        profile = "LAN-" + secrets.token_hex(8)
        def wait(code):
            self.message.emit("核对码 " + code + " · 等待对方同意")
            deadline = time.monotonic() + 120
            def poll():
                if not self.closed:
                    self.submit(lambda: client.claim(profile), claimed)
            def claimed(state):
                if state == "pending" and time.monotonic() < deadline:
                    QTimer.singleShot(850, poll)
                    return
                self.busy = False
                if state != "已保存":
                    self.message.emit("对方拒绝或申请已过期")
                    return
                ref, _ = mcp_sessions.bind(profile)
                self.sessions[profile] = (value, ref, client.granted_control)
                self.message.emit("已连接 · " + value)
                launch("--session", profile, ref.session_id, *([] if client.granted_control else ["--diagnose"]))
            poll()
        self.submit(lambda: client.inspect(ip, port or "8765"), inspected)

    @Slot()
    def sessionsDialog(self):
        choices = {f"{value} · {name}": ref for name, (value, ref, control) in self.sessions.items()}
        if not choices:
            self.message.emit("暂无连接记录")
            return
        key, ok = QInputDialog.getItem(None, "本次连接", "选择设备", list(choices), 0, False)
        if ok:
            ref = choices[key]
            if ask("断开连接", f"断开 {key}？选择否可重新打开工作区。"):
                self.submit(lambda: Controller().disconnect(ref), lambda _: self.sessions.pop(str(ref), None))
            else:
                launch("--session", str(ref), ref.session_id, *([] if self.sessions[str(ref)][2] else ["--diagnose"]))

    @Slot()
    def classic(self):
        launch("--classic")

    @Slot()
    def updateCheck(self):
        self.check_update(False)

    @Slot()
    def cancelUpdate(self):
        self.cancelled.set()

    def check_update(self, quiet):
        if self.updating or self.closed:
            return
        self.updating = True
        def check():
            try:
                return updater.latest_release()
            except Exception:
                return False
        def found(info):
            self.updating = False
            if not info:
                if not quiet:
                    self.message.emit("已是最新版本" if info is None else "无法检查更新，请检查网络或发布源")
                return
            version, release = info
            directory = updater.windows_install_dir()
            if not directory:
                if ask("发现新版", f"{version} · 便携或源码版可从官方发布页下载。打开页面？"):
                    import webbrowser
                    webbrowser.open(updater.RELEASE_PAGE)
                return
            if not ask("发现新版", f"下载 Remote Code {version}？校验成功后会再次提示安装。"):
                return
            self.updating = True
            self.cancelled.clear()
            self.downloading.emit(True)
            def download():
                try:
                    return updater.download_windows_update(version, release, directory, self.cancelled,
                        lambda n: self.message.emit(f"下载更新 {n}%"))
                except Exception:
                    return None
            self.submit(download, install)
        def install(update):
            self.updating = False
            self.downloading.emit(False)
            if self.cancelled.is_set():
                if update:
                    update.discard()
                self.message.emit("已取消更新")
                return
            if not update:
                self.message.emit("下载或校验失败，未启动安装")
                return
            if self.service.server or self.sessions:
                update.discard()
                self.message.emit("当前仍有连接或共享，请停止后再更新")
                return
            if not ask("安装更新", "校验通过。安装将退出 Remote Code 和本安装目录的 MCP，确认已保存工作？"):
                update.discard()
                self.message.emit("已取消更新")
                return
            if self.closed or self.service.server or self.sessions or self.busy:
                update.discard()
                self.message.emit("连接状态已变化，请结束共享和连接后重试")
                return
            try:
                updater.launch_windows_update(update)
            except Exception:
                update.discard()
                self.message.emit("无法启动更新程序，已保留当前版本")
                return
            from PySide6.QtWidgets import QApplication
            QApplication.quit()
        self.submit(check, found)

    def close(self):
        self.closed = True
        if hasattr(self, "bar"):
            self.bar.close()
        if self.tray:
            self.tray.hide()
        self.cancelled.set()
        self.timer.stop()
        try:
            self.service.stop()
        finally:
            try:
                self.discovery.stop()
            finally:
                self.pool.shutdown(wait=False, cancel_futures=True)
