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
updated = 0                     # when the CBL last answered


def game_day(now=None):
    """Today, or still last night until 5 AM."""
    return ((now or datetime.now()) - timedelta(hours=5)).date().isoformat()


def _final(line_score, inning=None):
    played = len(str(line_score or '').split()) or inning or INNINGS
    return 'Final' if played == INNINGS else f'Final/{played}'


def _inning(live):
    number = int(live['inning'])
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
        now = current.get(g.get('publicGameId')) or {}
        state = cbl_feed.group(now, 'live')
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


def _named(teams):
    return [t for t in teams if t.get('teamName')]


def _fetch(season):
    global _games, _standings, updated
    day = game_day()
    span = {'seasonYear': int(day[:4]), 'from': day, 'to': day}
    try:
        _games = (day, merge_games(day, cbl_feed.league('feed/game-ids', 'ids', **span),
                                   cbl_feed.league('feed/scores', 'items', **span), cbl_feed.league('feed/live', 'items')))
        updated = time.time()
    except cbl_feed.FeedError as e:
        print(f'[League] scores: {e}')
    try:
        # The CBL answers with an older season if it isn't told which one
        _standings = (season, _named(cbl_feed.league('standings', 'standings', season=season)))
    except cbl_feed.FeedError as e:
        print(f'[League] standings: {e}')
    _fetch_teams(season)


def _fetch_teams(season):
    global _teams
    try:
        table = _standings[1] if _standings[0] == season else _named(cbl_feed.league('standings', 'standings', season=season))
        stats = cbl_feed.league('stats/teams', 'teams', season=season)
    except cbl_feed.FeedError as e:
        print(f'[League] team stats: {e}')
        return
    teams = {t['teamId']: dict(t) for t in table if t.get('teamId')}
    for t in stats:
        if t.get('teamId'):
            teams.setdefault(t['teamId'], {}).update({k: cbl_feed.group(t, k) for k in ('batting', 'pitching', 'fielding')})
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


def answered(season):
    """Whether the CBL has said how this season stands, even if nobody has played yet."""
    return _standings[0] == season


def standings(season):
    wanted, teams = _standings
    return teams if wanted == season else []


def table(season, finished=False):
    """The standings for a season, first place first. [] until they have come in."""
    if finished:
        team(season, '', finished=True)
        return sorted((t for t in _teams.get(season, {}).values() if t.get('rank')), key=lambda t: t['rank'])
    return standings(season)


SCHEDULE_SECONDS = 600
_schedule = []
_schedule_next_try = 0


def merge_schedule(games, scores):
    """Every game of the season, in order, with the score of any that are over."""
    finals = {(f.get('gameDate'), f.get('awayTeam'), f.get('homeTeam'), _minutes(f.get('startTime') or '')): f for f in scores
              if f.get('awayScore') is not None and f.get('homeScore') is not None}
    out = []
    for g in games:
        away, home = g.get('awayTeam'), g.get('homeTeam')
        if not (g.get('date') and away and home):
            continue
        start = g.get('time') or ''
        final = finals.get((g['date'], away, home, _minutes(start)))
        if not final:           # the start may have been moved since. Only safe if they meet once that day
            same = [f for day_and_teams, f in finals.items() if day_and_teams[:3] == (g['date'], away, home)]
            twice = sum((h.get('date'), h.get('awayTeam'), h.get('homeTeam')) == (g['date'], away, home) for h in games) > 1
            final = same[0] if len(same) == 1 and not twice else {}
        out.append({'day': g['date'], 'time': start, 'away': away, 'home': home, 'off': (g.get('status') or '') in ('postponed', 'cancelled') and g['status'],
                    'away_score': final.get('awayScore'), 'home_score': final.get('homeScore')})
    return sorted(out, key=lambda g: (g['day'], _minutes(g['time'])))


def _fetch_schedule():
    global _schedule, _schedule_next_try
    today = datetime.strptime(game_day(), '%Y-%m-%d')
    try:
        games = cbl_feed.league('schedule', 'games')
        scores = cbl_feed.league('feed/scores', 'items', seasonYear=today.year, to=game_day(), **{'from': (today - timedelta(days=8)).date().isoformat()})
        _schedule = merge_schedule(games, scores) or _schedule
        _schedule_next_try = time.time() + SCHEDULE_SECONDS
    except cbl_feed.FeedError as e:
        print(f'[League] schedule: {e}')


def refresh_schedule():
    """The whole season's games, every ten minutes, or after a minute if the CBL didn't answer."""
    global _schedule_next_try
    with _lock:
        if time.time() < _schedule_next_try:
            return
        _schedule_next_try = time.time() + 60
    threading.Thread(target=_fetch_schedule, daemon=True).start()


def schedule():
    return _schedule
