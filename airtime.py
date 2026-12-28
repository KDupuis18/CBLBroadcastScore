"""How long each sponsor's logo was on screen, game by game.

    sponsor_report/report.json
    sponsor_report/<logo>.png       a copy of each logo, so last month's still has its picture

The on-air pages ask what to show several times a second. The time between two of those is time on screen,
so nothing counts while no page is open. A logo is known by its picture: the same one in two slots is one sponsor.
"""
import copy
import csv
import hashlib
import io
import os
import shutil
import threading
import time

import disk

GAP = 3                     # seconds without a page asking before it is taken as closed
COUNTS_AFTER = 1            # up for less than this was a slip
SAVE_SECONDS = 10


def clock(seconds):
    seconds = round(seconds)
    hours, rest = divmod(seconds, 3600)
    return f'{hours}:{rest // 60:02d}:{rest % 60:02d}' if hours else f'{rest // 60}:{rest % 60:02d}'


class Airtime:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.path = os.path.join(self.root, 'report.json')
        self._lock = threading.RLock()
        self._up, self._known = {}, {}          # what is on each screen now; picture -> its id
        self._dirty, self._saved = False, 0
        saved = disk.read(self.path) or {}
        self._data = {'logos': self._good(saved.get('logos'), lambda v: {'name': str(v['name']), 'file': os.path.basename(v['file'])}),
                      'games': self._good(saved.get('games'), lambda g: {**{k: str(g[k]) for k in ('day', 'away', 'home')}, 'logos': {
                          logo: {place: [int(times), float(seconds)] for place, (times, seconds) in places.items()} for logo, places in g['logos'].items()}})}

    def _good(self, saved, clean):
        """What was saved, without anything damaged."""
        out = {}
        for key, value in (saved if isinstance(saved, dict) else {}).items():
            try:
                out[key] = clean(value)
            except (AttributeError, KeyError, TypeError, ValueError):
                disk.put_aside(self.path)
        return out

    def _logo(self, path):
        """The logo's id, or '' if the file has gone."""
        try:
            stamp = (path, os.path.getmtime(path))
            if stamp not in self._known:
                with open(path, 'rb') as f:
                    found = hashlib.sha1(f.read()).hexdigest()[:12]
                if found not in self._data['logos']:
                    os.makedirs(self.root, exist_ok=True)
                    name = found + os.path.splitext(path)[1].lower()
                    shutil.copyfile(path, os.path.join(self.root, name))
                    self._data['logos'][found] = {'name': '', 'file': name}
                self._known[stamp] = found
            return self._known[stamp]
        except OSError:
            return ''

    def _add(self, up, times, seconds):
        logo, place, key = up['what']
        game = self._data['games'].setdefault(key, {**up['game'], 'logos': {}})
        entry = game['logos'].setdefault(logo, {}).setdefault(place, [0, 0])
        entry[0] += times
        entry[1] = round(entry[1] + seconds, 2)
        self._dirty = True

    def seen(self, spot, path, place, game, now=None):
        """A page just asked what to show at this spot. path is the sponsor's logo there, or ''. game is {day, away, home}."""
        now = now or time.time()
        with self._lock:
            logo = self._logo(path) if path and game else ''
            what = (logo, place, '|'.join((game['day'], game['away'], game['home']))) if logo else None
            up = self._up.get(spot)
            if up and up['what'] == what and 0 <= now - up['last'] <= GAP:
                gone, before = now - up['last'], up['total']
                up['last'], up['total'] = now, before + gone
                if before >= COUNTS_AFTER:
                    self._add(up, 0, gone)
                elif up['total'] >= COUNTS_AFTER:
                    self._add(up, 1, up['total'])
            else:
                self._up[spot] = {'what': what, 'game': game, 'last': now, 'total': 0} if what else None
            if self._dirty and (now - self._saved >= SAVE_SECONDS or up and not what):
                self._save(now)

    def played(self, path, place, game, seconds):
        """A logo inside an animation, which is always up for the same time."""
        with self._lock:
            logo = self._logo(path) if path and game else ''
            if logo:
                self._add({'what': (logo, place, '|'.join((game['day'], game['away'], game['home']))), 'game': game}, 1, seconds)

    def _save(self, now=None):
        try:
            os.makedirs(self.root, exist_ok=True)
            disk.write(self.path, self._data, indent=1)
            self._dirty = False
        except OSError as e:
            print(f'[Sponsors] The report could not be saved: {e}')       # it is tried again with the next one
        self._saved = now or time.time()

    def save(self):
        with self._lock:
            if self._dirty:
                self._save()

    def name(self, logo, name):
        """Whose logo it is. Two logos with one name are counted together."""
        with self._lock:
            if logo not in self._data['logos']:
                raise ValueError('That logo is not in the report')
            self._data['logos'][logo]['name'] = ' '.join(str(name or '').split())[:60]
            self._save()

    def report(self, year=''):
        """{years, games, sponsors}, the sponsor with the most time first."""
        self.save()
        with self._lock:
            data = copy.deepcopy(self._data)
        years = sorted({g['day'][:4] for g in data['games'].values()}, reverse=True)
        year = year if year in years else (years or [''])[0]
        games = sorted((g for g in data['games'].values() if g['day'].startswith(year)), key=lambda g: g['day'])
        found = {}
        for g in games:
            for logo, places in g['logos'].items():
                known = data['logos'].get(logo) or {'name': '', 'file': ''}
                s = found.setdefault(known['name'].lower() or logo, {'name': known['name'], 'logos': {}, 'times': 0, 'seconds': 0, 'places': {}, 'games': {}})
                s['logos'][logo] = known['file']
                for place, (times, seconds) in places.items():
                    for total in (s, s['places'].setdefault(place, {'times': 0, 'seconds': 0}),
                                  s['games'].setdefault(f"{g['day']}|{g['away']}|{g['home']}", {'day': g['day'], 'away': g['away'], 'home': g['home'], 'times': 0, 'seconds': 0})):
                        total['times'] += times
                        total['seconds'] += seconds
        sponsors = sorted(found.values(), key=lambda s: -s['seconds'])
        for s in sponsors:
            s['logos'] = [{'id': k, 'file': v} for k, v in s['logos'].items()]
            s['places'] = sorted(({'place': k, **v, 'clock': clock(v['seconds'])} for k, v in s['places'].items()), key=lambda p: -p['seconds'])
            s['games'] = [{**v, 'clock': clock(v['seconds'])} for v in s['games'].values()]
            s['clock'] = clock(s['seconds'])
        return {'years': years, 'year': year, 'games': len(games), 'sponsors': sponsors}

    def one_game(self, day, away, home):
        """[{name, file, places, times, seconds, clock}] for the logos in one game."""
        with self._lock:
            data = copy.deepcopy(self._data)
        found = {}
        for logo, places in (data['games'].get('|'.join((day, away, home))) or {'logos': {}})['logos'].items():
            known = data['logos'].get(logo) or {'name': '', 'file': ''}
            s = found.setdefault(known['name'].lower() or logo, {'name': known['name'], 'file': os.path.join(self.root, known['file']), 'times': 0, 'seconds': 0, 'places': {}})
            for place, (times, seconds) in places.items():
                for total in (s, s['places'].setdefault(place, {'times': 0, 'seconds': 0})):
                    total['times'] += times
                    total['seconds'] += seconds
        for s in found.values():
            s['places'] = sorted(({'place': k, **v, 'clock': clock(v['seconds'])} for k, v in s['places'].items()), key=lambda p: -p['seconds'])
            s['clock'] = clock(s['seconds'])
        return sorted(found.values(), key=lambda s: -s['seconds'])

    def table(self, year=''):
        return table(self.report(year)['sponsors'])


