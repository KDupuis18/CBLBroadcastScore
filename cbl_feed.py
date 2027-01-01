"""Reads the CBL stats API: current season, team rosters, today's games and the
live box score.

The live feed also carries the count, outs, score and runners. They are ignored
here on purpose: those stay under the operator's control.
"""
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import requests

from live_stats import bare, plain, split_name

API = 'https://cbl.ca/api/stats-api'
POSITIONS = {'P', 'C', '1B', '2B', '3B', 'SS', 'IF', 'INF', 'OF', 'LF', 'CF', 'RF',
             'DH', 'PH', 'PR', 'U', 'UT', 'UTL', 'UTIL'}      # the rest are staff
HOW_OUT = {'ground_out': 'GO', 'bunt_out': 'GO', 'fly_out': 'FO', 'pop_out': 'FO', 'line_out': 'FO',
           'double_play': 'GIDP', 'fielders_choice': 'FC', 'error': 'ROE',
           'reached_on_error': 'ROE'}

NOT_OPEN = ('scheduled', 'postponed', 'cancelled')
UMPIRES = {'home': 'homePlate', 'first': 'firstBase', 'second': 'secondBase', 'third': 'thirdBase'}


# What each field used here has to be. The CBL can change what it sends at any time, and anything else in one of
# these is left out, so an odd entry only costs the number it belongs to.
TEXT = set('''fullName firstName lastName first_name last_name name shortName playerId csv_player_id id batterId teamName teamId current_team_name
    city stadiumName position status eventType gameType gameId publicGameId gameTime time startTime awayLineScore homeLineScore
    halfInning streak last10 homeRecord roadRecord season currentSeason source type outcome opponentName competitionPhase decision
    birthdate birthplace home_state_province home_country college height weight bats throws pronunciation jerseyNumber
    draftInformation mlbExperience milbExperience bio away_team_name home_team_name homePlate firstBase secondBase thirdBase
    headshotUrl headshot_url playerImageUrl teamLogoUrl logoUrl logoDefault logoLight logoDark coverImage'''.split())
NUMBERS = set('''plateAppearances hits doubles triples homeRuns rbi stolenBases walks hitByPitch strikeouts strikeoutsLooking strikeoutsSwinging
    sacrificeFlies sacrificeBunts battingAvg obp slg ops wins losses saves holds saveOpportunities save_opportunities blownSaves blown_saves
    gamesStarted inningsPitched strikeoutsPitching walksAllowed hitsAllowed runsAllowed earnedRuns era whip pitchCount battersFaced strikes
    outs inning rank pct gamesBack runDifferential runsScored runsAgainst errors fieldingPct awayScore homeScore away_score home_score
    battingOrder rbiCount seasonYear'''.split())
BELOW_ZERO = {'runDifferential', 'gamesBack'}
DAYS = {'date', 'gameDate', 'game_date'}
GROUPS = set('''advancedBatting advancedPitching assets live snapshot liveGame playerRegistry playerBattingStats playerPitchingStats
    startingPitcher setup umpireAssignments player gameLogs data baseRunnersBeforePlay'''.split())
_LEFT_OUT = object()


class FeedError(Exception):
    """The message is shown to the operator."""


def number(value):
    """A sensible number, or None. One sent as text still counts."""
    try:
        if isinstance(value, str):
            value = float(value)
            value = int(value) if value.is_integer() else value
        return value if not isinstance(value, bool) and -1e6 < value < 1e6 else None
    except (TypeError, ValueError):
        return None


