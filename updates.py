"""Whether a newer version of the scoreboard is out, and getting it. Checks by itself; nothing changes until someone asks."""
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = 'kdupuis18/cblbroadcastscore'
READY, EARLY = 'ready-for-air', 'claude/dreamy-cerf-4k551v'        # the version for game days, and the one still being worked on
EVERY = 6 * 3600
RESTART = 75            # how the scoreboard ends when the launcher should start it again
_state = {'count': 0, 'news': [], 'more': 0, 'next': '', 'error': '', 'checked': 0}
_later = set()          # what someone chose to update later. Forgotten when the scoreboard closes, so it asks again next time
_one = threading.Lock()
DOWNLOAD = 540    # seconds a new version may take to come down. The page gives up after 600


class Failed(Exception):
    """Why it didn't work, in words for the page."""


def _notes(text):
    """[(version, date, what is new)] from CHANGES.md, newest first."""
    found = []
    for line in text.splitlines():
        if head := re.match(r'## (\d+(?:\.\d+)*)(?: \((.+)\))?\s*$', line):
            found.append((head[1], head[2] or '', []))
        elif found and line.startswith('- '):
            found[-1][2].append(line[2:].strip())
    return found


def _read_notes():
    try:
        with open(os.path.join(HERE, 'CHANGES.md'), encoding='utf-8') as f:
            return _notes(f.read())
    except OSError:
        return []


# Read once, so an update that is in but not started yet doesn't change what this says it is
_mine = (_read_notes() or [('', '', [])])[0]
VERSION = _mine[0]
_order = lambda version: [int(n) for n in version.split('.') if n]


def about():
    """The version running now, its date and what was new in it."""
    return dict(zip(('version', 'date', 'new'), _mine))


def _git(*args, wait=60):
    """What git says. It never stops to ask for a password, because nobody would see it asking."""
    git = shutil.which('git') or os.path.join(os.environ.get('ProgramFiles', ''), 'Git', 'cmd', 'git.exe')
    try:
        done = subprocess.run([git, '-C', HERE, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=wait, encoding='utf-8', errors='replace',
                              env={**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never'},
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired:
        raise Failed('GitHub took too long to answer')
    except OSError:
        raise Failed('Git is not on this PC')
    if done.returncode:
        print(f'[Update] git {args[0]}: {done.stderr.strip()[-500:]}')
        raise Failed('Could not reach GitHub' if 'resolve host' in done.stderr else 'Someone changed the scoreboard\'s own files on this PC' if args[0] == 'merge' else 'GitHub did not let this PC in')
    return done.stdout.strip()


def from_git():
    return os.path.exists(os.path.join(HERE, '.git'))


def early():
    """Whether this copy tries new versions before they are ready for air. Kept with the copy, so a backup can't turn it on elsewhere."""
    if not from_git():
        return False
    try:
        return _git('config', '--default', 'false', 'scoreboard.early') == 'true'
    except Failed:
        return False


def go_early(on):
    if not from_git():
        raise Failed('This copy was not installed from GitHub')
    _git('config', 'scoreboard.early', 'true' if on else 'false')


def _newest():
    """Where the version this copy should have is, once fetched."""
    return f'origin/{EARLY if early() else READY}'


def _downloaded():
    """The version a zip from GitHub was made from. GitHub writes it into the file, so it is blank in any other copy."""
    try:
        with open(os.path.join(HERE, 'version.txt'), encoding='utf-8') as f:
            version = f.read().strip()
    except OSError:
        return ''
    return version if version.isalnum() else ''


def _look():
    """(the title of each newer change, newest first, and the newest CHANGES.md, or '' if that can't be read)"""
    if from_git():
        _git('fetch', '--quiet', 'origin', wait=DOWNLOAD)
        titles = _git('log', '--format=%s', f'HEAD..{_newest()}').splitlines()
        try:
            return titles, _git('show', f'{_newest()}:CHANGES.md') if titles else ''
        except Failed:
            return titles, ''
    here = _downloaded()
    if not here:
        raise Failed('This copy was not installed from GitHub')
    import requests                 # not at the top: the launcher opens this file before it has installed anything
    try:
        answer = requests.get(f'https://api.github.com/repos/{PROJECT}/compare/{here}...{READY}', timeout=15)
        if not answer.ok:
            raise Failed('GitHub did not let this PC in')
        titles = [c['commit']['message'].splitlines()[0] for c in answer.json()['commits']][::-1]
        notes = requests.get(f'https://raw.githubusercontent.com/{PROJECT}/{READY}/CHANGES.md', timeout=15) if titles else None
        return titles, notes.content.decode('utf-8', 'replace') if notes and notes.ok else ''
    except (requests.RequestException, ValueError, KeyError, IndexError):
        raise Failed('Could not reach GitHub')


def check():
    with _one:
        try:
            titles, notes = _look()
            newer = [n for n in _notes(notes) if _order(n[0]) > _order(VERSION)]
            news = [line for n in newer for line in n[2]] or titles
            _state.update(count=len(titles), news=news[:8], more=max(0, len(news) - 8), next=newer[0][0] if newer else '', error='')
        except Failed as e:
            _state['error'] = str(e)
        _state['checked'] = time.time()
    return state()


def state():
    return {**_state, 'one_click': from_git() and bool(os.environ.get('SCOREBOARD_ICON')), 'ask': bool(_state['count']) and _this() not in _later}


def _this():
    return _state['next'] or _state['count']


def later():
    """Don't ask about this one again until the scoreboard is next opened, or a newer one is out."""
    _later.add(_this())


def watch():
    while True:
        try:
            check()
        except Exception as e:
            print(f'[Update] {e}')
        time.sleep(EVERY)


def install():
    """Bring this copy up to date. It takes effect when the scoreboard starts again. Raises Failed."""
    if not state()['one_click']:
        raise Failed('Stop the scoreboard and paste the install line again')
    with _one:
        _git('fetch', '--quiet', 'origin', wait=DOWNLOAD)
        newest = _newest()
        parts = _git('diff', '--name-only', 'HEAD', newest, '--', 'requirements.txt')
        _git('merge', '--ff-only', newest)
        if parts and subprocess.run([sys.executable, '-m', 'pip', 'install', '-r', os.path.join(HERE, 'requirements.txt')], stdin=subprocess.DEVNULL).returncode:
            print('[Update] Something new it needs did not install. The launcher tries again next time.')
        _state.update(count=0, news=[], more=0, next='', error='')
