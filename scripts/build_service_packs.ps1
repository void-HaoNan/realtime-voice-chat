# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    构建语音服务包独立 zip，并把大小 / SHA256 / 下载地址回填到 packs/index.json。

.DESCRIPTION
    构建的是独立服务包 zip（核心 onedir 不打包 torch / faster-whisper / GPT-SoVITS）。
    发布后 archive.urls 指向 GitHub Releases 或镜像；每次下载 / 更新前仍由 UI 弹确认框，
    本脚本只负责打包与回填索引，不上传、不发布。

    $SourceDir 是准备好的服务包目录：
      - 根目录必须有 manifest.json（含 id / version / archive.name 等）；
      - runtime\python.exe 必须存在；
      - 入口脚本（server.py / api_v2.py，按 manifest install.args 解析）必须存在；
      - models\ 可缺省。
    zip 条目为根相对路径（不含外层目录名），压缩级别 Optimal。

.PARAMETER SourceDir
    服务包源目录（必填）。

.PARAMETER IndexPath
    要回填的索引文件，默认仓库根 packs\index.json。

.PARAMETER OutDir
    安装包输出目录，默认仓库根 dist-service-packs。

.PARAMETER BaseUrl
    下载地址前缀，例如 https://github.com/<org>/<repo>/releases/download/<tag>；
    提供时写入 @("$BaseUrl/<archive.name>")，省略时保留原 archive.urls（原值为空则报错）。

.PARAMETER PackId
    可选的期望服务包 id；提供时必须与 manifest.json 的 id 一致。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_service_packs.ps1 `
        -SourceDir D:\packs\asr-qwen3-1.0.0 `
        -IndexPath packs\index.json `
        -OutDir dist-service-packs `
        -BaseUrl https://github.com/<org>/<repo>/releases/download/v0.1.0
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$SourceDir,

    [string]$IndexPath = (Join-Path $PSScriptRoot '..\packs\index.json'),

    [string]$OutDir = (Join-Path $PSScriptRoot '..\dist-service-packs'),

    [string]$BaseUrl = '',

    [string]$PackId = ''
)

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) {
    [Console]::Error.WriteLine("错误：$Message")
    exit 1
}

function Resolve-FullPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) {
        Fail '路径不能为空'
    }
    try {
        if ([System.IO.Path]::IsPathRooted($Path)) {
            return [System.IO.Path]::GetFullPath($Path)
        }
        return [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $Path))
    } catch {
        Fail "路径无效：$Path（$($_.Exception.Message)）"
    }
}

function Read-JsonFile([string]$Path, [string]$Label) {
    try {
        $text = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    } catch {
        Fail "无法读取${Label}：$Path（$($_.Exception.Message)）"
    }
    try {
        return ($text | ConvertFrom-Json)
    } catch {
        Fail "${Label}不是有效的 JSON：$Path（$($_.Exception.Message)）"
    }
}

function Set-JsonProperty($Object, [string]$Name, $Value) {
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -ne $prop) {
        $prop.Value = $Value
    } else {
        $Object | Add-Member -NotePropertyName $Name -NotePropertyValue $Value
    }
}

