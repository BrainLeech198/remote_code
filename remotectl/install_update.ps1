$ErrorActionPreference = 'Stop'
$installer = $env:REMOTE_CODE_UPDATE_INSTALLER
$installDir = $env:REMOTE_CODE_UPDATE_DIR
$updateDir = Split-Path -LiteralPath $installer
$message = $null

try {
    $appIds = [int[]]($env:REMOTE_CODE_UPDATE_PIDS -split ',')
    $apps = Get-Process -Id $appIds -ErrorAction SilentlyContinue
    if ($apps) {
        $apps | Wait-Process -Timeout 30
    }

    if ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $env:REMOTE_CODE_UPDATE_SHA256) {
        throw '安装包校验失败。'
    }

    $arguments = "/SP- /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /RESTARTEXITCODE=3010 /NOCLOSEAPPLICATIONS /LOG /DIR=`"$installDir`""
    $setup = Start-Process -FilePath $installer -ArgumentList $arguments -WorkingDirectory (Split-Path -LiteralPath $updateDir) -WindowStyle Hidden -Verb RunAs -Wait -PassThru
    if ($setup.ExitCode -eq 3010) {
        $message = '更新已安装。请重新启动 Windows 完成更新。'
    } elseif ($setup.ExitCode -eq 0) {
        Start-Process -FilePath (Join-Path $installDir "RemoteCtl\RemoteCtl.exe") -WindowStyle Hidden
    } else {
        throw "安装程序退出代码 $($setup.ExitCode)。"
    }
} catch {
    $message = "自动更新未完成。请重新打开Remote Code，或从发布页下载安装。`n`n$($_.Exception.Message)"
} finally {
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem -LiteralPath $updateDir -Force -ErrorAction SilentlyContinue)) {
        Remove-Item -LiteralPath $updateDir -ErrorAction SilentlyContinue
    }
}

if ($message) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show($message, 'Remote Code', 'OK', 'Information')
}
