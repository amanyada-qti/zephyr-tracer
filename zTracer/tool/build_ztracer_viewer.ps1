# SPDX-License-Identifier: BSD-3-Clause
#
# build_ztracer_viewer.ps1 — build a standalone ztracer_viewer.exe
# (PyInstaller) from ztracer_visualizer/.  Requires zephyr-tracer already
# cloned (ztracer_visualizer\ must be a sibling of tool\).  No babeltrace2
# needed — decode captures first with: python ztrace_decode.py ztrace\
#
# Usage:  .\build_ztracer_viewer.ps1
# Output: zephyr-tracer\executable\windows\ztracer_viewer.exe (replaced on each run)

$ErrorActionPreference = "Stop"

function Find-RealPython {
    # Prefers the "py" launcher (always a real CPython install), falls back
    # to "python" on PATH.  Rejects the Microsoft Store placeholder, which
    # exits 0 immediately without creating a usable environment.
    $candidates = @()
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) { $candidates += @{ Cmd = "py"; Args = @("-3") } }
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) { $candidates += @{ Cmd = "python"; Args = @() } }

    foreach ($c in $candidates) {
        $src = (Get-Command $c.Cmd -ErrorAction SilentlyContinue).Source
        if ($src -match "WindowsApps") { continue }
        $verOut = & $c.Cmd @($c.Args) --version 2>&1
        if ($LASTEXITCODE -eq 0) {
            return $c
        }
    }
    return $null
}

$ScriptDir   = Split-Path -Parent $MyInvocation.MyCommand.Path
$VisDir      = Join-Path $ScriptDir "..\ztracer_visualizer"
$EntryPoint  = Join-Path $VisDir "post_process\main.py"
$BuildVenv   = Join-Path $ScriptDir ".ztrace_build_venv_win"
$DistDir     = Join-Path $ScriptDir "..\..\executable\windows"
$BuildWork   = Join-Path $ScriptDir ".pyinstaller_build_win"
$SpecDir     = Join-Path $ScriptDir ".pyinstaller_spec_win"
$BinName     = "ztracer_viewer"

Write-Host "=== 1. Checking for ztracer_visualizer\ ==="
if (-not (Test-Path $EntryPoint)) {
    Write-Error "ztracer_visualizer\ not found at $VisDir. Clone zephyr-tracer first: git clone git@github.com:qualcomm-zephyr/zephyr-tracer.git"
    exit 1
}
Write-Host "Found: $VisDir"

Write-Host ""
Write-Host "=== 2. Build virtual environment (temporary, build-time only) ==="
$Py = Find-RealPython
if ($null -eq $Py) {
    Write-Error "No usable Python found. Install Python 3 from python.org (not the Microsoft Store), then re-run."
    exit 1
}
Write-Host "Using: $($Py.Cmd) $($Py.Args -join ' ')"

if (Test-Path $BuildVenv) { Remove-Item -Recurse -Force $BuildVenv }
& $Py.Cmd @($Py.Args) -m venv $BuildVenv
if ($LASTEXITCODE -ne 0) {
    Write-Error "python -m venv failed (exit $LASTEXITCODE)."
    exit 1
}

$VenvPip = Join-Path $BuildVenv "Scripts\pip.exe"
if (-not (Test-Path $VenvPip)) {
    Write-Error "Venv created but $VenvPip is missing. Your Python install may be broken; reinstall Python 3 from python.org."
    exit 1
}

& $VenvPip install --upgrade pip --quiet
& $VenvPip install -r (Join-Path $VisDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip install -r requirements.txt failed (exit $LASTEXITCODE)."
    exit 1
}
& $VenvPip install pyinstaller
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip install pyinstaller failed (exit $LASTEXITCODE)."
    exit 1
}

Write-Host ""
Write-Host "=== 3. Running PyInstaller ==="
if (Test-Path $BuildWork) { Remove-Item -Recurse -Force $BuildWork }
if (Test-Path $SpecDir)   { Remove-Item -Recurse -Force $SpecDir }
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$VenvPyInstaller = Join-Path $BuildVenv "Scripts\pyinstaller.exe"
if (-not (Test-Path $VenvPyInstaller)) {
    Write-Error "pyinstaller was not installed correctly at $VenvPyInstaller."
    exit 1
}

& $VenvPyInstaller `
    --onefile `
    --name $BinName `
    --distpath $DistDir `
    --workpath $BuildWork `
    --specpath $SpecDir `
    --paths $VisDir `
    --add-data "$VisDir\core;core" `
    --collect-submodules elftools `
    $EntryPoint
if ($LASTEXITCODE -ne 0) {
    Write-Error "PyInstaller failed (exit $LASTEXITCODE)."
    exit 1
}

Write-Host ""
Write-Host "=== 4. Cleaning up build artifacts ==="
if (Test-Path $BuildWork) { Remove-Item -Recurse -Force $BuildWork }
if (Test-Path $SpecDir)   { Remove-Item -Recurse -Force $SpecDir }
if (Test-Path $BuildVenv) { Remove-Item -Recurse -Force $BuildVenv }

$BinPath = Join-Path $DistDir "$BinName.exe"
if (-not (Test-Path $BinPath)) {
    Write-Error "Expected executable not found at $BinPath"
    exit 1
}

Write-Host ""
Write-Host "=== Build complete ==="
Write-Host "Executable   : $BinPath ($([math]::Round((Get-Item $BinPath).Length / 1MB, 1)) MB)"
Write-Host "Decode first : python ztrace_decode.py ztrace\        (produces ztrace\trace.txt)"
Write-Host "Run with     : $BinPath --file ztrace\trace.txt --elf zephyr.elf"