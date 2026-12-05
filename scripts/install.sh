#!/usr/bin/env bash
# md-sync 角色安装器（server / client / dev）— Unix / macOS
#
# 按角色安装依赖（权限失败自动 --user 回退）、注册 Scripts 到 PATH、
# 注入 archive 配置（server 生成 token / client 粘贴 token + 活体验证）。
# 配置写入委托 scripts/_inject_archive_config.py（文本插入，保留注释，只增不改）。
# client 角色配置分家（spec 2026-12-05 §6.1）：机器级 ~/.config/md-repo/client.yaml
# （模板 client.yaml.example + 交互收集全键 + 注入），不生成 config.yaml。
#
# 用法:
#   ./scripts/install.sh -r server
#   ./scripts/install.sh -r client -t <服务器打印的token>
#   ./scripts/install.sh              # 交互式选角色
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ROLE="" TOKEN="" CONFIG="config.yaml" PYEXE="" REPOS=""
usage() { echo "用法: $0 [-r server|client|dev] [-t TOKEN] [-c CONFIG] [-p PYTHON] [-R REPOS]"; }
while getopts "r:t:c:p:R:h" opt; do
  case "$opt" in
    r) ROLE="$OPTARG" ;; t) TOKEN="$OPTARG" ;; c) CONFIG="$OPTARG" ;;
    p) PYEXE="$OPTARG" ;; R) REPOS="$OPTARG" ;; h) usage; exit 0 ;; *) usage; exit 2 ;;
  esac
done

# --- 1. Python 检测 ---
resolve_python() {
  if [[ -n "$PYEXE" ]]; then
    "$PYEXE" --version >/dev/null 2>&1 && { echo "$PYEXE"; return; }
    echo "ERROR: -p '$PYEXE' 不可用" >&2; exit 1
  fi
  for c in python3 python; do
    command -v "$c" >/dev/null 2>&1 && "$c" --version >/dev/null 2>&1 && { echo "$c"; return; }
  done
  echo "ERROR: 未找到可用 Python(>=3.10)，请用 -p 指定" >&2; exit 1
}
PY="$(resolve_python)"
echo "Python: $PY"

# --- 2. 角色 ---
if [[ -z "$ROLE" ]]; then
  echo "选择安装角色："
  echo "  1) server — 服务器（FastAPI + 归档 API）"
  echo "  2) client — 客户端（sync 轮询 + md-archive CLI）"
  echo "  3) dev    — 开发机（全量依赖 + 测试）"
  read -rp "角色 [1/2/3] " choice
  case "$choice" in
    1) ROLE=server ;; 2) ROLE=client ;; 3) ROLE=dev ;;
    *) echo "无效选择: $choice" >&2; exit 1 ;;
  esac
fi
echo "角色: $ROLE"

# --- 3. 安装依赖（--user 回退）---
case "$ROLE" in
  server) SPEC=".[server]" ;; dev) SPEC=".[all]" ;; client) SPEC="." ;;
esac
echo "安装依赖: pip install -e $SPEC"
if ! "$PY" -m pip install -e "$SPEC"; then
  echo "常规安装失败（多为权限），回退 --user 重试..."
  "$PY" -m pip install --user -e "$SPEC" || { echo "依赖安装失败" >&2; exit 1; }
fi

# --- 4. 注册 Scripts 到 PATH ---
user_scripts="$("$PY" -c "import sysconfig;print(sysconfig.get_path('scripts','posix_user'))" 2>/dev/null || true)"
add_to_path() {
  local dir="$1" rc
  [[ -z "$dir" || ! -d "$dir" ]] && return
  local rcs=()
  { [[ -n "${ZSH_VERSION:-}" ]] || [[ "$SHELL" == *zsh ]]; } && rcs+=("$HOME/.zshrc")
  [[ "$SHELL" == *bash ]] && rcs+=("$HOME/.bashrc")
  rcs+=("$HOME/.profile")
  for rc in "${rcs[@]}"; do
    [[ -f "$rc" ]] && grep -qsF "$dir" "$rc" && continue
    if [[ -f "$rc" || "$rc" == "$HOME/.profile" ]]; then
      echo "export PATH=\"$dir:\$PATH\"" >> "$rc"
      echo "已注册 Scripts 到 PATH（$rc，新终端生效）: $dir"
    fi
  done
  return 0
}
if [[ -n "$user_scripts" ]]; then add_to_path "$user_scripts"; fi

# --- 5. config.yaml 存在性（server/dev 角色；client 不生成——配置已分家，§6.1.C.6）---
# dev 收尾提示（python -m server.main $CONFIG）依赖 config.yaml 存在——勿删本段对 dev 的覆盖。
if [[ "$ROLE" == server || "$ROLE" == dev ]]; then
  if [[ ! -f "$CONFIG" ]]; then
    if [[ -f config.example.yaml ]]; then
      cp config.example.yaml "$CONFIG"; echo "已从 config.example.yaml 创建 $CONFIG"
    else
      echo "ERROR: $CONFIG 不存在且无模板" >&2; exit 1
    fi
  fi
