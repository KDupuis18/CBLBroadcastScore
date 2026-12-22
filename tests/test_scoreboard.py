import io
import os
import shutil
import sys
import tempfile
import types
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_work = tempfile.mkdtemp()
# config.json is looked for next to the script, so run from a copy
for f in os.listdir(ROOT):
    if f.endswith('.py') or f == 'index.html':
        shutil.copy(os.path.join(ROOT, f), _work)
sys.path.insert(0, _work)
os.chdir(_work)

import requests

calls = []
def fake_get(url, params=None, **kw):
    calls.append((url, params))
    if ':8088' in url:
        return types.SimpleNamespace(ok=fake_get.vmix_ok, status_code=200)
    raise requests.ConnectionError('offline')
fake_get.vmix_ok = True
requests.get = fake_get

import baseball_scoreboard as sb
import live_stats
import lineup_photo


@pytest.fixture
def client():
    c = sb.app.test_client()
    c.post('/api/reset')
    sb.batter_graphic.update(source='season', stats=['AVG', 'HR', 'RBI', 'OPS'], layout='full')
    for side in ('away', 'home'):
        sb.game_state[side]['lineup'] = sb.init_lineup()
        sb.game_state[side]['pitchers'] = []
    calls.clear()
    return c


def setup_game(c, **over):
    body = {
        'away': {'name': 'London Majors', 'abbr': 'LDN',
                 'lineup': [{'name': f'Away Player{i}', 'number': i, 'position': 'cf'} for i in range(1, 10)],
                 'pitcher': {'name': 'Al Arm', 'number': '30'}},
        'home': {'name': 'Barnstormers', 'abbr': 'CKB',
                 'lineup': [{'name': f'Home Hitter{i}', 'number': i, 'position': '1b'} for i in range(1, 10)],
                 'pitcher': {'name': 'Bo Bullpen', 'number': '31'}},
        'umpires': {'home': 'Pat Plate', 'first': 'Fin First'},
        'broadcasters': [{'name': 'Ann', 'role': 'Play-by-Play'}, {'name': 'Bob', 'role': 'Analyst'}],
        **over}
    return c.post('/api/game-setup', json=body)


def fields(c, fmt='json'):
    return c.get(f'/api/currentbatter.{fmt}').get_json()


def line(name='Away Player1', **kw):
    return {'name': name, 'number': '', 'pa': None,
            **dict.fromkeys(('ab', 'r', 'h', '2b', '3b', 'hr', 'rbi', 'bb', 'k', 'sb', 'hbp', 'sac'), 0), **kw}


def box(batters=(), pitchers=()):
    return {'away': {'batters': list(batters), 'pitchers': []},
            'home': {'batters': [], 'pitchers': list(pitchers)}}


# ── Current batter ───────────────────────────────────────────────────────────
def test_current_batter_follows_the_half_inning(client):
    setup_game(client)
    assert fields(client)['name'] == 'Away Player1'
    client.post('/api/next-batter')
    assert fields(client)['name'] == 'Away Player2'
    client.post('/api/change-inning')
    f = fields(client)
    assert (f['name'], f['side'], f['team_abbr']) == ('Home Hitter1', 'home', 'CKB')


def test_old_batter_files_are_gone(client):
    for u in ('homebatter.csv', 'awaybatter.xml', 'homebatter.json'):
        assert client.get('/api/' + u).status_code == 404


def test_csv_and_xml_carry_the_same_fields(client):
    import csv
    setup_game(client)
    sb.game_state['away']['lineup'][0]['name'] = 'Al "Ace", Jr & Co'
    want = {k: str(v) for k, v in fields(client).items()}
    rows = dict(list(csv.reader(io.StringIO(client.get('/api/currentbatter.csv').text)))[1:])
    root = ET.fromstring(client.get('/api/currentbatter.xml').data)
    assert rows == want
    assert {r.find('Field').text: r.find('Value').text or '' for r in root} == want


