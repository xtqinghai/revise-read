#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin ]]; then
    echo "此启动器用于 macOS，Windows 请使用 启动read.bat。"
    exit 1
fi

export PYTHONUTF8=1
export PATH="/Library/Frameworks/Python.framework/Versions/3.12/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
env_dir="$PWD/.venv-mac"
python="$env_dir/bin/python"
if [[ ! -x "$python" ]]; then
    if command -v python3.12 >/dev/null; then
        python3.12 -m venv "$env_dir"
    elif command -v uv >/dev/null; then
        uv venv --python 3.12 --seed "$env_dir"
    else
        echo "请先从 https://www.python.org/downloads/macos/ 安装 Python 3.12 的 macOS 版。"
        echo "安装后运行“应用程序 → Python 3.12 → Install Certificates.command”，再双击本文件。"
        exit 1
    fi
fi

stamp="$env_dir/.installed"
if [[ ! -f "$stamp" || pyproject.toml -nt "$stamp" || "$(cat "$stamp")" != "$PWD" ]]; then
    echo "正在准备读书笔记和本地 OCR，首次运行需要联网。"
    "$python" -m pip install --upgrade pip
    "$python" -m pip install -e '.[ocr]'
    "$python" -m pip check
    "$python" -c 'import AppKit, Quartz, rapidocr_onnxruntime, reading_notes.app'
    printf '%s\n' "$PWD" | tee "$stamp"
fi

case "${1:-}" in
    --check)
        "$python" -m pip install -e '.[ocr,dev]'
        QT_QPA_PLATFORM=offscreen "$python" -m pytest
        ;;
    --build)
        "$python" -m pip install 'pyinstaller>=6.11,<7'
        "$python" macos/build_app.py
        ;;
    "")
        exec "$python" -m reading_notes
        ;;
    *)
        echo "可选参数为 --check 或 --build"
        exit 2
        ;;
esac
