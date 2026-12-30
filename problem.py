"""Problem reports and feature ideas: one text file each, in problem_reports/, and sent to a Google Form that only the scoreboard's maker can read.
Without the internet a report waits in unsent.json and goes later.

A problem carries what is needed to find it: versions, how the game stands, the pre-game check and the end of the log.
Keys, passwords, email addresses and links are taken out, because the file gets passed around."""
import os
import platform
import re
import threading
import time

import requests

import disk

KINDS = {'problem': 'Problem', 'idea': 'Feature idea'}
LINES = 300             # of the log
FORM = 'https://docs.google.com/forms/d/e/1FAIpQLSc9UaG5r_csNg5rF2o7_L8P7Tlegfr1DqPsgwYucNGAf-senQ/formResponse'
# The form's questions. Its page source has these numbers, and they stay the same if a question is only renamed
BOXES = {'type': 'entry.553719512', 'words': 'entry.1777598575', 'name': 'entry.1519448862', 'team': 'entry.78957994', 'details': 'entry.667939920'}
CELL = 45_000           # letters. A cell in Google Sheets holds 50,000
WAITING = 'unsent.json'
_sending = threading.Lock()
_KEYS = re.compile(r'\b(?:AIza[\w-]{10,}|AQ\.[\w-]{10,}|sk-[\w-]{10,}|gh[a-z]_\w{10,}|github_pat_\w+)')
_NAMED = re.compile(r'''((?:key|password|token|secret|authorization)["']?\s*[=:]\s*["']?)(?:Bearer\s+)?[^\s"'&,}]+''', re.I)
_EMAIL = re.compile(r'[^\s@<>"\'(),;:=]+@[^\s@<>"\'(),;]+\.\w+')
_WEB = re.compile(r'(https?://[^/\s"\'<>?]+)[^\s"\'<>]*')


def hide(text, secrets=()):
    """text with nothing private in it. secrets are the values themselves, however they turn up."""
    for value in sorted({str(s) for s in secrets if len(str(s or '')) > 5}, key=len, reverse=True):
        text = text.replace(value, '[hidden]')
    text = _WEB.sub(r'\1/...', text)
    text = _KEYS.sub('[hidden]', _NAMED.sub(r'\1[hidden]', text))
    text = _EMAIL.sub('[email]', text)
    home = os.path.expanduser('~')
    for path in {home, home.replace('\\', '/'), home.replace('\\', '\\\\')}:
        if len(path) > 3:
            text = text.replace(path, '~')
    return text


def settings(config):
    """Which settings are filled in. Only switches, numbers and the look are given; words could be private."""
    return '\n'.join(f"{k}: {v if isinstance(v, (bool, int, float)) or v and k in ('look', 'bug_place') else 'filled in' if v else 'blank'}"
                     for k, v in sorted(config.items()) if not k.startswith('_'))


def end_of(path):
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - 200_000))
            return '\n'.join(f.read().decode('utf-8', 'replace').splitlines()[-LINES:])
    except OSError:
        return 'There is no log. The scoreboard was started without its icon.'


def write(folder, kind, words, name, version, parts, secrets=()):
    """Write one and return (its file name, everything in it). parts is [(heading, text)], left off an idea."""
    if kind not in KINDS:
        raise ValueError('Choose a problem or an idea')
    words = str(words or '').strip()[:5000]
    if not words:
        raise ValueError('Say what happened first' if kind == 'problem' else 'Say what you would like first')
    name = ' '.join(str(name or '').split())[:80]
    top = [KINDS[kind].upper(), '', words, '', f'From: {name or "not given"}', f"When: {time.strftime('%Y-%m-%d %H:%M')}", f'Version: {version or "not known"}',
           f'Computer: {platform.system()} {platform.release()}, {platform.machine()}, Python {platform.python_version()}']
    rest = [] if kind == 'idea' else [line for heading, text in parts for line in ('', f'--- {heading} ---', hide(str(text), secrets))]
    text = '\n'.join(top + rest) + '\n'
    os.makedirs(folder, exist_ok=True)
    file = f"{kind}-{time.strftime('%Y-%m-%d-%H%M%S')}.txt"
    with open(os.path.join(folder, file), 'w', encoding='utf-8') as f:
        f.write(text)
    return file, text


def _post(report):
    """Whether the form took it. Raises requests.RequestException without the internet."""
    answer = requests.post(FORM, data={BOXES[k]: v for k, v in report.items() if k in BOXES}, timeout=20)
    # The page it answers with has the questions in it again if it didn't. A form that is closed goes to another address
    return answer.ok and answer.url.split('?')[0].endswith('/formResponse') and BOXES['words'].removeprefix('entry.') not in answer.text


def send(folder, file, kind, words, name, team, text):
    """Send one now, or keep it for later. True if it went."""
    path = os.path.join(folder, WAITING)
    with _sending:
        waiting = disk.read(path) or {}
        # the end of the log is the part that matters, so a long one loses its middle
        details = text if len(text) <= CELL else text[:CELL // 3] + '\n[...]\n' + text[-CELL * 2 // 3 + 10:]
        waiting[file] = {'type': KINDS[kind], 'words': str(words).strip()[:5000], 'name': ' '.join(str(name or '').split())[:80], 'team': str(team or ''), 'details': details}
        disk.write(path, dict(list(waiting.items())[-20:]))
    return file not in send_waiting(folder)


def send_waiting(folder):
    """Try the ones that haven't gone. Returns what is still waiting."""
    path = os.path.join(folder, WAITING)
    if not os.path.exists(path):
        return {}
    with _sending:
        waiting = disk.read(path) or {}
        for file in list(waiting):
            try:
                if not _post(waiting[file]):
                    print(f'[Report] {file} was not accepted')
                    continue
            except requests.RequestException:
                break
            del waiting[file]
            disk.write(path, waiting)
        return waiting


def watch(folder):
    """Send whatever was kept, once the internet is back."""
    while True:
        try:
            send_waiting(folder)
        except Exception as e:
            print(f'[Report] {type(e).__name__}: {e}')
        time.sleep(600)
