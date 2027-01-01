"""Player details, stadiums and head-to-head results from the CBL. Loaded in the background,
so nothing that asks ever waits on the network."""
import re
import threading
import time

import cbl_feed
from live_stats import plain

KEEP_SECONDS = 3600
RETRY_SECONDS = 60
PLACES = {'ON': 'Ontario', 'QC': 'Quebec', 'BC': 'British Columbia', 'AB': 'Alberta', 'SK': 'Saskatchewan', 'MB': 'Manitoba',
          'NB': 'New Brunswick', 'NS': 'Nova Scotia', 'PE': 'PEI', 'PEI': 'PEI', 'NL': 'Newfoundland', 'DR': 'Dominican Republic'}
COUNTRIES = {'DO': 'Dominican Republic', 'JP': 'Japan', 'CU': 'Cuba', 'VE': 'Venezuela', 'PA': 'Panama', 'KR': 'South Korea',
             'MX': 'Mexico', 'US': 'USA', 'CA': '', 'Canada': ''}

_lock = threading.Lock()
_kept = {}                  # what -> (when it may be asked for again, the reply)


def _cached(what, load, empty):
    with _lock:
        due, value = _kept.get(what, (0, empty))
        if time.time() < due:
            return value
        _kept[what] = (time.time() + RETRY_SECONDS, value)

    def run():
        try:
            found = load()
        except cbl_feed.FeedError as e:
            print(f'[CBL] {what[0]}: {e}')
            return
        with _lock:
            _kept[what] = (time.time() + KEEP_SECONDS, found)
    threading.Thread(target=run, daemon=True).start()
    return value


def height(text):
    """6'2" from any of the ways the CBL writes it: 6'2", 6-2 or 6.02."""
    m = re.match(r'\s*(\d)\D+(\d{1,2})', str(text or ''))
    return f"{m[1]}'{int(m[2])}\"" if m and int(m[2]) < 12 else ''


def weight(text):
    m = re.match(r'\s*(\d{3})', str(text or ''))
    return f'{m[1]} lbs' if m else ''


def hometown(row):
    place = ' '.join(str(row.get('birthplace') or '').split()).strip(' ,')
    if not place:
        return ''
    city, comma, region = place.rpartition(', ')
    if comma:
        return f'{city}, {PLACES.get(region, region)}'
    region = str(row.get('home_state_province') or '').strip()
    country = str(row.get('home_country') or '').strip()
    region = PLACES.get(region, region) or COUNTRIES.get(country, country)
    return f'{place}, {region}' if region and region != place else place


def _load_players():
    found = {}
    for row in cbl_feed.league('feed/public-players', 'players'):
        name = cbl_feed.career_name(f"{row.get('first_name') or ''} {row.get('last_name') or ''}")
        details = {'height': height(row.get('height')), 'weight': weight(row.get('weight')), 'hometown': hometown(row)}
        if name:
            found.setdefault(name, []).append((str(row.get('current_team_name') or ''), {**details, 'row': row}))
    return found


def details(name, team=''):
    """{height, weight, hometown}, or {} when the CBL has none or two players share the name."""
    fits = _cached(('player details',), _load_players, {}).get(cbl_feed.career_name(name), [])
    if len(fits) > 1:
        fits = [f for f in fits if plain(f[0]) == plain(team)]
    found, mine = fits[0][1] if len(fits) == 1 else {}, typed(name, team)
    if mine:
        line = {**found.get('row', {}), **mine}
        return {**found, 'height': height(line.get('height')), 'weight': weight(line.get('weight')), 'hometown': hometown(line), 'row': line}
    return found


def typed(name, team=''):
    """What someone typed over the CBL's line on the Teams tab. The scoreboard puts its own in place of this."""
    return {}


def row(name, team=''):
    """A player's line: the CBL's, with anything typed on the Teams tab in place of it. {} when there is neither."""
    mine = typed(name, team)
    return {**listing(name, team), **mine} if mine else listing(name, team)


def listing(name, team=''):
    """The CBL's whole line for a player, or {}. A player spelled another way is found when only one fits."""
    found = _cached(('player details',), _load_players, {})
    fits = found.get(cbl_feed.match_name(name, found)) or []
    fits = [f for f in fits if plain(f[0]) == plain(team)] or fits
    return fits[0][1].get('row') or {} if len(fits) == 1 else {}


def photo(name, team=''):
    """The web address of the CBL's photo of a player, or ''."""
    return row(name, team).get('headshot_url') or ''


def listed():
    """Whether the CBL's list of players is here yet. If not it starts loading."""
    return bool(_cached(('player details',), _load_players, {}))


