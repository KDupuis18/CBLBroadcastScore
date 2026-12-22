"""Upcoming games and theme nights from the team's Google Sheet, refreshed in the background.

Row 1 holds the headings: Date, Time, Opponent, Home/Away, Theme. Order and capitals don't matter.
"""
import csv
import io
import re
import threading
import time
from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

import requests

REFRESH_SECONDS = 300
RETRY_SECONDS = 60
HEADINGS = {
    'date': ('date', 'game date', 'day'),
    'time': ('time', 'first pitch', 'first pitch time', 'start time', 'start', 'game time'),
    'opponent': ('opponent', 'team', 'opposing team', 'versus', 'vs', 'against'),
    'where': ('home/away', 'home / away', 'home or away', 'h/a', 'home', 'location', 'where'),
    'theme': ('theme', 'theme night', 'promotion', 'promo', 'event'),
}
SHARING = 'Google will not let the scoreboard read this sheet. In Google Sheets choose Share, then "Anyone with the link".'

_lock = threading.Lock()
_next_try = 0
_state = {'link': '', 'games': [], 'message': '', 'problems': []}


class SheetError(Exception):
    """The message is shown to the operator."""


def csv_address(link):
    """The download address for a sheet, from whatever link was copied out of the browser."""
    url = urlparse(link.strip())
    if url.scheme != 'https' or url.hostname != 'docs.google.com' or '/spreadsheets/d/' not in url.path:
        raise SheetError('That is not a Google Sheets link. Copy it from the address bar with the sheet open.')
    found = {**parse_qs(url.query), **parse_qs(url.fragment)}
    gid = found.get('gid', [''])[0]
    tab = f'&gid={gid}' if gid.isdigit() else ''
    published = re.search(r'/spreadsheets/d/e/([\w-]+)', url.path)
    if published:
        return f'https://docs.google.com/spreadsheets/d/e/{published[1]}/pub?output=csv' + (tab and tab + '&single=true')
    sheet = re.search(r'/spreadsheets/d/([\w-]+)', url.path)
    return f'https://docs.google.com/spreadsheets/d/{sheet[1]}/export?format=csv{tab}'


def read_date(text, today):
    text = re.sub(r'(\d)(st|nd|rd|th)\b', r'\1', text.strip(), flags=re.I)
    text = re.sub(r'^(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+', '', text, flags=re.I)
    text = re.sub(r'[,.]', ' ', text)
    text = re.sub(r'\bsept\b', 'Sep', text, flags=re.I)
    text = ' '.join(text.split())
    for style in ('%Y-%m-%d', '%Y/%m/%d', '%m/%d/%Y', '%m/%d/%y', '%d/%m/%Y', '%B %d %Y', '%b %d %Y', '%d %B %Y', '%d %b %Y',
                  '%d-%b-%Y', '%d-%b-%y'):
        try:
            return datetime.strptime(text, style).date()
        except ValueError:
            pass
    for style in ('%m/%d', '%B %d', '%b %d', '%d %B', '%d %b', '%d-%b'):        # no year: the coming one
        try:
            when = datetime.strptime(f'{text} {today.year}', f'{style} %Y').date()
        except ValueError:
            continue
        return when.replace(year=today.year + 1) if (today - when).days > 90 and when.month < 11 else when
    return None


def read_time(text):
    """(hour, minute), or None. 7:35 with no am or pm is the evening."""
    m = re.match(r'(\d{1,2})(?::(\d\d))?(?::\d\d)?\s*([ap])?\.?(?:m\b)?', text.strip().lower())
    if not m:
        return None
    hour, minute = int(m[1]), int(m[2] or 0)
    if m[3]:
        hour = hour % 12 + (12 if m[3] == 'p' else 0)
    elif 1 <= hour <= 9:
        hour += 12
    return (hour, minute) if hour < 24 and minute < 60 else None


