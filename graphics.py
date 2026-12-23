"""Saved slab graphics: which player or team, and what each line shows.

A preset holds the choices, not the numbers, so recalling one always shows the latest stats.
"""
import copy
import json
import os
import shutil
import threading
import uuid

LINES = 3
STATS_PER_LINE = 3
FOLLOW = {'player': ('@batter', '@pitcher'), 'team': ('@home', '@away')}

# What can be picked, as {pick: the wording on the graphic}
_BAT = {k: k for k in ('AVG', 'HR', 'RBI', 'OPS', 'OBP', 'SLG', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G')}
_ARM = {'W-L': 'W-L', 'ERA': 'ERA', 'WHIP': 'WHIP', 'K': 'K', 'BB': 'BB', 'IP': 'IP', 'G': 'G', 'GS': 'GS', 'SV': 'SV'}
_TEAM = {'Record': 'W-L', 'Pct': 'PCT', 'Place': 'PLACE', 'GB': 'GB', 'Streak': 'STREAK', 'Last 10': 'LAST 10', 'Home': 'HOME',
         'Away': 'AWAY', 'Runs': 'RUNS', 'Runs allowed': 'RUNS ALLOWED', 'Run diff': 'RUN DIFF', 'AVG': 'AVG', 'OPS': 'OPS',
         'HR': 'HR', 'SB': 'SB', 'ERA': 'ERA', 'WHIP': 'WHIP', 'Pitching K': 'K', 'Errors': 'ERRORS', 'Fielding %': 'FLD%'}
CATALOG = {
    'bat': {'season': _BAT, 'last_season': _BAT,
            'career': {k: k for k in ('AVG', 'HR', 'RBI', 'H', '2B', '3B', 'R', 'SB', 'AB', 'G')},
            'today': {'H-AB': '', **{k: k for k in ('HR', 'RBI', 'R', '2B', '3B', 'SB', 'BB', 'K')}}},
    'pitch': {'season': _ARM, 'last_season': _ARM, 'career': {k: _ARM[k] for k in ('W-L', 'ERA', 'K', 'BB', 'IP', 'GS')},
              'today': {'IP': 'IP', 'K': 'K', 'BB': 'BB', 'H': 'H', 'R': 'R', 'Pitches': 'PITCHES', 'Strikes': 'STRIKES'}},
    'team': {'season': _TEAM, 'last_season': _TEAM, 'today': {'R': 'R', 'H': 'H', 'E': 'E'}},
}


# Follows the game, so it does both starters and every pitching change
READY_MADE = {'id': 'pitcher', 'name': 'Pitcher on the mound', 'slab': {
    'type': 'player', 'name': '@pitcher', 'lines': [{'kind': 'stats', 'source': 'season', 'stats': ['ERA', 'W-L', 'K']}]}}


def _text(value, limit=80):
    return ' '.join(str(value or '').split())[:limit]


def clean(spec):
    """A slab with only the parts we know. Raises ValueError with a message for the operator."""
    spec = spec if isinstance(spec, dict) else {}
    kind = spec.get('type')
    if kind not in FOLLOW:
        raise ValueError('Choose a player or a team')
    out = {'type': kind, 'team': _text(spec.get('team')), 'header': _text(spec.get('header'))}
    if kind == 'player':
        name = _text(spec.get('name'))
        if not name:
            raise ValueError('Choose a player')
        if name.startswith('@') and name not in FOLLOW['player']:
            raise ValueError('Choose a player')
        role = {'@batter': 'bat', '@pitcher': 'pitch'}.get(name, spec.get('role'))
        if role not in ('bat', 'pitch'):
            raise ValueError('Choose batting or pitching stats')
        out.update(name=name, role=role, number=_text(spec.get('number'), 4), position=_text(spec.get('position'), 6))
        if name.startswith('@'):
            out.update(team='', number='', position='')
    else:
        role = 'team'
        if not out['team'] or out['team'].startswith('@') and out['team'] not in FOLLOW['team']:
            raise ValueError('Choose a team')
    lines = spec.get('lines') if isinstance(spec.get('lines'), list) else []
    out['lines'] = []
    for line in (lines + [{}] * LINES)[:LINES]:
        line = line if isinstance(line, dict) else {}
        if line.get('kind') == 'text':
            out['lines'].append({'kind': 'text', 'text': _text(line.get('text'))})
            continue
        source = line.get('source') or 'season'
        if source not in CATALOG[role]:
            raise ValueError('Those stats are not available here')
        stats = line.get('stats') if isinstance(line.get('stats'), list) else []
        if len(stats) > STATS_PER_LINE or any(s not in CATALOG[role][source] for s in stats):
            raise ValueError(f'Pick up to {STATS_PER_LINE} stats for each line')
        out['lines'].append({'kind': 'stats', 'source': source, 'stats': list(dict.fromkeys(stats))})
    return out


def role_of(spec):
    return 'team' if spec['type'] == 'team' else spec['role']


class Presets:
    """The saved slabs and the one on now, kept in a file so both survive a restart."""
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self.on_air = False         # never saved: a restart must not put a graphic up by itself
        self._data = {'presets': [{**READY_MADE, 'slab': clean(READY_MADE['slab'])}], 'live': None, 'sponsor': 'player-lower-third',
                      'ready_made': True}
        try:
            with open(path, encoding='utf-8') as f:
                saved = json.load(f)
        except OSError:
            return
        except ValueError:
            # Keep the unreadable file rather than overwriting it on the next save
            shutil.copyfile(path, path + '.unreadable')
            print(f'[Graphics] {path} could not be read; copied to {path}.unreadable')
            return
        if saved.get('ready_made') or any(_text(p.get('name')).lower() == READY_MADE['name'].lower() for p in saved.get('presets') or []):
            self._data['presets'] = []
        self._data['sponsor'] = str(saved.get('sponsor', self._data['sponsor']))
        for p in saved.get('presets') or []:
            try:
                self._data['presets'].append({'id': str(p['id']), 'name': _text(p['name']), 'slab': clean(p['slab'])})
            except (KeyError, TypeError, ValueError):
                print('[Graphics] Skipped a preset that could not be read')
        try:
            live = saved.get('live')
            self._data['live'] = {'preset': str(live.get('preset') or ''), 'slab': clean(live['slab'])} if live else None
        except (AttributeError, KeyError, ValueError):
            pass

    def _write(self):
        part = self.path + '.part'
        with open(part, 'w', encoding='utf-8') as f:
            json.dump(self._data, f, indent=1)
        os.replace(part, self.path)

    def all(self):
        with self._lock:
            return copy.deepcopy(self._data)

    def live(self):
        with self._lock:
            return copy.deepcopy(self._data['live'])

    def save(self, name, slab, preset_id=''):
        name, slab = _text(name, 40), clean(slab)
        if not name:
            raise ValueError('Give the preset a name')
        with self._lock:
            if any(p['name'].lower() == name.lower() and p['id'] != preset_id for p in self._data['presets']):
                raise ValueError(f'There is already a preset called {name}')
            found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
            if preset_id and not found:
                raise ValueError('That preset was deleted. Save it as a new one.')
            if found:
                found.update(name=name, slab=slab)
            else:
                found = {'id': uuid.uuid4().hex[:8], 'name': name, 'slab': slab}
                self._data['presets'].append(found)
            self._write()
            return dict(found)

    def delete(self, preset_id):
        with self._lock:
            kept = [p for p in self._data['presets'] if p['id'] != preset_id]
            gone = len(kept) < len(self._data['presets'])
            self._data['presets'] = kept
            self._write()
            return gone

    def show(self, preset_id='', slab=None):
        """Put a preset, or an unsaved slab, on. Neither clears it."""
        with self._lock:
            if preset_id:
                found = next((p for p in self._data['presets'] if p['id'] == preset_id), None)
                if not found:
                    raise ValueError('That preset was deleted')
                slab = found['slab']
            self._data['live'] = {'preset': preset_id, 'slab': clean(slab)} if slab else None
            self.on_air = self.on_air and bool(slab)
            self._write()

    def find(self, wanted):
        """The id of a preset, from its id or its name."""
        with self._lock:
            for key in ('id', 'name'):
                for p in self._data['presets']:
                    if p[key].lower() == wanted.strip().lower():
                        return p['id']
        raise ValueError(f'There is no preset called {_text(wanted, 40)}')

    def set_sponsor(self, slot_id):
        with self._lock:
            self._data['sponsor'] = _text(slot_id)
            self._write()
