"""A real update, one that is broken, and going back, on a copy in a temporary folder. GitHub runs this on Windows and a Mac before a release."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
work = tempfile.mkdtemp()
source, here = os.path.join(work, 'source'), os.path.join(work, 'here')


def git(where, *args):
    return subprocess.run(['git', '-C', where, '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], check=True, capture_output=True, text=True).stdout.strip()


def ask(path, post=None):
    request = urllib.request.Request('http://127.0.0.1:5000' + path, None if post is None else json.dumps(post).encode(), {'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=60) as answer:
        said = answer.read().decode()
    return json.loads(said) if said.startswith('{') else said


def release(version, broken=False):
    git(source, 'checkout', '-q', 'ready-for-air')
    with open(os.path.join(source, 'CHANGES.md'), 'w', encoding='utf-8') as f:
        f.write(f'## {version}\n- New\n')
    main = os.path.join(source, 'baseball_scoreboard.py')
    with open(main, encoding='utf-8') as f:
        program = f.read().removeprefix('raise SystemExit(1)\n')
    with open(main, 'w', encoding='utf-8') as f:
        f.write(('raise SystemExit(1)\n' if broken else '') + program)
    git(source, 'commit', '-qam', version)


def until(what, right, seconds=90):
    """Keep the launcher watching until right() is so, as the icon does."""
    end = time.time() + seconds
    while time.time() < end:
        board.look()
        try:
            if right():
                print('ok:', what)
                return
        except (OSError, http.client.HTTPException):        # closed, or closing halfway through its answer
            pass
        time.sleep(.5)
    with open(launcher.LOG, encoding='utf-8', errors='replace') as f:
        print(f.read()[-3000:])
    raise SystemExit(f'It did not happen: {what}')


git(ROOT, 'clone', '-q', ROOT, source)
git(source, 'checkout', '-q', '-B', 'ready-for-air')
release('90.0')
git(work, 'clone', '-q', '-b', 'ready-for-air', source, here)
sys.path.insert(0, here)
import launcher

board = launcher.Scoreboard()
version = lambda: ask('/api/update')['version']
try:
    board.start()
    until('it opens', lambda: version() == '90.0')
    release('90.1')
    assert ask('/api/update/check', {})['next'] == '90.1'
    assert ask('/api/update/install', {})['success']
    until('it updates and opens again', lambda: version() == '90.1')
    assert ask('/api/update')['back'] == '90.0'
    release('90.2', broken=True)
    assert ask('/api/update/check', {})['next'] == '90.2'
    assert ask('/api/update/install', {})['success']
    until('an update that will not open goes back by itself', lambda: version() == '90.1' and ask('/api/update')['failed'])
    assert ask('/api/update/back', {})['success']
    until('going back from Settings', lambda: version() == '90.0')
    release('90.3')
    assert ask('/api/update/check', {})['next'] == '90.3' and ask('/api/update/install', {})['success']
    until('and forward again', lambda: version() == '90.3')
    board.go_back()
    until('going back from the icon', lambda: version() == '90.0')
finally:
    board.stop()
