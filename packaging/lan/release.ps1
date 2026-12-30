#Requires -Version 7.3
[CmdletBinding()]
param(
    [switch]$Publish,
    [string]$Compiler = $env:ISCC,
    [string]$Python = '.venv\Scripts\python.exe'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Push-Location "$PSScriptRoot\..\.."
$previousTemp = $env:TEMP
$previousTmp = $env:TMP
$previousLargeTest = $env:REMOTECTL_LARGE_TEST
try {
    $version = & $Python -B -c "import sys,struct; from remotectl import __version__; assert sys.platform=='win32' and struct.calcsize('P')==8; print(__version__)"
    if ($version -notmatch '^\d+\.\d+\.\d+$') { throw '产品版本应为 X.Y.Z' }
    $tag = "v$version"
    $sha = git rev-parse HEAD
    if (!$Compiler) {
        $Compiler = @((Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
            "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
            Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } |
            Select-Object -First 1
    }
    if (!$Compiler) { throw '请用 -Compiler 指定 Inno Setup 6 的 ISCC.exe' }
    if ($Publish) {
        if ((git branch --show-current) -ne 'main' -or (git status --porcelain)) { throw '请先提交改动并切换到干净的 main' }
        if ((git remote get-url origin) -notmatch '^(https://github\.com/|git@github\.com:)BrainLeech198/remote_code(\.git)?$') { throw 'origin 与发布仓库不符' }
        git fetch origin --tags
        git merge-base --is-ancestor origin/main HEAD
        $latest = git tag -l 'v*' | Where-Object { $_ -match '^v\d+\.\d+\.\d+$' } |
            ForEach-Object { [version]$_.Substring(1) } | Sort-Object -Descending | Select-Object -First 1
        if ($latest -and [version]$version -le $latest) { throw "版本必须高于 $latest，不覆盖已有版本" }
        if (!(Test-Path "docs/TEST-$version.md") -or !(Select-String -Path CHANGELOG.md -Pattern "^## v$([regex]::Escape($version))\b")) {
            throw '请补充本版 CHANGELOG 和测试报告'
        }
    }
    $run = "$tag-$([guid]::NewGuid().ToString('N').Substring(0,8))"
    $out = (New-Item -ItemType Directory -Path "dist/$run").FullName
    $payload = Join-Path $out 'RemoteCode'
    Write-Host "构建 $sha → $out"
    # Keep large loopback fixtures on the build volume.
    $scratch = (New-Item -ItemType Directory -Path "build/$run/tmp" -Force).FullName
    $env:TEMP = $env:TMP = $scratch
    $env:REMOTECTL_LARGE_TEST = '1'
    & $Python -B -m unittest discover -s tests -v
    & $Python -B tests/qt_loopback.py
    & $Python -B tests/qt_host.py
    foreach ($spec in 'RemoteCtl-Desktop','RemoteCode-MCP') {
        & $Python -m PyInstaller --workpath "build/$run" --distpath $payload "packaging/lan/$spec.spec"
    }
    Copy-Item docs/QUICKSTART.md $payload
    & $Compiler /Q "/O$out" "/DRemoteCodeVersion=$version" "/DRemoteCodePayload=$payload" packaging/lan/Remote-Code-Setup.iss
    & $Python -B packaging/lan/verify_release.py $out $version
    $setup = "Remote-Code-Setup-$version.exe"
    $zip = "RemoteCtl-$version-windows-x64.zip"
    $files = foreach ($name in $setup,$zip) {
        $file = Get-Item -LiteralPath (Join-Path $out $name)
        $hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$hash  $name" | Set-Content "$($file.FullName).sha256" -Encoding ascii
        $file
        Get-Item -LiteralPath "$($file.FullName).sha256"
    }
    Write-Host "验证完成 $out"
    if (!$Publish) { return }
    if ((git rev-parse HEAD) -ne $sha -or (git branch --show-current) -ne 'main' -or (git status --porcelain)) { throw '构建期间源码已变化' }
    & "$PSScriptRoot/publish.ps1" -Tag $tag -Commit $sha -Files $files
} finally {
    $env:REMOTECTL_LARGE_TEST = $previousLargeTest
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
    Pop-Location
}
