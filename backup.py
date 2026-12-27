"""Everything set up on this PC, in one file that can be loaded on another.

Keys and passwords stay out of it, since the file may be passed around. Cut-out headshots are left out too: they are made again.
"""
import json
import os
import re
import shutil
import tempfile
import zipfile

FILES = ('config.json', 'graphics.json', 'rundown.json', 'playoffs.json', 'career_history.json', 'ads.json', 'ad_report.json', 'pronunciations.json')
FOLDERS = ('team_library', 'sponsors', 'sponsor_report', 'graphic_images', 'saved_games', 'reports')
PICTURES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.mp4', '.mov', '.webm')
MARKER = 'scoreboard-backup.json'
MOST_FILES, MOST_BYTES = 20000, 4 * 1024 ** 3
_SECRET = re.compile(r'key|password|token|secret', re.I)


def public(config):
    return {k: v for k, v in config.items() if not _SECRET.search(k)}


def _wanted(name):
    """Whether a file with this path belongs in a backup."""
    parts = name.split('/')
    if name in FILES:
        return True
    return (parts[0] in FOLDERS and len(parts) in (2, 3) and all(p and p.strip('.') and not re.search(r'[\\:*?"<>|\x00-\x1f]', p) for p in parts)
            and parts[-1].lower().endswith((*PICTURES, '.json', '.pdf')))


def make(places, target, note):
    """Write the backup. places is {name: where it is on this PC}."""
    count = 0
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr(MARKER, json.dumps(note))
        for name, path in places.items():
            if name == 'config.json' and os.path.isfile(path):
                with open(path, encoding='utf-8') as f:
                    z.writestr(name, json.dumps(public(json.load(f)), indent=4))
                count += 1
            elif os.path.isfile(path):
                z.write(path, name)
                count += 1
            elif os.path.isdir(path):
                for folder, _, files in os.walk(path):
                    for file in files:
                        full = os.path.join(folder, file)
                        inside = f'{name}/{os.path.relpath(full, path)}'.replace(os.sep, '/')
                        if _wanted(inside):
                            z.write(full, inside)
                            count += 1
    return count


def read(source):
    """(note, {name: size}) once everything in it has been checked. Raises ValueError with the reason."""
    try:
        with zipfile.ZipFile(source) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if MARKER not in z.namelist():
                raise ValueError('That is not a scoreboard backup')
            if len(infos) > MOST_FILES or sum(i.file_size for i in infos) > MOST_BYTES:
                raise ValueError('That backup is too big')
            names = [i for i in infos if i.filename != MARKER]
            if any(not _wanted(i.filename) for i in names):
                raise ValueError('That backup has something in it the scoreboard did not put there')
            for i in infos:
                if i.filename.endswith('.json'):
                    json.loads(z.read(i))
            if z.testzip():
                raise ValueError('That backup is damaged')
            return json.loads(z.read(MARKER)), {i.filename: i.file_size for i in names}
    except (zipfile.BadZipFile, OSError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError, NotImplementedError):
        raise ValueError('That file is damaged or is not a scoreboard backup')


def load(source, places):
    """Put a checked backup on this PC. Files with the same name are replaced and nothing is deleted."""
    _, names = read(source)
    with tempfile.TemporaryDirectory() as work, zipfile.ZipFile(source) as z:
        # Unpacked in full first, so a full disk is found out before anything here has changed
        for name in names:
            path = os.path.join(work, *name.split('/'))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with z.open(name) as a, open(path, 'wb') as b:
                shutil.copyfileobj(a, b)
        # The lists go last, so they never name a picture that isn't here yet
        for name in sorted(names, key=lambda n: n.endswith('.json')):
            first, _, rest = name.partition('/')
            to = os.path.join(places[first], *rest.split('/')) if rest else places[first]
            os.makedirs(os.path.dirname(os.path.abspath(to)), exist_ok=True)
            path = os.path.join(work, *name.split('/'))
            if name == 'config.json':
                _merge_config(path, to)
            shutil.copyfile(path, to + '.part')
            os.replace(to + '.part', to)
    return len(names)


def _merge_config(path, here):
    """This PC keeps its own keys."""
    try:
        with open(here, encoding='utf-8') as f:
            own = json.load(f)
    except (OSError, ValueError):
        own = {}
    with open(path, encoding='utf-8') as f:
        new = public(json.load(f))
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({**new, **{k: v for k, v in own.items() if _SECRET.search(k)}}, f, indent=4)