def test_stat_sources(client):
    setup_game(client)
    p = sb.game_state['away']['lineup'][0]
    p.update(season_ab=6, season_h=2, season_hr=1, season_rbi=3, season_gp=2,
             career_games=50, career_ab=100, career_h=30, career_hr=9, career_rbi=20)
    sb._last_season_cache[sb.LAST_SEASON] = {'away player1': {
        **{k: 7 for k in ('season_hr', 'season_rbi', 'season_h', 'season_2b', 'season_3b', 'season_runs',
                          'season_sb', 'season_bb', 'season_ab')},
        'season_gp': 34, 'season_avg': '.333', 'season_obp': '.400', 'season_slg': '.500', 'season_ops': '.900'}}
    f = fields(client)
    assert (f['stat1_label'], f['stat1_value'], f['stat2_value']) == ('AVG', '.333', 1)
    assert f['stat_title'] == f['lt_bar'] == 'This Season (2 Games)'

    client.post('/api/hit', json={'type': 'double'})
    client.post('/api/batter-graphic', json={'source': 'last_season', 'stats': ['HR', 'AVG']})
    f = fields(client)
    assert (f['stat1_value'], f['stat2_value'], f['stat3_label']) == (7, '.333', '')
    assert f['stat_title'].endswith('Season (34 Games)') and f['season_avg'] == '.429'

    client.post('/api/batter-graphic', json={'source': 'today', 'stats': ['AVG', 'SLG', '2B']})
    f = fields(client)
    assert (f['stat1_value'], f['stat2_value'], f['stat3_value']) == ('1.000', '2.000', 1)
    client.post('/api/batter-graphic', json={'source': 'career', 'stats': ['H', 'OBP']})
    f = fields(client)
    assert (f['stat1_value'], f['stat2_value'], f['single_line']) == (31, '-', '31 H')


def test_missing_last_season_does_not_block_or_crash(client):
    setup_game(client)
    sb._last_season_cache.clear()
    client.post('/api/batter-graphic', json={'source': 'last_season'})
    f = fields(client)
    assert f['stat1_value'] == '-' and f['stat_title'].startswith('No ')


def test_rates_round(client):
    assert sb._fmt_avg(2, 7) == '.286'
    assert sb.format_combined_slg({'season_ab': 2, 'season_h': 2, 'season_hr': 2}) == '4.000'


# ── vMix single line ─────────────────────────────────────────────────────────
def test_layout_sends_its_commands(client):
    sb.vmix_config['single_line_commands'] = [
        'SetTextVisibleOff&Input=Lower Third&SelectedName=Stat1.Text',
        'http://1.2.3.4:9/api/?Function=SetImageVisibleOff&Input=5&SelectedName=Bar.Source']
    r = client.post('/api/batter-graphic', json={'layout': 'single'}).get_json()
    assert r['vmix'] == {'sent': 2, 'total': 2, 'error': ''}
    vmix = [c for c in calls if ':8088' in c[0]]
    assert vmix[0][0].endswith('/api/?Function=SetTextVisibleOff&Input=Lower%20Third&SelectedName=Stat1.Text')
    assert '127.0.0.1' in vmix[1][0]
    sb.vmix_config['single_line_commands'] = []
    assert client.post('/api/batter-graphic', json={'layout': 'single'}).get_json()['vmix']['total'] == 0


@pytest.mark.parametrize('bad', [{'source': 'x'}, {'layout': 'x'}, {'stats': []}, {'stats': ['ERA']}, {'stats': ['HR', 'HR']}])
def test_graphic_rejects_bad_input(client, bad):
    assert client.post('/api/batter-graphic', json=bad).status_code == 400


# ── Game setup ───────────────────────────────────────────────────────────────
def test_setup_round_trip_and_gameinfo(client):
    assert client.get('/api/game-setup').get_json()['setup']['complete'] is False
    assert setup_game(client).get_json()['success']
    d = client.get('/api/game-setup').get_json()
    assert d['setup']['complete'] and d['away']['lineup'][0]['position'] == 'CF'
    assert d['home']['pitcher']['name'] == 'Bo Bullpen'
    info = client.get('/api/gameinfo.json').get_json()
    assert info['umpires_line'] == 'HP: Pat Plate   1B: Fin First'
    assert info['broadcasters_line'] == 'Ann & Bob' and info['broadcaster2_role'] == 'Analyst'


