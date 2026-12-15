# Builds the firmware and flashes it to the board. Right-click this file > Run with PowerShell.
#
#   flash.ps1               pull the latest code, build, flash to COM14
#   flash.ps1 -Port COM5    a different port
#   flash.ps1 -NoPull       build what is on disk, without git pull
#
# Uses the arduino-cli inside the Arduino IDE, with the IDE's own boards and libraries.
param([string]$Port = "COM14", [switch]$NoPull)

$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$fqbn = "esp32:esp32:esp32s3:FlashSize=8M,PSRAM=opi,CDCOnBoot=cdc,USBMode=hwcdc,PartitionScheme=default_8MB"

function Done([string]$msg, [int]$code) {
    Write-Host ""
    Write-Host $msg -ForegroundColor $(if ($code) { "Red" } else { "Green" })
    Read-Host "Press Enter to close"
    exit $code
}

$cli = Get-Command arduino-cli -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $cli) { $cli = "$env:LOCALAPPDATA\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe" }
if (-not (Test-Path $cli)) { Done "arduino-cli not found. Install the Arduino IDE or arduino-cli." 1 }
$config = "$HOME\.arduinoIDE\arduino-cli.yaml"
$cfg = if (Test-Path $config) { @("--config-file", $config) } else { @() }

if (-not $NoPull) {
    Write-Host "Getting the latest code..." -ForegroundColor Cyan
    git -C $here pull
    if ($LASTEXITCODE) { Done "git pull failed (see above). Nothing was flashed." 1 }
}

$secrets = Join-Path $here "src\secrets.h"
if (-not (Test-Path $secrets)) { Done "firmware\src\secrets.h is missing: copy secrets.h.example and fill it in." 1 }
$m = Select-String -Path $secrets -Pattern '^\s*#define\s+SERVER_URL\s+"([^"]+)"'
if ($m) { Write-Host "Server: $($m.Matches[0].Groups[1].Value)" }

Write-Host "Building..." -ForegroundColor Cyan
& $cli compile @cfg --fqbn $fqbn $here
if ($LASTEXITCODE) { Done "Build failed (see above). Nothing was flashed." 1 }

Write-Host "Flashing to $Port..." -ForegroundColor Cyan
& $cli upload @cfg -p $Port --fqbn $fqbn $here
if ($LASTEXITCODE) { Done "Flashing failed. Is the board plugged in, and the Arduino IDE serial monitor closed?" 1 }

Done "Flashed. The board restarts on its own." 0
