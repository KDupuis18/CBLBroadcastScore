"""Commercial breaks: which ads go in each one, and what vMix really played.

    ads/                the ad videos, one file each. Another folder can be chosen on the Game day page
    ads.json            each ad's sponsor, dates and times per game, and the settings
    ad_report.json      every ad vMix played

An ad is known by its file name.
"""
import copy
import os
import re
import struct
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from collections import Counter

import disk

VIDEOS = ('.mp4', '.mov', '.m4v', '.mpg', '.mpeg', '.avi', '.wmv', '.mxf', '.mkv')
PRE, NINTH, POST = 0, 17, 99            # breaks are numbered 1 for the top of the 1st, 2 for the bottom, and so on
# Sold ads are planned without the top of the 9th, since the game may end there. It picks up anything that was missed
STRETCH = (0, 8, 15, 30)                # seconds a break may run over, only when what was sold won't fit otherwise
FULL = 2.5                  # an ad this close to its end when last seen was played in full: vMix is asked once a second
SLIP = 2                    # on screen for less than this isn't counted at all


def number(inning, top):
    return inning * 2 - bool(top)


def seconds_of(path):
    """How long an MP4 or MOV runs, or 0 when it can't be told."""
    def boxes(f, end):
        while f.tell() + 8 <= end:
            start = f.tell()
            size, kind = struct.unpack('>I4s', f.read(8))
            if size == 1:
                size = struct.unpack('>Q', f.read(8))[0]
            stop = start + size if size else end
            if stop <= start or stop > end:
                return
            yield kind, stop
            f.seek(stop)
    try:
        with open(path, 'rb') as f:
            for kind, stop in boxes(f, os.path.getsize(path)):
                if kind != b'moov':
                    continue
                for inner, _ in boxes(f, stop):
                    if inner == b'mvhd':
                        version = f.read(4)[0]
                        f.read(16 if version else 8)
                        scale, length = struct.unpack('>IQ' if version else '>II', f.read(12 if version else 8))
                        return round(length / scale, 2) if scale else 0
    except (OSError, struct.error, IndexError):
        pass
    return 0


MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')
_DAY = r'([a-z]+)\.?\s*(\d{1,2})'


def _month_day(month, day):
    if month[:3] not in MONTHS or not 1 <= int(day) <= 31:
        raise ValueError('Type dates like "May 15+23, June 6" or "until July 10"')
    return f'{MONTHS.index(month[:3]) + 1:02d}-{int(day):02d}'


def runs_on(text, day):
    """Whether an ad with these dates runs on a day (2027-05-15). Raises ValueError for dates that make no sense.
    'May 15+23, June 6' is only those days. 'from June 1', 'until July 10' and 'June 1 to July 10' are spans."""
    text, day = ' '.join(text.lower().replace('until', 'to').replace('till', 'to').split()), day[5:]
    if not text:
        return True
    span = re.fullmatch(rf'(?:(?:from )?{_DAY})?\s*(?:to {_DAY})?', text)
    if span and (span[3] or text.startswith('from')):
        return (not span[1] or _month_day(span[1], span[2]) <= day) and (not span[3] or day <= _month_day(span[3], span[4]))
    days, month = set(), ''
    for part in re.split(r'[,+&]| and ', text):
        found = re.fullmatch(r'([a-z]*)\.?\s*(\d{1,2})', part.strip())
        month = found[1] or month if found else ''
        days.add(_month_day(month, found[2] if found else 0))
    return day in days


def slots(skip, first=PRE, last=NINTH):
    """The breaks from one on, in order. last is after the top of the last inning. Extra innings only have a place once they are reached."""
    usual = [n for n in range(first, last + 1) if n not in skip]
    return [*(usual or ([first] if first < POST else [])), *([POST] if first <= POST else [])]


def advertiser(ad):
    return ad['sponsor'].lower() or ad['name']


def before(n, breaks):
    """The top of the same inning, for the bottom of one. After the game follows on from the last top."""
    if n == POST:
        return max((x for x in breaks if x % 2 and x != POST), default=None)
    return n - 1 if n and n % 2 == 0 else None


