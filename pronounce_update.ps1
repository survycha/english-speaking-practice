[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [switch]$Help,
    [string]$DownloadDirectory
)

if ($Help) {
    Write-Host '检查更新.cmd 检查 GitHub 最新发布版，可选择下载 ZIP 或安装已验证的新版本。'
    Write-Host '  -CheckOnly  仅查询版本。'
    Write-Host '  -DownloadDirectory <目录>  指定 ZIP 下载目录。'
    exit 0
}

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$currentVersion = [version]'0.2.3'
$repository = 'survycha/english-speaking-practice'
$releasePage = "https://github.com/$repository/releases/latest"
$packageName = 'english-speaking-practice-windows.zip'

function Get-Sha256 ($path) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    $stream = $null
    try {
        $stream = [IO.File]::OpenRead($path)
        return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '')
    } finally {
        if ($stream) { $stream.Dispose() }
        $algorithm.Dispose()
    }
}

function Get-DownloadsDirectory {
    $downloadsId = '{374DE290-123F-4565-9164-39C4925E467B}'
    $shellFolders = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
    $folder = Get-ItemPropertyValue -LiteralPath $shellFolders -Name $downloadsId -ErrorAction SilentlyContinue
    if ($folder) {
        return [Environment]::ExpandEnvironmentVariables($folder)
    }
    return (Join-Path ([Environment]::GetFolderPath('UserProfile')) 'Downloads')
}

# This list matches the shipped program. New package layouts can still be downloaded.
$requiredProgramFiles = @(
    '开始练习.cmd', '配置AI.cmd', '检查更新.cmd', 'pronounce_update.ps1',
    'pronounce_ai.py', 'pronounce_app.py', 'pronounce_console.py', 'pronounce_history.py',
    'pronounce_lock.py', 'pronounce_records.py', 'pronounce_recycle.py', 'pronounce_scoring.py',
    'pronounce_session.py', 'pronounce_setup.py', 'pronounce_ui.html', 'pronounce_recorder.js'
)
$optionalProgramFiles = @('AGENTS.md', 'LICENSE', 'NOTICE.md', 'README.md', '英语口语练习工具说明.md', 'avatars/NOTICE.md')
foreach ($provider in @('deepseek', 'gpt', 'claude', 'gemini', 'grok', 'kimi', 'glm', 'qwen')) {
    $optionalProgramFiles += "avatars/$provider.jpg", "avatars/$provider.png"
}

function Assert-InstallPath ($path, [bool]$isDirectory) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                    $item.PSIsContainer -ne $isDirectory)) {
        throw "无法安全替换路径 $path。请改用下载 ZIP。"
    }
}

function Enter-PracticeFileLock ($path) {
    Assert-InstallPath $path $false
    $lock = [IO.File]::Open($path, 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
    try {
        $lock.Lock(0, 1)
    } catch {
        $lock.Dispose()
        throw '练习工具正在启动、运行、配置或更新。请关闭相应窗口后重试。'
    }
    try {
        [IO.File]::SetAttributes($path, [IO.File]::GetAttributes($path) -bor [IO.FileAttributes]::Hidden)
    } catch [IO.IOException] {
        # Explorer attributes do not affect coordination.
    } catch [UnauthorizedAccessException] {}
    return $lock
}

function Stage-Update ($zipPath, $stage, [version]$version) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($zipPath)
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $files = [Collections.Generic.List[string]]::new()
    try {
        foreach ($entry in $zip.Entries) {
            $relative = $entry.FullName
            if (!$seen.Add($relative) -or (($entry.ExternalAttributes -shr 16) -band 0xF000) -eq 0xA000) {
                throw "ZIP 含重复路径或符号链接，已取消安装。"
            }
            if ($relative -cin @('avatars/', 'tests/', '.gitignore') -or
                $relative -cmatch '^tests/test_[A-Za-z0-9_]+\.py$') {
                continue
            }
            if ($relative -cnotin $requiredProgramFiles -and $relative -cnotin $optionalProgramFiles) {
                throw "ZIP 含不受支持的路径，已取消安装。请改用手动更新。"
            }
            $stagedFile = Join-Path $stage $relative
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($stagedFile)) | Out-Null
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $stagedFile)
            $files.Add($relative)
        }
    } finally {
        $zip.Dispose()
    }
    foreach ($requiredFile in $requiredProgramFiles) {
        if (!$files.Contains($requiredFile)) {
            throw "ZIP 缺少程序文件 $requiredFile。请改用手动更新。"
        }
    }
    $newUpdater = [IO.File]::ReadAllText((Join-Path $stage 'pronounce_update.ps1'))
    if ($newUpdater -notmatch '(?m)^\$currentVersion = \[version\]''([0-9]+\.[0-9]+\.[0-9]+)''\s*$' -or
        [version]$Matches[1] -ne $version) {
        throw 'ZIP 中的更新程序版本与 GitHub 发布号不符。'
    }
    return $files
}