fi

inject() { "$PY" scripts/_inject_archive_config.py --config "$CONFIG" "$@"; }

# --- 6. 角色特定 ---
if [[ "$ROLE" == server ]]; then
  inject --role server
  if "$PY" -c "import server.main"; then echo "冒烟: import server.main OK"; else echo "ERROR: server.main 导入失败——服务器依赖未装全？" >&2; exit 1; fi
  echo; echo "=== 服务器安装完成 ==="
  echo "启动: python -m server.main $CONFIG"
  echo "把上面 TOKEN 行的值复制到客户端机: ./scripts/install.sh -r client -t <TOKEN>"

elif [[ "$ROLE" == client ]]; then
  # C.10：机器级路径走 Python（单一真相源，与加载侧 Path.home() 一致；
  # 别硬编码 $HOME——Git Bash/MSYS 机器 HOME≠USERPROFILE，会写到 A 读自 B）。
  # tr -d '\r'：Windows Python 对管道输出 CRLF——命令替换只剥尾部 \n，
  # 残留 \r 会污染路径（Git Bash + Windows Python 实测踩点）。
  MACHINE_DIR="$("$PY" -c "from client.config import _machine_config_dir; print(_machine_config_dir())" 2>/dev/null | tr -d '\r')" \
    || { echo "ERROR: 获取机器级配置目录失败（_machine_config_dir）" >&2; exit 1; }
  [[ -n "$MACHINE_DIR" ]] || { echo "ERROR: 获取机器级配置目录失败" >&2; exit 1; }
  CLIENT_YAML="$MACHINE_DIR/client.yaml"

  # C.9：client.yaml 创建走 cp（字节保留；禁默认编码写入砸中文注释）
  if [[ ! -f "$CLIENT_YAML" ]]; then
    [[ -f client.yaml.example ]] || { echo "ERROR: $CLIENT_YAML 不存在且无 client.yaml.example 模板" >&2; exit 1; }
    mkdir -p "$MACHINE_DIR"
    cp client.yaml.example "$CLIENT_YAML"
    echo "已从 client.yaml.example 创建 $CLIENT_YAML"
  fi

  # C.7：交互收集全键（既有值为默认；device_name 默认 hostname、poll_interval 默认 300）
  read_keys_code='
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
'
  CUR="$("$PY" -c "$read_keys_code" "$CLIENT_YAML" 2>/dev/null | tr -d '\r' || true)"
  cur_server=""; cur_vault=""; cur_device=""; cur_poll=""
  i=0
  while IFS= read -r line; do
    case $i in
      0) cur_server="$line" ;;
      1) cur_vault="$line" ;;
      2) cur_device="$line" ;;
      3) cur_poll="$line" ;;
    esac
    i=$((i+1))
  done <<< "$CUR"
  [[ -n "$cur_device" ]] || cur_device="$(hostname)"
  [[ -n "$cur_poll" ]] || cur_poll="300"

  read -rp "server_url（服务器地址，如 http://192.168.1.100:9888）${cur_server:+ [当前: $cur_server]}: " SERVER_URL
  SERVER_URL="${SERVER_URL:-$cur_server}"
  [[ -n "$SERVER_URL" ]] || { echo "ERROR: server_url 不能为空" >&2; exit 1; }

  read -rp "vault_dir（本机 vault 绝对路径，如 /home/me/vault）${cur_vault:+ [当前: $cur_vault]}: " VAULT_DIR
  VAULT_DIR="${VAULT_DIR:-$cur_vault}"
  [[ -n "$VAULT_DIR" ]] || { echo "ERROR: vault_dir 不能为空" >&2; exit 1; }
  [[ "$VAULT_DIR" == /* || "$VAULT_DIR" == [A-Za-z]:* || "$VAULT_DIR" == //* ]] \
    || { echo "ERROR: vault_dir 必须为绝对路径（D13：机器级配置不接受相对路径）：$VAULT_DIR" >&2; exit 1; }

  read -rp "device_name（本机设备名）${cur_device:+ [默认: $cur_device]}: " DEVICE_NAME
  DEVICE_NAME="${DEVICE_NAME:-$cur_device}"

  read -rp "poll_interval（秒）${cur_poll:+ [默认: $cur_poll]}: " POLL_RAW
  POLL_RAW="${POLL_RAW:-$cur_poll}"
  [[ "$POLL_RAW" =~ ^[0-9]+$ ]] || { echo "ERROR: poll_interval 必须为整数：$POLL_RAW" >&2; exit 1; }

  # C.9：写回四键走 Python 行替换 + tmp/os.replace 原子写
  fill_code='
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
            out.append("%s: \"%s\"" % (hit, v))
missing = [k for k in vals if k not in seen]
if missing:
    sys.stderr.write("ERROR: 配置缺键（请手动添加）: " + ", ".join(missing) + "\n")
    sys.exit(1)
tmp = p.with_name(p.name + ".tmp")
tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
os.replace(tmp, p)
'
  "$PY" -c "$fill_code" "$CLIENT_YAML" "$SERVER_URL" "$VAULT_DIR" "$DEVICE_NAME" "$POLL_RAW" \
    || { echo "ERROR: client 配置键写入失败（见上方 ERROR）" >&2; exit 1; }

  # C.8：硬校验（读 client.yaml；占位符未替换 → 响亮失败，别留给活体验证去撞）
  validate_code='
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
'
  "$PY" -c "$validate_code" "$CLIENT_YAML" \
    || { echo "ERROR: client.yaml 硬校验失败（见上方 ERROR）" >&2; exit 1; }

  if [[ -z "$TOKEN" ]]; then read -rp "粘贴服务器的 archive token: " TOKEN; fi
  [[ -z "$TOKEN" ]] && { echo "ERROR: client 角色需要 -t 或交互输入" >&2; exit 1; }
  if [[ -z "$REPOS" ]]; then read -rp "归档仓库路径（回车=当前目录 $PWD）: " REPOS; fi
  repos="${REPOS:-$PWD}"

  # 注入（role=client 缺省指机器级 client.yaml；输出协议 INJECTED:/SKIP:/TOKEN:/ERROR: 不变）
  "$PY" scripts/_inject_archive_config.py --role client --token "$TOKEN" --repos "$repos" \
    || { echo "ERROR: 配置注入失败（见上方 ERROR）" >&2; exit 1; }

  # C.11：活体验证拆两步
  # ① md-archive --show（零网络零 cwd 依赖，验配置形态）；
  # ② 已注册仓库目录内裸 md-archive（验 token/连通——裸跑按 cwd 自动选仓，
  #    -Repos 非 cwd 会误报失败，故进目录再跑）。
  mdarchive=""
  for kind in posix_user posix_prefix; do
    d="$("$PY" -c "import sysconfig;print(sysconfig.get_path('scripts','$kind'))" 2>/dev/null || true)"
    if [[ -n "$d" && -x "$d/md-archive" ]]; then mdarchive="$d/md-archive"; break; fi
  done

  echo; echo "活体验证①: md-archive --show（零网络，验配置形态）..."
  set +e
  if [[ -n "$mdarchive" ]]; then vout="$("$mdarchive" --show 2>&1)"; else
    vout="$("$PY" -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main(['--show']))" 2>&1)"
  fi
  code=$?; set -e
  echo "$vout"
  [[ $code -eq 0 ]] || { echo "ERROR: md-archive --show 失败（exit $code）——client.yaml 配置形态不正确" >&2; exit 1; }
  echo "✓ ① 配置形态 OK"

  echo; echo "活体验证②: 仓库目录内裸 md-archive（验 token/连通）..."
  if [[ ! -d "$repos" ]]; then
    echo "⚠ 仓库目录不存在，跳过②: $repos（请在 client.yaml archive.repos 登记正确路径后跑 md-archive 验证）" >&2
  else
    (
      cd "$repos" || exit 1
      set +e
      if [[ -n "$mdarchive" ]]; then vout2="$("$mdarchive" 2>&1)"; else
        vout2="$("$PY" -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main([]))" 2>&1)"
      fi
      code2=$?; set -e
      echo "$vout2"
      if [[ $code2 -eq 0 || $code2 -eq 10 ]]; then
        echo "✓ 配对成功（token 有效、服务器可达；exit $code2）"
      elif echo "$vout2" | grep -qE '401|[Uu]nauthorized'; then
        echo "✗ token 不匹配（401）。核对服务器 server.archive.api_token 后用 -t 重跑。" >&2
      elif echo "$vout2" | grep -qE '通信失败|TransportError|Connect|timed out' || [[ $code2 -eq 3 ]]; then
        echo "⚠ 服务器不可达或配置错误（token 未验证）。检查 server_url 与服务器状态后重跑。" >&2
      else
        echo "⚠ 验证退出码 $code2，请检查上方输出。" >&2
      fi
    )
  fi
  echo; echo "=== 客户端安装完成 ==="
  echo "完整客户端（sync + 可选归档自动壳）: python -m client.main（缺省走机器级 client.yaml）"
  echo "手动归档: md-archive（裸跑看状态）/ md-archive --all --yes（执行）"
  echo "归档自动壳开关: client.yaml 内 archive.enabled"

elif [[ "$ROLE" == dev ]]; then
  echo; echo "=== 开发机安装完成（全量依赖）==="
  echo "测试: pytest tests/ -v"
  echo "服务器: python -m server.main $CONFIG"
  echo "客户端: python -m client.main（缺省走机器级 client.yaml；旧形态 cwd config.yaml 兼容）"
fi
