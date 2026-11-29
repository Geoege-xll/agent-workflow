#!/usr/bin/env bash
set -euo pipefail

# 从入口所在的物理源码目录选择现有构建器，保留其参数解析、来源验证和退出状态。
PACK_DIR="$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec bash "${PACK_DIR}/scripts/python_runtime.sh" -B -X utf8 "${PACK_DIR}/packaging/build_candidates.py" "$@"
