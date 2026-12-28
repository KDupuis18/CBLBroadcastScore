"""Reading and saving the scoreboard's own files, so a damaged file, a power cut or a virus checker can't stop a game."""
import json
import os
import shutil
import threading
import time

WAITS = (.02, .05, .1, .2, .4)      # Windows won't swap a file in while a virus checker or OneDrive has it open
problems = {}                       # file name -> why it wasn't saved, for the Game day page
_put_aside = set()                  # damaged files already copied, and when they were last changed
_locks = {}


def swap_in(part, path):
    """Put a finished file in the old one's place."""
    for wait in WAITS:
        try:
            return os.replace(part, path)
        except PermissionError:
            time.sleep(wait)
    os.replace(part, path)


def write(path, data, indent=None):
    """Save in one step, so there is never half a file. Raises OSError when it can't."""
    name = os.path.basename(path)
    with _locks.setdefault(path, threading.Lock()):
        try:
            with open(path + '.part', 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=indent)
                f.flush()
                os.fsync(f.fileno())
            swap_in(path + '.part', path)
        except OSError as e:
            problems[name] = e.strerror or type(e).__name__
            raise
        problems.pop(name, None)


def save(path, data, indent=None):
    """The same for what changes during a game, where a full disk mustn't stop the show. The Game day page says so instead."""
    try:
        write(path, data, indent)
    except OSError as e:
        print(f'[Disk] {os.path.basename(path)} could not be saved: {e}')


def put_aside(path):
    """Keep a copy of a damaged file, so the next save doesn't lose what was in it."""
    try:
        this = path, os.path.getmtime(path)
        if this not in _put_aside:
            _put_aside.add(this)
            shutil.copyfile(path, path + '.unreadable')
            print(f'[Disk] {path} could not be read. A copy is in {os.path.basename(path)}.unreadable')
    except OSError as e:
        print(f'[Disk] {path} could not be read: {e}')


def _load(path):
    for wait in (*WAITS, None):
        try:
            with open(path, encoding='utf-8-sig') as f:     # Notepad can add a mark at the start
                return json.load(f)
        except PermissionError:                             # Windows, while it is being swapped
            if wait is None:
                raise
            time.sleep(wait)


def read(path, kind=dict):
    """What is in a file, or None when there isn't one or it is damaged."""
    try:
        saved = _load(path)
        if isinstance(saved, kind):
            return saved
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        pass
    put_aside(path)
    return None
