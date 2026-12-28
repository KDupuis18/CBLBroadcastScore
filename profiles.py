"""The player pop-up on the commentators' screen: how to say the name, where they are from, awards and recent games."""
import json
import os
from datetime import date

import cbl_feed
import people
from live_stats import plain

HANDS = {'L': 'Left', 'R': 'Right', 'S': 'Switch'}


class Names:
    """How names are said, as typed on this PC. These win over the CBL's."""
    def __init__(self, folder):
        self.path = os.path.join(folder, 'pronunciations.json')
        try:
            with open(self.path, encoding='utf-8') as f:
                self.own = {str(k): str(v) for k, v in json.load(f).items()}
        except (OSError, ValueError, AttributeError):
            self.own = {}

    def say(self, name, text, write):
        """Keep how a name is said, or go back to the CBL's when it is blank."""
        key, text = cbl_feed.career_name(name), ' '.join(str(text or '').split())[:60]
        if not key:
            raise ValueError('Which player?')
        own = {k: v for k, v in self.own.items() if k != key}
        if text:
            own[key] = text
        write(self.path, own)
        self.own = own

    def said(self, name, team):
        """How to say it, or '' when it is said the way it is spelled. Only the names that need it are given."""
        own = self.own.get(cbl_feed.career_name(name))
        text = own or people.row(name, team).get('pronunciation') or ''
        said, spelled = text.split(), name.split()
        if own or len(said) != len(spelled):
            return '' if plain(text) == plain(name) else text
        return ' '.join(a for a, b in zip(said, spelled) if plain(a) != plain(b))


def _awards(awards):
    def years(rows, name):
        return name, sorted({r if isinstance(r, int) else r.get('year') or 0 for r in rows}, reverse=True)
    awards = {k: v for k, v in (awards or {}).items() if isinstance(v, list)}
    mvp = [r for r in awards.get('mvp', []) if isinstance(r, dict)]
    found = [years([r for r in mvp if r.get('type') != 'playoff'], 'MVP'), years([r for r in mvp if r.get('type') == 'playoff'], 'Playoff MVP'),
             years(awards.get('rookie', []), 'Rookie of the Year'), years(awards.get('allCBL', []), 'All-CBL'),
             years(awards.get('goldGlove', []), 'Gold Glove'), years(awards.get('allStar', []), 'All-Star')]
    return ', '.join(f"{name} {', '.join(map(str, y))}" for name, y in found if y)


def facts(row, page, today=None):
    """[[label, text]] about the player, from the CBL's list and their own page. Whatever is blank there is left out."""
    more, today = (page or {}).get('player') or {}, today or date.today()
    age = ''
    try:
        born = date.fromisoformat((row.get('birthdate') or '')[:10])
        age = str(today.year - born.year - ((today.month, today.day) < (born.month, born.day)))
        if (today.month, today.day) == (born.month, born.day):
            age += ', birthday today'
    except ValueError:
        pass
    size = ', '.join(x for x in (people.height(row.get('height')), people.weight(row.get('weight'))) if x)
    rows = [('Bats', HANDS.get(row.get('bats'))), ('Throws', HANDS.get(row.get('throws'))), ('Age', age), ('From', people.hometown(row)), ('Size', size),
            ('College', row.get('college')), ('Drafted', more.get('draftInformation')), ('Majors', more.get('mlbExperience')), ('Minors', more.get('milbExperience')),
            ('Awards', _awards((page or {}).get('awards'))), ('Notes', more.get('bio'))]
    return [[label, str(text).strip()] for label, text in rows if text]


def _add(games, key):
    return sum(int(g.get(key) or 0) for g in games)


def _outs(games):
    return sum(cbl_feed.outs_from_ip(float(g.get('inningsPitched') or 0)) for g in games)


