"""Who is on each team now, worked out the way the CBL's own Active Rosters page does it: the roster each team
started the season with, then every signing, release, trade and list move since. The CBL's plain list of players
keeps everyone who was carried over, so it still has players who were released."""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import cbl_feed
from live_stats import plain

START = 'https://wbxajvgduyqycpajxkco.supabase.co/rest/v1/rpc/get_prepared_league_season_roster'
KEEP_SECONDS, RETRY_SECONDS = 600, 60
ACTIVE, INACTIVE, INJURED, GONE = 'active', 'inactive', 'injured', 'gone'
MOVES = {'signing': ACTIVE, 'return-from-injured-list': ACTIVE, 'return-to-active-roster': ACTIVE, 'inactive': INACTIVE,
         'injured-list': INJURED, 'release': GONE, 'trade-to-another-league': GONE}
NOT_A_PLAYER = re.compile(r'consideration|draft pick|to be named|future', re.I)

_lock = threading.Lock()
_kept = {}                  # season -> (when to ask again, the rosters or None)


def named(text):
    """The players in a transaction's words: 'Sign Al One and Bo Two', 'Move to Inactive List. Cy Three'."""
    text = ' '.join(str(text or '').split())
    one = re.match(r'Trade to Another League:? (.+?) to ', text, re.I) or re.search(r'Move (?:(?:to|from) )?(?:Inactive|Injured) List\.? (.+)', text, re.I)
    if not one:
        text = re.sub(r'^(?:Junior Call Up|Re-sign|Sign|Release|Ink|Activate|Acquire) ', '', text, flags=re.I)
    found = [one[1]] if one else re.split(r'\s*[,&]\s*|\s+and\s+', text)
    return [n.strip() for n in found if _a_player(n)]


def _a_player(name):
    return len(str(name or '').split()) > 1 and not NOT_A_PLAYER.search(name)


def changes(move):
    """[(name, what they are now)] for one transaction, for the team it is listed under."""
    if move.get('type') == 'trade':
        deal = cbl_feed.group(move, 'tradeMetadata')
        return [(p['name'], now) for key, now in (('sent_players', GONE), ('acquired_players', ACTIVE)) for p in cbl_feed.rows(deal, key) if _a_player(p.get('name'))]
    now = MOVES.get(move.get('type'))
    words = move.get('description') or ''
    return [] if not now or re.match('exercised', str(words), re.I) else [(n, now) for n in named(words)]


def _came(move):
    """{day, trade, team} for someone a transaction brought in: when, and who they were traded from."""
    day = str(move.get('date') or '')[:10]
    if move.get('type') not in ('signing', 'trade') or not re.fullmatch(r'\d{4}-\d\d-\d\d', day):
        return None
    return {'day': day, 'trade': move['type'] == 'trade', 'team': ' '.join(str(cbl_feed.group(move, 'tradeMetadata').get('other_team') or '').split())}


def after(start, moves):
    """{career name: {name, status}} for one team, from its starting roster and its transactions in any order.
    came says how anyone who was brought in since got there."""
    team = {cbl_feed.career_name(name): {'name': name, 'status': status} for name, status in start}
    # On the same day a release counts last, as it does on the CBL's page
    for move in sorted(moves, key=lambda m: (str(m.get('date') or '')[:10], MOVES.get(m.get('type')) == GONE)):
        for name, now in changes(move):
            key = cbl_feed.match_name(name, team)
            key = key if key in team else cbl_feed.career_name(name)
            was, came = team.get(key, {}), _came(move) if now == ACTIVE else None
            team[key] = {**was, 'name': name if now == ACTIVE or not was else was['name'], 'status': now}
            # Some trades are listed as a signing as well
            if came and not (was.get('came', {}).get('trade') and was['came']['day'] == came['day']):
                team[key]['came'] = came
    return team


def _start(year, team, headers):
    try:
        resp = requests.get(START, params={'p_year': year, 'p_team_id': team}, headers=headers, timeout=10)
        reply = resp.json() if resp.ok else None
    except (requests.RequestException, ValueError):
        reply = None
    if not isinstance(reply, dict):
        raise cbl_feed.FeedError('The CBL rosters are not answering')
    return [(f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip(), p.get('roster_status') or ACTIVE) for p in cbl_feed.rows(reply, 'players')]


def _load(season, teams, headers):
    """{team id: {career name: {name, status, position, number}}}, or None for a season the CBL hasn't set up this way."""
    year = re.search(r'\d{4}', season)
    if not year:
        return None
    with ThreadPoolExecutor(4) as pool:
        starts = dict(zip(teams, pool.map(lambda t: _start(year[0], t, headers), teams)))
    if not any(starts.values()):
        return None
    moves = [m for m in cbl_feed.league('transactions', 'transactions') if str(m.get('seasonYear')) == year[0]]
    found = {t: after(start, [m for m in moves if str(m.get('teamId') or '').upper() == t]) for t, start in starts.items() if start}
    known = {}
    for p in cbl_feed.league('feed/public-players', 'players'):
        known.setdefault(cbl_feed.career_name(f"{p.get('first_name') or ''} {p.get('last_name') or ''}"), []).append(p)
    for team_id, team in found.items():
        for key, p in team.items():
            rows = known.get(key) or known.get(cbl_feed.match_name(key, known)) or []
            if len(rows) > 1:                       # two players with one name: this team's, or neither
                rows = [r for r in rows if str(r.get('current_team_id') or '').upper() == team_id]
            row = rows[0] if len(rows) == 1 else {}
            number = row.get('jersey_number')
            p.update(position=str(row.get('position') or '').upper(), number=str(number).strip() if number not in (None, '') else '')
    return found


def now(season, teams, headers):
    """The rosters, asked for again every ten minutes. The last ones stay if the CBL stops answering. None if there are none."""
    with _lock:
        due, found = _kept.get(season, (0, None))
        if time.time() < due:
            return found
        try:
            found, wait = _load(season, list(teams), headers), KEEP_SECONDS
        except cbl_feed.FeedError as e:
            print(f'[Roster] {e}')
            wait = RETRY_SECONDS
        _kept[season] = (time.time() + wait, found)
        return found


def kept(season):
    """What now() found last, without waiting."""
    return _kept.get(season, (0, None))[1]


def status(team, name):
    """A player's standing in one team's roster, or '' for someone it doesn't mention."""
    return (team.get(cbl_feed.match_name(name, team)) or {}).get('status', '') if name else ''


def numbers(team, worn):
    """{name: number}: what the team wore in its latest game, then what the CBL lists for everyone else. A number
    someone wore in that game isn't given to another player as well."""
    seen, taken = {plain(n) for n in worn}, {str(v) for v in worn.values()}
    return {**{p['name']: p['number'] for p in team.values() if p['status'] == ACTIVE and p['number'] and plain(p['name']) not in seen and p['number'] not in taken}, **worn}