function Install-Update ($zipPath, [version]$version) {
    $root = [IO.Path]::GetFullPath($PSScriptRoot)
    for ($ancestor = [IO.DirectoryInfo]::new($root); $ancestor; $ancestor = $ancestor.Parent) {
        Assert-InstallPath $ancestor.FullName $true
    }
    $stage = [IO.Path]::GetFullPath((Join-Path $root ('.pronounce-update-stage-' + [guid]::NewGuid())))
    if (![IO.Path]::GetDirectoryName($stage).Equals($root, [StringComparison]::OrdinalIgnoreCase)) {
        throw '无法在应用目录内准备更新。'
    }
    [IO.Directory]::CreateDirectory($stage) | Out-Null
    $setupLock = $null
    $runLock = $null
    try {
        $files = @(Stage-Update $zipPath $stage $version)
        $setupLock = Enter-PracticeFileLock (Join-Path $root '.pronounce-setup.lock')
        $runLock = Enter-PracticeFileLock (Join-Path $root '.pronounce-run.lock')
        # Another updater may have finished while this one was downloading.
        $installedUpdateScript = [IO.File]::ReadAllText((Join-Path $root 'pronounce_update.ps1'))
        if ($installedUpdateScript -notmatch '(?m)^\$currentVersion = \[version\]''([0-9]+\.[0-9]+\.[0-9]+)''\s*$' -or
            [version]$Matches[1] -ge $version) {
            throw '本地版本已变化，请重新检查更新。'
        }

        Assert-InstallPath (Join-Path $root 'avatars') $true
        foreach ($relative in $files) {
            Assert-InstallPath (Join-Path $root $relative) $false
        }
        $backupName = '更新备份-v{0}-{1}-{2}' -f $currentVersion, (Get-Date -Format 'yyyyMMdd-HHmmss'), ([guid]::NewGuid().ToString('N').Substring(0, 8))
        $backup = Join-Path $root $backupName
        [IO.Directory]::CreateDirectory($backup) | Out-Null
        $installed = [Collections.Generic.List[string]]::new()
        $createdDirs = [Collections.Generic.List[string]]::new()
        try {
            foreach ($relative in $files) {
                $target = Join-Path $root $relative
                $original = Join-Path $backup $relative
                $stagedFile = Join-Path $stage $relative
                $targetParent = [IO.Path]::GetDirectoryName($target)
                if (![IO.Directory]::Exists($targetParent)) {
                    [IO.Directory]::CreateDirectory($targetParent) | Out-Null
                    $createdDirs.Add($targetParent)
                }
                if ([IO.File]::Exists($target)) {
                    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($original)) | Out-Null
                    [IO.File]::Move($target, $original)
                }
                [IO.File]::Move($stagedFile, $target)
                $installed.Add($target)
            }
        } catch {
            $failure = $_.Exception.Message
            $rollbackComplete = $true
            for ($index = $files.Count - 1; $index -ge 0; $index--) {
                $relative = $files[$index]
                $target = Join-Path $root $relative
                $original = Join-Path $backup $relative
                try {
                    if ([IO.File]::Exists($original)) {
                        if ($installed.Contains($target)) { [IO.File]::Delete($target) }
                        # Keep the backup even if a different file cannot be restored.
                        [IO.File]::Copy($original, $target)
                    } elseif ($installed.Contains($target)) {
                        [IO.File]::Delete($target)
                    }
                } catch {
                    $rollbackComplete = $false
                }
            }
            foreach ($createdDir in $createdDirs) {
                try { [IO.Directory]::Delete($createdDir) } catch { $rollbackComplete = $false }
            }
            if ($rollbackComplete) {
                throw "更新失败，已恢复原程序。备份：$backup。$failure"
            }
            throw "更新失败，部分文件无法自动恢复。请使用此备份：$backup。$failure"
        }
        Write-Host "已更新到 v$version。原程序备份在 $backup"
    } finally {
        if ($runLock) { $runLock.Dispose() }
        if ($setupLock) { $setupLock.Dispose() }
        if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
    }
}

