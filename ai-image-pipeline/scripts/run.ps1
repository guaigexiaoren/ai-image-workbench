# 启动流水线（扫描 + 出图 + 审核台）。关闭窗口即停止。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$envFile = Join-Path $HOME ".config\ai-image-pipeline\env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        if ($_ -match '^\s*([^#=]+)=(.*)$') {
            Set-Item -Path "Env:$($matches[1].Trim())" -Value $matches[2].Trim()
        }
    }
}

if ($env:PYTHON) {
    & $env:PYTHON -m app serve @args
} else {
    py -3.11 -m app serve @args
}
