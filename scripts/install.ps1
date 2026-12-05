#requires -Version 5
<#
.SYNOPSIS
  md-sync 角色安装器（server / client / dev）。

.DESCRIPTION
  按角色安装依赖（权限失败自动 --user 回退）、注册 Scripts 到用户 PATH、
  注入 archive 配置（server 生成 token / client 粘贴 token + 活体验证）。
  配置写入委托 scripts/_inject_archive_config.py（文本插入，保留注释，只增不改）。

.EXAMPLE
  ./scripts/install.ps1 -Role server
  ./scripts/install.ps1 -Role client -Token <服务器打印的token>
  ./scripts/install.ps1            # 交互式选角色
#>
param(
    [ValidateSet('server', 'client', 'dev')]
    [string]$Role,
    [string]$Token,
    [string]$ConfigPath = 'config.yaml',
    [string]$PythonExe,
    [string]$Repos
)

# Continue：原生命令（pip 等）写 stderr 的良性警告不应终止脚本；关键失败用显式 throw + 退出码守卫
$ErrorActionPreference = 'Continue'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Resolve-Python {
    param([string]$Explicit)
    if ($Explicit) {
        $v = & $Explicit --version 2>$null
        if ($LASTEXITCODE -eq 0 -and $v) { return $Explicit }
        throw "-PythonExe '$Explicit' 不可用（--version 失败）"
    }
    foreach ($c in @('py', 'python', 'python3')) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($c -eq 'py') {
            $real = & py -3 -c "import sys;print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $real) { return $real }
        }
        else {
            $v = & $c --version 2>$null
            if ($LASTEXITCODE -eq 0 -and $v) { return $c }
        }
    }
    throw "未找到可用 Python(>=3.10)。请用 -PythonExe 指定（如 D:\anaconda3\python.exe）"
}

# --- 1. Python ---
$Py = Resolve-Python -Explicit $PythonExe
Write-Host "Python: $Py"

# --- 2. 角色 ---
if (-not $Role) {
    Write-Host @"

选择安装角色：
  1) server — 服务器（FastAPI + 归档 API）
  2) client — 客户端（sync 轮询 + md-archive CLI）
  3) dev    — 开发机（全量依赖 + 测试）
"@
    $choice = (Read-Host "角色 [1/2/3]").Trim()
    $Role = @{ '1' = 'server'; '2' = 'client'; '3' = 'dev' }[$choice]
    if (-not $Role) { throw "无效选择: $choice" }
}
Write-Host "角色: $Role"

# --- 3. 安装依赖（--user 回退）---
$spec = switch ($Role) { 'server' { '.[server]' } 'dev' { '.[all]' } 'client' { '.' } }
Write-Host "安装依赖: pip install -e $spec"
& $Py -m pip install -e $spec 2>&1 | ForEach-Object { Write-Host $_ }
if ($LASTEXITCODE -ne 0) {
    Write-Host "常规安装失败（多为权限），回退 --user 重试..."
    & $Py -m pip install --user -e $spec 2>&1 | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "依赖安装失败" }
}

# --- 4. 注册 Scripts 到用户 PATH ---
$scriptsDirs = @()
foreach ($kind in @('nt_user', 'nt')) {
    $d = & $Py -c "import sysconfig;print(sysconfig.get_path('scripts','$kind'))" 2>$null
    if ($d -and (Test-Path $d)) { $scriptsDirs += $d }
}
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
foreach ($sd in ($scriptsDirs | Select-Object -Unique)) {
    if ($userPath -notlike "*$sd*") {
        [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $sd), 'User')
        Write-Host "已注册 Scripts 到用户 PATH: $sd（新终端生效）"
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    }
}

# --- 5. config.yaml 存在性 ---
if (-not (Test-Path $ConfigPath)) {
    if (Test-Path 'config.example.yaml') {
        Copy-Item 'config.example.yaml' $ConfigPath
        Write-Host "已从 config.example.yaml 创建 $ConfigPath"
    }
    else { throw "$ConfigPath 不存在且无 config.example.yaml 模板" }
}