def table(sponsors):
    """The report as a spreadsheet file: a total for each sponsor, then each game. ads is there for a sponsor whose ads were played."""
    # A spreadsheet would run a name that starts like a formula
    safe = lambda text: "'" + text if text[:1] in ('=', '+', '-', '@') else text
    out = io.StringIO()
    w = csv.writer(out, lineterminator='\r\n')
    w.writerow(['Sponsor', 'Date', 'Game', 'Times on screen', 'Time on screen', 'Seconds'])
    for i, s in enumerate(sponsors, 1):
        name = safe(s['name'] or f'Sponsor {i}')
        w.writerow([name, 'Season', f"{len(s['games'])} games", s['times'], s['clock'], round(s['seconds'])])
        for p in s['places']:
            w.writerow([name, 'Season', safe(p['place']), p['times'], p['clock'], round(p['seconds'])])
        for g in s['games']:
            w.writerow([name, g['day'], safe(f"{g['away']} at {g['home']}"), g['times'], g['clock'], round(g['seconds'])])
        if s.get('ads'):
            for a, day, where in ((s['ads'], 'Season', ''), *((g, g['day'], f"{g['teams']}, ") for g in s['ads']['games'])):
                w.writerow([name, day, safe(where + 'ads played in full'), a['full'], clock(a['seconds']), round(a['seconds'])])
                if a['cut']:
                    w.writerow([name, day, safe(where + 'ads cut short'), a['cut'], '', ''])
    return out.getvalue()