def test_resaving_setup_mid_game_keeps_stats(client):
    setup_game(client)
    client.post('/api/hit', json={'type': 'single'})
    order = [{'name': f'Away Player{i}'} for i in (2, 1, 3, 4, 5, 6, 7, 8)] + [{'name': 'New Guy'}]
    setup_game(client, away={'name': 'London Majors', 'lineup': order, 'pitcher': {'name': 'Al Arm'}})
    lineup = sb.game_state['away']['lineup']
    assert (lineup[1]['name'], lineup[1]['hits'], lineup[8]['hits']) == ('Away Player1', 1, 0)
    assert len(sb.game_state['away']['pitchers']) == 1


def test_setup_rejects_duplicates_and_missing_team(client):
    assert setup_game(client, away={'name': 'A', 'lineup': [{'name': 'X Y'}, {'name': 'x y'}]}).status_code == 400
    assert setup_game(client, home={'name': ''}).status_code == 400


def test_new_game_clears_every_daily_stat(client):
    setup_game(client)
    client.post('/api/hit', json={'type': 'hr'})
    client.post('/api/reset')
    p = sb.game_state['away']['lineup'][0]
    assert p['name'] and not any(p[k] for k in ('hits', 'at_bats', 'plate_appearances', 'rbi', 'runs', 'sb'))


# ── Team library ─────────────────────────────────────────────────────────────
def test_team_assets(client):
    t = client.post('/api/teams', json={'name': 'Test Nine', 'primary': '#112233'}).get_json()['team']
    up = lambda name, kind, label='': client.post(f"/api/teams/{t['id']}/assets", data={
        'file': (io.BytesIO(b'img'), name), 'kind': kind, 'label': label})
    logo = up('logo.png', 'logo').get_json()['asset']
    up('x.jpg', 'headshot', 'Away Player1')
    assert client.get(logo['url']).data == b'img'
    assert up('evil.html', 'logo').status_code == 400 and up('evil.svg', 'other').status_code == 400
    assert client.get(f"/team-files/{t['id']}/../teams.json").status_code == 404
    setup_game(client, away={'name': 'Test Nine', 'lineup': [{'name': 'Away Player1'}]})
    info = client.get('/api/gameinfo.json').get_json()
    assert os.path.isfile(info['away_logo']) and info['away_primary'] == '#112233'
    assert os.path.isfile(fields(client)['headshot'])
    assert client.get('/api/linescore.json').get_json()['away_logo'] == logo['url']
    assert sb.TeamLibrary(sb.team_library.root).get(t['id'])['assets']
    client.delete(f"/api/teams/{t['id']}")
    assert not os.path.exists(os.path.join(sb.team_library.root, t['id']))
    assert client.post('/api/teams', json={'id': '../x', 'name': 'Bad'}).status_code == 400


# ── Live stats ───────────────────────────────────────────────────────────────
def test_live_fills_stats_and_nothing_else(client):
    setup_game(client)
    client.post('/api/ball')
    before = {k: sb.game_state[k] for k in ('balls', 'strikes', 'outs', 'inning', 'bases')}
    sb.live_status.update(first_sync=False, version=0)
    sb.live_apply(box([line(ab=3, h=2, **{'2b': 1}, k=1, rbi=2, r=1)],
                      [line('Bo Bullpen', outs=7, pitches=40, strikes=25, k=3)]))
    p = sb.game_state['away']['lineup'][0]
    assert (p['at_bats'], p['hits'], p['rbi'], p['runs']) == (3, 2, 2, 1)
    assert fields(client)['game_line'] == '2 for 3, Double, Single, Strikeout, 2 RBI, Run'
    assert {k: sb.game_state[k] for k in before} == before
    assert sb.game_state['away']['score'] == {'R': 0, 'H': 0, 'E': 0}
    arm = sb.game_state['home']['pitchers'][0]
    assert (arm['strikeouts'], arm['outs_recorded'], arm['pitch_count']) == (3, 7, 40)


