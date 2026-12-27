"""The CBL playoffs: every game, put together into series and rounds. Refreshed in the background."""
import threading
import time
from collections import Counter

import cbl_feed

REFRESH_SECONDS = 300
MOST_ROUNDS = 4
BEST_OF = (1, 3, 5, 7)

_lock = threading.Lock()
_next_try, _games = {}, {}          # year -> when to ask again; year -> its playoff games


def merge(ids, scores):
    """The playoff games in order, with the score of any that are over."""
    final = {s['gameId']: s for s in scores if s.get('gameId') and isinstance(s.get('awayScore'), int) and isinstance(s.get('homeScore'), int)}
    out = []
    for g in ids:
        if 'playoff' not in (g.get('eventType') or '') or not (g.get('gameDate') and g.get('awayTeam') and g.get('homeTeam')) or g.get('status') in ('postponed', 'cancelled'):
            continue
        s = final.get(g.get('gameId')) or {}
        out.append({'day': str(g['gameDate'])[:10], 'away': g['awayTeam'], 'home': g['homeTeam'], 'away_score': s.get('awayScore'), 'home_score': s.get('homeScore')})
    return sorted(out, key=lambda g: g['day'])


def _fetch(year):
    try:
        ids = cbl_feed.league('feed/game-ids', 'ids', seasonYear=year, **{'from': f'{year}-04-01', 'to': f'{year}-12-31'})
        days = [str(g['gameDate'])[:10] for g in ids if 'playoff' in (g.get('eventType') or '') and g.get('gameDate')]
        scores = cbl_feed.league('feed/scores', 'items', seasonYear=year, **{'from': min(days), 'to': f'{year}-12-31'}) if days else []
        _games[year] = merge(ids, scores)
    except cbl_feed.FeedError as e:
        _next_try[year] = time.time() + 60
        print(f'[Playoffs] {e}')


def games(year):
    """That year's playoff games. None until the CBL has answered."""
    with _lock:
        due = time.time() >= _next_try.get(year, 0)
        if due:
            _next_try[year] = time.time() + REFRESH_SECONDS
    if due:
        threading.Thread(target=_fetch, args=(year,), daemon=True).start()
    return _games.get(year)


def winner(g):
    if g['away_score'] is None or g['home_score'] is None or g['away_score'] == g['home_score']:
        return ''
    return g['away'] if g['away_score'] > g['home_score'] else g['home']


SIX_TEAMS = 2027            # from this season: six teams, a first round best of 3, byes for the top two, no reseeding


def _choices(names, number, usual, best):
    chosen = (names or {}).get(str(number)) or {}
    return {'name': chosen.get('name') or usual, 'best': chosen['best'] if chosen.get('best') in BEST_OF else best}


def _series(teams, met=()):
    teams, wins = list(teams), Counter(filter(None, map(winner, met)))
    return {'teams': teams, 'wins': {t: wins[t] for t in teams}, 'games': list(met), 'winner': ''}


