"""Manual LAN certificate confirmation and temporary pairing UI."""

import base64
import os
import time

from ..core import lan


class Controller:
    def __init__(self, source_ip=None):
        self.source_ip = source_ip
        self.candidate = None
        self.approved = None
        self.pending = None
        self.granted_control = None

    def inspect(self, ip, port):
        self.candidate = self.approved = self.pending = None
        ip, port = lan.private_ip(ip), int(port)
        if not 1 <= port <= 65535:
            raise ValueError("端口无效")
        der = lan.candidate_certificate(ip, port, self.source_ip)
        self.candidate = (ip, port, der)
        return lan.fingerprint(der)

    def confirm(self, fingerprint):
        if not self.candidate or fingerprint != lan.fingerprint(self.candidate[2]):
            raise ValueError("请重新获取并核对指纹")
        self.approved = self.candidate
        self.candidate = None

    def begin(self, display_name=None):
        if not self.approved:
            raise ValueError("请先核对指纹")
        ip, port, der = self.approved
        payload = {"display_name": display_name} if display_name else None
        self.pending = lan.request(ip, port, der, "/lan/pair", payload, source_ip=self.source_ip)
        return self.pending["code"]

    def claim(self, name):
        if not self.pending or not self.approved:
            raise ValueError("请先申请")
        path = lan.record_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ValueError("该会话名正在使用") from None
        os.close(fd)
        try:
            if path.exists():
                raise ValueError("同名 LAN 会话已存在，请使用新名称")
            return self._claim_new(name)
        finally:
            lock.unlink(missing_ok=True)

    def _claim_new(self, name):
        ip, port, der = self.approved
        result = lan.request(ip, port, der, "/lan/claim",
                             {k: self.pending[k] for k in ("id", "secret")}, source_ip=self.source_ip)
        if result["state"] != "approved":
            return result["state"]
        self.pending = None
        record = dict(ip=ip, port=port, der=base64.b64encode(der).decode("ascii"),
                      token=result["token"], expires=result["expires"])
        if self.source_ip is not None:
            record["source_ip"] = self.source_ip
        try:
            lan.save_record(name, record)
        except Exception:
            try:
                lan.request(ip, port, der, "/lan/revoke", token=record["token"], source_ip=self.source_ip)
            finally:
                self.approved = None
            raise
        self.approved = None
        self.granted_control = result.get("remote_control")
        return "已保存"

    def disconnect(self, name):
        try:
            record = lan.load_record(name)
            lan.request(record["ip"], record["port"], base64.b64decode(record["der"]),
                        "/lan/revoke", token=record["token"], source_ip=record.get("source_ip"))
            return True
        finally:
            lan.remove_record(name)
            self.candidate = self.approved = self.pending = None


def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox

    from ..branding import set_window_icon
    root = tk.Tk()
    set_window_icon(root)
    root.title("RemoteCtl 手动局域网连接")
    controller = Controller()
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    ip, port, name = tk.StringVar(), tk.StringVar(value="8765"), tk.StringVar(value="GamePC-LAN")
    status = tk.StringVar(value="先在现场核对被控端证书指纹")
    digest = tk.StringVar()
    for label, var in (("被控端私网 IPv4", ip), ("端口", port), ("临时会话名", name)):
        ttk.Label(frame, text=label).pack(anchor="w")
        ttk.Entry(frame, textvariable=var, width=52).pack(fill="x")
    ttk.Label(frame, textvariable=digest, wraplength=500).pack(anchor="w", pady=8)
    ttk.Label(frame, textvariable=status, wraplength=500).pack(anchor="w", pady=8)
    def guarded(action):
        def run():
            try:
                action()
            except Exception:
                status.set("操作失败，请检查地址、证书、授权及服务状态")
                messagebox.showerror("局域网", status.get())
        return run
    def inspect():
        digest.set("SHA-256 " + controller.inspect(ip.get(), port.get()))
        status.set("逐组与被控端屏幕核对完整指纹")
    def confirm():
        if messagebox.askyesno("现场核对", "已与被控端屏幕核对完整指纹？"):
            controller.confirm(digest.get().removeprefix("SHA-256 "))
            status.set("已确认，可申请配对")
    def begin():
        status.set("核对码 " + controller.begin() + "，请在被控端核对并允许")
    def claim():
        status.set(controller.claim(name.get()))
    def disconnect():
        try:
            controller.disconnect(name.get())
            status.set("已断开并撤销")
        except Exception:
            status.set("本地记录已清除，请在被控端停止以确认撤销")
    for label, action in (("获取证书指纹", inspect), ("确认现场指纹", confirm),
                          ("申请配对", begin), ("领取授权", claim), ("断开并撤销", disconnect)):
        ttk.Button(frame, text=label, command=guarded(action)).pack(fill="x", pady=2)
    root.mainloop()
    return 0