def test_stalled_feed_never_erases_manual_scoring(client):
    setup_game(client)
    client.post('/api/hit', json={'type': 'single'})
    for _ in range(3):
        sb.live_apply(box([line()]))
    assert sb.game_state['away']['lineup'][0]['hits'] == 1
    assert sb.live_status['kept'] == ['Away Player1']
    sb.live_apply(box([line(ab=2, h=1)]))
    assert sb.game_state['away']['lineup'][0]['at_bats'] == 2


def test_lower_rbi_accepted_only_after_feed_moves_on():
    p = {**sb.init_lineup()[0], 'plate_appearances': 1, 'at_bats': 1, 'hits': 1, 'rbi': 1}
    feed = line(ab=1, h=1)
    assert live_stats.merge_batter(p, feed, 1, now=0) is None
    assert live_stats.merge_batter(p, feed, 1, now=999) is None
    assert live_stats.merge_batter(p, feed, 2, now=30) is None
    assert live_stats.merge_batter(p, feed, 2, now=61) == {}
    assert p['rbi'] == 0


def test_manual_edit_locks_player_until_released(client):
    setup_game(client)
    sb.live_status['enabled'] = True
    client.post('/api/edit-player-stats', json={'team': 'away', 'index': 0, 'at_bats': 1, 'hits': 1, 'game_stats': {'1B': 1}})
    sb.live_apply(box([line(ab=4)]))
    assert sb.game_state['away']['lineup'][0]['at_bats'] == 1
    assert client.get('/api/state').get_json()['live']['locked'][0]['name'] == 'Away Player1'
    client.post('/api/live/unlock', json={'side': 'away', 'kind': 'lineup', 'index': 0})
    sb.live_apply(box([line(ab=4)]))
    assert sb.game_state['away']['lineup'][0]['at_bats'] == 4


def test_name_matching():
    lines = [line('Smith, José'), line('Jake Smith'), line("Tim O'Neil")]
    assert live_stats.find_line({'name': 'Jose Smith'}, lines) is lines[0]
    assert live_stats.find_line({'name': 'J. Smith'}, lines) is None
    assert live_stats.find_line({'name': 'Tim ONeil'}, lines) is lines[2]


# ── Lineup photo ─────────────────────────────────────────────────────────────
def fake_claude(stop='end_turn'):
    def parse(output_format, **kw):
        out = output_format(batters=[{'name': 'J. Smith', 'number': '4', 'position': 'SS'},
                                     {'name': 'Zed Unknown', 'number': '', 'position': ''}],
                            starting_pitcher={'name': 'Marcus Boydd', 'number': '22'}, unsure=['#2'])
        return types.SimpleNamespace(stop_reason=stop, parsed_output=out)
    return types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(parse=parse)))


def test_photo_result_uses_roster_names():
    pytest.importorskip('anthropic')
    d = lineup_photo.read_lineup(b'x', 'image/jpeg', roster=['Jordan Smith', 'Marcus Boyd'], client=fake_claude())
    assert len(d['batters']) == 9
    assert (d['batters'][0]['name'], d['batters'][0]['read_as']) == ('Jordan Smith', 'J. Smith')
    assert not d['batters'][1]['matched'] and d['pitcher']['name'] == 'Marcus Boyd'
    with pytest.raises(lineup_photo.LineupPhotoError):
        lineup_photo.read_lineup(b'x', 'image/jpeg', client=fake_claude('refusal'))


def test_photo_numeric_positions_and_conflicts():
    pytest.importorskip('anthropic')
    # Modelled on a corrected CBL card: position numbers, and a surname written over a crossed-out player
    card = [('Canice Ejoh', '7', '8'), ('Noel McGarry Doyle', '95', 'DH'), ('Francisco Hernandez', '0', '6'),
            ('Barker', '32', '4'), ('Clayton Keyes', '23', '7')]
    roster = ['Canice Ejoh', 'Noel McGarry Doyle', 'Francisco Hernandez', 'Brandon Hernandez', 'Carson Barker',
              'Clayton Keyes', 'Frank Garces']

    def read(rows):
        def parse(output_format, **kw):
            return types.SimpleNamespace(stop_reason='end_turn', parsed_output=output_format(
                batters=[dict(zip(('name', 'number', 'position'), r)) for r in rows],
                starting_pitcher={'name': 'Frank Garces', 'number': '97'}, unsure=[]))
        client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(parse=parse)))
        return lineup_photo.read_lineup(b'x', 'image/jpeg', roster=roster, client=client)

    d = read(card)
    assert [b['position'] for b in d['batters'][:5]] == ['CF', 'DH', 'SS', '2B', 'LF']
    assert d['batters'][3]['name'] == 'Carson Barker' and all(b['matched'] for b in d['batters'][:5])
    assert d['unsure'] == []
    assert read(card + [('Someone Else', '7', '4')])['unsure'] == ['#7 worn by two players', '2B played by two players']


