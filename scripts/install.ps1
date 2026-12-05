#requires -Version 5
<#
.SYNOPSIS
  md-sync 角色安装器（server / client / dev）。

.DESCRIPTION
  按角色安装依赖（权限失败自动 --user 回退）、注册 Scripts 到用户 PATH、
  注入 archive 配置（server 生成 token / client 粘贴 token + 活体验证）。
  配置写入委托 scripts/_inject_archive_config.py（文本插入，保留注释，只增不改）。
  client 角色配置分家（spec 2026-12-05 §6.1）：机器级 ~/.config/md-repo/client.yaml
  （模板 client.yaml.example + 交互收集全键 + 注入），不生成 config.yaml。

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

# --- 5. config.yaml 存在性（server/dev 角色；client 不生成——配置已分家，§6.1.C.6）---
# dev 收尾提示（python -m server.main $ConfigPath）依赖 config.yaml 存在——勿删本段对 dev 的覆盖。
if ($Role -in @('server', 'dev')) {
    if (-not (Test-Path $ConfigPath)) {
        if (Test-Path 'config.example.yaml') {
            Copy-Item 'config.example.yaml' $ConfigPath
            Write-Host "已从 config.example.yaml 创建 $ConfigPath"
        }
        else { throw "$ConfigPath 不存在且无 config.example.yaml 模板" }
    }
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
    # --- C.10：机器级路径走 Python（单一真相源，与加载侧 Path.home() 一致；
    # 别硬编码 $HOME——Git Bash/MSYS 机器 HOME≠USERPROFILE，会写到 A 读自 B）---
    $machineDir = (& $Py -c "from client.config import _machine_config_dir; print(_machine_config_dir())" 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $machineDir) { throw "获取机器级配置目录失败（_machine_config_dir）" }
    $machineDir = ([string]$machineDir).Trim()
    $clientYaml = Join-Path $machineDir 'client.yaml'

    # --- C.9：client.yaml 创建走 Copy-Item（字节保留；禁 Set-Content/Out-File 默认编码）---
    if (-not (Test-Path $clientYaml)) {
        if (-not (Test-Path 'client.yaml.example')) { throw "$clientYaml 不存在且无 client.yaml.example 模板" }
        if (-not (Test-Path $machineDir)) { New-Item -ItemType Directory -Path $machineDir -Force | Out-Null }
        Copy-Item 'client.yaml.example' $clientYaml
        Write-Host "已从 client.yaml.example 创建 $clientYaml"
    }

    # --- C.7：交互收集全键（既有值为默认；device_name 默认 COMPUTERNAME、poll_interval 默认 300）---
    $readKeysCode = @'
import sys
try:
    import yaml
    d = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
    if not isinstance(d, dict):
        d = {}
except Exception:
    d = {}
for k in ("server_url", "vault_dir", "device_name", "poll_interval"):
    v = d.get(k)
    print("" if v is None else v)
'@
    $cur = @(& $Py -c $readKeysCode $clientYaml 2>$null)
    $defServerUrl = ''; $defVaultDir = ''; $defDevice = $env:COMPUTERNAME; $defPoll = '300'
    if ($cur.Count -ge 1 -and $cur[0]) { $defServerUrl = [string]$cur[0] }
    if ($cur.Count -ge 2 -and $cur[1]) { $defVaultDir = [string]$cur[1] }
    if ($cur.Count -ge 3 -and $cur[2]) { $defDevice = [string]$cur[2] }
    if ($cur.Count -ge 4 -and $cur[3]) { $defPoll = [string]$cur[3] }
    if (-not $defDevice) { $defDevice = $env:COMPUTERNAME }
    if (-not $defPoll) { $defPoll = '300' }

    $h = if ($defServerUrl) { " [当前: $defServerUrl]" } else { '' }
    $ServerUrl = Read-Host "server_url（服务器地址，如 http://192.168.1.100:9888）$h"
    if (-not $ServerUrl) { $ServerUrl = $defServerUrl }
    if (-not $ServerUrl) { throw "server_url 不能为空" }

    $h = if ($defVaultDir) { " [当前: $defVaultDir]" } else { '' }
    $VaultDir = Read-Host "vault_dir（本机 vault 绝对路径，如 D:/md-vault）$h"
    if (-not $VaultDir) { $VaultDir = $defVaultDir }
    if (-not $VaultDir) { throw "vault_dir 不能为空" }
    if (-not [System.IO.Path]::IsPathRooted($VaultDir)) {
        throw "vault_dir 必须为绝对路径（D13：机器级配置不接受相对路径）：$VaultDir"
    }
    $h = if ($defDevice) { " [默认: $defDevice]" } else { '' }
    $DeviceName = Read-Host "device_name（本机设备名）$h"
    if (-not $DeviceName) { $DeviceName = $defDevice }

    $h = if ($defPoll) { " [默认: $defPoll]" } else { '' }
    $PollRaw = Read-Host "poll_interval（秒）$h"
    if (-not $PollRaw) { $PollRaw = $defPoll }
    if ($PollRaw -notmatch '^\d+$') { throw "poll_interval 必须为整数：$PollRaw" }

    # --- C.9：写回四键走 Python 行替换 + tmp/os.replace 原子写（禁 Set-Content/Out-File）---
    $fillCode = @'
import os, sys
from pathlib import Path
p = Path(sys.argv[1])
lines = p.read_text(encoding="utf-8").splitlines()
vals = {"server_url": sys.argv[2], "vault_dir": sys.argv[3],
        "device_name": sys.argv[4], "poll_interval": sys.argv[5]}
# 防御净化：双引号会破坏 YAML 引号标量（拒绝而非静默改值）；
# 反斜杠是双引号 YAML 标量的转义符 → vault_dir 统一转正斜杠（Path 两种分隔符等价）
for k in ("server_url", "vault_dir", "device_name"):
    if chr(34) in vals[k]:
        sys.stderr.write("ERROR: %s 含双引号，无法写入 YAML 引号标量\n" % k)
        sys.exit(1)
vals["vault_dir"] = vals["vault_dir"].replace(chr(92), "/")
out = []
seen = set()
for ln in lines:
    hit = None
    for k in vals:
        if ln.startswith(k + ":"):
            hit = k
            break
    if hit is None:
        out.append(ln)
    else:
        seen.add(hit)
        v = vals[hit]
        if hit == "poll_interval":
            out.append("%s: %d" % (hit, int(v)))
        else:
            out.append('%s: "%s"' % (hit, v))
missing = [k for k in vals if k not in seen]
if missing:
    sys.stderr.write("ERROR: 配置缺键（请手动添加）: " + ", ".join(missing) + "\n")
    sys.exit(1)
tmp = p.with_name(p.name + ".tmp")
tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
os.replace(tmp, p)
'@
    & $Py -c $fillCode $clientYaml $ServerUrl $VaultDir $DeviceName $PollRaw
    if ($LASTEXITCODE -ne 0) { throw "client 配置键写入失败（见上方 ERROR）" }

    # --- C.8：硬校验（读 client.yaml；占位符未替换 → 响亮失败，别留给活体验证去撞）---
    $validateCode = @'
import sys
from pathlib import Path
import yaml
p = Path(sys.argv[1])
try:
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
except Exception as e:
    sys.stderr.write("ERROR: client.yaml 解析失败: %s\n" % e)
    sys.exit(1)
errs = []
for k in ("server_url", "vault_dir", "device_name"):
    v = data.get(k)
    if not str(v or "").strip():
        errs.append("%s 未填写（模板占位符残留）" % k)
vd = str(data.get("vault_dir") or "")
if vd and not Path(vd).is_absolute():
    errs.append("vault_dir 必须为绝对路径（D13：机器级配置不接受相对路径）")
try:
    int(data.get("poll_interval"))
except (TypeError, ValueError):
    errs.append("poll_interval 必须为整数")
if errs:
    sys.stderr.write("ERROR: client.yaml 硬校验失败: " + "; ".join(errs) + "\n")
    sys.exit(1)
print("OK: client.yaml 硬校验通过")
'@
    & $Py -c $validateCode $clientYaml
    if ($LASTEXITCODE -ne 0) { throw "client.yaml 硬校验失败（见上方 ERROR）" }

    if (-not $Token) { $Token = Read-Host "粘贴服务器的 archive token（服务器安装时打印的 TOKEN 值）" }
    if (-not $Token) { throw "client 角色需要 -Token 或交互输入" }
    if (-not $Repos) { $Repos = Read-Host "归档仓库路径（回车=当前目录 $((Get-Location).Path)）" }
    if (-not $Repos) { $Repos = (Get-Location).Path }

    # 注入（role=client 缺省指机器级 client.yaml；输出协议 INJECTED:/SKIP:/TOKEN:/ERROR: 不变）
    $out = & $Py scripts/_inject_archive_config.py --role client --token $Token --repos $Repos 2>&1
    $out | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "配置注入失败（见上方 ERROR）" }

    # --- C.11：活体验证拆两步 ---
    # ① md-archive --show（零网络零 cwd 依赖，验配置形态）；
    # ② 已注册仓库目录内裸 md-archive（验 token/连通——裸跑按 cwd 自动选仓，
    #    -Repos 非 cwd 会误报失败，故进目录再跑）。
    $mdArchive = $null
    foreach ($sd in $scriptsDirs) {
        $p = Join-Path $sd 'md-archive.exe'
        if (Test-Path $p) { $mdArchive = $p; break }
    }

    Write-Host "`n活体验证①: md-archive --show（零网络，验配置形态）..."
    $vout = if ($mdArchive) { & $mdArchive --show 2>&1 } else { & $Py -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main(['--show']))" 2>&1 }
    $vout | ForEach-Object { Write-Host $_ }
    $code = $LASTEXITCODE
    if ($code -ne 0) { throw "md-archive --show 失败（exit $code）——client.yaml 配置形态不正确" }
    Write-Host "✓ ① 配置形态 OK" -ForegroundColor Green

    Write-Host "`n活体验证②: 仓库目录内裸 md-archive（验 token/连通）..."
    if (-not (Test-Path $Repos)) {
        Write-Host "⚠ 仓库目录不存在，跳过②: $Repos（请在 client.yaml archive.repos 登记正确路径后跑 md-archive 验证）" -ForegroundColor Yellow
    }
    else {
        Push-Location $Repos
        try {
            $vout = if ($mdArchive) { & $mdArchive 2>&1 } else { & $Py -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main([]))" 2>&1 }
            $vout | ForEach-Object { Write-Host $_ }
            $code = $LASTEXITCODE
        }
        finally { Pop-Location }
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
    }

    Write-Host "`n=== 客户端安装完成 ==="
    Write-Host "完整客户端（sync + 可选归档自动壳）: python -m client.main（缺省走机器级 client.yaml）"
    Write-Host "手动归档: md-archive（裸跑看状态）/ md-archive --all --yes（执行）"
    Write-Host "归档自动壳开关: client.yaml 内 archive.enabled（true=客户端进程内按 interval_minutes 自动归档）"
}
elseif ($Role -eq 'dev') {
    Write-Host "`n=== 开发机安装完成（全量依赖）==="
    Write-Host "测试: pytest tests/ -v"
    Write-Host "服务器: python -m server.main $ConfigPath"
    Write-Host "客户端: python -m client.main（缺省走机器级 client.yaml；旧形态 cwd config.yaml 兼容）"
}
