#!/usr/bin/env bash
# 工作流共用 Python 入口：只选择已有运行时，不安装软件、不修改用户 PATH 或配置。
# 插件 helper 和源码验证均通过本入口执行已有的本机解释器。

# QA 和预检只读命令不能因 Python 导入而创建 __pycache__ 伴随文件。
export PYTHONDONTWRITEBYTECODE=1

# 插件与独立配置包分别携带 lib/、scripts/ 下的同名文件，二者必须逐字节一致。
# 在命令替换中查找，避免改变 source 调用方的 glob 选项、命令缓存或正则匹配状态。
_workflow_find_python() {
  local executable=${AGENT_WORKFLOW_PYTHON:-} dir prefix formula rest previous version best=0 selected=
  local -a candidates=() directories=() prefixes=("${HOMEBREW_PREFIX:-}") seen=()

  if [[ -n "$executable" ]]; then
    # 显式选择（含上游已导出的路径）只验证这一项。切换项目目录前固定相对路径。
    if [[ "$executable" != */* ]]; then
      # 裸命令名不接受函数、陈旧的命令缓存或从空 PATH 分段引入的当前目录；
      # 有意使用当前目录下的文件仍可显式指定 ./name。
      [[ $- != *h* ]] || builtin hash -r
      executable=$(builtin type -P -- "$executable" 2>/dev/null) || return 1
      [[ "$executable" == /* ]] || return 1
    fi
    [[ "$executable" == /* ]] || executable="$PWD/$executable"
    candidates=("$executable")
  else
    # 只信任 PATH 中明确列出的绝对目录。空段、相对目录和目录名中的通配符
    # 都不能把项目内的可执行文件带入自动探测。仅从 brew 所在位置推导前缀，不执行它。
    rest=${PATH:-}:
    while [[ -n "$rest" ]]; do
      dir=${rest%%:*}
      rest=${rest#*:}
      [[ "$dir" == /* ]] || continue
      dir=${dir%/}
      directories+=("$dir")
      if [[ "$dir" == */bin && -f "$dir/brew" && -x "$dir/brew" ]]; then
        prefixes+=("${dir%/bin}")
      fi
    done
    set +f
    builtin shopt -u failglob nocaseglob nocasematch
    builtin shopt -s nullglob
    for prefix in "${prefixes[@]}"; do
      [[ "$prefix" == /* ]] || continue
      prefix=${prefix%/}
      directories+=("$prefix/bin")
      for formula in "$prefix/opt/python" "$prefix"/opt/python@3.[0-9]*; do
        [[ ${formula##*/} =~ ^python(@3[.][0-9]+)?$ ]] || continue
        directories+=("$formula/bin" "$formula/libexec/bin")
      done
    done
    # 默认命令在同版本时优先。严格匹配版本名，避免执行 python3.X-config 等工具。
    local -a versioned=()
    for dir in "${directories[@]-}"; do
      [[ -d "$dir" ]] || continue
      candidates+=("$dir/python3")
      for executable in "$dir"/python3.[0-9]*; do
        [[ ${executable##*/} =~ ^python3[.][0-9]+$ ]] && versioned+=("$executable")
      done
    done
    candidates+=("${versioned[@]-}")
  fi

  for executable in "${candidates[@]-}"; do
    [[ -f "$executable" && -x "$executable" && "$executable" != *$'\n'* ]] || continue
    for previous in "${seen[@]-}"; do
      [[ "$executable" -ef "$previous" ]] && continue 2
    done
    seen+=("$executable")
    # 同一物理解释器只探测一次。禁用 site 和环境注入，保留原 stdin 给真正的命令。
    # sys.hexversion 按主、次、补丁、发布阶段排序；先限定十六进制格式再做算术比较。
    version=$(builtin command "$executable" -I -S -B -X utf8 -c 'import sys; print("%08x" % sys.hexversion)' \
      </dev/null 2>/dev/null) || continue
    [[ "$version" =~ ^[0-9a-f]{8}$ ]] || continue
    (( 16#$version >= 0x030b0000 && 16#$version > best )) || continue
    best=$((16#$version))
    selected=$executable
  done
  [[ -n "$selected" ]] && builtin printf '%s\n' "$selected"
}

workflow_select_python() {
  local workflow_executable
  if workflow_executable=$(_workflow_find_python); then
    export AGENT_WORKFLOW_PYTHON="$workflow_executable"
    return 0
  fi
  printf '%s\n' '[ERROR] Python >= 3.11 is required. Install a supported runtime or set AGENT_WORKFLOW_PYTHON to its executable path.' >&2
  return 2
}

# 被 source 时只声明函数；作为 CLI 使用时在任何项目操作前验证版本。
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  workflow_select_python || exit $?
  exec "${AGENT_WORKFLOW_PYTHON}" "$@"
fi