def tidy(value, key=''):
    """What the CBL sent, without the fields that aren't what they should be."""
    if value is None:
        return None
    if key in NUMBERS:
        found = number(value)
        return _LEFT_OUT if found is None or found < 0 and key not in BELOW_ZERO else found
    if key in TEXT or key in DAYS:
        value = str(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value
        return value if isinstance(value, str) and (key in TEXT or _is_day(value)) else _LEFT_OUT
    if isinstance(value, dict):
        return {k: v for k, v in ((k, tidy(v, k)) for k, v in value.items()) if v is not _LEFT_OUT}
    if key in GROUPS:
        return _LEFT_OUT
    return [tidy(v) for v in value] if isinstance(value, list) else value


def _is_day(text):
    try:
        return bool(date.fromisoformat(text[:10]))
    except ValueError:
        return False


def rows(reply, key):
    """The entries in one of the feed's lists."""
    found = reply.get(key) if isinstance(reply, dict) else None
    return [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []


def group(row, key):
    """A named part of an entry, or {}."""
    found = row.get(key) if isinstance(row, dict) else None
    return found if isinstance(found, dict) else {}


def _get(path, timeout=10, **params):
    try:
        resp = requests.get(f'{API}/{path}', params=params, timeout=timeout)
        reply = resp.json() if resp.ok else None
        if isinstance(reply, dict):
            return tidy(reply)
        problem = 'unreadable reply' if resp.ok else f'error {resp.status_code}'
    except ValueError:                              # before RequestException, which requests also counts this one as
        problem = 'unreadable reply'
    except requests.RequestException:
        problem = 'no connection'
    raise FeedError(f'The CBL stats feed is not answering ({problem})')


def league(path, key, **params):
    """A list from the feed, such as the day's games or the standings."""
    return by_name(rows(_get(path, **params), key))


def by_name(games):
    """Some lists give a team's name and some a group with the name in it. Here it is always the name."""
    for game in games:
        for side in {'awayTeam', 'homeTeam'} & set(game):
            team = group(game, side).get('name') or game[side]
            game[side] = team if isinstance(team, str) else ''
    return games


def current_season():
    """The season the league is on now, such as '2027 Summer', or '' if it doesn't say."""
    season = _get('seasons', timeout=5).get('currentSeason') or ''
    return season if re.match(r'20\d\d\b', season) else ''


def outs_from_ip(innings):
    """Outs in an innings-pitched value, where 85.2 means 85 innings and two outs."""
    whole, _, part = str(innings or 0).partition('.')
    return int(whole or 0) * 3 + int((part or '0')[0])


def ip_from_outs(outs):
    return f'{outs // 3}.{outs % 3}'


def combine_trades(stats):
    """A traded player has one row per team. Give every one of those rows the season total."""
    by_name = {}
    for row in stats:
        by_name.setdefault(plain(row.get('fullName')), []).append(row)
    out = []
    for row in stats:
        same = by_name[plain(row.get('fullName'))]
        out.append(row if len(same) == 1 or not row.get('fullName') else {**row, **_season_total(same)})
    return out


def _season_total(same):
    def total(key):
        return sum(number(r.get(key)) or 0 for r in same)
    keys = {k for r in same for k, v in r.items() if isinstance(v, int) and not isinstance(v, bool)}
    keys -= {'number', 'birthYear', 'seasonYear'}
    out = {k: total(k) for k in keys}
    if any(r.get('inningsPitched') is not None for r in same):
        outs = sum(outs_from_ip(r.get('inningsPitched')) for r in same)
        out['inningsPitched'] = float(ip_from_outs(outs))
        out['era'] = round(27 * total('earnedRuns') / outs, 2) if outs else 0
        out['whip'] = round(3 * (total('walksAllowed') + total('hitsAllowed')) / outs, 2) if outs else 0
    elif any(r.get('atBats') is not None for r in same):
        def hbp(r):
            return r.get('hitByPitch') or group(r, 'advancedBatting').get('hitByPitch') or 0
        ab, hits = total('atBats'), total('hits')
        on_base = hits + total('walks') + sum(map(hbp, same))
        times_up = on_base - hits + ab + total('sacrificeFlies')
        bases = hits + total('doubles') + 2 * total('triples') + 3 * total('homeRuns')
        obp = on_base / times_up if times_up else 0
        slg = bases / ab if ab else 0
        out.update(hitByPitch=sum(map(hbp, same)), battingAvg=round(hits / ab, 3) if ab else 0,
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
             'sebastian kahn': 'sebastian khan', 'sebatian khan': 'sebastian khan', 'joshua tibbits': 'josh tibbits'}
_old_seasons = {}           # (kind, year) -> rows. Seasons the CBL no longer lists don't change


def career_name(name):
    """The name career totals are kept under."""
    name = bare(name)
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
    end = ' ' + name.split()[-1]
    fits = [n for n in table if n.endswith(end) and _shorter_first_name(name, n)]
    return fits[0] if len(fits) == 1 else None


def _shorter_first_name(a, b):
    """Whether these are one name with the first name cut short, with "De La Rosa" or just "Rosa" as the last."""
    for split in (split_name, lambda n: n.rpartition(' ')[::2]):
        (first, last), (other, other_last) = split(a), split(b)
        if last == other_last and (first.startswith(other) or other.startswith(first)):
            return True
    return False


def player_profile(player_id):
    """Everything the CBL has on one player."""
    reply = _get(f'players/{player_id}', timeout=20)
    if not group(reply, 'player'):
        raise FeedError('The CBL has no page for that player')
    return reply


def game_file(game_id):
    """One game's whole record. It names the scorekeeper, so only sums made from it are ever kept."""
    return _get('feed/public-gameday', timeout=30, publicGameId=game_id)


def _season_rows(kind, year, listed):
    if (kind, year) in _old_seasons:
        return _old_seasons[kind, year]
    reply = _get(f'stats/{kind}', timeout=20, season=listed.get(year, f'{year} Summer'))
    found = rows(reply, 'stats')
    if not isinstance(reply.get('stats'), list) or not found and (reply['stats'] or year not in listed):
        raise FeedError(f'The CBL stats feed has no {year} list')
    if reply.get('source') == 'csv':
        for row in found:
            row['fullName'] = mend_name(row.get('fullName'))
    if year not in listed:
        _old_seasons[kind, year] = found
    return found


def career_by_year(kind):
    """Every season the CBL has: (years, {career name: {fullName, position, years: {year: totals}}}).
    Raises FeedError if any season is missing, so a career total is never short by a year."""
    seasons = _get('seasons').get('seasons')
    listed = {int(s[:4]): s for s in seasons if isinstance(s, str) and re.match(r'20\d\d\b', s)} if isinstance(seasons, list) else {}
    if not listed:
        raise FeedError('The CBL stats feed has no seasons')
    years = sorted({*listed, *range(FIRST_SEASON, min(listed))} - set(NO_SEASON))
    with ThreadPoolExecutor(6) as pool:
        seasons = list(pool.map(lambda year: _season_rows(kind, year, listed), years))
    players = {}
    for year, stats in zip(years, seasons):
        for row in stats:
            name = (row.get('fullName') or '').strip()
            if not name:
                continue
            player = players.setdefault(career_name(name), {'years': {}})
            if player['years'] and year - max(player['years']) >= LONG_GAP:
                player['before'], player['years'] = {**player.get('before', {}), **player['years']}, {}
            player.update(fullName=name, position=row.get('position') or player.get('position', ''))
            totals = player['years'].setdefault(year, {'outs': 0, **dict.fromkeys(CAREER_COLUMNS[kind], 0)})
            # Only a season with one team has an OPS here
            totals['ops'] = None if 'teams' in totals else row.get('ops')
            totals.setdefault('teams', []).append(row.get('teamName') or '')
            for key, column in CAREER_COLUMNS[kind].items():
                totals[key] += number(row.get(column)) or 0
            totals['outs'] += outs_from_ip(row.get('inningsPitched'))
            # The CBL left out most pitchers' appearances before 2026
            if kind == 'pitching' and (number(row.get('games')) or 0) < max(1, row.get('gamesStarted') or 0):
                totals['games_unknown'] = True
    return years, players


def roster_rows(season):
    """Players on a roster this season, in the shape of the stats feeds but with no stats."""
    return [p for p in league('players', 'players')
            if p.get('season') == season and (p.get('position') or '').upper() in POSITIONS]


def list_games(season=None, today=None):
    """Today's games that the CBL scorekeeper has opened."""
    today = today or date.today()
    # A late game can still be going after midnight
    yesterday = (today - timedelta(days=1)).isoformat()
    year, today = today.year, today.isoformat()
    games, seen = [], set()
    items = league('feed/live', 'items')
    try:
        # The live list only holds recently updated games. This one has the full day.
        items = items + [g for g in league('feed/game-ids', 'ids', seasonYear=year, **{'from': yesterday, 'to': today})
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
    return sorted(games, key=lambda g: g['status'] == 'completed')      # the second game of a doubleheader comes before the first once that is over


def _n(stats, key):
    return int(number(stats.get(key)) or 0)


def who_is_in(snapshot, side):
    """A side as the CBL has it now: {'lineup': the nine batting, 'pitcher': a name, 'people': everyone it knows on that side}.
    A spot nobody can be found for has no name."""
    live, people = group(snapshot, 'liveGame'), {}
    for p in rows(group(snapshot, f'{side}Team'), 'roster'):
        if p.get('id') and p.get('name'):
            people[p['id']] = {'name': p['name'], 'number': p.get('jerseyNumber') or '', 'played': False, 'pitched': False}
    registry, arms = group(live, 'playerRegistry'), group(live, 'playerPitchingStats')
    pitched = {*group(live, 'pitcherTeams'), *(pid for pid in arms if _n(group(arms, pid), 'pitchCount') or _n(group(arms, pid), 'battersFaced'))}
    for pid in registry:                # everyone who has been in the game
        p = group(registry, pid)
        if p.get('team') == side and p.get('name'):
            people[pid] = {'name': p['name'], 'number': p.get('jerseyNumber') or people.get(pid, {}).get('number', ''),
                           'played': True, 'pitched': pid in pitched}
    find = lambda pid: people.get(pid, {}) if isinstance(pid, str) else {}
    order, spots = live.get(f'{side}Lineup'), group(live, f'{side}Positions')
    lineup = [{'name': find(pid).get('name', ''), 'position': spots[pid] if find(pid) and isinstance(spots.get(pid), str) else ''}
              for pid in order] if isinstance(order, list) and len(order) == 9 else []
    return {'lineup': lineup, 'pitcher': find(live.get(f'{side}PitcherId')).get('name', ''), 'people': list(people.values())}


def parse_box(data):
    """Turn the live game snapshot into per-player lines, and who is in the game. Players who have not
    batted or pitched have no line."""
    snapshot = group(data, 'snapshot')
    live = group(snapshot, 'liveGame')
    if not live:
        raise FeedError('The CBL scorekeeper has not started this game yet')
    batting, pitching = group(live, 'playerBattingStats'), group(live, 'playerPitchingStats')

    outs = {}
    for ab in rows(live, 'atBats'):
        how = HOW_OUT.get(ab.get('outcome'))
        if how and ab.get('isComplete', True):
            outs.setdefault(ab.get('batterId'), Counter())[how] += 1

    box = {side: {'batters': [], 'pitchers': [], 'now': who_is_in(snapshot, side)} for side in ('away', 'home')}
    for pid in group(live, 'playerRegistry'):
        player = group(live['playerRegistry'], pid)
        side = next((box[s] for s in box if s == player.get('team')), None)
        if not side or not player.get('name'):
            continue
        who = {'name': player['name'], 'number': str(player.get('jerseyNumber') or '')}
        b, p = group(batting, pid), group(pitching, pid)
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
                'h': _n(p, 'hits'), 'r': _n(p, 'runs'), 'er': _n(p, 'earnedRuns' if 'earnedRuns' in p else 'runs'),
                'pitches': _n(p, 'pitchCount'), 'strikes': _n(p, 'strikes')})
    return box


def _player(p):
    return {'name': p.get('name') or '', 'number': str(p.get('jerseyNumber') or ''),
            'position': (p.get('position') or '').upper()}


def parse_lineups(data):
    """Teams, starting lineups, pitchers and umpires. Before the CBL scorekeeper
    enters a lineup it comes back empty, but the roster is already there."""
    snapshot = group(data, 'snapshot')
    if not group(snapshot, 'awayTeam') or not group(snapshot, 'homeTeam'):
        raise FeedError('The CBL scorekeeper has not opened this game yet')
    out = {}
    for side in ('away', 'home'):
        team = snapshot[f'{side}Team']
        slots = {}
        for p in rows(team, 'startingLineup'):
            if p.get('battingOrder') in range(1, 10):
                slots[p['battingOrder']] = _player(p)
        out[side] = {'name': team.get('name') or '',
                     'lineup': [slots.get(i, _player({})) for i in range(1, 10)] if slots else [],
                     'pitcher': _player(group(team, 'startingPitcher')),
                     'roster': [_player(p) for p in rows(team, 'roster') if p.get('name')]}
    named = group(group(snapshot, 'setup'), 'umpireAssignments')
    out['umpires'] = {spot: named.get(key) or '' for spot, key in UMPIRES.items()}
    return out


def fetch_lineups(game_id):
    return parse_lineups(_get('feed/public-gameday', publicGameId=game_id))


def jersey_numbers(team_name, season):
    """{name: number} from the team's latest game this season. The season rosters
    have no numbers."""
    played = [g for g in league('feed/live', 'items')
              if team_name in (g.get('awayTeam'), g.get('homeTeam')) and g.get('publicGameId')
              and str(g.get('seasonYear')) == season[:4]]
    if not played:
        return {}
    game = fetch_lineups(max(played, key=lambda g: g.get('gameDate') or '')['publicGameId'])
    side = 'away' if game['away']['name'] == team_name else 'home'
    return {p['name']: p['number'] for p in game[side]['roster'] if p['number']}


def fetch_box_score(game_id):
    return parse_box(_get('feed/public-gameday', publicGameId=game_id))