def parse(text, today=None):
    """(games in order, problems). A row that can't be read is reported and left out."""
    today = today or date.today()
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]
    names = {alias: key for key, aliases in HEADINGS.items() for alias in aliases}
    for start, row in enumerate(rows[:10]):
        columns = {}
        for i, cell in enumerate(row):
            key = names.get(' '.join(cell.lower().split()))
            if key:
                columns.setdefault(key, i)
        if 'date' in columns and 'opponent' in columns:
            break
    else:
        raise SheetError('No headings found. The top row needs Date, Time, Opponent, Home/Away and Theme.')
    if 'where' not in columns:
        raise SheetError('The sheet needs a Home/Away column.')
    games, problems = [], []
    for number, row in enumerate(rows[start + 1:], start + 2):
        cell = {key: row[i] if i < len(row) else '' for key, i in columns.items()}
        if not cell['date'] and not cell['opponent']:
            continue
        day = read_date(cell['date'], today)
        where = cell['where'].lower()
        home = True if where.startswith(('h', 'vs')) else False if where.startswith(('a', '@', 'r')) else None
        at = read_time(cell.get('time', ''))
        opponent = re.sub(r'^(vs\.?|@|at)\s+', '', cell['opponent'], flags=re.I)
        if not day:
            problems.append(f'Row {number}: can\'t read the date "{cell["date"]}"')
        elif not opponent:
            problems.append(f'Row {number}: no opponent')
        elif home is None:
            problems.append(f'Row {number}: Home/Away should say Home or Away')
        else:
            if cell.get('time') and not at and cell['time'].upper() not in ('TBA', 'TBD'):
                problems.append(f'Row {number}: can\'t read the time "{cell["time"]}"')
            games.append({'day': day, 'time': at, 'opponent': opponent, 'home': home, 'theme': cell.get('theme', '')})
    return sorted(games, key=lambda g: (g['day'], g['time'] or (24, 0))), problems


def _fetch(link):
    """True if the sheet was read. The last good copy of the same sheet is kept if not."""
    global _state
    try:
        try:
            reply = requests.get(csv_address(link), timeout=20)
        except requests.RequestException:
            raise SheetError('No answer from Google Sheets. Check the internet connection.')
        if reply.status_code in (401, 403) or 'html' in reply.headers.get('Content-Type', ''):
            raise SheetError(SHARING)
        if not reply.ok:
            raise SheetError(f'Google Sheets answered with error {reply.status_code}. Check the link.')
        games, problems = parse(reply.content.decode('utf-8-sig', 'replace'))
        _state = {'link': link, 'games': games, 'message': '', 'problems': problems}
        return True
    except SheetError as e:
        print(f'[Schedule] {e}')
        kept = _state if _state['link'] == link else {'games': [], 'problems': []}
        _state = {**kept, 'link': link, 'message': str(e)}
        return False


def refresh(link, now=False):
    """Read the sheet if it is time to. now=True waits for it."""
    global _next_try
    with _lock:
        if not link or (not now and link == _state['link'] and time.time() < _next_try):
            return
        _next_try = time.time() + RETRY_SECONDS
        if link != _state['link']:
            _state.update(link=link, games=[], message='', problems=[])

    def run():
        global _next_try
        if _fetch(link):
            _next_try = time.time() + REFRESH_SECONDS
    if now:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()


def upcoming(link, after):
    """Games after the given day, so tonight's game is never listed as the next one."""
    return [g for g in _state['games'] if g['day'].isoformat() > after] if link and _state['link'] == link else []


def status(link):
    if not link or _state['link'] != link:
        return {'games': 0, 'message': '', 'problems': []}
    return {'games': len(_state['games']), 'message': _state['message'], 'problems': _state['problems'][:8]}


def date_text(day, short=False):
    """Sunday, August 12th, or SUN. August 12th"""
    suffix = 'th' if 10 <= day.day <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(day.day % 10, 'th')
    weekday = f'{day:%a}.'.upper() if short else f'{day:%A},'
    return f'{weekday} {day:%B} {day.day}{suffix}'


def time_text(at):
    """7:35pm"""
    return f"{at[0] % 12 or 12}:{at[1]:02d}{'am' if at[0] < 12 else 'pm'}" if at else 'TBA'
