<#
.SYNOPSIS
  一键发布 ModelBrowser（后端 exe + 前端 web + Python 转换脚本）到 publish\。

.DESCRIPTION
  完整发布流程：
    1. 用 dotnet publish 把后端发布成单文件 win-x64 到临时目录（不直接写 publish\，避免半成品）
    2. 若正在运行 publish\ModelBrowser.exe，先关闭它（否则 exe 被占用无法覆盖）
    3. 把 exe、web\、scripts\ 同步进 publish\（web\ 与 scripts\ 做镜像，清理过期文件）
    4. 校验关键文件并（默认）重新启动刚才被关闭的实例，沿用原命令行参数

  publish\data\（模型库、设置、日志等用户数据）永远不会被修改或删除。

.PARAMETER FrontendOnly
  不编译 exe，只把 web\ 与 scripts\ 同步到 publish\（改前端页面或 Python 脚本时使用，几秒完成）。

.PARAMETER NoRestart
  更新后不自动重新启动 ModelBrowser。

.PARAMETER Configuration
  后端发布配置，默认 Release。

.EXAMPLE
  .\publish.cmd                 # 双击或运行：完整发布前后端并重启
  .\publish.cmd -FrontendOnly   # 只更新前端与脚本
  .\publish.ps1 -NoRestart      # 完整发布但不自动启动
#>
[CmdletBinding()]
param(
    [switch]$FrontendOnly,
    [switch]$NoRestart,
    [string]$Configuration = 'Release'
)

$ErrorActionPreference = 'Stop'

$root        = $PSScriptRoot
$proj        = Join-Path $root 'src\ModelBrowser\ModelBrowser.csproj'
$webSrc      = Join-Path $root 'web'
$scriptsSrc  = Join-Path $root 'scripts'
$publishDir  = Join-Path $root 'publish'
$exePath     = Join-Path $publishDir 'ModelBrowser.exe'
$dataDir     = Join-Path $publishDir 'data'

$stage       = $null
$exitCode    = 0
$script:t0   = Get-Date

function Write-Step([string]$text) {
    Write-Host ''
    Write-Host $text -ForegroundColor Cyan
}

function Write-Ok([string]$text) {
    Write-Host ('  OK  ' + $text) -ForegroundColor Green
}

function Write-Info([string]$text) {
    Write-Host ('      ' + $text) -ForegroundColor DarkGray
}

function Format-Bytes([long]$n) {
    if ($n -ge 1MB) { return ('{0:N1} MB' -f ($n / 1MB)) }
    if ($n -ge 1KB) { return ('{0:N0} KB' -f ($n / 1KB)) }
    return "$n B"
}

function Get-DirStat([string]$dir) {
    $files = @(Get-ChildItem -LiteralPath $dir -Recurse -File -ErrorAction SilentlyContinue)
    $sum = 0L
    foreach ($f in $files) { $sum += $f.Length }
    return [pscustomobject]@{ Count = $files.Count; Bytes = $sum }
}

function Get-PublishInstances {
    $target = [IO.Path]::GetFullPath($exePath)
    $result = @()
    $cim = $null
    try {
        $cim = Get-CimInstance Win32_Process -Filter "Name='ModelBrowser.exe'" -ErrorAction Stop
    } catch {
        $cim = $null
    }
    if ($null -ne $cim) {
        foreach ($p in @($cim)) {
            $ep = $p.ExecutablePath
            if (-not $ep) { continue }
            $same = $false
            try { $same = ([IO.Path]::GetFullPath($ep) -ieq $target) } catch { $same = $false }
            if ($same) {
                $result += [pscustomobject]@{ Id = [int]$p.ProcessId; CommandLine = [string]$p.CommandLine }
            }
        }
    } else {
        foreach ($gp in @(Get-Process -Name 'ModelBrowser' -ErrorAction SilentlyContinue)) {
            $same = $false
            try { if ($gp.Path) { $same = ([IO.Path]::GetFullPath($gp.Path) -ieq $target) } } catch { $same = $false }
            if ($same) {
                $result += [pscustomobject]@{ Id = [int]$gp.Id; CommandLine = '' }
            }
        }
    }
    return $result
}

function Get-ArgString([string]$commandLine, [string]$exeFull) {
    if ([string]::IsNullOrWhiteSpace($commandLine)) { return '' }
    $c = $commandLine.Trim()
    $idx = $c.IndexOf($exeFull, [StringComparison]::OrdinalIgnoreCase)
    if ($idx -ge 0) {
        $rest = $c.Substring($idx + $exeFull.Length)
        if ($rest.StartsWith('"')) { $rest = $rest.Substring(1) }
        return $rest.Trim()
    }
    if ($c.StartsWith('"')) {
        $end = $c.IndexOf('"', 1)
        if ($end -gt 0) { return $c.Substring($end + 1).Trim() }
    } else {
        $sp = $c.IndexOf(' ')
        if ($sp -gt 0) { return $c.Substring($sp + 1).Trim() }
    }
    return ''
}

