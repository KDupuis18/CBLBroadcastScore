"""Reads the CBL stats API: current season, team rosters, today's games and the
live box score.

The live feed also carries the count, outs, score and runners. They are ignored
here on purpose: those stay under the operator's control.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

from live_stats import plain

API = 'https://cbl.ca/api/stats-api'
POSITIONS = {'P', 'C', '1B', '2B', '3B', 'SS', 'IF', 'INF', 'OF', 'LF', 'CF', 'RF',
             'DH', 'PH', 'PR', 'U', 'UT', 'UTL', 'UTIL'}      # the rest are staff
HOW_OUT = {'ground_out': 'GO', 'bunt_out': 'GO', 'fly_out': 'FO', 'pop_out': 'FO', 'line_out': 'FO',
           'double_play': 'GIDP', 'fielders_choice': 'FC', 'error': 'ROE',
           'reached_on_error': 'ROE'}

NOT_OPEN = ('scheduled', 'postponed', 'cancelled')
UMPIRES = {'home': 'homePlate', 'first': 'firstBase', 'second': 'secondBase', 'third': 'thirdBase'}


class FeedError(Exception):
    """The message is shown to the operator."""


def _get(path, timeout=10, **params):
    try:
        resp = requests.get(f'{API}/{path}', params=params, timeout=timeout)
        reply = resp.json() if resp.ok else None
        if isinstance(reply, dict):
            return reply
        problem = 'unreadable reply' if resp.ok else f'error {resp.status_code}'
    except ValueError:                              # before RequestException, which requests also counts this one as
        problem = 'unreadable reply'
    except requests.RequestException:
        problem = 'no connection'
    raise FeedError(f'The CBL stats feed is not answering ({problem})')


def league(path, key, **params):
    """A list from the feed: the day's games, final scores, live games or the standings."""
    reply = _get(path, **params)
    rows = reply.get(key) if isinstance(reply, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def current_season():
    """The season the league is on now, such as '2027 Summer'."""
    return _get('seasons', timeout=5).get('currentSeason') or ''


def outs_from_ip(innings):
    """Outs in an innings-pitched value, where 85.2 means 85 innings and two outs."""
    whole, _, part = str(innings or 0).partition('.')
    return int(whole or 0) * 3 + int((part or '0')[0])


def ip_from_outs(outs):
    return f'{outs // 3}.{outs % 3}'


def combine_trades(rows):
    """A traded player has one row per team. Give every one of those rows the season total."""
    by_name = {}
    for row in rows:
        by_name.setdefault(plain(row.get('fullName')), []).append(row)
    out = []
    for row in rows:
        same = by_name[plain(row.get('fullName'))]
        out.append(row if len(same) == 1 or not row.get('fullName') else {**row, **_season_total(same)})
    return out


def _season_total(rows):
    def total(key):
        return sum(r.get(key) or 0 for r in rows)
    keys = {k for r in rows for k, v in r.items() if isinstance(v, int) and not isinstance(v, bool)}
    keys -= {'jerseyNumber', 'number', 'birthYear', 'weight'}
    out = {k: total(k) for k in keys}
    if any(r.get('inningsPitched') is not None for r in rows):
        outs = sum(outs_from_ip(r.get('inningsPitched')) for r in rows)
        out['inningsPitched'] = float(ip_from_outs(outs))
        out['era'] = round(27 * total('earnedRuns') / outs, 2) if outs else 0
        out['whip'] = round(3 * (total('walksAllowed') + total('hitsAllowed')) / outs, 2) if outs else 0
    elif any(r.get('atBats') is not None for r in rows):
        def hbp(r):
            return r.get('hitByPitch') or (r.get('advancedBatting') or {}).get('hitByPitch') or 0
        ab, hits = total('atBats'), total('hits')
        on_base = hits + total('walks') + sum(map(hbp, rows))
        times_up = on_base - hits + ab + total('sacrificeFlies')
        bases = hits + total('doubles') + 2 * total('triples') + 3 * total('homeRuns')
        obp = on_base / times_up if times_up else 0
        slg = bases / ab if ab else 0
        out.update(hitByPitch=sum(map(hbp, rows)), battingAvg=round(hits / ab, 3) if ab else 0,
                   obp=round(obp, 3), slg=round(slg, 3), ops=round(obp + slg, 3))
    return out


CAREER_COLUMNS = {
    'batting': {'career_games': 'games', 'career_ab': 'atBats', 'career_runs': 'runs', 'career_h': 'hits',
                'career_2b': 'doubles', 'career_3b': 'triples', 'career_hr': 'homeRuns', 'career_rbi': 'rbi',
                'career_sb': 'stolenBases'},
    'pitching': {'career_k': 'strikeoutsPitching', 'career_p_games': 'games', 'career_gs': 'gamesStarted',
                 'career_w': 'wins', 'career_l': 'losses', 'career_bb': 'walksAllowed',
                 'career_h_allowed': 'hitsAllowed', 'career_er': 'earnedRuns'}}


FIRST_SEASON = 2010         # the CBL's list of seasons starts later, but its stats go back to here
NO_SEASON = (2020,)
LONG_GAP = 9                # a name coming back after this many years is taken as someone else
# The same player, spelled differently from one season to the next
SPELLINGS = {'garret takamatsu': 'garrett takamatsu', 'frankin torres': 'franklin torres', 'nic burdett': 'nick burdett',
             'jonathan solazzo': 'johnathan solazzo', 'ca bouillere howard': 'casey bouillere howard',
             'andy groening': 'andrew groening', 'charlie bowman': 'charles bowman', 'colbey klepper': 'colby klepper',
             'sebastian kahn': 'sebastian khan', 'sebatian khan': 'sebastian khan', 'cam bauer jr': 'cam bauer',
             'joshua tibbits': 'josh tibbits'}
_old_seasons = {}           # (kind, year) -> rows. Seasons the CBL no longer lists don't change


def career_name(name):
    """The name career totals are kept under."""
    name = plain(name)
    return SPELLINGS.get(name, name)


def mend_name(name):
    """The CBL's older files lost the T from the front of last names: "Kyle homas"."""
    name = (name or '').strip()
    first, _, last = name.rpartition(' ')
    return f'{first} T{last}' if first and last.isalpha() and last.islower() else name


def match_name(name, table):
    """This player's key in a table kept by career name, or None. A short first name ("J. Smith", "Josh"
    for "Joshua") is accepted when only one player fits; anyone else with the surname is a different person."""
    name = career_name(name)
    if not name or name in table:
        return name or None
    first, _, last = name.rpartition(' ')
    fits = [n for n in table if n.rpartition(' ')[2] == last and (n.startswith(first) or first.startswith(n.rpartition(' ')[0]))]
    return fits[0] if len(fits) == 1 else None


def player_profile(player_id):
    """Everything the CBL has on one player."""
    reply = _get(f'players/{player_id}', timeout=20)
    if not isinstance(reply, dict) or not isinstance(reply.get('player'), dict):
        raise FeedError('The CBL has no page for that player')
    return reply


def game_file(game_id):
    """One game's whole record. It names the scorekeeper, so only sums made from it are ever kept."""
    reply = _get('feed/public-gameday', timeout=30, publicGameId=game_id)
    if not isinstance(reply, dict):
        raise FeedError('The CBL has no record of that game')
    return reply


def _season_rows(kind, year, listed):
    if (kind, year) in _old_seasons:
        return _old_seasons[kind, year]
    reply = _get(f'stats/{kind}', timeout=20, season=listed.get(year, f'{year} Summer'))
    rows = reply.get('stats')
    if not isinstance(rows, list) or not rows and year not in listed:
        raise FeedError(f'The CBL stats feed has no {year} list')
    if reply.get('source') == 'csv':
        for row in rows:
            row['fullName'] = mend_name(row.get('fullName'))
    if year not in listed:
        _old_seasons[kind, year] = rows
    return rows


def career_by_year(kind):
    """Every season the CBL has: (years, {career name: {fullName, position, years: {year: totals}}}).
    Raises FeedError if any season is missing, so a career total is never short by a year."""
    listed = {int(s[:4]): s for s in _get('seasons').get('seasons') or []}
    if not listed:
        raise FeedError('The CBL stats feed has no seasons')
    years = sorted({*listed, *range(FIRST_SEASON, min(listed))} - set(NO_SEASON))
    with ThreadPoolExecutor(6) as pool:
        seasons = list(pool.map(lambda year: _season_rows(kind, year, listed), years))
    players = {}
    for year, rows in zip(years, seasons):
        for row in rows:
            name = (row.get('fullName') or '').strip()
            if not name:
                continue
            player = players.setdefault(career_name(name), {'years': {}})
            if player['years'] and year - max(player['years']) >= LONG_GAP:
                player['years'] = {}
            player.update(fullName=name, position=row.get('position') or player.get('position', ''))
            totals = player['years'].setdefault(year, {'outs': 0, **dict.fromkeys(CAREER_COLUMNS[kind], 0)})
            # Only a season with one team has an OPS here
            totals['ops'] = None if 'teams' in totals else row.get('ops')
            totals.setdefault('teams', []).append(row.get('teamName') or '')
            for key, column in CAREER_COLUMNS[kind].items():
                totals[key] += row.get(column) or 0
            totals['outs'] += outs_from_ip(row.get('inningsPitched'))
            # The CBL left out most pitchers' appearances before 2026
            if kind == 'pitching' and (row.get('games') or 0) < max(1, row.get('gamesStarted') or 0):
                totals['games_unknown'] = True
    return years, players


def roster_rows(season):
    """Players on a roster this season, in the shape of the stats feeds but with no stats."""
    return [p for p in _get('players').get('players', [])
            if p.get('season') == season and (p.get('position') or '').upper() in POSITIONS]


def list_games(season=None, today=None):
    """Today's games that the CBL scorekeeper has opened."""
    today = today or date.today()
    # A late game can still be going after midnight
    yesterday = (today - timedelta(days=1)).isoformat()
    year, today = today.year, today.isoformat()
    games, seen = [], set()
    items = _get('feed/live').get('items', [])
    try:
        # The live list only holds recently updated games. This one has the full day.
        items = items + [g for g in _get('feed/game-ids', seasonYear=year, **{'from': yesterday, 'to': today}).get('ids', [])
                         if g.get('gameId') and g.get('status') not in NOT_OPEN]
    except FeedError:
        pass
    for g in items:
        if g.get('gameType', 'production') != 'production' or not g.get('publicGameId') or g['publicGameId'] in seen:
            continue
        seen.add(g['publicGameId'])
        day, status = g.get('gameDate'), g.get('status') or ''
        if day == today or (day == yesterday and status != 'completed'):
            label = f"{g.get('awayTeam')} at {g.get('homeTeam')}, {g.get('gameTime') or 'time TBA'}"
            games.append({'id': g['publicGameId'], 'away': g.get('awayTeam'), 'home': g.get('homeTeam'),
                          'status': status, 'start': g.get('gameTime') or '',
                          'label': label + (' (final)' if status == 'completed' else '')})
    return games


def _n(stats, key):
    value = stats.get(key)
    return value if isinstance(value, int) else 0


def parse_box(data):
    """Turn the live game snapshot into per-player lines. Players who have not
    batted or pitched are left out."""
    snapshot = (data or {}).get('snapshot') or {}
    live = snapshot.get('liveGame')
    if not live:
        raise FeedError('The CBL scorekeeper has not started this game yet')
    batting, pitching = live.get('playerBattingStats') or {}, live.get('playerPitchingStats') or {}

    outs = {}
    for ab in live.get('atBats') or []:
        how = HOW_OUT.get(ab.get('outcome'))
        if how and ab.get('isComplete', True):
            outs.setdefault(ab.get('batterId'), Counter())[how] += 1

    box = {side: {'batters': [], 'pitchers': []} for side in ('away', 'home')}
    for pid, player in (live.get('playerRegistry') or {}).items():
        if player.get('team') not in box or not player.get('name'):
            continue
        side = box[player['team']]
        who = {'name': player['name'], 'number': str(player.get('jerseyNumber') or '')}
        b, p = batting.get(pid) or {}, pitching.get(pid) or {}
        if _n(b, 'plateAppearances') or _n(b, 'runs') or _n(b, 'stolenBases'):
            side['batters'].append({
                **who, 'pa': _n(b, 'plateAppearances'), 'ab': _n(b, 'atBats'), 'r': _n(b, 'runs'),
                'h': _n(b, 'hits'), '2b': _n(b, 'doubles'), '3b': _n(b, 'triples'), 'hr': _n(b, 'homeRuns'),
                'rbi': _n(b, 'rbi'), 'bb': _n(b, 'walks'), 'sb': _n(b, 'stolenBases'), 'hbp': _n(b, 'hitByPitch'),
                'k': _n(b, 'strikeoutsLooking') + _n(b, 'strikeoutsSwinging'),
                'sac': _n(b, 'sacrificeBunts') + _n(b, 'sacrificeFlies'),
                'how_out': dict(outs.get(pid, {}))})
        if _n(p, 'pitchCount') or _n(p, 'battersFaced'):
            side['pitchers'].append({
                **who, 'outs': _n(p, 'outs'), 'k': _n(p, 'strikeouts'), 'bb': _n(p, 'walks'),
                'h': _n(p, 'hits'), 'r': _n(p, 'runs'),
                'pitches': _n(p, 'pitchCount'), 'strikes': _n(p, 'strikes')})
    return box


def _player(p):
    p = p or {}
    return {'name': p.get('name') or '', 'number': str(p.get('jerseyNumber') or ''),
            'position': (p.get('position') or '').upper()}


def parse_lineups(data):
    """Teams, starting lineups, pitchers and umpires. Before the CBL scorekeeper
    enters a lineup it comes back empty, but the roster is already there."""
    snapshot = (data or {}).get('snapshot') or {}
    if not snapshot.get('awayTeam') or not snapshot.get('homeTeam'):
        raise FeedError('The CBL scorekeeper has not opened this game yet')
    out = {}
    for side in ('away', 'home'):
        team = snapshot[f'{side}Team']
        slots = {}
        for p in team.get('startingLineup') or []:
            if p.get('battingOrder') in range(1, 10):
                slots[p['battingOrder']] = _player(p)
        out[side] = {'name': team.get('name') or '',
                     'lineup': [slots.get(i, _player(None)) for i in range(1, 10)] if slots else [],
                     'pitcher': _player(team.get('startingPitcher')),
                     'roster': [_player(p) for p in team.get('roster') or [] if p.get('name')]}
    named = (snapshot.get('setup') or {}).get('umpireAssignments') or {}
    out['umpires'] = {spot: named.get(key) or '' for spot, key in UMPIRES.items()}
    return out


def fetch_lineups(game_id):
    return parse_lineups(_get('feed/public-gameday', publicGameId=game_id))


def jersey_numbers(team_name, season):
    """{name: number} from the team's latest game this season. The season rosters
    have no numbers."""
    played = [g for g in _get('feed/live').get('items', [])
              if team_name in (g.get('awayTeam'), g.get('homeTeam')) and g.get('publicGameId')
              and str(g.get('seasonYear')) == season[:4]]
    if not played:
        return {}
    game = fetch_lineups(max(played, key=lambda g: g.get('gameDate') or '')['publicGameId'])
    side = 'away' if game['away']['name'] == team_name else 'home'
    return {p['name']: p['number'] for p in game[side]['roster'] if p['number']}


def fetch_box_score(game_id):
    return parse_box(_get('feed/public-gameday', publicGameId=game_id))