# ── Existing screens still answer ────────────────────────────────────────────
def test_existing_outputs(client):
    setup_game(client)
    for u in ('state', 'vmix', 'scoreboard.json', 'scoreboard.csv', 'scoreboard.xml', 'homerun.csv', 'homerun.xml',
              'homepitcher.csv', 'awaypitcher.xml', 'linescore.csv', 'linescore.xml', 'milestone.csv', 'config',
              'highlight/state', 'warming-up/state', 'list-games', 'warming-up-pitchers', 'highlight-batters'):
        assert client.get('/api/' + u).status_code == 200, u
    for u in ('/setup', '/linescore.html', '/warming-up.html', '/highlight.html'):
        assert client.get(u).status_code == 200, u


# ── CBL feed ─────────────────────────────────────────────────────────────────
import datetime
import cbl_feed

SNAPSHOT = {'snapshot': {'liveGame': {
    'balls': 3, 'outs': 2, 'homeScore': 9,
    'playerRegistry': {
        'a': {'name': 'Away Player1', 'team': 'away', 'jerseyNumber': '1'},
        'b': {'name': 'On Bench', 'team': 'away', 'jerseyNumber': None},
        'p': {'name': 'Bo Bullpen', 'team': 'home', 'jerseyNumber': '31'}},
    'playerBattingStats': {
        'a': {'plateAppearances': 5, 'atBats': 4, 'hits': 1, 'doubles': 1, 'rbi': 2, 'walks': 0,
              'strikeoutsLooking': 1, 'strikeoutsSwinging': 0, 'sacrificeFlies': 1, 'sacrificeBunts': 0},
        'b': {'plateAppearances': 0}, 'p': {'plateAppearances': 0}},
    'playerPitchingStats': {'p': {'battersFaced': 5, 'outs': 4, 'strikeouts': 1, 'hits': 1, 'pitchCount': 20, 'strikes': 12}},
    'atBats': [{'batterId': 'a', 'outcome': o, 'isComplete': True}
               for o in ('double', 'ground_out', 'line_out', 'strikeout_looking', 'sacrifice_fly')]}}}


def test_feed_parses_players_and_ignores_game_state(client):
    parsed = cbl_feed.parse_box(SNAPSHOT)
    assert set(parsed) == {'away', 'home'} and set(parsed['away']) == {'batters', 'pitchers'}
    assert [b['name'] for b in parsed['away']['batters']] == ['Away Player1']
    assert [p['name'] for p in parsed['home']['pitchers']] == ['Bo Bullpen']
    setup_game(client)
    sb.live_status.update(first_sync=True, version=0)
    sb.live_apply(parsed)
    p = sb.game_state['away']['lineup'][0]
    assert (p['at_bats'], p['hits'], p['rbi'], p['plate_appearances']) == (4, 1, 2, 5)
    assert {k: v for k, v in p['game_stats'].items() if v} == {'2B': 1, 'K': 1, 'SAC': 1, 'GO': 1, 'FO': 1}
    assert (sb.game_state['balls'], sb.game_state['outs'], sb.game_state['home']['score']['R']) == (0, 0, 0)


def test_feed_before_first_pitch_is_a_readable_error():
    for empty in (None, {}, {'snapshot': {'liveGame': None}}):
        with pytest.raises(cbl_feed.FeedError, match='not started'):
            cbl_feed.parse_box(empty)


