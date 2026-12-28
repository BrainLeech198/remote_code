"""Desktop onboarding for both roles and Codex stdio configuration."""

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .core.lan import record_path
from .codex_setup import mcp_command


def open_setup_help(parent):
    window = tk.Toplevel(parent)
    window.title("Remote Code · 使用说明与 Codex 接入")
    window.geometry("640x500")
    frame = ttk.Frame(window, padding=18)
    frame.pack(fill="both", expand=True)
    guide = (
        "1. B 端打开「局域网」，选择 WLAN，勾选发现并启动共享。\n"
        "2. A 在「连接设备」页请求连接，找不到时可用「手动地址」。\n"
        "3. 双方核对完整指纹和六位码，B 在「共享与授权」选中请求并选择权限。\n"
        "4. A 配对成功后点「接入 Codex」，允许 Codex 查询本次会话。\n"
        "5. 首次配置或升级后重新加载 MCP。下方为手动排障备用。\n"
        "6. 要运行项目命令，B 在「开发工具」点「登记项目任务」并核对命令。\n"
        "7. 完成后，B 点「停止共享」。"
    )
    ttk.Label(frame, text=guide, wraplength=590, justify="left").pack(anchor="w")
    ttk.Label(frame, text="A 端已保存的 LAN 会话名").pack(anchor="w", pady=(12, 0))
    profile = tk.StringVar()
    ttk.Entry(frame, textvariable=profile).pack(fill="x")
    output = ScrolledText(frame, height=7, wrap="word")
    output.pack(fill="both", expand=True, pady=8)

    def copy(value):
        output.delete("1.0", "end")
        output.insert("1.0", value)
        window.clipboard_clear()
        window.clipboard_append(value)
        status.set("已复制")

    def copy_command():
        name = profile.get().strip()
        try:
            if not record_path(name).is_file():
                raise ValueError()
        except ValueError:
            return messagebox.showerror("Codex 接入", "请输入本机已保存的 LAN 会话名。", parent=window)
        try:
            exe, args, cwd = mcp_command(name)
        except ValueError as exc:
            return messagebox.showerror("Codex 接入", str(exc), parent=window)
        if cwd:
            from .codex_setup import connect_codex
            return connect_codex(window, name)
        def quote(value):
            return "'" + value.replace("'", "''") + "'"
        copy("codex mcp add remote-code -- " + " ".join(quote(v) for v in [str(exe), *args]))

    actions = ttk.Frame(frame)
    actions.pack(fill="x")
    ttk.Button(actions, text="配置 Codex / 复制命令", command=copy_command).pack(side="left")
    ttk.Button(actions, text="复制 AI 提示词", command=lambda: copy(
        "请使用已配置的 Remote Code MCP。动态模式先用 remote_list_sessions，核对地址和指纹后按 session_id 调用 remote_health。禁止自行切换设备。"
        "执行项目任务前，调用 remote_project_task 取得 B 端已登记的任务名，再调用 "
        "remote_run_project_task。报告输出、退出码及是否截断。"
        "如果工具缺失，请提示我检查 Codex MCP 配置并重新打开会话。"
        "如果授权缺失，请告诉我 B 端要点击的按钮。"
    )).pack(side="left", padx=8)
    status = tk.StringVar()
    ttk.Label(actions, textvariable=status).pack(side="left")
