"""Problem reports and feature ideas: one text file each, in problem_reports/, for whoever looks after the scoreboard.

A problem carries what is needed to find it: versions, how the game stands, the pre-game check and the end of the log.
Keys, passwords, email addresses and links are taken out, because the file gets passed around."""
import os
import platform
import re
import time

KINDS = {'problem': 'Problem', 'idea': 'Feature idea'}
LINES = 300             # of the log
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
