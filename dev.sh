#!/usr/bin/env bash
# 从源码目录直接运行（不安装），用于开发调试。
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="${ROOT}/app${PYTHONPATH:+:${PYTHONPATH}}"
exec python3 -m shotx "$@"
