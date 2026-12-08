#!/usr/bin/env bash
# Git Bash 包装：让当前 shell 立即拿到切换后的环境变量。
# 用法：
#   source ~/.gemini-profiles/bin/gemini.sh use 2
#   source ~/.gemini-profiles/bin/gemini.sh status
#   source ~/.gemini-profiles/bin/gemini.sh web 2 chrome
GEMINI_PROFILE_ROOT="$HOME/.gemini-profiles"

_gemini_ps() {
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$GEMINI_PROFILE_ROOT/bin/$1" "${@:2}"
}

gemini-use() {
  local id="$1"; shift
  _gemini_ps use-gemini.ps1 "$id" "$@" || return $?
  if [ -f "$GEMINI_PROFILE_ROOT/current.env" ]; then
    source "$GEMINI_PROFILE_ROOT/current.env"
    echo "[gemini] 当前 shell 环境变量已更新"
  fi
}

gemini-status() { _gemini_ps gemini-status.ps1 "$@"; }
gemini-web() { _gemini_ps gemini-web.ps1 "$@"; }
gemini-run() { _gemini_ps gemini-run.ps1 "$@"; }

if [ "${1:-}" = "use" ]; then
  gemini-use "${@:2}"
elif [ "${1:-}" = "status" ]; then
  gemini-status "${@:2}"
elif [ "${1:-}" = "web" ]; then
  gemini-web "${@:2}"
elif [ "${1:-}" = "run" ]; then
  gemini-run "${@:2}"
elif [ "${1:-}" = "env" ]; then
  [ -f "$GEMINI_PROFILE_ROOT/current.env" ] && cat "$GEMINI_PROFILE_ROOT/current.env"
else
  echo "用法: source gemini.sh {use <id>|status|web <id> [chrome|edge]|run <cmd> [args...]|env}"
fi
