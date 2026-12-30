"""The baseball that starts the scoreboard: at the top of its own folder, on the desktop and in the Windows Start menu.
Made the first time it runs, and again if the folder moves. One deleted from the desktop stays deleted."""
import os
import plistlib
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MADE = os.path.join(HERE, 'shortcuts.txt')                  # where the folder was when they were made
TOP, NAME = '! Start Scoreboard', 'Scoreboard'              # the ! keeps it above the other files
WINDOWS, MAC = os.name == 'nt', sys.platform == 'darwin'
START = os.path.join(HERE, f"Start Scoreboard ({'Mac).command' if MAC else 'Windows).bat'}")

# The paths come in beside it, so no name of a folder can be read as part of it
LINKS = """$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$places = @($env:SB_TOP) + ('Desktop', 'Programs' | ForEach-Object { [Environment]::GetFolderPath($_) } | Where-Object { $_ } | ForEach-Object { Join-Path $_ ($env:SB_NAME + '.lnk') })
foreach ($place in $places) {
    try {
        $link = $shell.CreateShortcut($place)
        $link.TargetPath = $env:SB_START
        $link.WorkingDirectory = $env:SB_HERE
        $link.IconLocation = $env:SB_ICON + ',0'
        $link.Description = 'Starts the CBL Broadcast Score scoreboard'
        $link.Save()
    } catch { Write-Output "[Shortcuts] $place was not made: $($_.Exception.Message)" }
}"""


def top():
    return os.path.join(HERE, TOP + ('.app' if MAC else '.lnk'))


def mac_app(place):
    """A small app that opens the Start Scoreboard file, because an app can have a picture."""
    if os.path.lexists(place):
        with open(os.path.join(place, 'Contents', 'Info.plist'), 'rb') as f:
            if plistlib.load(f).get('CFBundleIdentifier') != 'ca.cbl.broadcastscore.start':
                return                                      # somebody else's app of that name
        shutil.rmtree(place)
    inside = os.path.join(place, 'Contents')
    os.makedirs(os.path.join(inside, 'MacOS'))
    os.makedirs(os.path.join(inside, 'Resources'))
    shutil.copyfile(os.path.join(HERE, 'icons', 'scoreboard.icns'), os.path.join(inside, 'Resources', 'scoreboard.icns'))
    with open(os.path.join(inside, 'Info.plist'), 'wb') as f:
        plistlib.dump({'CFBundleIdentifier': 'ca.cbl.broadcastscore.start', 'CFBundleName': NAME, 'CFBundleExecutable': 'start', 'CFBundleIconFile': 'scoreboard',
                       'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': '1.0', 'LSUIElement': True,
                       'LSArchitecturePriority': ['arm64', 'x86_64']}, f)           # or a newer Mac asks to install Rosetta
    script = os.path.join(inside, 'MacOS', 'start')
    quoted = START.replace("'", "'\\''")
    with open(script, 'w', encoding='utf-8', newline='\n') as f:
        f.write(f"#!/bin/bash\nexec /usr/bin/open '{quoted}'\n")
    os.chmod(script, 0o755)


def make():
    """Make them if this folder doesn't have its own yet. True when it did."""
    if not (WINDOWS or MAC):
        return False
    try:
        with open(MADE, encoding='utf-8') as f:
            if f.read() == HERE and os.path.exists(top()):
                return False
    except OSError:
        pass
    if WINDOWS:
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', LINKS], stdin=subprocess.DEVNULL, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
                       env={**os.environ, 'SB_TOP': top(), 'SB_NAME': NAME, 'SB_START': START, 'SB_HERE': HERE, 'SB_ICON': os.path.join(HERE, 'icons', 'scoreboard.ico')})
    else:
        for place in (top(), os.path.join(os.path.expanduser('~'), 'Desktop', NAME + '.app')):
            try:
                mac_app(place)
            except Exception as e:                          # the Mac may have been told not to let it use the desktop
                print(f'[Shortcuts] {place} was not made: {e}')
    if os.path.exists(top()):
        with open(MADE, 'w', encoding='utf-8') as f:
            f.write(HERE)
    return True