# --- 6. 角色特定 ---
if ($Role -eq 'server') {
    $out = & $Py scripts/_inject_archive_config.py --config $ConfigPath --role server 2>&1
    $out | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "配置注入失败（见上方 ERROR）" }
    & $Py -c "import server.main" 2>&1 | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -eq 0) { Write-Host "冒烟: import server.main OK" }
    else { throw "server.main 导入失败——服务器依赖未装全？" }
    Write-Host "`n=== 服务器安装完成 ==="
    Write-Host "启动: python -m server.main $ConfigPath"
    Write-Host "把上面 TOKEN 行的值复制到客户端机: ./scripts/install.ps1 -Role client -Token <TOKEN>"
}
elseif ($Role -eq 'client') {
    # sync essentials 检查（只告警不补全——值因机器而异）
    $cfgText = Get-Content $ConfigPath -Raw -Encoding UTF8
    foreach ($key in @('server_url', 'vault_dir', 'device_name', 'poll_interval')) {
        if ($cfgText -notmatch "(?m)^\s+$key\s*:") {
            Write-Host "警告: client 配置缺少 $key —— sync 可能无法工作，请检查 $ConfigPath" -ForegroundColor Yellow
        }
    }
    if (-not $Token) { $Token = Read-Host "粘贴服务器的 archive token（服务器安装时打印的 TOKEN 值）" }
    if (-not $Token) { throw "client 角色需要 -Token 或交互输入" }
    if (-not $Repos) { $Repos = Read-Host "归档仓库路径（回车=当前目录 $((Get-Location).Path)）" }
    if (-not $Repos) { $Repos = (Get-Location).Path }
    $repos = $Repos
    $out = & $Py scripts/_inject_archive_config.py --config $ConfigPath --role client --token $Token --repos $repos 2>&1
    $out | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "配置注入失败（见上方 ERROR）" }

    # 活体验证：裸跑 md-archive（调服务器 /plan，验证 token + 连通）
    Write-Host "`n活体验证: md-archive -c $ConfigPath（裸跑=只读，零写入）..."
    $mdArchive = $null
    foreach ($sd in $scriptsDirs) {
        $p = Join-Path $sd 'md-archive.exe'
        if (Test-Path $p) { $mdArchive = $p; break }
    }
    $vout = if ($mdArchive) { & $mdArchive -c $ConfigPath 2>&1 } else { & $Py -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main(['-c','$ConfigPath']))" 2>&1 }
    $vout | ForEach-Object { Write-Host $_ }
    $code = $LASTEXITCODE
    $joined = ($vout | Out-String)
    if ($code -eq 0 -or $code -eq 10) {
        Write-Host "✓ 配对成功（token 有效、服务器可达；exit $code）" -ForegroundColor Green
    }
    elseif ($joined -match '401|[Uu]nauthorized') {
        Write-Host "✗ token 不匹配（401）。核对服务器 config.yaml 的 server.archive.api_token 后用 -Token 重跑。" -ForegroundColor Red
    }
    elseif ($joined -match '通信失败|TransportError|Connect|timed out' -or $code -eq 3) {
        Write-Host "⚠ 服务器不可达或配置错误（token 未验证）。检查 server_url 与服务器状态后重跑。" -ForegroundColor Yellow
    }
    else {
        Write-Host "⚠ 验证退出码 $code，请检查上方输出。" -ForegroundColor Yellow
    }

    Write-Host "`n=== 客户端安装完成 ==="
    Write-Host "完整客户端（sync + 可选归档自动壳）: python -m client.main $ConfigPath"
    Write-Host "手动归档: md-archive（裸跑看状态）/ md-archive --all --yes（执行）"
    Write-Host "归档自动壳开关: $ConfigPath 内 client.archive.enabled（true=客户端进程内按 interval_minutes 自动归档）"
}
elseif ($Role -eq 'dev') {
    Write-Host "`n=== 开发机安装完成（全量依赖）==="
    Write-Host "测试: pytest tests/ -v"
    Write-Host "服务器: python -m server.main $ConfigPath"
    Write-Host "客户端: python -m client.main $ConfigPath"
}