def fill(ads, count, left, innings, pace, longest, near=(), relax=False, start=0.):
    """The ads for one break. Sold ones are spread over the breaks that are left, then the rest fill up the time.
    near is who is already on in the other half of the inning. They wait, unless relax is on and they would run out of innings.
    pace is how much of the game's ad time should be used once this break is over, from 0 to 1. start varies who goes first."""
    owed = {a['name']: max(0, a['per_game'] - count[a['name']]) for a in ads if a['per_game']}
    goal = sum(owed[a['name']] * a['seconds'] for a in ads if a['per_game']) / left
    whole = Counter()
    for a in ads:
        whole[advertiser(a)] += owed.get(a['name'], 0)
    def turn(i, a):         # how far behind an even pace it is, with a different starting point for each
        return a['per_game'] * pace - count[a['name']] - (i * .618 + start) % 1
    sold = sorted(((-(whole[advertiser(a)] >= innings), -turn(i, a), i, a) for i, a in enumerate(ads) if owed.get(a['name'])), key=lambda x: x[:3])
    spare = sorted(((count[a['name']], i, a) for i, a in enumerate(ads) if not a['per_game']), key=lambda x: x[:2])
    picked = []
    def add(a, again=False, twice=False):
        who = advertiser(a)
        if (a not in picked and sum(p['seconds'] for p in picked) + a['seconds'] <= longest + .9
                and (again or who not in near) and (twice or who not in {advertiser(p) for p in picked})):
            picked.append(a)
    for must, _, _, a in sold:
        if must or sum(p['seconds'] for p in picked) < goal - .5:
            add(a)
    if relax:
        for *_, a in sold:              # in both halves of an inning, then twice in one break, only if there is no other way
            add(a, again=whole[advertiser(a)] > innings - 1, twice=whole[advertiser(a)] > left)
    for *_, a in spare:
        add(a)
    for *_, a in spare:
        add(a, again=not a['sponsor'])  # our own promos may repeat sooner than leave a hole
    for *_, a in sold:                  # still a hole, so bring a sold one forward
        if sum(p['seconds'] for p in picked) < longest - 16:
            add(a)
    return [a['name'] for a in picked]


