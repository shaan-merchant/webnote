# Starts the WEBNOTE server hidden, in the one way that has stayed up (Start-Process with
# its own logs; the console forms in run_server.cmd received Ctrl+C and died).
#
#   start_server.ps1          start the server if nothing is listening on port 8000, then exit
#   start_server.ps1 -Watch   same, then check every 60 s and start it again if it has stopped
#
# The shortcut "WEBNOTE server" in the Windows Startup folder runs it with -Watch at logon.
# Watcher messages go to watch.log in this folder.
param([switch]$Watch)

$py   = "$env:USERPROFILE\.webnote\venv\Scripts\python.exe"
$srv  = $PSScriptRoot
$port = 8000

function Write-WatchLog([string]$msg) {
    Add-Content -Path "$srv\watch.log" -Value ("{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $msg)
}

function Test-Listening {
    $null -ne (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Start-WebnoteServer {
    # Start-Process overwrites both logs, so keep the old contents first.
    foreach ($pair in @(@("server.log", "server.old.log"), @("server.out.log", "server.out.old.log"))) {
        $cur = Join-Path $srv $pair[0]
        if ((Test-Path $cur) -and (Get-Item $cur).Length -gt 0) {
            Get-Content $cur | Add-Content (Join-Path $srv $pair[1])
        }
    }
    $p = Start-Process -FilePath $py `
        -ArgumentList "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "$port" `
        -WorkingDirectory $srv `
        -RedirectStandardOutput "$srv\server.out.log" -RedirectStandardError "$srv\server.log" `
        -PassThru -WindowStyle Hidden
    Write-WatchLog "started server, pid $($p.Id)"
}

if (-not $Watch) {
    if (Test-Listening) { "Already running on port $port." } else { Start-WebnoteServer; "Started." }
    return
}

# Only one watcher at a time (e.g. if the shortcut is run again by hand).
$mutex = New-Object System.Threading.Mutex($false, "Local\WebnoteServerWatch")
if (-not $mutex.WaitOne(0)) { return }

Write-WatchLog "watcher started, pid $PID"
$downSince = $null
while ($true) {
    if (Test-Listening) {
        $downSince = $null
    } elseif ($null -eq $downSince) {
        # Give a server that is still starting (or just restarting) a chance first.
        $downSince = Get-Date
    } elseif (((Get-Date) - $downSince).TotalSeconds -ge 50) {
        $running = Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
            Where-Object { $_.CommandLine -match "uvicorn" }
        if ($running) {
            Write-WatchLog "port $port not listening for 50 s but uvicorn is running (pid $($running.ProcessId -join ',')); leaving it"
        } else {
            Write-WatchLog "server not running; starting it"
            Start-WebnoteServer
        }
        $downSince = $null
    }
    Start-Sleep -Seconds 30
}