def page(player_id):
    """A player's own page: awards, notes and every game. None until the CBL has answered."""
    return _cached(('player page', player_id), lambda: cbl_feed.player_profile(player_id), None) if player_id else None


def page_of(name, team=''):
    line = row(name, team)
    return page(line.get('csv_player_id') or line.get('id'))


def warm(players):
    """Read the pages of [(name, team)] ahead of time, one each time this is called."""
    for name, team in players:
        line = row(name, team)
        player_id = line.get('csv_player_id') or line.get('id')
        if player_id and time.time() >= _kept.get(('player page', player_id), (0,))[0]:
            page(player_id)
            return


# The CBL's rosters don't list head coaches. These are right as of December 2026, and a name typed for a team is used in place of its one here.
# since is the first season. started is for someone who took over during one, and owner goes in front of the job.
# record is their regular season wins and losses before the season in year. The CBL has every full season from FULL_SEASONS on, so those add themselves.
FULL_SEASONS = 2026
COACHES = {
    'BARRIEBAYCATS': {'name': 'Josh Matlow', 'since': 2021, 'record': '112-85', 'year': 2026},
    'BRANTFORDREDSOX': {'name': 'Terry Smith', 'since': 2025, 'owner': 'Team owner', 'record': '12-30', 'year': 2026},
    'CHATHAMKENTBARNSTORMERS': {'name': 'Dom Dinelle', 'since': 2026, 'owner': 'Team co-owner'},
    'GUELPHROYALS': {'name': 'Brian Sewell', 'since': 2027},
    'HAMILTONCARDINALS': {'name': 'Luis Bernardo', 'since': 2025, 'started': 'July 2025', 'record': '11-7', 'year': 2026},
    'KITCHENERPANTHERS': {'name': 'Shanif Hirani', 'since': 2026, 'started': 'August 2026', 'record': '6-8', 'year': 2027},
    'LONDONMAJORS': {'name': 'Roop Chanderdat', 'since': 2006, 'owner': 'Team co-owner', 'record': '425-283', 'year': 2026},
    'TORONTOMAPLELEAFS': {'name': 'Andrew White', 'since': 2027},
    'WELLANDJACKFISH': {'name': 'Brian Essery', 'since': 2019, 'record': '159-75', 'year': 2026},
}


def seasons(since, year):
    """How many seasons someone who started in one year has had, counting this one. The league cancelled 2020."""
    return year - since + 1 - (since <= 2020 < year)


def manager(team, season):
    """The team's manager on this season's CBL roster, or '' when it lists none or more than one."""
    rows = _cached(('managers',), lambda: [p for p in cbl_feed.league('players', 'players') if p.get('position') == 'MG'], [])
    names = {str(p.get('fullName') or '').strip() for p in rows if p.get('season') == season and plain(p.get('teamName')) == plain(team)}
    return names.pop() if len(names) == 1 else ''


def stadium(team):
    """(stadium, city), either of them blank."""
    rows = _cached(('teams',), lambda: cbl_feed.league('teams', 'teams'), [])
    row = next((r for r in rows if plain(r.get('teamName')) == plain(team)), {})
    return row.get('stadiumName') or '', row.get('city') or ''


def _playoffs(year):
    """The year's playoff games as {(day, the two teams)}. None until the CBL has answered."""
    rows = _cached(('playoffs', year), lambda: cbl_feed.league('feed/game-ids', 'ids', seasonYear=year, **{'from': f'{year}-04-01', 'to': f'{year}-12-31'}), None)
    if rows is None:
        return None
    return {(str(r.get('gameDate'))[:10], frozenset((r.get('awayTeam'), r.get('homeTeam')))) for r in rows if 'playoff' in (r.get('eventType') or '')}


def meetings(year, team1, team2):
    """This year's finished games between two teams, latest first, each marked if it was a playoff game. None until the CBL has answered."""
    rows = _cached(('head to head', year, *sorted((team1, team2))),
                   lambda: cbl_feed.league('feed/head-to-head', 'games', seasonYear=year, team1=team1, team2=team2), None)
    playoffs = _playoffs(year)
    if rows is None or playoffs is None:
        return None
    done = [{**r, 'playoff': (str(r.get('game_date'))[:10], frozenset((r.get('away_team_name'), r.get('home_team_name')))) in playoffs} for r in rows if isinstance(r.get('away_score'), int) and isinstance(r.get('home_score'), int)
            and r['away_score'] != r['home_score']]
    return sorted(done, key=lambda r: str(r.get('game_date') or ''), reverse=True)