def _plan(ads, played, first, longest, edits, skip, pre, near, relax, start, reads, last):
    known, count, out, twice = {a['name']: a for a in ads}, Counter(played), {}, 0
    holes = 0
    counted, coming = [n for n in slots(skip, last=last) if n != last], slots(skip, first, last)
    chosen = {n: [x for x in edits[n] if x in known] for n in coming if n in edits}
    who = lambda names: {advertiser(known[x]) for x in names if known[x]['sponsor'] or known[x]['per_game']}
    for n in coming:
        room = (pre if n == PRE else longest) - reads.get(n, 0)
        left = [x for x in counted if x >= n] or [n]
        # An inning counts once, however many breaks it has
        innings = len({x if x in (PRE, POST) else (x + 1) // 2 for x in left})
        top = before(n, out)
        beside = who(out[top]) if top in out else set(near) if n == first or n == POST and len(coming) == 1 else set()
        if n in chosen:
            out[n] = chosen[n]
        else:
            ahead = who(chosen[n + 1]) if n % 2 and n + 1 in chosen else set()
            out[n] = fill(ads, count, len(left), innings, sum(x <= n for x in counted) / len(counted), room, beside | ahead, relax, start)
        twice += len(who(out[n]) & beside) + 2 * (len([x for x in out[n] if known[x]['sponsor']]) - len({known[x]['sponsor'].lower() for x in out[n] if known[x]['sponsor']}))
        holes += n not in (PRE, last, POST) and n not in chosen and sum(known[x]['seconds'] for x in out[n]) < room - 16
        count.update(out[n])
    return out, {a['name']: a['per_game'] - count[a['name']] for a in ads if a['per_game'] > count[a['name']]}, (twice, holes)


_last = {'asked': None, 'plan': None}


def plan(ads, played, first, longest, edits, skip=(), pre=120, near=(), reads=None, last=NINTH):
    """({break: [names]} from the first one still to come, {name: how many of the times sold don't fit}, seconds added to each break).
    near is the advertisers in the top of the inning, when the first break is the bottom of it.
    reads is {break: seconds it ends early}, for the announcers to read a sponsor.
    last is the break after the top of the last inning, sooner in a game of seven."""
    reads = reads or {}
    asked = repr((ads, sorted(Counter(played).items()), first, longest, sorted(edits.items()), sorted(skip), pre, sorted(near), sorted(reads.items()), last))
    if _last['asked'] == asked:
        return copy.deepcopy(_last['plan'])
    best = None
    for extra in STRETCH:
        for relax, start in ((r, i / 8) for r in (False, True) for i in range(8)):
            out, short, twice = _plan(ads, played, first, longest + extra, edits, skip, pre + extra, near, relax, start, reads, last)
            if best is None or (sum(short.values()), extra, twice) < best[0]:
                best = (sum(short.values()), extra, twice), (out, short, extra)
            if not short and twice == (0, 0):
                break
        if not best[0][0]:
            break
    _last.update(asked=asked, plan=best[1])
    return copy.deepcopy(best[1])


def read_vmix(text, wanted):
    """(titles of the Lists in vMix, how the wanted one is doing or None)."""
    root = ET.fromstring(text)
    inputs = {i.get('number'): i for i in root.iter('input') if i.get('number')}
    lists = [i for i in inputs.values() if i.get('type') == 'VideoList']
    # A List is called "Ads - clip.mp4" after the clip that is up. The short title stays the same
    titles = [i.get('shortTitle') or i.get('title') or i.get('number') for i in lists]
    want = str(wanted).strip().lower()
    found = next((i for i, t in zip(lists, titles) if want and want in (t.lower(), i.get('number'), (i.get('key') or '').lower())), None)
    if found is None:
        return titles, None
    active = inputs.get(root.findtext('active'))
    up = {o.text for o in root.iterfind('overlays/overlay')}
    inside = {o.get('key') for o in active.iter('overlay')} if active is not None else set()
    paths = [i.text or '' for i in found.iterfind('list/item')]
    items = [re.split(r'[\\/]', p)[-1] for p in paths]
    at = int(found.get('selectedIndex') or 0)
    return titles, {'items': items, 'paths': paths, 'index': at, 'name': items[at - 1] if 0 < at <= len(items) else '', 'running': found.get('state') == 'Running',
                    'on_air': found is active or found.get('number') in up or found.get('key') in inside,
                    'position': int(found.get('position') or 0) / 1000, 'seconds': int(found.get('duration') or 0) / 1000}


def _load(path, empty):
    """The saved settings or report. Anything damaged goes back to how it starts out."""
    saved, out = disk.read(path) or {}, dict(empty)
    for key, usual in empty.items():
        if key not in saved:
            continue
        value = saved[key]
        if type(value) is not type(usual):
            disk.put_aside(path)
            continue
        good = _GOOD.get(key)
        if good and isinstance(value, dict):
            out[key] = {k: v for k, v in value.items() if good(v)}
        elif good:
            out[key] = [v for v in value if good(v)]
        else:
            out[key] = value
    return out


def _has(**kinds):
    return lambda v: isinstance(v, dict) and all(isinstance(v.get(k), kind) for k, kind in kinds.items())


_GOOD = {'skip': lambda v: isinstance(v, int), 'ads': lambda v: isinstance(v, dict), 'words': _has(name=str, words=str), 'reads': _has(id=str, n=int, name=str, words=str),
         'plays': _has(game=str, day=str, teams=str, name=str, sponsor=str, at=(int, float), seconds=(int, float), full=bool, **{'break': int})}


class Ads:
    def __init__(self, beside):
        self.default = os.path.join(beside, 'ads')
        self.path, self.log = os.path.join(beside, 'ads.json'), os.path.join(beside, 'ad_report.json')
        self._lock = threading.RLock()
        self._lengths, self._up, self._practice = {}, None, []
        self.data = _load(self.path, {'on': False, 'input': '', 'folder': '', 'longest': 90, 'pre': 120, 'read': 15, 'roll': True, 'skip': [4, 8], 'ads': {}, 'edits': {}, 'words': {}, 'reads': []})
        self.report = _load(self.log, {'plays': []})

    @property
    def folder(self):
        return self.data['folder'] or self.default

    def all(self):
        """Every video in the folder, with what is known about it, then any that were sold but have no video."""
        try:
            files = sorted((f for f in os.listdir(self.folder) if f.lower().endswith(VIDEOS) and not f.startswith('.')), key=str.lower)
        except OSError:
            files = []
        out = []
        for name in files:
            path = os.path.join(self.folder, name)
            try:
                stamp = (path, os.path.getmtime(path), os.path.getsize(path))
            except OSError:
                continue
            if stamp not in self._lengths:
                self._lengths[stamp] = seconds_of(path)
            d = self.data['ads'].get(name) or {}
            out.append({'name': name, 'sponsor': d.get('sponsor', ''), 'per_game': d.get('per_game', 0), 'dates': d.get('dates', ''), 'off': d.get('off', False), 'missing': False,
                        'measured': bool(self._lengths[stamp]), 'seconds': self._lengths[stamp] or d.get('seconds', 0)})
        for name, d in self.data['ads'].items():
            if name not in files and d.get('per_game') and not d.get('off'):
                out.append({'name': name, 'sponsor': d.get('sponsor', ''), 'per_game': d['per_game'], 'dates': d.get('dates', ''), 'off': False, 'missing': True, 'measured': True, 'seconds': 0})
        return out

    def sold(self, day):
        """Everything meant to run on a day, with a video or not."""
        return [a for a in self.all() if not a['off'] and runs_on(a['dates'], day)]

    def ready(self, day):
        return [a for a in self.sold(day) if a['seconds']]

    def save(self, name, given):
        if name not in {a['name'] for a in self.all()}:
            raise ValueError('That video is not in the folder any more')
        with self._lock:
            ad = dict(self.data['ads'].get(name) or {})
            if 'sponsor' in given:
                ad['sponsor'] = ' '.join(str(given['sponsor'] or '').split())[:60]
            for key, most in (('per_game', 20), ('seconds', 600)):
                if key in given:
                    if not re.fullmatch(r'\d{0,3}', str(given[key] or '')) or int(given[key] or 0) > most:
                        raise ValueError(f'Use a whole number up to {most}')
                    ad[key] = int(given[key] or 0)
            if 'dates' in given:
                dates = ' '.join(str(given['dates'] or '').split())[:300]
                runs_on(dates, '2027-01-01')            # says so if it can't be understood
                ad['dates'] = dates
            if 'off' in given:
                ad['off'] = bool(given['off'])
            self.data['ads'][name] = ad
            disk.write(self.path, self.data, indent=1)

    def settings(self, given):
        with self._lock:
            new = dict(self.data)
            if 'folder' in given:
                new['folder'] = str(given['folder'] or '').strip().strip('"')
                if new['folder'] and not os.path.isdir(new['folder']):
                    raise ValueError('That folder is not on this PC')
            for key in ('longest', 'pre'):
                if key in given:
                    if not re.fullmatch(r'\d{2,3}', str(given[key])) or not 15 <= int(given[key]) <= 600:
                        raise ValueError('A break can be 15 to 600 seconds')
                    new[key] = int(given[key])
            if 'read' in given:
                if not re.fullmatch(r'\d{1,2}', str(given['read'])) or int(given['read']) > 60:
                    raise ValueError('An ad read can be 0 to 60 seconds')
                new['read'] = int(given['read'])
            if 'input' in given:
                new['input'] = str(given['input'] or '').strip()[:100]
            for key in ('on', 'roll'):
                if key in given:
                    new[key] = bool(given[key])
            disk.write(self.path, new, indent=1)
            self.data = new

    def skip(self, n, on):
        """Half innings that never have a break, in every game."""
        with self._lock:
            self.data['skip'] = sorted({*self.data['skip'], n} if on else {*self.data['skip']} - {n})
            disk.write(self.path, self.data, indent=1)

    def edits(self, game):
        kept = self.data['edits']
        return {int(n): names for n, names in kept.get('breaks', {}).items()} if kept.get('game') == game else {}

    def edit(self, game, n, names):
        """Set a break's ads by hand. None puts it back to automatic."""
        with self._lock:
            breaks = self.edits(game)
            if names is None:
                breaks.pop(n, None)
            else:
                known = {a['name'] for a in self.all()}
                breaks[n] = [x for x in names if x in known][:20]
            self.data['edits'] = {'game': game, 'breaks': {str(k): v for k, v in breaks.items()}}
            disk.write(self.path, self.data, indent=1)

    def length(self, path):
        """Seconds long, or 0 if it can't be told."""
        with self._lock:
            known = self.data['ads'].get(re.split(r'[\\/]', path)[-1]) or {}
            try:
                stamp = (path, os.path.getmtime(path), os.path.getsize(path))
            except OSError:
                return known.get('seconds', 0)
            if stamp not in self._lengths:
                self._lengths[stamp] = seconds_of(path)
            return self._lengths[stamp] or known.get('seconds', 0)

    def read(self, given):
        """Change what the announcers read: an inning sponsor's name and words, or a read of its own."""
        clean = {k: ' '.join(str(given[k] or '').split())[:size] for k, size in (('name', 60), ('words', 600)) if k in given}
        with self._lock:
            words, reads = copy.deepcopy(self.data['words']), copy.deepcopy(self.data['reads'])
            if 'inning' in given:
                words[str(given['inning'])[:5]] = {'name': '', 'words': '', **words.get(str(given['inning'])[:5], {}), **clean}
            elif given.get('add'):
                if len(reads) >= 30:
                    raise ValueError('That is as many as fit')
                reads.append({'id': uuid.uuid4().hex[:8], 'n': 0, 'name': '', 'words': ''})
            else:
                one = next((r for r in reads if r['id'] == given.get('id')), None)
                if not one:
                    raise ValueError('That ad read was removed')
                if given.get('remove'):
                    reads.remove(one)
                else:
                    if 'n' in given:
                        if not isinstance(given['n'], int) or not PRE <= given['n'] <= NINTH:
                            raise ValueError('Choose when it is read')
                        one['n'] = given['n']
                    one.update(clean)
            self.data.update(words=words, reads=reads)
            disk.write(self.path, self.data, indent=1)

    def plays(self, game):
        with self._lock:
            return [p for p in (*self.report['plays'], *self._practice) if p['game'] == game]

    def watch(self, now_playing, game, n, now=None):
        """vMix was just asked. game is {id, day, away, home, practice}. An ad counts while its List is on air."""
        now = now or time.time()
        with self._lock:
            up, v = self._up, now_playing
            on = bool(v and v['on_air'] and v['name'])
            if up:
                same = on and v['index'] == up['index'] and v['name'] == up['name'] and v['position'] >= up['position'] - .5
                if same:
                    up.update(seen=now, position=v['position'], seconds=v['seconds'] or up['seconds'])
                if not same or not v['running'] and up['seconds'] and up['position'] >= up['seconds'] - FULL:
                    self._close(now)
            if not self._up and on and v['running'] and v['position'] < max(v['seconds'] - FULL, 1):
                self._up = {'game': game, 'break': n, 'at': now, 'seen': now, 'index': v['index'], 'name': v['name'], 'position': v['position'], 'seconds': v['seconds']}

    def _close(self, now):
        up, self._up = self._up, None
        # vMix may have been slow to answer, so an ad that had time to finish since it was last seen did
        full = bool(up['seconds']) and (up['position'] >= up['seconds'] - FULL or up['position'] + now - up['seen'] >= up['seconds'] - .5)
        if not full and up['position'] < SLIP:
            return
        g = up['game']
        play = {'game': g['id'], 'day': g['day'], 'teams': f"{g['away']} at {g['home']}", 'break': up['break'], 'at': round(up['at']), 'name': up['name'],
                'sponsor': (self.data['ads'].get(up['name']) or {}).get('sponsor', ''), 'seconds': round(up['seconds'] if full else up['position'], 1), 'full': full}
        if g['practice']:
            self._practice.append(play)
            return
        self.report['plays'].append(play)
        disk.save(self.log, self.report, indent=1)

    def busy(self):
        return self._up is not None

    def totals(self, year=''):
        """({year: ...} seen, [{name, full, cut, seconds, games}]) for the ads with a sponsor's name."""
        with self._lock:
            plays = [dict(p) for p in self.report['plays']]
        found = {}
        for p in plays:
            # The name as it is now, so a sponsor typed in later still counts
            sponsor = (self.data['ads'].get(p['name']) or {}).get('sponsor') or p['sponsor']
            if not sponsor or not p['day'].startswith(year):
                continue
            s = found.setdefault(sponsor.lower(), {'name': sponsor, 'full': 0, 'cut': 0, 'seconds': 0, 'games': {}})
            for total in (s, s['games'].setdefault((p['day'], p['teams']), {'day': p['day'], 'teams': p['teams'], 'full': 0, 'cut': 0, 'seconds': 0})):
                total['full' if p['full'] else 'cut'] += 1
                total['seconds'] += p['seconds'] if p['full'] else 0
        for s in found.values():
            s['games'] = list(s['games'].values())
        return sorted({p['day'][:4] for p in plays}, reverse=True), list(found.values())