try {
    $headers = @{ Accept = 'application/vnd.github+json' }
    $release = Invoke-RestMethod -UseBasicParsing -TimeoutSec 20 -Headers $headers -Uri "https://api.github.com/repos/$repository/releases/latest"
    if ($release.tag_name -notmatch '^v?([0-9]+\.[0-9]+\.[0-9]+)$') {
        throw 'GitHub 发布的版本号格式不受支持。'
    }

    $latestVersion = [version]$Matches[1]
    Write-Host "本地版本 v$currentVersion"
    Write-Host "GitHub 最新版 v$latestVersion"
    if ($latestVersion -gt $currentVersion) {
        Write-Host '有新版本可下载。'
    } elseif ($latestVersion -eq $currentVersion) {
        Write-Host '当前已是最新发布版本。'
    } else {
        Write-Host '本地版本比 GitHub 发布版更新。'
    }
    Write-Host $releasePage

    if ($CheckOnly) {
        exit 0
    }

    $assetUrl = "https://github.com/$repository/releases/download/$($release.tag_name)/$packageName"
    $asset = $release.assets | Where-Object {
        $_.name -ceq $packageName -and $_.browser_download_url -ceq $assetUrl
    } | Select-Object -First 1
    if (!$asset -or $asset.size -le 0) {
        throw '此版本没有可下载的 Windows ZIP。'
    }
    if (!$DownloadDirectory) {
        $DownloadDirectory = Get-DownloadsDirectory
    }
    $DownloadDirectory = [IO.Path]::GetFullPath($DownloadDirectory)
    Write-Host ""
    $expectedHash = $null
    if ($asset.digest -match '^sha256:([a-fA-F0-9]{64})$') {
        $expectedHash = $Matches[1]
    }
    $install = $false
    if ($latestVersion -gt $currentVersion -and $expectedHash) {
        Write-Host '1. 下载 ZIP'
        Write-Host '2. 更新当前目录中的程序'
        $choice = ([string](Read-Host '请选择 [1/2，回车取消]')).Trim()
        $install = $choice -eq '2'
        if ($install) {
            Write-Host "更新位置 $PSScriptRoot"
            Write-Host '请先关闭练习网页及后台。仅替换程序文件，原程序会备份。'
            if (([string](Read-Host '确认安装更新？[y/N]')).Trim() -ine 'y') {
                Write-Host '已取消更新。'
                exit 0
            }
        } elseif ($choice -ne '1') {
            Write-Host '已取消下载。'
            exit 0
        }
    } else {
        if ($latestVersion -gt $currentVersion) {
            Write-Host '此版本没有可验证的 SHA-256，只提供下载。'
        }
        Write-Host "保存位置 $DownloadDirectory"
        if (([string](Read-Host '下载 GitHub 最新版 ZIP？[y/N]')).Trim() -ine 'y') {
            Write-Host '已取消下载。'
            exit 0
        }
    }

    if ($install) {
        $DownloadDirectory = [IO.Path]::GetTempPath()
    }
    [IO.Directory]::CreateDirectory($DownloadDirectory) | Out-Null
    $temporaryPath = Join-Path $DownloadDirectory ('.english-speaking-practice-' + [guid]::NewGuid() + '.partial')
    try {
        Write-Host '正在下载 Windows ZIP…'
        Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -Uri $assetUrl -OutFile $temporaryPath
        if ((Get-Item -LiteralPath $temporaryPath).Length -ne $asset.size) {
            throw '下载的文件大小与 GitHub 发布信息不符。'
        }
        if ($expectedHash -and (Get-Sha256 $temporaryPath) -ine $expectedHash) {
            throw '下载文件的 SHA-256 校验失败。'
        }
        if ($install) {
            Install-Update $temporaryPath $latestVersion
            exit 0
        }

        $fileStem = "english-speaking-practice-v$latestVersion-windows"
        $targetPath = Join-Path $DownloadDirectory "$fileStem.zip"
        $copy = 2
        while ($true) {
            try {
                [IO.File]::Move($temporaryPath, $targetPath)
                break
            } catch [IO.IOException] {
                if (![IO.File]::Exists($targetPath) -and ![IO.Directory]::Exists($targetPath)) {
                    throw
                }
                $targetPath = Join-Path $DownloadDirectory "$fileStem ($copy).zip"
                $copy++
            }
        }

        Write-Host "已下载到 $targetPath"
    } finally {
        if ([IO.File]::Exists($temporaryPath)) {
            [IO.File]::Delete($temporaryPath)
        }
    }
} catch {
    Write-Host "检查更新未完成。$($_.Exception.Message)"
    Write-Host $releasePage
    exit 1
}