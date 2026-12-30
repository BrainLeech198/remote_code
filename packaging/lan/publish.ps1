# Called only after the release build and verification succeed.
param([string]$Tag, [string]$Commit, [System.IO.FileInfo[]]$Files)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (!$Publish -or $Files.Count -ne 4 -or $Tag -notmatch '^v\d+\.\d+\.\d+$' -or (git rev-parse HEAD) -ne $Commit) {
    throw '请从 release.ps1 -Publish 运行'
}
$api = 'https://api.github.com/repos/BrainLeech198/remote_code'
$token = $env:GH_TOKEN
if (!$token) {
    $credential = "protocol=https`nhost=github.com`n`n" | git credential fill
    $token = ($credential | Where-Object { $_ -like 'password=*' }) -replace '^password=', ''
}
if (!$token) { throw '未获得 GitHub 发布凭据' }
$headers = @{Authorization="Bearer $token"}
$version = $Tag.Substring(1)
$docs = "https://github.com/BrainLeech198/remote_code/blob/$Tag"
$changes = ((Get-Content CHANGELOG.md -Raw -Encoding utf8) -split '(?m)^## ') |
    Where-Object { $_ -match "^$([regex]::Escape($Tag))\b" }
$summary = ($changes -split '\r?\n' | Where-Object { $_ -like '- *' }) -join "`n"
if (!$summary) { throw 'CHANGELOG 中缺少本版更新条目' }
$sign = (Get-AuthenticodeSignature ($Files | Where-Object Extension -eq '.exe').FullName).Status
$notes = @"
Windows x64 预发布版 · 提交 $Commit · 安装包签名状态 $sign

$summary

0.5.1 起，同一安装范围内运行新版安装包可沿用原目录。升级前请停止共享并退出桌面和 MCP。Shell 以当前用户权限运行，请仅对可信设备授权。请使用 Get-FileHash -Algorithm SHA256 核对附件。

[安装与升级]($docs/docs/QUICKSTART.md) · [验证范围和已知限制]($docs/docs/TEST-$version.md)

回退时先退出两端并备份配置，使用前一版本便携包重新配对。
"@
$null = Invoke-RestMethod $api -Headers $headers
git tag -a $Tag $Commit -m "Remote Code $Tag Windows preview"
git push --atomic origin main "refs/tags/$Tag"
if ((Invoke-RestMethod "$api/commits/main" -Headers $headers).sha -ne $Commit) { throw '远程提交已变化' }
$body = @{tag_name=$Tag;target_commitish=$Commit;name="Remote Code $Tag";body=$notes;draft=$true;prerelease=$true} | ConvertTo-Json
$draft = Invoke-RestMethod "$api/releases" -Headers $headers -Method Post -ContentType 'application/json; charset=utf-8' -Body $body
$url = "$api/releases/$($draft.id)"
Write-Host "草稿 $url"
foreach ($file in $Files) {
    $upload = $draft.upload_url.Split('{')[0] + '?name=' + $file.Name
    $null = Invoke-RestMethod $upload -Headers $headers -Method Post -InFile $file.FullName -ContentType 'application/octet-stream' -TimeoutSec 600
}
function Test-ReleaseAssets($Release) {
    if ($Release.tag_name -ne $Tag -or $Release.assets.Count -ne 4) { throw '附件数量或标签不符' }
    foreach ($file in $Files) {
        $asset = $Release.assets | Where-Object name -eq $file.Name
        $hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash
        if ($asset.state -ne 'uploaded' -or $asset.size -ne $file.Length -or $asset.digest -ne "sha256:$hash") {
            throw "附件校验失败 $($file.Name)"
        }
    }
}
Test-ReleaseAssets (Invoke-RestMethod $url -Headers $headers)
$null = Invoke-RestMethod $url -Headers $headers -Method Patch -ContentType application/json -Body '{"draft":false,"prerelease":true}'
$result = Invoke-RestMethod $url -Headers $headers
Test-ReleaseAssets $result
if ($result.draft -or !$result.prerelease) { throw '发布状态不符' }
$result.html_url
