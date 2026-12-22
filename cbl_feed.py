"""Reads the CBL stats API: current season, team rosters, today's games and the
live box score.

The live feed also carries the count, outs, score and runners. They are ignored
here on purpose: those stay under the operator's control.
"""
from collections import Counter
from datetime import date, timedelta

import requests

API = 'https://cbl.ca/api/stats-api'
POSITIONS = {'P', 'C', '1B', '2B', '3B', 'SS', 'IF', 'INF', 'OF', 'LF', 'CF', 'RF',
             'DH', 'PH', 'PR', 'U', 'UT', 'UTL', 'UTIL'}      # the rest are staff
HOW_OUT = {'ground_out': 'GO', 'bunt_out': 'GO', 'fly_out': 'FO', 'pop_out': 'FO', 'line_out': 'FO',
           'double_play': 'GIDP', 'fielders_choice': 'FC', 'error': 'ROE',
           'reached_on_error': 'ROE'}


class FeedError(Exception):
    """The message is shown to the operator."""


def _get(path, timeout=10, **params):
    try:
        resp = requests.get(f'{API}/{path}', params=params, timeout=timeout)
        if resp.ok:
            return resp.json()
        problem = f'error {resp.status_code}'
    except requests.RequestException:
        problem = 'no connection'
    except ValueError:
        problem = 'unreadable reply'
    raise FeedError(f'The CBL stats feed is not answering ({problem})')


def current_season():
    """The season the league is on now, such as '2027 Summer'."""
    return _get('seasons', timeout=5).get('currentSeason') or ''


def roster_rows(season):
    """Players on a roster this season, in the shape of the stats feeds but with no stats."""
    return [p for p in _get('players').get('players', [])
            if p.get('season') == season and (p.get('position') or '').upper() in POSITIONS]


def list_games(season=None, today=None):
    """Today's games that the CBL scorekeeper has opened."""
    today = today or date.today()
    # A late game can still be going after midnight
    yesterday = (today - timedelta(days=1)).isoformat()
    today = today.isoformat()
    games = []
    for g in _get('feed/live').get('items', []):
        if g.get('gameType', 'production') != 'production' or not g.get('publicGameId'):
            continue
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


def fetch_box_score(game_id):
    return parse_box(_get('feed/public-gameday', publicGameId=game_id))
