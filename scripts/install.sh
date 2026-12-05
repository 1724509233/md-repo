#!/usr/bin/env bash
# md-sync 角色安装器（server / client / dev）— Unix / macOS
#
# 按角色安装依赖（权限失败自动 --user 回退）、注册 Scripts 到 PATH、
# 注入 archive 配置（server 生成 token / client 粘贴 token + 活体验证）。
# 配置写入委托 scripts/_inject_archive_config.py（文本插入，保留注释，只增不改）。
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

# --- 5. config.yaml 存在性 ---
if [[ ! -f "$CONFIG" ]]; then
  if [[ -f config.example.yaml ]]; then
    cp config.example.yaml "$CONFIG"; echo "已从 config.example.yaml 创建 $CONFIG"
  else
    echo "ERROR: $CONFIG 不存在且无模板" >&2; exit 1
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
  for key in server_url vault_dir device_name poll_interval; do
    grep -qsE "^[[:space:]]+$key[[:space:]]*:" "$CONFIG" || echo "警告: client 配置缺少 $key —— sync 可能无法工作" >&2
  done
  if [[ -z "$TOKEN" ]]; then read -rp "粘贴服务器的 archive token: " TOKEN; fi
  [[ -z "$TOKEN" ]] && { echo "ERROR: client 角色需要 -t 或交互输入" >&2; exit 1; }
  if [[ -z "$REPOS" ]]; then read -rp "归档仓库路径（回车=当前目录 $PWD）: " REPOS; fi
  repos="${REPOS:-$PWD}"
  inject --role client --token "$TOKEN" --repos "$repos"

  echo; echo "活体验证: md-archive -c $CONFIG（裸跑=只读，零写入）..."
  mdarchive=""
  for kind in posix_user posix_prefix; do
    d="$("$PY" -c "import sysconfig;print(sysconfig.get_path('scripts','$kind'))" 2>/dev/null || true)"
    if [[ -n "$d" && -x "$d/md-archive" ]]; then mdarchive="$d/md-archive"; break; fi
  done
  set +e
  if [[ -n "$mdarchive" ]]; then vout="$("$mdarchive" -c "$CONFIG" 2>&1)"; else
    vout="$("$PY" -c "import sys;from client.archive_cli import cli_main;sys.exit(cli_main(['-c','$CONFIG']))" 2>&1)"
  fi
  code=$?; set -e
  echo "$vout"
  if [[ $code -eq 0 || $code -eq 10 ]]; then
    echo "✓ 配对成功（token 有效、服务器可达；exit $code）"
  elif echo "$vout" | grep -qE '401|[Uu]nauthorized'; then
    echo "✗ token 不匹配（401）。核对服务器 server.archive.api_token 后用 -t 重跑。" >&2
  elif echo "$vout" | grep -qE '通信失败|TransportError|Connect|timed out' || [[ $code -eq 3 ]]; then
    echo "⚠ 服务器不可达或配置错误（token 未验证）。检查 server_url 与服务器状态后重跑。" >&2
  else
    echo "⚠ 验证退出码 $code，请检查上方输出。" >&2
  fi
  echo; echo "=== 客户端安装完成 ==="
  echo "完整客户端（sync + 可选归档自动壳）: python -m client.main $CONFIG"
  echo "手动归档: md-archive（裸跑看状态）/ md-archive --all --yes（执行）"
  echo "归档自动壳开关: $CONFIG 内 client.archive.enabled"

elif [[ "$ROLE" == dev ]]; then
  echo; echo "=== 开发机安装完成（全量依赖）==="
  echo "测试: pytest tests/ -v"
  echo "服务器: python -m server.main $CONFIG"
  echo "客户端: python -m client.main $CONFIG"
fi