"""Makes the real shortcuts, starts the scoreboard from the one at the top of the folder and waits for it. For GitHub's computers: it puts one on the desktop."""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import network  # noqa: E402
import shortcuts  # noqa: E402

if os.path.exists(shortcuts.MADE):
    os.remove(shortcuts.MADE)
assert shortcuts.make() and not shortcuts.make(), 'It should make them once'
if shortcuts.WINDOWS:
    places = subprocess.check_output(['powershell', '-NoProfile', '-Command', "'Desktop', 'Programs' | % { Join-Path ([Environment]::GetFolderPath($_)) 'Scoreboard.lnk' }"], text=True).split('\n')
    look = "$l = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); $l.TargetPath; $l.IconLocation"
    for place in [shortcuts.top(), *(p.strip() for p in places if p.strip())]:
        said = subprocess.check_output(['powershell', '-NoProfile', '-Command', look], text=True, env={**os.environ, 'LINK': place})
        assert os.path.exists(place) and shortcuts.START in said and 'scoreboard.ico' in said, (place, said)
        print('ok:', place)
else:
    for place in (shortcuts.top(), os.path.expanduser('~/Desktop/Scoreboard.app')):
        assert os.path.exists(place + '/Contents/Resources/scoreboard.icns'), place
        print('ok:', place)
assert not network.in_use(network.PORT), 'A scoreboard was already open'
if shortcuts.WINDOWS:
    os.startfile(shortcuts.top())
else:
    if os.environ.get('GITHUB_ACTIONS'):                # Terminal starts afresh, and would find another Python there, without the scoreboard's parts
        for name in ('.zprofile', '.bash_profile'):
            with open(os.path.join(os.path.expanduser('~'), name), 'a', encoding='utf-8') as f:
                f.write(f'\nexport PATH="{os.path.dirname(sys.executable)}:$PATH"\n')
    subprocess.check_call(['open', shortcuts.top()])
until = time.time() + 90
while not network.is_scoreboard(network.PORT):
    if time.time() > until:
        if shortcuts.MAC:
            subprocess.call("ps ax -o pid,command | grep -i 'terminal\\|launcher\\|scoreboard' | grep -v grep; zsh -lc 'which -a python3'; tail -40 scoreboard.log", shell=True, cwd=shortcuts.HERE)
            subprocess.call(['osascript', '-e', 'tell application "Terminal" to get contents of every window'], timeout=20)
        raise SystemExit('The shortcut did not start the scoreboard')
    time.sleep(1)
print('ok: the shortcut starts the scoreboard')