def test_todays_games(monkeypatch):
    def g(i, day, status='live', kind='production'):
        return {'publicGameId': i, 'gameDate': day, 'status': status, 'gameType': kind,
                'awayTeam': 'A', 'homeTeam': 'B', 'gameTime': '7:05 PM'}
    monkeypatch.setattr(cbl_feed, '_get', lambda *a, **k: {'items': [
        g('now', '2027-06-02'), g('late', '2027-06-01'), g('done', '2027-06-01', 'completed'),
        g('test', '2027-06-02', kind='practice'), g('next', '2027-06-03')]})
    games = cbl_feed.list_games(today=datetime.date(2027, 6, 2))
    assert [x['id'] for x in games] == ['now', 'late']
    assert games[0]['label'] == 'A at B, 7:05 PM'


def test_season_follows_the_league_unless_pinned(monkeypatch):
    monkeypatch.setattr(cbl_feed, 'current_season', lambda: '2030 Summer')
    before = sb._league_season
    try:
        monkeypatch.setattr(sb, 'load_config', lambda: {})
        sb.follow_league_season()
        assert (sb.SUPABASE_SEASON, sb.LAST_SEASON) == ('2030 Summer', '2029 Summer')
        monkeypatch.setattr(sb, 'load_config', lambda: {'supabase_season': '2026 Summer'})
        sb._apply_config()
        assert (sb.SUPABASE_SEASON, sb.LAST_SEASON) == ('2026 Summer', '2025 Summer')
    finally:
        monkeypatch.setattr(sb, 'load_config', lambda: {})
        sb._league_season = before
        sb._apply_config()


# ── Lineups and rosters from the CBL ─────────────────────────────────────────
def gameday(lineup=True):
    def team(name, first):
        return {'name': name, 'roster': [{'name': f'{first} One', 'jerseyNumber': '7', 'position': 'OF'},
                                         {'name': f'{first} Two', 'jerseyNumber': None, 'position': 'P'}],
                'startingLineup': [{'name': f'{first} One', 'jerseyNumber': '7', 'position': 'cf', 'battingOrder': 2}] if lineup else [],
                'startingPitcher': {'name': f'{first} Two', 'jerseyNumber': None, 'position': 'P'} if lineup else None}
    return {'snapshot': {'awayTeam': team('London Majors', 'Al'), 'homeTeam': team('Barrie Baycats', 'Bo'),
                         'setup': {'scorekeeper': 'private@example.com',
                                   'umpireAssignments': {'homePlate': 'Pat Plate'} if lineup else None}}}


def test_cbl_lineups(client, monkeypatch):
    monkeypatch.setattr(cbl_feed, '_get', lambda *a, **k: gameday())
    r = client.get('/api/cbl-lineups?game_id=x')
    d = r.get_json()
    assert len(d['away']['lineup']) == 9 and d['away']['lineup'][0]['name'] == ''
    assert d['away']['lineup'][1] == {'name': 'Al One', 'number': '7', 'position': 'CF'}
    assert d['home']['pitcher']['name'] == 'Bo Two' and d['umpires']['home'] == 'Pat Plate'
    assert b'private' not in r.data


def test_cbl_lineups_not_entered_yet(client, monkeypatch):
    monkeypatch.setattr(cbl_feed, '_get', lambda *a, **k: gameday(lineup=False))
    d = client.get('/api/cbl-lineups?game_id=x').get_json()
    assert d['success'] and d['away']['lineup'] == [] and len(d['away']['roster']) == 2
    monkeypatch.setattr(cbl_feed, '_get', lambda *a, **k: None)
    assert 'not opened' in client.get('/api/cbl-lineups?game_id=x').get_json()['error']


def test_roster_numbers_and_failure(client, monkeypatch):
    monkeypatch.setattr(sb, '_team_roster', lambda t: {'Al One': 'OF', 'Al Three': 'C'})
    monkeypatch.setattr(sb, '_jersey_cache', {})
    monkeypatch.setattr(cbl_feed, 'jersey_numbers', lambda t, s: {'Al One': '7'})
    assert client.get('/api/roster?team=London Majors').get_json()['players'] == [
        {'name': 'Al One', 'number': '7', 'position': 'OF'}, {'name': 'Al Three', 'number': '', 'position': 'C'}]
    monkeypatch.setattr(sb, '_jersey_cache', {})

    def down(t, s):
        raise cbl_feed.FeedError('down')
    monkeypatch.setattr(cbl_feed, 'jersey_numbers', down)
    assert len(client.get('/api/roster?team=London Majors').get_json()['players']) == 2


