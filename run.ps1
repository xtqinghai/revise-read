$ErrorActionPreference = "Stop"

$pythonPath = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "未找到虚拟环境。请先按 README.md 安装项目依赖。"
}

& $pythonPath -m reading_notes