function Stop-PublishInstances {
    param([object[]]$Instances)
    foreach ($it in @($Instances)) {
        $proc = Get-Process -Id $it.Id -ErrorAction SilentlyContinue
        if (-not $proc) { continue }
        $closed = $false
        try { $closed = $proc.CloseMainWindow() } catch { $closed = $false }
        if ($closed) {
            try {
                if ($proc.WaitForExit(6000)) { continue }
            } catch { }
        }
        try {
            if (-not $proc.HasExited) {
                Stop-Process -Id $proc.Id -Force -ErrorAction Stop
                $proc.WaitForExit(5000) | Out-Null
            }
        } catch { }
    }
}

function Copy-FileWithRetry {
    param([string]$Source, [string]$Dest, [int]$Tries = 10)
    for ($i = 1; $i -le $Tries; $i++) {
        try {
            Copy-Item -LiteralPath $Source -Destination $Dest -Force -ErrorAction Stop
            return
        } catch {
            if ($i -eq $Tries) { throw }
            Start-Sleep -Milliseconds 400
        }
    }
}

function Invoke-RobocopyMirror {
    param([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @())
    if (-not (Test-Path -LiteralPath $Source)) { return }
    $rcArgs = @($Source, $Dest, '/MIR', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/NC', '/NS', '/R:3', '/W:1')
    if ($ExcludeDirs.Count -gt 0) {
        $rcArgs += '/XD'
        foreach ($d in $ExcludeDirs) { $rcArgs += $d }
    }
    & robocopy @rcArgs | Out-Null
    $code = $LASTEXITCODE
    if ($code -ge 8) {
        throw "复制失败（robocopy 退出码 $code）：$Source -> $Dest（请确认没有程序正在占用发布目录）"
    }
}

try {
    Write-Host '=== ModelBrowser 一键发布 ===' -ForegroundColor White
    Write-Host "项目目录：$root"
    Write-Host "发布目录：$publishDir"

    if (-not (Test-Path -LiteralPath $webSrc))    { throw "找不到前端目录：$webSrc" }
    if (-not (Test-Path -LiteralPath $scriptsSrc)) { throw "找不到脚本目录：$scriptsSrc" }
    if (-not $FrontendOnly) {
        if (-not (Test-Path -LiteralPath $proj)) { throw "找不到后端工程：$proj" }
        if (-not (Get-Command dotnet -ErrorAction SilentlyContinue)) {
            throw '未找到 dotnet 命令，请先安装 .NET 8 SDK 并加入 PATH'
        }
    }
    if (-not (Test-Path -LiteralPath $publishDir)) {
        New-Item -ItemType Directory -Path $publishDir | Out-Null
    }

    if ($FrontendOnly) {
        Write-Step '[1/2] 同步前端 web\ 与 scripts\ 到 publish\ ...'
        Invoke-RobocopyMirror -Source $webSrc -Dest (Join-Path $publishDir 'web')
        Invoke-RobocopyMirror -Source $scriptsSrc -Dest (Join-Path $publishDir 'scripts') -ExcludeDirs @('__pycache__')
        $webStat = Get-DirStat (Join-Path $publishDir 'web')
        $scrStat = Get-DirStat (Join-Path $publishDir 'scripts')
        Write-Ok ("web\      {0} 个文件，{1}" -f $webStat.Count, (Format-Bytes $webStat.Bytes))
        Write-Ok ("scripts\  {0} 个文件，{1}" -f $scrStat.Count, (Format-Bytes $scrStat.Bytes))
    } else {
        # ---------- 1. 后端编译发布到临时目录 ----------
        Write-Step ("[1/4] 编译并发布后端（dotnet publish，{0} win-x64，单文件）..." -f $Configuration)
        $stageRoot = [IO.Path]::GetTempPath()
        $stage = Join-Path $stageRoot ('ModelBrowser_publish_' + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $stage | Out-Null

        $publishArgs = @(
            'publish', $proj,
            '-c', $Configuration,
            '-r', 'win-x64',
            '--self-contained', 'false',
            '-p:PublishSingleFile=true',
            '-p:IncludeNativeLibrariesForSelfExtract=true',
            '-p:DebugType=none',
            '-o', $stage,
            '-v', 'minimal',
            '--nologo'
        )
        & dotnet @publishArgs
        if ($LASTEXITCODE -ne 0) {
            throw "dotnet publish 失败（退出码 $LASTEXITCODE）"
        }
        $stageExe = Join-Path $stage 'ModelBrowser.exe'
        if (-not (Test-Path -LiteralPath $stageExe)) {
            throw "dotnet publish 未生成 ModelBrowser.exe：$stageExe"
        }
        Write-Ok ("后端已发布：ModelBrowser.exe {0}" -f (Format-Bytes (Get-Item -LiteralPath $stageExe).Length))

        # ---------- 2. 关闭占用 publish\exe 的实例 ----------
        Write-Step '[2/4] 检查正在运行的 publish\ModelBrowser.exe ...'
        $instances = @(Get-PublishInstances)
        $restartArgs = @()
        if ($instances.Count -gt 0) {
            foreach ($it in $instances) {
                if (-not [string]::IsNullOrWhiteSpace($it.CommandLine)) {
                    $restartArgs += (Get-ArgString $it.CommandLine ([IO.Path]::GetFullPath($exePath)))
                } else {
                    $restartArgs += ''
                }
            }
            $pids = @($instances | ForEach-Object { $_.Id }) -join ', '
            Write-Info ("发现 {0} 个运行中的实例（PID {1}），先关闭以便覆盖 exe ..." -f $instances.Count, $pids)
            Stop-PublishInstances -Instances $instances
            $left = @(Get-PublishInstances)
            if ($left.Count -gt 0) {
                throw ("无法关闭正在运行的 ModelBrowser（PID {0}），请手动退出后重试" -f (@($left | ForEach-Object { $_.Id }) -join ', '))
            }
            Write-Ok '已关闭运行中的实例'
        } else {
            Write-Ok '没有运行中的 publish\ModelBrowser.exe'
        }

        # ---------- 3. 同步到 publish\ ----------
        Write-Step '[3/4] 同步 exe、web\、scripts\ 到 publish\ ...'
        $topFiles = @(Get-ChildItem -LiteralPath $stage -File)
        foreach ($f in $topFiles) {
            $dst = Join-Path $publishDir $f.Name
            if ($f.Name -ieq 'ModelBrowser.exe') {
                Copy-FileWithRetry -Source $f.FullName -Dest $dst
            } else {
                Copy-Item -LiteralPath $f.FullName -Destination $dst -Force
            }
            Write-Ok ("{0}  {1}" -f $f.Name, (Format-Bytes $f.Length))
        }

        $stageDirs = @(Get-ChildItem -LiteralPath $stage -Directory)
        foreach ($d in $stageDirs) {
            if ($d.Name -ieq 'data') { continue }
            Invoke-RobocopyMirror -Source $d.FullName -Dest (Join-Path $publishDir $d.Name) -ExcludeDirs @('__pycache__')
            $st = Get-DirStat (Join-Path $publishDir $d.Name)
            Write-Ok ("{0}\  {1} 个文件，{2}" -f $d.Name, $st.Count, (Format-Bytes $st.Bytes))
        }
        if (Test-Path -LiteralPath $dataDir) {
            Write-Info 'publish\data\ 用户数据保持不动'
        }
    }

    # ---------- 校验 ----------
    if ($FrontendOnly) {
        Write-Step '[2/2] 校验输出 ...'
    } else {
        Write-Step '[4/4] 校验输出 ...'
    }
    $mustHave = @(
        'web\viewer.html',
        'web\index.html',
        'web\js\viewer.js',
        'web\js\app.js',
        'scripts\p2c_to_obj.py',
        'scripts\p2c_to_glb.py',
        'scripts\assetbundle_to_glb.py'
    )
    if (-not $FrontendOnly) { $mustHave = @('ModelBrowser.exe') + $mustHave }
    $missing = @()
    foreach ($rel in $mustHave) {
        $full = Join-Path $publishDir $rel
        if (-not (Test-Path -LiteralPath $full)) { $missing += $rel }
    }
    if ($missing.Count -gt 0) {
        throw ('发布目录缺少关键文件：' + ($missing -join ', '))
    }
    Write-Ok '关键文件齐全'

    # ---------- 重新启动被关闭的实例 ----------
    if (-not $FrontendOnly) {
        if ($restartArgs.Count -gt 0 -and -not $NoRestart) {
            foreach ($argStr in $restartArgs) {
                if ([string]::IsNullOrWhiteSpace($argStr)) {
                    Start-Process -FilePath $exePath -WorkingDirectory $publishDir | Out-Null
                } else {
                    Start-Process -FilePath $exePath -ArgumentList $argStr -WorkingDirectory $publishDir | Out-Null
                }
            }
            Write-Ok ("已重新启动 ModelBrowser（{0} 个实例）" -f $restartArgs.Count)
        } elseif ($restartArgs.Count -gt 0 -and $NoRestart) {
            Write-Info '已指定 -NoRestart，更新前关闭的 ModelBrowser 未自动启动'
        }
    }

    $elapsed = ((Get-Date) - $script:t0).TotalSeconds
    Write-Host ''
    Write-Host ("完成：publish\ 已更新为最新版本（用时 {0:N1}s）" -f $elapsed) -ForegroundColor Green
    Write-Host '双击 publish\ModelBrowser.exe 或直接使用即可。'
} catch {
    Write-Host ''
    Write-Host ('发布失败：' + $_.Exception.Message) -ForegroundColor Red
    $exitCode = 1
} finally {
    if ($stage -and (Test-Path -LiteralPath $stage)) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

exit $exitCode
