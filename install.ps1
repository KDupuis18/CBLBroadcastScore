# Installs the scoreboard on Windows, or updates it, and opens it. Teams, settings and saved games are left alone.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'            # the progress bar makes downloads many times slower
    $project = 'https://github.com/kdupuis18/cblbroadcastscore'
    $zip = "$project/archive/refs/heads/ready-for-air.zip"
    $folder = if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot 'launcher.py'))) { $PSScriptRoot } else { Join-Path $HOME 'Scoreboard' }

    function Test-Python {
        foreach ($name in 'python', 'py -3') {
            cmd /c "$name -c ""import sys; sys.exit(sys.version_info < (3, 11))"" >nul 2>&1"
            if ($LASTEXITCODE -eq 0) { return $true }
        }
        return $false
    }
    function Update-Path {
        # What was just installed is on the PC's path, but not yet on this window's
        $env:Path = ('Machine', 'User' | ForEach-Object { [Environment]::GetEnvironmentVariable('Path', $_) }) -join ';'
    }

    try {
        Update-Path
        $running = New-Object Net.Sockets.TcpClient
        try { $running.Connect('127.0.0.1', 5000) } catch { }
        $on = $running.Connected
        $running.Close()
        if ($on) { throw 'The scoreboard is running. Right-click the baseball icon by the clock, choose Stop the scoreboard, then try again.' }

        if (-not (Test-Python)) {
            Write-Host 'Installing Python...'
            if (Get-Command winget -ErrorAction SilentlyContinue) {
                winget install --exact --id Python.Python.3.14 --source winget --accept-package-agreements --accept-source-agreements
                Update-Path
            }
            if (-not (Test-Python)) { throw 'Python did not install. Get Python 3.14 from https://www.python.org/downloads/windows/ and try again.' }
        }

        # With Git the scoreboard can update itself. Without it, or when GitHub asks who this is, the zip does
        $git = { Get-Command git -ErrorAction SilentlyContinue }
        if (-not (& $git) -and (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host 'Installing Git...'
            winget install --exact --id Git.Git --source winget --accept-package-agreements --accept-source-agreements
            Update-Path
        }
        if ((& $git) -and -not (Test-Path (Join-Path $folder '*'))) {
            Write-Host 'Downloading the scoreboard...'
            git clone --quiet -b ready-for-air $project $folder
        }

        if (Test-Path (Join-Path $folder '.git')) {
            Write-Host 'Getting the latest version...'
            git -C $folder fetch origin
            if ($LASTEXITCODE -eq 0) { git -C $folder merge --ff-only origin/ready-for-air }
            if ($LASTEXITCODE -ne 0) { throw 'The latest version could not be downloaded.' }
        } else {
            Write-Host 'Downloading the scoreboard...'
            $temp = Join-Path ([IO.Path]::GetTempPath()) ('scoreboard-' + [guid]::NewGuid())
            New-Item -ItemType Directory $temp | Out-Null
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
                try { Invoke-WebRequest $zip -OutFile (Join-Path $temp 'app.zip') -UseBasicParsing }
                catch { throw "The download did not work: $($_.Exception.Message)" }
                Expand-Archive (Join-Path $temp 'app.zip') (Join-Path $temp 'app')
                $new = Get-ChildItem (Join-Path $temp 'app') -Directory | Select-Object -First 1
                New-Item -ItemType Directory $folder -Force | Out-Null
                Get-ChildItem $new.FullName -Force | Copy-Item -Destination $folder -Recurse -Force
            } finally { Remove-Item $temp -Recurse -Force -ErrorAction SilentlyContinue }
        }

        $start = Join-Path $folder 'Start Scoreboard (Windows).bat'
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Scoreboard.lnk'))
        $shortcut.TargetPath = $start
        $shortcut.WorkingDirectory = $folder
        $shortcut.IconLocation = (Join-Path $folder 'icons\scoreboard.ico') + ',0'
        $shortcut.Save()
        Write-Host "Installed in $folder. Next time, open Scoreboard on the desktop." -ForegroundColor Green
        Start-Process $start -WorkingDirectory $folder
    } catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
    }
}