def log(page, kind, today=None):
    """(year, that season's games with the latest first), not counting today. The CBL gives the latest season only."""
    rows = (((page or {}).get('gameLogs') or {}).get(kind)) or []
    today = (today or date.today()).isoformat()
    rows = sorted((g for g in rows if (g.get('gameDate') or '9') < today), key=lambda g: g['gameDate'], reverse=True)
    year = rows[0]['gameDate'][:4] if rows else ''
    return year, [g for g in rows if g['gameDate'][:4] == year]


def add_up(rows, kind):
    """{pick: value} for some games together, with the same picks as a season."""
    n = lambda key: _add(rows, key)
    share = lambda top, under: f'{top / under:.3f}'.removeprefix('0') if under else '.000'
    if kind == 'pitching':
        outs = _outs(rows)
        return {'G': len(rows), 'IP': cbl_feed.ip_from_outs(outs), 'ERA': f"{27 * n('earnedRuns') / outs:.2f}" if outs else None,
                'WHIP': f"{3 * (n('hitsAllowed') + n('walks')) / outs:.2f}" if outs else None,
                'K': n('strikeouts'), 'BB': n('walks'), 'H': n('hitsAllowed'), 'R': n('runsAllowed')}
    ab, h, bb, hbp = n('atBats'), n('hits'), n('walks'), n('hitByPitch')
    bases, up = h + n('doubles') + 2 * n('triples') + 3 * n('homeRuns'), ab + bb + hbp + n('sacrificeFlies')
    on = (h + bb + hbp) / up if up else 0
    return {'G': len(rows), 'AB': ab, 'H': h, 'H-AB': f'{h}-{ab}', 'AVG': share(h, ab), 'OBP': share(h + bb + hbp, up), 'SLG': share(bases, ab),
            'OPS': share(on + (bases / ab if ab else 0), 1), 'HR': n('homeRuns'), 'RBI': n('rbi'), 'R': n('runs'), '2B': n('doubles'), '3B': n('triples'),
            'SB': n('stolenBases'), 'BB': bb, 'K': n('strikeouts')}


def games(page, kind, opponent, today=None):
    """{last: the latest five games, against: how they've done against this opponent, streak}, not counting today."""
    year, rows = log(page, kind, today)
    if not rows:
        return {'year': '', 'last': [], 'against': '', 'streak': ''}
    keys = (('inningsPitched', 'hitsAllowed', 'runsAllowed', 'earnedRuns', 'walks', 'strikeouts') if kind == 'pitching' else
            ('atBats', 'runs', 'hits', 'homeRuns', 'rbi', 'walks', 'strikeouts'))
    last = [{'day': g['gameDate'], 'with': ('vs ' if g.get('isHomeTeam') else 'at ') + (g.get('opponentName') or ''), 'result': g.get('decision') or '',
             'line': [g.get(k) or 0 for k in keys]} for g in rows[:5]]
    met = [g for g in rows if g.get('competitionPhase') != 'playoffs' and opponent and plain(g.get('opponentName')) == plain(opponent)]
    against, streak = '', ''
    if met and kind == 'pitching':
        outs = _outs(met)
        against = f"{cbl_feed.ip_from_outs(outs)} IP, {_add(met, 'earnedRuns')} ER, {_add(met, 'strikeouts')} K, {_add(met, 'walks')} BB"
    elif met:
        ab, h, hr = _add(met, 'atBats'), _add(met, 'hits'), _add(met, 'homeRuns')
        against = f"{h}-for-{ab}{f' ({h / ab:.3f})'.replace('0.', '.') if ab else ''}, {hr} HR, {_add(met, 'rbi')} RBI"
    if met:
        against += f" in {len(met)} game{'' if len(met) == 1 else 's'}"
    if kind == 'batting':
        run = 0
        for g in rows:
            if g.get('hits'):
                run += 1
            elif g.get('atBats'):
                break
        streak = f'{run} games in a row with a hit' if run > 2 else ''
    return {'year': year, 'last': last, 'against': against, 'streak': streak}