def test_full_day_list_adds_games_missing_from_live(monkeypatch):
    base = {'gameDate': '2027-06-02', 'awayTeam': 'A', 'homeTeam': 'B'}

    def get(path, **k):
        if path == 'feed/live':
            return {'items': [{**base, 'publicGameId': 'x', 'status': 'live'}]}
        return {'ids': [{**base, 'publicGameId': 'x', 'gameId': '1', 'status': 'live'},
                        {**base, 'publicGameId': 'y', 'gameId': '2', 'status': 'setup'},
                        {**base, 'publicGameId': 'z', 'gameId': None, 'status': 'postponed'}]}
    monkeypatch.setattr(cbl_feed, '_get', get)
    assert [g['id'] for g in cbl_feed.list_games(today=datetime.date(2027, 6, 2))] == ['x', 'y']


# ── Starting lineups ─────────────────────────────────────────────────────────
def page(c, n):
    root = ET.fromstring(c.get(f'/api/startinglineups.xml?page={n}').data)
    return [tuple(x.text or '' for x in row) for row in root.findall('player')]


def test_starting_lineups_two_pages(client):
    setup_game(client)
    root = ET.fromstring(client.get('/api/startinglineups.xml').data)
    assert [(p.get('number'), p.get('side'), p.get('team')) for p in root] == [
        ('1', 'home', 'Barnstormers'), ('2', 'away', 'London Majors')]
    for p in root:
        assert len(p) == 9
        assert all([x.tag for x in row] == ['player_name', 'player_number', 'player_position'] for row in p)
    assert page(client, 1)[0] == ('Home Hitter1', '1', '1B') and page(client, 2)[8] == ('Away Player9', '9', 'CF')
    assert client.get('/api/startinglineups.xml?page=3').status_code == 400


def test_starting_lineups_keep_starters(client):
    def setup(name, number=1):
        return setup_game(client, away={'name': 'London Majors', 'abbr': 'LDN', 'pitcher': {'name': 'Al Arm'},
                          'lineup': [{'name': name, 'number': number, 'position': 'CF'}]})
    setup('Late Scratch')
    setup("Real O'Starter & Co")                            # changed before first pitch
    assert page(client, 2)[0][0] == "Real O'Starter & Co" and len(page(client, 2)) == 9
    client.post('/api/ball')
    setup("Real O'Starter & Co", 44)                        # number fixed after first pitch
    assert page(client, 2)[0] == ("Real O'Starter & Co", '44', 'CF')
    setup('Sub Player', 5)
    assert sb.game_state['away']['lineup'][0]['name'] == 'Sub Player'
    assert page(client, 2)[0][0] == "Real O'Starter & Co"
    client.post('/api/reset')
    setup('Next Game')
    assert page(client, 2)[0][0] == 'Next Game'


# ── Rules of the game ────────────────────────────────────────────────────────
def play(c, name, **data):
    return c.post(f'/api/{name}', json=data).get_json()


def test_game_is_final_after_nine_not_eight(client):
    setup_game(client)
    play(client, 'team-score', team='home', stat='R', delta=2)
    for _ in range(16):
        play(client, 'change-inning')
    assert (sb.game_state['inning'], sb.game_state['game_final']) == (9, False)
    play(client, 'change-inning')               # home leads, so no bottom of the 9th
    assert sb.game_state['game_final']


def test_tie_goes_to_extra_innings(client):
    setup_game(client)
    for _ in range(18):
        play(client, 'change-inning')
    assert (sb.game_state['inning'], sb.game_state['game_final']) == (10, False)
    play(client, 'team-score', team='away', stat='R', delta=1)
    play(client, 'change-inning')
    play(client, 'change-inning')
    assert sb.game_state['game_final']


