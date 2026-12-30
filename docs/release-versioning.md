# 版本与发布约定

跨项目规则见[统一发布与更新规范](统一发布与更新规范.md)。本仓库使用 PowerShell 7.3+ 执行 packaging/lan/release.ps1，本地构建不发布。授权后加 -Publish 会推送 main、注释标签并上传四个预发布附件，不会发布稳定版。

沿用 LAN Chat 的三段版本、同名标签、每版独立附件约定。当前没有启用自动发布。

1. 唯一版本来源为 `remotectl/__init__.py` 中的 `__version__`。兼容修复递增修订号，兼容功能递增次版本，不兼容变化递增主版本并说明迁移方式。任务轮次不充当版本号。
2. 正式发布前核对 main 提交、回归结果、双机验收、退出撤销、干净 Windows 启动、签名状态和回退说明。由项目所有者决定是否发布。
3. 从已批准提交创建 `vX.Y.Z` 标签。桌面附件约定为 `RemoteCtl-X.Y.Z-windows-x64.zip`，保留完整目录并附 SHA-256。Release 记录提交号、支持平台、权限范围、已知限制和验证方法。
4. 不覆盖旧标签或附件。修复后递增版本，保留旧版记录并标注不再推荐的版本。源码推送不触发发布。

## Windows 安装包升级规范

安装包使用 Inno Setup，输出名为 `Remote-Code-Setup-X.Y.Z.exe`，并在同一 Release 上传 `.sha256`。每个版本保留自己的 Release 附件；发布新版本时递增产品版本，不覆盖旧版附件。

为了让新安装包原位更新旧安装：

- 固定 `AppId=BrainLeech198.RemoteCode`。0.5.1 起使用 `PrivilegesRequired=admin` 和 x64 安装模式，默认目录为 `{autopf}\Remote Code`。当前安装脚本为 `Remote-Code-Setup.iss`，RC1 脚本仅作历史存档。
- 0.5.0 及以前按用户安装，与新版安装范围不同。迁移时由原账号备份配置并卸载旧版，再安装新版，重新接入 Codex。新版之间验证原位升级。安装程序需要管理员权限，应用本身不要求提升权限。
- 程序始终安装到 `{app}\RemoteCtl` 和 `{app}\RemoteCode-MCP`。安装时先删除这两个仅含程序文件的目录，再复制新 payload，避免旧版本遗留文件。用户数据、会话和配置不得写入这两个目录。
- `AppVersion` 与 `OutputBaseFilename` 从 `remotectl/__init__.py` 的 `__version__` 传入，不手改 `.iss` 版本。首次安装与升级共用同一安装程序。
- 发布前至少检查：从未安装状态安装；在旧版原目录上运行新版安装程序；确认桌面与开始菜单入口可启动、旧版本仅留一个卸载项、会话配置仍保留、卸载不会误删用户数据。

打包命令（在完成 PyInstaller 目录构建后执行）：

```powershell
$version = python -c "from remotectl import __version__; print(__version__)"
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DRemoteCodeVersion=$version" packaging/lan/Remote-Code-Setup.iss
$installer = "dist/RemoteCode-setup/Remote-Code-Setup-$version.exe"
"$((Get-FileHash $installer -Algorithm SHA256).Hash.ToLower())  $(Split-Path $installer -Leaf)" |
  Set-Content "$installer.sha256" -Encoding ascii
```

Inno Setup 依据固定 `AppId` 识别同一应用；`UsePreviousAppDir` 默认启用。安装顺序会先处理 `[InstallDelete]`，随后复制 `[Files]` 内容。参考 [AppId](https://jrsoftware.org/inno-setup/documentation/topic_setup_appid.htm)、[Same Application](https://jrsoftware.org/inno-setup/documentation/topic_sameappnotes.htm) 和 [Installation Order](https://jrsoftware.org/inno-setup/documentation/topic_installorder.htm)。
