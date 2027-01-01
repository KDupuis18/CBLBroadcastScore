"""What someone typed about a player on the Teams tab. It goes over what the CBL has, and a blank goes back to the CBL's."""
import os
import re
from datetime import date

import cbl_feed
import disk
import people

THIS_SEASON = ('number', 'position', 'status')        # these start over each season. The rest is about the person
LINE = {'bats': 'bats', 'throws': 'throws', 'height': 'height', 'weight': 'weight', 'birthdate': 'birthdate', 'hometown': 'birthplace', 'college': 'college'}
FIELDS = (*THIS_SEASON, *LINE)
ON, OFF = 'active', 'off'


def _born(text):
    try:
        born = date.fromisoformat(text)
    except ValueError:
        born = None
    if not born or not 1930 < born.year <= date.today().year - 10:
        raise ValueError('Check the birthday')
    return born.isoformat()


def _tidy(field, value):
    """One typed detail the way it is kept. Raises ValueError with what to do when it can't be used."""
    text = ' '.join(str(value or '').split())
    if not text:
        return ''
    if field == 'number':
        if not re.fullmatch(r'\d{1,3}', text):
            raise ValueError('A jersey number is up to three digits')
        return text
    if field == 'position':
        if not re.fullmatch(r'[A-Za-z0-9]{1,4}([/,] ?[A-Za-z0-9]{1,4}){0,3}', text):
            raise ValueError('Type a position such as SS, P or 1B/OF')
        return text.upper()
    if field in ('bats', 'throws', 'status'):
        allowed = {'bats': ('L', 'R', 'S'), 'throws': ('L', 'R', 'S'), 'status': (ON, OFF)}[field]
        if text not in allowed:
            raise ValueError('Choose one from the list')
        return text
    if field == 'height':
        tall = people.height(text)
        if not tall:
            raise ValueError('Type a height such as 6-2')
        return tall
    if field == 'weight':
        heavy = people.weight(text)
        if not heavy:
            raise ValueError('Type a weight in pounds, such as 195')
        return heavy.split()[0]
    return _born(text) if field == 'birthdate' else text[:60]


class Edits:
    def __init__(self, folder):
        self.path = os.path.join(folder, 'roster_edits.json')
        found = disk.read(self.path)
        self.all = {team: {k: p for k, p in players.items() if isinstance(p, dict) and p.get('name')}
                    for team, players in (found if isinstance(found, dict) else {}).items() if isinstance(players, dict)}

    def team(self, team, season):
        """{career name: what was typed} for one team. A number, position or place on the team from another season is left out."""
        return {k: p if p.get('season') == season else {f: v for f, v in p.items() if f not in THIS_SEASON} for k, p in self.all.get(team, {}).items()}

    def of(self, team, name, season):
        mine = self.team(team, season) if team else {}
        return mine.get(cbl_feed.match_name(name, mine)) or {}

    def line(self, name, team):
        """What was typed about the person, named as the CBL's list names it. Someone who changed teams keeps theirs."""
        table = self.all.get(team) or {}
        found = [p for t in ([table] if cbl_feed.match_name(name, table) in table else self.all.values()) if (p := t.get(cbl_feed.match_name(name, t)))]
        out = {row: found[0][field] for field, row in LINE.items() if found[0].get(field)} if len(found) == 1 else {}
        return {**out, 'home_state_province': '', 'home_country': ''} if 'birthplace' in out else out

    def check(self, changes):
        return {f: _tidy(f, v) for f, v in changes.items() if f in FIELDS}

    def keep(self, team, name, season, changes):
        """changes: {field: value}, already checked, and a blank goes back to the CBL's."""
        key = cbl_feed.career_name(name)
        if not team or not key:
            raise ValueError('Which player?')
        mine = self.team(team, season)
        key = cbl_feed.match_name(name, mine) if cbl_feed.match_name(name, mine) in mine else key
        kept = {**mine.get(key, {'name': name}), **changes}
        kept = {f: v for f, v in kept.items() if f in ('name', *FIELDS) and v}
        players = {k: p for k, p in self.all.get(team, {}).items() if k != key}
        if len(kept) > 1:
            players[key] = {**kept, 'season': season}
        every = {**{t: p for t, p in self.all.items() if t != team}, **({team: players} if players else {})}
        disk.write(self.path, every)
        self.all = every
