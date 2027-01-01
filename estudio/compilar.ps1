# Compila la aplicación y la deja junto a main.py. Los intermedios van a WORK_DIR, fuera de OneDrive.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$work = $root
$line = Get-Content "$root\.env" -ErrorAction SilentlyContinue | Where-Object { $_ -match '^WORK_DIR=(.+)$' } | Select-Object -First 1
if ($line) { $work = ($line -replace '^WORK_DIR=', '').Trim() }
$env:CARGO_TARGET_DIR = Join-Path $work 'cargo-target'
Push-Location $PSScriptRoot
try {
    cargo build --release --locked
    if ($LASTEXITCODE) { throw "cargo terminó con código $LASTEXITCODE" }
} finally { Pop-Location }
Copy-Item "$env:CARGO_TARGET_DIR\release\estudio.exe" "$root\Videos Educativos.exe" -Force
$size = [math]::Round((Get-Item "$root\Videos Educativos.exe").Length / 1MB, 1)
Write-Output "Listo: $root\Videos Educativos.exe ($size MB)"
