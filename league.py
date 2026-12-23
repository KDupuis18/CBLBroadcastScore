"""The rest of the league: today's other games, and the standings. Refreshed in the background so vMix never waits."""
import threading
import time
from datetime import datetime, timedelta

import cbl_feed

REFRESH_SECONDS = 45
INNINGS = 9

_lock = threading.Lock()
_next_try = 0
_games = ('', [])               # (day, games)
_standings = ('', [])           # (season, teams)
_teams = {}                     # season -> {team id: standings and team stats together}
_old_tried = {}


def game_day(now=None):
    """Today, or still last night until 5 AM."""
    return ((now or datetime.now()) - timedelta(hours=5)).date().isoformat()


def _final(line_score, inning=None):
    played = len(str(line_score or '').split()) or inning or INNINGS
    return 'Final' if played == INNINGS else f'Final/{played}'


def _inning(live):
    number = live['inning']
    suffix = 'th' if 10 <= number % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    top = str(live.get('halfInning') or '').lower().startswith('top')
    half = ('Mid' if top else 'End') if live.get('outs') == 3 else ('Top' if top else 'Bot')
    return f'{half} {number}{suffix}'


def merge_games(day, schedule, scores, live):
    """One entry per game. A final score wins, then the live one, then the start time."""
    finals = {s['gameId']: s for s in scores if s.get('gameId') and s.get('awayScore') is not None and s.get('homeScore') is not None}
    current = {g['publicGameId']: g for g in live if g.get('publicGameId') and g.get('gameType', 'production') == 'production'}
    out = []
    for g in schedule:
        if g.get('gameDate') != day or not g.get('awayTeam') or not g.get('homeTeam'):
            continue
        status = g.get('status') or ''
        final = finals.get(g.get('gameId')) if g.get('gameId') else None
        now = (current.get(g.get('publicGameId')) or {})
        state = now.get('live') or {}
        status = now.get('status') or status
        game = {'away': g['awayTeam'], 'home': g['homeTeam'], 'away_score': '', 'home_score': '',
                'status': g.get('gameTime') or 'Time TBA', 'start': g.get('gameTime') or ''}
        if final:
            game.update(away_score=final['awayScore'], home_score=final['homeScore'], status=_final(final.get('awayLineScore')))
        elif status in ('postponed', 'cancelled'):
            game['status'] = status.title()
        elif status not in ('scheduled', 'setup') and state.get('inning') and state.get('awayScore') is not None:
            over = status == 'completed' or state.get('isGameOver')
            game.update(away_score=state['awayScore'], home_score=state.get('homeScore') or 0,
                        status=_final('', state['inning']) if over else _inning(state))
        out.append(game)
    return sorted(out, key=lambda g: _minutes(g['start']))


def _minutes(text):
    try:
        at = datetime.strptime(text.strip().upper(), '%I:%M %p')
        return at.hour * 60 + at.minute
    except ValueError:
        return 24 * 60


def _fetch(season):
    global _games, _standings
    day = game_day()
    span = {'seasonYear': int(day[:4]), 'from': day, 'to': day}
    try:
        _games = (day, merge_games(day, cbl_feed.league('feed/game-ids', 'ids', **span),
                                   cbl_feed.league('feed/scores', 'items', **span), cbl_feed.league('feed/live', 'items')))
    except cbl_feed.FeedError as e:
        print(f'[League] scores: {e}')
    try:
        # The CBL answers with an older season if it isn't told which one
        _standings = (season, cbl_feed.league('standings', 'standings', season=season))
    except cbl_feed.FeedError as e:
        print(f'[League] standings: {e}')
    _fetch_teams(season)


def _fetch_teams(season):
    global _teams
    try:
        table = _standings[1] if _standings[0] == season else cbl_feed.league('standings', 'standings', season=season)
        stats = cbl_feed.league('stats/teams', 'teams', season=season)
    except cbl_feed.FeedError as e:
        print(f'[League] team stats: {e}')
        return
    teams = {t['teamId']: dict(t) for t in table if t.get('teamId')}
    for t in stats:
        if t.get('teamId'):
            teams.setdefault(t['teamId'], {}).update({k: t.get(k) or {} for k in ('batting', 'pitching', 'fielding')})
    _teams = {**_teams, season: teams}


def team(season, team_id, finished=False):
    """Everything the CBL has for one team, or {}. A finished season is fetched once, in the background."""
    if finished and season not in _teams and time.time() - _old_tried.get(season, 0) > 60:
        _old_tried[season] = time.time()
        threading.Thread(target=_fetch_teams, args=(season,), daemon=True).start()
    return _teams.get(season, {}).get(team_id, {})


def refresh(season):
    global _next_try
    with _lock:
        if time.time() < _next_try:
            return
        _next_try = time.time() + REFRESH_SECONDS
    threading.Thread(target=_fetch, args=(season,), daemon=True).start()


def games():
    day, found = _games
    return found if day == game_day() else []


def standings(season):
    wanted, teams = _standings
    return teams if wanted == season else []
