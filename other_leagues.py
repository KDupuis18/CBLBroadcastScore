"""What players did before the CBL, or while they were away from it, as typed on this PC. It never counts toward CBL totals,
records or milestones. Also which returning names are the same person after a long gap."""
import os
from datetime import date

import cbl_feed
import disk

PICKS = {'bat': ('AVG', 'HR', 'RBI', 'OPS', 'OBP', 'SLG', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G'),
         'pitch': ('ERA', 'W-L', 'K', 'IP', 'WHIP', 'BB', 'G', 'GS', 'SV')}
MOST = 4


def _text(value, most):
    return ' '.join(str(value if value is not None else '').split())[:most]


def _line(role, team, year, stats):
    """One player's line, checked. None when it is all blank."""
    team, stats = _text(team, 40), [(str(s[0]), _text(s[1], 8)) for s in stats or [] if isinstance(s, (list, tuple)) and len(s) == 2]
    stats = [(k, v.removeprefix('0') if k in ('AVG', 'OBP', 'SLG', 'OPS') and v.startswith('0.') else v) for k, v in stats if v]
    if not team and not stats:
        return None
    if not team:
        raise ValueError('Type the team or league they played in')
    if not stats:
        raise ValueError('Type at least one stat')
    if len(stats) > MOST or len({k for k, _ in stats}) < len(stats):
        raise ValueError(f'Up to {MOST} different stats')
    if any(k not in PICKS[role] for k, _ in stats):
        raise ValueError('Those stats are not available here')
    try:
        year = int(year)
    except (TypeError, ValueError):
        year = 0
    if not 1950 <= year <= date.today().year + 1:
        raise ValueError('Type the year they played there, such as 2026')
    return {'team': team, 'year': year, 'stats': [list(s) for s in stats]}


class OtherLeagues:
    def __init__(self, folder):
        self.path = os.path.join(folder, 'other_leagues.json')
        saved = disk.read(self.path)
        saved = saved if isinstance(saved, dict) else {}
        self.lines, self.same = {'bat': {}, 'pitch': {}}, {str(n) for n in saved.get('same') or []} if isinstance(saved.get('same'), list) else set()
        for role, lines in self.lines.items():
            for name, line in (saved[role] if isinstance(saved.get(role), dict) else {}).items():
                try:
                    lines[name] = _line(role, line['team'], line['year'], line['stats'])
                except (ValueError, KeyError, TypeError):
                    continue                    # a damaged one is left out, and the rest still work

    def _save(self, lines, same):
        disk.write(self.path, {**lines, 'same': sorted(same)}, indent=1)
        self.lines, self.same = lines, same

    def keep(self, name, role, team, year, stats):
        """Save a player's line. All blank removes it."""
        key = cbl_feed.career_name(name)
        if not key:
            raise ValueError('Which player?')
        if role not in PICKS:
            raise ValueError('Choose batting or pitching')
        line, rest = _line(role, team, year, stats), {k: v for k, v in self.lines[role].items() if k != key}
        self._save({**self.lines, role: {**rest, key: line} if line else rest}, self.same)

    def same_person(self, name, yes):
        key = cbl_feed.career_name(name)
        if not key:
            raise ValueError('Which player?')
        self._save(self.lines, self.same | {key} if yes else self.same - {key})

    def line(self, name, role):
        """{'team', 'year', 'stats': [[pick, value]]}, or None."""
        found = self.lines.get(role, {})
        return found.get(cbl_feed.match_name(name, found))

    def join(self, players, this_year):
        """The CBL's seasons by player, with a name that comes back after a long gap kept as someone new unless it was said to be the same person."""
        out = {}
        for name, p in players.items():
            years, before = p['years'], p.get('before', {})
            if name in self.same:
                years = {**before, **years}
            elif this_year - max(years) >= cbl_feed.LONG_GAP:
                years = {}
            if years:
                out[name] = {**p, 'years': years}
        return out

    def earlier(self, name, players, this_year):
        """The seasons that are only this player's if they are the same person."""
        p = players.get(cbl_feed.match_name(name, players)) or {'years': {}}
        years = {**p.get('before', {}), **({y: t for y, t in p['years'].items() if this_year - max(p['years']) >= cbl_feed.LONG_GAP})}
        return sorted(years)


def label(line):
    """'Western University, 2026'"""
    return f"{line['team']}, {line['year']}"


def sentence(line):
    return f"{label(line)}: " + ', '.join(f'{v} {k}' for k, v in line['stats'])