def _six_teams(played, names, table):
    """The first round, semifinals and final. A team not known yet is ''. None if the games don't fit.
    First beside the bye for 1st is 4th against 5th, and beside the one for 2nd is 3rd against 6th, unless the CBL's games say otherwise."""
    table = list(table)
    pairs, last, found = {}, {}, {1: [], 2: [], 3: []}
    for g in played:
        if not table or g['away'] in table and g['home'] in table:         # the CBL may list a team as still to be decided
            pairs.setdefault(frozenset((g['away'], g['home'])), []).append(g)
    for met in sorted(pairs.values(), key=lambda met: met[0]['day']):
        teams = [met[0]['home'], met[0]['away']]
        number = 1 + max(last.get(t, 0) for t in teams)         # everyone's first series is the first round, or is against a team from it
        last.update(dict.fromkeys(teams, number))
        if number > 3:
            return None
        found[number].append(_series(teams, met))
    first, semis, final = found[1], found[2], found[3]
    if len(first) > 2 or len(semis) > 2 or len(final) > 1:
        return None
    out = [_choices(names, 1, 'First Round', 3), _choices(names, 2, 'Semifinals', 7), _choices(names, 3, 'Championship Series', 7)]
    def rank(t):
        return table.index(t) if t in table else 99
    def settle(found, best, later):
        through = {t for s in later for t in s['teams']}
        for s in found:
            s['winner'] = next((t for t in s['teams'] if t and (s['wins'][t] > best // 2 or t in through)), '')

    playing = {t for s in first for t in s['teams']}
    byes = [t for s in semis for t in s['teams'] if t not in playing]
    byes = sorted([*byes, *(t for t in table if t not in playing and t not in byes)][:2], key=rank)
    rest = [t for t in table[:6] if t not in playing and t not in byes]
    if not first and len(rest) == 4:
        first = [_series((rest[1], rest[2])), _series((rest[0], rest[3]))]
    elif len(first) == 1 and len(rest) == 2:
        first.append(_series(rest))
    first.sort(key=lambda s: -min(map(rank, s['teams'])))
    byes, first = (byes + ['', ''])[:2], (first + [_series(('', '')), _series(('', ''))])[:2]
    # A semifinal that is under way shows which first round series it came from
    if any(i != n and t and t in first[n]['teams'] and byes[i] in s['teams'] and byes[i] for s in semis for t in s['teams'] for i in (0, 1) for n in (0, 1)):
        first.reverse()
    settle(first, out[0]['best'], semis)
    both = []
    for bye, before in zip(byes, first):
        s = next((s for s in semis if bye and bye in s['teams']), None) or _series((bye, before['winner']))
        both.append({**s, 'teams': sorted(s['teams'], key=lambda t: t != bye)})
    settle(both, out[1]['best'], final)
    end = final[0] if final else _series(s['winner'] for s in both)
    end = {**end, 'teams': sorted(end['teams'], key=lambda t: t not in both[0]['teams'])} if final else end
    settle([end], out[2]['best'], [])
    return [{**r, 'series': s} for r, s in zip(out, (first, both, [end]))]


def rounds(played, names=None, year=0, table=()):
    """[{name, best, series}], first round first. A series is {teams, wins, games, winner}, with whoever hosted game 1 first.
    names is {round number from 1: {name, best}} for anything set by hand. table is the teams in the standings, first place first."""
    if year >= SIX_TEAMS and (six := _six_teams(played, names, table)):
        return six
    pairs = {}
    for g in played:
        pairs.setdefault(frozenset((g['away'], g['home'])), []).append(g)
    out = []
    # A series is in the next round once one of its teams has played in this one, or if everyone in this one had finished
    for met in sorted(pairs.values(), key=lambda met: met[0]['day']):
        teams = [met[0]['home'], met[0]['away']]
        series = _series(teams, met)
        if not out or any(t in s['teams'] for s in out[-1] for t in teams) or met[0]['day'] > max(s['games'][-1]['day'] for s in out[-1]):
            out.append([])
        out[-1].append(series)
    result = []
    for i, found in enumerate(out, 1):
        few = len(found)
        # One series with a bigger round after it is the game to get in
        usual = 'Quarterfinals' if few > 2 else 'Semifinals' if few == 2 else 'Wild Card' if i < len(out) and len(out[i]) > 1 or i == 1 else 'Championship Series'
        chosen = _choices(names, i, usual, 1 if usual == 'Wild Card' else 7)
        best = chosen['best']
        after = {t for later in out[i:] for s in later for t in s['teams']}
        for s in found:
            s['winner'] = next((t for t in s['teams'] if s['wins'][t] > best // 2 or t in after), '')
        result.append({**chosen, 'series': found})
    # Put each series beside the one its winner goes to
    for r, later in zip(result[-2::-1], result[:0:-1]):
        place = {t: n for n, s in enumerate(later['series']) for t in s['teams']}
        r['series'].sort(key=lambda s: min(place.get(t, 99) for t in s['teams']))
    return result


def words(series, best, short):
    """'Majors lead series 2-1', or '' before anyone has won. short turns a team into its nickname."""
    a, b = sorted(series['teams'], key=lambda t: -series['wins'][t])
    high, low = series['wins'][a], series['wins'][b]
    if not high:
        return ''
    if best == 1:
        return f'{short(a)} win'
    return f'Series tied {high}-{low}' if high == low else f"{short(a)} {'win' if high > best // 2 else 'lead'} series {high}-{low}"