try {
    # ---------------------------------------------------------------- 源目录与清单
    $sourceFull = Resolve-FullPath $SourceDir
    if (-not (Test-Path -LiteralPath $sourceFull -PathType Container)) {
        Fail "源目录不存在或不是目录：$sourceFull"
    }
    $sourceFull = $sourceFull.TrimEnd('\', '/')

    $manifestPath = Join-Path $sourceFull 'manifest.json'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        Fail "源目录缺少 manifest.json：$manifestPath"
    }
    $manifest = Read-JsonFile $manifestPath '服务包清单 manifest.json'

    $packIdValue = [string]$manifest.id
    $packIdValue = $packIdValue.Trim()
    if (-not $packIdValue) {
        Fail 'manifest.json 缺少 id'
    }
    if ($packIdValue -notmatch '^[a-z0-9][a-z0-9._-]{0,63}$') {
        Fail "manifest.json 的 id 无效：$packIdValue（只允许小写字母、数字、._-，且以字母或数字开头）"
    }

    $versionValue = ([string]$manifest.version).Trim()
    if (-not $versionValue) {
        Fail 'manifest.json 缺少 version'
    }
    if ($versionValue -notmatch '^\d+(\.\d+){0,2}$') {
        Fail "manifest.json 的 version 格式无效：$versionValue（应为 1.2.3）"
    }

    if ($PackId.Trim()) {
        if ($PackId.Trim() -ne $packIdValue) {
            Fail "-PackId 与 manifest.json 的 id 不一致：$($PackId.Trim()) ≠ $packIdValue"
        }
    }

    $archiveName = ''
    if ($null -ne $manifest.archive) {
        $archiveName = ([string]$manifest.archive.name).Trim()
    }
    if (-not $archiveName) {
        Fail 'manifest.json 缺少 archive.name'
    }
    if ($archiveName -eq '.' -or $archiveName -eq '..' -or
        $archiveName.Contains('/') -or $archiveName.Contains('\') -or
        $archiveName.Contains(':')) {
        Fail "manifest.json 的 archive.name 非法：$archiveName"
    }

    # ---------------------------------------------------------------- 目录内容检查
    $runtimePython = Join-Path $sourceFull 'runtime\python.exe'
    if (-not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
        Fail "源目录缺少独立 Python 运行时：$runtimePython"
    }

    $entryChecked = $false
    $installArgs = @()
    if ($null -ne $manifest.install -and $null -ne $manifest.install.args) {
        $installArgs = @($manifest.install.args)
    }
    foreach ($arg in $installArgs) {
        $argText = ([string]$arg).Trim()
        if ($argText -and -not $argText.StartsWith('-') -and
            -not $argText.StartsWith('{') -and $argText -match '\.py$') {
            $scriptPath = Join-Path $sourceFull ($argText -replace '/', '\')
            if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
                Fail "入口脚本不存在：$scriptPath（来自 manifest install.args）"
            }
            $entryChecked = $true
            break
        }
    }
    if (-not $entryChecked) {
        $fallbackFound = $false
        foreach ($candidate in @('server.py', 'api_v2.py')) {
            if (Test-Path -LiteralPath (Join-Path $sourceFull $candidate) -PathType Leaf) {
                $fallbackFound = $true
                break
            }
        }
        if (-not $fallbackFound) {
            Fail "源目录缺少入口脚本（server.py 或 api_v2.py）：$sourceFull"
        }
    }

    # ---------------------------------------------------------------- 索引校验
    $indexFull = Resolve-FullPath $IndexPath
    if (-not (Test-Path -LiteralPath $indexFull -PathType Leaf)) {
        Fail "索引文件不存在：$indexFull"
    }
    $index = Read-JsonFile $indexFull '服务包索引'
    if ($null -eq $index.schema -or [int]$index.schema -ne 1) {
        Fail "索引 schema 不是 1：$indexFull"
    }
    if ($null -eq $index.packs -or -not ($index.packs -is [System.Array])) {
        Fail "索引缺少 packs 数组：$indexFull"
    }

    $entry = $null
    foreach ($item in $index.packs) {
        if ($null -ne $item -and ([string]$item.id).Trim() -eq $packIdValue) {
            $entry = $item
            break
        }
    }
    if ($null -eq $entry) {
        Fail "索引中找不到 id 为 $packIdValue 的条目：$indexFull"
    }

    if ($null -eq $entry.archive) {
        $newArchive = [pscustomobject]@{}
        Set-JsonProperty $entry 'archive' $newArchive
        $archiveObj = $entry.archive
    } else {
        $archiveObj = $entry.archive
    }

    # ---------------------------------------------------------------- 下载地址
    $urls = @()
    if ($BaseUrl.Trim()) {
        $base = $BaseUrl.Trim().TrimEnd('/')
        if (-not ($base.StartsWith('http://') -or $base.StartsWith('https://'))) {
            Fail "-BaseUrl 只支持 http/https 链接：$BaseUrl"
        }
        $urls = @("$base/$archiveName")
    } else {
        if ($null -ne $archiveObj.urls) {
            $urls = @($archiveObj.urls | Where-Object {
                $null -ne $_ -and ([string]$_).Trim()
            } | ForEach-Object { ([string]$_).Trim() })
        }
        if ($urls.Count -eq 0) {
            Fail "索引条目 $packIdValue 的 archive.urls 为空：首次发布必须提供 -BaseUrl（例如 https://github.com/<org>/<repo>/releases/download/<tag>）"
        }
    }

    # ---------------------------------------------------------------- 压缩打包
    $outFull = Resolve-FullPath $OutDir
    if (-not (Test-Path -LiteralPath $outFull -PathType Container)) {
        New-Item -ItemType Directory -Path $outFull -Force | Out-Null
    }
    $outPath = Join-Path $outFull $archiveName
    if (Test-Path -LiteralPath $outPath -PathType Leaf) {
        Remove-Item -LiteralPath $outPath -Force
    }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    $files = @(Get-ChildItem -LiteralPath $sourceFull -Recurse -File -Force)
    if ($files.Count -eq 0) {
        Fail "源目录为空：$sourceFull"
    }
    $prefix = $sourceFull + [System.IO.Path]::DirectorySeparatorChar

    $zipStream = $null
    $zipArchive = $null
    try {
        $zipStream = [System.IO.File]::Open($outPath, [System.IO.FileMode]::Create)
        $zipArchive = New-Object System.IO.Compression.ZipArchive(
            $zipStream, [System.IO.Compression.ZipArchiveMode]::Create)
        foreach ($file in $files) {
            $fullName = $file.FullName
            if (-not $fullName.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                Fail "无法计算包内相对路径：$fullName"
            }
            $entryName = $fullName.Substring($prefix.Length).Replace('\', '/')
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zipArchive, $fullName, $entryName,
                [System.IO.Compression.CompressionLevel]::Optimal) | Out-Null
        }
        $zipArchive.Dispose()
        $zipArchive = $null
        $zipStream.Dispose()
        $zipStream = $null
    } catch {
        if ($null -ne $zipArchive) { try { $zipArchive.Dispose() } catch { } }
        if ($null -ne $zipStream) { try { $zipStream.Dispose() } catch { } }
        if (Test-Path -LiteralPath $outPath) {
            try { Remove-Item -LiteralPath $outPath -Force } catch { }
        }
        Fail "压缩打包失败：$($_.Exception.Message)"
    }

    # ---------------------------------------------------------------- 大小与摘要
    $size = [int64](Get-Item -LiteralPath $outPath).Length
    if ($size -le 0) {
        Fail "生成的安装包为空：$outPath"
    }
    $sha256 = ''
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hashStream = [System.IO.File]::OpenRead($outPath)
        try {
            $hashBytes = $sha.ComputeHash($hashStream)
        } finally {
            $hashStream.Dispose()
        }
        $sha256 = ([System.BitConverter]::ToString($hashBytes) -replace '-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
    if ($sha256 -notmatch '^[0-9a-f]{64}$') {
        Fail "计算 SHA256 失败：$outPath"
    }

    # ---------------------------------------------------------------- 回填索引（UTF-8 无 BOM）
    Set-JsonProperty $archiveObj 'name' $archiveName
    Set-JsonProperty $archiveObj 'size' $size
    Set-JsonProperty $archiveObj 'sha256' $sha256
    Set-JsonProperty $archiveObj 'urls' ([string[]]$urls)
    Set-JsonProperty $archiveObj 'published' $true

    $json = ConvertTo-Json -InputObject $index -Depth 20
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    try {
        [System.IO.File]::WriteAllText($indexFull, $json + [Environment]::NewLine, $utf8NoBom)
    } catch {
        Fail "写入索引失败：$indexFull（$($_.Exception.Message)）"
    }

    # ---------------------------------------------------------------- 成功摘要
    $summary = [pscustomobject]@{
        id        = $packIdValue
        version   = $versionValue
        archive   = $archiveName
        outPath   = $outPath
        size      = $size
        sha256    = $sha256
        indexPath = $indexFull
    }
    Write-Output (ConvertTo-Json -InputObject $summary -Depth 5)
    exit 0
} catch {
    Fail "构建失败：$($_.Exception.Message)"
}