def test_every_out_counts_for_the_pitcher(client):
    setup_game(client)
    pitcher = sb.game_state['home']['pitchers'][0]
    play(client, 'walk')
    play(client, 'runner-out', base='first')
    assert pitcher['outs_recorded'] == 1
    play(client, 'walk')
    play(client, 'gidp')
    assert (pitcher['outs_recorded'], sb.game_state['outs']) == (3, 3)


@pytest.mark.parametrize('from_base, before, after', [
    ('first',  'A--', 'X--'), ('second', 'AB-', 'XA-'), ('third', 'ABC', 'XAB'), ('third', '-BC', 'X-B')])
def test_fielders_choice_moves_each_runner_once(client, from_base, before, after):
    setup_game(client)
    spots = ('first', 'second', 'third')
    sb.game_state['bases'] = {b: None if r == '-' else r for b, r in zip(spots, before)}
    play(client, 'fielders-choice', from_base=from_base)
    now = ''.join((r or '-').replace('Player1', 'X') for r in sb.game_state['bases'].values())
    assert (now, sb.game_state['outs']) == (after, 1)


def test_strikeout_milestone_either_way(client, monkeypatch):
    monkeypatch.setattr(sb.threading, 'Thread', lambda target, args=(), daemon=None: types.SimpleNamespace(start=lambda: target(*args)))
    for presses in (['strikeout'], ['strike'] * 3):
        client.post('/api/reset')
        client.post('/api/milestone/clear')
        setup_game(client)
        sb.game_state['home']['pitchers'][0].update(career_k=24, career_k_loaded=True)
        for p in presses:
            play(client, p)
        assert sb.game_state['last_milestone']['label'] == 'Career Strikeout #25'


# ── Importing a lineup ───────────────────────────────────────────────────────
def test_import_does_not_pass_stats_to_a_new_player(client):
    setup_game(client)
    sb.game_state['away']['lineup'][0].update(career_hr=40, hits=2, plate_appearances=2)
    sb.game_state['away']['lineup'][1].update(hits=1, plate_appearances=1)
    play(client, 'import-lineup', team='away', lineup=[
        {'name': 'New Guy', 'number': '5', 'position': 'c', 'season_hr': 3}, {'name': 'Away Player2', 'number': '2'}])
    new, kept = sb.game_state['away']['lineup'][:2]
    assert (new['name'], new['career_hr'], new['hits'], new['season_hr']) == ('New Guy', 0, 0, 3)
    assert kept['hits'] == 1
    assert play(client, 'import-lineup', team='away', lineup=[{'name': ''}])['success'] is False
    assert sb.game_state['away']['lineup'][0]['name'] == 'New Guy'


def test_sheet_import(client, monkeypatch):
    row = ['1', 'SS', "Pat O'Neil", '7', '0.310', '2', '9', '0.850', '0.400', '11', '', '', '', '42', '13', '3', '1', '6', '1', '4', '5']
    head = ['Batting Order', 'Position', 'Player Name', 'Player #', 'AVG', 'HR', 'RBI', 'OPS', 'OBP', 'GP'] + [''] * 11
    text = '\n'.join(','.join(r) for r in (head, row, ['P', '', 'Not A Batter']))
    monkeypatch.setattr(sb.http_requests, 'get', lambda *a, **k: types.SimpleNamespace(text=text, raise_for_status=lambda: None))
    assert play(client, 'import-from-sheets', team='home', url='x') == {'success': True, 'imported': 1}
    p = sb.game_state['home']['lineup'][0]
    assert (p['name'], p['number'], p['position'], p['season_avg'], p['season_ab'], p['season_gp'], p['season_sb']) == (
        "Pat O'Neil", '7', 'SS', '.310', 42, 11, 4)


def test_renaming_a_player_clears_the_old_numbers(client):
    setup_game(client)
    sb.game_state['away']['lineup'][0].update(season_hr=9, career_hr=40)
    play(client, 'update-player', team='away', index=0, field='name', value='Someone Else')
    p = sb.game_state['away']['lineup'][0]
    assert (p['name'], p['season_hr'], p['career_hr'], p['number']) == ('Someone Else', 0, 0, '1')
