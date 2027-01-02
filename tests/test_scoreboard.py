import atexit
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import xml.etree.ElementTree as ET

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_work = tempfile.mkdtemp()
atexit.register(shutil.rmtree, _work, ignore_errors=True)
# config.json is looked for next to the script, so run from a copy
for f in os.listdir(ROOT):
    if f.endswith(('.py', '.js', '.html')) or f == 'graphic_examples.json':
        shutil.copy(os.path.join(ROOT, f), _work)
for f in ('manual.pdf', 'no-photo.svg', 'CHANGES.md'):
    shutil.copy(os.path.join(ROOT, f), _work)
for f in ('weather_icons', 'wordmarks', 'logos', 'looks', 'fonts', 'wipes', 'league_sponsors', 'jerseys', 'panel_pictures'):
    shutil.copytree(os.path.join(ROOT, f), os.path.join(_work, f))
sys.path.insert(0, _work)
os.chdir(_work)

import requests

calls = []
def fake_get(url, params=None, **kw):
    calls.append((url, params))
    if ':8088' in url:
        return types.SimpleNamespace(ok=fake_get.vmix_ok, status_code=200, text=fake_get.vmix_says)
    raise requests.ConnectionError('offline')
fake_get.vmix_ok, fake_get.vmix_says = True, '<vmix><streaming>False</streaming></vmix>'
requests.get = fake_get
def fake_post(url, *a, **k):               # a test never sends a report
    raise requests.ConnectionError('offline')
requests.post = fake_post

import baseball_scoreboard as sb
sb.online = lambda: True                    # a test never looks for the internet
import delivery
import launcher
import live_stats
import lineup_photo
import network

sb.BREAK_DELAY = sb.STRIKEOUT_TIME = 999
sb.DOUBLE_TAP = 0          # tests press faster than people do


always_on = set()          # threads that never finish, such as the one waiting for headshots to cut out

def settle():
    """Let whatever the last test left loading finish, so its answer doesn't land in the next one."""
    for t in threading.enumerate():
        if t.daemon and t not in always_on and t is not sb._live_thread and not isinstance(t, threading.Timer):
            if t._started.wait(1):          # it may only just be starting
                t.join(1)
            if t.is_alive():
                always_on.add(t)


@pytest.fixture
def client():
    settle()
    c = sb.app.test_client()
    c.post('/api/reset')
    sb.batter_graphic.update(source='auto', games='last_5', stats={}, layout='full')
    for side in ('away', 'home'):
        sb.game_state[side]['lineup'] = sb.init_lineup()
        sb.game_state[side]['pitchers'] = []
    # what the test before this one left behind, so they can run in any order
    sb.setup_state()['innings'] = 9
    sb.game_state['first_game'] = {}
    with contextlib.suppress(OSError):
        os.remove(sb.FIRST_GAME_PATH)
    sb.live_status.update(version=0, first_sync=True, team_hits=False)
    sb.cut_at, sb._live_seen, sb.autosave_error = 0, None, ''
    for shared in (calls, sb._tried, sb.undo_history, sb._auto_up, sb._auto_mine, sb._auto_used, sb._last_drawn, sb._live_followed,
                   sb._answers, sb._franchise_records_broken, sb._last_season_cache, sb._last_season_arms, sb.disk.problems):
        shared.clear()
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
    client.post('/api/batter-graphic', json={'source': 'season'})
    f = fields(client)
    assert (f['stat_headline_1'], f['stat_1'], f['stat_2']) == ('AVG', '.333', 1)
    assert f['stat_title'] == f['lt_bar'] == 'This Season (2 Games)'

    client.post('/api/hit', json={'type': 'double'})
    client.post('/api/batter-graphic', json={'source': 'last_season', 'stats': ['HR', 'AVG']})
    f = fields(client)
    assert (f['stat_1'], f['stat_2'], f['stat_headline_3']) == (7, '.333', '')
    assert f['stat_title'].endswith('Season (34 Games)') and f['season_avg'] == '.429'

    client.post('/api/batter-graphic', json={'source': 'today', 'stats': ['H-AB', 'K', '2B']})
    f = fields(client)
    assert (f['stat_1'], f['stat_2'], f['stat_3']) == ('1-1', 0, 1)
    client.post('/api/batter-graphic', json={'source': 'career', 'stats': ['H', 'AB']})
    f = fields(client)
    assert (f['stat_1'], f['stat_2'], f['single_line']) == (31, 101, '31 H   101 AB')
    # Each source remembers its own
    client.post('/api/batter-graphic', json={'source': 'last_season'})
    assert fields(client)['stat_1'] == 7


def test_missing_last_season_does_not_block_or_crash(client):
    setup_game(client)
    sb._last_season_cache.clear()
    client.post('/api/batter-graphic', json={'source': 'last_season'})
    f = fields(client)
    assert f['stat_1'] == '.000' and f['stat_source'] == 'season'          # the automatic pick, in place of four dashes
    assert 'Automatic shows instead' in client.get('/api/batter-graphic').get_json()['note']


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
    assert (arm['strikeouts'], arm['outs_recorded'], arm['pitch_count']) == (3, 7, 1)      # the pitch count stays the operator's
    sb.live_apply(box([line(ab=3, h=2)], [line('Bo Bullpen', outs=7, pitches=40, strikes=25, k=3)]), force=True)
    assert sb.game_state['home']['pitchers'][0]['pitch_count'] == 40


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


def test_photo_read_by_gemini(client, monkeypatch):
    card = {'batters': [{'name': 'J. Smith', 'number': 4, 'position': '6'}, {'name': 'Zed Unknown', 'number': None, 'position': 'DH'}],
            'starting_pitcher': {'name': 'Marcus Boydd', 'number': '22'}, 'unsure': ['#2']}
    good = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'Let me see', 'thought': True}, {'text': json.dumps(card)}]}}]}
    asked, replies = [], []
    def post(url, json=None, headers=None, timeout=None):
        asked.append((url.split('/')[-1], json, headers))
        status, body = replies.pop(0)
        if status == 'hangs':
            raise requests.ReadTimeout
        return types.SimpleNamespace(status_code=status, text=str(body), json=lambda: body)
    monkeypatch.setattr(lineup_photo.requests, 'post', post)
    monkeypatch.setattr(sb, 'load_config', lambda: {'gemini_api_key': 'free-key', 'anthropic_api_key': 'paid-key'})
    monkeypatch.setattr(sb, '_team_roster', lambda team: {'Jordan Smith': 'SS', 'Marcus Boyd': 'P'})
    def read(*answers):
        asked.clear()
        replies[:] = answers
        return client.post('/api/lineup-photo', data={'photo': (io.BytesIO(b'x'), 'card.jpg'), 'team': 'London Majors'}).get_json()

    d = read((200, good))
    assert (d['batters'][0]['name'], d['batters'][0]['number'], d['batters'][0]['position']) == ('Jordan Smith', '4', 'SS')
    assert d['pitcher']['name'] == 'Marcus Boyd' and d['batters'][1]['number'] == '' and len(d['batters']) == 9
    assert asked[0][2] == {'x-goog-api-key': 'free-key'} and 'London Majors' in asked[0][1]['contents'][0]['parts'][1]['text']
    # A roster name the handwriting doesn't back up is not used, and a number that disagrees is pointed out
    monkeypatch.setattr(sb, 'roster_players', lambda team: [{'name': 'Jordan Smith', 'number': '40'}])
    def name_for(written, name):
        row = {'written': written, 'name': name, 'number': '4', 'position': 'SS'}
        d = read((200, {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps({**card, 'batters': [row]})}]}}]}))
        return d['batters'][0]['name'], d['unsure']
    assert name_for('BRANDO LEROUX', 'Marek Deska') == ('Brando Leroux', ['#2'])
    assert name_for('MARC NELLIS', 'Marcos Castillo')[0] == 'Marc Nellis'
    assert name_for('J SMITH', 'Jordan Smith') == ('Jordan Smith', ['#2', 'Jordan Smith is #4 on the card but #40 on the CBL roster'])
    # Over the free limit on one model, the other is tried
    assert read((429, {}), (200, good))['success'] and len(asked) == 2 and asked[0][0] != asked[1][0]
    assert read(('hangs', {}), (200, good))['success'] and len(asked) == 2
    assert 'busy' in read(('hangs', {}), ('hangs', {}))['error'] and 'busy' in read((503, {}), ('hangs', {}))['error']
    assert 'free limit' in read((429, {}), (429, {}))['error']
    assert 'not accepted' in read((400, {'reason': 'API_KEY_INVALID'}))['error']
    for bad in ({}, {'candidates': []}, {'candidates': [{'finishReason': 'SAFETY'}]},
                {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': '[1'}]}}]}):
        assert 'clearer photo' in read((200, bad))['error']
    shown = client.get('/api/config').get_json()
    assert shown['photo_reader'] == 'Google Gemini' and 'free-key' not in json.dumps(shown)


# ── Existing screens still answer ────────────────────────────────────────────
def test_existing_outputs(client):
    setup_game(client)
    for u in ('state', 'vmix', 'scoreboard.json', 'scoreboard.csv', 'scoreboard.xml', 'homerun.csv', 'homerun.xml',
              'homepitcher.csv', 'awaypitcher.xml', 'linescore.csv', 'linescore.xml', 'milestone.csv', 'config',
              'list-games'):
        assert client.get('/api/' + u).status_code == 200, u
    assert client.get('/setup').status_code == 200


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
    assert set(parsed) == {'away', 'home'} and set(parsed['away']) == {'batters', 'pitchers', 'now'}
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


def test_rosters_follow_the_transactions(client, monkeypatch):
    import rosters
    move = lambda kind, words, day, team='LondonMajors', **deal: {'type': kind, 'description': words, 'date': day, 'teamId': team, 'seasonYear': 2027, 'tradeMetadata': deal or None}
    start = [('Al One', 'active'), ('Bo Two', 'active'), ('Cy Three', 'inactive'), ('Di Four', 'active'), ('Joshua Five', 'active'), ('Ed Six', 'active')]
    team = rosters.after(start, [
        move('signing', 'Sign Bo Two', '2026-12-09'), move('release', 'Release Bo Two', '2026-11-01'),         # out, then back
        move('signing', 'Sign Al One', '2026-11-05'), move('release', 'Release Al One', '2026-11-05'),
        move('return-to-active-roster', 'Move from Inactive List. Cy Three', '2026-12-01'), move('inactive', 'Move to Inactive List. Di Four', '2026-12-01'),
        move('release', 'Release Josh Five', '2026-12-01'), move('signing', 'Sign New Man and Sam De La Rosa', '2026-12-02'),
        move('trade', 'Trade: Acquire Petey Able from X', '2026-12-03', acquired_players=[{'name': 'Petey Able'}, {'name': 'Cash Considerations'}], sent_players=[{'name': 'Ed Six'}]),
        move('signing', 'Exercised Contract Option Gil Old', '2026-12-04'), move('something-new', 'Who Knows', '2026-12-04')])
    on = lambda status: sorted(p['name'] for p in team.values() if p['status'] == status)
    assert on('active') == ['Bo Two', 'Cy Three', 'New Man', 'Petey Able', 'Sam De La Rosa']
    assert on('inactive') == ['Di Four'] and on('gone') == ['Al One', 'Ed Six', 'Joshua Five']
    assert rosters.named('Trade to Another League: Abe Long to Ottawa Titans (NAPB)') == ['Abe Long']

    feeds = {'transactions': {'transactions': [move('release', 'Release Al One', '2026-11-05'), move('signing', 'Sign Al One', '2026-11-06', 'GuelphRoyals'), {**move('release', 'Release Bo Two', '2025-11-05'), 'seasonYear': 2026}]},
             'feed/public-players': {'players': [{'first_name': 'Al', 'last_name': 'One', 'position': 'P', 'jersey_number': '7'}, {'first_name': 'Bo', 'last_name': 'Two', 'position': 'OF', 'jersey_number': 9},
                                                 {'first_name': 'Di', 'last_name': 'Four', 'jersey_number': '4', 'current_team_id': 'x'}, {'first_name': 'Di', 'last_name': 'Four', 'jersey_number': '44', 'current_team_id': 'londonmajors'}]}}
    monkeypatch.setattr(cbl_feed, '_get', lambda path, **k: feeds[path])
    monkeypatch.setattr(rosters, '_start', lambda year, team, headers: start if team == 'LONDONMAJORS' else [('Gu Elph', 'active')] if team == 'GUELPHROYALS' else [])
    monkeypatch.setattr(rosters, '_kept', {})
    season = sb.SUPABASE_SEASON
    entry = lambda name, team: {'fullName': name, 'teamId': team, 'teamName': team}
    settled = sb.settle_rosters({'LONDONMAJORS': [entry('Al One', 'LONDONMAJORS'), entry('Cy Three', 'LONDONMAJORS'), entry('Call Up', 'LONDONMAJORS')], 'OTHER': [entry('Zed', 'OTHER')]}, season)
    names = lambda team: [e['fullName'] for e in settled[team]]
    assert names('LONDONMAJORS') == ['Call Up'] and names('GUELPHROYALS') == ['Al One'] and names('OTHER') == ['Zed']
    assert settled['GUELPHROYALS'][0]['teamName'] == 'Guelph Royals'         # his stats go with him
    arms, bats = ([(p['fullName'], p['teamId']) for p in sb._roster_only(season, set(), pitchers=x)] for x in (True, False))
    assert arms == [('Al One', 'GUELPHROYALS')] and ('Bo Two', 'LONDONMAJORS') in bats and ('Ed Six', 'LONDONMAJORS') in bats          # no position still counts
    monkeypatch.setattr(sb, '_team_roster', lambda t: {'Bo Two': 'OF'})
    monkeypatch.setattr(sb, '_jersey_cache', {})
    monkeypatch.setattr(cbl_feed, 'jersey_numbers', lambda t, s: {})
    worn = lambda: {p['name']: p['number'] for p in sb.roster_players('London Majors')}
    assert worn() == {'Bo Two': '9', 'Di Four': '44'}
    monkeypatch.setattr(sb, '_jersey_cache', {('London Majors', season): (time.time(), {'Bo Two': '10', 'Al One': '44'})})          # what they wore last time
    assert worn() == {'Bo Two': '10'}

    def down(*a, **k):
        raise cbl_feed.FeedError('down')
    due, found = rosters._kept[season]
    rosters._kept[season] = (0, found)
    monkeypatch.setattr(rosters, '_start', down)
    assert sb.rosters_now(season) is found                                   # the last ones stay
    monkeypatch.setattr(rosters, '_kept', {})
    assert sb.rosters_now(season) is None
    assert names('OTHER') and sb.settle_rosters({'A': []}, season) == {'A': []}


def test_roster_edits_go_over_the_cbls(client, monkeypatch, tmp_path):
    import people
    import roster_edits
    setup_game(client)
    monkeypatch.setattr(sb, 'roster_typed', roster_edits.Edits(str(tmp_path)))
    monkeypatch.setattr(sb, 'names_said', sb.profiles.Names(str(tmp_path)))
    monkeypatch.setattr(sb, '_batting_rosters', {'LONDONMAJORS': [{'fullName': 'Al One', 'position': 'SS', 'season_ab': 9}, {'fullName': 'Bo Two', 'position': 'OF'}]})
    monkeypatch.setattr(sb, '_pitching_rosters', {'LONDONMAJORS': [{'fullName': 'Cy Three'}]})
    monkeypatch.setattr(sb, '_batting_cache_full', {'al one': {'fullName': 'Al One', 'season_ab': 9}})
    monkeypatch.setattr(sb, '_pitching_season_cache_full', {})
    monkeypatch.setattr(sb, 'season_stats', lambda kind, wait=0: True)
    monkeypatch.setattr(sb, '_jersey_cache', {('London Majors', sb.SUPABASE_SEASON): (time.time(), {'Al One': '17', 'Cy Three': '17'})})
    line = {'first_name': 'Al', 'last_name': 'One', 'bats': 'L', 'height': '6.01', 'weight': '200', 'birthplace': 'Sarnia', 'home_state_province': 'ON', 'pronunciation': 'Al Wun'}
    monkeypatch.setitem(people._kept, ('player details',), (time.time() + 99, {'al one': [('London Majors', {'height': "6'1\"", 'weight': '200 lbs', 'hometown': 'Sarnia, Ontario', 'row': line})]}))

    def edit(name, team='London Majors', **more):
        r = client.post('/api/teams/roster', json={'team': team, 'name': name, **more})
        return r.get_json()
    listed = lambda key='players': {p['name']: p for p in client.get('/api/teams/photos?team=London Majors').get_json()[key]}
    suggested = lambda: {p['name']: (p['number'], p['position']) for p in sb.roster_players('London Majors')}
    al = listed()['Al One']
    assert al['mine'] == {} and {k: al['cbl'][k] for k in ('number', 'position', 'height', 'weight', 'hometown', 'bats', 'say')} == \
        {'number': '17', 'position': 'SS', 'height': "6'1\"", 'weight': '200', 'hometown': 'Sarnia, Ontario', 'bats': 'L', 'say': 'Al Wun'}

    sb.game_state['away']['name'] = 'London Majors'
    sb.game_state['away']['lineup'][0].update(name='Al One', number='17')
    assert edit('Al One', changes={'number': '44', 'position': '1b/of', 'height': '6 3', 'hometown': 'Paris, France', 'bats': 'S', 'say': 'Al WAHN'})['success']
    assert suggested()['Al One'] == ('44', '1B/OF') and sb.game_state['away']['lineup'][0]['number'] == '44'
    assert sb.number_and_position('London Majors', 'Al One')[0] == '44'
    assert people.details('Al One', 'London Majors')['height'] == "6'3\"" and people.details('Al One')['hometown'] == 'Paris, France' and people.details('Al One')['weight'] == '200 lbs'
    assert dict(sb.profiles.facts(people.row('Al One', 'London Majors'), None))['Bats'] == 'Switch' and 'WAHN' in sb.names_said.said('Al One', 'London Majors')
    assert listed()['Al One']['mine']['number'] == '44' and listed()['Al One']['cbl']['number'] == '17'
    monkeypatch.setattr(cbl_feed, 'fetch_lineups', lambda game: {s: {'name': 'London Majors', 'lineup': [{'name': 'Al One', 'number': '17'}], 'pitcher': {'name': 'Cy Three', 'number': '17'}, 'roster': []} for s in ('away', 'home')})
    filled = client.get('/api/cbl-lineups?game_id=1').get_json()['away']
    assert filled['lineup'][0]['number'] == '44' and filled['pitcher']['number'] == '17'

    # On, off, and from the bullpen to the field
    assert edit('New Arm', changes={'status': 'active', 'position': 'P', 'number': '00'})['success'] and edit('Bo Two', changes={'status': 'off'})['success']
    names = lambda kind: [e['fullName'] for e in sb.team_entries('London Majors', kind)]
    assert names('pitching') == ['Cy Three', 'New Arm'] and names('batting') == ['Al One'] and suggested()['New Arm'] == ('00', 'P')
    assert sb.new_pitcher(sb.game_state['away'], '00')[0]['name'] == 'New Arm'
    assert 'Bo Two' in listed('off') and 'Bo Two' not in listed()
    edit('Cy Three', changes={'position': 'CF'}), edit('Al One', changes={'position': 'P'})
    assert names('pitching') == ['New Arm', 'Al One'] and names('batting') == ['Al One', 'Cy Three']           # someone with at bats is still a hitter
    assert sb.team_entries('Guelph Royals', 'batting') == []

    for bad in ({'number': 'x'}, {'position': '??'}, {'height': 'tall'}, {'weight': 'x'}, {'birthdate': '2999-01-01'}, {'bats': 'Q'}):
        assert not edit('Al One', changes={**bad, 'college': 'Nope'})['success']
    assert not edit('Al', changes={'number': '1'})['success'] and not edit('Al One', team='', changes={})['success']
    assert listed()['Al One']['cbl']['college'] == '' and 'college' not in listed()['Al One']['mine']

    # It is there after a restart, and next season only what is about the person is kept
    again = roster_edits.Edits(str(tmp_path))
    assert again.of('LONDONMAJORS', 'Al One', sb.SUPABASE_SEASON)['number'] == '44'
    later = again.of('LONDONMAJORS', 'Al One', '2099 Summer')
    assert 'number' not in later and later['height'] == "6'3\"" and 'status' not in again.of('LONDONMAJORS', 'Bo Two', '2099 Summer')
    assert again.line('Al One', 'GUELPHROYALS')['height'] == "6'3\""             # he was traded
    for name in ('Al One', 'Bo Two', 'Cy Three', 'New Arm'):
        assert edit(name, reset=True)['success']
    assert sb.roster_typed.all == {} and sb.names_said.own == {} and suggested() == {'Al One': ('17', 'SS'), 'Bo Two': ('', 'OF'), 'Cy Three': ('17', 'P')}
    (tmp_path / 'roster_edits.json').write_text('{"LONDONMAJORS": [1], "X": {"a b": 3}}')
    assert sb.team_entries('London Majors', 'batting') and roster_edits.Edits(str(tmp_path)).team('X', '') == {}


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
    return [tuple(x.text or '' for x in row[:3]) for row in root.findall('player')]


def test_starting_lineups_two_pages(client):
    setup_game(client)
    root = ET.fromstring(client.get('/api/startinglineups.xml').data)
    assert [(p.get('number'), p.get('side'), p.get('team')) for p in root] == [
        ('1', 'home', 'Barnstormers'), ('2', 'away', 'London Majors')]
    for p in root:
        assert len(p) == 10
        assert all([x.tag for x in row] == ['player_name', 'player_number', 'player_position', 'player_headshot'] for row in p)
    assert page(client, 1)[0] == ('Home Hitter1', '1', '1B') and page(client, 2)[8] == ('Away Player9', '9', 'CF')
    assert page(client, 1)[9] == ('Bo Bullpen', '31', 'P') and page(client, 2)[9] == ('Al Arm', '30', 'P')
    assert client.get('/api/startinglineups.xml?page=3').status_code == 400


def test_starting_lineups_keep_starters(client):
    def setup(name, number=1):
        return setup_game(client, away={'name': 'London Majors', 'abbr': 'LDN', 'pitcher': {'name': 'Al Arm'},
                          'lineup': [{'name': name, 'number': number, 'position': 'CF'}]})
    setup('Late Scratch')
    setup("Real O'Starter & Co")                            # changed before first pitch
    assert page(client, 2)[0][0] == "Real O'Starter & Co" and len(page(client, 2)) == 10
    client.post('/api/ball')
    setup("Real O'Starter & Co", 44)                        # number fixed after first pitch
    assert page(client, 2)[0] == ("Real O'Starter & Co", '44', 'CF')
    setup('Sub Player', 5)
    assert sb.game_state['away']['lineup'][0]['name'] == 'Sub Player'
    assert page(client, 2)[0][0] == "Real O'Starter & Co"
    play(client, 'add-player-entry', team='away', role='pitcher', name='Rel Iever', number='50')
    assert page(client, 2)[9] == ('Al Arm', '', 'P')           # the starter, not the reliever
    client.post('/api/reset')
    setup('Next Game')
    assert page(client, 2)[0][0] == 'Next Game'


# ── Rules of the game ────────────────────────────────────────────────────────
def play(c, name, /, **data):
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


def test_a_play_goes_to_the_right_batter(client, monkeypatch):
    setup_game(client)
    at_bat = lambda: sb.game_state['away']['current_batter_index']
    pa = lambda: [p['plate_appearances'] for p in sb.game_state['away']['lineup'][:3]]
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 60)
    play(client, 'hit', type='single')
    assert client.post('/api/hit', json={'type': 'single'}).get_json() == {'success': False, 'error': 'Double tap ignored'}
    assert pa() == [1, 0, 0]
    client.post('/api/undo')                                # an undone play can go straight back in
    play(client, 'hit', type='double')
    assert pa() == [1, 0, 0] and sb.game_state['bases']['second']
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    play(client, 'ball')                                    # the next batter's first pitch, before the wait is over
    assert at_bat() == 1 and sb.game_state['balls'] == 1 and sb._advance is None
    play(client, 'ground-out')
    play(client, 'fly-out')
    assert pa() == [1, 1, 1]
    client.post('/api/undo')
    assert pa() == [1, 1, 0] and at_bat() == 2


def test_nothing_counts_after_the_third_out(client):
    setup_game(client)
    for _ in range(3):
        play(client, 'fly-out')
    before = json.dumps(sb.game_state)
    for name, details in (('ball', {}), ('strike', {}), ('foul', {}), ('hit', {'type': 'hr'}), ('walk', {}), ('hbp', {}), ('roe', {}),
                          ('sacrifice', {}), ('strikeout', {}), ('fielders-choice', {}), ('in-play', {}), ('runner-out', {'base': 'first'})):
        assert client.post(f'/api/{name}', json=details).get_json() == {'success': False, 'error': 'Inning already over'}
    assert json.dumps(sb.game_state) == before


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
    monkeypatch.setattr(sb, '_after_this_play', lambda check: check())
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


def test_renaming_a_player_clears_the_old_numbers(client):
    setup_game(client)
    sb.game_state['away']['lineup'][0].update(season_hr=9, career_hr=40)
    play(client, 'update-player', team='away', index=0, field='name', value='Someone Else')
    p = sb.game_state['away']['lineup'][0]
    assert (p['name'], p['season_hr'], p['career_hr'], p['number']) == ('Someone Else', 0, 0, '1')


# ── Auto-save, undo ──────────────────────────────────────────────────────────
@pytest.fixture
def saves(client):
    def clean():
        sb.unfinished_game = None
        for f in os.listdir(sb.GAMES_DIR):
            until = time.time() + 5
            while True:
                try:
                    os.remove(os.path.join(sb.GAMES_DIR, f))
                except FileNotFoundError:                       # an autosave can still be renaming its file
                    pass
                except PermissionError:                         # or, on Windows, writing it
                    if time.time() > until:
                        raise
                    time.sleep(.02)
                    continue
                break
    clean()
    yield lambda: [f for f in os.listdir(sb.GAMES_DIR) if f.endswith('.json')]
    clean()


def crash(c):
    """The app stops and starts again with an empty scoreboard."""
    sb.game_state.clear()
    sb.game_state.update(sb.copy.deepcopy(sb.NEW_GAME))
    sb.undo_history.clear()
    sb.live_disconnect()
    sb._autosaved = (0, None)
    sb.find_unfinished_game()


def test_resume_after_a_crash(client, saves, monkeypatch):
    setup_game(client)
    play(client, 'hit', type='single')
    play(client, 'ball')
    client.post('/api/game-line-mode', json={'mode': 'simple'})
    before = sb.copy.deepcopy(sb.game_state)
    sb.live_status.update(enabled=True, game_id='g1', label='LDN at CKB', team_hits=True)
    play(client, 'ball')
    before['balls'] = 2
    before['home']['pitchers'][0].update(pitch_count=3, balls=2)
    crash(client)
    offer = client.get('/api/state').get_json()['unfinished_game']
    assert (offer['away'], offer['inning'], offer['top_inning']) == ('London Majors', 1, True)
    started = []
    monkeypatch.setattr(sb, 'start_live', lambda *a: started.append(a))
    assert play(client, 'resume', resume=True)['success']
    assert {k: sb.game_state[k] for k in ('balls', 'bases', 'away', 'setup')} == {
        k: before[k] for k in ('balls', 'bases', 'away', 'setup')}
    assert sb.game_line_mode == 'simple' and started == [('g1', 'LDN at CKB')]
    assert client.get('/api/state').get_json()['unfinished_game'] is None
    sb.game_line_mode = 'full'
    sb.live_disconnect()
    crash(client)                                          # and it survives a second one
    assert sb.unfinished_game['game']['balls'] == 2


def test_not_resuming_keeps_the_game_in_the_list(client, saves):
    setup_game(client)
    play(client, 'hit', type='hr')
    crash(client)
    assert play(client, 'resume', resume=False)['success']
    assert sb.unfinished_game is None and len(saves()) == 1
    assert play(client, f'load-game/{saves()[0]}')['success']
    assert sb.game_state['away']['name'] == 'London Majors'


def test_nothing_to_resume(client, saves):
    client.post('/api/vmix-config', json={'enabled': True})        # no game yet
    crash(client)
    assert sb.unfinished_game is None
    setup_game(client)
    sb.game_state['game_final'] = True
    sb.autosave()
    crash(client)
    assert sb.unfinished_game is None
    setup_game(client)
    play(client, 'ball')
    client.post('/api/reset')
    assert len(saves()) == 1                               # New Game keeps a copy of the old one
    crash(client)
    assert sb.unfinished_game is None


def test_half_written_save_is_ignored(client, saves):
    with open(sb.AUTOSAVE_PATH, 'w') as f:
        f.write('{"game": {')
    sb.find_unfinished_game()
    assert sb.unfinished_game is None


def test_failed_save_is_reported(client, saves, monkeypatch):
    setup_game(client)
    def full(*a):
        raise OSError('disk full')
    with monkeypatch.context() as m:
        m.setattr(sb.disk, 'write', full)
        assert play(client, 'ball')['success']
        assert 'disk full' in client.get('/api/state').get_json()['autosave_error']
    play(client, 'ball')
    assert client.get('/api/state').get_json()['autosave_error'] == ''


def test_undo_next_batter_and_inning(client):
    setup_game(client)
    play(client, 'next-batter')
    play(client, 'change-inning')
    assert not sb.game_state['top_inning']
    client.post('/api/undo')
    assert sb.game_state['top_inning'] and fields(client)['name'] == 'Away Player2'
    client.post('/api/undo')
    assert fields(client)['name'] == 'Away Player1'
    play(client, 'hit', type='single')
    play(client, 'next-batter')                 # one undo takes back the hit and the advance
    client.post('/api/undo')
    assert fields(client)['name'] == 'Away Player1' and sb.game_state['bases']['first'] is None


# ── Runners ──────────────────────────────────────────────────────────────────
def lineup(*names):
    return {'name': 'London Majors', 'abbr': 'LDN',
            'lineup': [{'name': n, 'number': i + 1, 'position': 'CF'} for i, n in enumerate(names)]}


@pytest.mark.parametrize('names, labels', [
    (('Joe Smith', 'Tom Smith', 'Al Jones'), ('J. Smith', 'T. Smith', 'Jones')),
    (('Joe Smith', 'Jim Smith', 'Al Jones'), ('Joe Smith', 'Jim Smith', 'Jones'))])
def test_same_last_name_scores_the_right_player(client, names, labels):
    setup_game(client, away=lineup(*names))
    first, second, _ = sb.game_state['away']['lineup'][:3]
    assert client.get('/api/state').get_json()['runner_labels'][:3] == list(labels)
    play(client, 'next-batter')
    play(client, 'hit', type='single')                           # the second Smith
    assert sb.game_state['bases']['first'] == labels[1]
    play(client, 'move-runner', **{'from': 'first', 'to': 'second', 'is_steal': True})
    play(client, 'next-batter')
    play(client, 'hit', type='hr')
    assert (first['runs'], second['runs'], first['sb'], second['sb']) == (0, 1, 0, 1)


def test_pinch_runner_and_name_fix(client):
    setup_game(client, away=lineup('Joe Smith', 'Al Jones', 'Bo Brown'))
    play(client, 'hit', type='triple')
    play(client, 'next-batter')
    play(client, 'update-player', team='away', index=0, field='name', value='Joe Smyth')
    assert sb.game_state['bases']['third'] == 'Smyth'
    setup_game(client, away=lineup('Fast Legs', 'Al Jones', 'Bo Brown'))
    assert sb.game_state['bases']['third'] == 'Legs'
    play(client, 'hit', type='single')
    assert sb.game_state['away']['lineup'][0]['runs'] == 1


# ── Due up, vMix light ───────────────────────────────────────────────────────
def test_due_up(client):
    setup_game(client)
    def due():
        d = client.get('/api/dueup.json').get_json()
        return d['team_abbr'], d['batter1_name'], d['batter2_order'], d['batter3_name']
    sb.game_state['away']['current_batter_index'] = 7
    assert due() == ('LDN', 'Away Player8', 9, 'Away Player1')
    sb.game_state['outs'] = 3                              # third out: the other side is due up
    assert due() == ('CKB', 'Home Hitter1', 2, 'Home Hitter3')
    play(client, 'change-inning')
    assert due() == ('CKB', 'Home Hitter1', 2, 'Home Hitter3')
    play(client, 'hit', type='single')
    assert client.get('/api/dueup.json').get_json()['batter1_today'] == '1-1'
    assert client.get('/api/dueup.xml').status_code == client.get('/api/dueup.csv').status_code == 200


def test_vmix_light(client, monkeypatch):
    sb.check_vmix()
    v = client.get('/api/state').get_json()['vmix']
    assert (v['ok'], v['error'], v['seen']) == (True, '', True)
    def closed(*a, **k):
        raise requests.ConnectionError
    monkeypatch.setattr(sb.http_requests, 'get', closed)
    sb.check_vmix()
    v = client.get('/api/state').get_json()['vmix']
    assert v['ok'] is False and 'closed' in v['error'] and v['seen']
    monkeypatch.setitem(sb.vmix_link, 'seen', False)                                 # a computer without vMix is never told about it
    sb.check_vmix()
    assert not client.get('/api/state').get_json()['vmix']['seen']


# ── Career and last season ───────────────────────────────────────────────────
def bat(name, team='CHATHAMK', **kw):
    return {'fullName': name, 'teamId': team, 'teamName': team, 'position': 'CF',
            **dict.fromkeys(('games', 'atBats', 'runs', 'hits', 'doubles', 'triples', 'homeRuns', 'rbi', 'stolenBases', 'walks'), 0), **kw}


def forget_careers():
    for kept in (sb._career, sb._career_tried, sb._career_found, sb._career_seasons):
        kept.clear()


@pytest.fixture
def league(monkeypatch):
    settle()
    seasons = {('batting', '2024 Summer'): [bat('José Ruiz', games=10, atBats=40, hits=10, homeRuns=2)],
               ('batting', '2025 Summer'): [bat('Jose Ruiz', games=5, atBats=10, hits=5, homeRuns=1),
                                            bat('Jose Ruiz', 'LONDONMA', games=5, atBats=10, hits=5, homeRuns=3)],
               ('pitching', '2024 Summer'): [{'fullName': 'Al Arm', 'inningsPitched': 10.2, 'earnedRuns': 4,
                                              'strikeoutsPitching': 9, 'gamesStarted': 3, 'games': 0}],
               ('pitching', '2025 Summer'): [{'fullName': 'Al Arm', 'inningsPitched': 1.2, 'earnedRuns': 1,
                                              'strikeoutsPitching': 2, 'games': 4}]}
    def get(path, timeout=10, **params):
        if path == 'seasons':
            return {'seasons': ['2025 Summer', '2024 Summer']}
        rows = seasons.get((path.split('/')[-1], params.get('season')))
        if rows is None:
            raise sb.cbl_feed.FeedError('down')
        return {'source': 'csv', 'stats': rows}
    monkeypatch.setattr(sb.cbl_feed, '_get', get)
    monkeypatch.setattr(sb.cbl_feed, 'FIRST_SEASON', 2024)
    monkeypatch.setattr(sb.cbl_feed, '_old_seasons', {})
    forget_careers()
    yield seasons
    settle()
    forget_careers()
    if os.path.exists(sb.CAREER_HISTORY_PATH):
        os.remove(sb.CAREER_HISTORY_PATH)


def test_career_adds_up_every_season(league):
    p = sb.find_career('batting', 'jose ruiz')
    assert (p['career_games'], p['career_ab'], p['career_h'], p['career_hr'], p['career_seasons']) == (20, 60, 20, 6, 2)
    assert round(p['career_avg'], 3) == .333
    a = sb.find_career('pitching', 'Al Arm')
    assert (a['career_ip'], a['career_k'], a['career_era'], a['career_p_games']) == ('12.1', 11, '3.65', 0)


def test_career_goes_back_before_the_listed_seasons(league, monkeypatch):
    monkeypatch.setattr(sb.cbl_feed, 'FIRST_SEASON', 2014)
    for year in range(2014, 2024):
        league['batting', f'{year} Summer'] = [bat('Someone Else')]
    del league['batting', '2020 Summer']                                # no season that year
    league['batting', '2014 Summer'].append(bat('Al Same', homeRuns=5))
    league['batting', '2016 Summer'] += [bat('Kyle homas', homeRuns=2), bat('Nic Burdett', homeRuns=3), bat('Jan deVos', homeRuns=1)]
    league['batting', '2023 Summer'] += [bat('Al Same', homeRuns=1), bat('Kyle Thomas', homeRuns=4)]
    league['batting', '2024 Summer'].append(bat('Nick Burdett', homeRuns=1))
    hr = lambda name: sb.find_career('batting', name)['career_hr']
    assert (hr('Kyle Thomas'), hr('Nick Burdett'), hr('Nic Burdett')) == (6, 4, 4)
    assert sb.find_career('batting', 'Jan deVos') is None               # nine years ago, and not back yet
    assert hr('Al Same') == 1                                           # nine years later: someone else
    league['batting', '2016 Summer'] = []                               # already read, so not asked for again
    sb._career.clear()
    assert hr('Kyle Thomas') == 6
    sb.cbl_feed._old_seasons.clear(); sb._career.clear(); sb._career_tried.clear()
    assert sb.find_career('batting', 'Kyle Thomas') is None             # a season is missing


def test_player_pop_up(client, league, monkeypatch):
    setup_game(client, away=lineup('Jose Ruiz', 'Al Arm'))
    row = {'csv_player_id': 'x1', 'first_name': 'Jose', 'last_name': 'Ruiz', 'pronunciation': 'Jose Roo-EEZ', 'bats': 'S', 'throws': 'R', 'height': '6.01',
           'weight': '200', 'birthdate': '2000-01-02', 'birthplace': 'Windsor, ON', 'current_team_name': ''}
    game = lambda day, other, h, **kw: {'gameDate': day, 'opponentName': other, 'isHomeTeam': True, 'atBats': 4, 'hits': h, 'competitionPhase': 'regular_season', **kw}
    foe = sb.game_state['home']['name']
    page = {'player': {'bio': 'Two-time batting champion'}, 'awards': {'mvp': [{'year': 2024, 'type': 'regular'}], 'rookie': [2023]},
            'gameLogs': {'batting': [game('2025-08-03', foe, 2, homeRuns=1, rbi=3), game('2025-08-02', foe, 1), game('2025-08-01', 'Other', 1),
                                     game('2025-07-30', 'Other', 0), game('2999-01-01', foe, 4)]}}
    monkeypatch.setattr(sb.people, '_cached', lambda what, load, empty: {('player details',): {'jose ruiz': [('', {'row': row})]}, ('player page', 'x1'): page}.get(what, empty))
    settle()
    sb.load_career('batting', retry=True)
    get = lambda **q: client.get('/api/player', query_string={'side': 'away', 'name': 'Jose Ruiz', 'role': 'bat', **q})
    d = get().get_json()
    facts = dict(d['facts'])
    assert (d['say'], facts['Bats'], facts['From'], facts['Size']) == ('Roo-EEZ', 'Switch', 'Windsor, Ontario', '6\'1", 200 lbs')
    assert (facts['Awards'], facts['Notes']) == ('MVP 2024, Rookie of the Year 2023', 'Two-time batting champion')
    assert d['games']['against'] == '3-for-8 (.375), 1 HR, 3 RBI in 2 games' and d['games']['streak'] == '3 games in a row with a hit'
    assert [g['day'] for g in d['games']['last']] == ['2025-08-03', '2025-08-02', '2025-08-01', '2025-07-30']       # today and later left out
    table = {r['label']: dict(zip(d['table']['heads'], r['cells'])) for r in d['table']['rows']}
    assert table['2025']['HR'] == 4 and table['2024']['AVG'] == '.250' and table['Career']['HR'] == 6
    assert get(name='Nobody').status_code == 404 and get(side='x').status_code == 404
    say = lambda text: client.post('/api/player', json={'name': 'José Ruiz', 'say': text}).get_json()['success']
    shown = lambda: next(b['say'] for b in client.get('/api/commentary').get_json()['away']['batters'] if b['name'] == 'Jose Ruiz')
    try:
        assert say('HO-zay') and shown() == 'HO-zay' and sb.profiles.Names(os.path.dirname(sb.names_said.path)).own == {'jose ruiz': 'HO-zay'}
        assert say(' ') and shown() == 'Roo-EEZ'
    finally:
        sb.names_said.own = {}
    assert sb.profiles.Names('/nowhere').said('Drew Howard', '') == ''


def test_current_batter_picks_its_own_stats(client, monkeypatch):
    setup_game(client)
    game = sb.game_state
    year, last = sb.season_year(sb.SUPABASE_SEASON), sb.season_year(sb.LAST_SEASON)
    p = game['away']['lineup'][0]
    p.update(season_ab=60, season_h=18)
    recent, runners = {}, {}
    monkeypatch.setattr(sb, 'lately', lambda name, team, source, kind='batting': ('Last 5 Games', recent) if recent else ('', {}))
    monkeypatch.setattr(sb.on_base, 'line', lambda name, team, kind, y: runners.get((kind, y)))
    monkeypatch.setattr(sb, 'close_to', lambda p, kind: [])
    sb._auto_up.clear(); sb._auto_mine.clear(); sb._auto_used.clear()
    slab = sb.graphics.clean({'design': 'stats', 'type': 'player', 'name': '@batter', 'lines': [{'kind': 'stats', 'source': 'auto', 'stats': []}]})
    pick = lambda: sb.settle_auto(slab)[1]
    assert (pick()['source'], pick()['why']) == ('season', 'First time up')
    p['season_ab'] = 3
    monkeypatch.setattr(sb, 'last_season_stats', lambda name: {**dict.fromkeys((*sb.BATTER_SEASON_KEYS, 'season_runs', 'season_slg'), 1), 'season_ab': 100})
    assert pick()['source'] == 'last_season'
    p.update(season_ab=60, plate_appearances=1, at_bats=1)
    assert pick()['source'] == 'today'                                  # 0-for-1 is shown too
    recent.update({'G': 5, 'H': 1, 'AB': 14, 'H-AB': '1-14'})
    assert (pick()['source'], pick()['why']) == ('last_5', 'Cold: 1-14 in the last 5 games')
    recent.update({'H': 7, 'H-AB': '7-14'})
    assert pick()['why'].startswith('Hot')
    game['bases'].update(first='A', second='B', third='C')
    runners['full', last] = [4, 4, 1, 9]
    assert pick()['source'] == 'last_5'                                 # four at-bats is too few
    runners['full', last] = [6, 0, 0, 0]
    assert (pick()['source'], pick()['why']) == ('full', 'Bases loaded: 0-6')
    graphic = sb.build_graphic(slab)
    assert graphic['tab'] == f'Bases Loaded, {last}' and [r['value'] for r in graphic['rows']] == ['0-6', '0', '0', '.000']
    game['bases']['first'] = None
    runners['risp', year] = [20, 5, 1, 8]
    assert pick()['source'] == 'last_5'
    game['inning'] = 7
    assert pick()['source'] == 'risp'
    game['home']['score']['R'] = 4
    assert pick()['source'] == 'last_5'
    monkeypatch.setattr(sb, 'close_to', lambda p, kind: [(.5, 'career', 'rbi', 48, 50)])
    assert (pick()['label'], pick()['stats'][0]) == ('Career (2 RBI From 50)', 'RBI')
    game['bases']['first'] = 'A'
    assert pick()['source'] == 'full'                                   # the milestone can wait, the bases can't
    game['bases']['first'] = None

    # On air it stays put for this batter, and each kind is used once a game
    client.post('/api/graphics/live', json={'slab': slab})
    source = lambda: sb.on_air(1)['choice']['source']
    assert source() == 'career'
    client.post('/api/slab/show')
    assert source() == 'career'
    monkeypatch.setattr(sb, 'close_to', lambda p, kind: [])
    assert source() == 'career'
    mine = lambda s: client.post('/api/graphics/source', json={'screen': 1, 'source': s}).get_json()['success']
    assert mine('last_10') and {k: sb.on_air(1)['choice'][k] for k in ('source', 'why', 'mine')} == {'source': 'last_10', 'why': 'Picked by you, for this batter only', 'mine': True}
    assert not mine('nonsense') and mine('') and source() == 'last_5'
    monkeypatch.setattr(sb, 'close_to', lambda p, kind: [(.5, 'career', 'rbi', 48, 50)])
    client.post('/api/slab/hide')
    p['plate_appearances'] = 2
    assert source() == 'today'                                          # the milestone and the streak have both been up
    client.post('/api/graphics/live', json={})
    assert not mine('today')


def test_pitcher_on_the_mound_picks_its_own_stats(slabs, monkeypatch):
    setup_game(slabs)
    game, p = sb.game_state, sb.active_pitcher()
    recent = {}
    monkeypatch.setattr(sb, 'lately', lambda name, team, source, kind='batting': ('Last 3 Starts', recent) if recent else ('', {}))
    monkeypatch.setattr(sb, 'close_to', lambda p, kind: near)
    monkeypatch.setattr(sb, 'last_season_pitching', lambda name: {'season_ip': '60.0'})
    near = []
    sb._auto_up.clear(); sb._auto_mine.clear(); sb._auto_used.clear()
    slab = next(x['slab'] for x in sb.slabs.all()['presets'] if x['id'] == 'pitcher')
    pick = lambda: sb.settle_auto(slab)[1]
    p.update(season_ip='40.1', season_era=3.2)
    assert (pick()['source'], pick()['why']) == ('season', 'First inning on the mound')
    p.update(outs_recorded=2, pitch_count=14)
    game['outs'] = 2
    assert pick()['source'] == 'season'                                 # still the first
    p['season_ip'] = '4.2'
    assert pick()['source'] == 'last_season'
    p.update(outs_recorded=6, strikeouts=3, pitch_count=31)
    game.update(inning=3, outs=0)
    assert pick()['source'] == 'today'
    assert [(r['value'], r['label']) for r in sb.build_graphic(slab)['rows']] == [('2.0', 'IP'), ('3', 'K'), ('31', 'PITCHES')]
    recent.update({'G': 3, 'IP': '15.0', 'ERA': '4.20', 'K': 9, 'BB': 2})
    assert pick()['source'] == 'today'
    recent['ERA'] = '9.60'
    assert pick()['why'] == 'Cold: 9.60 ERA in the last 3 starts'
    recent['ERA'] = '1.80'
    assert pick()['why'].startswith('Hot')
    recent['IP'] = '8.2'
    assert pick()['source'] == 'today'                                  # too few innings to say
    near.append((.6, 'career', 'k', 97, 100))
    assert (pick()['label'], pick()['stats']) == ('Career (3 Strikeouts From 100)', ['K', 'ERA', 'W-L', 'IP'])

    # Up through the inning, then today in the next one
    slabs.post('/api/graphics/live', json={'preset': 'pitcher'})
    slabs.post('/api/slab/show')
    choice = lambda: sb.on_air(1)['choice']
    assert choice()['source'] == 'career'
    p['outs_recorded'], game['outs'] = 7, 1
    near.clear()
    assert choice()['source'] == 'career'
    assert [o['source'] for o in choice()['offer']] == ['', 'season', 'today', 'last_3', 'career']
    game['inning'] = 4
    assert choice()['source'] == 'today'
    slabs.post('/api/add-player-entry', json={'team': 'home', 'role': 'pitcher', 'name': 'Rae Lief', 'number': '55'})
    assert choice()['source'] == 'last_season' and 'First inning' in choice()['why']


def test_rundown_changes_an_automatic_graphic(slabs):
    setup_game(slabs)
    sb._auto_up.clear(); sb._auto_mine.clear(); sb._auto_used.clear()
    edit = lambda **k: slabs.post('/api/rundown/edit', json=k).get_json()
    now = lambda: slabs.get('/api/rundown').get_json()
    section = edit(do='add-section', name='Game')['id']
    batter, plain = (edit(do='add', preset=x, section=section)['id'] for x in ('batter', 'matchup'))
    edit(do='cue', id=batter)
    auto = now()['auto']
    assert auto['item'] == batter and auto['why'] == 'Why: First time up' and [o['name'] for o in auto['offer'] if o['on']] == ['Automatic']
    pick = lambda **k: slabs.post('/api/graphics/source', json=k).get_json()
    assert pick(item=batter, source='career')['success']
    d = now()
    assert d['auto']['mine'] and d['cued']['graphic']['tab'].startswith('Career') and 'choice' not in d['cued']['graphic']
    slabs.post('/api/rundown/take')
    edit(do='cue', id=plain)
    auto = now()['auto']
    assert 'item' not in auto and auto['screen'] == 1 and auto['source'] == 'career'      # still there for what is on air
    assert pick(screen=1, source='')['success'] and now()['auto']['source'] == 'season'
    assert not pick(screen=1, source='last_4')['success'] and not pick(item=plain, source='today')['success']
    slabs.post('/api/slab/hide?screen=1')
    assert now()['auto'] is None


def test_only_big_milestones_within_reach(monkeypatch):
    monkeypatch.setattr(sb, 'career_ready', lambda kind: True)
    monkeypatch.setattr(sb, 'find_career', lambda kind, name: career)
    career = {}
    def near(**totals):
        career.clear()
        career.update({k: v for k, v in totals.items() if k.startswith('career')})
        p = {'name': 'Al Bat', 'strikeouts': 0, **{k: v for k, v in totals.items() if k.startswith('season')}}
        return [(span, stat, target) for _, span, stat, _, target in sb.close_to(p, 'pitching' if any(k.endswith('_k') for k in totals) else 'batting')]
    assert near(season_hr=9) == [('season', 'hr', 10)] and near(career_hr=49) == [('career', 'hr', 50)]
    assert near(season_rbi=47) == [('season', 'rbi', 50)] and near(career_h=98) == [('career', 'h', 100)] and near(season_k=45) == [('season', 'k', 50)]
    for far in ({'season_hr': 8}, {'career_hr': 46}, {'season_rbi': 46}, {'career_h': 97}, {'season_sb': 18}, {'season_k': 44}):
        assert near(**far) == []
    for small in ({'season_hr': 4}, {'career_rbi': 48}, {'season_rbi': 24}, {'season_sb': 9}, {'career_sb': 24}, {'career_k': 24}):
        assert near(**small) == []
    assert set(sb.BIG_MILESTONES) == set(sb.MILESTONE_THRESHOLDS)
    assert all(any(t % every == 0 for t in sb.MILESTONE_THRESHOLDS[k][0]) for k, every in sb.BIG_MILESTONES.items())


def test_situations_are_added_up(tmp_path, monkeypatch):
    play = lambda result, on, rbi=0, who='a': {'data': {'type': 'at_bat_complete', 'batterId': who, 'outcome': result, 'rbiCount': rbi, 'baseRunnersBeforePlay': on}}
    full, second, empty = ({'first': 'x', 'second': 'y', 'third': 'z'}, {'first': None, 'second': 'y', 'third': None}, {'first': None, 'second': None, 'third': None})
    file = {'updated_by': 'someone@example.com', 'snapshot': {'awayTeam': {'roster': [{'id': 'a', 'name': 'Al Bat'}]}, 'homeTeam': {}, 'liveGame': {'events': [
        play('home_run', full, 4), play('walk', full, 1), play('strikeout_swinging', second), play('single', empty), play('double', None), play('single', full, 1, 'nobody'), {'data': {'type': 'pitch'}}]}}}
    ids = [{'publicGameId': f'x-at-y-2026-06-0{n}', 'status': s, 'eventType': t, 'homeTeam': 'Y', 'awayTeam': 'X'} for n, s, t in (
        (1, 'completed', 'regular_game'), (2, 'completed', 'playoff_game'), (3, 'setup', 'regular_game'))]
    monkeypatch.setattr(sb.cbl_feed, 'league', lambda *a, **k: ids)
    go = threading.Event()
    monkeypatch.setattr(sb.cbl_feed, 'game_file', lambda i: go.wait(5) and file)
    path = str(tmp_path / 'situations.json')
    s = sb.situations.Situations(path)
    assert s.line('Al Bat', 'X', 'full', 2026) is None                  # nothing until every game is in
    go.set()
    end = time.time() + 5
    while s.line('Al Bat', 'X', 'full', 2026) is None and time.time() < end:
        time.sleep(.01)
    assert s.line('Al Bat', 'X', 'full', 2026) == [1, 1, 1, 5] and s.line('Al Bat', 'X', 'risp', 2026) == [2, 1, 1, 5]
    while not os.path.exists(path) and time.time() < end:                # it answers a moment before it has saved
        time.sleep(.01)
    saved = open(path).read()
    assert '@' not in saved and list(json.loads(saved)) == ['x-at-y-2026-06-01']


def test_last_games_add_up():
    game = lambda day, **kw: {'gameDate': day, **kw}
    page = {'gameLogs': {'batting': [game(f'2026-06-0{d}', atBats=4, hits=2, doubles=1, homeRuns=1, rbi=3, walks=1, hitByPitch=0, sacrificeFlies=0) for d in range(1, 8)],
                         'pitching': [game('2026-06-01', inningsPitched='6.1', earnedRuns=2, strikeouts=7, walks=1, hitsAllowed=4, starts=1)]}}
    year, rows = sb.profiles.log(page, 'batting')
    five = sb.profiles.add_up(rows[:5], 'batting')
    assert year == '2026' and rows[0]['gameDate'] == '2026-06-07'
    assert (five['H-AB'], five['AVG'], five['HR'], five['RBI'], five['OBP'], five['SLG'], five['OPS']) == ('10-20', '.500', 5, 15, '.600', '1.500', '2.100')
    arm = sb.profiles.add_up(sb.profiles.log(page, 'pitching')[1], 'pitching')
    assert (arm['IP'], arm['ERA'], arm['WHIP'], arm['K']) == ('6.1', '2.84', '0.79', 7)


def test_career_name_matching(league):
    league['batting', '2024 Summer'] += [bat('Mike Johnson', hits=99), bat('Joshua Reed', hits=7)]
    assert sb.find_career('batting', 'Marcus Johnson') is None         # not the same person
    assert sb.find_career('batting', 'M. Johnson')['career_h'] == 99
    assert sb.find_career('batting', 'Josh Reed')['career_h'] == 7


def test_career_is_never_short_a_season(league, client):
    down = league.pop(('batting', '2025 Summer'))
    settle(), sb._career.clear(), sb._career_tried.clear()             # the reset before this test may have read them already
    assert sb.find_career('batting', 'Jose Ruiz') is None
    p = {'name': 'Jose Ruiz'}
    sb.hydrate_player(p)
    assert not p['career_loaded']                                      # tried again later
    league['batting', '2025 Summer'] = down
    assert play(client, 'career-lookup', name='Jose Ruiz')['career_hr'] == 6


def test_uploaded_career_totals(league, client):
    text = '\ufeffClub totals,,,\nPlayer,G,AB,R,H,2B,3B,HR,RBI,SB,AVG,Seasons\nJose Ruiz,100,400,50,120,20,2,30,80,9,.300,4\nOld Timer,5,10,1,3,0,0,1,2,0,.300,1\n'
    setup_game(client, away=lineup('José Ruiz'))
    assert play(client, 'career-history', kind='batting', csv=text)['success'] is False       # season not chosen
    assert play(client, 'career-history', kind='pitching', csv=text, through=2024)['success'] is False
    assert play(client, 'career-history', kind='batting', csv='a,b\n1,2', through=2024)['success'] is False
    assert play(client, 'career-history', kind='batting', csv=text, through=2024)['players'] == 2
    p = sb.game_state['away']['lineup'][0]
    assert (p['career_hr'], p['career_h'], p['career_seasons']) == (34, 130, 5)     # 2024 not counted twice
    assert sb.find_career('batting', 'Old Timer')['career_hr'] == 1
    assert client.get('/api/career-history').get_json()['batting'] == {'through': 2024, 'players': 2}
    play(client, 'career-history', kind='batting')
    assert p['career_hr'] == 6


def test_career_file_uploaded_while_the_cbl_answers(league, client, monkeypatch):
    text = 'Player,G,AB,R,H,2B,3B,HR,RBI,SB,AVG,Seasons\nOld Timer,5,10,1,3,0,0,1,2,0,.300,1\n'
    sb.load_career('batting')
    real, reading, uploaded = sb.load_career_history, threading.Event(), threading.Event()
    def slow():                         # the file is read, and only then does the upload arrive
        history = real()
        if threading.current_thread() is loader:
            reading.set()
            uploaded.wait(.5)
        return history
    monkeypatch.setattr(sb, 'load_career_history', slow)
    loader = threading.Thread(target=sb.read_career, args=('batting',))
    loader.start()
    assert reading.wait(5)
    assert play(client, 'career-history', kind='batting', csv=text, through=2024)['players'] == 1
    uploaded.set()
    loader.join()
    assert sb.find_career('batting', 'Old Timer')['career_hr'] == 1


def test_traded_player_gets_the_whole_season():
    rows = sb.cbl_feed.combine_trades([
        bat('A B', games=31, atBats=100, hits=30, homeRuns=2, walks=10, sacrificeFlies=1, advancedBatting={'hitByPitch': 1}),
        bat('A B', 'WELLANDJ', games=16, atBats=50, hits=10, doubles=5, walks=5), bat('C D', atBats=3)])
    a, b, c = rows
    assert (a['teamId'], b['teamId']) == ('CHATHAMK', 'WELLANDJ') and a['atBats'] == b['atBats'] == 150
    assert (a['battingAvg'], a['slg'], a['hitByPitch'], a['obp']) == (.267, .34, 1, .335) and c['atBats'] == 3


def test_only_the_schedule_uses_a_google_sheet(client):
    users = [f for f in os.listdir(ROOT) if f.endswith('.py') and 'spreadsheets/d' in open(os.path.join(ROOT, f), encoding='utf-8').read()]
    assert users == ['schedule_sheet.py']


# ── Less common plays ────────────────────────────────────────────────────────
def on_base(**bases):
    sb.game_state['bases'] = {**sb.empty_bases(), **bases}


def away(i):
    return sb.game_state['away']['lineup'][i]


def test_double_play_removes_the_runner_and_gives_no_rbi(client):
    setup_game(client)
    on_base(first='Player8', third='Player9')
    play(client, 'gidp')
    assert sb.game_state['outs'] == 2 and sb.game_state['bases'] == {'first': None, 'second': None, 'third': 'Player9'}
    play(client, 'move-runner', **{'from': 'third', 'to': 'scores'})
    assert sb.game_state['away']['score']['R'] == 1 and [away(i)['rbi'] for i in range(9)] == [0] * 9


@pytest.mark.parametrize('advanced', [False, True])
def test_rbi_goes_to_the_batter_who_made_the_out(client, advanced):
    setup_game(client)
    play(client, 'next-batter')
    on_base(third='Player9')
    play(client, 'ground-out')
    if advanced:
        play(client, 'next-batter')
    play(client, 'move-runner', **{'from': 'third', 'to': 'scores'})
    assert [away(i)['rbi'] for i in range(3)] == [0, 1, 0]


def test_sac_fly(client):
    setup_game(client)
    assert play(client, 'sac-fly')['success'] is False and sb.game_state['outs'] == 0
    on_base(first='Player8', third='Player9')
    assert play(client, 'sac-fly')['action'] == 'next_batter'
    b = away(0)
    assert (b['rbi'], b['at_bats'], b['plate_appearances'], away(8)['runs']) == (1, 0, 1, 1)
    g = sb.game_state
    assert (g['outs'], g['away']['score']['R'], g['bases']['first'], g['bases']['third']) == (1, 1, 'Player8', None)
    assert g['home']['pitchers'][0]['runs_allowed'] == 1
    on_base(third='Player9')
    g['outs'] = 2
    assert play(client, 'sac-fly')['success'] is False


def test_strikeout_reached_first(client):
    setup_game(client)
    play(client, 'strikeout', reached=True)
    p = sb.game_state['home']['pitchers'][0]
    assert (sb.game_state['outs'], p['strikeouts'], p['outs_recorded'], away(0)['at_bats']) == (0, 1, 0, 1)
    assert sb.game_state['bases']['first'] == 'Player1'
    assert play(client, 'strikeout', reached=True)['success'] is False      # first is occupied
    sb.game_state['outs'] = 2
    on_base(first='Player7', second='Player8', third='Player9')
    play(client, 'strikeout', reached=True)
    assert sb.game_state['outs'] == 2 and sb.game_state['away']['score']['R'] == 1 and away(0)['rbi'] == 0


def test_steal_of_home_and_run_without_rbi(client):
    setup_game(client)
    for extra, steals in (({'is_steal': True}, 1), ({'rbi': False}, 1)):
        on_base(third='Player9')
        play(client, 'move-runner', **{'from': 'third', 'to': 'scores', **extra})
        assert away(8)['sb'] == steals
    assert away(8)['runs'] == 2 and sum(away(i)['rbi'] for i in range(9)) == 0


def test_intentional_walk_adds_no_pitch(client):
    setup_game(client)
    play(client, 'walk', intentional=True)
    p = sb.game_state['home']['pitchers'][0]
    assert (p['pitch_count'], p['walks'], sb.game_state['bases']['first']) == (0, 1, 'Player1')


# ── The automatic next batter and change of sides ────────────────────────────
def wait_for(check, seconds=3):
    end = time.time() + seconds
    while not check() and time.time() < end:
        time.sleep(.01)
    return check()


def test_next_batter_comes_up_once_with_no_device_open(client, monkeypatch):
    monkeypatch.setattr(sb, 'NEXT_BATTER_DELAY', .1)
    setup_game(client)
    play(client, 'hit', type='single')
    assert wait_for(lambda: fields(client)['name'] == 'Away Player2')
    monkeypatch.setattr(sb, 'NEXT_BATTER_DELAY', .3)
    play(client, 'hit', type='single')
    play(client, 'next-batter')                    # pressed on another device before the wait is over
    time.sleep(.6)
    assert fields(client)['name'] == 'Away Player3'
    play(client, 'ground-out')
    client.post('/api/undo')                       # undo also stops the waiting change
    time.sleep(.6)
    assert fields(client)['name'] == 'Away Player3' and sb.game_state['outs'] == 0


def test_sides_change_by_themselves(client, monkeypatch):
    monkeypatch.setattr(sb, 'INNING_DELAY', .1)
    setup_game(client)
    sb.game_state['outs'] = 2
    play(client, 'fly-out')
    assert wait_for(lambda: not sb.game_state['top_inning'])
    assert sb.game_state['away']['current_batter_index'] == 1 and sb.game_state['outs'] == 0


def test_batter_leads_off_again_when_a_runner_ends_the_inning(client):
    setup_game(client)
    play(client, 'hit', type='single')
    play(client, 'next-batter')
    sb.game_state['outs'] = 2
    play(client, 'ball')
    play(client, 'runner-out', base='first')
    play(client, 'change-inning')
    assert sb.game_state['away']['current_batter_index'] == 1
    play(client, 'change-inning')
    play(client, 'hit', type='single')
    sb.game_state['outs'] = 2
    play(client, 'runner-out', base='first')       # out on the same play, so this batter is done
    play(client, 'change-inning')
    assert sb.game_state['away']['current_batter_index'] == 2


def test_resume_brings_up_the_batter_that_was_waiting(client, saves, monkeypatch):
    setup_game(client)
    play(client, 'hit', type='single')
    crash(client)
    monkeypatch.setattr(sb, 'NEXT_BATTER_DELAY', .1)
    play(client, 'resume', resume=True)
    assert wait_for(lambda: fields(client)['name'] == 'Away Player2')


def test_next_batter_after_three_outs_changes_sides_once(client):
    setup_game(client)
    sb.game_state['outs'] = 2
    play(client, 'ground-out')
    play(client, 'next-batter')
    g = sb.game_state
    assert (g['top_inning'], g['outs'], g['away']['current_batter_index']) == (False, 0, 1)
    assert sb._advance is None


def test_scoring_only_pitches_and_letting_the_cbl_fill_the_line(client):
    setup_game(client)
    sb.live_status.update(first_sync=False, version=0, team_hits=True)
    arm = sb.game_state['home']['pitchers'][0]
    for p in ('ball', 'strike', 'foul'):
        play(client, p)
    on_base(third='Player9')
    play(client, 'in-play')
    play(client, 'move-runner', **{'from': 'third', 'to': 'scores'})
    g = sb.game_state
    assert (arm['pitch_count'], arm['strikes'], arm['balls'], g['balls'], g['strikes']) == (4, 3, 1, 0, 0)
    assert g['bases'] == {'first': 'Player1', 'second': None, 'third': None} and g['away']['score']['R'] == 1
    assert (away(0)['plate_appearances'], away(0)['rbi']) == (0, 0)
    play(client, 'next-batter')
    play(client, 'in-play', out=True)
    assert (g['outs'], arm['pitch_count'], away(1)['plate_appearances']) == (1, 5, 0)
    sb.live_apply(box([line(ab=1, h=1, rbi=1), line('Away Player2', ab=1)]))
    assert (away(0)['hits'], away(0)['rbi'], away(1)['at_bats']) == (1, 1, 1)
    assert (g['away']['score']['H'], g['outs'], arm['pitch_count']) == (1, 1, 5)
    client.post('/api/undo')
    assert g['outs'] == 0 and sb.game_state['home']['pitchers'][0]['pitch_count'] == 4


def test_the_ipad_gets_every_button_back_when_the_cbl_stops(client, monkeypatch):
    setup_game(client)
    clock = [time.time()]
    monkeypatch.setattr(sb.time, 'time', lambda: clock[0])
    live = lambda: json.loads(client.get('/api/state').data)['live']
    bat = lambda n: [(play(client, 'in-play', out=i % 3 == 0), play(client, 'next-batter')) for i in range(n)]
    answers = lambda b: (sb.live_apply(b), sb.live_status.update(last_ok=clock[0], error=''))
    sb.live_disconnect()
    assert live()['state'] == 'off'
    monkeypatch.setattr(sb, '_live_seen', None)
    sb.live_status.update(enabled=True, game_id='g', last_ok=0, first_sync=True)
    assert live()['state'] == 'waiting'
    answers(box([line(ab=1)]))
    assert live()['state'] == 'live'
    sb.live_status['error'] = 'The CBL could not be reached'
    assert live()['state'] == 'live'                 # one missed answer is nothing
    clock[0] += sb.LIVE_LOST + 1
    assert live()['state'] == 'lost'
    answers(box([line(ab=1)]))
    assert live()['state'] == 'live'
    clock[0] += 3600
    answers(box([line(ab=1)]))
    assert live()['state'] == 'live'                 # nobody has batted here either: a rain delay
    bat(3)
    assert live()['state'] == 'live'
    bat(1)
    assert live()['state'] == 'frozen' and live()['still'] == 61
    assert sb.panel_lights()['cbl'] == ('bad', 'Stats LOST')
    answers(box([line(ab=2, h=1)]))
    assert live()['state'] == 'live'
    bat(6)
    assert live()['state'] == 'live'                 # a quick inning before the scorekeeper catches up
    sb.live_disconnect()


def test_the_batters_own_number_is_under_each_stat(client):
    setup_game(client)
    pick = lambda source: json.loads(client.post('/api/batter-graphic', json={'source': source}).data)
    p = away(0)
    p.update(at_bats=3, hits=2, plate_appearances=3, rbi=4)
    d = pick('today')
    assert set(d['numbers']) <= set(d['offers']) and (d['numbers']['H-AB'], d['numbers']['RBI'], d['numbers']['HR']) == ('2-3', '4', '0')
    season = pick('season')['numbers']
    assert season['AVG'] == sb.batter_stat_line(p, 'season')['AVG'] and 'H-AB' not in season
    assert json.loads(client.get('/api/batter-graphic').data)['numbers'] == season
    for source in ('last_season', 'career', 'last_5', 'other'):
        assert isinstance(pick(source)['numbers'], dict)
    for source in ('info', 'auto'):
        assert pick(source)['numbers'] == {}         # these choose for themselves


def test_the_graphics_on_the_ipads_game_tab(client):
    setup_game(client)
    quick = lambda: json.loads(client.get('/api/state').data)['quick']
    get = lambda url: json.loads(client.get(url).data)
    client.get('/api/slab/hide'), client.get('/api/scorebug/hide')
    arm = sb.active_pitcher()
    assert quick()['up'] == [] and quick()['bug'] is False and quick()['side'] == sb.side_pitching() == 'home'
    get('/api/scorebug/toggle')
    assert quick()['bug'] is True
    for show in ('today', 'stats'):
        assert get(f'/api/player/toggle/{quick()["side"]}/P?as={show}')['success'] and quick()['up'] == ['pitcher-' + show]
    get(f'/api/player/toggle/{quick()["side"]}/P?as=stats')
    assert quick()['up'] == []
    assert get('/api/scorebug/due')['success'] and quick()['up'] == ['bug-due']
    get('/api/scorebug/due')
    sb.slabs.warming({'team': sb.game_state['home']['name'], 'name': arm['name'], 'number': ''})
    assert quick()['warming'] == ''                  # he is in the game now
    sb.game_state['outs'] = 3
    assert quick()['side'] == 'away'


def test_four_picked_stats_have_a_headline_and_a_number(client):
    setup_game(client)
    away(0).update(season_ab=15, season_h=4, season_hr=2, season_rbi=9, season_sb=3)
    pick = lambda *stats: client.post('/api/batter-graphic', json={'source': 'season', 'stats': list(stats)})
    assert pick('AVG', 'HR', 'RBI', 'SB').status_code == 200
    f = fields(client)
    assert [(f[f'stat_headline_{i}'], f[f'stat_{i}']) for i in (1, 2, 3, 4)] == [
        ('AVG', '.267'), ('HR', 2), ('RBI', 9), ('SB', 3)]
    assert pick('AVG', 'HR', 'RBI', 'SB', 'H').status_code == 400


def test_batter_file_carries_the_batting_teams_colours_and_logo(client):
    setup_game(client)
    ids = []
    for name, colour in (('London Majors', '#111111'), ('Barnstormers', '#222222')):
        t = client.post('/api/teams', json={'name': name, 'primary': colour, 'secondary': '#333333'}).get_json()['team']
        ids.append(t['id'])
        client.post(f"/api/teams/{t['id']}/assets", content_type='multipart/form-data',
                    data={'kind': 'logo', 'file': (io.BytesIO(b'img'), 'logo.png')})
    seen = []
    for _ in range(2):
        f = fields(client)
        assert os.path.isfile(f['team_logo']) and f['team_colour_2'] == '#333333'
        assert client.get('/api/dueup.json').get_json()['logo'] == f['team_logo']
        seen.append((f['team_colour'], f['team_logo']))
        play(client, 'change-inning')
    assert [c for c, _ in seen] == ['#111111', '#222222'] and seen[0][1] != seen[1][1]
    for i in ids:
        client.delete(f'/api/teams/{i}')


# ── Commentary screen ────────────────────────────────────────────────────────
def test_commentary_screen_marks_who_is_up_due_and_on_base(client):
    setup_game(client)
    get = lambda: client.get('/api/commentary').get_json()
    marks = lambda t: [(b['name'][-7:], b['tag'], b['status']) for b in t['batters'] if b['tag']]
    before = json.dumps(sb.game_state, sort_keys=True, default=str)
    d = get()
    assert json.dumps(sb.game_state, sort_keys=True, default=str) == before
    assert marks(d['away']) == [('Player1', 'AT BAT', 'up'), ('Player2', 'ON DECK', 'due'), ('Player3', 'IN HOLE', 'due')]
    assert marks(d['home']) == [] and d['home']['focus']['name'] == 'Bo Bullpen'
    assert (d['period'], d['count']) == ('TOP 1ST', '0-0, 0 out')
    play(client, 'hit', type='single')
    play(client, 'next-batter')
    d = get()
    assert d['away']['batters'][0]['base'] == 'ON 1B' and d['away']['batters'][0]['today'][:3] == [1, 0, 1]
    assert d['away']['focus']['name'] == 'Away Player2'
    sb.game_state['outs'] = 2
    play(client, 'ground-out')
    d = get()
    assert d['period'] == 'MIDDLE 1ST' and marks(d['away']) == []
    assert (d['away']['focus']['name'], d['away']['focus']['role']) == ('Al Arm', 'Pitching next')
    assert not any(d['bases'].values()) and not any(b['base'] for b in d['away']['batters'])
    assert [m[1:] for m in marks(d['home'])] == [('1ST UP', 'due'), ('2ND UP', 'due'), ('3RD UP', 'due')]
    sb.game_state['game_final'] = True
    d = get()
    assert d['period'] == 'FINAL' and marks(d['home']) == marks(d['away']) == []
    assert b'/api/commentary' in client.get('/stats').data


def test_commentary_cards(client, monkeypatch):
    setup_game(client)
    def cards():
        sb._more['at'] = 0
        return {c['title']: [tuple(r) for r in c['rows']] for c in client.get('/api/commentary').get_json()['cards']}
    monkeypatch.setattr(sb, 'series_lines', lambda names: ['First meeting of the season'])
    monkeypatch.setattr(sb.weather, 'fields', lambda start: {'now_temp': '24\u00b0C', 'now_condition': 'Sunny', 'now_wind': 'SW 12 km/h, gusts 30'})
    monkeypatch.setattr(sb, 'other_scores', lambda: [{'status': 'Top 4', 'away': {'abbr': 'LON', 'runs': 2}, 'home': {'abbr': 'BAR', 'runs': 1}}])
    monkeypatch.setitem(sb.setup_state(), 'umpires', {**dict.fromkeys(sb.UMPIRE_SPOTS, ''), 'home': 'Pat Plate'})
    career = {'batting': {'career_hr': 48, 'career_rbi': 60, 'career_sb': 0, 'career_h': 98}, 'pitching': {'career_k': 95}}
    monkeypatch.setattr(sb, 'career_ready', lambda kind: True)
    monkeypatch.setattr(sb, 'find_career', lambda kind, name: career[kind] if name in ('Away Player1', 'Bo Bullpen') else None)
    now = cards()
    assert 'How they scored' not in now
    assert now['Tonight'] == [('Now', '24\u00b0C, Sunny, wind SW 12 km/h'), ('', 'First meeting of the season'), ('Umpires', 'Pat Plate')]
    assert now['Around the CBL'] == [('Top 4', 'LON 2, BAR 1')]
    near = [t for _, t in now['Close to a milestone']]
    assert len(near) == 2 and any('2 hits from 100 in a career' in t for t in near) and any(t.startswith('Bo Bullpen') and '5 strikeouts from 100' in t for t in near)
    play(client, 'hit', type='hr')
    now = cards()
    assert now['How they scored'][0][0] == 'Top 1st' and 'home run' in now['How they scored'][0][1]
    near = [t for _, t in now['Close to a milestone']]
    assert any('1 hit from 100' in t for t in near) and any('1 home run from 50' in t for t in near)
    # One going wrong leaves the rest
    def broken():
        raise KeyError('x')
    monkeypatch.setattr(sb, 'other_scores', broken)
    assert set(cards()) == {'How they scored', 'Close to a milestone', 'Tonight'}


def test_commentary_screen_before_any_setup(client):
    d = client.get('/api/commentary').get_json()
    assert d['away']['batters'] == [] and d['away']['focus'] is None


# ── Starting pitchers ────────────────────────────────────────────────────────
def starters(c, query=''):
    root = ET.fromstring(c.get('/api/startingpitchers.xml' + query).data)
    return [{x.tag: x.text or '' for x in row} for row in root]


def test_starting_pitchers_two_rows_with_stats(client):
    setup_game(client)
    sb.game_state['home']['pitchers'][0].update(
        season_w=4, season_l=2, season_era=3.1, season_whip=1.214, season_ip='45.2', season_k=52, season_games=8,
        career_ip='120.1', career_era='3.40', career_w=11, career_l=6, career_k=130)
    home, away_row = starters(client)
    assert (home['page'], home['team'], home['pitcher_name'], home['last_name'], home['pitcher_number']) == (
        '1', 'Barnstormers', 'Bo Bullpen', 'Bullpen', '31')
    assert [home['season_' + k] for k in ('record', 'era', 'whip', 'ip', 'strikeouts')] == ['4-2', '3.10', '1.21', '45.2', '52']
    assert [home['career_' + k] for k in ('record', 'era', 'ip', 'strikeouts')] == ['11-6', '3.40', '120.1', '130']
    assert (away_row['pitcher_name'], away_row['season_era'], away_row['career_era']) == ('Al Arm', '-', '-')
    assert home['team_colour'].startswith('#') and list(home) == list(away_row)
    assert starters(client, '?page=2') == [away_row]
    assert client.get('/api/startingpitchers.xml?page=3').status_code == 400


def test_starting_pitchers_stay_after_a_pitching_change(client):
    setup_game(client)
    play(client, 'strikeout')
    play(client, 'add-player-entry', team='home', role='pitcher', name='Rel Iever', number='50')
    play(client, 'strikeout')
    home = starters(client, '?page=1')[0]
    assert (home['pitcher_name'], home['today_strikeouts'], home['today_ip'], home['today_pitches']) == ('Bo Bullpen', '1', '0.1', '1')


def test_starting_pitchers_before_setup_are_blank(client):
    home, _ = starters(client)
    assert home['pitcher_name'] == home['season_era'] == home['today_ip'] == ''


def test_pitcher_season_lookup_never_takes_another_player_with_the_same_surname(monkeypatch):
    jake = {'fullName': 'Jake Smith', 'season_era': 2.0, 'season_k': 9}
    monkeypatch.setattr(sb, '_pitching_season_cache_loaded', True)
    monkeypatch.setattr(sb, '_pitching_season_cache_full', {'jake smith': jake})
    assert sb.fetch_pitcher_season_stats('J. Smith') is jake
    assert sb.fetch_pitcher_season_stats('Carl Smith') is None


# ── Weather ──────────────────────────────────────────────────────────────────
def en(v):
    return {'value': {'en': v}}


def forecast_hour(hour, temp, condition='Chance of thunderstorms', speed=20, **more):
    return {'timestamp': f'2026-07-04T{hour}:00:00Z', 'temperature': en(temp), 'condition': {'en': condition},
            'lop': en(40), 'iconCode': {'url': 'https://x/19.gif'},
            'wind': {'speed': en(speed), 'direction': en('SW')}, **more}


def test_weather_next_three_hours_roll_forward(monkeypatch):
    import weather
    from datetime import datetime, timezone
    at = lambda h, m=0: datetime(2026, 7, 4, h, m, tzinfo=timezone.utc)
    monkeypatch.setattr(weather, '_clock', lambda t: f'{t.hour}:{t.minute:02d}')
    data = {'lastUpdated': '2026-07-04T18:50:00Z',
            'currentConditions': {'timestamp': {'en': '2026-07-04T19:00:00Z'}, 'temperature': en(27.6), 'humidex': en(35),
                                  'relativeHumidity': en(72), 'wind': {'speed': en('calm')}},
            'hourlyForecastGroup': {'hourlyForecasts': [
                forecast_hour(19, 28), forecast_hour(20, 27, humidex=en(34)), forecast_hour(21, 25), forecast_hour(22, 23, speed='Calm')]},
            'warnings': [{'type': {'en': 'warning'}, 'description': {'en': 'YELLOW WARNING - HEAT'}, 'expiryTime': {'en': '2026-07-05T00:00:00Z'}},
                         {'type': {'en': 'ended'}, 'description': {'en': 'RAINFALL ENDED'}, 'expiryTime': {'en': '2026-07-05T00:00:00Z'}}]}
    f = weather.parse(data, at(19, 20))
    assert (f['now_temp'], f['now_feels_like'], f['now_condition'], f['now_wind'], f['now_humidity']) == ('28°', '35°', '', 'Calm', '72%')
    assert [f[f'hour{i}_time'] for i in (1, 2, 3)] == ['20:00', '21:00', '22:00']
    assert (f['hour1_temp'], f['hour1_feels_like'], f['hour1_rain_chance'], f['hour1_wind']) == ('27°', '34°', '40%', 'SW 20 km/h')
    assert f['hour3_wind'] == 'Calm' and f['alert'] == 'Yellow Warning - Heat'
    later = weather.parse(data, at(21, 30))
    assert (later['hour1_time'], later['hour2_time'], later['hour3_temp'], later['now_temp']) == ('22:00', '', '', '')
    assert list(weather.parse({}, at(1))) == list(f)         # same rows with nothing to show


def test_weather_file_works_with_the_service_down(client):
    root = ET.fromstring(client.get('/api/weather.xml').data)
    values = {r.find('Field').text: r.find('Value').text for r in root}
    assert values['location'] == 'Chatham, ON' and values['hour1_temp'] is None


def test_weather_follows_first_pitch(client, monkeypatch):
    import weather
    from datetime import datetime, timedelta, timezone
    at = weather.first_pitch_time
    assert at('19:05', datetime(2026, 7, 4, 10)).replace(tzinfo=None) == datetime(2026, 7, 4, 19, 5)
    assert at('19:05', datetime(2026, 7, 5, 0, 30)).replace(tzinfo=None) == datetime(2026, 7, 4, 19, 5)   # extra innings
    assert at('13:05', datetime(2026, 7, 5, 0, 30)).replace(tzinfo=None) == datetime(2026, 7, 5, 13, 5)
    assert at('') is at('soon') is at('25:00') is None

    pitch = at('19:05')
    seven = pitch.replace(minute=0)
    stamp = lambda i: (seven + timedelta(hours=i)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    issue = lambda first: {'hourlyForecastGroup': {'hourlyForecasts': [
        {**forecast_hour(0, 20 + i), 'timestamp': stamp(i)} for i in range(first, first + 5)]}}
    monkeypatch.setattr(weather, '_hours', {})
    monkeypatch.setattr(weather, 'refresh', lambda: None)
    weather._remember(issue(-1), seven.astimezone(timezone.utc))
    weather._remember(issue(1), seven.astimezone(timezone.utc))             # 7 PM has passed and is no longer sent
    setup_game(client, first_pitch='19:05')
    info = client.get('/api/gameinfo.json').get_json()
    assert info['first_pitch'] == '7:05 PM'
    assert [(info[f'hour{i}_time'], info[f'hour{i}_temp']) for i in (1, 2, 3)] == [('7 PM', '20°'), ('8 PM', '21°'), ('9 PM', '22°')]
    setup_game(client)                                                      # saved without the field: kept
    assert client.get('/api/game-setup').get_json()['setup']['first_pitch'] == '19:05'
    client.post('/api/reset')
    assert client.get('/api/gameinfo.json').get_json()['first_pitch'] == ''


def test_every_weather_code_has_an_icon():
    import weather
    used = [c for codes in weather.ICONS.values() for c in codes]
    assert len(used) == len(set(used))
    # Every code Environment Canada lists, apart from 29, "Not available"
    assert set(used) == {*range(0, 29), *range(30, 49)}
    for code in used:
        assert os.path.isfile(weather._icon({'iconCode': {'value': code}}))
    assert weather._icon({'iconCode': {'value': 29, 'url': 'https://x/29.gif'}}) == 'https://x/29.gif'


# ── Headshots ────────────────────────────────────────────────────────────────
def picture(path, corner):
    from PIL import Image
    im = Image.new('RGBA', (80, 100), (200, 30, 30, 255))
    im.paste(corner, (0, 0, 80, 40))
    im.save(path)
    return str(path)


def test_headshot_background_is_removed_once(tmp_path, monkeypatch):
    from headshots import Headshots
    from PIL import Image
    shots, cuts = Headshots(str(tmp_path / 'out')), []
    monkeypatch.setattr(shots, '_person', lambda photo: cuts.append(1) or Image.new('L', photo.size, 200))
    source = picture(tmp_path / 'a.png', (255, 255, 255, 255))
    assert shots.ready(source, "Al O'Arm") == source                 # the original until it is done
    wait_for(lambda: shots.ready(source, "Al O'Arm") != source)
    done = shots.ready(source, "Al O'Arm")
    assert os.path.basename(done).startswith('al-o-arm-') and Image.open(done).size == (1000, 1000)
    assert Image.open(done).getpixel((500, 500))[3] == 200
    clear = picture(tmp_path / 'b.png', (0, 0, 0, 0))                # already cut out: left alone
    shots.ready(clear, 'Bo')
    wait_for(lambda: shots.ready(clear, 'Bo') != clear)
    assert Image.open(shots.ready(clear, 'Bo')).getpixel((5, 900)) == (200, 30, 30, 255)
    assert cuts == [1] and shots.status() == {'finished': 2, 'working': 0, 'message': ''}


def test_headshot_falls_back_to_the_original(tmp_path, monkeypatch):
    from headshots import Headshots
    shots = Headshots(str(tmp_path / 'out'))
    url = 'https://x.test/p.jpg'
    assert shots.ready('', 'Nobody') == '' and shots.ready(url, 'Al') == url
    wait_for(lambda: shots.status()['message'])                      # offline
    assert shots.ready(url, 'Al') == url and shots.status()['working'] == 0


def test_lineups_and_pitchers_carry_headshots(client, monkeypatch):
    monkeypatch.setattr(sb.headshots, 'ready', lambda source, name='': source)
    setup_game(client)
    monkeypatch.setitem(sb._batting_cache_full, 'home hitter1', {'headshotUrl': 'https://x.test/h1.jpg'})
    monkeypatch.setitem(sb._pitching_season_cache_full, 'bo bullpen', {'headshotUrl': 'https://x.test/bo.jpg'})
    rows = ET.fromstring(client.get('/api/startinglineups.xml?page=1').data)
    assert [r.find('player_headshot').text for r in (rows[0], rows[1], rows[9])] == ['https://x.test/h1.jpg', None, 'https://x.test/bo.jpg']
    assert ET.fromstring(client.get('/api/startingpitchers.xml?page=1').data)[0].find('headshot').text == 'https://x.test/bo.jpg'


def test_headshots_come_from_the_player_list_before_anyone_has_played(client, monkeypatch):
    """A new season's rosters have no stats and no photos on them. The newest photo wins, then an older one, then none."""
    import people
    monkeypatch.setattr(sb.headshots, 'ready', lambda source, name='': source)
    setup_game(client)
    monkeypatch.setattr(sb, '_batting_cache_full', {}), monkeypatch.setattr(sb, '_pitching_season_cache_full', {})
    photo = lambda first, last, url, team='Barnstormers': (team, {'row': {'first_name': first, 'last_name': last, 'headshot_url': url}})
    monkeypatch.setitem(people._kept, ('player details',), (time.time() + 99, {
        'home hitter1': [photo('Home', 'Hitter1', 'https://x.test/new.jpg')], 'home hitter2': [photo('Home', 'Hitter2', None)],
        'home hitter3': [photo('Home', 'Hitter3', 'https://x.test/other.jpg', 'Guelph Royals'), photo('Home', 'Hitter3', 'https://x.test/ours.jpg')]}))
    shot = lambda n: sb.headshot_path({'name': 'Barnstormers'}, f'Home Hitter{n}')
    assert [shot(n) for n in (1, 2, 3, 4)] == ['https://x.test/new.jpg', '', 'https://x.test/ours.jpg', '']
    monkeypatch.setitem(sb._last_season_cache, sb.LAST_SEASON, {f'home hitter{n}': {'headshotUrl': 'https://x.test/old.jpg'} for n in (1, 2)})
    monkeypatch.setitem(sb._last_season_arms, sb.LAST_SEASON, {})
    assert [shot(n) for n in (1, 2, 4)] == ['https://x.test/new.jpg', 'https://x.test/old.jpg', '']
    marks = {p['name']: p['headshot'] for p in client.get('/api/teams/photos?team=Barnstormers').get_json()['players']}
    assert marks['Home Hitter2'] == 'cbl' and marks['Home Hitter4'] == ''
    monkeypatch.setitem(sb._batting_cache_full, 'home hitter1', {'headshotUrl': 'https://x.test/season.jpg'})
    assert shot(1) == 'https://x.test/season.jpg'


def test_headshots_fill_a_square_around_the_head():
    from headshots import Headshots
    from PIL import Image
    def person(size, head, body):
        im = Image.new('RGBA', size)
        im.paste((255, 0, 0, 255), head)
        im.paste((0, 0, 255, 255), body)
        return Headshots._fill_box(im)
    wide = person((1200, 800), (350, 100, 550, 400), (0, 400, 1200, 800))        # head left of centre
    tall = person((600, 1500), (200, 0, 400, 300), (50, 300, 550, 1500))         # hat touches the top
    for im, colours in ((wide, [(10, 990), (990, 990)]), (tall, [(10, 990), (990, 990)])):
        assert im.size == (1000, 1000)
        assert all(im.getpixel(at) == (0, 0, 255, 255) for at in colours)        # filled to both bottom corners
        assert im.getpixel((500, 5))[3] == 0 and im.getpixel((500, 60)) == (255, 0, 0, 255)
    with pytest.raises(ValueError):
        Headshots._fill_box(Image.new('RGBA', (50, 50)))


# ── Extra stats ──────────────────────────────────────────────────────────────
def test_around_the_league_picks_the_best_source():
    import league
    def game(i, away, home, status='scheduled', time='7:05 PM', day='2026-07-04'):
        return {'gameId': f'g{i}', 'publicGameId': f'p{i}', 'gameDate': day, 'gameTime': time, 'awayTeam': away, 'homeTeam': home, 'status': status}
    def now(i, status, **live):
        return {'publicGameId': f'p{i}', 'status': status, 'live': live}
    schedule = [game(1, 'A', 'B', 'setup'), game(2, 'C', 'D', time='1:05 PM'), game(3, 'E', 'F', 'live'), game(4, 'G', 'H', 'postponed'),
                game(5, 'I', 'J', day='2026-07-03'), game(6, 'K', 'L', 'live', '7:30 PM'), game(7, 'M', 'N', 'completed', '7:35 PM')]
    scores = [{'gameId': 'g1', 'awayScore': 5, 'homeScore': 4, 'awayLineScore': '1 0 0 0 0 0 0 0 3 1'}]
    live = [now(3, 'live', inning=5, halfInning='top', outs=1, awayScore=0, homeScore=2),
            now(6, 'live', inning=2, halfInning='bottom', outs=3, awayScore=1, homeScore=1),
            now(7, 'completed', inning=9, halfInning='top', awayScore=3, homeScore=6, isGameOver=True)]
    got = {g['away']: (g['away_score'], g['home_score'], g['status']) for g in league.merge_games('2026-07-04', schedule, scores, live)}
    assert list(got)[0] == 'C' and 'I' not in got
    assert got == {'C': ('', '', '1:05 PM'), 'A': (5, 4, 'Final/10'), 'E': (0, 2, 'Top 5th'), 'G': ('', '', 'Postponed'),
                   'K': (1, 1, 'End 2nd'), 'M': (3, 6, 'Final')}
    from datetime import datetime
    assert league.game_day(datetime(2026, 7, 5, 1)) == '2026-07-04' and league.game_day(datetime(2026, 7, 5, 9)) == '2026-07-05'


def test_extra_stats_pages(client, monkeypatch):
    import league
    monkeypatch.setattr(league, 'refresh', lambda season: None)
    setup_game(client)
    def game(away, home):
        return {'away': away, 'home': home, 'away_score': 0, 'home_score': 3, 'status': 'Final', 'start': ''}
    ours = game(sb.game_state['away']['name'], sb.game_state['home']['name'])
    monkeypatch.setattr(league, '_games', (league.game_day(), [ours, game('Guelph Royals', 'Barrie Baycats')]))
    team = {'rank': 1, 'teamName': 'Welland Jackfish', 'wins': 31, 'losses': 17, 'pct': .646, 'gamesBack': 0, 'streak': 'W2', 'runDifferential': 195}
    monkeypatch.setattr(league, '_standings', (sb.SUPABASE_SEASON, [team, {**team, 'rank': 2, 'teamName': 'Barrie Baycats', 'gamesBack': 4.5, 'runDifferential': -3}]))
    root = ET.fromstring(client.get('/api/extrastats.xml').data)
    assert [len(p) for p in root] == [6, 9, 5, 1, len(sb.sponsors.all())]
    first = {x.tag: x.text or '' for x in root[0][0]}
    assert (first['away_team'], first['away_score'], first['home_score'], first['status']) == ('Guelph Royals', '0', '3', 'Final')
    assert not any(x.text for x in root[0][1])                        # our own game is left out
    top, second = ({x.tag: x.text or '' for x in r} for r in root[1][:2])
    assert (top['team'], top['record'], top['pct'], top['games_back'], top['run_diff']) == ('Welland Jackfish', '31-17', '.646', '-', '+195')
    assert (second['games_back'], second['run_diff']) == ('4.5', '-3')
    assert len(ET.fromstring(client.get('/api/extrastats.xml?page=2').data)) == 9
    assert client.get('/api/extrastats.xml?page=6').status_code == 400


# ── Schedule sheet ───────────────────────────────────────────────────────────
def test_schedule_links_dates_and_times():
    import schedule_sheet as ss
    from datetime import date
    assert ss.csv_address('https://docs.google.com/spreadsheets/d/AbC-1_2/edit?gid=77#gid=77') == 'https://docs.google.com/spreadsheets/d/AbC-1_2/export?format=csv&gid=77'
    assert ss.csv_address('https://docs.google.com/spreadsheets/d/AbC/edit?usp=sharing') == 'https://docs.google.com/spreadsheets/d/AbC/export?format=csv'
    assert ss.csv_address('https://docs.google.com/spreadsheets/d/e/2PACX-1x/pubhtml') == 'https://docs.google.com/spreadsheets/d/e/2PACX-1x/pub?output=csv'
    for bad in ('http://127.0.0.1/x', 'https://evil.test/spreadsheets/d/x', 'hello'):
        with pytest.raises(ss.SheetError):
            ss.csv_address(bad)
    may = date(2027, 5, 1)
    for text in ('2027-08-12', '8/12/2027', '08/12/27', 'August 12, 2027', 'Thursday, August 12th', 'Aug 12', 'Aug. 12', '12-Aug-2027', '8/12'):
        assert ss.read_date(text, may) == date(2027, 8, 12), text
    assert ss.read_date('May 15', date(2026, 12, 22)) == date(2027, 5, 15)
    assert ss.read_date('Agust 12', may) is None and ss.read_date('', may) is None
    assert [ss.read_time(t) for t in ('7:35 PM', '7:35pm', '7:35', '19:35', '7:35:00 PM', '1 p.m.', '11:05', '12:05 PM', 'TBA')] == \
        [(19, 35)] * 5 + [(13, 0), (11, 5), (12, 5), None]
    assert ss.date_text(date(2027, 8, 1)) == 'Sunday, August 1st' and ss.date_text(date(2027, 8, 12)) == 'Thursday, August 12th'


def test_next_games_pages(client, monkeypatch):
    import league
    import schedule_sheet as ss
    sheet = ('My schedule,,,,\nDATE,First Pitch,Opponent,Home/Away,Theme\n'
             '2027-08-14,7:05 PM,London,Away,\n2027-08-12,7:35 PM,Barrie Baycats,Home,"Fireworks, and more"\n'
             '2027-08-10,7:35 PM,Guelph Royals,Home,Tonight\n,,,,\nAgust 20,7:35 PM,Barrie,Home,\n2027-08-21,TBA,Welland,Home,\n')
    link = 'https://docs.google.com/spreadsheets/d/abc/edit'
    replies = [types.SimpleNamespace(ok=True, status_code=200, headers={'Content-Type': 'text/csv'}, content=sheet.encode())]
    monkeypatch.setattr(ss.requests, 'get', lambda url, **kw: replies[0])
    monkeypatch.setattr(sb, 'load_config', lambda: {'schedule_sheet': link, 'team_name': 'Barnstormers'})
    monkeypatch.setattr(league, 'game_day', lambda now=None: '2027-08-10')
    monkeypatch.setattr(ss, '_next_try', 0)
    status = client.get('/api/schedule?refresh=1').get_json()
    assert (status['games'], status['upcoming'], status['problems']) == (4, 3, ['Row 7: can\'t read the date "Agust 20"'])
    rows = [{x.tag: x.text or '' for x in r} for r in ET.fromstring(client.get('/api/extrastats.xml?page=3').data)]
    assert [(r['home_away'], r['game_date'], r['first_pitch']) for r in rows] == [
        ('vs', 'THU. August 12th', '7:35pm'), ('@', 'SAT. August 14th', '7:05pm'), ('vs', 'SAT. August 21st', 'TBA'), ('', '', ''), ('', '', '')]
    home, = [{x.tag: x.text or '' for x in r} for r in ET.fromstring(client.get('/api/extrastats.xml?page=4').data)]
    assert [r['game_colour'] for r in rows] == [sb.HOME_COLOUR, sb.AWAY_COLOUR, sb.HOME_COLOUR, '', '']
    assert home['game_colour'] == sb.HOME_COLOUR
    assert home['headline'].endswith(' vs. Barrie Baycats') and home['theme'] == 'Fireworks, and more'
    assert home['date_time'] == 'Thursday, August 12th - 7:35pm first pitch'
    # Sharing turned off later: say so, and keep the games already read
    replies[0] = types.SimpleNamespace(ok=True, status_code=200, headers={'Content-Type': 'text/html; charset=utf-8'}, content=b'<html>')
    status = client.get('/api/schedule?refresh=1').get_json()
    assert 'Anyone with the link' in status['message'] and status['games'] == 4


# ── Slab graphics ────────────────────────────────────────────────────────────
@pytest.fixture
def slabs(client, tmp_path, monkeypatch):
    import graphics
    import league
    import people
    import rundown
    monkeypatch.setattr(sb, 'slabs', graphics.Presets(str(tmp_path / 'graphics.json')))
    monkeypatch.setattr(sb, 'running_order', rundown.Rundown(str(tmp_path / 'rundown.json')))
    sb._rundown_note.update(text='', at=0)
    monkeypatch.setattr(sb, '_in_background', lambda what, load: None)
    monkeypatch.setattr(sb, 'career_ready', lambda kind: False)
    monkeypatch.setattr(league, 'refresh', lambda season: None)
    monkeypatch.setattr(league, '_fetch_teams', lambda season: None)
    monkeypatch.setattr(league, 'refresh_schedule', lambda: None)
    monkeypatch.setattr(league, '_schedule', [])
    monkeypatch.setattr(people, '_cached', lambda what, load, empty: CBL.get(what[0], empty))
    CBL.clear()
    setup_game(client)
    return client


CBL = {}                # what the CBL has answered so far, by name


def slab(**over):
    return {'type': 'player', 'team': 'Barnstormers', 'name': 'Home Hitter1', 'role': 'bat',
            'lines': [{'kind': 'stats', 'source': 'today', 'stats': ['H-AB', 'HR']}], **over}


def on_slab(c):
    return c.get('/api/slab.json').get_json()


def test_slab_preset_recalls_fresh_numbers(slabs):
    import graphics
    blank = on_slab(slabs)
    assert not any(blank.values())
    saved = slabs.post('/api/graphics/presets', json={'name': 'Leadoff', 'slab': slab()}).get_json()['preset']
    assert not on_slab(slabs)['name']                                     # saving doesn't touch vMix
    slabs.post('/api/graphics/live', json={'preset': saved['id']})
    f = on_slab(slabs)
    assert (f['first_name'], f['last_name'], f['position'], f['number'], f['header']) == ('Home', 'Hitter1', '1B', '1', 'Today')
    assert f['line_1'] == '0-0, 0 HR'
    assert list(f) == list(blank)
    sb.game_state['home']['lineup'][0].update(at_bats=3, hits=2, game_stats={**sb.empty_game_stats(), 'HR': 1})
    assert on_slab(slabs)['line_1'] == '2-3, 1 HR' and on_slab(slabs)['line_1_value_2'] == '1'
    again = graphics.Presets(sb.slabs.path).all()                         # survives a restart
    assert [p['name'] for p in again['presets']] == [p['name'] for p in graphics.READY_MADE] + ['Leadoff'] and again['live']['preset'] == saved['id']
    slabs.post('/api/graphics/live', json={})
    assert not any(on_slab(slabs).values())
    assert slabs.delete(f"/api/graphics/presets/{saved['id']}").get_json()['success']


def test_slab_mixed_sources_and_follow(slabs):
    p = sb.game_state['home']['lineup'][0]
    p.update(season_ab=100, season_h=30, season_hr=5, season_gp=20, season_avg='.300', career_games=80, career_ab=300, career_h=75, career_hr=12)
    lines = [{'kind': 'stats', 'source': 'season', 'stats': ['AVG', 'HR']}, {'kind': 'stats', 'source': 'career', 'stats': ['HR']}, {'kind': 'text', 'text': ' From  Chatham '}]
    slabs.post('/api/graphics/live', json={'slab': slab(lines=lines)})
    f = on_slab(slabs)
    assert (f['header'], f['line_1'], f['line_2'], f['line_3']) == ('Batting', f'{sb.season_year(sb.SUPABASE_SEASON)}: .300 AVG, 5 HR', 'Career: 12 HR', 'From Chatham')
    slabs.post('/api/graphics/live', json={'slab': slab(name='@batter')})
    assert on_slab(slabs)['name'] == 'Away Player1'
    play(slabs, 'hit', type='single'); play(slabs, 'next-batter')
    assert on_slab(slabs)['name'] == 'Away Player2'
    slabs.post('/api/graphics/live', json={'slab': slab(name='@pitcher', lines=[{'kind': 'stats', 'source': 'today', 'stats': ['IP', 'H']}])})
    assert (on_slab(slabs)['name'], on_slab(slabs)['line_1'], on_slab(slabs)['position']) == ('Bo Bullpen', '0.0 IP, 1 H', 'P')


def test_slab_for_a_team_and_for_someone_not_playing(slabs, monkeypatch):
    import league
    season = sb.SUPABASE_SEASON
    monkeypatch.setattr(league, '_teams', {season: {'WELLANDJACKFISH': {'wins': 31, 'losses': 17, 'rank': 3, 'pct': .646, 'runDifferential': 195,
                                                                         'batting': {'battingAvg': .313, 'homeRuns': 52}, 'pitching': {'era': 4.5}}}})
    picks = {'lines': [{'kind': 'stats', 'source': 'season', 'stats': ['Record', 'Place', 'Run diff']}, {'kind': 'stats', 'source': 'season', 'stats': ['AVG', 'ERA', 'GB']}]}
    f = slabs.post('/api/graphics/preview', json={'slab': {'type': 'team', 'team': 'Welland Jackfish', **picks}}).get_json()['fields']
    assert (f['first_name'], f['last_name'], f['line_1'], f['line_2']) == ('Welland', 'Jackfish', '31-17 W-L, 3rd PLACE, +195 RUN DIFF', '.313 AVG, 4.50 ERA, - GB')
    f = slabs.post('/api/graphics/preview', json={'slab': {'type': 'team', 'team': '@home', 'lines': [{'kind': 'stats', 'source': 'today', 'stats': ['R']}]}}).get_json()['fields']
    assert (f['team'], f['line_1']) == ('Barnstormers', '0 R')
    # No numbers is a dash, never .000
    f = slabs.post('/api/graphics/preview', json={'slab': slab(team='Guelph Royals', name='Not Playing', number='9', position='c',
        lines=[{'kind': 'stats', 'source': s, 'stats': ['HR']} for s in ('season', 'today', 'career')])}).get_json()['fields']
    assert [f[f'line_{i}_value_1'] for i in (1, 2, 3)] == ['-', '-', '-'] and (f['number'], f['position']) == ('9', 'C')


def test_slab_mistakes_are_explained(slabs):
    def error(path, **body):
        r = slabs.post('/api/graphics/' + path, json=body)
        assert r.status_code == 400
        return r.get_json()['error']
    assert error('live', slab=slab(name='')) == 'Choose a player'
    assert error('live', slab=slab(lines=[{'kind': 'stats', 'source': 'today', 'stats': ['HR', 'R', 'BB', 'SB']}])) == 'Pick up to 3 stats for each line'
    assert error('live', slab=slab(role='pitch', lines=[{'kind': 'stats', 'source': 'season', 'stats': ['AVG']}])).startswith('Pick up to')
    assert error('live', preset='gone') == 'That preset was deleted'
    assert error('presets', name=' ', slab=slab()) == 'Give the preset a name'
    slabs.post('/api/graphics/presets', json={'name': 'One', 'slab': slab()})
    assert 'already a preset' in error('presets', name='ONE', slab=slab())
    assert slabs.get('/api/graphics/picture?path=/etc/hosts').status_code == 404
    assert slabs.get('/api/graphics/picture?path=' + sb.CONFIG_PATH).status_code == 404
    assert b'/api/graphics' in slabs.get('/graphics').data


# ── Sponsors ─────────────────────────────────────────────────────────────────
def test_sponsor_slots_and_logos(client, tmp_path, monkeypatch):
    from PIL import Image
    from sponsors import Sponsors
    monkeypatch.setattr(sb, 'sponsors', Sponsors(str(tmp_path / 'sponsors')))
    def rows():
        return [(r.find('sponsor_slot').text, r.find('sponsor_logo').text) for r in ET.fromstring(client.get('/api/extrastats.xml?page=5').data)]
    def upload(slot, data):
        return client.post(f'/api/sponsors/{slot}/logo', data={'file': (io.BytesIO(data), 'x.png')}).get_json()
    def image(kind):
        out = io.BytesIO()
        Image.new('RGBA' if kind != 'JPEG' else 'RGB', (20, 10)).save(out, kind)
        return out.getvalue()
    rawlings = rows()[-1]                                                                 # the league's own sponsor comes with its logo
    assert rows()[:-1] == [('Player lower third', None), ('Commentary', None), ('Inning sponsor', None), ('Pre-show', None), ('Foul balls', None)]
    assert rawlings[0] == 'Defensive alignment' and rawlings[1].endswith('rawlings.png') and os.path.isfile(rawlings[1])
    slots = client.post('/api/sponsors', json={'name': 'Starting lineups'}).get_json()['slots']
    assert [s['name'] for s in slots] == ['Player lower third', 'Commentary', 'Inning sponsor', 'Pre-show', 'Foul balls', 'Defensive alignment', 'Starting lineups']
    assert upload(slots[1]['id'], image('PNG'))['success']
    first = rows()[1][1]
    assert os.path.isabs(first) and os.path.isfile(first)
    assert client.get('/api/graphics/picture', query_string={'path': first}).status_code == 200
    upload(slots[1]['id'], image('JPEG'))
    second = rows()[1][1]
    assert second.endswith('.jpg') and second != first and not os.path.exists(first)      # a new name, so vMix reloads it
    assert upload(slots[3]['id'], image('WEBP'))['success'] and rows()[3][1].endswith('.png')
    assert 'PNG or JPG' in upload(slots[0]['id'], b'<svg/>')['error']
    client.post('/api/sponsors', json={'id': slots[1]['id'], 'name': 'Commentary team'})
    assert client.post('/api/sponsors', json={'name': 'commentary TEAM'}).status_code == 400
    assert Sponsors(str(tmp_path / 'sponsors')).all() == sb.sponsors.all()                # survives a restart
    client.delete(f"/api/sponsors/{slots[1]['id']}/logo")
    assert rows()[1] == ('Commentary team', None) and not os.path.exists(second)
    client.delete(f"/api/sponsors/{slots[0]['id']}")
    assert [r[0] for r in rows()] == ['Commentary team', 'Inning sponsor', 'Pre-show', 'Foul balls', 'Defensive alignment', 'Starting lineups']


def test_inning_sponsor_follows_the_inning(client, tmp_path, monkeypatch):
    from PIL import Image
    from sponsors import Sponsors
    folder = tmp_path / 'sponsors'
    folder.mkdir()
    # Slots saved before there was an inning sponsor: it goes on the end
    (folder / 'sponsors.json').write_text(json.dumps([{'id': 'a', 'name': 'Commentary', 'file': ''}]))
    monkeypatch.setattr(sb, 'sponsors', Sponsors(str(folder)))
    png = io.BytesIO()
    Image.new('RGBA', (4, 4)).save(png, 'PNG')
    def upload(inning):
        return client.post(f'/api/sponsors/inning/logo?inning={inning}', data={'file': (io.BytesIO(png.getvalue()), 'x.png')})
    def logo():
        row = ET.fromstring(client.get('/api/extrastats.xml?page=5').data)[1]
        assert row[0].text == 'Inning sponsor'
        return os.path.basename(row[1].text or '').rpartition('-')[0]
    for inning in ('1', '2', 'extra'):
        assert upload(inning).status_code == 200
    assert upload('12').status_code == upload('').status_code == 400
    setup_game(client)
    assert logo() == 'inning-sponsor-1'
    play(client, 'change-inning')
    assert sb.game_state['inning'] == 1 and logo() == 'inning-sponsor-1'        # bottom half: same sponsor
    play(client, 'change-inning')
    assert sb.game_state['inning'] == 2 and logo() == 'inning-sponsor-2'
    play(client, 'undo')
    assert logo() == 'inning-sponsor-1'
    for inning, expected in ((3, ''), (10, 'inning-sponsor-extra'), (14, 'inning-sponsor-extra')):
        sb.game_state['inning'] = inning
        assert logo() == expected
    assert Sponsors(str(folder)).all(2) == sb.sponsors.all(2)
    client.delete('/api/sponsors/inning/logo?inning=2')
    assert sb.sponsors.all(2)[1]['logo'] == '' and sb.sponsors.all(1)[1]['logo']
    assert client.delete('/api/sponsors/inning').status_code == 400


# ── The slab on air ──────────────────────────────────────────────────────────
def on_air(c, screen=1):
    return c.get(f'/api/onair?screen={screen}').get_json()


def test_one_button_shows_each_pitcher(slabs):
    press = lambda: slabs.get('/api/slab/toggle?preset=pitcher').get_json()
    assert not on_air(slabs)['on']
    assert press() == {'success': True, 'on': True}
    g = on_air(slabs)['graphic']
    assert (g['last_name'], g['heading'], g['position']) == (sb.game_state['home']['pitchers'][0]['name'].split()[-1], 'Starting Pitcher', 'P')
    assert [r['label'] for r in g['rows']] == ['ERA', 'W-L', 'K']
    assert press()['on'] is False and not on_air(slabs)['on']
    play(slabs, 'change-inning')
    press()
    assert on_air(slabs)['graphic']['team'] == sb.game_state['away']['name'] and on_air(slabs)['graphic']['heading'] == 'Starting Pitcher'
    team = sb.fielding_team()
    team['pitchers'].append({**sb.copy.deepcopy(team['pitchers'][0]), 'name': 'Rae Lief', 'number': '55'})
    team['current_pitcher_index'] = len(team['pitchers']) - 1
    g = on_air(slabs)['graphic']
    assert (g['last_name'], g['heading'], g['number']) == ('Lief', 'Now Pitching', '55')


def test_slab_never_comes_on_by_itself(slabs):
    import graphics
    slabs.get('/api/slab/show?preset=Pitcher%20on%20the%20mound')
    assert on_air(slabs)['on']
    assert graphics.Presets(sb.slabs.path).on_air == set()              # not after a restart
    pitchers, sb.game_state['home']['pitchers'] = sb.game_state['home']['pitchers'], []
    assert {k: v for k, v in on_air(slabs).items() if k not in ('now', 'brand', 'wipes', 'roll')} == {'on': False, 'cut': 0, 'preset': 'pitcher', 'graphic': None, 'why': 'There is nobody to show yet', 'choice': None}
    assert slabs.get('/api/slab/show').get_json()['error'] == 'There is nobody to show yet'
    sb.game_state['home']['pitchers'] = pitchers
    assert on_air(slabs)['graphic'] and not on_air(slabs)['on']
    slabs.get('/api/slab/show')
    slabs.post('/api/graphics/live', json={})
    assert not on_air(slabs)['on']
    assert slabs.get('/api/slab/toggle').status_code == 400             # nothing loaded
    assert 'no preset called' in slabs.get('/api/slab/toggle?preset=nope').get_json()['error']
    assert slabs.get('/api/slab/explode').status_code == 404


def test_slab_rows_and_tab(slabs):
    def graphic(**over):
        return slabs.post('/api/graphics/preview', json={'slab': slab(**over)}).get_json()['graphic']
    sb.game_state['home']['lineup'][0].update(season_ab=100, season_h=30, season_hr=5, season_gp=20, season_avg='.300',
                                              career_games=80, career_ab=300, career_h=75, career_hr=12)
    year = sb.season_year(sb.SUPABASE_SEASON)
    one = lambda source, *stats: {'kind': 'stats', 'source': source, 'stats': list(stats)}
    g = graphic(lines=[one('season', 'AVG', 'HR')])
    assert g['tab'] == f'{year} Season (20 Games)' and g['rows'] == [{'label': 'AVG', 'value': '.300'}, {'label': 'HR', 'value': '5'}]
    g = graphic(lines=[one('season', 'AVG'), one('career', 'HR'), {'kind': 'text', 'text': 'From Chatham'}], header='vs. London')
    assert (g['tab'], g['heading']) == ('', 'vs. London')
    assert g['rows'] == [{'label': f'{year} AVG', 'value': '.300'}, {'label': 'CAREER HR', 'value': '12'}, {'text': 'From Chatham'}]
    assert graphic()['tab'] == 'Today' and graphic()['rows'][0]['label'] == 'H-AB'


def test_ready_made_preset_can_be_deleted_for_good(slabs):
    import graphics
    slabs.delete('/api/graphics/presets/pitcher')
    left = [p['id'] for p in graphics.Presets(sb.slabs.path).all()['presets']]
    assert 'pitcher' not in left and 'matchup' in left


def test_older_presets_file_gains_the_new_graphics(tmp_path):
    import graphics
    path = tmp_path / 'graphics.json'
    path.write_text(json.dumps({'presets': [{'id': 'a', 'name': 'Mine', 'slab': slab()}], 'live': None, 'sponsor': 'commentary', 'ready_made': True}))
    presets = graphics.Presets(str(path)).all()['presets']
    # The pitcher was deleted from this one, so it stays gone
    assert [p['name'] for p in presets] == ['Mine'] + [p['name'] for p in graphics.READY_MADE if p['id'] != 'pitcher']
    assert (presets[0]['slab']['design'], presets[0]['slab']['sponsor']) == ('slab', 'commentary')


def test_slab_sponsor_and_logo_trimming(slabs, tmp_path, monkeypatch):
    from PIL import Image
    from sponsors import Sponsors
    monkeypatch.setattr(sb, 'sponsors', Sponsors(str(tmp_path / 'sponsors')))
    def upload(slot, image):
        out = io.BytesIO()
        image.save(out, 'PNG')
        return slabs.post(f'/api/sponsors/{slot}/logo', data={'file': (io.BytesIO(out.getvalue()), 'x.png')}).get_json()
    slabs.get('/api/slab/show?preset=pitcher')
    assert on_air(slabs)['graphic']['sponsor'] == ''
    bordered = Image.new('RGBA', (1000, 800))
    bordered.paste('red', (100, 300, 900, 500))
    r = upload('player-lower-third', bordered)
    assert r['warning'] == '' and Image.open(r['slots'][0]['logo']).size == (800, 200)
    address = on_air(slabs)['graphic']['sponsor']
    assert slabs.get(address).status_code == 200
    assert '60 x 20' in upload('commentary', Image.new('RGBA', (60, 20), 'blue'))['warning']
    assert upload('commentary', Image.new('RGBA', (900, 300)))['success']             # fully see-through: left alone
    slabs.post('/api/graphics/live', json={'slab': slab(sponsor='')})
    assert on_air(slabs)['graphic']['sponsor'] == ''


def test_on_air_page_is_served(slabs):
    page = slabs.get('/onair').data
    assert b'/api/onair' in page and b'background:transparent' in page


def test_reliever_has_season_stats_on_the_slab(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'fetch_pitcher_season_stats', lambda name: {
        'fullName': name, 'season_w': 2, 'season_l': 1, 'season_era': 1.5, 'season_k': 30, 'season_games': 12})
    slabs.get('/api/slab/show?preset=pitcher')
    play(slabs, 'add-player-entry', team='home', role='pitcher', name='Rae Lief', number='55')
    wait_for(lambda: on_air(slabs)['graphic']['rows'][0]['value'] == '1.50')
    g = on_air(slabs)['graphic']
    assert (g['last_name'], g['tab'].split(' ', 1)[1], [r['value'] for r in g['rows']]) == ('Lief', 'Season (12 Games)', ['1.50', '2-1', '30'])


def test_slab_only_uses_cut_out_photos(slabs, monkeypatch):
    done = os.path.join(sb.headshots.root, 'x-1000.png')
    slabs.post('/api/graphics/live', json={'preset': 'pitcher'})
    monkeypatch.setattr(sb, 'headshot_path', lambda team, name: 'https://example.com/raw.jpg')
    assert on_air(slabs)['graphic']['headshot'] == sb.NO_PHOTO             # an outline of a person until then
    reply = slabs.get(sb.NO_PHOTO)
    assert reply.status_code == 200 and b'<svg' in reply.data
    assert sb.player_wipe('Barnstormers', {'headshot': sb.NO_PHOTO})['photos'] == []        # a wipe waits for a real one
    monkeypatch.setattr(sb, 'headshot_path', lambda team, name: done)
    assert on_air(slabs)['graphic']['headshot'].startswith('/api/graphics/picture?path=')


def preview(c, design, **over):
    return c.post('/api/graphics/preview', json={'slab': {'design': design, **over}}).get_json()


def test_player_details_from_every_way_the_cbl_writes_them():
    import people
    assert [people.height(h) for h in ('6\'2"', '6-2', '6.02', "6'0", '6.00', '5.11', None, 'tall')] == ['6\'2"'] * 3 + ['6\'0"'] * 2 + ['5\'11"', '', '']
    assert people.weight('196 lbs.') == people.weight(196) == '196 lbs' and people.weight(None) == ''
    town = lambda place, region=None, country=None: people.hometown({'birthplace': place, 'home_state_province': region, 'home_country': country})
    assert town('Trail, BC', None, 'Canada') == 'Trail, British Columbia'
    assert town('Barrie', 'ON', 'CA') == 'Barrie, Ontario' and town('Chatham', None, 'CA') == 'Chatham'
    assert town('Nagua', None, 'DO') == 'Nagua, Dominican Republic' and town(None, 'ON') == ''


def test_two_players_with_one_name_are_told_apart(slabs):
    import people
    CBL['player details'] = {'sam lee': [('London Majors', {'height': '6\'0"'}), ('Barrie Baycats', {'height': '5\'9"'})]}
    assert people.details('Sam Lee', 'Barrie Baycats') == {'height': '5\'9"'} and people.details('Sam Lee') == {}


def test_batter_lower_thirds(slabs):
    sb.game_state['away']['lineup'][0].update(season_ab=100, season_h=30, season_hr=5, season_rbi=20, season_gp=20, season_avg='.300')
    slabs.get('/api/slab/show?preset=batter')
    g = on_air(slabs)['graphic']
    assert (g['design'], g['last_name'], [r['label'] for r in g['rows']]) == ('stats', 'Player1', ['AVG', 'HR', 'RBI', 'OPS'])
    assert not slabs.get('/api/slab/show?preset=batter-info').get_json()['success']      # the CBL has nothing on them
    CBL['player details'] = {'away player1': [('London Majors', {'height': '6\'0"', 'weight': '', 'hometown': 'Lasalle, Ontario'})]}
    slabs.get('/api/slab/show?preset=batter-info')
    g = on_air(slabs)['graphic']
    assert (g['line1'], g['line2']) == ('6\'0"', 'Hometown: Lasalle, Ontario')
    assert not preview(slabs, 'stats', type='team', team='@home')['success']


def test_matchup_and_starting_pitchers(slabs):
    CBL['teams'] = [{'teamName': 'Barnstormers', 'stadiumName': 'Fergie Jenkins Field', 'city': 'Chatham-Kent'}]
    sb.game_state['game_date'] = '2027-05-15'
    g = preview(slabs, 'matchup')['graphic']
    assert (g['venue'], g['city'], g['date'], g['away_last']) == ('Fergie Jenkins Field', 'Chatham, ON', 'Saturday, May 15th, 2027', 'Majors')
    assert preview(slabs, 'matchup', text={'venue': 'Rotary Park'})['graphic']['venue'] == 'Rotary Park'
    g = preview(slabs, 'pitchers')['graphic']
    assert (g['away_last'], g['home_last']) == ('Arm', 'Bullpen') and [r['label'] for r in g['rows']] == ['ERA', 'IP', 'K', 'BB', 'WHIP', 'GS']
    play(slabs, 'change-inning')
    assert preview(slabs, 'pitchers')['graphic']['away_last'] == 'Arm'
    slabs.post('/api/reset')
    setup_game(slabs)                   # once a game starts, its starter is remembered
    sb.game_state['home']['pitchers'] = []
    assert 'no starting pitcher' in preview(slabs, 'pitchers')['why']


def test_series_lines(slabs):
    lines = lambda **text: [preview(slabs, 'series', text=text)['graphic'][f'line{i}'] for i in (1, 2, 3, 4)]
    assert lines() == ['', '', '', '']                                          # says nothing until the CBL has answered
    CBL['playoffs'], CBL['head to head'] = [], []
    assert lines() == ['First meeting of the season', 'Majors lead the all-time series 14-4', '', '']
    game = lambda day, away, home: {'game_date': day, 'away_team_name': 'London Majors', 'home_team_name': 'Barnstormers', 'away_score': away, 'home_score': home}
    CBL['head to head'] = [game('2026-06-01', 3, 2), game('2026-07-04', 1, 9), game('2026-08-01', None, None)]
    assert lines()[:2] == ['Season series tied 1-1', 'Majors lead the all-time series 15-5']
    assert lines()[2] == 'Last meeting: Barnstormers 9-1, July 4'
    CBL['head to head'].append(game('2026-07-09', 6, 2))
    assert lines(line2='My own')[:2] == ['Majors lead the season series 2-1', 'My own']
    CBL['playoffs'] = [{'gameDate': '2026-07-09', 'awayTeam': 'London Majors', 'homeTeam': 'Barnstormers', 'eventType': 'playoff_game'}]
    assert lines()[:3] == ['Season series tied 1-1', 'Majors lead the all-time series 15-5', 'Last meeting: Majors 6-2, July 9']      # a playoff game doesn't count


def test_event_uses_the_next_home_game(slabs, monkeypatch, tmp_path):
    from datetime import date
    from PIL import Image
    game = {'day': date(2027, 8, 29), 'time': (19, 5), 'opponent': 'Barrie Baycats', 'home': True, 'theme': ''}
    monkeypatch.setattr(sb, 'next_games', lambda: [{**game, 'home': False}])
    monkeypatch.setattr(sb, 'GRAPHIC_IMAGES', str(tmp_path / 'images'))
    assert 'Type a headline' in preview(slabs, 'event')['why']
    monkeypatch.setattr(sb, 'next_games', lambda: [{**game, 'home': False}, game])
    g = preview(slabs, 'event')['graphic']
    assert (g['headline'], g['date']) == ('Next home game vs. Baycats', 'Sun, Aug 29 | 7:05 PM - Fergie Jenkins Field')
    game['theme'] = 'Fan Appreciation Night'
    assert preview(slabs, 'event')['graphic']['headline'] == 'Fan Appreciation Night'
    assert preview(slabs, 'event', text={'headline': 'Camp'})['graphic']['date'] == ''   # not the date of some other event
    out = io.BytesIO()
    Image.new('RGBA', (3000, 2000), 'red').save(out, 'PNG')
    name = slabs.post('/api/graphics/image', data={'file': (io.BytesIO(out.getvalue()), 'x.png')}).get_json()['image']
    g = preview(slabs, 'event', image=name)['graphic']
    assert slabs.get(g['image']).status_code == 200
    assert preview(slabs, 'event', image='../../config.json')['graphic']['image'] == ''
    assert slabs.post('/api/graphics/image', data={'file': (io.BytesIO(b'no'), 'x.png')}).status_code == 400


def test_week_and_crew(slabs):
    who = [{'team': 'London Majors', 'name': 'Al Arm'}, {'team': 'Barnstormers', 'name': 'Home Hitter1'}]
    g = preview(slabs, 'week', people=who)['graphic']
    assert (g['away_last'], g['home_last'], g['title1']) == ('Arm', 'Hitter1', 'Player & Pitcher')
    assert preview(slabs, 'week', people=who[:1])['error'] == 'Choose both players'
    g = preview(slabs, 'crew', text={'sub2': '@bob'})['graphic']
    assert (g['name1'], g['sub1'], g['name2'], g['sub2']) == ('Ann', 'Play-by-Play', 'Bob', '@bob')
    setup_game(slabs, broadcasters=[])
    assert 'Game setup' in preview(slabs, 'crew')['why']


def test_on_air_page_ids_are_unique():
    """A graphic that shares an id with a colour gradient never shows."""
    import re
    import graphics
    ids = re.findall(r'\bid="([^"]+)"', open(os.path.join(os.path.dirname(sb.__file__), 'onair.html'), encoding='utf-8').read())
    assert len(ids) == len(set(ids))
    assert {'air-' + d for d in graphics.DESIGNS if d not in ('text_slab', 'weather', 'umpires', 'leaders', 'average', 'teamleaders')} | {'air-list'}      # these share a drawing <= set(ids)


def test_matchup_logo_loses_its_clear_border(slabs, monkeypatch, tmp_path):
    from PIL import Image
    logo = Image.new('RGBA', (1000, 1000))
    logo.paste('red', (200, 300, 800, 700))
    logo.save(tmp_path / 'logo.png')
    monkeypatch.setattr(sb, 'GRAPHIC_IMAGES', str(tmp_path / 'images'))
    monkeypatch.setattr(sb, 'vmix_logo', lambda team: str(tmp_path / 'logo.png') if team == 'Barnstormers' else '')
    address = lambda: preview(slabs, 'matchup')['graphic']['home_logo']
    address()
    assert wait_for(lambda: 'images' in address())
    assert Image.open(io.BytesIO(slabs.get(address()).data)).size == (600, 400)
    assert preview(slabs, 'series')['graphic']['away_logo'] == ''


def test_two_screens(slabs):
    import graphics
    press = lambda action, **query: slabs.get(f'/api/slab/{action}', query_string=query).get_json()
    crew = {'design': 'crew', 'screen': 2}
    slabs.post('/api/graphics/presets', json={'name': 'Crew 2', 'slab': crew})
    press('toggle', preset='pitcher')
    press('toggle', preset='Crew 2')
    up = lambda: [on_air(slabs, n)['graphic']['design'] if on_air(slabs, n)['on'] else '' for n in (1, 2)]
    assert up() == ['slab', 'crew']
    assert on_slab(slabs)['name'] == 'Bo Bullpen'                       # the vMix title data follows screen 1
    press('toggle', preset='Crew 2')
    assert up() == ['slab', '']                                         # the other one is left alone
    press('toggle', screen=2)
    press('hide', screen=1)
    assert up() == ['', 'crew']
    press('show', preset='matchup')
    press('hide')
    assert up() == ['', '']
    again = graphics.Presets(sb.slabs.path)                             # both still loaded after a restart, neither on
    assert (again.live(1)['preset'], again.live(2)['slab']['design'], again.on_air) == ('matchup', 'crew', set())
    slabs.post('/api/graphics/live', json={'screen': 2})
    assert sb.slabs.live(2) is None and sb.slabs.live(1)
    assert not press('show', screen=2)['success']


def test_preset_moved_to_the_other_screen_is_not_up_twice(slabs):
    slabs.get('/api/slab/show?preset=matchup')
    slabs.post('/api/graphics/presets', json={'id': 'matchup', 'name': 'Matchup', 'slab': {'design': 'matchup', 'screen': 2}})
    slabs.get('/api/slab/show?preset=matchup')
    assert not on_air(slabs)['on'] and on_air(slabs, 2)['on']
    assert slabs.get('/api/slab/toggle?preset=matchup').get_json()['on'] is False
    assert not on_air(slabs, 2)['on']
    assert all(slabs.get(page).status_code == 200 for page in ('/onair', '/onair1', '/onair2'))


def test_due_up_graphic(slabs):
    look = lambda: slabs.post('/api/graphics/preview', json={'slab': {'design': 'due'}}).get_json()
    names = lambda g: [g[f'p{i}_last'] for i in (1, 2, 3)]
    home, away = sb.game_state['home'], sb.game_state['away']
    away['lineup'][8].update(plate_appearances=2, at_bats=2, hits=1, rbi=2, game_stats={**sb.empty_game_stats(), 'HR': 1})
    away['lineup'][0].update(season_ab=100, season_h=30, season_hr=5, season_rbi=20)
    away['current_batter_index'], home['current_batter_index'] = 8, 3
    g = look()['graphic']
    assert names(g) == ['Player9', 'Player1', 'Player2'] and g['tab'] == 'Top of the 1st'
    assert (g['p1_line'], g['p2_line'], g['p3_line']) == ('Today: 1-2, HR, 2 RBI', '.300, 5 HR, 20 RBI', 'First time up')
    sb.game_state['batter_done'] = True                                   # finished, but the next one isn't up yet
    assert names(look()['graphic'])[0] == 'Player1'
    sb.game_state['outs'] = 3
    g = look()['graphic']
    assert names(g) == ['Hitter4', 'Hitter5', 'Hitter6'] and g['tab'] == 'Bottom of the 1st'
    sb.game_state['top_inning'] = False
    g = look()['graphic']
    assert names(g)[0] == 'Player9' and g['tab'] == 'Top of the 2nd'
    away['lineup'][0]['name'] = ''
    assert look()['graphic']['p2_last'] == 'Player2'
    sb.game_state['game_final'] = True
    assert look()['why'] == 'The game is over'


def test_break_graphic(slabs):
    """Both teams' line, from a third out until the next half gets under way."""
    look = lambda: slabs.post('/api/graphics/preview', json={'slab': {'design': 'due'}}).get_json()['graphic']
    line = lambda g, side: ' '.join(g[f'{side}_{k}'] for k in ('R', 'H', 'E', 'LOB'))
    assert 'bug' not in look()
    away, home = sb.game_state['away'], sb.game_state['home']
    away['score'].update(R=2, H=3)
    home['score'].update(E=1)
    sb.game_state['bases'].update(first='Player1', third='Player2')
    sb.game_state.update(outs=3, batter_done=True)
    before = look()
    assert (line(before, 'away'), line(before, 'home')) == ('2 3 0 2', '0 0 1 0')
    assert before['bug_title'] == 'Middle of the 1st' and before['p1_last'].startswith('Hitter')
    sb.change_inning()
    assert look() == before                                 # the sides change without a jump on air
    sb.game_state['bases']['second'] = 'Hitter9'            # an extra innings runner is not a play
    assert look() == before
    sb.game_state['balls'] = 1
    assert 'bug' not in look()
    sb.game_state.update(balls=0, outs=3, batter_done=True)
    home['score']['H'] = 1
    g = look()
    assert (line(g, 'away'), line(g, 'home')) == ('2 3 0 2', '0 1 1 1') and g['bug_title'] == 'End of the 1st'
    sb.change_inning()
    sb.game_state['bases']['first'] = 'Player4'
    sb.game_state['outs'] = 3
    assert line(look(), 'away') == '2 3 0 3'                # left on base adds up over the game
    sb.change_inning()
    slabs.post('/api/manual-inning', json={'inning': 7, 'top': True})
    assert 'bug' not in look()
    slabs.post('/api/reset')
    assert (away['lob'], home['lob'], sb.game_state['last_half']) == (0, 0, None)


def test_pitching_change(slabs):
    preview = lambda: slabs.post('/api/graphics/preview', json={'slab': {'design': 'change'}}).get_json()
    assert preview()['why'] == 'No pitching change yet for Barnstormers'
    old = sb.game_state['home']['pitchers'][0]
    old.update(outs_recorded=16, hits_allowed=4, runs_allowed=2, walks=1, strikeouts=6)
    slabs.post('/api/add-player-entry', json={'team': 'home', 'role': 'pitcher', 'name': 'Cy Closer', 'number': '45'})
    new = sb.game_state['home']['pitchers'][1]
    new.update(season_era=1.8, season_whip=.95, season_k=30, season_ip='20.0', season_games=18, season_saves=9)
    sb.game_state['home']['score']['R'], sb.game_state['away']['score']['R'], sb.game_state['outs'] = 5, 4, 1
    sb.game_state['bases'].update(first='A', third='B')
    g = preview()['graphic']
    assert (g['first_name'], g['last_name'], g['number'], g['tab']) == ('Cy', 'Closer', '45', f'{sb.season_year(sb.SUPABASE_SEASON)} Season (18 Games)')
    assert [(r['label'], r['value']) for r in g['rows']] == [('ERA', '1.80'), ('IP', '20.0'), ('K', '30'), ('SV', '9')]
    assert g['replaces'] == 'Replaces Bullpen: 5.1 IP, 4 H, 2 R, 1 BB, 6 K'
    assert g['stands'] == 'Leading 5-4, runners on 1st & 3rd, 1 out'
    sb.game_state['bases'].update(first=None, third=None); sb.game_state['outs'] = 0; sb.game_state['away']['score']['R'] = 5
    assert preview()['graphic']['stands'] == 'Tied 5-5'
    sb.game_state['top_inning'] = False                                   # London is pitching now, and hasn't changed
    assert preview()['why'].endswith('London Majors')


def test_player_of_the_game(slabs):
    import graphics
    preview = lambda: slabs.post('/api/graphics/preview', json={'slab': {'design': 'star'}}).get_json()
    choose = lambda *names, note='': slabs.post('/api/graphics/stars', json={'names': names, 'note': note})
    assert preview()['why'] == 'Choose the player of the game'
    home = sb.game_state['home']
    home['lineup'][0].update(plate_appearances=4, at_bats=4, hits=3, rbi=4, runs=2, game_stats={**sb.empty_game_stats(), 'HR': 1, '2B': 1})
    home['pitchers'][0].update(outs_recorded=21, hits_allowed=3, runs_allowed=1, strikeouts=9)
    home['score']['R'], sb.game_state['away']['score']['R'] = 6, 1
    listed = {p['name']: p['line'] for p in slabs.get('/api/graphics').get_json()['stars']['players']}
    assert len(listed) == 10 and 'Away Player1' not in listed and listed['Home Hitter1'] == '3-4, HR, 2B, 4 RBI, 2 R'
    choose('Home Hitter1', '', note='Walk-off')
    g = preview()['graphic']
    assert g['one'] and not g['two'] and (g['a_last'], g['title'], g['tab']) == ('Hitter1', 'Player of the Game', 'Barnstormers 6, Majors 1  |  Walk-off')
    assert [r['label'] for r in g['rows']] == ['H-AB', 'HR', '2B', 'RBI', 'R']
    choose('Home Hitter1', 'Bo Bullpen')
    g = preview()['graphic']
    assert g['two'] and g['title'] == 'Players of the Game' and g['b_line'] == '7.0 IP, 3 H, 1 R, 0 BB, 9 K' and g['tab'] == 'Barnstormers 6, Majors 1'
    slabs.post('/api/ball')
    slabs.post('/api/undo')
    assert graphics.Presets(sb.slabs.path).stars()['names'] == ['Home Hitter1', 'Bo Bullpen']          # kept through Undo and a restart
    choose('Someone Else')
    assert 'not in this game' in preview()['why']
    slabs.post('/api/reset')
    assert sb.slabs.stars() == {'names': [], 'note': ''}


def test_every_game_graphics_and_extras(slabs):
    import graphics
    main = lambda: [p['id'] for p in slabs.get('/api/graphics').get_json()['presets'] if p['every_game']]
    ready = ['starting-soon', 'show-open', 'matchup', 'lineup-away', 'lineup-home', 'defense-away', 'defense-home', 'pitchers', 'pitcher', 'crew', 'batter', 'at-bats', 'due-up', 'be-right-back', 'to-break', 'from-break', 'pitching-change',
             'warming-up', 'linescore', 'player-of-the-game', 'umpires', 'game-summary', 'scoring-summary', 'schedule', 'sponsor-bumper', 'interview', 'anthem', 'countdown-corner', 'countdown-bar', 'replay', 'sign-off']
    assert main() == ready
    save = lambda **over: slabs.post('/api/graphics/presets', json={'id': 'series', 'name': 'Series', 'slab': {'design': 'series'}, **over})
    save()
    assert 'series' not in main()                                       # not mentioned, so left as it was
    save(every_game=True)
    save()
    assert 'series' in main()
    assert [p['id'] for p in graphics.Presets(sb.slabs.path).all()['presets'] if p['every_game']] == main()
    # A file from before this existed sorts itself out
    data = json.load(open(sb.slabs.path))
    for p in data['presets']:
        del p['every_game']
    json.dump(data, open(sb.slabs.path, 'w'))
    assert [p['id'] for p in graphics.Presets(sb.slabs.path).all()['presets'] if p['every_game']] == ready


def test_starting_lineup_graphic(slabs):
    spots = ['cf', 'SS', '1B', 'DH', '3B', 'LF', 'RF', 'C', 'RF']         # RF twice, nobody at 2B
    sides = {'away': {'name': 'London Majors', 'abbr': 'LDN', 'pitcher': {'name': 'Al Arm', 'number': '30'},
                      'lineup': [{'name': f'Away Player{i}', 'number': i, 'position': s} for i, s in enumerate(spots, 1)]}}
    setup_game(slabs, **sides)
    look = lambda side: preview(slabs, 'lineup', side=side)['graphic']
    g = look('away')
    assert [r['position'] for r in g['rows']] == ['CF', 'SS', '1B', 'DH', '3B', 'LF', 'RF', 'C', 'RF']
    assert (g['fcf_last'], g['fdh_last'], g['frf_last'], g['fp_last'], g['fp_number']) == ('Player1', 'Player4', 'Player7', 'Arm', '30')
    assert 'f2b_last' not in g and g['team'] == 'London Majors'
    assert look('home')['team'] == 'Barnstormers' and look('home')['f1b_last'] == 'Hitter1'
    play(slabs, 'change-inning')
    play(slabs, 'change-inning')                                         # later changes don't rewrite the starters
    sb.game_state['away']['lineup'][0]['name'] = 'Pinch Runner'
    assert look('away')['rows'][0]['name'] == 'Away Player1'
    sb.game_state['home']['name'] = 'Home'                               # no team chosen yet
    assert 'Set up the game' in preview(slabs, 'lineup')['why']


def test_on_air_names_split_at_the_surname():
    assert [sb.split_name(n) for n in ('Eduardo De Oleo', 'Juan De La Cruz', 'Sam Lee Jr.', 'Ann Marie Roy', 'Ichiro', '', 'De Roy')] == [
        ('Eduardo', 'De Oleo'), ('Juan', 'De La Cruz'), ('Sam', 'Lee Jr.'), ('Ann Marie', 'Roy'), ('', 'Ichiro'), ('', ''), ('De', 'Roy')]


def test_scorebug(slabs, tmp_path):
    import graphics
    look = lambda: slabs.get('/api/scorebug').get_json()
    page = slabs.get('/scorebug').get_data(as_text=True)
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    b = look()
    assert (b['on'], b['top'], b['inning'], b['outs'], b['bases'], b['final']) == (True, True, 1, 0, [False] * 3, False)
    assert b['away']['name'].startswith('1. ') and b['home']['stat'] == 'P: 0'          # batter by the away score, pitcher by the home
    sb.game_state['away']['lineup'][0]['name'] = 'Eduardo De Oleo'
    assert look()['away']['name'] == '1. De Oleo'
    sb.game_state['bases']['second'] = {'name': 'Someone'}
    sb.game_state.update(top_inning=False, balls=3, strikes=2, outs=1)
    sb.game_state['home']['score']['R'] = 12
    b = look()
    assert (b['bases'], b['balls'], b['strikes'], b['outs'], b['home']['runs']) == ([False, True, False], 3, 2, 1, 12)
    assert b['home']['name'].startswith('1. ') and b['away']['stat'].startswith('P: ')
    sb.game_state['away']['pitchers'] = []
    assert look()['away']['name'] == ''                                                  # nobody pitching yet

    assert slabs.get('/api/scorebug/toggle').get_json()['on'] is False and look()['on'] is False
    slabs.post('/api/scorebug/settings', json={'sponsor': 'commentary', 'hr_sponsor': 'inning', 'homeruns': False})
    assert graphics.Presets(str(tmp_path / 'graphics.json')).bug() == {
        'on': False, 'homeruns': False, 'strikeouts': True, 'milestones': True, 'finals': True, 'breaks': True, 'sponsor': 'commentary', 'hr_sponsor': 'inning', 'k_sponsor': '', 'f_sponsor': 'foul-balls', 'every_foul': False, 'extras': True, 'corner': 'faded'}      # kept over a restart
    assert slabs.get('/api/scorebug/show').get_json()['on'] is True and slabs.get('/api/graphics').get_json()['bug']['on']
    assert slabs.get('/api/scorebug/blink').status_code == 404


def test_scorebug_home_run(slabs, monkeypatch):
    fired = []
    monkeypatch.setattr(sb, 'trigger_vmix_homerun', fired.append)
    look = lambda: slabs.get('/api/scorebug').get_json()
    assert look()['play'] is None
    sb.game_state['away']['lineup'][0]['season_hr'] = 3
    play(slabs, 'hit', type='hr')
    hr = look()['play']
    assert (hr['side'], hr['type'], hr['label'], hr['fresh']) == ('away', 'SOLO HOME RUN', '4th Home Run of the Season', True)
    assert fired == []                                              # the scorebug has it
    sb.game_state['last_homerun']['at'] -= 60
    assert look()['play']['fresh'] is False                      # a page opened later doesn't play it
    slabs.post('/api/undo')
    assert look()['play'] is None
    for off in ({'homeruns': False}, {'homeruns': True, 'on': False}):
        sb.slabs.bug(**off)
        play(slabs, 'hit', type='hr')
    assert fired == ['away', 'away'] and sb.slabs.bug(homeruns=False) and look()['play'] is None


def test_scorebug_strikeout(slabs, monkeypatch):
    fired = []
    monkeypatch.setattr(sb, 'trigger_vmix_strikeout', lambda: fired.append('K'))
    look = lambda: slabs.get('/api/scorebug').get_json()['play']
    play(slabs, 'strikeout')
    k = look()
    assert (k['kind'], k['side'], k['count'], k['fresh']) == ('k', 'home', 1, True) and k['name'] == sb.split_name(sb.active_pitcher()['name'])[1]
    for _ in range(3):
        play(slabs, 'strike')
    assert look()['count'] == 2 and fired == []
    play(slabs, 'hit', type='hr')
    assert look()['kind'] == 'hr'                                   # the latest one
    slabs.post('/api/undo')
    assert (look()['kind'], look()['count']) == ('k', 2)
    slabs.post('/api/undo')
    assert look()['count'] == 1
    slabs.post('/api/scorebug/settings', json={'strikeouts': False})
    play(slabs, 'strikeout')
    assert fired == ['K'] and look() is None


def test_scorebug_out_of_town(slabs, monkeypatch):
    import league
    def game(away, home, status, runs=(2, 3)):
        return {'away': away, 'home': home, 'away_score': runs[0], 'home_score': runs[1], 'status': status, 'start': ''}
    press, look = lambda: slabs.get('/api/scorebug/scores').get_json(), lambda: slabs.get('/api/scorebug').get_json()['scores']
    monkeypatch.setattr(sb, 'out_of_town', {'id': 0, 'until': 0, 'games': []})
    ours = game(sb.game_state['away']['name'], sb.game_state['home']['name'], 'Top 1st')
    waiting = game('Toronto Maple Leafs', 'Hamilton Cardinals', '7:05 PM', ('', ''))
    monkeypatch.setattr(league, '_games', (league.game_day(), [ours, waiting]))
    assert press()['success'] is False and look() is None           # nothing else has a score
    monkeypatch.setattr(league, '_games', (league.game_day(), [
        ours, game('Guelph Royals', 'Barrie Baycats', 'Final'), waiting, game('London Majors', 'Welland Jackfish', 'Bot 5th', (0, 0))]))
    assert press()['games'] == 2
    first, second = look()['games']
    assert (first['status'], first['away']['runs'], second['status'], second['home']['runs']) == ('Bot 5th', 0, 'Final', 3)
    assert press()['success'] and look() is None                    # pressed again, it closes
    press()
    sb.out_of_town['until'] -= 60
    assert look() is None                                           # and it closes by itself
    sb.slabs.bug(on=False)
    assert press()['success'] is False


def test_scorebug_due_and_line(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'out_of_town', {**sb.out_of_town, 'until': 0})
    press, look = lambda what: slabs.get(f'/api/scorebug/{what}').get_json(), lambda: slabs.get('/api/scorebug').get_json()['scores']
    away, home = sb.game_state['away'], sb.game_state['home']
    away['lineup'][8].update(plate_appearances=3, at_bats=3, hits=1, game_stats={**sb.empty_game_stats(), '2B': 1})
    away.update(current_batter_index=8, lob=4)
    home['score'].update(H=7, E=2)
    assert press('due')['success']
    out = look()
    assert out['kind'] == 'due' and [(b['order'], b['name'], b['line']) for b in out['games'][0]['batters']] == [
        (9, 'Player9', '1-3, 2B'), (1, 'Player1', ''), (2, 'Player2', '')]
    assert press('line')['success']                                 # another button swaps to that one
    game = look()['games'][0]
    assert look()['kind'] == 'line' and [game['away']['LOB'], game['home']['H'], game['home']['E']] == [4, 7, 2]
    assert press('line')['success'] and look() is None              # the same one closes it
    sb.game_state['game_final'] = True
    assert press('due') == {'success': False, 'error': 'The game is over'} and press('line')['success']


def test_scorebug_wordmarks(slabs):
    look = lambda: slabs.get('/api/scorebug').get_json()['away']['wordmark']
    for team in ('Barrie Baycats', 'Brantford Red Sox', 'Chatham-Kent Barnstormers', 'Guelph Royals', 'Hamilton Cardinals', 'Kitchener Panthers',
                 'London Majors', 'Toronto Maple Leafs', 'Welland Jackfish'):
        sb.game_state['away']['name'] = team
        picture = slabs.get(look())
        assert picture.status_code == 200 and picture.mimetype == 'image/png', team
    sb.game_state['away']['name'] = 'Somewhere Else'
    assert look() == ''
    assert slabs.get('/wordmarks/..%2Fgame_state.json').status_code == 404


def test_scorebug_uses_the_logo_for_dark_backgrounds(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'get_team_assets', lambda name: {'logo': 'https://x/navy.png', 'logoDark': 'https://x/white.png', 'primary': '#000825', 'secondary': '#000838'})
    monkeypatch.setattr(sb, 'trim_logo', lambda source, path: None)
    away = slabs.get('/api/scorebug').get_json()['away']
    assert (away['logo'], away['colour']) == ('https://x/white.png', '#000825')


def test_logos_on_a_light_panel_are_the_usual_ones(slabs, monkeypatch):
    """London's logo for dark backgrounds is white, and Cable 14 has a few white tiles."""
    monkeypatch.setattr(sb, 'get_team_assets', lambda name: {'logo': 'https://x/navy.png', 'logoDark': 'https://x/white.png' if 'London' in name else 'https://x/navy.png', 'primary': '', 'secondary': ''})
    monkeypatch.setattr(sb, 'trim_logo', lambda source, path: None)
    monkeypatch.setattr(sb, 'vmix_logo', lambda name: f'https://x/{name[:3]}.png')
    graphic = {'rows': [{'icon': 'https://x/Lon.png', 'name': 'A'}, {'icon': 'https://x/Wel.png'}], 'next_logo': 'https://x/Lon.png', 'key': ['https://x/Lon.png']}
    monkeypatch.setattr(sb, 'look_has', lambda key, usual: key == 'dark_logos' or usual)
    dark = sb.for_dark(graphic)
    assert dark['rows'][0] == {'icon': 'https://x/white.png', 'light_icon': 'https://x/Lon.png', 'name': 'A'} and dark['key'] == graphic['key']
    assert (dark['next_logo'], dark['light_next_logo']) == ('https://x/white.png', 'https://x/Lon.png')
    monkeypatch.setattr(sb, 'look_has', lambda key, usual: usual)
    assert sb.for_dark(graphic) == graphic
    with open(os.path.join(ROOT, 'looks', 'cable14', 'onair.html'), encoding='utf-8') as f:
        on_white = re.findall(r"tile\('white',[^)]*?img\(([\w.]+)", f.read())
    teams = [x for x in on_white if re.search(r'icon|team|next|away|home', x)]                            # the rest are sponsors and the station's own
    assert len(teams) == 3 and all('.light_' in x for x in teams), on_white


def test_the_countdown_is_clear_of_the_logo():
    """Starting soon moves what is under the logo down. The shadow beneath every graphic had the same name, and moved instead."""
    with open(os.path.join(ROOT, 'onair.html'), encoding='utf-8') as f:
        page = f.read()
    moved = re.search(r"querySelector\('\.(\w+)'\)\.setAttribute\('transform', g\.network_logo", page)[1]
    added = re.findall(r"add\('(\w+)'", page)
    assert f'<g class="{moved}">' in page[page.index('id="air-soon"'):page.index('id="air-bumper"')] and added and moved not in added


def test_the_weather_words_stop_short_of_the_edge():
    """A mix of sun and cloud ran right up to the edge of the silver panel, which ends at 537."""
    with open(os.path.join(ROOT, 'onair.html'), encoding='utf-8') as f:
        start, gap, room = map(int, re.search(r"setAttribute\('x', (\d+) \+ wide \+ (\d+)\); byId\(id\)\.dataset\.mid = mid;\s+put\(id, .+?, (\d+) - wide\);", f.read()).groups())
    assert start + gap + room <= 530


def test_names_stop_short_of_the_numbers():
    """In the CBL's leaders, where a long name ran into the number."""
    with open(os.path.join(ROOT, 'looks', 'league2', 'onair.html'), encoding='utf-8') as f:
        name, wide, number = map(int, re.search(r"say\(r\.name, (\d+), tall / 2 - 18, (\d+), 34, 'thin'\) \+ say\(r\.value, (\d+)", f.read()).groups())
    assert name + wide < number


def drawn(client, design):
    return client.post('/api/graphics/preview', json={'slab': {'design': design}}).get_json()


def test_linescore_graphic(client):
    setup_game(client)
    g = drawn(client, 'linescore')['graphic']
    assert (g['title'], len(g['innings']), g['away_runs'][:2], g['home_runs'][0], g['batting'], g['now']) == ('Top of the 1st', 9, ['0', ''], '', 'away', 0)
    play(client, 'team-score', team='away', stat='R', delta=2)
    play(client, 'change-inning')
    g = drawn(client, 'linescore')['graphic']
    assert (g['title'], g['away_runs'][0], g['away_R'], g['home_runs'][0], g['now']) == ('Middle of the 1st', '2', '2', '0', -1)
    play(client, 'ball')
    g = drawn(client, 'linescore')['graphic']
    assert (g['title'], g['batting'], g['now']) == ('Bottom of the 1st', 'home', 0)
    play(client, 'team-score', team='home', stat='R', delta=3)
    for _ in range(16):
        play(client, 'change-inning')
    g = drawn(client, 'linescore')['graphic']                  # home leads after the top of the 9th
    assert sb.game_state['game_final'] and (g['title'], g['home_runs'][8], g['home_R'], g['now']) == ('Final', 'X', '3', -1)


def test_linescore_keeps_the_last_fifteen_innings(client):
    setup_game(client)
    for _ in range(34):
        play(client, 'change-inning')
    g = drawn(client, 'linescore')['graphic']
    assert (g['innings'][0], g['innings'][-1], len(g['away_runs']), len(g['home_runs'])) == ('4', '18', 15, 15)


def test_warming_up_goes_off_when_they_come_in(client):
    setup_game(client)
    away, home = sb.game_state['away']['name'], sb.game_state['home']['name']
    assert drawn(client, 'warming')['why'] == 'Choose who is warming up'
    client.post('/api/graphics/warming', json={'team': home, 'name': 'Rel Iever', 'number': '51'})
    g = drawn(client, 'warming')['graphic']
    assert (g['title'], g['last_name'], g['number'], g['team']) == ('Now Warming Up', 'Iever', '51', home) and home != away
    assert client.get('/api/slab/toggle?preset=warming-up').get_json()['success']
    assert client.get('/api/onair').get_json()['on']
    team = sb.game_state['home']
    team['pitchers'].append({**team['pitchers'][0], 'name': 'Rel Iever'} if team['pitchers'] else {**sb.init_pitcher(), 'name': 'Rel Iever'})
    team['current_pitcher_index'] = len(team['pitchers']) - 1
    assert 'in the game now' in drawn(client, 'warming')['why'] and not client.get('/api/onair').get_json()['on']
    client.post('/api/reset')
    assert client.get('/api/graphics').get_json()['warming']['name'] == ''


def until(what, seconds=3):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(.01)
    return what()


def test_break_swaps_the_scorebug_for_due_up(client, monkeypatch):
    setup_game(client)
    monkeypatch.setattr(sb, 'BREAK_DELAY', .05)
    monkeypatch.setattr(sb, 'BUG_LEAVES', .05)
    bug, air = lambda: client.get('/api/scorebug').get_json(), lambda: client.get('/api/onair').get_json()
    client.post('/api/scorebug/show')
    def half():
        for _ in range(3):
            play(client, 'ground-out')
    half()
    assert bug()['on'] and until(lambda: air()['on'])
    assert not bug()['on'] and air()['graphic']['design'] == 'due' and air()['graphic']['bug']
    play(client, 'undo')                                        # it wasn't the third out
    assert bug()['on'] and not air()['on']
    play(client, 'ground-out')
    assert until(lambda: air()['on'])
    assert client.get('/api/roll-break').get_json()['success']
    assert not bug()['on'] and not air()['on'] and bug()['cut'] == air()['cut'] > 0
    play(client, 'change-inning')                               # still in the break
    time.sleep(.2)
    assert not bug()['on'] and not air()['on']
    play(client, 'ball')
    assert bug()['on'] and not air()['on']
    half()                                                      # rolled before due up came on
    client.get('/api/roll-break')
    time.sleep(.2)
    assert not bug()['on'] and not air()['on']


def test_no_break_when_turned_off_or_the_game_is_over(client, monkeypatch):
    setup_game(client)
    monkeypatch.setattr(sb, 'BREAK_DELAY', .02)
    monkeypatch.setattr(sb, 'BUG_LEAVES', .02)
    client.post('/api/scorebug/show')
    client.post('/api/scorebug/settings', json={'breaks': False})
    for _ in range(3):
        play(client, 'ground-out')
    time.sleep(.1)
    assert client.get('/api/scorebug').get_json()['on'] and not client.get('/api/onair').get_json()['on']
    client.post('/api/scorebug/settings', json={'breaks': True})
    play(client, 'change-inning')
    sb.game_state.update(inning=9, top_inning=True, outs=2)
    sb.game_state['home']['score']['R'] = 3
    play(client, 'ground-out')                                  # home leads, so that's the game
    time.sleep(.1)
    assert client.get('/api/scorebug').get_json()['on'] and not client.get('/api/onair').get_json()['on']


# ── Weather slab and special jerseys ──────────────────────────
def test_weather_slab(slabs, monkeypatch):
    import weather
    shown = lambda source: slabs.post('/api/graphics/preview', json={'slab': {'design': 'weather', 'source': source}}).get_json()
    f = weather.parse({}, sb.datetime.now().astimezone())
    monkeypatch.setattr(weather, 'fields', lambda pitch='': f)
    assert 'reading' in shown('now')['why'] and 'forecast' in shown('hours')['why']
    icon = weather._icon({'iconCode': {'value': 0}})
    f.update(now_temp='21°', now_feels_like='24°', now_condition='Partly cloudy', now_wind='SW 15 km/h, gusts 30', now_humidity='60%', now_icon=icon,
             hour1_time='7 PM', hour1_temp='22°', hour1_condition='Sunny', hour1_icon=icon, hour1_rain_chance='0%',
             hour2_time='8 PM', hour2_temp='20°', hour2_rain_chance='40%')
    now = shown('now')['graphic']
    assert (now['temp'], now['condition']) == ('21°', 'Partly cloudy') and slabs.get(now['icon']).status_code == 200
    assert [(r['label'], r['value']) for r in now['rows']] == [('Feels like', '24°'), ('Wind', 'SW 15 km/h'), ('Humidity', '60%')]
    hours = shown('hours')['graphic']
    assert [(r['label'], r['value'], r['extra']) for r in hours['rows']] == [('7 PM', '22°', ''), ('8 PM', '20°', '40% rain')]
    assert 'Environment Canada' in now['tab'] and now['key'] != hours['key']


def test_a_jersey_that_comes_with_the_scoreboard(client):
    lib, name = sb.team_library, 'Chatham-Kent Barnstormers'
    listed = lambda: next(t for t in client.get('/api/teams').get_json()['teams'] if t['name'] == name)
    play = lambda look: setup_game(client, home={'name': name, 'lineup': [{'name': 'Hal Hitter'}], 'look': look})
    def check(saved):
        t = listed()
        assert t['saved'] is saved and [x['name'] for x in t['looks']] == ['Maple City'] and all(client.get(a['url']).status_code == 200 for a in t['assets'])
        play('')
        assert client.get('/api/scorebug').get_json()['home']['colour'] == regular and not sb.special_logo(name)
        play('maple-city')
        assert client.get('/api/scorebug').get_json()['home']['colour'] == '#2d4c23' and sb.get_team_assets(name)['secondary'] == '#f4ae1a'
        assert sb.vmix_logo(name).endswith('maple-city-logo.png') and sb.special_logo(name) and sb.wordmark(name) and listed()['wearing'] == 'maple-city'
        assert client.get(sb.web_picture(sb.vmix_logo(name))).status_code == 200
        assert client.get('/api/scorebug').get_json()['home']['logo'].endswith('&faded=%2Fjerseys%2Fmaple-city-wordmark.png')       # the script is what goes faintly behind
        assert client.get(client.get('/api/scorebug').get_json()['home']['behind_score']).status_code == 200 and not client.get('/api/scorebug').get_json()['away']['behind_score']
        game = json.loads(json.dumps(sb.game_state))
        client.post('/api/reset')
        assert sb.on_air_colour(name) == regular and listed()['wearing'] == ''
        sb.restore_game(game)
        assert sb.on_air_colour(name) == '#2d4c23'
        client.post('/api/reset')
    regular = sb.on_air_colour(name)
    assert not lib.find(name)
    check(False)                    # the team they are playing has nothing uploaded for them
    assert not lib.find(name) and not sb.supplied_looks('London Majors')[0] and not sb.supplied_looks('')[0]
    t = client.post('/api/teams', json={'name': name, 'primary': regular, 'secondary': '#ffffff'}).get_json()['team']
    try:
        check(True)
        with open(lib.index_path, encoding='utf-8') as f:
            assert 'maple-city-logo' not in f.read()        # it is never copied into the library
        client.post(f"/api/teams/{t['id']}/looks", json={'name': 'maple city', 'primary': '#123456', 'secondary': '#ffffff'})
        assert [x['primary'] for x in listed()['looks']] == ['#123456']           # their own by that name is used instead
    finally:
        client.delete(f"/api/teams/{t['id']}")
        client.post('/api/reset')


def test_special_jersey_is_used_everywhere_for_one_game(client):
    lib, name = sb.team_library, 'Jersey Nine'
    t = client.post('/api/teams', json={'name': name, 'primary': '#112233', 'secondary': '#ffffff'}).get_json()['team']
    def up(kind, look=''):
        from PIL import Image
        buf = io.BytesIO(); Image.new('RGBA', (20, 20), 'red').save(buf, 'PNG'); buf.seek(0)
        return client.post(f"/api/teams/{t['id']}/assets", data={'file': (buf, 'x.png'), 'kind': kind, 'look': look})
    regular, regular_alt, script = (up(k).get_json()['asset'] for k in ('logo', 'logo_alt', 'wordmark'))
    jersey = lambda **d: client.post(f"/api/teams/{t['id']}/looks", json={'name': 'Canada Day', 'primary': '#d80621', 'secondary': '#ffffff', **d})
    look = jersey().get_json()['look']
    assert jersey(name='canada day').status_code == jersey(name=' ').status_code == jersey(name='X', primary='red').status_code == 400
    special = up('logo', look['id']).get_json()['asset']
    assert up('logo', 'nope').status_code == 400
    play = lambda wearing: setup_game(client, home={'name': name, 'lineup': [{'name': 'Hal Hitter'}], 'look': wearing})
    colours = lambda: (sb.on_air_colour(name), client.get('/api/gameinfo.json').get_json()['home_primary'], client.get('/api/scorebug').get_json()['home']['colour'])
    try:
        play('')                                           # uploading a jersey changes nothing until it is chosen
        assert set(colours()) == {'#112233'} and sb.vmix_logo(name) == regular['path']
        assert sb.first_asset(lib.find(name), 'logo_alt')['id'] == regular_alt['id'] and not sb.special_logo(name)
        play(look['id'])
        assert set(colours()) == {'#d80621'} and sb.vmix_logo(name) == special['path'] and sb.special_logo(name)
        assert not sb.first_asset(lib.find(name), 'logo_alt')          # the regular one would clash
        assert sb.first_asset(lib.find(name), 'wordmark')['id'] == script['id']            # nothing special uploaded
        assert sb.TeamLibrary(lib.root).find(name)['primary'] == '#d80621'                 # a restart keeps it
        game = json.loads(json.dumps(sb.game_state))
        client.post('/api/reset')
        assert sb.on_air_colour(name) == '#112233'
        sb.restore_game(game)                                                              # a resumed game has it back
        assert sb.on_air_colour(name) == '#d80621'
        assert client.delete(f"/api/teams/{t['id']}/looks/{look['id']}").get_json()['success']
        assert sb.on_air_colour(name) == '#112233' and not os.path.exists(special['path']) and os.path.exists(regular['path'])
    finally:
        client.delete(f"/api/teams/{t['id']}")
        client.post('/api/reset')


# ── Full screens, umpires and leaders ─────────────────────────
def shown(c, **slab):
    return c.post('/api/graphics/preview', json={'slab': slab}).get_json()


def test_player_full_screen(slabs):
    pick = lambda **over: shown(slabs, **{'design': 'player', 'type': 'player', 'team': 'Barnstormers', 'name': 'Home Hitter1', 'role': 'bat',
                                          'lines': [{'kind': 'stats', 'source': 'today', 'stats': ['H-AB', 'HR']}], 'marked': ['HR', 'SB'], **over})
    setup_game(slabs)
    sb.game_state['home']['lineup'][0].update(at_bats=4, hits=2, plate_appearances=4)
    g = pick()['graphic']
    assert g['title'] == "Tonight's Game" and g['mark_note'] == 'Career Highs'
    assert [(r['label'], r['value'], r['mark']) for r in g['rows']] == [('Hits - At-Bats', '2-4', False), ('Home Runs', '0', True)]     # SB isn't shown, so it can't be marked
    assert pick(marked=[], header='Big Night')['graphic']['title'] == 'Big Night' and not pick(marked=[])['graphic']['mark_note']
    assert 'four' in pick(lines=[])['why']
    assert 'up to 4' in pick(lines=[{'source': 'season', 'stats': ['AVG', 'HR', 'RBI', 'OPS', 'SB']}])['error']


def test_umpires_slab_fits_three_or_four(slabs):
    crew = {'home': 'Pat Plate', 'first': 'Fin First', 'second': '', 'third': 'Thea Third'}
    rows = lambda: [(r['pill'], r['name']) for r in shown(slabs, design='umpires')['graphic']['rows']]
    setup_game(slabs, umpires=crew)
    assert rows() == [('Home Plate', 'Pat Plate'), ('First Base', 'Fin First'), ('Third Base', 'Thea Third')]
    setup_game(slabs, umpires={**crew, 'second': 'Sy Second'}, first_pitch='14:05')
    assert len(rows()) == 4 and shown(slabs, design='umpires')['graphic']['head1'] == "Today's"
    setup_game(slabs, umpires={})
    assert 'Game setup' in shown(slabs, design='umpires')['why']


def test_leaders(slabs, monkeypatch):
    def bat(name, hr, ab, avg, team='LONDONMAJORS'):
        return {'fullName': name, 'teamId': team, 'teamName': 'London Majors', 'season_gp': 10, 'season_ab': ab, 'season_bb': 0, 'season_hbp': 0, 'season_hr': hr, 'season_avg': avg,
                **dict.fromkeys(('season_obp', 'season_slg', 'season_ops'), '.000'), **dict.fromkeys(('season_rbi', 'season_h', 'season_2b', 'season_3b', 'season_runs', 'season_sb'), 0)}
    players = [bat('A One', 9, 40, '.300'), bat('B Two', 7, 40, '.250'), bat('C Three', 5, 40, '.200'), bat('D Four', 4, 40, '.210'), bat('E Five', 3, 40, '.220'),
               bat('F Six', 3, 40, '.230'), bat('G Seven', 0, 5, '.800'), bat('H Eight', 8, 40, '.310', 'BARRIEBAYCATS')]
    setup_game(slabs)
    monkeypatch.setattr(sb, '_batting_season_loaded', False)
    assert 'not come in' in shown(slabs, design='leaders', stat='HR')['why']
    monkeypatch.setattr(sb, '_batting_season_loaded', True)
    monkeypatch.setattr(sb, '_batting_cache_full', {p['fullName'].lower(): p for p in players})
    g = shown(slabs, design='leaders', stat='HR')['graphic']
    assert [(r['name'], r['value']) for r in g['rows']] == [('A One', '9'), ('H Eight', '8'), ('B Two', '7'), ('C Three', '5'), ('D Four', '4')] and not g['tab']
    g = shown(slabs, design='leaders', stat='HR', of='away')['graphic']                        # London only, with a tie for fifth
    assert [r['name'] for r in g['rows']][-1] == 'E Five' and g['tab'] == '1 more tied with 3'
    names = [r['name'] for r in shown(slabs, design='leaders', stat='AVG')['graphic']['rows']]
    assert names[:2] == ['H Eight', 'A One'] and 'G Seven' not in names                        # .800 in five at-bats doesn't count
    # Someone in tonight's game has tonight added
    sb.game_state['away']['lineup'][0].update(name='E Five', season_ab=40, season_h=9, season_hr=3, at_bats=2, hits=2, plate_appearances=2, game_stats={**sb.empty_game_stats(), 'HR': 2})
    assert ('E Five', '5') in [(r['name'], r['value']) for r in shown(slabs, design='leaders', stat='HR')['graphic']['rows']]
    # Pitchers: lowest first, with an inning for each team game
    arm = lambda name, era, ip, k: {'fullName': name, 'teamId': 'LONDONMAJORS', 'teamName': 'London Majors', 'season_era': era, 'season_ip': ip, 'season_k': k, 'season_w': 1}
    monkeypatch.setattr(sb, '_pitching_season_cache_loaded', True)
    monkeypatch.setattr(sb, '_pitching_season_cache_full', {n: arm(n, *v) for n, v in {'P One': (2.5, '20.0', 9), 'P Two': (1.5, '10.0', 30), 'P Three': (0, '1.0', 1)}.items()})
    assert [(r['name'], r['value']) for r in shown(slabs, design='leaders', stat='ERA')['graphic']['rows']] == [('P Two', '1.50'), ('P One', '2.50')]
    assert shown(slabs, design='leaders', stat='K')['graphic']['rows'][0]['value'] == '30'


def test_pitchers_of_record(slabs):
    setup_game(slabs)
    g, arms = sb.game_state, lambda side: sb.game_state[side]['pitchers']
    run = lambda side, n=1: slabs.post('/api/team-score', json={'team': side, 'stat': 'R', 'delta': n})
    new = lambda side, name: slabs.post('/api/add-player-entry', json={'team': side, 'role': 'pitcher', 'name': name, 'number': '9'})
    record = sb.pitchers_of_record
    assert record() == {'win': '', 'loss': '', 'save': ''}
    run('home', 3)
    arms('home')[0]['outs_recorded'] = 12
    assert record() == {'win': 'Bo Bullpen', 'loss': 'Al Arm', 'save': ''}
    new('home', 'Mid Dle')
    arms('home')[1]['outs_recorded'] = 9
    new('home', 'Clo Ser')
    arms('home')[2]['outs_recorded'] = 3
    run('home')                                                          # still ahead, so nothing changes hands
    assert record() == {'win': 'Mid Dle', 'loss': 'Al Arm', 'save': 'Clo Ser'}       # four innings isn't enough for a starter
    arms('home')[0]['outs_recorded'] = 15
    assert record()['win'] == 'Bo Bullpen' and arms('home')[2]['came_in']['lead'] == 3
    run('away', 4)
    assert record() == {'win': '', 'loss': '', 'save': ''}               # tied, so everyone is off the hook
    run('away')
    assert (record()['win'], record()['loss']) == ('Al Arm', 'Clo Ser')
    slabs.post('/api/undo')
    assert record()['win'] == ''
    slabs.post('/api/undo')
    assert record()['win'] == 'Bo Bullpen'
    slabs.post('/api/graphics/decisions', json={'win': 'Mid Dle', 'save': '-'})
    assert sb.decisions() == {'win': 'Mid Dle', 'loss': 'Al Arm', 'save': ''}
    assert slabs.get('/api/graphics').get_json()['decisions']['found']['save'] == 'Clo Ser'
    slabs.post('/api/reset')
    assert sb.slabs.decisions() == {'win': '', 'loss': '', 'save': ''} and not g['record']


def test_game_summary(slabs):
    setup_game(slabs)
    assert 'not started' in shown(slabs, design='summary')['why']
    g = sb.game_state
    slabs.post('/api/team-score', json={'team': 'home', 'stat': 'R', 'delta': 2})
    for i, (h, extra) in enumerate([(1, {}), (3, {'HR': 1}), (0, {})]):
        g['home']['lineup'][i].update(at_bats=4, plate_appearances=4, hits=h, game_stats={**sb.empty_game_stats(), **extra})
    now = shown(slabs, design='summary')['graphic']
    assert (now['tag'], now['left_caption'], now.get('home_won')) == ('Top 1st', 'In Line to Win', None)
    g['home']['pitchers'][0].update(outs_recorded=27, strikeouts=11, hits_allowed=2)
    g.update(game_final=True, inning=10)
    slabs.post('/api/graphics/stars', json={'names': ['Home Hitter2']})
    done = shown(slabs, design='summary')['graphic']
    assert (done['tag'], done['left_last'], done['left_line0'], done['right_last'], done['home_won']) == ('Final/10', 'Bullpen', '9.0 IP, 11 K', 'Arm', True)
    assert [done.get(f'left_bat{i}') for i in range(3)] == ['Hitter2', 'Hitter1', None] and done['left_did0'] == '3-4, HR'
    assert done['note'] == 'Player of the Game: Home Hitter2' and 'save' not in done
    assert shown(slabs, design='summary', text={'note': 'What a night'})['graphic']['note'] == 'What a night'


@pytest.mark.parametrize('inning, home, title, tag', [(9, 1, 'Final', 'Final'), (9, 3, 'Final', 'Final'), (11, 1, 'Final (11 innings)', 'Final/11')])
def test_a_game_that_ends_in_the_bottom_half_stays_on_that_inning(slabs, inning, home, title, tag):
    setup_game(slabs)
    g = sb.game_state
    g['away']['score']['R'], g['home']['score']['R'] = 2, home
    g.update(inning=inning, top_inning=False, outs=3)
    g['away']['inning_runs'], g['home']['inning_runs'] = [0] * (inning - 1) + [2], [0] * (inning - 1)
    slabs.post('/api/change-inning')
    line = shown(slabs, design='linescore')['graphic']
    assert g['game_final'] and line['title'] == title and shown(slabs, design='summary')['graphic']['tag'] == tag
    assert line['innings'][-1] == str(inning) and (line['away_runs'][-1], line['home_runs'][-1]) == ('2', str(home))


def test_runs_are_charged_to_the_pitcher_who_let_the_runner_on(slabs):
    setup_game(slabs)
    g = sb.game_state
    post = lambda url, **d: slabs.post(url, json=d).get_json()
    bring_in = lambda name: post('/api/add-player-entry', team='home', role='pitcher', name=name, number='9')
    allowed = lambda: [p['runs_allowed'] for p in g['home']['pitchers']]
    label = lambda i: sb.runner_label(g['away'], g['away']['lineup'][i])
    def bat(i, url, **d):
        g['away']['current_batter_index'], g['batter_done'] = i, False
        return post(url, **d)
    def fresh():
        g.update(bases=sb.empty_bases(), outs=0, record={}, put_on_by={})
        g['home']['pitchers'], g['home']['current_pitcher_index'] = [{**sb.init_pitcher(), 'name': 'One'}], 0
        g['away']['score']['R'] = g['home']['score']['R'] = 0

    # One leaves two on, and Two gives up a three-run homer. The first run in is the go-ahead run
    fresh()
    bat(0, '/api/walk'), bat(1, '/api/walk'), bring_in('Two'), bat(2, '/api/hit', type='hr')
    assert allowed() == [2, 1] and g['record']['loss'] == 'One'
    slabs.post('/api/undo')
    assert allowed() == [0, 0] and not g['record']

    # Two runs down, so the homer's last run, off Two, is the go-ahead run
    g['home']['score']['R'] = 2
    bat(2, '/api/hit', type='hr')
    assert allowed() == [2, 1] and g['record']['loss'] == 'Two'

    # A single, a stolen base, a wild pitch and a pinch runner all keep the runner with One
    fresh()
    bat(0, '/api/hit', type='single'), bring_in('Two')
    post('/api/move-runner', **{'from': 'first', 'to': 'second', 'is_steal': True})
    post('/api/update-player', team='away', index=0, field='name', value='Pinch Runner')
    post('/api/advance-all-runners')
    assert g['bases']['third'] == label(0)
    post('/api/advance-all-runners')
    assert allowed() == [1, 0] and g['record']['loss'] == 'One'

    # Correcting a pitcher's name keeps their runners and the loss
    post('/api/update-pitcher', team='home', index=0, field='name', value='Won')
    assert g['record']['loss'] == 'Won'

    # A force doesn't let One off, but a runner picked off does
    fresh()
    bat(0, '/api/walk'), bring_in('Two'), bat(1, '/api/hit', type='single')
    bat(2, '/api/fielders-choice', from_base='second')
    assert [sb.responsible_for(label(i))['name'] for i in (1, 2)] == ['One', 'Two']
    bat(3, '/api/hit', type='triple')
    assert allowed() == [1, 1]
    fresh()
    bat(0, '/api/walk'), bring_in('Two'), post('/api/runner-out', base='first')
    bat(1, '/api/walk'), bat(2, '/api/hit', type='triple')
    assert allowed() == [0, 1]

    # On again later against Two, the same batter is Two's
    fresh()
    bat(0, '/api/walk'), post('/api/clear-bases'), bring_in('Two')
    bat(0, '/api/hit', type='hr')
    assert allowed() == [0, 1]
    bat(0, '/api/walk'), bat(1, '/api/hit', type='hr')
    assert allowed() == [0, 3]


@pytest.mark.parametrize('balls, strikes, charged', [(0, 0, 'Two'), (1, 0, 'Two'), (1, 1, 'Two'), (2, 2, 'Two'), (0, 2, 'Two'),
                                                     (2, 0, 'One'), (2, 1, 'One'), (3, 0, 'One'), (3, 1, 'One'), (3, 2, 'One')])
def test_pitching_change_in_the_middle_of_an_at_bat(slabs, balls, strikes, charged):
    setup_game(slabs)
    g = sb.game_state
    post = lambda url, **d: slabs.post(url, json=d).get_json()
    walks = lambda: {p['name']: p['walks'] for p in g['home']['pitchers']}
    allowed = lambda: {p['name']: p['runs_allowed'] for p in g['home']['pitchers']}
    def change(name='Two'):
        g['home']['pitchers'][0]['name'] = 'One'
        g.update(balls=balls, strikes=strikes)
        post('/api/add-player-entry', team='home', role='pitcher', name=name, number='9')
        assert (g['balls'], g['strikes']) == (balls, strikes)
    other = {'One': 'Two', 'Two': 'One'}[charged]

    change()
    for _ in range(4 - balls):
        post('/api/ball')
    assert walks() == {charged: 1, other: 0} and not g['walk_to']
    # The runner goes with the walk, and the next batter is all Two's
    post('/api/next-batter')
    post('/api/walk')
    assert walks()['Two'] == (2 if charged == 'Two' else 1)
    post('/api/next-batter')
    post('/api/hit', type='hr')
    assert allowed() == ({'One': 0, 'Two': 3} if charged == 'Two' else {'One': 1, 'Two': 2})


def test_only_a_walk_goes_back_to_the_pitcher_who_left(slabs):
    setup_game(slabs)
    g = sb.game_state
    post = lambda url, **d: slabs.post(url, json=d).get_json()
    for url, d in (('/api/hit', {'type': 'single'}), ('/api/hbp', {}), ('/api/roe', {})):
        g.update(balls=3, strikes=1, batter_done=False)
        post('/api/add-player-entry', team='home', role='pitcher', name=f'After {url}', number='9')
        post(url, **d)
        assert sb.responsible_for(g['bases']['first'])['name'] == f'After {url}' and not g['walk_to']
        post('/api/clear-bases'), post('/api/next-batter')
    # A name put right in between still gets the walk, and undo gives it back
    g.update(balls=3, strikes=1)
    leaving = len(g['home']['pitchers']) - 1
    post('/api/add-player-entry', team='home', role='pitcher', name='Last', number='9')
    post('/api/update-pitcher', team='home', index=leaving, field='name', value='Fixed Name')
    post('/api/walk', intentional=True)
    assert [(p['name'], p['walks']) for p in g['home']['pitchers'][-2:]] == [('Fixed Name', 1), ('Last', 0)]
    slabs.post('/api/undo')
    assert [p['walks'] for p in sb.game_state['home']['pitchers'][-2:]] == [0, 0] and sb.game_state['walk_to'] == {'name': 'Fixed Name'}
    # The batting team naming its next pitcher changes nothing
    post('/api/add-player-entry', team='away', role='pitcher', name='Next Half', number='9')
    assert (sb.game_state['balls'], sb.game_state['walk_to']) == (3, {'name': 'Fixed Name'})


def test_pinch_hitter_in_the_middle_of_an_at_bat(slabs):
    setup_game(slabs)
    g = sb.game_state
    post = lambda url, **d: slabs.post(url, json=d).get_json()
    line = lambda p: (p['plate_appearances'], p['at_bats'], p['game_stats'].get('K', 0))
    def pinch(slot, balls, strikes, *names):
        g['away'].update(current_batter_index=slot, substituted_players=[])
        g['away']['lineup'][slot].update(name='First Batter')
        g.update(balls=balls, strikes=strikes, outs=0, bases=sb.empty_bases(), batter_done=False, strikeout_to={}, walk_to={})
        for name in names:
            post('/api/add-player-entry', team='away', role='batter', name=name, number='30')
        assert (g['balls'], g['strikes']) == (balls, strikes)
        return g['away']['substituted_players'], g['away']['lineup'][slot]

    # Two strikes: the strikeout and the at-bat belong to the batter who left, whoever else follows
    subs, now = pinch(0, 1, 2, 'Pinch Hitter', 'Second Pinch')
    post('/api/strike')
    assert [line(p) for p in subs] == [(1, 1, 1), (0, 0, 0)] and line(now) == (0, 0, 0)
    assert g['outs'] == 1 and g['home']['pitchers'][0]['strikeouts'] == 1 and not g['strikeout_to']

    # Fewer than two strikes, or anything but a strikeout, is the pinch hitter's
    subs, now = pinch(1, 0, 1, 'Pinch Hitter')
    post('/api/strike'), post('/api/strike')
    assert line(subs[0]) == (0, 0, 0) and line(now) == (1, 1, 1)
    subs, now = pinch(2, 3, 2, 'Pinch Hitter')
    post('/api/ball')
    assert line(subs[0]) == (0, 0, 0) and line(now) == (1, 0, 0) and not g['strikeout_to']

    # A dropped third strike: the strikeout is the first batter's, the runner is the pinch hitter
    subs, now = pinch(3, 0, 2, 'Pinch Hitter')
    post('/api/strikeout', reached=True)
    assert line(subs[0]) == (1, 1, 1) and g['bases']['first'] == sb.runner_label(g['away'], now) and g['outs'] == 0

    # A pitching change and a pinch hitter in the same at-bat both follow their own rule
    subs, now = pinch(4, 3, 1)
    post('/api/add-player-entry', team='home', role='pitcher', name='Reliever', number='9')
    post('/api/add-player-entry', team='away', role='batter', name='Pinch Hitter', number='30')
    post('/api/ball')
    assert [p['walks'] for p in g['home']['pitchers']] == [2, 0]         # one from the full count above


US = 'Chatham-Kent Barnstormers'


def cbl_schedule(*games):
    """(date, time, away, home[, away score, home score[, status]]) as the CBL sends them, merged."""
    import league
    team = lambda name: {'name': name, 'teamId': sb._norm_team_id(name)}
    rows = [{'date': g[0], 'time': g[1], 'awayTeam': team(g[2]), 'homeTeam': team(g[3]), 'status': g[6] if len(g) > 6 else 'scheduled'} for g in games]
    scores = [{'gameDate': g[0], 'startTime': g[1], 'awayTeam': g[2], 'homeTeam': g[3], 'awayScore': g[4], 'homeScore': g[5]} for g in games if len(g) > 4 and g[4] is not None]
    return league.merge_schedule(sb.cbl_feed.by_name(rows), scores)


def test_upcoming_schedule(slabs, monkeypatch):
    import league
    import schedule_sheet as ss
    today = ['2027-06-09']                                       # a Wednesday
    monkeypatch.setattr(league, 'game_day', lambda: today[0])
    monkeypatch.setattr(ss, 'refresh', lambda link, now=False: None)
    ask = lambda **over: shown(slabs, design='schedule', **over)
    assert 'not come in' in ask()['why']
    monkeypatch.setattr(league, '_schedule', cbl_schedule(
        ('2027-06-06', '1:35 PM', 'Barrie Baycats', US, 4, 6), ('2027-06-08', '7:05 PM', US, 'London Majors', 2, 9),
        ('2027-06-09', '7:05 PM', 'London Majors', US), ('2027-06-10', '7:05 PM', US, 'Guelph Royals', None, None, 'postponed'),
        ('2027-06-12', '7:05 PM', 'London Majors', US), ('2027-06-12', '1:00 PM', 'London Majors', US),
        ('2027-06-12', '7:00 PM', 'Barrie Baycats', 'Guelph Royals'), ('2027-06-30', '7:05 PM', US, 'Toronto Maple Leafs')))
    g = ask()['graphic']
    rows = g['rows']
    assert (g['city'], g['nick'], g['heading'], g['title']) == ('Chatham-Kent', 'Barnstormers', 'June 6 - 12', 'Upcoming Schedule')
    assert [r['dow'] for r in rows][::6] == ['Sunday', 'Saturday'] and [r['day'] for r in rows] == ['6', '7', '8', '9', '10', '11', '12']
    assert [r.get('tag', '') for r in rows] == ['W', '', 'L', '', '', '', ''] and [bool(r.get('game')) for r in rows] == [True, False, True, True, True, False, True]
    assert [r.get('time') for r in rows] == ['6-4', None, '9-2', '7:05 PM', 'Postponed', None, '1:00 & 7:05 PM']
    assert (rows[0]['name'], rows[0]['home'], rows[2]['name'], rows[2]['home'], rows[2]['info']) == ('vs Baycats', True, 'at Majors', False, 'London')
    # Seven days from today, any team, and another month
    assert ask(source='days')['graphic']['heading'] == 'June 9 - 15'
    assert [r.get('name') for r in ask(club='Guelph Royals')['graphic']['rows']][-3:] == ['vs Barnstormers', None, 'vs Baycats']
    # With nothing left this week it moves on to the next game's week
    today[0] = '2027-06-13'
    assert ask()['graphic']['heading'] == 'June 27 - July 3' and ask(source='days')['graphic']['heading'] == 'June 30 - July 6'
    today[0] = '2027-07-01'
    assert 'no more games' in ask()['why']
    assert ask(text={'title': 'This Homestand'}).get('graphic') is None


def test_schedule_knows_tonights_result_and_the_theme_nights(slabs, monkeypatch):
    import league
    import schedule_sheet as ss
    link = 'https://docs.google.com/spreadsheets/d/x/edit'
    monkeypatch.setattr(league, 'game_day', lambda: '2027-06-09')
    monkeypatch.setattr(ss, 'refresh', lambda link, now=False: None)
    monkeypatch.setattr(sb, 'load_config', lambda: {'schedule_sheet': link, 'team_name': 'Barnstormers'})
    monkeypatch.setattr(ss, '_state', {'link': link, 'message': '', 'problems': [], 'games': ss.parse(
        'Date,Time,Opponent,Home/Away,Theme\n2027-06-09,7:05 PM,London Majors,Home,Fireworks\n2027-06-11,7:05 PM,Guelph Royals,Away,\n', datetime.date(2027, 6, 1))[0]})
    rows = lambda: shown(slabs, design='schedule')['graphic']['rows']
    assert (rows()[3]['info'], rows()[3]['time'], rows()[5]['name']) == ('Fireworks', '7:05 PM', 'at Royals')        # the sheet by itself
    monkeypatch.setattr(league, '_schedule', cbl_schedule(('2027-06-09', '7:05 PM', 'London Majors', US), ('2027-06-11', '7:05 PM', US, 'Guelph Royals')))
    assert rows()[3]['info'] == 'Fireworks' and not rows()[3]['tag']
    g = sb.game_state
    g['away']['name'], g['home']['name'], g['game_final'] = 'London Majors', US, True
    g['away']['score']['R'], g['home']['score']['R'] = 3, 5
    assert (rows()[3]['tag'], rows()[3]['time']) == ('W', '5-3')


def test_the_top_five_light_up_tonights_teams(slabs, monkeypatch):
    setup_game(slabs)
    home, away = sb.game_state['home'], sb.game_state['away']
    up, arm, sub = away['lineup'][2]['name'], sb.active_pitcher()['name'], 'Sam Benched'           # one has moved, one is on the bench
    monkeypatch.setattr(sb, 'team_standing', lambda team: {'mo traded': {'name': 'Mo Traded', 'status': 'active'}} if 'Guelph' in team else
                        {'kit gone': {'name': 'Kit Gone', 'status': 'gone'}} if 'London' in team else {})
    ranked = [(24, '24', 'Ray Elsewhere', 'Guelph Royals'), (16, '16', up, 'Barrie Baycats'), (15, '15', arm, home['name']), (15, '15', sub, home['name']),
              (14, '14', 'Lee Another', 'London Majors'), (14, '14', 'Kit Sixth', 'London Majors'), (9, '9', 'Jo Seventh', 'London Majors')]
    monkeypatch.setattr(sb, 'leaders', lambda pick, source, team: ranked if not team else [r for r in ranked if r[3] == team])
    ask = lambda **over: shown(slabs, design='topfive', stat='HR', **over)
    g = ask()['graphic']
    assert g['title'] == 'Home Run Leaders' and g['league'] and g['heading'].startswith('CBL, ')
    assert [(r['rank'], r['value'], r['playing']) for r in g['rows']] == [('1', '24', False), ('2', '16', True), ('T3', '15', True), ('T3', '15', True), ('T5', '14', True)]
    assert g['note'] == '1 more tied with 14' and [r['team'] for r in g['rows']] == ['Royals', 'Now with Majors', 'Barnstormers', 'Barnstormers', 'Majors']
    ranked[:] = [(9, '9', 'Mo Traded', home['name']), (8, '8', 'Kit Gone', 'London Majors')]                    # neither is with them any more
    assert [(r['team'], r['playing']) for r in ask()['graphic']['rows']] == [('Now with Royals', False), ('Majors', False)]
    ours = ask(of='home', text={'title': 'Team bests'})['graphic']
    assert ours['title'] == 'Team bests' and not ours['league'] and [r['last'] for r in ours['rows']] == ['Traded'] and ours['note'] == ''
    monkeypatch.setattr(sb, 'leaders', lambda *a: [])
    assert ask()['graphic'] is None and ask()['why']


def test_the_top_fives_photos_are_ready_beforehand(slabs, monkeypatch):
    setup_game(slabs)
    monkeypatch.setattr(sb, 'leaders', lambda pick, source, team: [(5, '5', f'{pick} Leader', 'Guelph Royals')])
    asked = []
    monkeypatch.setattr(sb, 'player_photo', lambda team, name: asked.append(name) or '')
    monkeypatch.setattr(sb, '_leaders_next', 0)
    sb.prepare_leaders()
    assert {'HR Leader', 'AVG Leader', 'ERA Leader', 'K Leader'} <= set(asked)
    asked.clear()
    sb.prepare_leaders()
    assert not asked                                    # not again for a while


def test_around_the_cbl(slabs, monkeypatch):
    import league
    monkeypatch.setattr(league, 'game_day', lambda: '2027-06-09')
    ask = lambda **over: shown(slabs, design='around', **over)
    monkeypatch.setattr(league, 'games', lambda: [])
    assert 'no other' in ask()['why'] and 'no results' in ask(source='last')['why']
    game = lambda away, home, a, h, status: {'away': away, 'home': home, 'away_score': a, 'home_score': h, 'status': status, 'start': ''}
    setup_game(slabs)
    sb.game_state['away']['name'], sb.game_state['home']['name'] = 'London Majors', 'Barnstormers'
    monkeypatch.setattr(league, 'games', lambda: [game('London Majors', US, 1, 0, 'Top 2nd'), game('Barrie Baycats', 'Guelph Royals', 12, 9, 'Final/10'),
                                                  game('Toronto Maple Leafs', 'Hamilton Cardinals', '', '', '7:35 PM')])
    g = ask()['graphic']                                         # ours is already on the scorebug
    assert [(r['away'], r['away_score'], r['home'], r['home_score'], r['status'], r['away_won'], r['home_won']) for r in g['rows']] == [
        ('Baycats', '12', 'Royals', '9', 'Final/10', True, False), ('Maple Leafs', '', 'Cardinals', '', '7:35 PM', False, False)]
    assert g['title'] == 'Around the CBL' and g['heading'] == 'Wednesday, June 9th, 2027'
    # The last results are from the last day anyone finished a game, ours included, and never today
    monkeypatch.setattr(league, '_schedule', cbl_schedule(
        ('2027-06-05', '7:05 PM', 'Barrie Baycats', US, 1, 2), ('2027-06-06', '1:35 PM', 'Barrie Baycats', US, 4, 6), ('2027-06-06', '7:05 PM', 'London Majors', 'Guelph Royals', 3, 2),
        ('2027-06-07', '7:05 PM', 'London Majors', 'Guelph Royals', None, None, 'postponed'), ('2027-06-09', '7:05 PM', 'Barrie Baycats', 'Guelph Royals', 5, 0)))
    last = ask(source='last')['graphic']
    assert last['heading'] == 'Sunday, June 6th, 2027' and [(r['away'], r['home'], r['home_won']) for r in last['rows']] == [('Baycats', 'Barnstormers', True), ('Majors', 'Royals', False)]
    assert last['key'] != g['key']


def test_tale_of_the_tape(slabs, monkeypatch):
    import people
    home = sb.game_state['home']['name']
    sb.game_state['home']['name'] = 'Home'
    assert 'Set up the game' in shown(slabs, design='tape')['why']
    sb.game_state['home']['name'] = home
    setup_game(slabs)
    state = sb.game_state
    batter, arm = state['away']['lineup'][0], sb.active_pitcher()
    assert 'no numbers' in shown(slabs, design='tape')['why']
    batter.update(season_ab=100, season_h=30, season_hr=5, season_rbi=20, position='cf', number='4')
    g = shown(slabs, design='tape')['graphic']
    assert f"{g['away_first']} {g['away_last']}" == batter['name'] and f"{g['home_first']} {g['home_last']}" == arm['name']
    assert [(r['away_label'], r['away'], r['home']) for r in g['rows']][:3] == [('AVG', '.300', ''), ('HR', '5', ''), ('RBI', '20', '')]
    assert g['away_tag'] == 'CF #4' and g['away_line'] == ''
    batter.update(plate_appearances=2, at_bats=2, hits=1)
    assert shown(slabs, design='tape')['graphic']['away_line'] == 'Today: 1-2'
    # On opening day last season's numbers stand in
    monkeypatch.setitem(sb._last_season_cache, sb.LAST_SEASON, {people.plain(batter['name']): {f'season_{k}': v for k, v in dict(
        avg='.312', obp='.400', slg='.500', ops='.900', hr=9, rbi=40, h=50, runs=30, sb=4, bb=20, ab=160, gp=40, **{'2b': 8, '3b': 1}).items()}})
    batter['season_ab'] = 0
    opening = shown(slabs, design='tape')['graphic']
    assert opening['rows'][0]['away'] == '.312' and opening['heading'] == sb.source_titles()['last_season']
    # Two seasons side by side say which is whose
    arm.update(season_era=2.5, season_ip='18.0')
    assert shown(slabs, design='tape')['graphic']['heading'] == f"Player1 {sb.season_year(sb.LAST_SEASON)}, Bullpen {sb.season_year(sb.SUPABASE_SEASON)}"
    for k in ('season_era', 'season_ip'):
        del arm[k]
    batter['season_ab'] = 100
    # Height and weight only when both are known, so nobody is compared with a blank
    CBL['player details'] = {people.plain(batter['name']): [('', {'height': '6\'2"', 'weight': '', 'hometown': ''})], people.plain(arm['name']): [('', {'height': '6\'4"', 'weight': '220 lbs', 'hometown': ''})]}
    rows = shown(slabs, design='tape')['graphic']['rows']
    assert (rows[0]['label'], rows[0]['away'], rows[0]['home']) == ('Height', '6\'2"', '6\'4"') and rows[1]['label'] == ''
    # The other side bats, and the visitor stays on the left
    state['top_inning'] = False
    state['home']['lineup'][0].update(season_ab=10, season_h=4)
    after = shown(slabs, design='tape')['graphic']
    assert after['home_last'] == sb.split_name(state['home']['lineup'][0]['name'])[1] and after['home_tag'].startswith(state['home']['lineup'][0].get('position') or '#') and after['key'] != g['key']


def test_sign_off(slabs, monkeypatch):
    import league
    import schedule_sheet as ss
    monkeypatch.setattr(league, 'game_day', lambda: '2027-06-09')
    monkeypatch.setattr(ss, 'refresh', lambda link, now=False: None)
    ask = lambda **over: shown(slabs, design='signoff', **over)
    setup_game(slabs)
    state = sb.game_state
    assert 'not started' in ask()['why']
    state['away']['name'], state['home']['name'], state['inning'] = 'London Majors', US, 10
    state['away']['score']['R'], state['home']['score']['R'] = 3, 5
    assert ask()['graphic']['tag'] == 'Top 10th' and not ask()['graphic']['home_won']
    state['game_final'] = True
    g = ask()['graphic']
    assert (g['tag'], g['away_R'], g['home_R'], g['home_won'], g['away_won'], g['bye']) == ('Final/10', '3', '5', True, False, 'See you next time') and not g['next_name']
    monkeypatch.setattr(league, '_schedule', cbl_schedule(('2027-06-09', '7:05 PM', 'London Majors', US), ('2027-06-10', '7:05 PM', US, 'Guelph Royals'),
                                                          ('2027-06-11', '7:05 PM', 'Guelph Royals', US, None, None, 'postponed'), ('2027-06-12', '1:35 PM', 'Barrie Baycats', US)))
    g = ask(text={'handle': '@us'})['graphic']                   # not tonight's, the road game or the one called off
    assert (g['next_name'], g['next_date'], g['next_time'], g['handle'], g['link']) == ('vs Baycats', 'Saturday, June 12', '1:35 PM', '@us', 'ckbarnstormers.com/single-game-tickets')


def test_social_posts(slabs, monkeypatch):
    look = lambda: slabs.get('/api/social').get_json()
    assert b'/api/social' in slabs.get('/social').data
    state = sb.game_state
    state['home']['name'] = 'Home'
    assert 'Set up the game' in look()['matchup']['why'] and look()['final']['why']
    setup_game(slabs)
    state['away']['name'], state['home']['name'] = US, 'London Majors'
    monkeypatch.setattr(sb, 'load_config', lambda: {'team_name': 'Barnstormers'})
    d = look()
    assert d['ours'] == 'away' and d['matchup']['graphic']['home_last'] == 'Majors' and 'not started' in d['final']['why'] and not d['is_final'] and not d['practice']
    assert [r['name'] for r in d['lineups']['home']['graphic']['rows']] == [p['name'] for p in state['home']['lineup']] and d['pitchers']['home']['name']
    state['away']['score']['R'], state['game_final'], state['inning'] = 2, True, 9
    monkeypatch.setattr(sb, 'is_practice', lambda: True)
    d = look()
    assert d['is_final'] and d['practice'] and d['final']['graphic']['tag'] == 'Final' and d['final']['graphic']['away_won']


# ── Rundown ───────────────────────────────────────────────────
def save(c, name, slab, preset=''):
    return c.post('/api/graphics/presets', json={'id': preset, 'name': name, 'slab': slab}).get_json()['preset']


@pytest.fixture
def plan(slabs):
    """Two sections: a slab, a slab for screen 2 and an event, then the matchup."""
    def do(what, **data):
        return slabs.post('/api/rundown/edit', json={'do': what, **data}).get_json()
    for s in slabs.get('/api/rundown').get_json()['sections']:
        do('remove-section', id=s['id'])
    slabs.do = do
    slabs.look = lambda: slabs.get('/api/rundown').get_json()
    slabs.press = lambda what: slabs.get(f'/api/rundown/{what}').get_json()
    slabs.names = lambda: [[i['name'] for i in s['items']] for s in slabs.look()['sections']]
    slabs.cued = lambda: slabs.look()['cued']['name']
    slabs.pre, slabs.post_show = do('add-section', name='Pre-show')['id'], do('add-section', name='Post-show')['id']
    for name, screen in (('Alpha', 1), ('Beta', 2), ('Gamma', 1)):
        p = save(slabs, name, slab={'design': 'event', 'screen': screen, 'text': {'headline': name}})
        do('add', preset=p['id'], section=slabs.pre)
    do('add', preset='matchup', section=slabs.post_show)
    return slabs


def ids(plan):
    return {i['name']: i['id'] for s in plan.look()['sections'] for i in s['items']}


def test_a_new_rundown_is_filled_in(slabs):
    now = slabs.get('/api/rundown').get_json()
    assert [s['name'] for s in now['sections']] == ['Pre-show', 'Post-show'] and now['cued']['name'] == 'Starting soon'
    assert not any(i['why'] == 'The preset was deleted' for s in now['sections'] for i in s['items'])
    assert slabs.get('/rundown').status_code == 200


def test_take_next_and_last(plan):
    up = lambda: [s['on'] and s['graphic']['headline'] for s in plan.look()['screens']]
    assert plan.names() == [['Alpha', 'Beta', 'Gamma'], ['Matchup']] and plan.cued() == 'Alpha' and up() == [False, False]
    assert 'top of the rundown' in plan.press('last')['error'] and plan.look()['note']
    assert plan.press('take')['success'] and up() == ['Alpha', False] and not plan.look()['note']
    plan.press('next')
    assert plan.cued() == 'Beta' and up() == ['Alpha', False]                 # moving doesn't touch the air
    plan.press('take')
    assert up() == ['Alpha', 'Beta']
    assert [(i['on'], i['done']) for i in plan.look()['sections'][0]['items']] == [(True, True), (True, True), (False, False)]
    plan.get('/api/slab/hide?screen=1')
    assert up() == [False, 'Beta'] and [i['on'] for i in plan.look()['sections'][0]['items']] == [False, True, False]
    plan.press('next'), plan.press('next')
    assert plan.cued() == 'Matchup' and 'end of the rundown' in plan.press('next')['error']      # on into the next section
    plan.press('last')
    assert plan.cued() == 'Gamma'
    # A take can move on by itself
    plan.do('advance', on=True)
    plan.press('take')
    assert up() == ['Gamma', 'Beta'] and plan.cued() == 'Matchup'
    # A new game starts it over
    plan.post('/api/reset')
    assert plan.cued() == 'Alpha' and not any(i['done'] for i in plan.look()['sections'][0]['items'])


def test_a_take_that_cannot_be_shown_leaves_the_air_alone(plan):
    plan.press('take')
    empty = plan.do('add', design='player', after=ids(plan)['Alpha'])['id']
    star = plan.do('add', preset='player-of-the-game', after=empty)['id']
    for item, why in ((empty, 'Not filled in yet'), (star, 'Choose the player of the game')):
        plan.do('cue', id=item)
        assert plan.look()['cued']['why'] == why and why in plan.press('take')['error']
        assert plan.look()['screens'][0]['graphic']['headline'] == 'Alpha'
    # A deleted preset is marked, not dropped
    plan.delete('/api/graphics/presets/player-of-the-game')
    assert plan.look()['cued']['why'] == 'The preset was deleted' and not plan.press('take')['success']


def test_changing_an_item_leaves_its_preset_alone(plan):
    alpha = ids(plan)['Alpha']
    slab = plan.get(f'/api/rundown/item/{alpha}').get_json()['item']['slab']
    plan.do('change', id=alpha, slab=slab)
    assert not plan.look()['cued']['changed']                                 # nothing was different
    plan.do('change', id=alpha, slab={**slab, 'text': {'headline': 'Tonight only'}}, name='Special')
    now = plan.look()['cued']
    assert (now['changed'], now['name'], now['graphic']['headline']) == (True, 'Special', 'Tonight only')
    assert plan.press('take')['success'] and plan.look()['screens'][0]['graphic']['headline'] == 'Tonight only'
    assert next(p for p in plan.get('/api/graphics').get_json()['presets'] if p['name'] == 'Alpha')['slab'] == slab
    plan.do('revert', id=alpha)
    assert plan.cued() == 'Alpha' and plan.look()['cued']['graphic']['headline'] == 'Alpha'
    save(plan, 'Alpha', preset=plan.look()['cued']['preset'], slab={**slab, 'text': {'headline': 'New words'}})
    assert plan.look()['cued']['graphic']['headline'] == 'New words'            # and it follows the preset again


def test_the_player_of_the_game_is_asked_for_at_the_end(client):
    setup_game(client)
    asks = lambda: client.get('/api/state').get_json()['star_ask']
    home = sb.game_state['home']
    home['lineup'][3].update(at_bats=4, plate_appearances=4, hits=2, rbi=1)
    home['pitchers'][0].update(outs_recorded=6, runs_allowed=4, hits_allowed=6)
    sb.game_state['away']['lineup'][0].update(at_bats=4, plate_appearances=4, hits=4, rbi=9)
    client.post('/api/ball')
    assert not asks()
    client.post('/api/end-game')
    assert asks()
    d = client.get('/api/star').get_json()
    names = [p['name'] for p in d['players']]
    assert names[0] == home['lineup'][3]['name'] and names[-1] == home['pitchers'][0]['name'] and d['team'].endswith('Barnstormers')
    assert not set(names) & {p['name'] for p in sb.game_state['away']['lineup']}                 # never a visitor
    client.post('/api/star/later')
    assert not asks()
    client.post('/api/undo')
    assert not asks()
    client.post('/api/end-game')
    assert asks()                               # the real end, after a correction
    client.post('/api/graphics/stars', json={'names': [names[0]], 'note': ''})
    assert not asks()
    client.post('/api/graphics/stars', json={'names': [], 'note': ''})


def test_ad_breaks_in_obs(vmix, monkeypatch):
    c, now = vmix.c, vmix.now
    monkeypatch.setitem(sb.vmix_config, 'program', 'obs')
    monkeypatch.setitem(sb.vmix_config, 'enabled', False)
    monkeypatch.setattr(sb, 'ad_page', {'list': {'key': '', 'names': []}, 'id': '', 'at': 0, 'on_air': False, 'key': '', 'bad': []})
    state, page = lambda: c.get('/api/ads').get_json(), {'id': 'one', 'key': '', 'names': []}
    def tell(**k):
        r = c.get('/api/ads/page', query_string={**page, 'names': json.dumps(page['names']), **k})
        return r.get_json().get('list')
    def play(name, seconds, stop=None):
        i = page['names'].index(name) + 1
        for s in range(int(stop or seconds) + 1):
            tell(on_air=1, running=1, index=i, position=s, seconds=seconds)
            now[0] += 1
    sb.ad_round()
    assert 'not open' in state()['error'] and not state()['open'] and not c.post('/api/ads/load', json={}).get_json()['success']
    c.post('/api/ball')
    tell()
    sb.ad_round()
    assert not state()['loaded'] and not state()['error']
    page.update(tell())
    tell()
    assert state()['loaded'] and len(page['names']) == 3 and vmix.sent == []
    end_half(c)
    first, second = page['names'][:2]
    video = c.get('/ads/video/' + first)
    assert video.status_code == 200 and c.get('/ads/video/' + first, headers={'Range': 'bytes=0-9'}).status_code == 206
    assert c.get('/ads/video/..%2Fads.json').status_code == c.get('/ads/video/config.json').status_code == 404
    play(first, 15)
    assert state()['playing']['name'] == first and c.get('/api/commentary').get_json()['break']['more'] == 2
    play(second, 15, stop=5)
    c.get('/api/ads/page', query_string={'id': 'two', 'names': '[]', 'on_air': 0})                 # the same page in another scene
    assert state()['playing']['name'] == second
    was = sb.ad_page['list']
    sb.ad_round()
    assert sb.ad_page['list'] == was            # never changed while it is on screen
    tell(on_air=0)
    assert [(p['name'], p['full']) for p in state()['done'][0]['plays']] == [(first, True), (second, False)]
    now[0] += 11
    c.post('/api/ball')
    tell(on_air=0)
    sb.ad_round()
    assert sb.ad_page['list']['key'] != was['key']
    tell(bad=json.dumps([first]))
    sb.ad_round()
    assert first in state()['error'] and 'H.264' in state()['error']
    assert c.get('/api/ads/page?id=one&names=what').status_code == 400
    assert vmix.sent == []


def test_pre_game_check_of_what_is_connected(slabs, tmp_path, monkeypatch):
    look = lambda: {c['name']: c for c in slabs.get('/api/gameday').get_json()['checks']}
    monkeypatch.setattr(sb, '_scoring_from', {})
    monkeypatch.setattr(sb, '_dashboard', {'at': 0, 'given': False})
    slabs.get('/api/state')                                     # this PC's own page isn't the iPad
    assert look()['iPad']['state'] == 'look' and 'DashBoard panel' not in look()
    slabs.get('/api/state', environ_base={'REMOTE_ADDR': '192.168.1.40'})
    assert look()['iPad']['state'] == 'good'
    assert slabs.get('/api/dashboard-panel?address=192.168.1.20').status_code == 200
    assert sb.load_config()['dashboard'] and look()['DashBoard panel']['state'] == 'look'
    slabs.get('/api/panel')
    assert look()['DashBoard panel']['state'] == 'good'
    for reached, state in ((True, 'good'), (False, 'bad')):
        monkeypatch.setattr(sb, 'internet', lambda reached=reached: reached)
        assert look()['Internet']['state'] == state
    monkeypatch.setattr(sb, 'internet', lambda: None)           # not known yet
    assert 'Internet' not in look() and 'Logo files' not in look()
    monkeypatch.setattr(sb.sponsors, 'all', lambda inning=1: [{'id': 'a', 'name': 'Pre-show', 'logo': str(tmp_path / 'gone.png')}])
    assert look()['Logo files']['state'] == 'bad' and 'Pre-show' in look()['Logo files']['detail']


def test_obs_hides_what_only_works_with_vmix(client):
    save = lambda **k: client.post('/api/config/save', json=k).get_json()
    groups = lambda: {c['group'] for c in client.get('/api/gameday').get_json()['checks']}
    was = sb.vmix_config['enabled']
    assert client.get('/api/setup').get_json()['program'] in ('', 'vmix') and 'vMix' in groups()
    sb.slabs.bug(homeruns=False, strikeouts=False)
    assert save(program='obs')['success'] and not sb.vmix_config['enabled']
    assert client.get('/api/state').get_json()['vmix']['program'] == client.get('/api/assets').get_json()['program'] == 'obs'
    assert 'OBS' in groups() and 'vMix' not in groups()
    assert sb.slabs.bug()['homeruns'] and sb.slabs.bug()['strikeouts']
    client.post('/api/vmix-config', json={'enabled': True})
    assert not sb.vmix_config['enabled']
    sb.slabs.bug(homeruns=False)
    save(program='obs')                         # saved again later: what was changed since is left alone
    assert not sb.slabs.bug()['homeruns']
    assert not save(program='other')['success']
    assert save(program='vmix')['success'] and sb.vmix_config['enabled']
    sb.vmix_config['enabled'] = was


def test_a_double_click_takes_that_item(plan, monkeypatch):
    items = [i for s in plan.get('/api/rundown').get_json()['sections'] for i in s['items'] if not i['why']]
    first, other = items[0]['id'], items[-1]['id']
    plan.post('/api/rundown/edit', json={'do': 'cue', 'id': first})
    assert plan.post('/api/rundown/take?item=' + other).get_json()['success']
    assert [i['id'] for s in plan.get('/api/rundown').get_json()['sections'] for i in s['items'] if i['on']] == [other]
    assert not plan.post('/api/rundown/take?item=gone').get_json()['success']
    sb._page_seen.clear()
    assert plan.get('/api/onair?screen=1&mirror').get_json()['on'] and not sb._page_seen      # the rundown's small screens don't count as vMix's
    plan.get('/api/onair?screen=1')
    assert 'screen 1' in sb._page_seen


def test_what_a_control_panel_shows(plan):
    look = lambda: json.loads(sb.app.test_client().post('/api/panel').data)        # a POST is what DashBoard really sends
    assert sb.app.test_client().get('/api/panel').mimetype == 'text/plain'
    d = look()
    assert d['cue'] == 'Alpha' and d['presets'] == [] and not d['screen_1']['on'] and d['break'] == '' and d['inning'] == 'Top 1' and d['outs'] == 0
    seen = dict(sb._page_seen)
    assert plan.press('take')['success']
    d = look()
    assert d['screen_1'] == {'on': True, 'name': 'Alpha'} and len(d['presets']) == 1 and not d['screen_2']['on']
    assert sb._page_seen == seen
    sb.app.test_client().get('/api/roll-break')
    d = look()
    assert d['presets'] == [] and not d['bug'] and not d['screen_1']['on']


def test_the_dashboard_panel_has_every_graphic(slabs):
    import xml.etree.ElementTree as ET
    import dashboard
    slabs.post('/api/graphics/presets', json={'name': 'Tom & "Jo" <b>\'s', 'slab': {'design': 'matchup'}})          # on the Yours tab, not in the file
    for size in ('touch', 'mouse'):
        r = slabs.get(f'/api/dashboard-panel?size={size}&address=10.0.0.7";x')
        assert f'Scoreboard {size}.grid' in r.headers['Content-Disposition']
        root = ET.fromstring(r.data)
        assert root.find('meta/params/param').get('value') == '10.0.0.7x' and "GIVEN = '10.0.0.7x'" in root.find('meta/api').text and '%(' not in root.find('meta/api').text
        ids = [b.get('id') for b in root.iter('button') if (b.get('id') or '').startswith('p-')]
        assert sorted(ids) == sorted('p-' + p['id'] for p in sb.graphics.READY_MADE)
        assert all(len(list(tab.iter('button'))) <= 25 for tab in root.find('tab') if tab.get('id') != 'page-players')
        spots = [b for b in root.iter('button') if b.get('id').startswith('pl-')]
        assert len(spots) == 20 and spots[0].find('task').text == "player('away', '1');"
        assert slabs.post('/api/slab/hide?panel=1').status_code == 200
        for b in root.iter('button'):               # each presses an address the scoreboard has
            if b.get('id').startswith(('pl-', 'as-', 'to-', 'y-')) or b.get('id') == 'lock':
                continue
            task = b.find('task').text
            if b.get('id').startswith('s-') or b.get('id') == 'pick-player':
                assert task.startswith(('score(', 'newPitcher(', 'pickPlayer('))
                continue
            path = re.match(r"(?:press|typed)\('(/api/[^']+)'", task)[1]
            assert slabs.get(path + ('&' if '?' in path else '?') + 'panel=1').status_code == 200, path
        script = root.find('meta/api').text                             # everything it recolours is there
        there = {e.get('id') for e in root.iter()}
        assert 'locked = true' in script and json.loads(re.search(r'var KEYS = (.*);', script)[1]) == [i.get('id') for i in root.iter('button') if i.get('id').startswith('s-')]
        pictures = json.loads(re.search(r'var PICTURES = (.*);', script)[1])            # each graphic has its little picture above it
        assert {'pic-' + k for k in pictures} <= there and set(pictures) == {i[2:] for i in ids} | {'player'} and 'blank' not in pictures.values()
        for name in {*pictures.values(), 'blank'}:
            assert slabs.get(f'/api/dashboard-art/graphic/{name}.jpg').status_code == 200, name
        for name in ('PAGES', 'KEYS'):
            assert set(json.loads(re.search(rf'var {name} = (.*);', script)[1])) <= there
        assert set(re.findall(r"(?:words|colour)\('([\w-]+)',", script)) <= there
    assert slabs.get('/api/slab/show?preset=nothing').status_code == 400
    assert 'no preset' in json.loads(slabs.get('/api/slab/show?preset=nothing&panel=1').data)['error']
    page = open(os.path.join(ROOT, 'graphics.html'), encoding='utf-8').read()
    ready = {p['id'] for p in sb.graphics.READY_MADE}
    assert {id for id, _ in (*dashboard.PRE_SHOW, *dashboard.FILL) if id} | {id for _, row in (*dashboard.IN_GAME, *dashboard.MORE) for id, _ in row} | set(dashboard.AFTER) <= ready
    assert not {p['slab'].get('design') for p in sb.graphics.READY_MADE if p['id'] in {id for _, row in dashboard.IN_GAME for id, _ in row}} & set(sb.graphics.FULL_SCREEN)
    assert all(title in page for title in ('Pre-show', 'During the game', 'After the game'))
    assert slabs.get('/api/address').get_json()['address']


def test_the_dashboard_panel_scores_the_game(slabs):
    import dashboard
    def press(name):
        play, data = next((p, d) for n, p, d in dashboard.SCORING if n == name)
        return json.loads(slabs.post(f'/api/{play}?panel=1', data=data or '{}', content_type='application/json').data)
    panel = lambda: json.loads(slabs.get('/api/panel').data)
    count = lambda: (panel()['balls'], panel()['strikes'], panel()['outs'])
    for name in ('Ball', 'Strike', 'Foul'):
        press(name)
    assert count() == (1, 2, 0)
    press('Away run'), press('Home error')
    assert panel()['away_runs'] == 1 and panel()['home_errors'] == 1
    press('Undo'), press('Undo')
    assert panel()['away_runs'] == 0 and panel()['home_errors'] == 0 and count() == (1, 2, 0)
    assert 'not batting' in press('Home HR')['error'] and count() == (1, 2, 0)
    assert press('Away HR')['success'] and panel()['away_runs'] == 1 and sb.game_state['last_homerun']['team'] == 'away'
    assert 'already scored' in press('Away HR')['error'] and panel()['away_runs'] == 1         # the iPad may have it
    press('Undo')
    assert panel()['away_runs'] == 0
    press('Out')
    assert count() == (0, 0, 1)


@pytest.mark.parametrize('where', ('', '?panel=1'))
def test_scoring_from_the_dashboard_panel_does_all_the_ipad_does(client, where):
    setup_game(client)
    press = lambda name, **data: json.loads(client.post(f'/api/{name}{where}', json=data).data)
    press('team-score', team='away', stat='R', delta=1)
    assert sb.game_state['record']['ahead'] == 'away'                   # who the winning pitcher is depends on it
    sb.slabs.bug(on=True, breaks=True)
    sb.cancel_break()
    for _ in range(3):
        sb._batter_done_at = 0                                            # not a double tap
        assert press('in-play', out=True)['success']
    assert sb._break['timer']                                             # the third out starts the break
    sb.cancel_break()
    sb.game_state.update(inning=9, top_inning=False, outs=0, batter_done=False)
    sb.game_state['away']['score']['R'] = 0
    assert 'That wins it' in press('hit', type='hr')['note']


def test_the_dashboard_panel_after_a_graphic_is_deleted(slabs):
    import dashboard
    saved, ready = slabs.get('/api/graphics').get_json()['presets'], [p['id'] for p in sb.graphics.READY_MADE]
    for gone in ready:
        made = dashboard.panel([p for p in saved if p['id'] != gone], 'localhost', 5000, full=sb.graphics.FULL_SCREEN, ready=ready).decode()
        assert f'"p-{gone}"' not in made and made.count('id="p-') == len(ready) - 1, gone


def test_your_own_graphics_on_the_dashboard_panel(slabs):
    import dashboard
    yours = lambda: json.loads(slabs.get('/api/panel').data)['yours']
    assert yours() == []
    save = lambda **d: slabs.post('/api/graphics/presets', json=d).get_json()['preset']['id']
    made = save(name='Tom & Jo <b>', slab={'design': 'matchup'})            # there at once, without downloading the panel again
    assert yours() == [{'id': made, 'name': 'Tom & Jo <b>', 'picture': 'matchup', 'full': False}]
    save(name='A much longer name than that', slab={'design': 'standings'})
    assert yours()[1]['name'].startswith('<html>') and yours()[1]['full'] and yours()[1]['picture'] == 'standings'
    for design in sb.graphics.DESIGNS:                                     # any of them has a picture
        assert dashboard.picture_of({'id': 'x', 'slab': {'design': design}}) != 'blank', design
    assert slabs.get('/api/dashboard-art/graphic/..%2Fconfig.jpg').status_code == 404


def test_who_is_up_on_the_dashboard_panel(client):
    setup_game(client)
    panel = lambda: json.loads(client.get('/api/panel').data)
    d = panel()
    assert (d['now_batter'], d['now_pitcher'], d['now_bases'], d['fielding']) == ('Up: #1 Away Player1', 'Pitching: #31 Bo Bullpen, 0 pitches', 'Bases empty', 'CKB')
    play(client, 'hit', type='single')
    play(client, 'next-batter')
    d = panel()
    assert d['now_batter'] == 'Up: #2 Away Player2' and d['now_pitcher'].endswith(', 1 pitch') and d['now_bases'] == '1st Player1'


def test_a_pitching_change_on_the_dashboard_panel(client, monkeypatch):
    setup_game(client)
    bring = lambda who: json.loads(client.post('/api/add-player-entry?panel=1', json={'role': 'pitcher', 'who': who}).data)
    roster = {'LONDONMAJORS': [{'fullName': n} for n in ('Joe Smith', 'Tom Smith', 'Ren\u00e9 Roy')], 'BARNSTORMERS': [{'fullName': 'Cal Closer'}]}
    monkeypatch.setattr(sb, '_pitching_rosters', roster)
    monkeypatch.setattr(sb, '_batting_rosters', {})
    monkeypatch.setattr(sb, '_match_team', lambda name, among: next((k for k in among if k.startswith(name.upper().replace(' ', '')[:6])), None))
    monkeypatch.setattr(sb, 'jersey_numbers', lambda team, wait=5: {'Joe Smith': '24', 'Ren\u00e9 Roy': '8'} if 'London' in team else {'Cal Closer': '55'})
    arm = lambda side: (lambda t: (t['pitchers'][t['current_pitcher_index']]['name'], t['pitchers'][t['current_pitcher_index']]['number']))(sb.game_state[side])
    d = bring('55')                       # the top half, so the home team is pitching
    assert d['success'] and d['note'] == 'Now pitching for Barnstormers: #55 Cal Closer' and arm('home') == ('Cal Closer', '55')
    assert 'already pitching' in bring('closer')['error'] and 'wears 77' in bring('77')['error'] and 'Type a name' in bring(' # ')['error']
    d = bring('New Guy 61')
    assert arm('home') == ('New Guy', '61') and 'check the spelling' in d['note']
    play(client, 'undo')
    assert arm('home') == ('Cal Closer', '55')
    sb.game_state['outs'] = 3                        # between halves it is the other side's pitcher
    assert 'More than one' in bring('smith')['error']
    assert bring('Smith 24')['success'] and arm('away') == ('Joe Smith', '24') and arm('home') == ('Cal Closer', '55')


def test_warming_up_on_the_dashboard_panel(client, monkeypatch):
    setup_game(client)
    monkeypatch.setattr(sb, '_pitching_rosters', {'LONDONMAJORS': [{'fullName': 'Joe Smith'}], 'BARNSTORMERS': [{'fullName': 'Cal Closer'}, {'fullName': 'Sid Setup'}]})
    monkeypatch.setattr(sb, '_batting_rosters', {})
    monkeypatch.setattr(sb, '_match_team', lambda name, among: next((k for k in among if k.startswith(name.upper().replace(' ', '')[:6])), None))
    monkeypatch.setattr(sb, 'jersey_numbers', lambda team, wait=5: {'Joe Smith': '24'} if 'London' in team else {'Cal Closer': '55'})
    press = lambda who: json.loads(client.get('/api/slab/toggle', query_string={'preset': 'warming-up', 'panel': '1', 'who': who}).data)
    now, arm = lambda: (sb.slabs.warming()['name'], sb.slabs.warming()['number']), sb.active_pitcher()['name']
    client.get('/api/slab/hide')
    sb.slabs.warming({})
    assert 'Choose who' in press('')['error']
    assert press('55')['on'] and now() == ('Cal Closer', '55')
    assert press('setup')['on'] and now() == ('Sid Setup', '')             # someone else, in one press
    assert not press('Sid Setup')['on'] and now() == ('Sid Setup', '')     # the same one takes it down
    assert press('smith')['on'] and sb.slabs.warming() == {'team': 'London Majors', 'name': 'Joe Smith', 'number': '24'}        # the side at bat has one ready
    assert press('Un Listed')['on'] and sb.slabs.warming()['team'] == 'Barnstormers'
    sb.game_state['outs'] = 3                                            # the sides change, and it is still them
    assert not press('Un Listed')['on'] and sb.slabs.warming()['team'] == 'Barnstormers'
    assert sb.active_pitcher()['name'] == arm                            # and nobody ever came into the game
    sb.game_state['outs'] = 0
    assert 'already pitching' in press(arm)['error']


def test_the_lights_on_the_dashboard_panel(client, monkeypatch):
    lights = lambda: {k: v[0] for k, v in json.loads(client.get('/api/panel').data)['lights'].items()}
    monkeypatch.setitem(sb.vmix_config, 'enabled', False)
    monkeypatch.setattr(sb, '_page_seen', {})
    monkeypatch.setattr(sb, '_scoring_from', {})
    monkeypatch.setattr(sb.league, 'updated', 0)
    assert lights() == {'vmix': '', 'ipad': '', 'cbl': ''}                 # never used, so nothing is lost
    now = time.time()
    sb._page_seen.update({'scorebug': now, 'screen 1': now})
    sb._scoring_from['10.0.0.9'] = now
    monkeypatch.setattr(sb.league, 'updated', now)
    assert lights() == {'vmix': 'good', 'ipad': 'good', 'cbl': 'good'}
    sb._page_seen['scorebug'], sb._scoring_from['10.0.0.9'] = now - 20, now - 20
    monkeypatch.setattr(sb.league, 'updated', now - 900)
    assert lights() == {'vmix': 'bad', 'ipad': 'bad', 'cbl': 'bad'}


def test_words_typed_on_the_dashboard_panel(slabs):
    get = lambda path: slabs.get(path).get_json()
    for side in ('away', 'home'):
        sb.game_state[side].update(name=f'{side.title()} Team', lineup=sb.init_lineup())
        sb.game_state[side]['lineup'][0].update(name=f'{side.title()} Jos\u00e9 Diaz', number='7', position='SS', season_ab=100, season_hits=30, season_games=30)
    sb.game_state['home']['lineup'][1].update(name='Sam Reyes', number='12', position='CF', season_ab=100, season_hits=30, season_games=30)
    up = lambda: next(g['graphic'] for g in [slabs.get('/api/onair').get_json()])
    assert get('/api/slab/show?preset=full-line&headline=Fireworks+%26+hot+dogs')['success'] and 'Fireworks & hot dogs' in json.dumps(up())
    slabs.get('/api/slab/hide')
    assert get('/api/slab/toggle?preset=full-line&headline=Fireworks+%26+hot+dogs')['on'] and get('/api/slab/toggle?preset=full-line&headline=Rain+soon')['on'] and 'Rain soon' in json.dumps(up())
    assert not get('/api/slab/toggle?preset=full-line&headline=Rain+soon')['on']                                  # the same words take it down
    assert get('/api/slab/show?preset=full-line&headline=Fireworks+%26+hot+dogs')['success']
    slabs.get('/api/slab/hide')
    assert get('/api/slab/show?preset=full-line')['success'] and 'Fireworks & hot dogs' in json.dumps(up())          # an empty box leaves it
    assert 'featured player' in get('/api/slab/show?preset=player-interview')['error']
    assert 'Both teams' in get('/api/slab/show?preset=player-interview&name1=7')['error']
    assert get('/api/slab/show?preset=player-interview&name1=12&name2=Morgan+Hill')['success']
    assert (up()['name1'], up()['sub1'], up()['name2']) == ('Sam Reyes', 'Featured Player', 'Morgan Hill') and up()['sub2']
    slabs.get('/api/slab/hide')
    assert get('/api/player/show/any/reyes')['success'] and 'Sam Reyes' in json.dumps(up())
    assert get('/api/player/show/any/home%20jose%20diaz')['success']
    assert 'More than one' in get('/api/player/show/any/diaz')['error'] and 'Nobody' in get('/api/player/show/any/zzz')['error']


def test_any_player_can_go_up(slabs):
    state = lambda: slabs.get('/api/graphics').get_json()
    press = lambda path: slabs.get('/api/player/' + path)
    sb.game_state['home']['lineup'] = sb.init_lineup()
    assert 'Nobody' in press('show/home/3').get_json()['error'] and press('show/nowhere/1').status_code == 400 and press('spin/home/1').status_code == 404
    for side in ('away', 'home'):
        sb.game_state[side]['name'] = f'{side.title()} Team'
        for n, p in enumerate(sb.game_state[side]['lineup'], 1):
            p.update(name=f'{side.title()} Batter{n}', number=str(n), position='SS', season_ab=100, season_hits=30, season_games=30)
        sb.game_state[side]['pitchers'] = [{**sb.init_pitcher(), 'name': f'{side.title()} Arm', 'number': '40', 'season_ip': 50.0, 'season_games': 10}]
        sb.game_state[side]['current_pitcher_index'] = 0
    shown = lambda side, spot: next(p for p in state()['players'][side]['players'] if p['spot'] == spot)
    assert press('load/home/3').get_json() == {'success': True, 'on': False} and shown('home', '3')['on'] == 'loaded'
    assert press('toggle/home/3').get_json()['on'] and shown('home', '3') == {**shown('home', '3'), 'on': 'air', 'show': 'stats'}
    assert json.loads(slabs.get('/api/panel').data)['screen_1'] == {'on': True, 'name': 'Home Batter3'}
    # Another view of the same player takes its place, and the other screen is on its own
    assert press('toggle/home/3?as=full').get_json()['on'] and shown('home', '3')['show'] == 'full'
    assert press('toggle/away/P?screen=2').get_json()['on'] and sb.slabs.on_air == {1, 2} and shown('away', 'P')['on'] == 'air'
    assert not press('toggle/away/P?screen=1').get_json()['on'] and sb.slabs.on_air == {1}
    # Nothing to show leaves what is on air alone
    assert press('toggle/away/2?as=today').status_code == 400 and shown('home', '3')['on'] == 'air'
    assert press('show/home/3?as=spin').status_code == 400
    # A substitute takes over the spot
    sb.game_state['home']['lineup'][2] = {**sb.init_player(), 'name': 'Home Sub', 'season_ab': 90, 'season_hits': 20}
    assert shown('home', '3')['name'] == 'Home Sub' and not shown('home', '3')['on']


def test_choosing_the_screen_for_a_graphic(slabs):
    screen = lambda: next(p for p in sb.slabs.all()['presets'] if p['id'] == 'crew')['slab']['screen']
    move = lambda preset, n: slabs.post('/api/graphics/screen', json={'preset': preset, 'screen': n})
    sb.slabs.show('crew')
    assert move('crew', 2).get_json()['success'] and screen() == 2 and sb.slabs.screens_with('crew') == [2]         # only loaded, so it moves over
    assert sb.graphics.Presets(sb.slabs.path).all()['live_2']['preset'] == 'crew'
    sb.slabs.on_air.add(2)
    assert move('crew', 1).get_json()['success'] and screen() == 1 and sb.slabs.screens_with('crew') == [2] and sb.slabs.on_air == {2}     # on air, so it stays put
    assert move('gone', 1).status_code == 400


def test_the_dashboard_panel_is_the_leagues(slabs):
    from PIL import Image
    made = slabs.get('/api/dashboard-panel').data
    assert b'Canadian Baseball League' in made and b'oid="team"' not in made
    for path in ('CBL', 'back/CBL', 'page/CBL', 'LONDONMAJORS'):              # the last is a panel from before 1.12.6
        r = slabs.get(f'/api/dashboard-art/{path}.jpg')
        assert r.status_code == 200 and Image.open(io.BytesIO(r.data)).size[0] > 400, path


def test_rundown_order_and_restart(plan, tmp_path):
    import rundown
    at = ids(plan)
    plan.do('cue', id=at['Beta'])
    plan.do('move', id=at['Gamma'], section=plan.pre, before=at['Alpha'])
    plan.do('move', id=at['Beta'], section=plan.post_show)
    assert plan.names() == [['Gamma', 'Alpha'], ['Matchup', 'Beta']] and plan.cued() == 'Beta'
    plan.do('move-section', id=plan.post_show, by=-1)
    plan.do('name-section', id=plan.post_show, name='After the game')
    plan.do('copy', id=at['Gamma'])
    assert plan.names() == [['Matchup', 'Beta'], ['Gamma', 'Gamma', 'Alpha']]
    plan.do('remove', id=at['Beta'])
    assert plan.cued() == 'Gamma'                                              # what came after it
    again = rundown.Rundown(str(tmp_path / 'rundown.json')).all()
    assert [s['name'] for s in again['sections']] == ['After the game', 'Pre-show'] and again['cue'] == at['Gamma']
    assert 'no longer' in plan.do('move', id='gone', section=plan.pre)['error'] and 'does not know' in plan.do('explode')['error']
    for section in (plan.pre, plan.post_show):
        plan.do('remove-section', id=section)
    assert plan.look()['cued'] is None and 'empty' in plan.press('take')['error'] and 'empty' in plan.press('next')['error']
    assert plan.do('add', design='event')['success'] and plan.names() == [['Event']]
    (tmp_path / 'rundown.json').write_text('{broken')
    assert rundown.Rundown(str(tmp_path / 'rundown.json')).all()['sections'] and (tmp_path / 'rundown.json.unreadable').exists()


def test_usual_sections_and_renaming(plan, tmp_path):
    import rundown
    usual = lambda: [(u['name'], u['count']) for u in plan.look()['usual']]
    assert usual() == [('Pre-show', 12), ('Post-show', 8)]
    alpha = ids(plan)['Alpha']
    plan.do('change', id=alpha, name='Opening')
    assert plan.cued() == 'Opening' and not plan.look()['cued']['changed']
    # Saving takes the place of the one with that name, and later changes don't touch it
    plan.do('save-usual', id=plan.pre)
    plan.do('change', id=alpha, name='Tonight')
    assert usual() == [('Pre-show', 3), ('Post-show', 8)]
    pre, post_show = [u['id'] for u in plan.look()['usual']]
    first, second = plan.do('load-usual', id=pre)['id'], plan.do('load-usual', id=pre)['id']
    assert first != second and plan.names()[2:] == [['Opening', 'Beta', 'Gamma']] * 2
    every = [i['id'] for s in plan.look()['sections'] for i in s['items']]
    assert len(set(every)) == len(every)
    # Start again with them all: what is on air stays there
    plan.press('take')
    plan.do('remove-usual', id=post_show)
    plan.do('load-all-usual')
    assert plan.names() == [['Opening', 'Beta', 'Gamma']] and plan.cued() == 'Opening' and plan.look()['screens'][0]['on']
    assert [s['name'] for s in rundown.Rundown(str(tmp_path / 'rundown.json')).all()['usual']] == ['Pre-show']
    plan.do('remove-usual', id=pre)
    assert 'no usual' in plan.do('load-all-usual')['error'] and plan.names() and 'deleted' in plan.do('load-usual', id=pre)['error']
    # A rundown saved before there were usual sections gets the ones it starts with
    (tmp_path / 'rundown.json').write_text('{"cue": "", "sections": []}')
    old = rundown.Rundown(str(tmp_path / 'rundown.json')).all()
    assert old['sections'] == [] and [s['name'] for s in old['usual']] == ['Pre-show', 'Post-show']


def test_every_preset_and_template_can_be_looked_at(slabs):
    import graphics
    look = lambda **which: slabs.get('/api/rundown/look', query_string=which).get_json()
    for design in graphics.DESIGNS:
        d = look(design=design)
        assert d['success'] and d['graphic']['design'] == design and '@home' not in json.dumps(d) and '@away' not in json.dumps(d)
        assert sb.graphic_example(design)['design'] == design
    assert look(design='player')['example'] and look(preset='player-of-the-game')['example'] and not look(preset='matchup')['example']
    assert 'deleted' in look(preset='gone')['error']


# ── Manual graphics ───────────────────────────────────────────
def test_every_design_can_be_typed_by_hand(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'sponsor_picture', lambda slab: 'logo.png')       # the sponsor bumper needs one
    import graphics
    import manual
    options = slabs.get('/api/graphics/options').get_json()['manual']
    unused = {('tickets', 'code_image'), ('stats', 'heading'), ('info', 'heading'), ('info', 'tab'), ('player', 'heading'), ('summary', 'away_nick'), ('summary', 'home_nick')}      # sent, but not drawn, or made from another field
    for design in graphics.DESIGNS:
        example = {**sb.graphic_example(design), 'sponsor': ''}
        typed = manual.take(design, example)
        assert [f['key'] for g in options[design] for f in g['fields']] == list(typed)
        drawn = manual.build(design, typed)
        # Nothing on the graphic is out of reach, and copying it loses nothing
        for k, v in example.items():
            if k not in ('key', 'design', 'sponsor', 'team', 'rows', 'innings', 'away_runs', 'home_runs', 'now', 'batting', 'type') and v and (design, k) not in unused:
                assert drawn.get(k) == v, (design, k)
        if 'rows' in example and design != 'info':
            for was, now in zip(example['rows'], drawn['rows'], strict=design != 'lineup'):
                assert all(now.get(k) == v for k, v in was.items() if v), (design, was, now)
        # Blank, it has nothing to show
        d = slabs.post('/api/graphics/preview', json={'slab': {'design': design, 'manual': manual.take(design, example, blank=True)}}).get_json()
        assert d['graphic'] is None and d['why'] == 'Nothing is typed in yet', design


def test_manual_and_live(plan):
    matchup = ids(plan)['Matchup']
    plan.do('cue', id=matchup)
    slab = plan.get(f'/api/rundown/item/{matchup}').get_json()['item']['slab']
    start = plan.post('/api/graphics/manual', json={'slab': slab}).get_json()
    assert start['filled'] and start['manual']['home_last'] == plan.look()['cued']['graphic']['home_last']
    plan.do('change', id=matchup, slab={**slab, 'manual': {**start['manual'], 'venue': 'Labatt Park', 'home_colour': 'red;', 'nonsense': 'x'}})
    now = plan.look()['cued']
    assert now['manual'] and now['changed'] and now['graphic']['venue'] == 'Labatt Park'
    assert now['graphic']['home_colour'] == '' and 'nonsense' not in now['slab']['manual']
    # The game moves on and it doesn't
    sb.game_state['home']['name'] = 'London Majors'
    assert plan.look()['cued']['graphic']['home_last'] == start['manual']['home_last']
    assert plan.press('take')['success'] and plan.look()['screens'][0]['graphic']['venue'] == 'Labatt Park'
    plan.do('change', id=matchup, slab=slab)
    assert not plan.look()['cued']['manual'] and plan.look()['cued']['graphic']['home_last'] == 'Majors'


def test_manual_needs_no_player(plan, tmp_path):
    import rundown
    item = plan.do('add', design='player', section=plan.pre)['id']
    plan.do('cue', id=item)
    start = plan.post('/api/graphics/manual', json={'slab': {'design': 'player', 'type': 'player', 'name': ''}}).get_json()
    assert not start['filled'] and start['manual']['title'] and not start['manual']['last_name'] and not start['manual']['rows.0.value']
    typed = {**start['manual'], 'last_name': 'Guest', 'rows.0.label': 'Home Runs', 'rows.0.value': '12', 'rows.0.mark': True}
    assert plan.do('change', id=item, slab={'design': 'player', 'manual': typed})['success']
    graphic = plan.look()['cued']['graphic']
    assert graphic['last_name'] == 'Guest' and graphic['rows'] == [{'label': 'Home Runs', 'value': '12', 'mark': True}]
    assert plan.press('take')['success'] and plan.get('/api/graphics').status_code == 200
    kept = [i for s in rundown.Rundown(str(tmp_path / 'rundown.json')).all()['sections'] for i in s['items'] if i['id'] == item][0]
    assert kept['slab']['manual']['last_name'] == 'Guest'
    plan.do('empty', id=item)
    assert plan.look()['cued']['why'] == 'Not filled in yet'


def test_manual_pictures_keep_a_clear_background(slabs, tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setattr(sb, 'GRAPHIC_IMAGES', str(tmp_path / 'pictures'))
    f = io.BytesIO()
    Image.new('RGBA', (20, 20), (0, 0, 0, 0)).save(f, 'PNG')
    f.seek(0)
    d = slabs.post('/api/graphics/image', data={'file': (f, 'a.png'), 'clear': '1'}).get_json()
    got = slabs.get(d['address'])
    assert got.status_code == 200 and Image.open(io.BytesIO(got.data)).getpixel((5, 5))[3] == 0


def test_manual_linescore_keeps_every_inning():
    import manual
    assert manual.INNINGS == sb.LINESCORE_INNINGS
    innings = [str(n) for n in range(4, 19)]
    drawn = manual.build('linescore', manual.take('linescore', {'innings': innings, 'away_runs': ['0'] * 15, 'home_runs': ['1'] * 15, 'away_nick': 'Majors'}))
    assert drawn['innings'] == innings and drawn['home_runs'] == ['1'] * 15


def test_defensive_lineup_graphic(slabs):
    spots = ['cf', 'SS', '1B', 'DH', '3B', 'LF', 'RF', 'C', '2B']
    setup_game(slabs, away={'name': 'London Majors', 'abbr': 'LDN', 'pitcher': {'name': 'Al Arm', 'number': '30'},
                            'lineup': [{'name': f'Away Player{i}', 'number': i, 'position': s} for i, s in enumerate(spots, 1)]})
    look = lambda side='away': preview(slabs, 'defense', side=side)
    g = look()['graphic']
    assert [g[f'f{s}_last'] for s in ('lf', 'cf', 'rf', '3b', 'ss', '2b', '1b', 'c', 'p', 'dh')] == [
        'Player6', 'Player1', 'Player7', 'Player5', 'Player2', 'Player9', 'Player3', 'Player8', 'Arm', 'Player4']
    assert (g['fss_number'], g['fss_position'], g['fp_position'], g['team']) == ('2', 'SS', 'P', 'London Majors')
    assert look('home')['graphic']['team'] == 'Barnstormers'
    # It is who is in the field now, not who started
    play(slabs, 'change-inning')
    play(slabs, 'change-inning')
    sb.game_state['away']['lineup'][0]['name'] = 'Late Sub'
    now = look()['graphic']
    assert now['fcf_last'] == 'Sub' and now['key'] != g['key']
    assert {'Away defensive lineup', 'Home defensive lineup'} <= {p['name'] for p in slabs.get('/api/graphics').get_json()['presets']}


def test_head_coach_graphic(slabs, monkeypatch):
    found = {}
    monkeypatch.setattr(sb.people, 'COACHES', {})
    monkeypatch.setattr(sb.people, 'manager', lambda team, season: found.get(team, ''))
    monkeypatch.setattr(sb, 'team_record', lambda name: '14-33' if name == 'Barnstormers' else '')
    setup_game(slabs, home={'name': 'Barnstormers'}, away={'name': 'London Majors'})
    year = int(sb.season_year(sb.SUPABASE_SEASON))
    look = lambda side='home', **slab: preview(slabs, 'coach', side=side, **slab)
    save = lambda **c: slabs.post('/api/graphics/coach', json={'side': 'home', **c})
    assert 'Type the name' in look()['why']
    found['Barnstormers'] = 'Listed Manager'
    assert look()['graphic']['last_name'] == 'Manager' and look()['graphic']['line2'] == 'THIS SEASON: 14-33 (.298)'
    assert save(name='Pat Skipper', since=str(year - 3), record='52 - 40').get_json()['coaches']['home']['record'] == '52-40'
    g = look()['graphic']
    assert (g['first_name'], g['last_name'], g['line1'], g['line2']) == ('Pat', 'Skipper', '4th SEASON AS BARNSTORMERS HEAD COACH', 'ALL-TIME: 66-73 (.475)')
    assert look(text={'role': 'Manager'})['graphic']['line1'].endswith('BARNSTORMERS MANAGER')
    assert save(name='Pat', record='lots').status_code == 400 and save(name='Pat', since='4').status_code == 400
    # The other team has its own, and a record typed before seasons that aren't known is not added to
    assert 'London Majors' in look('away')['why']
    sb.slabs.coach('Barnstormers', {'name': 'Pat Skipper', 'since': year - 3, 'record': '52-40', 'year': 2020})
    assert look()['graphic']['line2'] == 'THIS SEASON: 14-33 (.298)'
    import graphics
    assert graphics.Presets(sb.slabs.path).coach('Barnstormers')['name'] == 'Pat Skipper'


def test_specialty_bar(slabs):
    setup_game(slabs)
    assert preview(slabs, 'bar', side='home')['why'] == 'Type the headline'
    ours = preview(slabs, 'bar', side='home', text={'headline': 'Best offence in the CBL'})['graphic']
    assert ours['headline'] == 'Best offence in the CBL' and ours['team'] == 'Barnstormers' and not ours['league']
    assert preview(slabs, 'bar', side='league', text={'headline': 'x'})['graphic']['league']


def test_sponsor_bumper(slabs, monkeypatch):
    setup_game(slabs, home={'name': 'Barnstormers'}, away={'name': 'London Majors'})
    assert preview(slabs, 'bumper')['why'] == 'Choose a sponsor slot with a logo in it'
    monkeypatch.setattr(sb, 'sponsor_picture', lambda slab: 'logo.png')
    g = preview(slabs, 'bumper')['graphic']
    assert (g['sponsor'], g['colour']) == ('logo.png', sb.on_air_colour('Barnstormers'))
    # The inning's sponsor changes with the inning, and says so when there isn't one
    monkeypatch.setattr(sb, 'sponsor_picture', lambda slab: {1: 'first.png', 2: 'second.png'}.get(sb.game_state['inning'], '') if slab['sponsor'] == 'inning' else '')
    look = lambda inning: (sb.game_state.update(inning=inning), preview(slabs, 'bumper', sponsor='inning'))[1]
    first, second = look(1)['graphic'], look(2)['graphic']
    assert (first['sponsor'], second['sponsor']) == ('first.png', 'second.png') and first['key'] != second['key']
    assert look(3)['why'] == 'There is no sponsor logo for the 3rd inning yet' and look(11)['why'] == 'There is no sponsor logo for extra innings yet'
    # The edges are the second colour, or a lighter first one when the second is just as dark
    looks = {'Bright': ('#890000', '#cf9b2f'), 'Dark': ('#000825', '#000838'), 'None': ('#000000', '')}
    monkeypatch.setattr(sb, 'get_team_assets', lambda name: dict(zip(('primary', 'secondary'), looks[name])))
    assert [sb.edge_colour(n) for n in looks] == ['#cf9b2f', '#616678', '#616161']


def test_network_logo(slabs):
    look = lambda **slab: preview(slabs, **slab)['graphic']['network_logo']
    logo = look(design='matchup')
    with slabs.get(logo) as file:
        assert file.status_code == 200
    assert look(design='soon') == look(design='soon', source='delay') == logo
    assert look(design='matchup', text={'title': 'Championship Final'}) == ''


def test_inning_sponsor_reminder(slabs, monkeypatch):
    import graphics
    logos = {1: 'first.png', 2: 'second.png', 4: 'fourth.png', 5: 'fifth.png'}
    monkeypatch.setattr(sb, 'sponsor_picture', lambda slab: logos.get(sb.game_state['inning'], '') if slab['sponsor'] == 'inning' else 'other.png')
    now = [1000.0]
    monkeypatch.setattr(sb.time, 'time', lambda: now[0])
    def at(inning, top, outs=0):
        sb.game_state.update(inning=inning, top_inning=top, outs=outs)
        return (slabs.get('/api/state').get_json()['inning_sponsor_due'] or {}).get('name')
    def wait(seconds):
        now[0] += seconds
        on_air(slabs)
    answer = lambda inning, show: slabs.post('/api/inning-sponsor/answer', json={'inning': inning, 'show': show}).get_json()
    # From the third out in the top half, only where there is a sponsor
    assert at(1, True, 2) is None and at(1, True, 3) == '1st' and at(1, False) == '1st' and at(3, False) is None
    # Another sponsor's bumper doesn't count, and a slip of a second doesn't either
    slabs.post('/api/graphics/live', json={'slab': {'design': 'bumper', 'sponsor': 'commentary'}})
    slabs.get('/api/slab/show'), wait(0), wait(10)
    assert at(1, False) == '1st'
    assert answer(1, True)['success'] and on_air(slabs)['on'] and on_air(slabs)['graphic']['sponsor'] == 'first.png'
    assert at(1, False) is None                    # up right now
    wait(1), slabs.get('/api/slab/hide')
    assert at(1, False) == '1st'
    answer(1, True), wait(0), wait(5), slabs.get('/api/slab/hide')
    assert at(1, False) is None
    # Run early in the inning, it never asks. Skipped, it stays quiet, also after an undo and a restart
    at(2, True), slabs.post('/api/graphics/live', json={'slab': {'design': 'bumper', 'sponsor': 'inning'}})
    slabs.get('/api/slab/show'), wait(0), wait(5), slabs.get('/api/slab/hide')
    assert at(2, True, 3) is None and at(4, True, 3) == '4th'
    assert not answer(5, False)['success'] and answer(4, False)['success'] and at(4, False) is None
    assert graphics.Presets(sb.slabs.path).innings_done() == {1, 2, 4}
    # A saved preset is the one that goes up, on its own screen
    slabs.post('/api/graphics/presets', json={'name': 'Inning', 'slab': {'design': 'bumper', 'sponsor': 'inning', 'screen': 2}})
    assert at(5, False) == '5th' and answer(5, True)['success'] and sb.slabs.on_air == {2}
    # Next game starts over
    play(slabs, 'reset')
    assert sb.slabs.innings_done() == set()


def test_standings_graphic(slabs, monkeypatch):
    setup_game(slabs, home={'name': 'Barnstormers'}, away={'name': 'London Majors'})
    monkeypatch.setattr(sb.league, 'refresh', lambda season: None)
    monkeypatch.setattr(sb.league, '_standings', (sb.SUPABASE_SEASON, []))
    assert 'no' in preview(slabs, 'standings')['why']
    monkeypatch.setattr(sb.league, '_standings', (sb.SUPABASE_SEASON, [
        {'rank': 1, 'teamName': 'London Majors', 'wins': 31, 'losses': 17, 'pct': .646, 'gamesBack': 0, 'last10': '6-4', 'streak': 'W6'},
        {'rank': 2, 'teamName': 'Barrie Baycats', 'wins': 27, 'losses': 21, 'pct': .5625, 'gamesBack': 4.5, 'last10': '5-5', 'streak': 'L1'}]))
    g = preview(slabs, 'standings')['graphic']
    first, second = g['rows']
    assert (first['rank'], first['record'], first['pct'], first['back'], first['away'], first['home']) == ('1.', '31-17', '.646', '-', True, False)
    assert (second['back'], second['streak'], second['away']) == ('4.5', 'L1', False) and g['title'] == 'CBL Standings'
    # Last season's
    monkeypatch.setattr(sb.league, '_teams', {sb.LAST_SEASON: {'B': {'rank': 2, 'teamName': 'B'}, 'A': {'rank': 1, 'teamName': 'A'}}})
    assert [r['rank'] for r in preview(slabs, 'standings', source='last_season')['graphic']['rows']] == ['1.', '2.']


def test_the_standings_show_who_is_in(slabs, monkeypatch):
    setup_game(slabs)
    monkeypatch.setattr(sb.league, 'refresh', lambda season: None)
    names = [n for n, _ in sb.CBL_TEAM_NAMES.values()]
    table = lambda each, clinched: [{'rank': i + 1, 'teamId': sb._norm_team_id(n), 'teamName': n, 'wins': each - i, 'losses': i, 'clinchedPlayoffBerth': i < clinched} for i, n in enumerate(names)]
    monkeypatch.setattr(sb.league, '_teams', {sb.LAST_SEASON: {t['teamId']: t for t in table(48, 5)}})
    ask = lambda **over: (lambda g: ([r['name'] for r in g['rows'] if r['cut']], [r['name'] for r in g['rows'] if r['name'].endswith(' ★')], g['heading']))(preview(slabs, 'standings', **over)['graphic'])
    now = lambda each, clinched: monkeypatch.setattr(sb.league, '_standings', (sb.SUPABASE_SEASON, table(each, clinched)))
    now(29, 0)
    assert ask()[:2] == ([], []) and '★' not in ask()[2]                    # too early to say
    now(30, 0)
    assert ask()[:2] == ([names[5]], [])                                     # six from 2027
    now(40, 2)
    assert ask()[1] == [n + ' ★' for n in names[:2]] and ask()[2].endswith('★ Clinched playoffs')
    assert ask(source='last_season')[0] == [names[4] + ' ★']                 # five made it in 2026


def test_torontos_logo_for_dark_backgrounds(slabs, monkeypatch):
    usual, ours = 'https://x.test/leaf.png', os.path.join(sb.LOGOS, 'TORONTOMAPLELEAFS.png')
    cbl = {'teamName': 'Toronto Maple Leafs', 'logo': usual, 'logoDark': usual, 'coverImage': '', 'primary': '#003e6d', 'secondary': '#000838'}
    monkeypatch.setattr(sb, '_team_assets', {'TORONTOMAPLELEAFS': cbl})
    monkeypatch.setattr(sb, 'circle_logo', lambda team, source='': source or 'usual')
    assert os.path.isfile(ours) and sb.bug_logo('Toronto Maple Leafs') == ours             # the CBL has the same one for both
    shown = next(f for f in sb.supplied_files({'name': 'Toronto Maple Leafs', 'assets': []}) if f['kind'] == 'logo_alt')
    assert slabs.get(shown['url']).mimetype == 'image/png'
    cbl['logoDark'] = 'https://x.test/white.png'
    assert sb.bug_logo('Toronto Maple Leafs') == 'https://x.test/white.png'                # until it has its own


def test_every_look_has_the_star(slabs):
    """The looks' own letters have no star, and a computer without one would show an empty box."""
    assert slabs.get('/fonts/star.woff2').status_code == 200
    for page in ('onair.html', *(f'looks/{look}/onair.html' for look in ('league', 'league2', 'majors', 'cable14'))):
        with open(os.path.join(os.path.dirname(sb.__file__), page), encoding='utf-8') as f:
            text = f.read()
        assert '/fonts/star.woff2' in text and 'Star,' in text and "'CK'" in text, page


def test_another_game_going_final(slabs, monkeypatch):
    import league
    game = lambda away, home, a, h, status: {'away': away, 'home': home, 'away_score': a, 'home_score': h, 'status': status, 'start': '7:05 PM'}
    setup_game(slabs)
    monkeypatch.setattr(sb, '_finals', {})
    slabs.post('/api/scorebug/show')
    tonight = [game('Barrie Baycats', 'Guelph Royals', 5, 3, 'Top 9th'), game('Welland Jackfish', 'Hamilton Cardinals', 1, 2, 'Final')]
    monkeypatch.setattr(league, 'games', lambda: tonight)
    asked = lambda: json.loads(slabs.get('/api/state').data)['other_final']
    assert asked() is None                                                  # one was over before this began
    tonight[0] = game('Barrie Baycats', 'Guelph Royals', 5, 6, 'Final/10')
    first = asked()
    assert first['text'] == 'Final/10: Royals 6, Baycats 5' and json.loads(slabs.get('/api/graphics').data)['other_final'] == first
    # Not while the scorebug is off, or with the reminder turned off
    slabs.post('/api/scorebug/hide')
    assert asked() is None and 'hidden' in slabs.post('/api/scorebug/final', json={'id': first['id'], 'show': True}).get_json()['error']
    slabs.post('/api/scorebug/show'), slabs.post('/api/scorebug/settings', json={'finals': False})
    assert asked() is None
    slabs.post('/api/scorebug/settings', json={'finals': True})
    assert asked() == first and slabs.post('/api/scorebug/final', json={'id': first['id'], 'show': True}).get_json()['success']
    out = slabs.get('/api/scorebug').get_json()['scores']
    assert [(c['status'], c['away']['runs'], c['home']['runs']) for c in out['games']] == [('Final/10', 5, 6)] and out['seconds'] == sb.FINAL_SECONDS
    assert asked() is None
    # Skipped, or left for ten minutes
    for answer in (True, False):
        sb._finals.clear()
        tonight[0] = game('Barrie Baycats', 'Guelph Royals', 5, 3, 'Bot 9th')
        assert asked() is None
        tonight[0] = game('Barrie Baycats', 'Guelph Royals', 5, 3, 'Final')
        found = asked()
        if answer:
            slabs.post('/api/scorebug/final', json={'id': found['id'], 'show': False})
        else:
            sb._finals[found['id']] -= sb.ASK_SECONDS + 1
        assert asked() is None


def test_defensive_lineup_goes_off_by_itself(slabs, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(sb.time, 'monotonic', lambda: clock[0])
    spots = ['CF', 'LF', 'RF', '1B', '2B', '3B', 'SS', 'C', 'DH']
    setup_game(slabs, home={'name': 'Barnstormers', 'pitcher': {'name': 'Al Arm'}, 'lineup': [{'name': f'Home Player{i}', 'position': s} for i, s in enumerate(spots)]})
    show = lambda: (sb.slabs.show(slab={'design': 'defense', 'side': 'home'}), sb.slabs.on_air.add(1))
    up = lambda after: (clock.__setitem__(0, clock[0] + after), slabs.get('/api/onair').get_json()['on'])[1]
    show()
    assert up(0) and up(24) and not up(1)
    show()                                                              # from the start again
    assert up(1) and up(24) and not up(1)
    # Taken off halfway, it starts over next time
    show()
    assert up(0) and up(12)
    sb.slabs.on_air.discard(1)
    assert not up(1)
    show()
    assert up(0) and up(20) and not up(5)
    # Nothing else goes off by itself
    sb.slabs.show(slab={'design': 'bar', 'side': 'home', 'text': {'headline': 'Hi'}})
    sb.slabs.on_air.add(1)
    assert up(0) and up(500)
    assert f'const EACH_GROUP = {sb.DEFENSE_SECONDS * 1000};' in open('onair.html', encoding='utf-8').read()


def test_clock_times():
    assert [sb.clock_time(t) for t in ('7:05 PM', '7:05', '19:05', '7pm', '12:30 pm', '12:30 a.m.', '11:00', '1:05')] == ['19:05', '19:05', '19:05', '19:00', '12:30', '00:30', '11:00', '13:05']
    assert not any(sb.clock_time(t) for t in ('', '7', 'soon', '25:00', '13 pm', '7:75'))


def test_starting_soon_and_rain_delay(slabs, monkeypatch):
    from datetime import datetime, timedelta
    setup_game(slabs)
    now = datetime.now().astimezone()
    first = {'at': now + timedelta(minutes=30)}
    monkeypatch.setattr(sb.weather, 'first_pitch_time', lambda text, now=None: first['at'] if text else None)
    look = lambda **over: preview(slabs, 'soon', **over)
    g = look()['graphic']                                               # no first pitch in Game setup
    assert (g['title'], g['big'], g['caption']) == ('Starting Soon', 'Moments Away', '') and 'until' not in g and g['cover']
    sb.setup_state()['first_pitch'] = '19:05'
    g = look()['graphic']
    assert g['until'] == first['at'].timestamp() and g['caption'] == 'First Pitch in'
    assert look(text={'time': '6:45 PM'})['graphic']['caption'] == 'Starting in'
    assert look(text={'time': 'later'})['why'] == 'Type the time like 7:05 PM'
    first['at'] = now + timedelta(hours=9)                              # too far off to count
    g = look(behind='camera')['graphic']
    assert 'until' not in g and g['caption'] == 'First Pitch' and re.fullmatch(r'\d+:\d\d [AP]M', g['big']) and not g['cover']
    # A delay before the game, then during it
    delay = lambda **text: look(source='delay', text=text)['graphic']
    assert (delay()['title'], delay()['big']) == ('Rain Delay', 'Stand By')
    assert delay(time='8:15 PM')['caption'] == 'New start time'
    slabs.post('/api/hit', json={'type': 'hr'})
    g = delay()
    assert (g['big'], g['caption'], g['note']) == ('1 - 0', 'Top of the 1st', 'Play will resume as soon as possible') and 'until' not in g
    assert delay(time='8:15 PM')['note'].startswith('Expected back at ')
    # The clock runs on a typed graphic too
    first['at'] = now + timedelta(minutes=5)
    typed = preview(slabs, 'soon', manual={'title': 'Doors Open', 'time': '7:05 PM'})['graphic']
    assert typed['until'] and typed['title'] == 'Doors Open'


def test_interview_and_keys(slabs):
    setup_game(slabs)
    assert preview(slabs, 'guest')['why'] == 'Type the name'
    g = preview(slabs, 'guest', side='league', text={'name': 'Pat Guest', 'line2': 'Anthem singer'})['graphic']
    assert (g['first_name'], g['last_name'], g['line1'], g['line2'], g['league']) == ('Pat', 'Guest', 'Anthem singer', '', True)
    assert preview(slabs, 'keys')['why'] == 'Type at least one key for a team'
    g = preview(slabs, 'keys', text={'home2': 'Throw strikes'})['graphic']
    assert (g['home1'], g['home2'], g['away1']) == ('Throw strikes', '', '')


def test_compared_to_the_cbl(slabs, monkeypatch):
    def bat(name, ab, h, hr, obp, team='LONDONMAJORS', gp=10):
        return {'fullName': name, 'teamId': team, 'teamName': 'London Majors', 'season_gp': gp, 'season_ab': ab, 'season_h': h, 'season_hr': hr, 'season_obp': obp, 'season_avg': f'{h / ab:.3f}'[1:],
                'season_slg': f'{(h + 3 * hr) / ab:.3f}'.lstrip('0'), 'season_ops': '.900', **dict.fromkeys(('season_bb', 'season_hbp', 'season_2b', 'season_3b', 'season_rbi', 'season_runs', 'season_sb'), 0)}
    bats = [bat('A One', 40, 16, 6, '.400'), bat('B Two', 40, 8, 2, '.200'), bat('C Three', 20, 1, 0, '.050')]                     # C Three doesn't have enough to count
    arm = lambda name, era, ip, k: {'fullName': name, 'teamId': 'LONDONMAJORS', 'teamName': 'London Majors', 'season_era': era, 'season_whip': 1.0, 'season_ip': ip, 'season_k': k, 'season_bb': 4, 'season_w': 2}
    arms = [arm('P One', 2.0, '30.0', 20), arm('P Two', 5.0, '10.0', 10), arm('P Three', 9.0, '0.2', 1)]
    setup_game(slabs)
    monkeypatch.setattr(sb, '_batting_season_loaded', False)
    one = {'design': 'average', 'type': 'player', 'team': 'London Majors', 'name': 'A One', 'role': 'bat'}
    assert shown(slabs, **one)['why']
    monkeypatch.setattr(sb, '_batting_season_loaded', True)
    monkeypatch.setattr(sb, '_pitching_season_cache_loaded', True)
    monkeypatch.setattr(sb, '_batting_cache_full', {p['fullName'].lower(): p for p in bats})
    monkeypatch.setattr(sb, '_pitching_season_cache_full', {p['fullName'].lower(): p for p in arms})
    usual = {k: v[1] for k, v in sb.cbl_average('bat', 'season').items()}
    assert (usual['AVG'], usual['OBP'], usual['SLG'], usual['HR']) == ('.250', '.250', '.490', '4.0')
    usual = {k: v[1] for k, v in sb.cbl_average('pitch', 'season').items()}
    assert (usual['ERA'], usual['K'], usual['IP']) == ('2.85', '15.0', '20.0')
    # The slab: what is picked, and better than average picked out
    line = lambda *stats, source='season': [{'kind': 'stats', 'source': source, 'stats': list(stats)}]
    g = shown(slabs, **one, lines=line('AVG', 'HR'))['graphic']
    assert [(r['cat'], r['name'], r['num'], r['best']) for r in g['rows']] == [('AVG', 'CBL .250', '.400', True), ('HR', 'CBL 4.0', '6', True)] and g['head2'] == 'One'
    g = shown(slabs, **{**one, 'name': 'P Two', 'role': 'pitch'}, lines=line('ERA'))['graphic']
    assert [(r['num'], r['best']) for r in g['rows']] == [('5.00', False)]                    # a higher ERA is worse
    assert len(shown(slabs, **one)['graphic']['rows']) == 5
    for bad in (line('AVG', source='career'), line('G')):
        assert not slabs.post('/api/graphics/preview', json={'slab': {**one, 'lines': bad}}).get_json()['success']
    # The full screen: one player, or two with the average between them
    pair = lambda *names: shown(slabs, design='versus', show='players', people=[{'team': 'London Majors', 'name': n} for n in names])
    g = pair('A One')['graphic']
    assert (g['away_last'], g['home_last']) == ('One', 'Average') and {r['label']: (r['away'], r['home'], r['away_best'], r['avg']) for r in g['rows']}['Batting Average'] == ('.400', '.250', True, '')
    g = pair('A One', 'B Two')['graphic']
    assert g['home_last'] == 'Two' and {r['label']: (r['home'], r['avg'], r['home_best']) for r in g['rows']}['Home Runs'] == ('2', '4.0', False)
    assert pair('P One')['graphic']['rows'][0]['label'] == 'ERA' and 'two batters' in pair('A One', 'P One')['why']
    assert not slabs.post('/api/graphics/preview', json={'slab': {'design': 'versus', 'show': 'players'}}).get_json()['success']
    # A team's best in each
    for p, hr in zip(bats, (6, 6, 0)):
        p['season_hr'] = hr
    g = shown(slabs, design='teamleaders', side='away')['graphic']
    assert [(r['cat'], r['name'], r['num']) for r in g['rows']] == [('AVG', 'A One', '.400'), ('HR', 'A One +1', '6')]
    assert [r['cat'] for r in shown(slabs, design='teamleaders', side='away', stat='pitch')['graphic']['rows']] == ['ERA', 'W', 'K', 'IP']
    assert 'no' in shown(slabs, design='teamleaders', side='home')['why']


def test_teams_compared_to_the_cbl(slabs, monkeypatch):
    setup_game(slabs)
    lines = {'London Majors': {'Record': '30-10', 'Runs': 240, 'AVG': '.300', 'ERA': '4.00'}, 'Barnstormers': {'Record': '10-30', 'Runs': 160, 'AVG': '.250', 'ERA': '6.00'}, 'Third': {'Record': '20-20', 'Runs': 80, 'AVG': '.260', 'ERA': '5.00'}}
    monkeypatch.setattr(sb, 'team_stat_line', lambda name, source: dict(next(v for k, v in lines.items() if k in name)))
    monkeypatch.setattr(sb.league, 'table', lambda season, finished=False: [{'teamName': n} for n in lines])
    rows = lambda **kw: {r['label']: (r['away'], r['home'], r['avg'], r['away_best'] - r['home_best']) for r in preview(slabs, 'versus', **kw)['graphic']['rows']}
    assert rows()['ERA'] == ('4.00', '6.00', '', 1)
    assert rows(show='average') == {'Record': ('30-10', '10-30', '', 1), 'Runs per Game': ('6.0', '4.0', '4.0', 1), 'Batting Average': ('.300', '.250', '.270', 1), 'ERA': ('4.00', '6.00', '5.00', 1)}
    assert rows(show='home') == {'Runs per Game': ('4.0', '4.0', '', 0), 'Batting Average': ('.250', '.270', '', 0), 'ERA': ('6.00', '5.00', '', 0)}


def test_team_comparison(slabs, monkeypatch):
    setup_game(slabs)
    lines = {'London Majors': {'Record': '31-17', 'Last 10': '4-6', 'Runs': 240, 'AVG': '.281', 'HR': 20, 'ERA': '4.10'},
             'Barnstormers': {'Record': '14-33', 'Last 10': '6-4', 'Runs': 188, 'AVG': '.281', 'HR': 34, 'ERA': '5.02'}}
    monkeypatch.setattr(sb, 'team_stat_line', lambda name, source: dict(next(v for k, v in lines.items() if k in name)))
    rows = {r['label']: (r['away'], r['home'], r['away_best'] - r['home_best']) for r in preview(slabs, 'versus')['graphic']['rows']}
    assert rows == {'Record': ('31-17', '14-33', 1), 'Last 10': ('4-6', '6-4', -1), 'Runs per Game': ('5.0', '4.0', 1), 'Batting Average': ('.281', '.281', 0),
                    'Home Runs': ('20', '34', -1), 'ERA': ('4.10', '5.02', 1)}
    monkeypatch.setattr(sb, 'team_stat_line', lambda name, source: {})
    assert 'no' in preview(slabs, 'versus')['why']


def test_a_first_game_has_no_count_of_games(slabs):
    setup_game(slabs)
    sb.game_state['away']['lineup'][0].update(plate_appearances=1, at_bats=1, hits=1)
    tab = lambda: shown(slabs, design='stats', type='player', name='@batter', role='bat', lines=[{'kind': 'stats', 'source': 'season', 'stats': ['AVG']}])['graphic']['tab']
    assert tab() == sb.source_titles()['season']            # where it said "(- Games)"
    sb.game_state['away']['lineup'][0].update(season_gp=1, season_ab=4)
    assert tab() == sb.source_titles()['season'] + ' (1 Game)'


def test_last_season_stands_in_until_this_one_has_enough(slabs, monkeypatch):
    setup_game(slabs)
    now, last = (sb.season_year(s) for s in (sb.SUPABASE_SEASON, sb.LAST_SEASON))
    this, met = {'games': 0}, []
    clubs = {sb._match_team(sb.game_state[s]['name'], sb.CBL_TEAM_NAMES) or sb._norm_team_id(sb.game_state[s]['name']): sb.game_state[s]['name'] for s in ('away', 'home')}
    table = lambda wins, losses: [{'teamId': k, 'teamName': n, 'rank': 1, 'wins': wins, 'losses': losses, 'batting': {'battingAvg': .3}} for k, n in clubs.items()]
    old = table(30, 18)
    monkeypatch.setattr(sb.league, 'refresh', lambda season: None)
    monkeypatch.setattr(sb.league, '_standings', (sb.SUPABASE_SEASON, []))
    monkeypatch.setattr(sb.league, 'team', lambda season, tid, finished=False: next((t for t in (old if season == sb.LAST_SEASON else table(this['games'], 0)) if t['teamId'] == tid), {}))
    monkeypatch.setattr(sb.league, 'table', lambda season, finished=False: old if finished else sb.league._standings[1])
    monkeypatch.setattr(sb.people, 'meetings', lambda year, *names: met)
    def games(n):
        this['games'] = n
        monkeypatch.setattr(sb.league, '_standings', (sb.SUPABASE_SEASON, table(n, 0)))
    year = lambda design='versus', **kw: preview(slabs, design, **kw)['graphic']['heading'][:4]
    team = lambda: preview(slabs, 'slab', type='team', team='@home', lines=[{'kind': 'stats', 'source': 'season', 'stats': ['Record']}])['graphic']
    assert (year(), year('standings'), team()['tab'][:4], team()['rows'][0]['value']) == (last, last, last, '30-18')      # before opening day
    met = [{'away_team_name': clubs[min(clubs)]}]
    games(1)
    assert (year(), year('standings'), team()['rows'][0]['value']) == (last, now, '1-0')
    assert (year(source='this_season'), year(source='last_season')) == (now, last)
    games(sb.ENOUGH_GAMES)
    assert (year(), year(show='home')) == (now, now)
    games(30)
    met = []                                    # they have still to play each other, however late it is
    assert (year(), year(show='average'), year(show='home'), year('standings')) == (last, last, now, now)
    met = None                                  # the CBL has not said
    assert year() == now
    met = []
    old.pop()                                   # a team that was not in the league last season
    assert year() == now
    monkeypatch.setattr(sb.league, '_standings', (None, []))
    assert sb.games_so_far() is None and not sb.too_early(5)


def test_last_season_stands_in_for_players(slabs, monkeypatch):
    setup_game(slabs)
    monkeypatch.setattr(sb, 'season_stats', lambda kind, wait=0: True)
    before = {'New': 0, 'Regular': 300}
    monkeypatch.setattr(sb, 'last_season_stats', lambda name: {'season_ab': before.get(name, 0)})
    little = lambda name, ab, least: sb.little_yet({'name': name, 'season_ab': ab}, 'bat', least)
    assert little('Regular', 0, 1) and not little('Regular', 1, 1) and little('Regular', 14, 15) and not little('Regular', 15, 15)
    assert not little('New', 0, 15)             # nothing better to show
    monkeypatch.setattr(sb, 'season_stats', lambda kind, wait=0: False)
    assert not little('Regular', 0, 15)         # this season's have not come in, which is not the same as none
    slab = {'design': 'leaders', 'source': 'season', 'of': 'league', 'stat': 'HR'}
    monkeypatch.setattr(sb, 'too_early', lambda least, *teams: True)
    assert sb.right_season(slab)['source'] == 'last_season' and sb.right_season({**slab, 'source': 'this_season'})['source'] == 'season'


def test_opening_day_with_a_starter_new_to_the_cbl(slabs, monkeypatch):
    """The other one's numbers from last season, where the board had a dash on every line."""
    setup_game(slabs)
    season = lambda ip, era: {'season_ip': ip, 'season_era': era}
    last, arms = {'Al Arm': season('40.0', 3)}, {side: sb.game_state[side]['pitchers'][0] for side in ('away', 'home')}
    monkeypatch.setattr(sb, 'season_stats', lambda kind, wait=0: True)
    monkeypatch.setattr(sb, 'last_season_pitching', lambda name: last.get(name))
    def board():
        g = preview(slabs, 'pitchers')['graphic']
        return g['note'][:4], g['rows'][0]['away'], g['rows'][0]['home']
    was, now = (sb.season_year(s) for s in (sb.LAST_SEASON, sb.SUPABASE_SEASON))
    assert board() == (was, '3.00', sb.NO_STAT)
    arms['home'].update(season('20.0', 4.5))                # one of them has this season to show
    assert board() == (now, sb.NO_STAT, '4.50')
    last['Bo Bullpen'] = season('60.0', 5)                  # and with both here last season, that is the fair one
    assert board() == (was, '3.00', '5.00')
    arms['away'].update(season('15.0', 2))
    assert board() == (now, '2.00', '4.50')
    last.clear()
    for p in arms.values():
        p.update(season('0.0', 0))
    assert board()[0] == now                                # nobody has any: this season's, not a year neither played


def test_scorebug_milestones(slabs, monkeypatch):
    monkeypatch.setattr(sb, '_after_this_play', lambda check: check())
    monkeypatch.setattr(sb, '_franchise_records_broken', set())
    setup_game(slabs)
    mark = lambda: slabs.get('/api/scorebug').get_json()['milestone']
    away, home = sb.game_state['away'], sb.game_state['home']
    assert mark() is None
    # A strikeout belongs to the pitcher's side, and a small season one doesn't play
    home['pitchers'][0].update(career_k=99, season_k=0, career_k_loaded=True)
    play(slabs, 'strikeout')
    waiting = lambda: slabs.get('/api/state').get_json()['milestone_waiting']
    answer = lambda play=True: slabs.post('/api/milestone/answer', json={'at': waiting()['at'], 'play': play}).get_json()
    assert mark() is None and waiting()['text'] == 'Bo Bullpen - Career Strikeout #100'         # nothing plays until it is told to
    slabs.post('/api/scorebug/hide')
    assert not answer()['success'] and not waiting()['on']
    slabs.post('/api/scorebug/show')
    assert answer()['success'] and waiting() is None
    m = mark()
    assert (m['side'], m['name'], m['count'], m['label'], m['fresh']) == ('home', 'Bo Bullpen', 100, 'Career Strikeouts', True)
    play(slabs, 'undo')
    assert mark() is None
    away, home = sb.game_state['away'], sb.game_state['home']           # undo brings back a copy
    sb.check_milestone(home['lineup'][0], 'season_sb', 3)
    assert sb.game_state['last_milestone']['label'] == '3rd Stolen Base this Season' and mark() is None and waiting() is None
    # One play can bring three: the record wins
    batter = home['lineup'][0]
    batter.update(career_loaded=True, career_hr=33, season_hr=16, season_rbi=24)
    sb.game_state['top_inning'] = False
    home['current_batter_index'] = 0
    slabs.post('/api/hit', json={'type': 'hr'})
    assert waiting()['record']
    sb.check_milestone(home['lineup'][2], 'season_sb', 3)             # a small one doesn't push it out
    assert answer()['success']
    slabs.post('/api/walk')
    slabs.post('/api/undo')
    assert waiting() is None                                          # and undoing something else doesn't ask again
    away, home = sb.game_state['away'], sb.game_state['home']
    batter = home['lineup'][0]
    m = mark()
    assert (m['side'], m['count'], m['label']) == ('home', 17, 'Single Season Home Run Record')
    # Not again at 18, even after a restart, and never for the other team
    monkeypatch.setattr(sb, '_franchise_records_broken', set())
    assert not sb.check_franchise_record(batter, 'HR', 18, 1)
    assert not sb.check_franchise_record(away['lineup'][0], 'HR', 17, 1)
    ohta = {**batter, 'name': 'Yushin Ohta'}
    home['lineup'][1] = ohta
    assert not sb.check_franchise_record(ohta, 'RBI', 47, 1) and sb.check_franchise_record(ohta, 'RBI', 49, 2)       # the holder can beat their own
    # They are the Barnstormers' records: on another club's own broadcast its players aren't measured against them
    monkeypatch.setattr(sb, '_franchise_records_broken', set())
    was = home['name']
    home['name'] = 'Hamilton Cardinals'
    monkeypatch.setattr(sb, 'club_name', lambda: 'Hamilton Cardinals')
    assert not sb.check_franchise_record(ohta, 'RBI', 49, 2) and not sb.check_franchise_record(batter, 'HR', 17, 1)
    home['name'] = was
    assert not sb.check_franchise_record(ohta, 'RBI', 49, 2)          # nor the Barnstormers', on somebody else's
    assert answer(False)['success'] and waiting() is None and mark() is None
    slabs.post('/api/scorebug/settings', json={'milestones': False})
    assert mark() is None
    slabs.post('/api/scorebug/settings', json={'milestones': True})
    # Set by hand, on the side the player is on
    slabs.post('/api/milestone/set', json={'player_name': 'Away Player3', 'stat_key': 'season_rbi', 'milestone': 7})
    assert (mark()['side'], mark()['label']) == ('away', 'RBI this season')
    slabs.post('/api/milestone/clear')
    assert mark() is None


@pytest.fixture
def rehearsal(slabs, tmp_path, monkeypatch):
    """Rosters for two teams, and no background thread: the test asks for each box score itself."""
    spots = ['C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF', 'DH', 'OF', 'IF', 'P']
    def team(tag):
        return [{'fullName': f'{tag}{chr(65 + i)} Hitter{tag}{chr(65 + i)}', 'position': p, 'season_ab': 100 - i, 'season_h': 30, 'season_hr': 4} for i, p in enumerate(spots)]
    def arms(tag):
        return [{'fullName': f'{tag}{chr(65 + i)} Arm{tag}{chr(65 + i)}', 'season_gs': 9 - i, 'season_games': 9} for i in range(6)]
    for name, value in (('_batting_season_loaded', True), ('_pitching_season_cache_loaded', True), ('_batting_cache_full', {}),
                        ('_batting_rosters', {'CHATHAMKENTBARNSTORMERS': team('Q'), 'LONDONMAJORS': team('Z')}),
                        ('_pitching_rosters', {'CHATHAMKENTBARNSTORMERS': arms('Q'), 'LONDONMAJORS': arms('Z')}), ('GAMES_DIR', str(tmp_path)),
                        ('AUTOSAVE_PATH', str(tmp_path / 'current_game')), ('_set_aside', None)):
        monkeypatch.setattr(sb, name, value)
    monkeypatch.setattr(sb.cbl_feed, 'jersey_numbers', lambda team, season: {})
    monkeypatch.setattr(sb, 'start_live', lambda game, label='': sb.live_status.update(enabled=True, game_id=str(game), label=label, first_sync=True, error=''))
    def start(inning=1):
        return play(slabs, 'practice/start', home={'name': 'Chatham-Kent Barnstormers'}, away={'name': 'London Majors'}, inning=inning)
    yield slabs, start
    sb.game_state.pop('practice', None)
    sb.live_disconnect()


def adds_up():
    """Every run, hit and out in the lines matches the scoreboard."""
    g = sb.game_state
    for side, other in (('away', 'home'), ('home', 'away')):
        team, arms = g[side], g[other]['pitchers']
        lines = sb.practice.everyone(team)
        assert sum(p['runs'] for p in lines) == team['score']['R'] == sum(p['runs_allowed'] for p in arms)
        assert sum(p['hits'] for p in lines) == team['score']['H'] == sum(p['hits_allowed'] for p in arms)
        assert sum(p['rbi'] for p in lines) <= team['score']['R']
        for p in lines:
            log = p['game_stats']
            assert p['hits'] <= p['at_bats'] <= p['plate_appearances']
            assert sum(log[r] for r in ('1B', '2B', '3B', 'HR')) == p['hits']
            assert p['plate_appearances'] == sum(v for k, v in log.items() if k != 'SB')


def test_practice_game_starts_late_with_lines_that_add_up(rehearsal):
    client, start = rehearsal
    for inning in (5, 9) * 6:
        assert start(inning)['success']
        g = sb.game_state
        assert (g['inning'], g['top_inning'], g['outs']) == (inning, True, 0)
        adds_up()
        for side in ('away', 'home'):
            assert len(g[side]['inning_runs']) == inning - 1 and sum(g[side]['inning_runs']) == g[side]['score']['R']
            assert sum(p['outs_recorded'] for p in g[side]['pitchers']) == 3 * (inning - 1)
            assert len(g[side]['pitchers']) == (2 if inning == 9 else 1)
            assert len({p['name'] for p in g[side]['lineup']}) == 9 and 'P' not in [p['position'] for p in g[side]['lineup']]
        lead = g['away']['score']['R'] - g['home']['score']['R']
        assert g['record'].get('ahead', '') == ('away' if lead > 0 else 'home' if lead < 0 else '')
    assert client.get('/api/state').get_json()['practice'] is True


def test_practice_makes_up_what_each_batter_did(rehearsal):
    client, start = rehearsal
    start()
    g = sb.game_state
    def bat(i):
        sb.live_sync()
        return g['away']['lineup'][i]
    # A ball in play for an out, then one that is safe and goes to second
    play(client, 'in-play', out=True), play(client, 'next-batter')
    p = bat(0)
    assert p['at_bats'] == p['plate_appearances'] == 1 and p['hits'] == 0 and p['game_stats']['K'] == 0
    play(client, 'in-play'), play(client, 'move-runner', **{'from': 'first', 'to': 'second'}), play(client, 'next-batter')
    assert bat(1)['game_stats']['2B'] == 1 and g['away']['score']['H'] == 1
    # The next one drives them in
    play(client, 'in-play'), play(client, 'move-runner', **{'from': 'second', 'to': 'scores'}), play(client, 'next-batter')
    p = bat(2)
    assert p['hits'] == p['rbi'] == 1 and g['away']['lineup'][1]['runs'] == 1
    adds_up()
    # A result button is left as it was pressed, and undo takes a made-up line back
    for _ in range(3):
        play(client, 'strike')
    play(client, 'next-batter')
    assert bat(3)['game_stats']['K'] == 1 and bat(3)['plate_appearances'] == 1
    play(client, 'in-play', out=True), play(client, 'change-inning')
    assert bat(4)['at_bats'] == 1 and g['top_inning'] is False
    play(client, 'undo')
    assert bat(4)['plate_appearances'] == 0
    # That went back to before the ball in play. Ending the half by hand still makes it an out
    play(client, 'change-inning'), sb.live_sync()
    assert g['away']['lineup'][4]['at_bats'] == 1 and g['away']['lineup'][4]['hits'] == 0
    adds_up()
    # Runs put up with the +1 run button still belong to somebody
    play(client, 'team-score', team='home', stat='R', delta=2), play(client, 'next-batter'), sb.live_sync()
    adds_up()
    assert sb.live_status['error'] == ''


def test_practice_has_other_games_around_it(rehearsal, monkeypatch):
    import league, practice
    slabs, start = rehearsal
    real = {'away': 'Barrie Baycats', 'home': 'Guelph Royals', 'away_score': 1, 'home_score': 0, 'status': 'Top 2nd', 'start': '7:05 PM'}
    monkeypatch.setattr(league, 'games', lambda: [real])
    assert start()['success']
    others = sb.game_state['practice']['others']
    clock = lambda minutes: monkeypatch.setattr(sb.time, 'time', lambda: others['began'] + minutes * 60)
    clock(0)
    first = sb.other_games()
    teams = [g[s] for g in first for s in ('away', 'home')]
    assert len(first) == 3 and len(set(teams)) == 6 and not {'London Majors', 'Chatham-Kent Barnstormers'} & set(teams)
    assert [g['status'].split()[-1] for g in first[:2]] == ['8th', '3rd'] and first[2]['away_score'] == '' and first[2]['status'].endswith('M')
    assert len(sb.other_scores()) == 2 and [r['status'] for r in sb.around_the_league()][:3] == [g['status'] for g in first]
    # Runs only ever go up, and every game ends with a winner
    before = [(0, 0)] * 3
    for minute in range(0, 60):
        clock(minute)
        now = [(g['away_score'] or 0, g['home_score'] or 0) for g in sb.other_games()]
        assert all(a >= c and b >= d for (a, b), (c, d) in zip(now, before))
        before = now
    clock(200)
    assert all(g['status'].startswith('Final') and g['away_score'] != g['home_score'] for g in sb.other_games())
    last = shown(slabs, design='around', source='last')['graphic']
    assert len(last['rows']) == 4 and all(r['status'].startswith('Final') and r['away_won'] != r['home_won'] for r in last['rows'])
    assert all(practice.other_game(seed)[-1][-1][0] >= 9 for seed in range(40))
    sb.end_practice()
    assert sb.todays_games() == [real]                  # and the CBL's own are back


def test_practice_leaves_the_real_game_alone(rehearsal, tmp_path):
    client, start = rehearsal
    setup_game(client, home={'name': 'Barnstormers'}, away={'name': 'Guelph Royals'})
    client.post('/api/graphics/stars', json={'names': ['Somebody'], 'note': ''})
    before = json.loads(json.dumps({k: sb.game_state[k] for k in ('away', 'home', 'inning', 'game_id')}))
    stars, files = sb.slabs.stars(), {p.name: p.read_bytes() for p in tmp_path.iterdir() if 'game' in p.name}
    assert start(9)['success'] and sb.slabs.stars()['names'] == []
    assert not play(client, 'save-game')['success'] and not play(client, 'live/connect', game_id='7')['success']
    play(client, 'team-score', team='home', stat='R', delta=30)
    play(client, 'change-inning')
    assert sb.game_state['game_final']
    sb.auto_save_final(), sb.keep_unfinished()
    now = {p.name: p.read_bytes() for p in tmp_path.iterdir() if 'game' in p.name}
    now.pop('current_game', None), files.pop('current_game', None)
    assert now == files
    play(client, 'practice/end')
    after = {k: sb.game_state[k] for k in before}
    assert after['game_id'] == before['game_id'] and [p['name'] for p in after['home']['lineup']] == [p['name'] for p in before['home']['lineup']]
    assert after['home']['score'] == before['home']['score'] and sb.slabs.stars() == stars and not sb.is_practice()
    # Not during a game, and a new game ends a practice
    play(client, 'ball')
    assert 'under way' in start()['error']
    play(client, 'reset'), start(5), play(client, 'reset')
    assert not sb.is_practice() and sb.game_state['inning'] == 1


def live_night(client):
    setup_game(client)
    sb.live_status.update(enabled=True, first_sync=True, team_hits=True)
    sb.live_apply(box([line(), line('Away Player2')], [line('Bo Bullpen', outs=0)]))
    return sb.game_state, sb.game_state['away']['lineup'], sb.game_state['home']['pitchers'][0]


def test_a_hit_the_cbl_posts_first_counts_once(client):
    g, (first, second, *_), pitcher = live_night(client)
    try:
        # The CBL has the double up before it is pressed here
        sb.live_apply(box([line(ab=1, h=1, **{'2b': 1}), line('Away Player2')], [line('Bo Bullpen', outs=0, h=1)]))
        play(client, 'hit', type='double')
        assert (first['hits'], first['plate_appearances'], first['game_stats']['2B'], g['away']['score']['H']) == (1, 1, 1, 1)
        assert g['bases']['second'] and pitcher['hits_allowed'] == 1 and pitcher['pitch_count'] == 1
        play(client, 'next-batter')
        # A home run: the runs still go on the board, and nobody's line gets them twice
        sb.live_apply(box([line(ab=1, h=1, r=1, **{'2b': 1}), line('Away Player2', ab=1, h=1, hr=1, r=1, rbi=2)], [line('Bo Bullpen', outs=0, h=2, r=2)]))
        play(client, 'hit', type='hr')
        assert g['away']['score'] == {**g['away']['score'], 'R': 2, 'H': 2}
        assert (second['game_stats']['HR'], second['rbi'], second['runs'], first['runs'], pitcher['runs_allowed']) == (1, 2, 1, 1, 2)
        assert g['last_homerun']['season_hr'] == 1
        # Undo and press again: still once
        play(client, 'undo'), play(client, 'hit', type='hr')
        assert sb.game_state['away']['lineup'][1]['game_stats']['HR'] == 1 and sb.game_state['away']['score']['R'] == 2
    finally:
        sb.live_disconnect()


def test_a_late_cbl_line_is_not_taken_for_the_next_at_bat(client):
    g, (first, *_), _ = live_night(client)
    try:
        play(client, 'in-play', out=True)
        for _ in range(9):
            play(client, 'next-batter')
        # His first at-bat only turns up while he bats again
        sb.live_apply(box([line(ab=1)]))
        assert g['away']['current_batter_index'] == 0 and first['at_bats'] == 1
        play(client, 'hit', type='single')
        assert (first['hits'], first['at_bats'], g['away']['score']['H']) == (1, 2, 1)
    finally:
        sb.live_disconnect()


def test_a_hit_the_cbl_rules_an_error_leaves_the_team_total(client):
    g, (first, *_), _ = live_night(client)
    try:
        play(client, 'hit', type='single')
        assert g['away']['score']['H'] == 1
        sb.live_apply(box([line(ab=0)]))                    # not posted yet, so it stays
        assert g['away']['score']['H'] == 1
        sb.live_apply(box([line(ab=1)]))
        assert first['hits'] == 0 and g['away']['score']['H'] == 0
        play(client, 'team-score', team='away', stat='H', delta=1)
        sb.live_apply(box([line(ab=1)]))
        assert g['away']['score']['H'] == 1                 # a total put in by hand is left alone
        # With team hits left to the scorer, the CBL never touches them
        sb.live_status['team_hits'] = False
        play(client, 'next-batter'), play(client, 'hit', type='single')
        sb.live_apply(box([line(ab=1), line('Away Player2', ab=1)]))
        assert g['away']['score']['H'] == 2
    finally:
        sb.live_disconnect()


def test_background_video(slabs):
    keys = {'design': 'keys', 'text': {'home1': 'Throw strikes'}}
    assert 'video' not in preview(slabs, **keys)['graphic']         # off unless asked for
    on = preview(slabs, **keys, video=True)['graphic']['video']
    film = slabs.get(on)
    assert film.status_code == 200 and film.data[:4] == b'\x1aE\xdf\xa3' and 'video/webm' in film.content_type
    assert slabs.get('/backgrounds/..%2Fgame_state.json').status_code == 404
    # Starting soon has its own cover, which the video replaces
    soon = {'design': 'soon', 'source': 'soon', 'behind': 'cover'}
    assert preview(slabs, **soon)['graphic']['cover'] and not preview(slabs, **soon, video=True)['graphic']['cover']
    # Typed in by hand works the same. Lower thirds have no use for it.
    form = slabs.post('/api/graphics/manual', json={'slab': keys}).get_json()['manual']
    assert preview(slabs, **keys, video=True, manual=form)['graphic']['video'] == on
    assert 'video' not in sb.graphics.clean({'design': 'due', 'video': True})


def test_background_video_switch(slabs):
    saved = slabs.post('/api/graphics/presets', json={'name': 'Our keys', 'slab': {'design': 'keys', 'text': {'home1': 'Throw strikes'}, 'video': True}}).get_json()['preset']
    slabs.get('/api/slab/show?preset=Our keys')
    air = lambda: slabs.get('/api/onair').get_json()
    assert air()['on'] and air()['graphic']['video']
    key = air()['graphic']['key']
    assert slabs.get('/api/slab/background').get_json()['on'] is False
    assert air()['on'] and 'video' not in air()['graphic'] and air()['graphic']['key'] == key      # the graphic itself stays up
    assert slabs.post('/api/slab/background', json={'on': True}).get_json()['on'] is True
    slabs.post('/api/slab/background', json={'on': False})
    slabs.get('/api/slab/show?preset=Our keys')
    assert air()['graphic']['video'] and saved          # the preset kept its own setting
    slabs.post('/api/graphics/live', json={'slab': {'design': 'due'}})
    assert not slabs.get('/api/slab/background').get_json()['success']


# ── Game day page ─────────────────────────────────────────────
def at(monkeypatch, start=1_800_000_000):
    """A clock the test moves by hand."""
    now = [float(start)]
    monkeypatch.setattr(sb.time, 'time', lambda: now[0])
    return now


def plays(c):
    return [(e['kind'], e['text']) for e in c.get('/api/highlights').get_json()['entries']]


def test_highlight_log_follows_the_scoring_and_undo(slabs):
    setup_game(slabs)
    state = sb.game_state
    away, home = (sb.split_team(state[s]['name'])[1] or state[s]['name'] for s in ('away', 'home'))
    assert plays(slabs) == []
    slabs.post('/api/ball')
    slabs.post('/api/strike')
    assert plays(slabs) == [('inning', 'Top 1st')]                 # once, at the first pitch
    slabs.post('/api/hit', json={'type': 'hr'})
    assert plays(slabs)[1:] == [('hr', f'Player1 solo home run. {away} 1, {home} 0')]       # and not a run as well
    slabs.post('/api/highlights/mark', json={'text': 'Fan catches it'})
    slabs.post('/api/undo')
    assert plays(slabs) == [('inning', 'Top 1st'), ('mark', 'Fan catches it')]         # Undo is for the scoring only
    slabs.post('/api/strikeout')
    assert plays(slabs)[-1][0] == 'k' and '1st of the game' in plays(slabs)[-1][1]
    entry = slabs.get('/api/highlights').get_json()['entries'][-1]['id']
    edit = lambda **d: slabs.post('/api/highlights/edit', json=d).get_json()
    assert edit(do='text', id=entry, text='Nasty slider')['success'] and plays(slabs)[-1][1] == 'Nasty slider'
    assert edit(do='delete', id=entry)['success'] and not edit(do='delete', id=entry)['success'] and len(plays(slabs)) == 2
    assert 'as 18:45' in edit(do='start', time='late')['error']
    slabs.post('/api/reset')
    assert plays(slabs) == [] and slabs.get('/api/highlights').get_json()['start'] == ''


def test_stream_start_comes_from_vmix_and_survives_undo(slabs, monkeypatch):
    now = at(monkeypatch)
    setup_game(slabs)
    monkeypatch.setattr(sb, '_stream', {'start': 0, 'on': None})
    sb.check_vmix()
    slabs.post('/api/ball')
    assert 'stream_start' not in sb.game_state
    now[0] += 60
    monkeypatch.setattr(fake_get, 'vmix_says', '<vmix><streaming channel1="True">True</streaming></vmix>')
    sb.check_vmix()
    began = now[0]
    now[0] += 60
    sb.check_vmix()
    slabs.post('/api/undo')
    assert sb.game_state['stream_start'] == began
    # Already streaming when the scoreboard opened: it can't know since when
    monkeypatch.setattr(sb, '_stream', {'start': 0, 'on': None})
    sb.game_state.pop('stream_start')
    sb.check_vmix()
    assert 'stream_start' not in sb.game_state


def test_youtube_chapters():
    import highlights
    log = [{'at': 1000 + t, 'kind': k, 'text': x} for t, k, x in ((600, 'inning', 'Top 1st'), (612, 'hr', 'Smith home run'), (900, 'k', 'Strikeout'), (1200, 'run', 'Jones drives in 1'),
                                                                 (1204, 'mark', 'Catch'), (4500, 'final', 'Final'))]
    kinds = ('inning', 'hr', 'run', 'mark', 'final')
    assert highlights.chapters(log, 1000, 15, kinds) == ['0:00 Pre-game', '9:55 Top 1st: Smith home run', '19:45 Jones drives in 1', '1:14:45 Final']       # none under ten seconds
    assert highlights.chapters(log, 0, 15, kinds) == [] and highlights.chapters(log[:1], 1000, 15, kinds) == []
    assert highlights.times(log, 1000, 15)[2]['time'] == '14:45' and highlights.times(log, 0, 15)[0]['time'] == ''


def test_time_on_screen(tmp_path):
    import airtime
    logo, other = tmp_path / 'a.png', tmp_path / 'b.png'
    logo.write_bytes(b'one')
    other.write_bytes(b'two')
    a = airtime.Airtime(str(tmp_path / 'r'))
    game = {'day': '2027-06-09', 'away': 'Barrie Baycats', 'home': US}
    def up(path, start, seconds, spot='screen 1', place='Matchup', g=game):
        for i in range(seconds * 4 + 1):
            a.seen(spot, str(path) if path else '', place, g, 1000 + start + i / 4)
        a.seen(spot, '', '', g, 1000 + start + seconds + .25)
    up(logo, 0, 10)
    up(logo, 20, 5, 'scorebug', 'Scorebug')
    up(other, 40, 4)
    up(logo, 60, 30, g=None)                                    # a practice game
    a.seen('screen 1', str(logo), 'Matchup', game, 2000)        # a slip
    a.seen('screen 1', str(logo), 'Matchup', game, 2000.5)
    a.seen('screen 1', str(logo), 'Matchup', game, 2500)        # the page was shut for eight minutes
    a.played(str(logo), 'Home runs', game, 6.3)
    first, second = a.report()['sponsors']
    assert (first['times'], round(first['seconds'], 1), first['clock'], len(first['games'])) == (3, 21.3, '0:21', 1)
    assert [(p['place'], p['times']) for p in first['places']] == [('Matchup', 1), ('Home runs', 1), ('Scorebug', 1)] and second['times'] == 1
    # The same picture in another slot is the same sponsor, and two pictures can be given one name
    assert len(a.report()['sponsors']) == 2
    for s in (first, second):
        a.name(s['logos'][0]['id'], '=Tim\'s')
    joined, = airtime.Airtime(str(tmp_path / 'r')).report()['sponsors']         # and it was all saved
    assert joined['times'] == 4 and len(joined['logos']) == 2
    logo.unlink()
    assert os.path.exists(tmp_path / 'r' / first['logos'][0]['file'])           # last month's logo is still there
    assert "'=Tim's,2027-06-09,Barrie Baycats at Chatham-Kent Barnstormers,4," in a.table()


def test_on_air_pages_count_the_sponsor(slabs, tmp_path, monkeypatch):
    import airtime
    logo = tmp_path / 'logo.png'
    logo.write_bytes(b'logo')
    monkeypatch.setattr(sb, 'sponsor_time', airtime.Airtime(str(tmp_path / 'r')))
    monkeypatch.setattr(sb, 'sponsor_file', lambda slab: str(logo) if slab['sponsor'] == 'player-lower-third' else '')
    setup_game(slabs)
    now = at(monkeypatch)
    def watch(seconds):
        for _ in range(seconds * 2):
            now[0] += .5
            slabs.get('/api/onair')
    slabs.get('/api/slab/show?preset=batter')
    watch(6)
    slabs.get('/api/slab/hide')
    watch(6)
    place, = sb.sponsor_time.report()['sponsors'][0]['places']
    assert place['place'] == 'Player stats lower third' and place['times'] == 1 and 5 <= place['seconds'] <= 6
    slabs.post('/api/scorebug/settings', json={'hr_sponsor': 'player-lower-third'})
    slabs.get('/api/scorebug/show')
    slabs.post('/api/hit', json={'type': 'hr'})
    for _ in range(4):
        slabs.get('/api/scorebug')
    assert ('Home runs', 1) in [(p['place'], p['times']) for p in sb.sponsor_time.report()['sponsors'][0]['places']]
    assert slabs.get('/api/sponsor-report.csv').data.startswith('\ufeffSponsor'.encode())
    assert slabs.get('/api/sponsor-report/logo/..%2Freport.json').status_code == 404


def playoff(day, away, home, a=None, h=None):
    return {'day': day, 'away': away, 'home': home, 'away_score': a, 'home_score': h}


LAST_FALL = [playoff('2026-09-01', 'Barrie Baycats', 'Guelph Royals', 5, 1),
             playoff('2026-09-04', 'Barrie Baycats', 'Hamilton Cardinals', 1, 2), playoff('2026-09-04', US, 'London Majors', 4, 3),
             playoff('2026-09-05', 'London Majors', US, 6, 2), playoff('2026-09-06', US, 'London Majors', 9, 0), playoff('2026-09-08', 'London Majors', US)]


def test_playoff_rounds():
    import playoffs
    first, second = playoffs.rounds(LAST_FALL)
    assert (first['name'], first['best'], second['name'], second['best']) == ('Wild Card', 1, 'Semifinals', 7)
    assert first['series'][0]['winner'] == 'Barrie Baycats' and [s['winner'] for s in second['series']] == ['', '']
    ours = second['series'][1]
    short = lambda t: t.split()[-1]
    assert playoffs.words(ours, 7, short) == 'Barnstormers lead series 2-1' and playoffs.words(ours, 3, short) == 'Barnstormers win series 2-1'
    assert playoffs.words(first['series'][0], 1, short) == 'Baycats win'
    # Best of 3 finishes it, and whoever is in the next round must have won
    assert playoffs.rounds(LAST_FALL, {'2': {'best': 3, 'name': 'Semis'}})[1]['series'][1]['winner'] == US
    third = playoffs.rounds([*LAST_FALL, playoff('2026-09-18', US, 'Hamilton Cardinals')])
    assert third[2]['name'] == 'Championship Series' and {s['winner'] for s in third[1]['series']} == {US, 'Hamilton Cardinals'}
    ids = [{'gameId': 'x', 'eventType': kind, 'gameDate': '2026-09-01', 'awayTeam': 'A', 'homeTeam': 'B', 'status': status} for kind, status in (('playoff_game', 'completed'), ('regular_game', ''), ('playoff_game', 'postponed'))]
    assert playoffs.merge(ids, [{'gameId': 'x', 'awayScore': 1, 'homeScore': 0}]) == [playoff('2026-09-01', 'A', 'B', 1, 0)]


def test_playoff_graphics(slabs, monkeypatch):
    import playoffs
    monkeypatch.setattr(playoffs, 'games', lambda year: LAST_FALL if year == 2026 else [])
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2026 Summer')
    monkeypatch.setattr(sb, 'LAST_SEASON', '2025 Summer')
    assert 'no 2025 playoff games' in shown(slabs, design='bracket', source='last_season')['why']
    setup_game(slabs)
    state = sb.game_state
    state['away']['name'], state['home']['name'], state['game_date'] = 'London Majors', 'Barnstormers', '2026-09-08'
    g = shown(slabs, design='matchup')['graphic']
    assert (g['round'], g['city'], g['date']) == ('Semifinals, Game 4', '', 'Barnstormers lead series 2-1')
    typed = shown(slabs, design='matchup', text={'city': 'Chatham'})['graphic']
    assert (typed['round'], typed['city']) == ('', 'Chatham')
    g = shown(slabs, design='series')['graphic']
    assert g['title'] == 'Semifinals' and [g[f'line{i}'] for i in (1, 2, 4)] == ['Barnstormers lead series 2-1', 'Game 1: Barnstormers 4, Majors 3', 'Game 3: Barnstormers 9, Majors 0']
    slabs.get('/api/scorebug/show')
    assert slabs.get('/api/scorebug/series').get_json()['success']
    card, = slabs.get('/api/scorebug').get_json()['scores']['games']
    assert (card['away']['runs'], card['home']['runs']) == (1, 2)
    assert slabs.get('/api/social').get_json()['playoff'] == 'Semifinals, Game 4'
    # Tonight's result counts as soon as the game ends here
    state['home']['score']['R'], state['game_final'] = 3, True
    assert shown(slabs, design='matchup')['graphic']['date'] == 'Barnstormers lead series 3-1'
    b = shown(slabs, design='bracket')['graphic']
    assert [(r['round'], r['away'], r['away_wins'], r['home'], r['home_wins']) for r in b['rows']] == [
        ('1', 'Royals', '0', 'Baycats', '1'), ('2', 'Cardinals', '1', 'Baycats', '0'), ('2', 'Majors', '1', 'Barnstormers', '3'), ('3', 'TBD', '', 'TBD', '')]
    assert (b['head3'], b['head4']) == ('Championship Series', '')
    set_to = lambda **d: slabs.post('/api/playoffs', json=d).get_json()
    assert set_to(round=2, best=5)['tonight']['words'] == 'Barnstormers win series 3-1' and set_to(round=2, name='East Final')['rounds'][1]['name'] == 'East Final'
    assert shown(slabs, design='bracket')['graphic']['rows'][-1]['home'] == 'Barnstormers'         # through to the final
    assert set_to(tonight='no')['tonight'] is None and shown(slabs, design='matchup')['graphic']['round'] == ''
    # A game the CBL hasn't listed yet
    state['game_date'], state['game_final'] = '2026-09-10', False
    assert set_to(tonight='auto')['tonight'] is None and set_to(tonight='yes')['tonight']['label'] == 'East Final, Game 5'
    os.remove(sb.PLAYOFFS_PATH)


def test_six_team_playoffs():
    """2027: the top two have byes, the first round is best of 3, and the bracket is fixed."""
    import playoffs
    table = list('ABCDEFGHI')
    def look(played, names=None, table=table):
        return [(r['name'], r['best'], [(''.join(t or '-' for t in s['teams']), s['winner']) for s in r['series']]) for r in playoffs.rounds(played, names, 2027, table)]
    def sweep(day, won, lost, times):
        return [playoff(f'2027-09-{day + n:02}', lost, won, 1, 5) for n in range(times)]
    # The two first round series don't overlap, which must not look like two rounds
    played = [playoff('2027-09-01', 'F', 'C')]
    assert look(played) == [('First Round', 3, [('CF', ''), ('DE', '')]), ('Semi-Finals', 7, [('A-', ''), ('B-', '')]), ('Dominico Cup Finals', 7, [('--', '')])]
    played = sweep(1, 'F', 'C', 2) + sweep(5, 'D', 'E', 1)
    assert look(played)[:2] == [('First Round', 3, [('FC', 'F'), ('DE', '')]), ('Semi-Finals', 7, [('AF', ''), ('B-', '')])]
    # One semifinal starts while the other first round series goes on
    played = sweep(1, 'F', 'C', 2) + sweep(5, 'D', 'E', 2) + sweep(5, 'F', 'A', 4) + sweep(9, 'B', 'D', 3)
    assert look(played)[1:] == [('Semi-Finals', 7, [('AF', 'F'), ('BD', '')]), ('Dominico Cup Finals', 7, [('F-', '')])]
    played += sweep(12, 'B', 'D', 1) + sweep(20, 'B', 'F', 4)
    assert look(played)[1:] == [('Semi-Finals', 7, [('AF', 'F'), ('BD', 'B')]), ('Dominico Cup Finals', 7, [('FB', 'B')])]
    # The CBL broke a tie differently from the standings: its games win
    played = sweep(1, 'C', 'E', 2) + sweep(1, 'D', 'F', 2) + sweep(5, 'A', 'D', 1)
    assert [r[2] for r in look(played)][:2] == [[('DF', 'D'), ('CE', 'C')], [('AD', ''), ('BC', '')]]
    # Placeholder teams, no standings yet, and a length set by hand
    assert look([playoff('2027-09-01', 'F', 'C'), playoff('2027-09-05', 'TBD', 'A')])[1][2] == [('A-', ''), ('B-', '')]
    assert [r[2] for r in look([playoff('2027-09-01', 'F', 'C')], table=[])] == [[('CF', ''), ('--', '')], [('--', ''), ('--', '')], [('--', '')]]
    assert look(sweep(1, 'F', 'C', 2), {'1': {'best': 5, 'name': 'Play-in'}})[0] == ('Play-in', 5, [('FC', ''), ('DE', '')])


def test_six_team_bracket_graphic(slabs, monkeypatch):
    import playoffs
    names = ['Welland Jackfish', 'London Majors', 'Barrie Baycats', US, 'Hamilton Cardinals', 'Guelph Royals']
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2027 Summer')
    monkeypatch.setattr(sb.league, 'table', lambda season, finished=False: [{'teamName': n, 'rank': i, 'wins': 30 - i, 'losses': 18 + i} for i, n in enumerate(names, 1)])
    monkeypatch.setattr(playoffs, 'games', lambda year: [playoff('2027-09-01', 'Hamilton Cardinals', US, 2, 5), playoff('2027-09-02', US, 'Hamilton Cardinals', 7, 1)])
    b = shown(slabs, design='bracket')['graphic']
    assert [b[f'head{n}'] for n in (1, 2, 3, 4)] == ['First Round', 'Semi-Finals', 'Dominico Cup Finals', '']
    assert [(r['round'], r['away'], r['away_wins'], r['home'], r['home_wins']) for r in b['rows']] == [
        ('1', 'Baycats', '', 'Royals', ''), ('1', 'Barnstormers', '2', 'Cardinals', '0'), ('2', 'Jackfish', '', 'TBD', ''), ('2', 'Majors', '', 'Barnstormers', ''), ('3', 'TBD', '', 'TBD', '')]
    assert [(r['away_line'], r['home_line']) for r in b['rows']][1:4] == [('4th, 26-22', '5th, 25-23'), ('1st, 29-19', ''), ('2nd, 28-20', '4th, 26-22')]
    setup_game(slabs)
    state = sb.game_state
    state['away']['name'], state['home']['name'], state['game_date'] = 'Hamilton Cardinals', 'Barnstormers', '2027-09-02'
    assert slabs.get('/api/playoffs').get_json()['rounds'][1]['series'][1]['teams'] == ['Majors', 'Barnstormers']


def test_pre_game_check(slabs, monkeypatch):
    look = lambda: {c['name']: c for c in slabs.get('/api/gameday').get_json()['checks']}
    sb.game_state['home']['name'] = 'Home'
    assert look()['Teams']['state'] == 'bad' and 'Headshots' not in look()
    setup_game(slabs)
    state = sb.game_state
    names = {s: sb.split_team(state[s]['name'])[1] or state[s]['name'] for s in ('away', 'home')}
    lineup = f"{names['away']} lineup"
    spots = ('CF', 'SS', 'LF', 'C', '1B', 'RF', '3B', 'DH', '2B')
    for p, spot in zip(state['away']['lineup'], spots):
        p.update(position=spot, number='1')
    assert look()[lineup]['state'] == 'good'
    state['away']['lineup'][1]['position'] = 'CF'
    state['away']['lineup'][2]['number'] = ''
    assert look()[lineup] == {'group': 'Game', 'name': lineup, 'state': 'look', 'detail': 'Two players at CF; No number for Player3'}
    monkeypatch.setattr(sb, '_page_seen', {})
    assert look()['Graphics screen 1']['state'] == 'bad'
    slabs.get('/api/onair')
    assert look()['Graphics screen 1']['state'] == 'good'
    monkeypatch.setattr(sb, '_batting_rosters', {sb._norm_team_id(state['away']['name']): [{'fullName': p['name']} for p in state['away']['lineup'][1:]]})
    monkeypatch.setattr(sb, '_pitching_rosters', {})
    assert state['away']['lineup'][0]['name'] in look()['Names']['detail'] and state['away']['lineup'][1]['name'] not in look()['Names']['detail']


@pytest.fixture
def pc(slabs, tmp_path, monkeypatch):
    """A PC with things worth backing up, in a folder of its own."""
    root = tmp_path / 'pc'
    for folder in ('team_library/a', 'sponsors', 'saved_games'):
        (root / folder).mkdir(parents=True)
    (root / 'config.json').write_text(json.dumps({'team_name': 'Barnstormers', 'gemini_api_key': 'mine', 'vmix_host': '10.0.0.5'}))
    (root / 'graphics.json').write_text(json.dumps({'presets': [{'id': 'mine', 'name': 'My preset', 'slab': {'design': 'matchup'}}]}))
    (root / 'sponsors/sponsors.json').write_text(json.dumps([{'id': 'tim', 'name': 'Tim', 'file': 'tim.png'}]))
    (root / 'sponsors/tim.png').write_bytes(b'logo')
    (root / 'team_library/a/logo.png').write_bytes(b'team')
    (root / 'saved_games/FINAL_1.json').write_text('{}')
    (root / 'saved_games/current_game').write_text('{}')
    for name in ('team_library', 'slabs', 'running_order', 'sponsors', 'sponsor_time'):
        monkeypatch.setattr(sb, name, getattr(sb, name))
    monkeypatch.setattr(sb, 'CONFIG_PATH', str(root / 'config.json'))
    monkeypatch.setattr(sb, 'GAMES_DIR', str(root / 'saved_games'))
    monkeypatch.setattr(sb, 'BACKUPS', str(root / 'backups'))
    monkeypatch.setattr(sb, 'vmix_config', dict(sb.vmix_config))
    monkeypatch.setattr(sb, 'autosave', lambda: None)
    sb.undo_history.clear()
    slabs.post('/api/reset')
    slabs.root = root
    return slabs


def restore(c, data, **headers):
    return c.post('/api/restore', data={'file': (io.BytesIO(data), 'b.zip')}, headers=headers).get_json()


def test_backup_moves_everything_to_another_pc(pc):
    import zipfile
    root, data = pc.root, pc.get('/api/backup').data
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert {'config.json', 'graphics.json', 'sponsors/tim.png', 'team_library/a/logo.png', 'saved_games/FINAL_1.json'} < set(names) and 'saved_games/current_game' not in names
    assert b'mine' not in zipfile.ZipFile(io.BytesIO(data)).read('config.json')                  # no keys in it
    # "Another PC" has its own key and none of the rest
    (root / 'config.json').write_text(json.dumps({'team_name': 'Other', 'gemini_api_key': 'theirs'}))
    shutil.rmtree(root / 'sponsors')
    (root / 'graphics.json').write_text('{"presets": []}')
    (root / 'saved_games/FINAL_2.json').write_text('{}')
    r = restore(pc, data)
    assert r['success'] and os.path.exists(root / 'backups' / r['before'])
    assert json.loads((root / 'config.json').read_text()) == {'team_name': 'Barnstormers', 'vmix_host': '10.0.0.5', 'gemini_api_key': 'theirs'}
    assert sb.sponsors.all()[0]['name'] == 'Tim' and (root / 'sponsors/tim.png').read_bytes() == b'logo'
    assert any(p['name'] == 'My preset' for p in pc.get('/api/graphics').get_json()['presets'])
    assert (root / 'saved_games/FINAL_2.json').exists() and sb.vmix_config['host'] == '10.0.0.5'      # nothing here is deleted
    assert not [f for f in os.listdir(root / 'backups') if f.startswith('loading')]


def test_only_a_real_backup_is_loaded(pc):
    import zipfile
    good = pc.get('/api/backup').data
    before = {p: p.read_bytes() for p in pc.root.rglob('*') if p.is_file() and 'backups' not in p.parts}
    def with_file(name, text='{}', marker=True):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            if marker:
                z.writestr('scoreboard-backup.json', '{}')
            z.writestr(name, text)
        return out.getvalue()
    for name in ('../evil.json', 'sponsors/../../evil.json', '/etc/evil.json', 'baseball_scoreboard.py', 'sponsors/evil.py', 'sponsors/c:evil.json', 'sponsors\\..\\evil.json', 'headshots/x.png'):
        assert 'did not put there' in restore(pc, with_file(name))['error'], name
    assert 'not a scoreboard backup' in restore(pc, with_file('config.json', marker=False))['error']
    assert 'damaged' in restore(pc, with_file('graphics.json', '{half'))['error'] and 'damaged' in restore(pc, b'hello')['error']
    assert 'Open the Game day page' in restore(pc, good, **{'Sec-Fetch-Site': 'cross-site'})['error']
    assert pc.get('/api/backup', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    setup_game(pc)
    pc.post('/api/ball')
    assert 'under way' in restore(pc, good)['error']
    assert {p: p.read_bytes() for p in before} == before


def test_old_backups_are_tidied_but_nothing_else(pc):
    folder = pc.root / 'backups'
    folder.mkdir(exist_ok=True)
    (folder / 'my own copy.zip').write_bytes(b'keep')
    for n in range(7):
        (folder / f'scoreboard-2027-01-0{n + 1}-120000.zip').write_bytes(b'')
    pc.get('/api/backup')
    left = sorted(os.listdir(folder))
    assert 'my own copy.zip' in left and len([f for f in left if f.startswith('scoreboard-')]) == 5


# ── Commercial breaks ─────────────────────────────────────────
def clip(path, seconds):
    """The parts of an MP4 that say how long it is."""
    import struct
    box = lambda kind, data: struct.pack('>I4s', 8 + len(data), kind) + data
    path.write_bytes(box(b'ftyp', b'isom') + box(b'mdat', b'x' * 50) + box(b'moov', box(b'mvhd', struct.pack('>IIIII', 0, 0, 0, 600, int(seconds * 600)) + bytes(80))))


def ad(name, seconds=30, per_game=0, sponsor=''):
    return {'name': name, 'seconds': seconds, 'per_game': per_game, 'sponsor': sponsor or name if per_game else ''}


def test_sold_ads_are_spread_over_the_game():
    import ads
    sold = [ad('A', 38, 5), ad('C30', 30, 6, 'C'), ad('C15', 15, 5, 'C'), ad('D', 30, 4), ad('E', 15, 3), ad('F', 30, 4), ad('G', 15, 3), ad('H', 30, 4), ad('I', 30, 1)]
    promos = [ad('p1', 15), ad('p2', 30), ad('p3', 15)]
    length = {a['name']: a['seconds'] for a in sold + promos}
    coming, short, extra = ads.plan(sold + promos, [], 0, 90, {}, [4, 8])
    everything = [x for names in coming.values() for x in names]
    assert (short, extra) == ({}, 0) and list(coming) == [0, 1, 2, 3, 5, 6, 7, *range(9, 18), 99]
    assert {a['name']: everything.count(a['name']) for a in sold} == {a['name']: a['per_game'] for a in sold}
    for n, names in coming.items():
        assert sum(length[x] for x in names) <= (120 if n == 0 else 90) and len(set(names)) == len(names) and not {'C30', 'C15'} <= set(names), n
        # A break is only this short when every promo is in it and the sold ones left are waiting for a new inning
        assert n in (17, 99) or sum(length[x] for x in names) >= 74 or {'p1', 'p2', 'p3'} <= set(names), n
    early = [x for n in range(8) for x in coming.get(n, [])]
    assert 2 <= early.count('C30') <= 4 and 1 <= early.count('D') <= 3                    # not all at the start
    # Missed ones are made up
    late, short, _ = ads.plan(sold + promos, [x for a in sold for x in [a['name']] * (a['per_game'] - 1)], 15, 90, {}, [4, 8])
    assert short == {} and {x for n in late for x in late[n]} >= {a['name'] for a in sold}
    # Breaks run over only when what was sold needs it, and beyond that it is said out loud
    # 29:30 of ads, and 29:00 of breaks
    tight = [ad(x, 30, 18) for x in 'ABC'] + [ad('D', 15, 10)]
    _, short, extra = ads.plan(tight, [], 0, 90, {}, [])
    assert short == {} and extra == 15
    assert sum(ads.plan([ad(x, 30, 20) for x in 'AB'], [], 0, 60, {}, [])[1].values()) == 40 - 2 * 19
    # Set by hand, with a video that has gone since; extra innings; and after the game
    assert ads.plan(promos, [], 1, 90, {2: ['p2', 'gone']})[0][2] == ['p2']
    assert list(ads.plan(promos, [], 20, 90, {})[0]) == [20, 99] and list(ads.plan(promos, [], 99, 90, {})[0]) == [99] and ads.plan(promos, [], 100, 90, {})[0] == {}


def test_an_advertiser_waits_for_a_new_inning():
    import ads
    sold = [ad('C30', 30, 6, 'C'), ad('C15', 15, 4, 'c'), *(ad(x, 30, 4) for x in 'ABDEFG'), ad('H', 15, 5), ad('I', 38, 5)]
    promos = [ad('p1', 15), ad('p2', 30), ad('p3', 15)]
    who = {a['name']: (a['sponsor'] or a['name']).lower() for a in sold}
    def both(coming, near=()):
        return [(n, x) for n, names in coming.items() for x in names if x in who and who[x] in ({who[y] for y in coming.get(ads.before(n, coming), []) if y in who} or near)]
    coming, short, _ = ads.plan(sold + promos, [], 0, 90, {}, [4, 8])
    assert short == {} and both(coming) == []                          # ten ads from one sponsor, over ten innings
    # One more than there are innings has to go somewhere, and it is said where
    more = [{**a, 'per_game': 5} if a['name'] == 'C15' else a for a in sold]
    coming, short, _ = ads.plan(more + promos, [], 0, 90, {}, [4, 8])
    assert short == {} and len(both(coming)) == 1 and not any({'C30', 'C15'} <= set(names) for names in coming.values())
    # The top of the inning has already aired, or the bottom was set by hand
    assert 'C30' not in ads.plan(sold + promos, [], 2, 90, {}, [4, 8], near={'c'})[0][2] and 'A' not in ads.plan(sold + promos, [], 1, 90, {2: ['A']}, [4, 8])[0][1]
    assert [ads.before(n, [15, 17]) for n in (0, 1, 2, 17, 18, 99)] == [None, None, 1, None, 17, 17]


def test_an_advertiser_in_the_top_sits_out_the_bottom_live(vmix):
    c, now = vmix.c, vmix.now
    for f in os.listdir(sb.ad_breaks.folder):
        sb.ad_breaks.save(f, {'sponsor': 'One', 'per_game': 3})
    c.post('/api/ball')
    sb.ad_round()
    end_half(c)
    vmix.play(now, 40)
    now[0] += 11
    c.post('/api/ball')
    sb.ad_round()
    d = c.get('/api/ads').get_json()
    first, second = d['coming'][0], d['coming'][1]
    assert first['name'] == 'Bot 1' and (first['ads'] == [] or first['again'] == ['One']) and second['again'] == []


def test_a_break_ends_early_for_an_ad_read(vmix, monkeypatch):
    import ads
    c = vmix.c
    logos = {'2': 'b.png', '3': 'c.png', 'extra': 'x.png'}
    monkeypatch.setattr(sb.sponsors, 'all', lambda inning=1: [{'id': 'a', 'name': 'A', 'logo': ''}, {'id': 'inning', 'name': 'Inning sponsor', 'logo': '', 'innings': logos}])
    assert sb.ad_reads() == {2: 15, 4: 15, 18: 15}          # Bot 1, Bot 2, and Bot 9 if there is a 10th
    monkeypatch.setitem(sb.game_state, 'inning', 11)
    assert sb.ad_reads() == {2: 15, 4: 15, 18: 15, 20: 15, 22: 15}
    monkeypatch.setitem(sb.game_state, 'inning', 1)
    logos['1'] = 'a.png'
    coming = c.get('/api/ads').get_json()['coming']         # Bot 2 has no break, and the 1st inning's follows no break
    assert [(b['name'], b['read'], b['read_for']) for b in coming if b['read']] == [('Bot 1', 15, ['2nd inning sponsor'])]
    assert c.post('/api/ads/settings', json={'read': '20'}).get_json()['success'] and sb.ad_reads()[2] == 20
    assert not c.post('/api/ads/settings', json={'read': '61'}).get_json()['success'] and not c.post('/api/ads/settings', json={'read': '-5'}).get_json()['success']
    assert c.post('/api/ads/settings', json={'read': '0'}).get_json()['success'] and sb.ad_reads() == {}

    sold = [ad(x, 30, 5) for x in 'ABCD'] + [ad('E', 15, 5), ad('F', 15, 4)]
    promos = [ad('p1', 15), ad('p2', 30), ad('p3', 15)]
    length = {a['name']: a['seconds'] for a in sold + promos}
    coming, short, extra = ads.plan(sold + promos, [], 0, 90, {}, [4, 8], reads={2: 15, 6: 15})
    assert short == {} and extra == 0 and all(sum(length[x] for x in coming[n]) <= 75 for n in (2, 6)) and any(sum(length[x] for x in names) == 90 for names in coming.values())


def test_announcers_see_the_break_and_what_to_read(vmix, monkeypatch):
    c = vmix.c
    logos = {'2': 'b.png'}
    monkeypatch.setattr(sb.sponsors, 'all', lambda inning=1: [{'id': 'inning', 'name': 'Inning sponsor', 'logo': '', 'innings': logos}])
    read = lambda **d: c.post('/api/ad-reads', json=d).get_json()
    screen = lambda: c.get('/api/commentary').get_json()
    names = lambda: ([r['name'] for r in screen()['reads']], screen()['read_now'])
    assert read(inning='2', name=' Hardware  Co ')['success'] and read(inning='2', words='Come on down.')['success']
    for n, name in ((0, 'Anthem'), (3, 'Raffle')):
        assert read(add=True)['success']
        one = c.get('/api/ad-reads').get_json()['reads'][-1]['id']
        assert read(id=one, n=n, name=name)['success']
    d = c.get('/api/ad-reads').get_json()
    assert (d['innings'][0]['label'], d['innings'][0]['name'], d['innings'][0]['words'], d['when'][3]) == ('Top of the 2nd', 'Hardware Co', 'Come on down.', 'Bottom of the 2nd')
    assert not read(id=one, n=40)['success'] and not read(id='gone', name='x')['success']
    assert sb.ad_reads() == {2: 15, 3: 15}

    assert names() == (['Anthem'], True) and screen()['break'] is None
    sb._more['at'] = 0
    assert [(c['title'], c['rows'][0][0]) for c in screen()['cards']][0] == ('Next break', 'Pre-show')
    c.post('/api/ball')
    assert names() == (['Anthem'], True)                    # up until the first batter is done
    sb.ad_round()
    end_half(c)
    assert names() == ([], True)
    end_half(c)
    d = screen()
    assert names() == (['Hardware Co'], True) and d['between'] and d['reads'][0]['words'] == 'Come on down.'
    c.post('/api/ball')
    assert names() == (['Hardware Co'], True) and not screen()['between']
    c.post('/api/hit', json={'type': 'single'})
    c.post('/api/next-batter')
    assert names() == (['Hardware Co'], False)              # its bumper never ran
    end_half(c)
    assert names() == (['Raffle', 'Hardware Co'], True)
    sb.slabs.innings_done(2)
    assert names() == (['Raffle'], True)
    end_half(c)
    assert names() == ([], True)
    assert read(id=one, remove=True)['success'] and len(c.get('/api/ad-reads').get_json()['reads']) == 1


def test_time_left_in_the_break(vmix, monkeypatch):
    c, now = vmix.c, vmix.now
    up = {'on_air': True, 'running': True, 'name': 'a', 'index': 1, 'position': 10, 'seconds': 30, 'paths': ['a', *(os.path.join(sb.ad_breaks.folder, f) for f in ('Hardware.mp4', 'Promo.mov'))]}
    left = lambda **k: (sb.ad_link.update(now={**up, **k}, seen=now[0]), c.get('/api/commentary').get_json()['break'])[1]
    rest = sum(a['seconds'] for a in sb.ad_breaks.all() if a['name'] in ('Hardware.mp4', 'Promo.mov'))
    assert rest and left() == {'seconds': 20 + rest, 'more': 2} and left(index=3) == {'seconds': 20, 'more': 0}
    now[0] += 3                         # vMix was asked 3 seconds ago
    assert c.get('/api/commentary').get_json()['break'] == {'seconds': 17, 'more': 0}
    assert left(position=30, index=3, running=False) == {'seconds': 0, 'more': 0}
    assert left(paths=['a', 'gone.mp4']) == {'seconds': None, 'more': 1} and left(on_air=False) is None
    sb.ad_link['now'] = None


def test_ad_dates():
    import ads
    on = lambda text, *days: [ads.runs_on(text, f'2027-{d}') for d in days]
    assert on('', '05-15') == [True]
    assert on('May 15+23+29, June 6+12, Aug 2', '05-15', '05-16', '05-29', '06-12', '06-15', '08-02') == [True, False, True, True, False, True]
    assert on('until July 10', '07-10', '07-11') == on('to jul. 10', '07-10', '07-11') == [True, False]
    assert on('from June 1', '05-31', '06-01', '09-01') == [False, True, True] and on('June 1 to July 10', '05-31', '06-15', '07-11') == [False, True, False]
    for bad in ('whenever', 'Smarch 3', 'May', '15', 'May 45', 'until', 'May 3 to'):
        with pytest.raises(ValueError, match='Type dates like'):
            ads.runs_on(bad, '2027-05-15')


def test_ad_lengths(tmp_path):
    import ads
    clip(tmp_path / 'a.mp4', 15.5)
    (tmp_path / 'b.mov').write_bytes(b'not a video at all')
    (tmp_path / 'c.mp4').write_bytes(b'')
    assert [ads.seconds_of(str(tmp_path / n)) for n in ('a.mp4', 'b.mov', 'c.mp4', 'none.mp4')] == [15.5, 0, 0, 0]


class FakeVmix:
    """A vMix with one List, answering as version 27 does."""
    def __init__(self):
        self.items, self.at, self.air, self.running, self.position, self.sent, self.broken = ['C:\\old\\yesterday.mp4'], 1, False, False, 0, [], False

    def get(self, url, **kw):
        from urllib.parse import parse_qsl, urlparse
        q = dict(parse_qsl(urlparse(url).query))
        what = q.get('Function')
        if q.get('Input') == 'Ads':
            self.sent.append(what)
        if what == 'ListRemoveAll':
            self.items, self.at = [], 1
        if what == 'ListAdd' and not self.broken:
            self.items.append(q['Value'])
        if what == 'SelectIndex':
            self.at, self.position = int(q['Value']), 0
        name = self.items[self.at - 1] if self.items else ''
        items = ''.join(f'<item selected="{n == self.at}">{sb.escape(p)}</item>' for n, p in enumerate(self.items, 1))
        return types.SimpleNamespace(ok=True, status_code=200, text=f"""<vmix><inputs><input key="a" number="1" type="Capture" title="Camera" state="Running"/>
            <input key="b" number="2" type="VideoList" title="Ads - {sb.escape(name[-9:])}" shortTitle="Ads" state="{'Running' if self.running else 'Paused'}" position="{int(self.position * 1000)}" duration="15000" selectedIndex="{self.at}"><list>{items}</list></input></inputs>
            <overlays><overlay number="1"/></overlays><active>{2 if self.air else 1}</active></vmix>""")

    def play(self, now, seconds):
        """The List on air for this long, asked once a second."""
        self.air = self.running = True
        for _ in range(seconds):
            sb.ad_round()
            now[0] += 1
            self.position += 1
            if self.position >= 15:
                self.at, self.position = self.at + 1, 0
                if self.at > len(self.items):
                    self.at, self.position, self.running = len(self.items), 15, False
                    break
        sb.ad_round()
        self.air = self.running = False
        sb.ad_round()


@pytest.fixture
def vmix(slabs, tmp_path, monkeypatch):
    import ads
    folder = tmp_path / 'pc' / 'ads'
    folder.mkdir(parents=True)
    for name in ('Diner & Co, 15.mp4', 'Hardware.mp4', 'Promo.mov'):
        clip(folder / name, 15)
    made = ads.Ads(str(tmp_path / 'pc'))
    made.settings({'input': 'Ads', 'on': True, 'longest': '45'})
    made.save('Diner & Co, 15.mp4', {'sponsor': 'Diner & Co', 'per_game': '16'})
    made.save('Hardware.mp4', {'sponsor': 'Hardware', 'per_game': 16})
    monkeypatch.setattr(sb, 'ad_breaks', made)
    monkeypatch.setattr(sb, 'ad_link', {'lists': [], 'error': '', 'loaded': None, 'now': None, 'try_at': 0, 'asked': False})
    fake = FakeVmix()
    monkeypatch.setattr(sb.http_requests, 'get', fake.get)
    fake.c, fake.now = slabs, at(monkeypatch)
    return fake


def end_half(c):
    for _ in range(3):
        c.post('/api/strikeout')
        c.post('/api/next-batter')


def test_breaks_go_into_vmix_and_are_counted(vmix):
    c, now = vmix.c, vmix.now
    state = lambda: c.get('/api/ads').get_json()
    sb.setup_state()['complete'] = False
    sb.ad_round()
    assert vmix.sent == [] and state()['lists'] == ['Ads'] and not state()['loaded']
    sb.setup_state()['complete'] = True
    sb.ad_round()
    assert state()['loaded'] and state()['next'] == 'Pre-show'
    vmix.sent.clear()
    now[0] += 11
    c.post('/api/ball')
    sb.ad_round()
    names = [os.path.basename(p) for p in vmix.items]
    assert sorted(names) == ['Diner & Co, 15.mp4', 'Hardware.mp4', 'Promo.mov'] and all(os.path.isfile(p) for p in vmix.items)
    assert vmix.sent == ['ListRemoveAll', *['ListAdd'] * 3, 'AutoPlayNextOn', 'SelectIndex'] and state()['loaded']
    vmix.sent.clear()
    c.post('/api/ball')
    sb.ad_round()
    end_half(c)
    sb.ad_round()
    assert vmix.sent == [] and state()['next'] == 'Top 1'
    vmix.play(now, 60)
    d = state()
    assert vmix.sent == [] and d['begun'] and [(p['name'], p['full']) for p in d['done'][0]['plays']] == [(n, True) for n in names]
    # The next half has started: the next break goes in. This time it is cut off ten seconds into the second ad
    now[0] += 11
    c.post('/api/ball')
    sb.ad_round()
    assert vmix.sent[0] == 'ListRemoveAll' and state()['next'] == 'Bot 1' and state()['loaded']
    end_half(c)
    vmix.play(now, 25)
    second = [(p['full'], p['seconds']) for p in state()['done'][1]['plays']]
    assert second[0] == (True, 15) and second[1][0] is False and 9 <= second[1][1] <= 11
    # Undo is for the scoring only
    c.post('/api/undo')
    assert len(state()['done'][1]['plays']) == 2
    # In the report beside the logo time, and still there after a restart
    sb.ad_breaks = type(sb.ad_breaks)(os.path.dirname(sb.ad_breaks.path))
    report = {s['name']: s['ads'] for s in c.get('/api/sponsor-report').get_json()['sponsors'] if s.get('ads')}
    assert set(report) == {'Diner & Co', 'Hardware'} and sum(a['full'] for a in report.values()) >= 3
    assert 'ads played in full' in c.get('/api/sponsor-report.csv').data.decode()


def test_the_list_is_never_changed_on_air(vmix):
    c = vmix.c
    c.post('/api/ball')
    vmix.air = vmix.running = True
    sb.ad_round()
    assert vmix.sent == [] and 'on screen now' in c.post('/api/ads/load', json={}).get_json()['error']
    vmix.air = vmix.running = False
    vmix.broken = True
    with pytest.raises(ValueError, match="didn't take all"):
        sb.ad_round()
    tries = len(vmix.sent)
    sb.ad_round()
    assert len(vmix.sent) == tries                  # not over and over
    vmix.broken, vmix.now[0] = False, vmix.now[0] + 11
    sb.ad_round()
    assert len(vmix.items) == 3
    # A break changed by hand goes in again
    r = c.post('/api/ads/break', json={'n': 1, 'ads': ['Promo.mov']}).get_json()
    vmix.now[0] += 11
    sb.ad_round()
    assert r['success'] and [os.path.basename(p) for p in vmix.items] == ['Promo.mov']


def test_a_slow_vmix_does_not_lose_an_ad(tmp_path):
    import ads
    made = ads.Ads(str(tmp_path))
    game = {'id': 'g', 'day': '2027-05-15', 'away': 'A', 'home': 'B', 'practice': False}
    look = lambda i, position, **over: {'items': ['a', 'b'], 'index': i, 'name': 'ab'[i - 1], 'running': True, 'on_air': True, 'position': position, 'seconds': 15, **over}
    made.watch(look(1, 0), game, 1, 100)
    made.watch(look(1, 9), game, 1, 109)
    made.watch(look(2, 1), game, 1, 116)            # no answer for seven seconds
    made.watch(look(2, 5, running=False), game, 1, 120)         # paused, not over
    made.watch(look(2, 5), game, 1, 130)
    made.watch(look(2, 8, on_air=False), game, 1, 133)
    assert [(p['name'], p['full']) for p in made.plays('g')] == [('a', True), ('b', False)]
    made.watch(look(1, 0, on_air=False), game, 2, 200)          # previewed only
    made.watch(look(1, 9, on_air=False), game, 2, 209)
    made.watch(look(1, 0), {**game, 'id': 'p', 'practice': True}, 1, 300)
    made.watch(look(1, 14.5, running=False), {**game, 'id': 'p', 'practice': True}, 1, 315)
    assert len(made.plays('g')) == 2 and len(made.plays('p')) == 1 and len(ads.Ads(str(tmp_path)).report['plays']) == 2


def test_ad_settings(vmix):
    c = vmix.c
    change = lambda what, **d: c.post(f'/api/ads/{what}', json=d).get_json()
    ready = lambda: {a['name'] for a in c.get('/api/ads').get_json()['ads'] if a['ready']}
    day = str(sb.game_state['game_date'])[:10]
    assert len(ready()) == 3
    assert change('ad', name='Promo.mov', dates=f'{datetime.date.fromisoformat(day) - datetime.timedelta(days=3):%B %d}')['success'] and 'Promo.mov' not in ready()
    assert 'Type dates like' in change('ad', name='Promo.mov', dates='sometimes')['error']
    assert change('ad', name='Promo.mov', dates=f'from Jan 1 to {datetime.date.fromisoformat(day):%B %d}')['success'] and 'Promo.mov' in ready()
    assert change('ad', name='Hardware.mp4', off=True)['success'] and 'Hardware.mp4' not in ready()
    assert 'whole number' in change('ad', name='Promo.mov', per_game='lots')['error'] and 'not in the folder' in change('ad', name='../config.json', sponsor='x')['error']
    assert 'not on this PC' in change('settings', folder='/no/such/place')['error'] and '15 to 600' in change('settings', longest='5')['error']
    assert not change('break', n='1', ads=[])['success']
    # No break in Bot 2 and Bot 4 to begin with
    breaks = lambda: [b['name'] for b in c.get('/api/ads').get_json()['coming']]
    assert breaks()[:5] == ['Pre-show', 'Top 1', 'Bot 1', 'Top 2', 'Top 3'] and breaks()[-1] == 'After the game'
    assert change('break', n=4, skip=False)['success'] and change('break', n=1, skip=True)['success'] and breaks()[1:4] == ['Bot 1', 'Top 2', 'Bot 2']
    # Sold, but the video isn't there
    os.remove(os.path.join(sb.ad_breaks.folder, 'Diner & Co, 15.mp4'))
    gone, = [a for a in c.get('/api/ads').get_json()['ads'] if a['missing']]
    assert gone['name'] == 'Diner & Co, 15.mp4' and not gone['ready']


def read_pdf(path):
    import re
    import zlib
    import base64
    data = open(path, 'rb').read()
    assert data.startswith(b'%PDF')
    out = b''
    for part in re.findall(rb'stream\r?\n(.*?)endstream', data, re.S):
        try:
            out += zlib.decompress(base64.a85decode(part.strip(), adobe=False) if part.strip().endswith(b'~>') is False else base64.a85decode(b'<~' + part.strip(), adobe=True))
        except Exception:
            pass
    return ' '.join(x.decode('latin-1') for x in re.findall(rb'\((.*?)\) Tj', out))


@pytest.fixture
def pdfs(vmix, tmp_path, monkeypatch):
    import airtime
    pytest.importorskip('reportlab')
    logo = tmp_path / 'logo.png'
    from PIL import Image
    Image.new('RGBA', (60, 20), 'red').save(logo)
    monkeypatch.setattr(sb, 'REPORTS', str(tmp_path / 'reports'))
    monkeypatch.setattr(sb, 'pdf_state', {'live': '', 'game': '', 'holds': None, 'next': 0, 'error': ''})
    monkeypatch.setattr(sb, 'sponsor_time', airtime.Airtime(str(tmp_path / 'r')))
    vmix.logo, vmix.made = str(logo), lambda: sorted(f for f in os.listdir(tmp_path / 'reports') if f.endswith('.pdf')) if (tmp_path / 'reports').exists() else []
    return vmix


def test_pdf_is_saved_when_the_game_ends(pdfs):
    c, now = pdfs.c, pdfs.now
    c.post('/api/ball')
    sb.ad_round()
    sb.keep_sponsor_pdf()
    assert pdfs.made() == []
    end_half(c)
    pdfs.play(now, 40)
    sb.sponsor_time.played(pdfs.logo, 'Home runs', sb.report_game(), 6.3)
    sb.sponsor_time.name(sb.sponsor_time.report()['sponsors'][0]['logos'][0]['id'], 'Hardware')
    sb.game_state['game_final'] = True
    sb.keep_sponsor_pdf()
    name, = pdfs.made()
    assert name == f"{str(sb.game_state['game_date'])[:10]} {sb.game_state['away']['name']} at {sb.game_state['home']['name']}.pdf"
    text = read_pdf(os.path.join(sb.REPORTS, name))
    for words in ('Summary', 'Hardware', 'Top 1', 'After the game', 'Ad confirmation', 'Air times', '15 short', 'cut short', 'Home runs', 'Commercial time'):
        assert words in text, words
    # The break after the game is added to the same file, and nothing is written again without a reason
    before = os.path.getmtime(os.path.join(sb.REPORTS, name))
    os.utime(os.path.join(sb.REPORTS, name), (1, 1))
    now[0] += 40
    sb.keep_sponsor_pdf()
    assert os.path.getmtime(os.path.join(sb.REPORTS, name)) == 1 != before
    sb.ad_round()
    assert c.get('/api/ads').get_json()['next'] == 'After the game' and c.get('/api/ads').get_json()['loaded']
    pdfs.play(now, 60)
    now[0] += 40
    sb.keep_sponsor_pdf()
    assert os.path.getmtime(os.path.join(sb.REPORTS, name)) > 1 and pdfs.made() == [name]
    # An old game opened again keeps the PDF it has
    os.utime(os.path.join(sb.REPORTS, name), (1, 1))
    sb.pdf_state.update(live='another', holds=None, next=0)
    sb.keep_sponsor_pdf()
    assert os.path.getmtime(os.path.join(sb.REPORTS, name)) == 1
    assert c.get('/api/sponsor-report').get_json()['pdfs'] == [name] and c.get('/reports/' + name).data.startswith(b'%PDF') and c.get('/reports/index.json').status_code == 404


def test_pdf_for_a_game_called_early_and_a_doubleheader(pdfs, monkeypatch):
    c = pdfs.c
    c.post('/api/ball')
    sb.sponsor_time.played(pdfs.logo, 'Home runs', sb.report_game(), 6.3)
    c.post('/api/reset')
    assert len(pdfs.made()) == 1
    setup_game(c)
    c.post('/api/ball')
    assert c.post('/api/reports', json={}).get_json()['file'].endswith(' game 2.pdf') and len(pdfs.made()) == 2
    # Open in another program, which Windows won't write over
    import sponsor_pdf
    def locked(path, data):
        raise PermissionError
    monkeypatch.setattr(sponsor_pdf, 'write', locked)
    assert 'open in another program' in c.post('/api/reports', json={}).get_json()['error']
    monkeypatch.setattr(sb, 'is_practice', lambda: True)
    assert 'practice' in c.post('/api/reports', json={}).get_json()['error']


def test_pdf_with_nothing_in_it_and_odd_names(tmp_path):
    maker = pytest.importorskip('sponsor_pdf')
    d = {'title': 'Sponsor report', 'game': 'A at B', 'score': '', 'made': '', 'logo': 'gone.png', 'sponsors': [], 'breaks': [], 'total': '0:00', 'ads': [], 'graphics': []}
    maker.write(str(tmp_path / 'a.pdf'), d)
    d['graphics'] = [{'name': '<b>Café & "Co" ' + 'x' * 90, 'file': str(tmp_path / 'a.pdf'), 'times': 1, 'clock': '0:06', 'places': [{'place': '<Home>', 'times': 1, 'clock': '0:06'}]}] * 40
    maker.write(str(tmp_path / 'b.pdf'), d)
    assert 'Caf' in read_pdf(tmp_path / 'b.pdf')


# ── When something goes wrong ─────────────────────────────────────────────────
def in_use(*_):
    raise PermissionError(13, 'Permission denied')


def test_a_file_that_another_program_has_open(client, tmp_path, monkeypatch):
    disk, path, swap, tries = sb.disk, str(tmp_path / 'a.json'), os.replace, []
    disk.write(path, {'n': 1})
    def busy_twice(part, whole):
        tries.append(part)
        return swap(part, whole) if len(tries) > 2 else in_use()
    monkeypatch.setattr(os, 'replace', busy_twice)
    disk.write(path, {'n': 2})
    assert len(tries) == 3 and disk.read(path) == {'n': 2}
    # Never let go: the show goes on with the last good file, and the Game day page says which one
    monkeypatch.setattr(disk, 'WAITS', (0, 0))
    monkeypatch.setattr(os, 'replace', in_use)
    disk.save(path, {'n': 3})
    assert disk.problems == {'a.json': 'Permission denied'} and disk.read(path) == {'n': 2}
    files = next(c for c in client.get('/api/gameday').get_json()['checks'] if c['name'] == 'Files')
    assert files['state'] == 'bad' and 'a.json: Permission denied' in files['detail']
    with pytest.raises(OSError):
        disk.write(path, {'n': 3})
    monkeypatch.setattr(os, 'replace', swap)
    disk.save(path, {'n': 3})
    assert not disk.problems and disk.read(path) == {'n': 3}


@pytest.mark.parametrize('inside', ['', '{"presets": ', '[1, 2]', 'null', '\0\0\0', '[' * 100_000, '{"presets": {}, "sections": 4, "live": [], "id": "x"}'])
def test_everything_opens_with_a_damaged_file(tmp_path, inside):
    import ads
    import airtime
    import graphics
    import rundown
    from sponsors import Sponsors
    from team_library import TeamLibrary
    def damaged(name):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(inside)
        return str(path)
    presets = graphics.Presets(damaged('graphics.json'))
    assert [p['id'] for p in presets.all()['presets']] == [p['id'] for p in graphics.READY_MADE]
    assert rundown.Rundown(damaged('rundown.json')).all()['sections']
    assert TeamLibrary(os.path.dirname(damaged('team_library/teams.json'))).list() == []
    assert any(s['id'] == 'inning' for s in Sponsors(os.path.dirname(damaged('sponsors/sponsors.json'))).all())
    assert airtime.Airtime(os.path.dirname(damaged('sponsor_report/report.json'))).report()['sponsors'] == []
    assert ads.Ads(os.path.dirname(damaged('ads.json'))).all() == []
    if not inside.startswith('{"presets": {}'):             # what was in it is kept, for someone to look at
        assert (tmp_path / 'graphics.json.unreadable').read_text() == inside


def test_one_odd_entry_does_not_cost_the_others(tmp_path):
    import graphics
    mine = {'id': 'b', 'name': 'Mine', 'slab': slab()}
    (tmp_path / 'graphics.json').write_text(json.dumps({'presets': [7, {'id': 'a'}, mine, {'id': 'c', 'name': 'Odd', 'slab': {'design': 'gone'}}], 'live': 5}))
    presets = graphics.Presets(str(tmp_path / 'graphics.json'))
    assert 'Mine' in [p['name'] for p in presets.all()['presets']] and not presets.live(1)
    assert (tmp_path / 'graphics.json.unreadable').exists()


def test_settings_typed_by_hand(pc, monkeypatch):
    path = pc.root / 'config.json'
    # Saved by Notepad with a mark at the start, a blank box and a word where a number goes
    path.write_text('\ufeff' + json.dumps({'team_name': None, 'vmix_port': '', 'vmix_foul_input': 'five', 'vmix_strikeout_input': '30', 'gemini_api_key': 'mine'}), encoding='utf-8')
    sb.read_vmix_settings(sb.load_config())
    assert [sb.vmix_config[k] for k in ('port', 'foul_input', 'strikeout_input')] == [8088, 23, 30] and sb.club_name() == 'Chatham-Kent Barnstormers'
    # The setup page: a blank box is the usual number, and a word is refused before it is saved
    saved = lambda **d: pc.post('/api/config/save', json=d).get_json()
    assert saved(vmix_port='') == {'success': True} and sb.load_config()['vmix_port'] == 8088
    assert saved(vmix_port='abc')['error'] == 'The vMix port has to be a number' and sb.load_config()['vmix_port'] == 8088
    # While another program has the file open, nothing is saved over the other settings
    monkeypatch.setattr(sb.disk, 'WAITS', ())
    monkeypatch.setattr(sb.disk, 'read', lambda *a: None)
    assert 'could not be saved' in saved(team_name='Somebody Else')['error']
    monkeypatch.undo()
    assert json.loads(path.read_text(encoding='utf-8'))['gemini_api_key'] == 'mine'


def test_vmix_numbers_outlast_a_restart(pc):
    """The triggers under Settings were only kept until the scoreboard closed. At the next game a strikeout played some other input."""
    sb.vmix_config.update(program='vmix')
    set_to = lambda **d: pc.post('/api/vmix-config', json=d).get_json()['success']
    assert set_to(strikeout_input=35, homerun_overlay_channel=2, scorebug_input='My Bug', enabled=False)
    saved = sb.load_config()
    assert [saved[k] for k in ('vmix_strikeout_input', 'vmix_homerun_channel', 'vmix_scorebug_input', 'vmix_enabled', 'team_name')] == [35, 2, 'My Bug', False, 'Barnstormers']
    sb.vmix_config.update(strikeout_input=22, homerun_overlay_channel=3, scorebug_input='Scorebug')         # started again
    sb.read_vmix_settings(sb.load_config())
    assert [sb.vmix_config[k] for k in ('strikeout_input', 'homerun_overlay_channel', 'scorebug_input')] == [35, 2, 'My Bug']
    # With OBS nothing is sent, and that must not turn it off for when vMix is chosen again
    assert set_to(enabled=True) and sb.load_config()['vmix_enabled'] is True
    sb.vmix_config.update(program='obs')
    assert set_to(enabled=False) and sb.load_config()['vmix_enabled'] is True


def in_page(name, page='index.html'):
    """One function out of a page's script."""
    with open(os.path.join(ROOT, page), encoding='utf-8') as f:
        return f.read().split(f'function {name}(')[1].split('\n    }')[0]


def test_settings_are_only_saved_once_they_have_loaded():
    """Opened while the scoreboard didn't answer, the boxes were blank, and the next change wiped the team, the schedule and the vMix numbers."""
    for save, which, sent in (('saveSettings', 'settings', '/api/config/save'), ('updateVmixConfig', 'vmix', '/api/vmix-config')):
        body = in_page(save)
        assert 0 < body.find(f"await notFilled('{which}'") < body.find(f"api('{sent}'"), save
    for load, which, last in (('loadSettings', 'settings', 'cfg-full-cmds'), ('loadVmixConfig', 'vmix', 'vmix-scorebug-input')):
        body = in_page(load)
        assert 0 < body.find(last) < body.find(f'filled.{which} = true') and f"tryAgain('{which}'" in body, load


def test_the_sponsor_reminder_covers_nothing_on_the_ipad():
    """On its side the Game tab never scrolls, so the reminder goes under the bases. Only with a CBL change there as well does it go along the bottom."""
    with open(os.path.join(ROOT, 'index.html'), encoding='utf-8') as f:
        rules = f.read().split('/* In the empty space under the bases')[1].split('</style>')[0]
    on_its_side, upright = rules.split('@media (max-width:900px) {')
    assert 'padding-bottom:56px' in upright and 'padding-bottom:56px' not in on_its_side
    assert re.findall(r'(\S+) #sponsor-due:not\(\[hidden\]\) \{ position:fixed', on_its_side) == ['body.cbl-change']


def test_the_emergency_boxes_stay_with_their_player():
    """The next batter comes up by itself, and Save used to put the last one's numbers on them."""
    save = in_page('saveEmergencyStats')
    assert '.whose' in save and 'current_batter_index' not in save
    with open(os.path.join(ROOT, 'index.html'), encoding='utf-8') as f:
        page = f.read()
    boxes = re.findall(r"'(edit-[\w-]+)': '", page)
    assert len(boxes) == 26 and not [b for b in boxes if f'id="{b}"' not in page]


@pytest.mark.parametrize('url, sent, says', [
    ('manual-inning', {'inning': None, 'top': True}, 'The inning has to be a number from 1 to 99'), ('manual-inning', {'inning': 'nine'}, 'The inning has to be'),
    ('set-batter', {'index': 9}, 'The batter has to be'), ('move-runner', {'from': 'home', 'to': 'second'}, 'does not know that base'),
    ('edit-player-stats', {'team': 'away', 'index': 0, 'hits': ''}, 'Each number has to be'), ('edit-pitcher-stats', {'team': 'home', 'index': 4}, 'The player has to be'),
    ('set-pitch-count', {'count': ''}, 'The pitch count has to be'), ('team-score', {'team': 'both', 'stat': 'R', 'delta': 1}, 'does not know that team'),
    ('hit', {'type': 'quadruple'}, 'does not know that hit'), ('ball', [1], 'could not read that')])
def test_a_blank_or_odd_box_changes_nothing(client, url, sent, says):
    setup_game(client)
    settle()                            # looking up their numbers also changes the game
    on_base(first='Player8')
    before, undo = json.dumps(sb.game_state), len(sb.undo_history)
    reply = client.post(f'/api/{url}', json=sent)
    assert reply.status_code == 400 and says in reply.get_json()['error']
    assert json.dumps(sb.game_state) == before and len(sb.undo_history) == undo


def test_a_press_that_fails_part_way_is_taken_back(client, monkeypatch):
    setup_game(client)
    play(client, 'ball')
    game = lambda: json.dumps({k: v for k, v in sb.game_state.items() if k != 'setup'})
    before, undo = game(), len(sb.undo_history)
    with monkeypatch.context() as m:
        m.setattr(sb, 'next_batter_reply', lambda: 1 / 0)
        reply = client.post('/api/hit', json={'type': 'double'})
        assert reply.status_code == 500 and reply.get_json()['error'].endswith('so that was not counted')
        assert game() == before and len(sb.undo_history) == undo
        m.setattr(sb, 'next_batter_reply', lambda: (_ for _ in ()).throw(OSError(28, 'No space left on device')))
        assert 'No space left' in client.post('/api/hit', json={'type': 'double'}).get_json()['error'] and game() == before
    assert play(client, 'hit', type='double')['success'] and sb.game_state['away']['score']['H'] == 1


def test_presses_take_turns_but_never_wait_long(client, monkeypatch):
    setup_game(client)
    def press():
        t = threading.Thread(target=lambda: sb.app.test_client().post('/api/ball'))
        t.start()
        return t
    with sb.changing_game():
        waiting = press()
        waiting.join(.2)
        assert waiting.is_alive() and sb.game_state['balls'] == 0
    waiting.join(3)
    assert sb.game_state['balls'] == 1
    monkeypatch.setattr(sb, 'LOCK_SECONDS', .05)
    with sb.changing_game():                        # something is stuck, and the press still counts
        press().join(3)
        assert sb.game_state['balls'] == 2


def test_a_graphic_that_fails_stays_as_it_was(slabs, monkeypatch):
    slabs.get('/api/slab/show?preset=linescore')
    up = on_air(slabs)
    assert up['on'] and up['graphic']['title'] == 'Top of the 1st'
    with monkeypatch.context() as m:
        m.setattr(sb, 'linescore_graphic', lambda *a: 1 / 0)
        now = on_air(slabs)
        assert now['on'] and now['graphic'] == up['graphic'] and now['why'].startswith('Something is wrong with that graphic')
        assert 'wrong with that graphic' in slabs.get('/api/slab/show?preset=matchup').get_json().get('error', 'wrong with that graphic')
        for page in ('/api/graphics', '/api/rundown', '/api/state'):
            assert slabs.get(page).status_code == 200
        # One that isn't up yet can't go up
        slabs.get('/api/slab/hide')
        assert 'Something is wrong' in slabs.get('/api/slab/show?preset=linescore').get_json()['error'] and not on_air(slabs)['on']
    assert slabs.get('/api/slab/show?preset=linescore').get_json()['on']


def test_an_old_or_damaged_game_is_mended(client, saves):
    setup_game(client)
    play(client, 'hit', type='single')
    old = json.loads(json.dumps(sb.game_state))
    for key in ('setup', 'put_on_by', 'walk_to', 'record', 'last_half'):
        old.pop(key, None)
    old['home'].pop('pitchers'), old['away']['score'].pop('H')
    old['away'].update(lineup=old['away']['lineup'][:4] + ['x'], current_batter_index=30)
    old['away']['lineup'][0]['game_stats'] = None
    old.update(outs='two', balls=9, inning=0, bases={'first': 'Player1'})
    with open(os.path.join(sb.GAMES_DIR, 'game_old.json'), 'w') as f:
        json.dump(old, f)
    assert play(client, 'load-game/game_old.json')['success']
    g = sb.game_state
    assert (g['outs'], g['balls'], g['inning'], len(g['away']['lineup']), g['home']['pitchers']) == (0, 3, 1, 9, [])
    for page in ('state', 'currentbatter.json', 'dueup.json', 'gameinfo.json', 'startingpitchers.json', 'linescore.json', 'scorebug', 'commentary'):
        assert client.get(f'/api/{page}').status_code in (200, 404), page
    assert play(client, 'hit', type='double')['success'] and g['away']['score']['H'] == 1


def test_other_files_beside_the_saved_games(client, saves):
    setup_game(client)
    play(client, 'hit', type='hr'), play(client, 'save-game')
    for name, inside in (('a.json', '[]'), ('b.json', '{"away": 5}'), ('c.json', '{"half'), ('d.json', '{}')):
        with open(os.path.join(sb.GAMES_DIR, name), 'w') as f:
            f.write(inside)
        assert not play(client, f'load-game/{name}')['success'] and sb.game_state['away']['score']['R'] == 1
    assert [g['away_team'] for g in client.get('/api/list-games').get_json()['games']] == ['London Majors']


def test_a_damaged_save_never_hides_a_good_one(client, saves):
    setup_game(client)
    play(client, 'hit', type='hr')
    crash(client)
    sb.unfinished_game = None
    with open(sb.AUTOSAVE_PATH, 'w') as f:
        f.write('{"game": {')
    sb.find_unfinished_game()
    assert sb.unfinished_game['game']['away']['score']['R'] == 1 and os.path.exists(sb.AUTOSAVE_PATH + '.unreadable')


def test_only_one_scoreboard_runs_at_a_time(monkeypatch):
    import socket
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        monkeypatch.setattr(sb, 'PORT', s.getsockname()[1])
        assert not sb.already_running()
        s.listen()
        assert sb.already_running()


def test_the_test_buttons_say_when_vmix_is_not_there(client, monkeypatch):
    test = lambda: play(client, 'vmix-config/test')
    monkeypatch.setattr(sb, 'vmix_config', dict(sb.vmix_config, enabled=True))
    assert test() == {'success': True}
    monkeypatch.setattr(fake_get, 'vmix_ok', False)
    assert not test()['success'] and test()['error']
    sb.vmix_config['enabled'] = False
    assert test()['error'] == 'vMix triggers are turned off'


def test_the_lettering_is_kept_here(client):
    page = client.get('/fonts/fonts.css')
    names = re.findall(r'url\(([^)]+)\)', page.text)
    assert page.mimetype == 'text/css' and names
    for name in {n.strip('\'"').rsplit('/', 1)[-1] for n in names}:
        font = client.get(f'/fonts/{name}')
        assert font.status_code == 200 and font.mimetype == 'font/woff2'
    assert client.get('/fonts/..%2fconfig.json').status_code == 404
    for name in ('index', 'stats', 'graphics', 'rundown', 'gameday', 'social', 'onair', 'scorebug'):
        with open(f'{name}.html', encoding='utf-8') as f:
            assert 'fonts.googleapis.com' not in f.read(), name


# ── How a game ends ──────────────────────────────────────────────────────────
def late(c, inning=9, top=False, away=2, home=2, innings=9, **bases):
    """A game in one of its last innings, with the runs already in from before."""
    play(c, 'reset')
    setup_game(c, innings=innings)
    play(c, 'ball'), play(c, 'reset-count')
    g = sb.game_state
    for side, runs in (('away', away), ('home', home)):
        g[side]['score']['R'], g[side]['inning_runs'] = runs, [runs] + [0] * (inning - 2 + (side == 'away' and not top))
    g.update(inning=inning, top_inning=top)
    on_base(**bases)
    sb.undo_history.clear()
    return g


def finals(g):
    return [e['text'] for e in g['highlights'] if e['kind'] == 'final']


@pytest.fixture
def wait_over(monkeypatch):
    """Ends the wait after a third out or a walk-off, for changes that were called off too. A real wait can run out before a slow computer presses."""
    waits, timer = [], sb.threading.Timer
    def start(delay, run, *args, **kwargs):
        if delay == sb.INNING_DELAY:
            waits.append(run)
        return timer(delay, run, *args, **kwargs)
    monkeypatch.setattr(sb.threading, 'Timer', start)
    def over():
        while waits:
            waits.pop(0)()
    return over


def test_a_walk_off_ends_the_game_by_itself(client, wait_over):
    g = late(client, second='Hitter9')
    said = play(client, 'hit', type='single')
    assert not g['walk_off'] and 'note' not in said                     # the run isn't in yet
    said = play(client, 'move-runner', **{'from': 'third', 'to': 'scores'})
    assert g['walk_off'] and said['note'] == 'That wins it. The game goes final in 15 seconds' and not g['game_final']
    wait_over()
    assert g['game_final']
    assert (g['inning'], g['top_inning'], g['home']['score']['R'], g['home']['inning_runs'][-1]) == (9, False, 3, 1)
    assert finals(g) == ['Final: Majors 2, Barnstormers 3']
    for press, sent in (('ball', {}), ('hit', {'type': 'hr'}), ('runner-out', {'base': 'first'}), ('manual-out', {}), ('next-batter', {}), ('change-inning', {})):
        assert play(client, press, **sent)['error'] == 'The game is final. Press Undo or Manual Inning if it should go on'
    play(client, 'undo')
    assert not sb.game_state['game_final'] and not finals(sb.game_state) and sb.game_state['home']['score']['R'] == 2


def test_a_walk_off_can_be_taken_back_or_played_on(client, wait_over):
    later = lambda: wait_over() or sb.game_state['game_final']
    late(client)
    play(client, 'hit', type='hr')
    assert sb.game_state['walk_off']
    play(client, 'undo')
    assert not later() and not sb.game_state.get('walk_off')
    # Another pitch means it goes on, and from then on only the third out or the scorer ends it
    play(client, 'hit', type='hr'), play(client, 'ball')
    assert not later()
    play(client, 'hit', type='hr')
    assert not later()
    # A run put up by mistake and taken off again
    late(client)
    play(client, 'team-score', team='home', stat='R', delta=1)
    assert sb.game_state['walk_off']
    play(client, 'team-score', team='home', stat='R', delta=-1)
    assert not later() and not sb.game_state['walk_off']


@pytest.mark.parametrize('press, sent', [('move-runner', {'from': 'third', 'to': 'scores', 'is_steal': True}), ('advance-all-runners', {}), ('walk', {}), ('sac-fly', {})])
@pytest.mark.parametrize('inning, innings', [(9, 9), (12, 9), (7, 7)])
def test_every_way_to_walk_it_off(client, monkeypatch, press, sent, inning, innings):
    monkeypatch.setattr(sb, 'INNING_DELAY', .05)
    g = late(client, inning=inning, innings=innings, first='Hitter7', second='Hitter8', third='Hitter9')
    play(client, press, **sent)
    assert wait_for(lambda: g['game_final']) and (g['inning'], g['home']['score']['R']) == (inning, 3)


def test_no_walk_off_before_the_last_inning_or_for_a_team_that_led(client):
    g = late(client, inning=8)
    play(client, 'hit', type='hr')
    assert not g['walk_off']
    late(client, top=True)
    play(client, 'hit', type='hr')
    assert not sb.game_state.get('walk_off')
    late(client, away=2, home=3)                    # put in by hand, so the bottom of the 9th is played although they lead
    play(client, 'hit', type='hr')
    assert not sb.game_state.get('walk_off')


def test_a_walk_off_that_was_waiting_goes_on_after_a_restart(client, saves, monkeypatch):
    late(client)
    play(client, 'hit', type='hr')
    crash(client)
    monkeypatch.setattr(sb, 'INNING_DELAY', .1)
    play(client, 'resume', resume=True)
    assert wait_for(lambda: sb.game_state['game_final']) and sb.game_state['home']['score']['R'] == 3
    assert not sb.game_state['walk_off']


@pytest.mark.parametrize('press, sent, over', [('next-batter', {}, False), ('manual-inning', {'inning': 9, 'top': False}, False), ('change-inning', {}, True)])
def test_the_scorer_can_decide_before_the_walk_off_does(client, wait_over, press, sent, over):
    late(client)
    play(client, 'hit', type='hr'), play(client, press, **sent)
    for _ in range(2):
        assert sb._advance is None and not sb.game_state['walk_off'] and sb.game_state['game_final'] is over
        wait_over()


def test_seven_innings(client):
    # The home team leads after the top of the 7th
    g = late(client, inning=7, top=True, away=1, home=2, innings=7)
    play(client, 'change-inning')
    assert g['game_final'] and drawn(client, 'linescore')['graphic']['title'] == 'Final (7 innings)' and drawn(client, 'summary')['graphic']['tag'] == 'Final/7'
    # A win for the visitors needs the bottom too
    g = late(client, inning=7, top=True, away=3, home=2, innings=7)
    play(client, 'change-inning')
    assert not g['game_final']
    play(client, 'change-inning')
    assert g['game_final'] and g['inning'] == 7
    # Level after seven, so it goes on
    g = late(client, inning=7, innings=7)
    play(client, 'change-inning')
    assert (g['inning'], g['top_inning'], g['game_final']) == (8, True, False)
    # Nine is the usual, and anything else in the box counts as that
    setup_game(client, innings='seven')
    assert sb.regulation() == 9
    late(client, inning=7, top=True, away=1, home=2)
    play(client, 'change-inning')
    assert not sb.game_state['game_final']


def test_ads_for_seven_innings():
    import ads
    clips = [{'name': f'{n}.mp4', 'sponsor': n, 'per_game': 3, 'seconds': 30, 'on': True, 'dates': ''} for n in ('A', 'B', 'C')]
    coming, short, _ = ads.plan(clips, [], ads.PRE, 60, {}, last=13)
    assert [n for n in coming if n != ads.POST][-1] <= 13 and not any(13 < n < ads.POST for n in coming)
    assert not short and sum(names.count('A.mp4') for names in coming.values()) >= 3


def test_a_game_that_is_called(client):
    setup_game(client)
    assert play(client, 'end-game')['error'] == 'The game has not started yet' and not sb.game_state['game_final']
    # In the middle of the 6th, with runners on and two strikes
    g = late(client, inning=6, top=True, away=4, home=2, first='Player8')
    play(client, 'strike')
    assert play(client, 'end-game')['success'] and g['game_final']
    assert (g['inning'], g['top_inning'], g['strikes'], g['bases']) == (6, True, 0, sb.empty_bases())
    assert drawn(client, 'linescore')['graphic']['title'] == 'Final (6 innings)' and len(finals(g)) == 1
    play(client, 'end-game')                        # a second tap changes nothing
    assert len(finals(sb.game_state)) == 1
    play(client, 'undo')
    assert not sb.game_state['game_final'] and (sb.game_state['strikes'], sb.game_state['bases']['first']) == (1, 'Player8')


def test_a_game_called_between_innings_ends_where_it_was_played(client):
    # During the wait after the third out, and after the sides have changed
    for waited in (False, True):
        g = late(client, inning=5, top=False, away=4, home=2)
        g['outs'] = 2
        play(client, 'fly-out')
        if waited:
            play(client, 'next-batter')
            assert (g['inning'], g['top_inning']) == (6, True)
        play(client, 'end-game')
        g = sb.game_state
        assert g['game_final'] and (g['inning'], g['top_inning']) == (5, False) and sb._advance is None
        assert drawn(client, 'linescore')['graphic']['title'] == 'Final (5 innings)' and len(finals(g)) == 1
        play(client, 'undo')
        assert not sb.game_state['game_final']


def test_the_last_out_puts_one_final_in_the_log(client, monkeypatch):
    monkeypatch.setattr(sb, 'INNING_DELAY', .1)
    g = late(client, away=2, home=1)
    g['outs'] = 2
    play(client, 'fly-out')
    assert wait_for(lambda: g['game_final'] and finals(g))
    time.sleep(.05)                     # long enough for a second one to show
    assert len(finals(g)) == 1


# ── Presses that used to go wrong ────────────────────────────────────────────
def test_outs_or_an_inning_put_right_by_hand_stop_the_change_of_sides(client, wait_over):
    for press, sent, after in (('reset-outs', {}, (1, True)), ('manual-inning', {'inning': 4, 'top': True}, (4, True))):
        setup_game(client)
        sb.game_state.update(inning=1, top_inning=True, outs=2)
        play(client, 'fly-out')
        assert sb._advance['action'] == 'inning_change'
        play(client, press, **sent)
        wait_over()
        assert (sb.game_state['inning'], sb.game_state['top_inning']) == after and sb.game_state['outs'] == 0


def test_two_runners_are_never_on_one_base(client):
    setup_game(client)
    on_base(first='Player8', second='Player9')
    assert play(client, 'move-runner', **{'from': 'first', 'to': 'second'}) == {'success': False, 'error': 'Player9 is on second. Move that runner first'}
    assert play(client, 'move-runner', **{'from': 'third', 'to': 'scores'})['error'] == 'No runner on third'
    assert sb.game_state['bases'] == {'first': 'Player8', 'second': 'Player9', 'third': None}


def test_a_second_tap_on_runner_out_is_not_a_second_out(client):
    setup_game(client)
    on_base(first='Player8')
    assert play(client, 'runner-out', base='first')['success']
    assert play(client, 'runner-out', base='first') == {'success': False, 'error': 'No runner on first'} and sb.game_state['outs'] == 1


@pytest.mark.parametrize('press', ['walk', 'hbp'])
def test_a_walk_or_hit_batter_ends_on_a_ball(client, press):
    setup_game(client)
    play(client, press)
    p = sb.game_state['home']['pitchers'][0]
    assert (p['pitch_count'], p['balls'], p['strikes']) == (1, 1, 0)


def test_new_game_forgets_the_last_one(client):
    setup_game(client)
    play(client, 'hit', type='single')
    sb.game_state.update(last_milestone={**sb.game_state['last_milestone'], 'text': 'x', 'player_name': 'Somebody'}, walk_off=True)
    play(client, 'reset')
    g = sb.game_state
    assert g['last_milestone'] == sb.NEW_GAME['last_milestone'] and not g['walk_off'] and sb._advance is None
    assert not any(p.get('turns') for s in ('away', 'home') for p in g[s]['lineup'])


def test_new_game_takes_graphics_about_the_old_one_off(slabs):
    late(slabs, away=4, home=3)
    play(slabs, 'change-inning')
    slabs.post('/api/graphics/live', json={'preset': 'linescore'})
    slabs.get('/api/slab/show?preset=linescore')
    assert on_air(slabs)['on'] and on_air(slabs)['graphic']['title'] == 'Final'
    play(slabs, 'reset')
    assert not on_air(slabs)['on']
    # The holding screens aren't about the game
    setup_game(slabs)
    slabs.get('/api/slab/show?preset=starting-soon')
    assert on_air(slabs)['on']
    play(slabs, 'reset')
    assert sb.slabs.on_air


def test_new_game_leaves_only_the_starter(slabs):
    setup_game(slabs)
    play(slabs, 'ball')
    play(slabs, 'add-player-entry', team='home', role='pitcher', name='Old Reliever', number='50')
    play(slabs, 'reset')
    assert [p['name'] for p in sb.game_state['home']['pitchers']] in ([], ['Bo Bullpen'])
    setup_game(slabs)
    setup_game(slabs, home={'name': 'Barnstormers', 'pitcher': {'name': 'Changed Mind', 'number': '32'}})     # picked again before the first pitch
    assert [p['name'] for p in sb.game_state['home']['pitchers']] == ['Changed Mind']
    play(slabs, 'ball')
    play(slabs, 'add-player-entry', team='home', role='pitcher', name='New Arm', number='51')
    assert [p['name'] for p in sb.game_state['home']['pitchers']] == ['Changed Mind', 'New Arm']


@pytest.mark.parametrize('between', [None, ('manual-inning', {'inning': 1, 'top': True}), ('set-batter', {'index': 0}), ('reset-count', {})])
def test_a_strikeout_after_a_pinch_hitter_with_two_strikes(client, between):
    setup_game(client)
    play(client, 'strike'), play(client, 'strike')
    play(client, 'add-player-entry', team='away', role='batter', name='Pinch Hitter', number='60', index=0)
    if between:
        play(client, between[0], **between[1])
    assert play(client, 'strikeout')['success']
    lines = sb.game_state['away']['lineup'] + sb.game_state['away']['substituted_players']
    struck = [p['name'] for p in lines if p['game_stats']['K']]
    assert len(struck) == 1 and (not between or struck[0] == sb.game_state['away']['lineup'][0]['name'])


def test_a_line_put_right_by_hand_adds_up(client):
    setup_game(client)
    play(client, 'edit-player-stats', team='away', index=0, at_bats=3, hits=1)
    p = away(0)
    assert (p['at_bats'], p['hits']) == (3, 1) and p['plate_appearances'] >= 3
    play(client, 'edit-player-stats', team='away', index=0, at_bats=3, hits=2, game_stats={'BB': 1, '1B': 1, 'HR': 1})
    assert away(0)['plate_appearances'] == 4


def test_a_forced_in_run_can_be_a_milestone(slabs, monkeypatch):
    found = []
    monkeypatch.setattr(sb, 'check_milestones_for_player', lambda p, **more: found.append((p['name'], more)))
    setup_game(slabs)
    on_base(first='Player7', second='Player8', third='Player9')
    play(slabs, 'walk')
    assert ('Away Player1', {'delta_rbi': 1}) in found


# ── A play the CBL posts before it is scored here ────────────────────────────
def test_a_run_a_steal_and_an_out_the_cbl_posts_first_count_once(client):
    g, (first, second, *_), pitcher = live_night(client)
    try:
        play(client, 'hit', type='single'), play(client, 'next-batter')
        sb.live_apply(box([line(ab=1, h=1, sb=1), line('Away Player2')], [line('Bo Bullpen', outs=0, h=1)]))
        play(client, 'move-runner', **{'from': 'first', 'to': 'second', 'is_steal': True})
        assert g['bases']['second'] == 'Player1' and first['sb'] == 1
        play(client, 'move-runner', **{'from': 'second', 'to': 'third', 'is_steal': True})         # this one it doesn't have yet
        assert first['sb'] == 2
        sb.live_apply(box([line(ab=1, h=1, sb=2, r=1), line('Away Player2')], [line('Bo Bullpen', outs=0, h=1, r=1)]))
        play(client, 'move-runner', **{'from': 'third', 'to': 'scores', 'rbi': False})
        assert (g['away']['score']['R'], first['runs'], pitcher['runs_allowed']) == (1, 1, 1)
        on_base(first='Player9')
        sb.live_apply(box([line(ab=1, h=1, sb=2, r=1), line('Away Player2')], [line('Bo Bullpen', outs=1, h=1, r=1)]))
        play(client, 'runner-out', base='first')
        assert g['outs'] == 1 and pitcher['outs_recorded'] == 1
        play(client, 'manual-out')
        assert g['outs'] == 2 and pitcher['outs_recorded'] == 2
    finally:
        sb.live_disconnect()


def test_connecting_while_the_cbl_is_a_batter_ahead(client):
    setup_game(client)
    play(client, 'hit', type='single'), play(client, 'next-batter')
    g = sb.game_state
    sb.live_status.update(enabled=True, first_sync=True, team_hits=True)
    try:
        sb.live_apply(box([line(ab=1, h=1), line('Away Player2', ab=1, h=1)], [line('Bo Bullpen', outs=0, h=2)]))
        play(client, 'hit', type='single')
        assert (away(1)['hits'], away(1)['plate_appearances'], g['away']['score']['H'], g['home']['pitchers'][0]['hits_allowed']) == (1, 1, 2, 2)
    finally:
        sb.live_disconnect()


def test_a_late_box_score_does_not_take_a_run_off_the_pitcher():
    p = {**sb.init_pitcher(), 'name': 'Bo Bullpen', 'outs_recorded': 2, 'runs_allowed': 1, 'strikeouts': 2}
    older = line('Bo Bullpen', outs=2, r=0, k=1)
    for version, now in ((1, 100), (1, 500), (2, 120)):
        assert live_stats.merge_pitcher(p, older, version, now=now) is None and (p['runs_allowed'], p['strikeouts']) == (1, 2)
    live_stats.merge_pitcher(p, older, 2, now=100 + live_stats.HOLD_SECONDS)             # still there after a minute, so it was a correction
    assert (p['runs_allowed'], p['strikeouts']) == (0, 1)


def test_nobody_gets_a_teammates_line():
    players, lines = [{'name': 'Tom Smith'}, {'name': 'Tim Smith'}, {'name': 'T. Jones'}], [line('Tom Smith', h=2), line('Tim Jones', h=1)]
    assert [l and l['h'] for _, l in live_stats.own_lines(players, lines)] == [2, None, 1]
    assert live_stats.find_line({'name': 'Smith'}, [line('Tom Smith'), line('Tim Smith')]) is None


# ── Names, however they are typed ────────────────────────────────────────────
@pytest.mark.parametrize('name, first, last', [
    ('Al Arm', 'Al', 'Arm'), ('Mary Jane Watson', 'Mary Jane', 'Watson'), ('Eduardo De Oleo', 'Eduardo', 'De Oleo'), ('Eddy De La Rosa', 'Eddy', 'De La Rosa'),
    ('De La Rosa', '', 'De La Rosa'), ('Andy St. Gelais', 'Andy', 'St. Gelais'), ('Cam Bauer Jr.', 'Cam', 'Bauer Jr.'), ('Ichiro', '', 'Ichiro'), ('', '', ''), (None, '', '')])
def test_first_and_last_names(name, first, last):
    assert live_stats.split_name(name) == (first, last)


def test_one_name_typed_many_ways(client):
    same = lambda *names: len({live_stats.plain(n) for n in names}) == 1
    assert same("Shaun O'Farrell", 'Shaun O’Farrell', 'shaun ofarrell', "O'Farrell, Shaun", ' Shaun  O`Farrell ')
    assert same('José Peña', 'Jose Pena', 'Peña, José') and same('Cam Bauer Jr.', 'Cam Bauer, Jr.', 'CAM BAUER JR')
    assert live_stats.bare('Cam Bauer III') == live_stats.bare('Cam Bauer') == 'cam bauer'
    table = {'jake smith': 1, 'cam bauer': 2, 'luis de la rosa': 3, 'tom jones': 4, 'tim jones': 5, 'joshua reid': 6}
    row = lambda name: sb.season_row(table, name)
    assert [row(n) for n in ('J. Smith', 'Cam Bauer Jr.', 'Luis De La Rosa', 'De La Rosa', 'Josh Reid')] == [1, 2, 3, 3, 6]
    # Never another player's numbers
    assert [row(n) for n in ('Jason Smith', 'T. Jones', 'Jones', 'Bob Bauer', '', None)] == [None] * 6


def test_two_players_who_could_be_the_name_on_the_card():
    def read(name, *roster):
        p = lineup_photo._match({'name': name}, list(roster))
        return p['name'] if p['matched'] else None
    assert read('T. Smith', 'Tom Smith', 'Al Arm') == 'Tom Smith' and read('T. Smith', 'Tom Smith', 'Tim Smith') is None
    assert read('Smith', 'Tom Smith', 'Tim Smith') is None and read('De La Rosa', 'Luis De La Rosa', 'Al Rosa') == 'Luis De La Rosa'
    assert read('Bauer Jr.', 'Cam Bauer Jr.') == 'Cam Bauer Jr.' and read('Tom Smyth', 'Tom Smith') == 'Tom Smith'
    assert read('.', 'Tom Smith') is None and read('', 'Tom Smith') is None and read('-', ) is None


# ── Season numbers for each new game ─────────────────────────────────────────
def test_season_numbers_are_read_again_until_the_first_pitch(client, monkeypatch):
    def cbl(hr):
        st = {**dict.fromkeys((*sb.BATTER_SEASON_KEYS, 'season_runs'), 0), 'season_ab': 40, 'season_h': 10, 'season_hr': hr}
        monkeypatch.setattr(sb, '_batting_cache_full', {'away player1': st, 'away player2': dict(st)})
        monkeypatch.setattr(sb, '_pitching_season_cache_full', {'bo bullpen': {'season_era': hr + .5}})
    for load in ('_load_batting_season_stats', '_load_pitching_season_stats'):
        monkeypatch.setattr(sb, load, lambda: True)
    monkeypatch.setattr(sb, 'read_career', lambda kind: True)
    monkeypatch.setattr(sb, 'find_career', lambda kind, name, retry=False: None)
    monkeypatch.setattr(sb, '_batting_season_loaded', True), monkeypatch.setattr(sb, '_pitching_season_cache_loaded', True)
    setup_game(client)
    settle()
    has = lambda: (away(0)['season_hr'], away(1)['season_hr'], sb.game_state['home']['pitchers'][0].get('season_era'))
    for hr in (4, 5):
        cbl(hr), sb.read_numbers()
        assert has() == (hr, hr, hr + .5)
    play(client, 'update-player', team='away', index=1, field='season_hr', value=12)       # typed in, so it is kept
    cbl(6), sb.read_numbers()
    assert has() == (6, 12, 6.5)
    play(client, 'ball')
    cbl(7), sb.read_numbers()
    assert has() == (6, 12, 6.5)                        # today's are added to these, so they stay put
    # The second game of a doubleheader
    play(client, 'reset'), setup_game(client)
    settle()
    sb.read_numbers()
    assert has() == (7, 7, 7.5)


def test_an_empty_answer_does_not_wipe_the_season(monkeypatch):
    monkeypatch.setattr(sb, '_batting_season_loaded', True), monkeypatch.setattr(sb, '_batting_cache_full', {'al arm': {}})
    monkeypatch.setattr(sb, '_pitching_season_cache_loaded', True), monkeypatch.setattr(sb, '_pitching_season_cache_full', {'al arm': {}})
    for answer in (({}, {}), None):
        monkeypatch.setattr(sb, '_fetch_batting_season', lambda season: answer), monkeypatch.setattr(sb, '_fetch_pitching_season', lambda season: answer)
        assert not sb._load_batting_season_stats() and not sb._load_pitching_season_stats()
        assert sb._batting_cache_full and sb._pitching_season_cache_full


# ── Odd answers from the CBL and the weather service ─────────────────────────
def test_odd_values_from_the_cbl_are_left_out():
    odd = {'hits': '7', 'era': 'n/a', 'wins': True, 'walks': -2, 'runDifferential': -5, 'rbi': None, 'fullName': 44, 'teamName': ['x'], 'gameDate': 'TBD',
           'date': '2027-05-15T19:05', 'player': 'x', 'advancedBatting': {'obp': float('nan'), 'slg': 0.5}, 'stats': [{'homeRuns': 'two'}, 'junk']}
    assert cbl_feed.tidy(odd) == {'hits': 7, 'runDifferential': -5, 'rbi': None, 'fullName': '44', 'date': '2027-05-15T19:05',
                                  'advancedBatting': {'slg': 0.5}, 'stats': [{}, 'junk']}
    assert cbl_feed.rows({'stats': [1, {'a': 1}, None]}, 'stats') == [{'a': 1}] and cbl_feed.rows([], 'stats') == cbl_feed.rows({'stats': 'x'}, 'stats') == []
    assert cbl_feed.group({'a': 5}, 'a') == cbl_feed.group(None, 'a') == {}
    games = cbl_feed.by_name([{'awayTeam': {'name': 'Barrie Baycats'}, 'homeTeam': 'Guelph Royals'}, {'awayTeam': 7, 'homeTeam': {}}])
    assert [(g['awayTeam'], g['homeTeam']) for g in games] == [('Barrie Baycats', 'Guelph Royals'), ('', '')]


def answers(monkeypatch, reply):
    monkeypatch.setattr(sb.http_requests, 'get', lambda *a, **k: types.SimpleNamespace(ok=True, status_code=200, json=lambda: reply))


def test_one_odd_row_does_not_cost_everyone_their_stats(client, monkeypatch):
    rows = ['junk', None, {'fullName': None, 'hits': 3}, {'fullName': 'Odd One', 'hits': {}, 'atBats': 'many', 'teamId': 5},
            {'fullName': 'Good One', 'teamName': 'London Majors', 'hits': 3, 'atBats': 10, 'homeRuns': 2, 'era': 1.5, 'inningsPitched': 6.0}]
    monkeypatch.setattr(sb, '_roster_only', lambda *a, **k: [])
    answers(monkeypatch, {'stats': rows})
    batting, pitching = sb._fetch_batting_season('2027 Summer'), sb._fetch_pitching_season('2027 Summer')
    assert batting[1]['good one']['season_hr'] == 2 and pitching[1]['good one']['season_era'] == 1.5 and batting[1]['odd one']['season_ab'] == 0
    for reply in ([], 'x', None, {'stats': 5}, {'error': 'down'}):
        answers(monkeypatch, reply)
        assert not (sb._fetch_pitching_season('2027 Summer') or ({}, {}))[1]


@pytest.mark.parametrize('season', [None, 5, 'Summer', '', ['2027 Summer']])
def test_an_odd_season_is_not_followed(monkeypatch, season):
    answers(monkeypatch, {'currentSeason': season})
    assert cbl_feed.current_season() == ''


def test_an_hour_the_weather_service_garbles(monkeypatch):
    import weather
    from datetime import datetime, timezone
    monkeypatch.setattr(weather, '_clock', lambda t: f'{t.hour}')
    odd = forecast_hour(20, 'warm', humidex=en([1]), lop=en({}), iconCode={'value': 'x', 'url': 7})
    data = {'hourlyForecastGroup': {'hourlyForecasts': [{**odd, 'condition': {'en': 5}, 'wind': 'strong'}, forecast_hour(21, 25), forecast_hour(22, 1e9)]}}
    f = weather.parse(data, datetime(2026, 7, 4, 19, tzinfo=timezone.utc))
    assert [f[f'hour{i}_temp'] for i in (1, 2, 3)] == ['', '25°', ''] and (f['hour1_condition'], f['hour1_wind'], f['hour1_rain_chance'], f['hour1_icon']) == ('', '', '', '')
    assert f['hour2_condition'] == 'Chance of thunderstorms'


def test_ordinals():
    assert [sb.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 9.0)] == ['1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '9th']


# ── Graphics and pages ───────────────────────────────────────────────────────
def test_player_full_screen_asks_for_stats_rather_than_words(slabs):
    g = shown(slabs, design='player', type='player', team='Barnstormers', name='Home Hitter1', role='bat', lines=[{'kind': 'text', 'text': 'From Chatham'}])
    assert (g['success'], g['graphic'], g['why']) == (True, None, 'Pick up to four stats')


def test_jersey_numbers_never_hold_up_a_lineup(monkeypatch):
    waits = []
    monkeypatch.setattr(sb, '_in_background', lambda what, load: types.SimpleNamespace(join=waits.append))
    assert sb.jersey_numbers('Nobody Yet') == {} and max(waits) <= 5


def test_practice_puts_the_screens_back(rehearsal):
    client, start = rehearsal
    client.post('/api/graphics/live', json={'preset': 'linescore'})
    sb.live_status['team_hits'] = False
    assert start()['success'] and sb.live_status['team_hits']
    client.post('/api/graphics/live', json={'preset': 'matchup'}), client.get('/api/slab/show')
    play(client, 'practice/end')
    assert sb.slabs.live(1)['slab']['design'] == 'linescore' and not sb.slabs.on_air and sb.live_status['team_hits'] is False


def test_the_window_lists_only_what_matters():
    import logging
    shows = lambda text: bool(sb._OnlyNews().filter(logging.LogRecord('w', 20, '', 0, text, (), None)))
    said = '10.0.0.8 - - [15/May/2027 19:05:00] "{} HTTP/1.1" {} -'.format
    assert not shows(said('GET /api/state', 200)) and not shows(said('GET /api/onair?screen=2', 200)) and not shows(said('GET /api/scorebug', 304))
    assert shows(said('GET /stats', 200)) and shows(said('POST /api/ball', 200)) and shows(said('GET /api/state', 500)) and shows(said('GET /', 200))


def test_a_game_set_up_after_midnight_has_the_new_date(client):
    sb.game_state['game_date'] = '2027-05-14'
    setup_game(client)
    today = sb.datetime.now().strftime('%Y-%m-%d')
    assert str(sb.game_state['game_date'])[:10] == today
    play(client, 'ball')
    sb.game_state['game_date'] = '2027-05-14'
    setup_game(client)                      # the setup saved again during a game that runs past midnight
    assert sb.game_state['game_date'] == '2027-05-14'


def test_seven_innings_and_umpires_stay_for_a_doubleheader_only(client):
    setup = lambda: client.get('/api/game-setup').get_json()['setup']
    setup_game(client, innings=7)
    assert setup()['innings'] == 7
    play(client, 'ball'), play(client, 'reset')
    assert setup()['innings'] == 7 and setup()['umpires']['home'] == 'Pat Plate'
    sb.game_state['setup']['day'] = '2027-05-15'                                    # the program was left open since then
    assert setup()['innings'] == 9 and not any(setup()['umpires'].values())
    setup_game(client, innings=setup()['innings'])
    length = next(c for c in client.get('/api/gameday').get_json()['checks'] if c['name'] == 'Length')
    assert sb.regulation() == 9 and length['detail'] == '9 innings, then a runner on second'


def test_a_milestone_is_in_the_auto_save_before_the_next_press(client):
    setup_game(client)
    play(client, 'hit', type='single')
    play(client, 'move-runner', **{'from': 'first', 'to': 'second', 'is_steal': True})
    settle()                            # it is worked out just after the press has been answered and saved
    said = sb.game_state['last_milestone']['label']
    assert said == '1st Stolen Base this Season' and sb.read_game(sb.AUTOSAVE_PATH)['game']['last_milestone']['label'] == said


@pytest.mark.parametrize('press', ['', 'change-inning', 'next-batter', 'end-game'])
@pytest.mark.parametrize('out', [True, False])
def test_undo_works_on_what_was_waiting_when_the_program_stopped(client, monkeypatch, press, out):
    """The play itself can't be undone after a restart, but the change of sides or the final it brings can."""
    g = late(client, away=2, home=2 if out else 3)
    if out:
        g['outs'] = 2
        play(client, 'strikeout')
    else:
        g['walk_off'] = True
    sb.restore_game(json.loads(json.dumps(g)))
    assert not sb.undo_history and sb._advance
    was = {k: json.dumps(g[k]) for k in ('inning', 'top_inning', 'outs', 'batter_done', 'walk_off', 'game_final')}
    if press:
        assert play(client, press)['success']
    else:
        sb._advance['timer'].function()
    moved_on = {k: json.dumps(g[k]) for k in was}
    assert moved_on != was and (g['game_final'] or press == 'next-batter' or out)
    assert play(client, 'undo')['success'] and {k: json.dumps(g[k]) for k in was} == was
    assert sb._advance and not sb.undo_history                              # and it is waiting again


# ── A new PC ──

def run_apart(folder, code, typed=''):
    """Python run on its own, in a copy of the program."""
    for f in os.listdir(ROOT):
        if f.endswith('.py'):
            shutil.copy(os.path.join(ROOT, f), folder)
    return subprocess.run([sys.executable, '-c', code], cwd=folder, input=typed, capture_output=True, text=True, timeout=60)


def test_opens_without_any_of_the_extras(tmp_path):
    done = run_apart(tmp_path, "import sys\nfor extra in ('anthropic', 'onnxruntime', 'numpy', 'PIL', 'reportlab'): sys.modules[extra] = None\n"
                               "import baseball_scoreboard\nprint('opened')")
    assert done.stdout.strip() == 'opened', done.stderr


@pytest.mark.parametrize('failed, says', [(0, 'Installed.'), (1, 'That did not work.')])
def test_a_pc_without_flask_offers_to_install_it(tmp_path, failed, says):
    done = run_apart(tmp_path, f"import runpy, subprocess, sys\nsys.modules['flask'] = None\nsubprocess.call = lambda line: print(line) or {failed}\n"
                               "runpy.run_path('baseball_scoreboard.py', run_name='__main__')", '\n\n')
    assert '(flask)' in done.stdout and 'requirements.txt' in done.stdout and says in done.stdout and not done.stderr


def test_the_launcher_opens_on_a_new_computer_and_installs_the_parts(tmp_path):
    done = run_apart(tmp_path, "import importlib.util, runpy, subprocess, sys\n"
                               "for name in {d.split('.')[0] for d in ('flask', 'flask_cors', 'requests', 'pystray', 'PIL', 'numpy', 'onnxruntime', 'anthropic', 'reportlab')}: sys.modules[name] = None\n"
                               "subprocess.call = lambda line: print('pip', line[-1])\nrunpy.run_path('launcher.py', run_name='__main__')")
    assert not done.stderr and 'requests' in done.stdout and 'requirements.txt' in done.stdout and 'That did not work' in done.stdout


def test_only_teams_that_still_play_are_offered(client, monkeypatch):
    monkeypatch.setattr(sb, '_team_assets', {t: {'teamId': t, 'teamName': n, 'logo': 'https://x.test/l.png'} for t, n in (('OTTAWAFATCATS', 'Ottawa Fat Cats'), ('GUELPHROYALS', 'Guelph Royals'))})
    offered = lambda: {t['name']: t for t in client.get('/api/teams').get_json()['teams']}
    assert set(offered()) >= {name for name, _ in sb.CBL_TEAM_NAMES.values()} and 'Ottawa Fat Cats' not in offered()
    assert offered()['Guelph Royals']['feed_logo'] == 'https://x.test/l.png' and offered()['Barrie Baycats']['abbr'] == 'BAR'
    client.post('/api/teams', json={'name': 'Ottawa Fat Cats', 'primary': '#112233', 'secondary': '#333333'})
    assert 'Ottawa Fat Cats' in offered()                       # still there for anyone who adds it


def test_teams_show_what_comes_with_them(client, monkeypatch):
    monkeypatch.setattr(sb, '_team_assets_loaded', True)
    monkeypatch.setattr(sb, '_team_assets', {'CHATHAMKENTBARNSTORMERS': {'teamName': 'Chatham-Kent Barnstormers', 'logo': 'https://x.test/l.png', 'logoDark': 'https://x.test/d.png', 'coverImage': ''}})
    team = lambda name: next(t for t in client.get('/api/teams').get_json()['teams'] if t['name'] == name)
    files = lambda name: {a['name']: a for a in team(name)['supplied']}
    ours = files('Chatham-Kent Barnstormers')
    assert ours['Logo']['url'] == 'https://x.test/l.png' and ours['Logo for dark backgrounds']['url'] == 'https://x.test/d.png' and 'Background' not in ours
    for name, _ in sb.CBL_TEAM_NAMES.values():                      # everything that comes with the scoreboard opens, for all nine
        have = files(name)
        assert {'Wordmark', 'City drawing', 'Replay wipe'} <= set(have), name
        for a in have.values():
            if a['url'].startswith('/'):
                assert client.get(a['url']).status_code == client.get(a['get']).status_code == 200, a
    assert 'Broadcast logo' in ours and 'Broadcast logo' not in files('Barrie Baycats')
    saved = client.post('/api/teams', json={'name': 'Chatham-Kent Barnstormers', 'primary': '#112233', 'secondary': '#333333'}).get_json()['team']
    assert not any(a['replaced'] for a in files('Chatham-Kent Barnstormers').values())
    assert team('Chatham-Kent Barnstormers')['saved'] and team('Chatham-Kent Barnstormers')['feed_logo'] == 'https://x.test/l.png'      # Game setup still has its logo
    up = client.post(f"/api/teams/{saved['id']}/assets", data={'file': (io.BytesIO(b'x'), 'mine.png'), 'kind': 'logo'}).get_json()
    assert up['success'] and {n for n, a in files('Chatham-Kent Barnstormers').items() if a['replaced']} == {'Logo', 'Logo for dark backgrounds'}
    client.post('/api/teams', json={'name': 'Visiting Nine', 'primary': '#112233', 'secondary': '#333333'})
    assert team('Visiting Nine')['supplied'] == [] and team('Visiting Nine')['feed_logo'] == ''


def test_the_check_says_why_the_photos_are_not_done(client, tmp_path, monkeypatch):
    setup_game(client)
    monkeypatch.setattr(sb, 'headshot_path', lambda team, name: 'photo.jpg')
    monkeypatch.setattr(sb, 'cut_out', lambda shot: False)
    says = lambda: next(c['detail'] for c in client.get('/api/gameday').get_json()['checks'] if c['name'] == 'Headshots')
    monkeypatch.setattr(sb.headshots, 'message', '')
    assert says() == '20 still having the background removed'
    shots = sb.Headshots(str(tmp_path))
    monkeypatch.setattr(shots, '_make', lambda source, done: (_ for _ in ()).throw(ImportError('onnxruntime')))
    shots.ready('http://cbl/a.png', 'Al Smith')
    assert wait_for(lambda: shots.message)
    monkeypatch.setattr(sb.headshots, 'message', shots.message)
    assert says().startswith('Background removal is not installed. Run: python -m pip install onnxruntime')


# ── A doubleheader ──

def cbl_has(monkeypatch, gp, ab, h, hr, games, outs, er, k):
    """The CBL's season numbers for one batter and one pitcher, in both places they are read from."""
    row = {'fullName': 'Home Hitter1', 'teamName': 'Chatham-Kent Barnstormers', 'teamId': 'CHATHAMKENTBARNSTORMERS', **{f'season_{x}': 0 for x in ('2b', '3b', 'rbi', 'sb', 'bb', 'hbp', 'runs')},
           'season_gp': gp, 'season_ab': ab, 'season_h': h, 'season_hr': hr, 'season_avg': sb._fmt_avg(h, ab), 'season_obp': '.300', 'season_slg': '.400', 'season_ops': '.700'}
    arm = {**row, 'fullName': 'Bo Bullpen', 'season_games': games, 'season_gs': games, 'season_w': 1, 'season_l': 0, 'season_saves': 0, 'season_k': k, 'season_bb': 0, 'season_h': 0,
           'season_ip': float(sb.cbl_feed.ip_from_outs(outs)), 'season_era': round(27 * er / outs, 2), 'season_whip': 0}
    year = int(sb.season_year(sb.SUPABASE_SEASON))
    blank = lambda kind: {'outs': 0, **dict.fromkeys(sb.cbl_feed.CAREER_COLUMNS[kind], 0)}
    seasons = {'batting': {'home hitter1': {'fullName': 'Home Hitter1', 'position': 'CF', 'years': {
                   year - 1: {**blank('batting'), 'career_games': 30, 'career_ab': 100, 'career_h': 30, 'career_hr': 5},
                   year: {**blank('batting'), 'career_games': gp, 'career_ab': ab, 'career_h': h, 'career_hr': hr}}}},
               'pitching': {'bo bullpen': {'fullName': 'Bo Bullpen', 'position': 'P', 'years': {
                   year: {**blank('pitching'), 'outs': outs, 'career_p_games': games, 'career_gs': games, 'career_w': 1, 'career_k': k, 'career_er': er}}}}}
    def load():
        for name, value in (('_batting_cache_full', {'home hitter1': row}), ('_batting_season_loaded', True), ('_pitching_season_cache_full', {'bo bullpen': arm}),
                            ('_pitching_season_cache_loaded', True), ('_career_seasons', seasons), ('_career', {kind: sb.build_career(kind, seasons[kind], None) for kind in seasons})):
            monkeypatch.setattr(sb, name, value)
        return True
    load()
    monkeypatch.setattr(sb, '_load_batting_season_stats', load)
    monkeypatch.setattr(sb, '_load_pitching_season_stats', lambda: True)
    monkeypatch.setattr(sb, 'read_career', lambda kind: True)


def play_game_one(c, monkeypatch):
    """Home Hitter1 homers and strikes out, and Bo Bullpen gets three outs with two runs in, one of them earned."""
    cbl_has(monkeypatch, gp=10, ab=40, h=10, hr=4, games=3, outs=27, er=3, k=9)
    setup_game(c, innings=7)
    settle()
    hitter, arm = sb.game_state['home']['lineup'][0], sb.game_state['home']['pitchers'][0]
    assert (hitter['season_hr'], hitter['career_hr'], arm['season_k'], arm['career_k']) == (4, 9, 9, 9)
    hitter.update(at_bats=2, plate_appearances=2, hits=1, rbi=1, runs=1)
    hitter['game_stats'].update(HR=1, K=1)
    sb.game_state['home']['lineup'][1].update(at_bats=1, plate_appearances=1, hits=1)         # someone the CBL has no line for yet
    sb.game_state['home']['lineup'][1]['game_stats']['1B'] = 1
    arm.update(pitch_count=20, outs_recorded=3, strikeouts=2, runs_allowed=2, unearned=1, hits_allowed=1)
    sb.game_state.update(inning=7, record={'ahead': 'home', 'win': 'Bo Bullpen', 'loss': 'Al Arm'}, game_final=True)
    c.post('/api/reset')


def game_two(c, **over):
    sb.read_numbers()
    setup_game(c, innings=7, **over)
    settle()
    return sb.game_state['home']['lineup'], sb.game_state['home']['pitchers'][0]


def test_game_one_of_a_doubleheader_joins_the_season(client, monkeypatch):
    play_game_one(client, monkeypatch)
    lineup, arm = game_two(client)
    hitter, new = lineup[0], lineup[1]
    assert (hitter['season_gp'], hitter['season_ab'], hitter['season_h'], hitter['season_hr'], hitter['season_avg'], hitter['season_rbi'], hitter['season_r']) == (11, 42, 11, 5, '.262', 1, 1)
    assert (hitter['career_games'], hitter['career_ab'], hitter['career_h'], hitter['career_hr']) == (41, 142, 41, 10)
    assert (hitter['at_bats'], hitter['hits'], hitter['game_stats']['HR']) == (0, 0, 0)       # today starts again
    assert (new['season_gp'], new['season_ab'], new['season_avg'], new['career_games'], new['career_h']) == (1, 1, '1.000', 1, 1)
    assert (arm['season_games'], arm['season_gs'], arm['season_w'], arm['season_ip'], arm['season_k'], arm['season_era']) == (4, 4, 2, 10.0, 11, 3.6)
    assert (arm['career_k'], arm['career_w'], arm['career_ip'], arm['career_era']) == (11, 2, '10.0', '3.60')
    assert [f[:3] for f in sb.leaders('HR', 'season')][0] == (5, '5', 'Home Hitter1')
    assert client.get('/api/game-setup').get_json()['first_game'] == {'on': True, 'score': 'LDN 0, CKB 0'}
    assert 'first_game' not in client.get('/api/state').get_json()
    assert next(x['detail'] for x in sb.pre_game_checks() if x['name'] == 'Doubleheader').startswith("Game one's stats added here for")


def test_game_one_is_not_counted_twice_once_the_cbl_has_it(client, monkeypatch):
    play_game_one(client, monkeypatch)
    cbl_has(monkeypatch, gp=11, ab=42, h=12, hr=5, games=4, outs=30, er=4, k=11)              # the scorer gave him another hit
    lineup, arm = game_two(client)
    assert (lineup[0]['season_gp'], lineup[0]['season_h'], lineup[0]['season_hr'], lineup[0]['career_hr'], lineup[0]['career_games']) == (11, 12, 5, 10, 41)
    assert (arm['season_games'], arm['season_k'], arm['career_k'], arm['season_ip']) == (4, 11, 11, 10.0)
    assert lineup[1]['season_ab'] == 1                                                        # still only here


def test_the_cbl_posting_game_one_during_game_two_changes_nothing(client, monkeypatch):
    play_game_one(client, monkeypatch)
    lineup, arm = game_two(client)
    client.post('/api/ball')
    cbl_has(monkeypatch, gp=11, ab=42, h=11, hr=5, games=4, outs=30, er=4, k=11)
    sb.read_numbers()
    sb.fill_in_stats()
    assert (lineup[0]['season_hr'], lineup[0]['career_hr'], arm['season_k'], arm['career_k']) == (5, 10, 11, 11)
    assert sb.fetch_batter_season_stats('Home Hitter1')['season_hr'] == 5 and sb.find_career('batting', 'Home Hitter1')['career_hr'] == 10


def test_game_one_can_be_left_out_and_put_back(client, monkeypatch):
    play_game_one(client, monkeypatch)
    for tick, hr in ((False, 4), (True, 5)):
        lineup, arm = game_two(client, first_game=tick)
        assert (lineup[0]['season_hr'], lineup[0]['career_hr']) == (hr, hr + 5)
    client.post('/api/ball')
    lineup, arm = game_two(client, first_game=False)                                          # even once it is under way
    assert (lineup[0]['season_hr'], arm['season_k']) == (4, 9)


def test_game_one_is_kept_through_a_restart(client, monkeypatch):
    play_game_one(client, monkeypatch)
    sb.game_state['first_game'] = {}
    sb.keep_first_game({})
    assert game_two(client)[0][0]['season_hr'] == 5


def test_what_is_not_a_doubleheader(client, monkeypatch):
    play_game_one(client, monkeypatch)
    first = sb.game_state['first_game']
    first['day'] = '2020-01-01'                                                               # another day
    assert sb.first_game() is None and game_two(client)[0][0]['season_hr'] == 4
    game = {**sb.copy.deepcopy(sb.game_state), 'game_final': False, 'inning': 2}
    assert sb.note_first_game(game) == {} and sb.note_first_game({**game, 'inning': 5})       # started by mistake, and played
    assert sb.note_first_game({**game, 'game_final': True, 'practice': {'waiting': []}}) == {}
    assert sb.note_first_game({**game, 'game_final': True, 'game_date': '2020-01-01'}) == {}


def test_unearned_runs_come_from_the_box_score():
    arm = sb.init_pitcher()
    live_stats.merge_pitcher(arm, {'outs': 3, 'k': 1, 'bb': 0, 'h': 2, 'r': 3, 'er': 1}, 1)
    assert arm['unearned'] == 2


def test_the_game_still_to_play_is_listed_first(monkeypatch):
    game = lambda n, status: {'publicGameId': n, 'gameId': n, 'gameDate': '2027-08-09', 'status': status, 'awayTeam': 'A', 'homeTeam': 'B', 'gameTime': '2:00 PM'}
    monkeypatch.setattr(sb.cbl_feed, 'league', lambda path, key, **k: [game('one', 'completed'), game('two', 'setup')] if path == 'feed/live' else [])
    assert [g['id'] for g in sb.cbl_feed.list_games(today=datetime.date(2027, 8, 9))] == ['two', 'one']


# ── Before the game ──

def test_a_name_on_its_own(slabs):
    assert preview(slabs, 'name')['why'] == 'Type the name'
    g = preview(slabs, 'name', text={'name': 'Pat Singer', 'line': 'National Anthem'})['graphic']
    assert (g['name1'], g['sub1'], g.get('name2')) == ('Pat Singer', 'National Anthem', None)


def test_counting_down_to_first_pitch(slabs, monkeypatch):
    monkeypatch.setattr(sb.weather, 'first_pitch_time', lambda text, real=sb.weather.first_pitch_time: real(text, datetime.datetime(2027, 6, 18, 12)))    # not whatever hour the tests run
    monkeypatch.setattr(sb.time, 'time', lambda now=sb.time.time: at[0] if at else now())
    at = [sb.weather.first_pitch_time('19:05').timestamp() - 600]
    look = lambda design='count_corner', **over: preview(slabs, design, **over)
    setup_game(slabs, first_pitch='')
    assert 'Game setup' in look()['why'] and '7:05' in look(text={'time': 'soon'})['why']
    setup_game(slabs, first_pitch='19:05')
    g = look()['graphic']
    assert (g['caption'], g['title'], g['big'], g['until'] - at[0]) == ('First Pitch in', 'First Pitch', 'Soon', 600)
    g = look('count_bar', text={'title': 'Gates Open', 'time': '7:10 PM', 'line': 'Fireworks after the game'})['graphic']
    assert (g['caption'], g['until'] - at[0], g['line']) == ('Gates Open in', 900, 'Fireworks after the game')
    assert look('count_bar')['graphic']['line'] == 'London Majors at Barnstormers'
    at[0] -= 7 * 3600                                                       # hours ahead it says when, and doesn't count
    g = look()['graphic']
    assert (g['caption'], g['big'], 'until' in g) == ('First Pitch', '7:05 PM', False)
    typed = preview(slabs, 'count_bar', manual={'caption': 'Doors open', 'time': '1:00 PM'})['graphic']
    assert typed['caption'] == 'Doors open in' and typed['until']
    at.clear()


def test_the_countdown_goes_off_at_the_first_pitch(slabs):
    setup_game(slabs, first_pitch='19:05')
    assert slabs.get('/api/slab/show?preset=countdown-corner').get_json()['on']
    assert slabs.get('/api/onair?screen=2').get_json()['on']
    slabs.post('/api/ball')
    assert not slabs.get('/api/onair?screen=2').get_json()['on']
    assert slabs.get('/api/slab/show?preset=countdown-bar').get_json()['error'] == 'The game has started'


def test_replay_tag(slabs):
    assert preview(slabs, 'replay')['graphic']['word'] == 'Replay'                 # it works before a game is set up
    assert preview(slabs, 'replay', text={'word': 'Slow motion'})['graphic']['word'] == 'Slow motion'
    typed = preview(slabs, 'replay', manual={'word': 'Challenge'})['graphic']
    assert typed['word'] == 'Challenge'


def test_rain_delay_ticker(slabs, monkeypatch):
    look = lambda **over: preview(slabs, 'ticker', **over)
    monkeypatch.setitem(sb.game_state['home'], 'name', 'Home')
    assert look()['why'].startswith('Set up the game')
    setup_game(slabs)
    monkeypatch.setattr(sb, 'other_games', lambda: [
        {'away': 'Barrie Baycats', 'home': 'Hamilton Cardinals', 'away_score': 4, 'home_score': 2, 'status': 'Final'},
        {'away': 'Welland Jackfish', 'home': 'Guelph Royals', 'away_score': '', 'home_score': '', 'status': '7:05 PM'}])
    first = look()['graphic']
    assert first['title'] == 'Rain delay' and first['items'] == [
        'We will start as soon as possible', 'London Majors at Barnstormers', 'Around the CBL: Baycats 4, Cardinals 2 (Final)']
    slabs.post('/api/ball')
    words = {'line1': 'Gates stay open', 'line3': 'Back at 8:15 PM'}
    now = look(text=words)['graphic']
    assert now['items'][:2] == ['Gates stay open', 'Back at 8:15 PM'] and now['items'][2] == 'Majors 0, Barnstormers 0 (Top of the 1st)'
    assert now['key'] == first['key']                                             # new words join in without it opening again
    assert look(text=words, source='words')['graphic']['items'] == ['Gates stay open', 'Back at 8:15 PM']
    assert look(source='words')['why'] == 'Type what it should say'
    assert look(manual={'title': 'Delay', 'items.0': 'One', 'items.4': 'Two'})['graphic']['items'] == ['One', 'Two']


def test_record_lower_third(slabs, monkeypatch):
    setup_game(slabs)
    who = sb.game_state['home']['lineup'][0]['name']
    line = lambda source='season', *stats: {'type': 'player', 'team': sb.game_state['home']['name'], 'name': who, 'role': 'bat', 'lines': [{'kind': 'stats', 'source': source, 'stats': list(stats)}]}
    assert preview(slabs, 'record', **line('career', 'HR'))['why'] == 'There is no number for that yet'
    monkeypatch.setattr(sb, 'slab_values', lambda *a: {'HR': 16})
    g = preview(slabs, 'record', **line('season', 'HR'))['graphic']
    assert (g['value'], g['label']) == ('16', 'HR') and g['heading'] == 'Single season franchise record' and 'rows' not in g
    assert preview(slabs, 'record', **line('career', 'HR'))['graphic']['heading'] == 'Franchise career record'
    assert preview(slabs, 'record', **line('season', 'HR'), header='League record')['graphic']['heading'] == 'League record'
    assert preview(slabs, 'record', **line())['why'] == 'Pick the stat'
    assert preview(slabs, 'record', **line('season', 'HR', 'RBI'))['error'] == 'Pick one stat'
    assert not preview(slabs, 'record', **line('auto'))['success']                 # a record is never picked by itself
    assert not preview(slabs, 'record', type='team', team='@home')['success']
    typed = preview(slabs, 'record', manual={'last_name': 'Last', 'value': '16', 'label': 'HR'})['graphic']
    assert (typed['value'], typed['label']) == ('16', 'HR')


def test_the_slots_that_come_later_are_only_added_once(tmp_path):
    slots = lambda: type(sb.sponsors)(str(tmp_path))
    names = lambda: [s['name'] for s in slots().all()]
    with open(tmp_path / 'sponsors.json', 'w') as f:                         # from before there was one
        json.dump([{'id': 'commentary', 'name': 'Commentary'}, {'id': 'inning', 'name': 'Inning sponsor', 'innings': {}}], f)
    assert names() == ['Commentary', 'Inning sponsor', 'Pre-show', 'Foul balls', 'Defensive alignment']
    slots().delete('pre-show')
    assert names() == ['Commentary', 'Inning sponsor', 'Foul balls', 'Defensive alignment']
    slots().clear_logo('defensive-alignment')
    assert slots().all()[-1]['logo'] == '' and not list(tmp_path.glob('*rawlings*'))          # taken off stays off
    slots().delete('defensive-alignment')
    assert names() == ['Commentary', 'Inning sponsor', 'Foul balls']


def test_defensive_lineups_have_the_leagues_sponsor(slabs, tmp_path):
    setup_game(slabs)
    logo = next(s['logo'] for s in sb.sponsors.all() if s['id'] == 'defensive-alignment')
    assert logo.endswith('rawlings.png')
    for side in ('away', 'home'):
        assert 'rawlings' in preview(slabs, 'defense', side=side, sponsor='defensive-alignment')['graphic']['sponsor']
    # Presets from before it: the usual sponsor becomes this one, once, and one that was picked by hand stays
    path = str(tmp_path / 'graphics-old.json')
    old = [{'id': 'defense-home', 'name': 'Home', 'slab': {'design': 'defense', 'side': 'home', 'sponsor': 'player-lower-third'}},
           {'id': 'defense-away', 'name': 'Away', 'slab': {'design': 'defense', 'side': 'away', 'sponsor': 'commentary'}},
           {'id': 'x', 'name': 'Bar', 'slab': {'design': 'bar', 'sponsor': 'player-lower-third'}}]
    given = [p['id'] for p in sb.graphics.READY_MADE]
    def read(**more):
        with open(path, 'w') as f:
            json.dump({'presets': old, 'given': given, **more}, f)
        return [p['slab']['sponsor'] for p in sb.graphics.Presets(path).all()['presets']]
    assert read() == ['defensive-alignment', 'commentary', 'player-lower-third']
    given.append('defense-sponsor')
    assert read()[0] == 'player-lower-third'


def test_a_morning_game_counts_down_to_the_morning(slabs, monkeypatch):
    morning = sb.weather.first_pitch_time('10:30').timestamp()
    setup_game(slabs, first_pitch='10:30')
    monkeypatch.setattr(sb.time, 'time', lambda: morning - 60)
    until = [preview(slabs, design)['graphic']['until'] for design in ('soon', 'count_corner', 'count_bar')]
    monkeypatch.undo()
    assert until == [morning] * 3


# ── How each run scored ──
@pytest.fixture
def scored(slabs, monkeypatch):
    """Presses plays with no wait between them, and reads the scoring summary."""
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    setup_game(slabs)
    def look():
        g = preview(slabs, 'scoring')['graphic']
        return [(r['half'], r['name'], r['how'], r['score']) for r in g['rows']] if g else []
    return slabs, look, [p['name'] for p in sb.game_state['away']['lineup']]


def test_scoring_summary(scored):
    c, look, away = scored
    assert preview(c, 'scoring')['why'] == 'Nobody has scored yet'
    play(c, 'walk'), play(c, 'hit', type='hr')
    assert [r[:3] for r in look()] == [('Top 1', away[1], '2-run home run')] and look()[0][3].endswith(' 2-0')
    # A runner sent home after the hit belongs to the hit, also once the next batter is up
    play(c, 'walk'), play(c, 'walk'), play(c, 'hit', type='single')
    assert len(look()) == 1
    play(c, 'move-runner', **{'from': 'third', 'to': 'scores'})
    assert look()[-1][1:3] == (away[4], 'RBI single')
    play(c, 'next-batter'), play(c, 'move-runner', **{'from': 'second', 'to': 'scores'})
    assert look()[-1][1:3] == (away[4], '2-run single') and len(look()) == 2
    play(c, 'undo')
    assert look()[-1][1:3] == (away[4], 'RBI single')
    # On their own: a steal of home, a wild pitch, and a run put on the board by hand
    play(c, 'move-runner', **{'from': 'second', 'to': 'third'}), play(c, 'ball')
    play(c, 'move-runner', **{'from': 'third', 'to': 'scores', 'is_steal': True})
    assert look()[-1][1:3] == (away[3], 'Steals home')
    play(c, 'move-runner', **{'from': 'first', 'to': 'third'}), play(c, 'advance-all-runners')
    assert look()[-1][1:3] == (away[4], 'Scores')
    for _ in range(2):
        play(c, 'team-score', team='away', stat='R', delta=1)
    assert look()[-1][1:3] == ('Majors', '2 runs score')
    play(c, 'team-score', team='away', stat='R', delta=-3)
    assert look()[-1][1:3] == (away[3], 'Steals home') and look()[-1][3].endswith('4-0')
    assert 'scoring' not in c.get('/api/state').get_json()
    play(c, 'reset')
    assert not sb.game_state.get('scoring')


def test_an_in_play_says_what_it_was_once_the_cbl_has_it(scored):
    c, look, away = scored
    play(c, 'walk'), play(c, 'walk')
    play(c, 'in-play')
    play(c, 'move-runner', **{'from': 'third', 'to': 'scores'})
    assert look()[-1][1:3] == (away[2], 'Brings in a run')
    play(c, 'next-batter')
    batter = sb.game_state['away']['lineup'][2]
    box = lambda **more: {s: {'batters': [{'name': batter['name'], 'number': batter['number'], 'pa': 1, 'ab': 1, 'h': 1, 'r': 0, 'rbi': 1, 'sb': 0, 'hr': 0, '3b': 0, '2b': 0, 'k': 0, 'bb': 0,
                                               'hbp': 0, 'sac': 0, **more}] if s == 'away' else [], 'pitchers': []} for s in ('away', 'home')}
    sb.live_apply(box())
    assert look()[-1][1:3] == (away[2], 'RBI single')
    sb.live_apply(box(**{'2b': 1}))                                       # the scorer changed it
    assert look()[-1][1:3] == (away[2], 'RBI double')
    sb.live_apply(box(**{'2b': 1, 'pa': 2, 'ab': 2, 'k': 1}))             # a later trip is not that one
    assert look()[-1][1:3] == (away[2], 'RBI double')


def test_scoring_words_and_a_wild_game():
    import scoring
    assert [scoring.words(*x) for x in (('HR', 1), ('HR', 4), ('3B', 3), ('SF', 1), ('BB', 1), ('ROE', 2), ('GO', 1), ('', 2))] == [
        'Solo home run', 'Grand slam', '3-run triple', 'Sacrifice fly', 'Bases-loaded walk', 'Reaches on an error, 2 runs score', 'RBI groundout', 'Brings in 2']
    plays = [{'inning': n // 5 + 1, 'top': True} for n in range(25)]
    groups = scoring.fit(plays)
    assert len(groups) <= scoring.MOST and [p for g in groups for p in g] == plays
    # Two trips the CBL sent together can't be told apart, so neither is guessed
    p = {'plate_appearances': 2, 'game_stats': {'1B': 1, 'K': 1}}
    scoring.follow(p)
    assert p['trips']['log'] == ['', '']
    p.update(plate_appearances=3, game_stats={'1B': 1, 'K': 1, 'GO': 1})
    scoring.follow(p), scoring.follow(p)
    assert p['trips']['log'] == ['', '', 'GO']


def test_practice_innings_have_a_scoring_summary(slabs):
    play(slabs, 'practice/start', inning=9, away={'name': 'London Majors'}, home={'name': 'Barnstormers'})
    log, score = sb.game_state.get('scoring') or [], sb.game_state['away']['score']['R'] + sb.game_state['home']['score']['R']
    assert sum(e['runs'] for e in log) == score
    play(slabs, 'practice/end')


def test_inning_sponsor_pops_up_as_the_break_ends(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'sponsor_picture', lambda slab: 'second.png' if sb.game_state['inning'] in (2, 3) else '')
    now, airing = [sb.time.time()], [None]
    monkeypatch.setattr(sb.time, 'time', lambda: now[0])
    monkeypatch.setattr(sb, 'break_left', lambda: airing[0])
    monkeypatch.setitem(sb.ad_breaks.data, 'longest', 90), monkeypatch.setitem(sb.ad_breaks.data, 'read', 15)
    ask = lambda: slabs.get('/api/state').get_json()['inning_sponsor_now']
    setup_game(slabs)
    play(slabs, 'change-inning')
    now[0] += 200
    assert ask() is None                                    # the middle of the 1st: its sponsor has the other reminder
    play(slabs, 'change-inning')
    # Without word from vMix it goes by the length of a break, from the third out
    assert ask() is None
    now[0] += 59
    assert ask() is None
    now[0] += 2
    assert (ask()['inning'], ask()['label'], ask()['wait']) == (2, '2nd', 0)
    # vMix knows better: nothing until the last ten seconds
    airing[0] = {'seconds': 25, 'more': 1}
    assert ask() is None
    airing[0] = {'seconds': None, 'more': 0}
    assert ask() is None
    airing[0] = {'seconds': 7.6, 'more': 0}
    assert ask()['wait'] == 8
    airing[0] = None
    answer = lambda **data: slabs.post('/api/inning-sponsor/answer', json={'inning': 2, **data}).get_json()
    assert answer(later=True)['success'] and ask() is None and 2 not in sb.slabs.innings_done()
    sb._sponsor_later['at'] = None
    assert answer(show=True)['success'] and ask() is None and sb.slabs.on_air
    slabs.get('/api/slab/hide')
    assert ask()                                            # up for a moment only, so it hasn't run
    play(slabs, 'ball')
    assert ask() is None                                    # play is under way


def test_the_game_tab_runs_the_batters_lower_third(client, monkeypatch):
    setup_game(client)
    p = sb.game_state['away']['lineup'][0]
    p.update(season_ab=60, season_h=18)
    game = lambda day, hits, **more: {'gameDate': f'2025-08-{day:02}', 'atBats': 4, 'hits': hits, **more}
    page = {'gameLogs': {'batting': [game(1, 0), game(2, 1), game(3, 2, homeRuns=1, rbi=3), game(4, 3)]}}
    found, bio = {}, {}
    monkeypatch.setattr(sb.people, 'page_of', lambda name, team='': found.get('page'))
    monkeypatch.setattr(sb.profiles.cbl_feed, 'group', lambda page, key: (page or {}).get(key, {}))
    monkeypatch.setattr(sb.people, 'details', lambda name, team='': bio)
    monkeypatch.setattr(sb, 'season_year', lambda season: 2025)
    sb._auto_up.clear(), sb._auto_mine.clear(), sb._auto_used.clear()
    pick = lambda **choice: client.post('/api/batter-graphic', json=choice).get_json()
    client.post('/api/graphics/live', json={'slab': sb.BATTER_LOWER_THIRD}), client.post('/api/slab/show')
    up = lambda: sb.on_air(1)
    values = lambda: [r['value'] for r in up()['graphic']['rows']]
    assert up()['choice']['why'] == 'Why: First time up' and client.get('/api/batter-graphic').get_json()['note'] == 'Why: First time up'
    assert pick(stats=['HR'])['error']                                  # Automatic chooses its own

    # Nothing to show yet, so it stays on the automatic pick and says so
    assert pick(source='last_2')['note'].startswith('No recent games from the CBL for ') and up()['choice']['source'] == 'season'
    found['page'] = page
    assert up()['graphic']['tab'].startswith('Last 2 Games') and values() == ['5-8', '1', '3', '0']
    assert (up()['choice']['why'], up()['choice']['offer'][0]) == ('Set on the Game tab: Last 2 Games', {'source': '', 'name': 'Game tab', 'on': True})
    f = fields(client)
    assert f['stat_title'].startswith('Last 2 Games') and (f['stat_headline_1'], f['stat_1'], f['stat_2']) == ('H-AB', '5-8', 1)
    assert pick(source='last_1')['success'] and up()['graphic']['tab'].startswith('Last Game') and values()[0] == '3-4'
    # The stats picked go with any number of games, and no other source
    assert pick(stats=['AVG', 'K'])['offers'][0] == 'H-AB' and pick(source='last_10')['stats'] == ['AVG', 'K']
    assert up()['graphic']['tab'].startswith('Last 4 Games') and values() == ['.375', '0']
    assert pick(source='season')['stats'] == ['AVG', 'HR', 'RBI', 'OPS'] and sb.batter_graphic['games'] == 'last_10'

    # A pick on the Graphics page is for this batter alone, until the Game tab changes
    client.post('/api/graphics/source', json={'screen': 1, 'source': 'today'})
    assert up()['choice']['source'] == 'today' and up()['choice']['offer'][0]['name'] == 'Game tab'
    pick(source='career')
    p['career_games'] = 20
    assert up()['choice']['source'] == 'career'

    # Player info is a graphic of its own
    assert 'No height' in pick(source='info')['note'] and up()['graphic']['design'] == 'stats'
    bio.update(height='6\'1"', weight='200 lbs', hometown='Windsor, ON')
    g = up()
    assert (g['graphic']['design'], g['graphic']['line2'], g['choice']['why']) == ('info', 'Hometown: Windsor, ON', 'Set on the Game tab: Player Info')
    f = fields(client)
    assert (f['stat_title'], f['stat_headline_2'], f['stat_2'], f['stat_headline_4']) == ('Player Info', 'WT', '200 lbs', '')
    assert up()['on'] and pick(source='auto')['success'] and up()['graphic']['design'] == 'stats' and up()['choice']['why'].startswith('Why: ')
    # Someone chosen by name isn't the batter up, so the Game tab leaves them alone
    pick(source='career')
    named = sb.graphics.clean({**sb.BATTER_LOWER_THIRD, 'name': p['name'], 'team': 'Majors', 'role': 'bat'})
    assert not sb.settle_auto(named)[1]['panel']
    client.post('/api/slab/hide'), client.post('/api/graphics/live', json={})


def test_the_batter_choice_is_read_back(client):
    clear = lambda: sb.batter_graphic.update(source='auto', games='last_5', stats={}, layout='full')
    # From before it ran the lower third, when it was always one of the seasons
    sb.read_batter_graphic({'source': 'last_season', 'stats': ['HR', 'AVG'], 'layout': 'single'})
    assert sb.batter_graphic == {'source': 'auto', 'games': 'last_5', 'stats': {'season': ['HR', 'AVG']}, 'layout': 'single'}
    clear()
    kept = {'source': 'career', 'games': 'last_10', 'stats': {'games': ['H-AB'], 'career': ['HR']}, 'layout': 'full'}
    sb.read_batter_graphic(kept)
    assert sb.batter_graphic == kept
    clear()
    for bad in (None, [], {'stats': {'x': 1, 'season': ['ERA']}, 'source': 5, 'games': []}, {'stats': 'HR'}):
        sb.read_batter_graphic(bad)
        assert sb.batter_graphic['source'] == 'auto' and not sb.batter_graphic['stats']


# ── New and returning players ──
@pytest.fixture
def newcomers(client, league, monkeypatch):
    """Away Player1 last played in 2024, nobody else has been in the CBL, and every season has been read."""
    league['batting', '2024 Summer'].append(bat('Away Player1', games=30, atBats=100, hits=30, doubles=5, homeRuns=4, rbi=20, ops=.85))
    league['pitching', '2024 Summer'].append({'fullName': 'Al Back', 'inningsPitched': 20.0, 'earnedRuns': 5, 'strikeoutsPitching': 18, 'walksAllowed': 4, 'hitsAllowed': 16, 'games': 6, 'gamesStarted': 6, 'wins': 2, 'losses': 1})
    monkeypatch.setitem(sb._last_season_cache, sb.LAST_SEASON, {}), monkeypatch.setitem(sb._last_season_arms, sb.LAST_SEASON, {})
    monkeypatch.setattr(sb, 'season_stats', lambda kind, wait=0: True)
    bio = {}
    monkeypatch.setattr(sb.people, 'details', lambda name, team='': bio.get(name, {}))
    sb._auto_up.clear(), sb._auto_mine.clear(), sb._auto_used.clear()
    setup_game(client)
    settle()
    for kind in ('batting', 'pitching'):
        assert sb.load_career(kind, retry=True)
    yield client, bio
    settle()
    sb.elsewhere.lines, sb.elsewhere.same = {'bat': {}, 'pitch': {}}, set()
    with contextlib.suppress(OSError):
        os.remove(sb.elsewhere.path)


def up_next(c, spot):
    sb.game_state['away']['current_batter_index'] = spot
    return sb.settle_auto(sb.BATTER_LOWER_THIRD)[1]


def test_a_returning_player_opens_with_their_last_cbl_season(newcomers):
    c, _ = newcomers
    choice = up_next(c, 0)
    assert (choice['source'], choice['why']) == ('last_season', 'First time up, last in the CBL in 2024')
    g = sb.build_graphic(sb.BATTER_LOWER_THIRD)
    assert (g['tab'], [r['value'] for r in g['rows']]) == ('2024 Season (30 Games)', ['.300', '4', '20', '.850'])
    # The same from the Game tab and in the vMix file, and a stat that season doesn't have is left off
    c.post('/api/batter-graphic', json={'source': 'last_season', 'stats': ['AVG', 'OBP', 'SLG']})
    assert [r['label'] for r in sb.build_graphic(sb.BATTER_LOWER_THIRD)['rows']] == ['AVG', 'SLG']
    f = fields(c)
    assert (f['stat_title'], f['stat_1'], f['stat_2']) == ('2024 Season', '.300', '.470')
    assert sb.last_in_cbl('Al Back', 'pitch')[0] == 2024
    slab = sb.graphics.clean({'type': 'player', 'name': 'Al Back', 'role': 'pitch', 'team': 'X', 'lines': [{'kind': 'stats', 'source': 'last_season', 'stats': ['ERA', 'WHIP', 'IP']}]})
    assert (sb.build_graphic(slab)['tab'], [r['value'] for r in sb.build_graphic(slab)['rows']]) == ('2024 Season (6 Games)', ['2.25', '1.00', '20.0'])
    # Two pitchers side by side share one year, so there it stays last season
    assert sb.pitcher_stat_line({'name': 'Al Back'}, 'last_season') == {}


def test_a_line_from_another_league(newcomers):
    c, bio = newcomers
    name = sb.game_state['away']['lineup'][1]['name']
    keep = lambda **d: c.post('/api/new-players', json={'name': name, 'role': 'bat', 'team': 'Western University', 'year': 2025, 'stats': [['AVG', '0.342'], ['HR', '8'], ['RBI', '']], **d}).get_json()
    assert up_next(c, 1)['source'] == 'season'                                    # nothing known at all
    bio[name] = {'height': '6\'1"', 'weight': '200 lbs', 'hometown': 'Windsor, ON'}
    assert (up_next(c, 1)['source'], sb.build_graphic(sb.BATTER_LOWER_THIRD)['design']) == ('info', 'info')
    slab = {**sb.BATTER_LOWER_THIRD, 'design': 'slab'}
    assert [r['text'] for r in sb.build_graphic(slab)['rows']] == ['6\'1", 200 lbs', 'From Windsor, ON']
    assert sb.settle_auto({**sb.BATTER_LOWER_THIRD, 'design': 'player'})[1]['source'] == 'season'

    for bad, said in (({'team': ''}, 'team or league'), ({'stats': []}, 'at least one stat'), ({'year': 'x'}, 'year'), ({'stats': [['ERA', '1']]}, 'not available'),
                      ({'stats': [['HR', '1'], ['HR', '2']]}, 'different'), ({'role': 'x'}, 'batting or pitching'), ({'name': ' '}, 'Which player')):
        assert said in keep(**bad)['error']
    assert keep()['success']
    choice = up_next(c, 1)
    assert (choice['source'], choice['why'], choice['stats']) == ('other', 'First time up, from Western University', ['AVG', 'HR'])
    g = sb.build_graphic(sb.BATTER_LOWER_THIRD)
    assert (g['tab'], [r['value'] for r in g['rows']]) == ('Western University, 2025', ['.342', '8'])
    c.post('/api/batter-graphic', json={'source': 'other'})
    assert (fields(c)['stat_title'], fields(c)['single_line']) == ('Western University, 2025', '.342 AVG   8 HR')
    up_next(c, 2)
    assert 'New players' in c.get('/api/batter-graphic').get_json()['note']
    c.post('/api/batter-graphic', json={'source': 'auto'})
    # Enough at-bats here come first, and it adds nothing to a career
    p = sb.game_state['away']['lineup'][1]
    assert not p.get('career_hr') and not sb.find_career('batting', name)
    p.update(season_ab=15, season_h=5)
    assert up_next(c, 1)['source'] == 'season'
    # For someone who has played here, whichever is newer
    assert keep(name='Away Player1')['success'] and up_next(c, 0)['source'] == 'other'
    assert keep(name='Away Player1', year=2023)['success'] and up_next(c, 0)['source'] == 'last_season'
    assert dict(c.get('/api/player', query_string={'side': 'away', 'name': name, 'role': 'bat'}).get_json()['facts'])['Before'] == 'Western University, 2025: .342 AVG, 8 HR'
    # Read back after a restart, less anything damaged
    again = sb.other_leagues.OtherLeagues(os.path.dirname(sb.elsewhere.path))
    assert again.lines == sb.elsewhere.lines and again.line(name, 'bat')['year'] == 2025
    with open(sb.elsewhere.path, 'w') as f:
        json.dump({'bat': {'a b': {'team': 'X'}, 'c d': 5}, 'pitch': [], 'same': 3}, f)
    assert sb.other_leagues.OtherLeagues(os.path.dirname(sb.elsewhere.path)).lines == {'bat': {}, 'pitch': {}}
    assert keep(team='', stats=[])['success'] and not sb.elsewhere.line(name, 'bat')


def test_a_reliever_from_another_league(newcomers):
    c, _ = newcomers
    team = sb.game_state['home']
    c.post('/api/new-players', json={'name': 'Bo New', 'role': 'pitch', 'team': 'Guelph Gryphons', 'year': 2026, 'stats': [['ERA', '3.10'], ['K', '61']]})
    card = sb.pitcher_card(team, {'name': 'Bo New'})
    assert (card['tab'], card['rows']) == ('Guelph Gryphons, 2026', [{'label': 'ERA', 'value': '3.10'}, {'label': 'K', 'value': '61'}])
    assert sb.pitcher_card(team, {'name': 'Al Back'})['tab'] == '2024 Season (6 Games)'


def test_the_same_person_after_a_long_gap(newcomers):
    c, _ = newcomers
    name = sb.game_state['away']['lineup'][3]['name']
    season = lambda hr: {'outs': 0, 'ops': .7, 'teams': ['X'], **dict.fromkeys(sb.cbl_feed.CAREER_COLUMNS['batting'], 0), 'career_ab': 50, 'career_h': 10, 'career_hr': hr}
    sb._career_found['batting'][sb.cbl_feed.career_name(name)] = {'fullName': name, 'position': 'CF', 'years': {2012: season(3), 2013: season(2)}}
    sb.join_careers('batting', {})
    assert sb.find_career('batting', name) is None and sb.last_in_cbl(name, 'bat') == (0, None)
    row = lambda: next(p for p in c.get('/api/new-players', query_string={'team': sb.game_state['away']['name']}).get_json()['players'] if p['name'] == name)
    assert (row()['earlier'], row()['same'], row()['known']) == ('2012 to 2013', False, '')
    check = lambda: next(x for x in sb.pre_game_checks() if x['name'] == 'New players')
    assert check()['state'] == 'look' and 'No stats anywhere for' in check()['detail'] and f'{name}: the CBL has someone' in check()['detail']
    c.post('/api/new-players', json={'name': name, 'same': True})
    settle()
    assert (row()['same'], row()['known']) == (True, 'CBL, 2013') and sb.find_career('batting', name)['career_hr'] == 5
    assert sb.game_state['away']['lineup'][3]['career_hr'] == 5 and 'someone of that name' not in check()['detail']
    c.post('/api/new-players', json={'name': name, 'same': False})
    settle()
    assert sb.find_career('batting', name) is None and not sb.game_state['away']['lineup'][3]['career_hr']


def test_new_players_page(newcomers):
    c, _ = newcomers
    get = lambda **q: c.get('/api/new-players', query_string=q).get_json()
    d = get(team=sb.game_state['away']['name'])
    assert d['ready'] and not d['players'][0]['known'] and d['players'][0]['tonight'] and {p['name']: p['known'] for p in d['players'] if p['role'] == 'bat'}['Away Player1'] == 'CBL, 2024'
    assert {p['role'] for p in get(name='Zed New')['players'] if p['name'] == 'Zed New'} == {'bat', 'pitch'}
    assert {p['role'] for p in get(name='Zed New', role='bat')['players'] if p['name'] == 'Zed New'} == {'bat'}
    assert get(team='nowhere')['team'] in d['teams']


# ── The launcher ──
def test_the_launcher_knows_the_scoreboard_from_another_program(client):
    assert client.get('/api/hello').get_data() == f'CBL Broadcast Score {os.getpid()}'.encode()
    from werkzeug.serving import make_server
    for app, ours in ((sb.app, True), (lambda env, start: start('200 OK', []) and None or [b'AirPlay'], False)):
        server = make_server('127.0.0.1', 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        assert network.in_use(server.port) and network.is_scoreboard(server.port) == (os.getpid() if ours else 0)
        server.shutdown(), server.server_close()
    assert not network.is_scoreboard(server.port)


def test_the_icon_follows_the_scoreboard(monkeypatch):
    class Program:
        code = None
        poll = lambda self: self.code
    program, port = Program(), {'used': False, 'ours': True}
    monkeypatch.setattr(launcher, 'run', lambda *a, **k: program)
    monkeypatch.setattr(launcher, 'in_use', lambda p: port['used'])
    monkeypatch.setattr(launcher, 'is_scoreboard', lambda p: port['ours'])
    monkeypatch.setattr(launcher, 'pc_address', lambda: '192.168.1.20')
    board = launcher.Scoreboard()
    board.start(), board.look()
    assert board.state == 'starting'
    port['used'] = True
    board.look()
    assert (board.state, board.words()) == ('on', 'Scoreboard: http://192.168.1.20:5000')
    program.code, port['used'] = 1, False
    board.look()
    assert board.state == 'stopped' and 'start it again' in board.words()
    port['used'] = True                                 # someone else's: never treated as the scoreboard
    port['ours'] = False
    board.start(), board.look()
    assert board.state == 'taken' and board.program is None
    port['ours'] = True                                 # left on by an icon that was closed
    board.start(), board.look()
    assert board.state == 'on'
    for state in ('on', 'starting', 'stopped', 'taken'):
        for mac in (True, False):
            monkeypatch.setattr(launcher, 'MAC', mac)
            board.state = state
            assert len(board.words()) < 128
    assert launcher.picture(True).size == (128, 128) and launcher.picture(True).tobytes() != launcher.picture(False).tobytes()


def test_updates(client, tmp_path, monkeypatch):
    import subprocess
    import updates
    def git(where, *args):
        return subprocess.run(['git', '-C', str(where), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], check=True, capture_output=True, text=True).stdout
    source, here = tmp_path / 'source', tmp_path / 'here'
    source.mkdir()
    git(source, 'init', '-q', '-b', updates.READY)
    def release(words):
        (source / 'app.txt').write_text(words)
        git(source, 'add', '-A'), git(source, 'commit', '-qm', words)
    release('First')
    git(tmp_path, 'clone', '-q', str(source), str(here))
    monkeypatch.setattr(updates, 'HERE', str(here))
    monkeypatch.setattr(updates, '_state', {'count': 0, 'news': [], 'more': 0, 'next': '', 'error': '', 'checked': 0, 'held': '', 'failed': False})
    monkeypatch.setattr(updates, '_later', set())
    monkeypatch.setenv('SCOREBOARD_ICON', '1')
    closed = []
    monkeypatch.setattr(sb.os, '_exit', closed.append)
    monkeypatch.setattr(sb.threading, 'Timer', lambda wait, do, args: types.SimpleNamespace(start=lambda: do(*args)))
    check = lambda: client.post('/api/update/check').get_json()
    waiting = lambda: client.get('/api/state').get_json()['update']
    assert check()['words'] == 'Up to date' and waiting()['count'] == 0
    release('Second'), release('Third')
    assert (check()['news'], waiting()) == (['Third', 'Second'], {'count': 2, 'one_click': True, 'next': '', 'ask': True, 'held': '', 'failed': False})
    assert client.post('/api/update/later').get_json()['success'] and waiting()['ask'] is False and waiting()['count'] == 2     # the bar stays
    check()
    assert waiting()['ask'] is False                                                 # looking again doesn't bring the pop-up back
    updates._later.clear()                                                           # opening the scoreboard again does
    assert waiting()['ask'] is True
    assert (here / 'app.txt').read_text() == 'First'                                 # looking changes nothing

    (here / 'config.json').write_text('mine')
    sb.game_state['inning'] = 3
    assert waiting() is None and 'under way' in client.post('/api/update/install').get_json()['error']
    sb.game_state['inning'] = 1
    assert client.post('/api/update/install', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert not closed and (here / 'app.txt').read_text() == 'First'
    assert client.post('/api/update/install').get_json()['success'] and closed == [updates.RESTART]
    assert (here / 'app.txt').read_text() == 'Third' and (here / 'config.json').read_text() == 'mine' and waiting()['count'] == 0

    git(source, 'checkout', '-qb', updates.EARLY)                                    # not ready yet: only for a PC that asks
    release('Trying')
    assert check()['count'] == 0 and not client.get('/api/update').get_json()['early']
    early = lambda on: client.post('/api/update/early', json={'on': on}).get_json()
    assert early(True) == {'success': True, 'early': True, 'words': 'An update is ready'}
    assert early(False)['words'] == 'Up to date' and early(True)['early']
    assert client.post('/api/update/install').get_json()['success'] and (here / 'app.txt').read_text() == 'Trying'
    assert early(False)['words'] == 'Up to date' and (here / 'app.txt').read_text() == 'Trying'      # ahead, and left there
    closed.pop()
    git(source, 'checkout', '-q', updates.READY), git(source, 'merge', '-q', updates.EARLY)

    release('Fourth')                                                                # someone changed the program here: it is left as it was
    (here / 'app.txt').write_text('changed here')
    check()
    assert 'changed' in client.post('/api/update/install').get_json()['error']
    assert (here / 'app.txt').read_text() == 'changed here' and len(closed) == 1
    monkeypatch.delenv('SCOREBOARD_ICON')                                            # nothing would open it again
    assert not waiting()['one_click'] and not client.post('/api/update/install').get_json()['success']
    git(here, 'remote', 'set-url', 'origin', str(tmp_path / 'gone'))
    assert check()['words'] == 'An update is ready' and updates.state()['error']


def test_versions(client, tmp_path, monkeypatch):
    import subprocess
    import updates
    top = updates._read_notes()[0]
    assert all(date and new for _, date, new in updates._read_notes())               # every version has its release date
    assert top[0] == updates.VERSION and top[1] and top[2]                           # the real file is written the way it is read
    git = lambda where, *args: subprocess.run(['git', '-C', str(where), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], check=True, capture_output=True)
    source, here = tmp_path / 'source', tmp_path / 'here'
    source.mkdir()
    git(source, 'init', '-q', '-b', updates.READY)
    def release(notes, title):
        (source / 'CHANGES.md').write_text('# New\n\n- not a version\n' + notes, encoding='utf-8')
        git(source, 'add', '-A'), git(source, 'commit', '-qm', title)
    nine = '## 1.9 (May 1, 2027)\n- Nine\n'
    release(nine, 'a')
    git(tmp_path, 'clone', '-q', str(source), str(here))
    monkeypatch.setattr(updates, 'HERE', str(here))
    monkeypatch.setattr(updates, '_mine', updates._read_notes()[0]), monkeypatch.setattr(updates, 'VERSION', '1.9')
    monkeypatch.setattr(updates, '_state', {'count': 0, 'news': [], 'more': 0, 'next': '', 'error': '', 'checked': 0, 'held': '', 'failed': False})
    check = lambda: client.post('/api/update/check').get_json()
    now = client.get('/api/update').get_json()
    assert (now['version'], now['date'], now['new']) == ('1.9', 'May 1, 2027', ['Nine'])
    release(nine + '\n', 'Only a title')                                              # nothing written about it
    assert (check()['next'], check()['news'], check()['words']) == ('', ['Only a title'], 'An update is ready')
    release('## 1.10 (June 1, 2027)\n- Ten\n- Ten more\n\n## 1.9.1\n- Fix\n' + nine, 'c')
    u = check()
    assert (u['next'], u['news'], u['words']) == ('1.10', ['Ten', 'Ten more', 'Fix'], 'Version 1.10 is ready')      # every version it missed, and 10 is after 9
    assert client.get('/api/state').get_json()['update']['next'] == '1.10' and u['next_date'] == 'June 1, 2027' and 'newer' not in u
    monkeypatch.setattr(updates, '_all', updates._read_notes())
    d = client.get('/api/versions').get_json()
    assert [(v['version'], v['date'], v['state']) for v in d['versions']] == [('1.10', 'June 1, 2027', 'Ready to install'), ('1.9.1', '', 'Ready to install'), ('1.9', 'May 1, 2027', 'On this PC')]
    assert client.get('/versions').status_code == 200


def a_copy_with_updates(tmp_path, monkeypatch):
    """(git, release, folder): a copy of a made-up project at version 1.0, and a way to release more."""
    import updates
    git = lambda where, *args: subprocess.run(['git', '-C', str(where), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], check=True, capture_output=True, text=True).stdout.strip()
    source, here = tmp_path / 'source', tmp_path / 'here'
    source.mkdir()
    git(source, 'init', '-q', '-b', updates.READY)
    def release(version):
        (source / 'CHANGES.md').write_text(f'## {version}\n- New in {version}\n', encoding='utf-8')
        git(source, 'add', '-A'), git(source, 'commit', '-qm', version)
    release('1.0')
    git(tmp_path, 'clone', '-q', str(source), str(here))
    monkeypatch.setattr(updates, 'HERE', str(here)), monkeypatch.setattr(updates, 'VERSION', '1.0')
    monkeypatch.setattr(updates, '_state', {'count': 0, 'news': [], 'more': 0, 'next': '', 'error': '', 'checked': 0, 'held': '', 'failed': False})
    monkeypatch.setattr(updates, '_later', set())
    monkeypatch.setenv('SCOREBOARD_ICON', '1')
    return git, release, here


def test_going_back_to_the_last_version(client, tmp_path, monkeypatch):
    import updates
    git, release, here = a_copy_with_updates(tmp_path, monkeypatch)
    closed = []
    monkeypatch.setattr(sb.os, '_exit', closed.append)
    monkeypatch.setattr(sb.threading, 'Timer', lambda wait, do, args: types.SimpleNamespace(start=lambda: do(*args)))
    post = lambda what: client.post('/api/update/' + what).get_json()
    assert client.get('/api/update').get_json()['back'] == '' and 'no earlier' in post('back')['error']
    release('1.1')
    assert post('check')['next'] == '1.1' and post('install')['success'] and updates.running() == '1.1'
    (here / 'config.json').write_text('mine')
    assert client.get('/api/update').get_json()['back'] == '1.0'
    sb.game_state['inning'] = 3
    assert 'under way' in post('back')['error'] and updates.running() == '1.1'
    sb.game_state['inning'] = 1
    assert client.post('/api/update/back', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert post('back')['success'] and updates.running() == '1.0' and closed == [updates.RESTART] * 2 and (here / 'config.json').read_text() == 'mine'
    updates.check()                                                                  # the one it left isn't pushed on anyone again
    u = client.get('/api/state').get_json()['update']
    assert (u['count'], u['ask'], u['held'], u['failed']) == (0, False, '1.1', False)
    assert 'went back' in client.get('/api/update').get_json()['words'] and client.get('/api/update').get_json()['back'] == ''
    release('1.2')                                                                   # but the next one is
    assert updates.check()['next'] == '1.2' and not updates.state()['held']
    assert post('install')['success'] and post('back')['success'] and updates.check()['count'] == 0
    assert post('check')['next'] == '1.2'                                            # and so is the same one, when asked for
    assert post('install')['success']
    (here / 'CHANGES.md').write_text('changed here')
    assert 'changed' in post('back')['error'] and (here / 'CHANGES.md').read_text() == 'changed here'


def test_an_update_that_does_not_open_goes_back_by_itself(tmp_path, monkeypatch):
    import updates
    git, release, here = a_copy_with_updates(tmp_path, monkeypatch)
    release('1.1')
    opened, up = [], [False]
    class Program:
        code = None
        poll = lambda self: self.code
    monkeypatch.setattr(launcher, 'run', lambda *a, **k: opened.append(Program()) or opened[-1])
    monkeypatch.setattr(launcher, 'in_use', lambda p: up[0])
    board = launcher.Scoreboard()
    board.start()
    updates.install()
    opened[0].code = updates.RESTART
    board.look()
    opened[1].code = 1                                                               # it closes before it ever opened
    board.look()
    assert updates.running() == '1.0' and len(opened) == 3 and board.state == 'starting'
    assert updates.check()['failed'] and updates.state()['held'] == '1.1'
    opened[2].code = 1                                                               # only once: it doesn't keep going back
    board.look()
    assert len(opened) == 3 and board.state == 'stopped'

    release('1.2'), updates.check(), updates.install()                               # one that opens and closes later is left alone
    board.start()
    opened[3].code = updates.RESTART
    board.look()
    up[0] = True
    board.look()
    up[0], opened[4].code = False, 1
    board.look()
    assert updates.running() == '1.2' and len(opened) == 5 and board.state == 'stopped'
    monkeypatch.setattr(launcher, 'is_scoreboard', lambda p: 0)
    board.go_back()                                                                  # from the icon's menu
    assert updates.running() == '1.0' and len(opened) == 6


def test_one_part_that_will_not_install_does_not_stop_the_rest(monkeypatch, tmp_path):
    import updates
    (tmp_path / 'requirements.txt').write_text('flask>=3\n# extra\nonnxruntime>=1; python_version < "3.15"\nnumpy\n')
    monkeypatch.setattr(updates, 'HERE', str(tmp_path))
    asked, bad = [], ['requirements.txt', 'onnxruntime']
    monkeypatch.setattr(updates.subprocess, 'call', lambda line: asked.append(line[-1]) or any(b in line[-1] for b in bad))
    updates.fetch_parts()
    assert asked[1:] == ['flask>=3', 'onnxruntime>=1; python_version < "3.15"', 'numpy']
    asked.clear(), bad.append('flask')                                               # no internet: it doesn't try every one
    updates.fetch_parts()
    assert len(asked) == 2


def test_reporting_a_problem(client, monkeypatch, tmp_path):
    import problem
    monkeypatch.setattr(sb, 'PROBLEMS', str(tmp_path / 'reports'))
    sb.save_config({'gemini_api_key': 'secret-value-one', 'report_email_from': 'tv@example.com', 'report_email_password': 'abcdabcdabcdabcd', 'network_name': 'Private words', 'team_name': 'Test Nine'})
    log = os.path.join(os.path.dirname(sb.__file__), 'scoreboard.log')
    with open(log, 'w', encoding='utf-8') as f:
        f.write('Boom at ' + os.path.expanduser('~') + '/Scoreboard\nsecret-value-one\nGET https://x.test/a?key=hush&b=1\npassword: hunter22\nask someone@example.com\nAIzaSyA1234567890abc\n')
    try:
        ask = lambda **k: client.post('/api/problem', json={'kind': 'problem', 'words': 'It stopped', **k}).get_json()
        d = ask(name='Sam', errors=['bad thing (index.html:12)'])
        for there in ('It stopped', 'From: Sam', 'bad thing', 'Boom at ~', 'Pre-game check', 'network_name: filled in', 'https://x.test/...'):
            assert there in d['text'], there
        for private in ('secret-value-one', 'abcdabcd', 'hush', 'hunter22', 'someone@', 'tv@example', 'AIza', 'Private words', os.path.expanduser('~') + '/Score'):
            assert private not in d['text'], private
        got = client.get('/api/problem/' + d['file'])
        assert got.status_code == 200 and b'It stopped' in got.data and client.get('/api/problem/config.json').status_code == 404
        idea = ask(kind='idea', words='A bigger clock')
        assert 'A bigger clock' in idea['text'] and 'log' not in idea['text']
        assert not ask(words='  ')['success'] and not ask(kind='other')['success']
        assert client.post('/api/problem', json={}, headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
        assert not d['sent'] and list(problem.send_waiting(sb.PROBLEMS)) == [d['file'], idea['file']]      # no internet: they wait
        taken = []
        number = problem.BOXES['words'].removeprefix('entry.')
        says = types.SimpleNamespace(ok=True, url=problem.FORM, text=f'FB_PUBLIC_LOAD_DATA_ = [[{number}]]')
        box = {v: k for k, v in problem.BOXES.items()}
        monkeypatch.setattr(problem.requests, 'post', lambda url, data, **k: taken.append({box[b]: v for b, v in data.items()}) or says)
        assert len(problem.send_waiting(sb.PROBLEMS)) == 2                           # the form showed its questions again, so they are kept
        says.text, says.url = 'closed', problem.FORM.replace('formResponse', 'closedform')
        assert len(problem.send_waiting(sb.PROBLEMS)) == 2
        says.text, says.url = 'FB_PUBLIC_LOAD_DATA_ = [] Your response has been recorded', problem.FORM
        taken.clear()
        assert problem.send_waiting(sb.PROBLEMS) == {} and problem.send_waiting(sb.PROBLEMS) == {}
        assert [(r['type'], r['words'], r['name']) for r in taken] == [('Problem', 'It stopped', 'Sam'), ('Feature idea', 'A bigger clock', '')]      # each one once
        assert 'Boom at ~' in taken[0]['details'] and taken[0]['team'] == 'Test Nine'
        problem.send(sb.PROBLEMS, 'problem-1.txt', 'problem', 'Long', '', 'T', 'start' + 'x' * 90000 + 'end')
        assert len(taken[-1]['details']) <= 50000 and taken[-1]['details'].startswith('start') and taken[-1]['details'].endswith('end')
    finally:
        os.remove(log)
        sb.save_config({k: '' for k in ('gemini_api_key', 'report_email_from', 'report_email_password', 'network_name', 'team_name')})
    assert problem.end_of('nowhere').startswith('There is no log')


def test_updates_for_a_copy_from_a_zip(tmp_path, monkeypatch):
    import updates
    monkeypatch.setattr(updates, 'HERE', str(tmp_path))
    monkeypatch.setattr(updates, '_state', {'count': 0, 'news': [], 'more': 0, 'next': '', 'error': '', 'checked': 0, 'held': '', 'failed': False})
    (tmp_path / 'version.txt').write_text('$Format:%H$')
    assert 'not installed' in updates.check()['error']
    (tmp_path / 'version.txt').write_text('abc123\n')
    asked = []
    def get(url, **k):
        asked.append(url)
        return types.SimpleNamespace(ok=len(asked) == 1, json=lambda: {'commits': [{'commit': {'message': 'Old\n\nmore'}}, {'commit': {'message': 'New'}}]})
    monkeypatch.setattr('requests.get', get)
    assert updates.check()['news'] == ['New', 'Old'] and 'compare/abc123...' in asked[0] and not updates.state()['one_click']
    assert updates.check()['error'] and updates.state()['count'] == 2                # couldn't look: still knows what it saw


def test_the_icon_opens_an_updated_scoreboard_again(monkeypatch):
    import updates
    opened = []
    class Program:
        code = None
        poll = lambda self: self.code
    monkeypatch.setattr(launcher, 'run', lambda *a, **k: opened.append(Program()) or opened[-1])
    monkeypatch.setattr(launcher, 'in_use', lambda p: False)
    board = launcher.Scoreboard()
    board.start()
    opened[0].code = updates.RESTART
    board.look()
    assert len(opened) == 2 and board.state == 'starting'
    opened[1].code = 1
    board.look()
    assert len(opened) == 2 and board.state == 'stopped'


def test_the_start_files():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, 'Start Scoreboard (Windows).bat'), 'rb') as f:
        windows = f.read()
    with open(os.path.join(here, 'Start Scoreboard (Mac).command'), 'rb') as f:
        mac = f.read()
    assert windows.count(b'\n') == windows.count(b'\r\n') and b'\r' not in mac
    assert b'launcher.py' in windows and b'launcher.py' in mac and (os.name == 'nt' or os.access(f.name, os.X_OK))


def test_the_mac_shortcut(tmp_path, monkeypatch):
    import plistlib, shortcuts
    monkeypatch.setattr(shortcuts, 'HERE', ROOT)
    monkeypatch.setattr(shortcuts, 'START', "/Users/me/Pat's games/Start Scoreboard (Mac).command")
    place = tmp_path / 'Scoreboard.app'
    for _ in range(2):                          # and over the last one
        shortcuts.mac_app(str(place))
    info = plistlib.loads((place / 'Contents/Info.plist').read_bytes())
    assert (place / 'Contents/MacOS' / info['CFBundleExecutable']).read_text().endswith("open '/Users/me/Pat'\\''s games/Start Scoreboard (Mac).command'\n")
    assert (place / 'Contents/Resources/scoreboard.icns').read_bytes()[:4] == b'icns'
    (place / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'another.app'}))
    shortcuts.mac_app(str(place))
    assert plistlib.loads((place / 'Contents/Info.plist').read_bytes()) == {'CFBundleIdentifier': 'another.app'}


# ── Sending the sponsor PDF ──
@pytest.fixture
def mailed(pdfs, tmp_path, monkeypatch):
    """The PDFs go to a folder and by email, through a stand-in for Gmail."""
    import smtplib
    class Gmail:
        sent, tries, fails = [], 0, None
        def __init__(self, host, port, **k):
            assert (host, port) == ('smtp.gmail.com', 465) and k['context'].verify_mode == __import__('ssl').CERT_REQUIRED
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None
        def login(self, who, password):
            Gmail.tries += 1
            if Gmail.fails:
                raise Gmail.fails
            assert (who, password) == ('tv@gmail.com', 'abcdefghijklmnop')
        def send_message(self, message, sender, to):
            Gmail.sent.append((message, to))
            return {}
    monkeypatch.setattr(smtplib, 'SMTP_SSL', Gmail)
    drive, config = tmp_path / 'My Drive', {'team_name': 'Barnstormers'}
    drive.mkdir()
    monkeypatch.setattr(sb, 'load_config', lambda: dict(config))
    monkeypatch.setattr(sb, 'save_config', config.update)
    monkeypatch.setattr(sb, '_apply_config', lambda: None)
    monkeypatch.setattr(sb, 'reports_out', delivery.Delivery(str(tmp_path / 'out.json'), lambda: sb.REPORTS, sb.load_config))
    pdfs.gmail, pdfs.drive, pdfs.config = Gmail, drive, config
    pdfs.save = lambda **d: pdfs.c.post('/api/config/save', json=d).get_json()
    pdfs.fill = lambda: pdfs.save(report_folder=f'"{drive}"', report_email_from='tv@gmail.com', report_email_password='abcd efgh ijkl mnop', report_email_to='a@x.ca; b@x.ca')
    return pdfs


def end_the_game(m):
    m.c.post('/api/ball')
    sb.keep_sponsor_pdf()
    sb.game_state['game_final'] = True
    sb.keep_sponsor_pdf()
    return m.made()[-1]


def test_reports_go_to_the_folder_and_by_email_once(mailed):
    m, out = mailed, sb.reports_out
    assert m.fill()['success'] and m.config['report_folder'] == str(m.drive) and m.config['report_email_to'] == 'a@x.ca, b@x.ca'
    name = end_the_game(m)
    start = out.waiting[name]['made']
    out.round(now=start + 5)
    assert os.listdir(m.drive) == [name] and not m.gmail.sent                       # the copy at once, the email when it stops changing
    out.made(name, 'g', 'A at B', 'Final', True, now=start + 200)
    out.round(now=start + 400)
    assert not m.gmail.sent
    out = sb.reports_out = delivery.Delivery(out.path, lambda: sb.REPORTS, sb.load_config)             # closed and opened again
    out.round(now=start + 501)
    (message, to), = m.gmail.sent
    pdf, = message.iter_attachments()
    assert to == ['a@x.ca', 'b@x.ca'] and message['Subject'] == 'Sponsor report: A at B' and 'Final' in message.get_body().get_content()
    assert pdf.get_filename() == name and pdf.get_content().startswith(b'%PDF')
    out.made(name, 'g', 'A at B', 'Final', True, now=start + 600)                   # changed later: copied again, not emailed again
    out.round(now=start + 5000)
    assert len(m.gmail.sent) == 1 and not out.waiting[name]['copy']
    tab = m.c.get('/api/sponsor-report').get_json()['delivery']
    assert tab['sent'] and 'Copied to the folder, emailed at' in tab['said'] and not tab['error']
    assert m.c.post('/api/reports/send', json={}).get_json()['success'] and len(m.gmail.sent) == 2


def test_reports_wait_while_an_ending_is_undone(mailed):
    m, out = mailed, sb.reports_out
    m.fill()
    name = end_the_game(m)
    start = out.waiting[name]['made']
    out.round(sb.game_state['game_id'], now=start + 1000)
    assert not m.gmail.sent
    out.round(now=start + 1100)
    assert not m.gmail.sent                 # ended again, and five minutes start over
    # Something that never settles goes after 45 minutes anyway
    for minutes in range(45):
        out.made(name, 'g', 'A at B', 'Final', True, now=start + 1100 + minutes * 60)
    out.round(now=start + 1100 + 45 * 60)
    assert len(m.gmail.sent) == 1


def test_reports_keep_trying_but_not_with_a_wrong_password(mailed):
    import smtplib
    m, out = mailed, sb.reports_out
    m.fill()
    name = end_the_game(m)
    due = out.waiting[name]['due']
    m.gmail.fails = OSError('no internet')
    m.drive.rename(m.drive.parent / 'gone')
    out.round(now=due)
    assert 'when the internet is back' in out.state()['error'] and 'Google Drive is open' in out.state()['error']
    row = next(x for x in sb.pre_game_checks() if x['name'] == 'Report delivery')
    assert row['state'] == 'bad'
    assert m.save(report_folder=str(m.drive), team_name='X')['success']            # the same folder isn't checked again
    (m.drive.parent / 'gone').rename(m.drive)
    m.gmail.fails = smtplib.SMTPAuthenticationError(535, b'no')
    out.round(now=due + 60), out.round(now=due + 5000), out.round(now=due + 50000)
    assert m.gmail.tries == 2 and 'app password' in out.state()['error'] and os.listdir(m.drive) == [name]
    m.gmail.fails = None
    assert m.save(report_email_password='abcdefghijklmnop')['success']
    out.round(now=due + 50001)
    assert len(m.gmail.sent) == 1 and not out.state()['error']


def test_report_settings_are_checked_and_the_password_stays_here(mailed):
    m = mailed
    for sent, says in (({'report_folder': 'reports'}, 'whole location'), ({'report_folder': str(m.drive / 'no')}, 'not on this PC'), ({'report_email_to': 'a@x.ca, bob'}, 'bob is not'),
                       ({'report_email_from': 'a@x.ca b@x.ca'}, 'one address'), ({'report_email_to': 'a@x.ca\nBcc:'}, 'not an email')):
        assert says in m.save(**sent)['error']
    test = lambda: m.c.post('/api/reports/test', json={}).get_json()
    assert 'Fill in' in test()['error'] and m.save(report_email_from='')['success']
    # With nothing filled in nothing is kept to send later
    end_the_game(m)
    assert not sb.reports_out.waiting and 'no report' in m.c.post('/api/reports/send', json={}).get_json()['error']
    m.fill()
    assert 'a@x.ca, b@x.ca' in test()['said'] and os.listdir(m.drive) == ['Scoreboard test.txt']
    shown = m.c.get('/api/config').get_json()
    assert shown['report_password_saved'] and 'abcdefgh' not in json.dumps(shown) and 'report_email_password' not in sb.backup.public(m.config)


# ── Foul ball sponsor ──
def test_a_foul_ball_plays_its_sponsor(slabs, tmp_path, monkeypatch):
    import airtime
    from PIL import Image
    from sponsors import Sponsors
    fired, now = [], [1_900_000_000.0]
    monkeypatch.setattr(sb, 'trigger_vmix_foul', lambda: fired.append(1))
    monkeypatch.setattr(sb, 'STRIKEOUT_TIME', 7.6)
    monkeypatch.setattr(sb, 'sponsors', Sponsors(str(tmp_path / 'sponsors')))
    monkeypatch.setattr(sb, 'sponsor_time', airtime.Airtime(str(tmp_path / 'r')))
    monkeypatch.setattr(sb.time, 'time', lambda: now[0])
    look = lambda: slabs.get('/api/scorebug').get_json()['foul']
    foul = lambda: (now.__setitem__(0, now[0] + 20), play(slabs, 'foul'))
    foul()
    assert look() is None and fired == [1]                          # no logo, so vMix has it as before
    assert not any('Foul balls' in c['detail'] for c in sb.pre_game_checks())
    out = io.BytesIO()
    Image.new('RGB', (600, 200), 'red').save(out, 'PNG')
    slabs.post('/api/sponsors/foul-balls/logo', data={'file': (io.BytesIO(out.getvalue()), 'x.png')})
    foul()
    first = look()
    assert (first['kind'], first['side'], first['fresh']) == ('f', 'away', True) and fired == [1]
    foul()
    assert look()['id'] == first['id']                              # once an at-bat
    play(slabs, 'hit', type='single')
    foul()
    assert look()['id'] > first['id']
    slabs.post('/api/undo')
    assert look()['id'] == first['id']                              # undone, so it stops
    foul()
    look()
    slabs.post('/api/scorebug/settings', json={'every_foul': True})
    foul()
    assert look()['id'] == now[0]
    place, = [p for s in sb.sponsor_time.report()['sponsors'] for p in s['places']]
    assert (place['place'], place['times']) == ('Foul balls', 4)
    # It waits its turn behind anything bigger, and the at-bat still has its first
    slabs.post('/api/scorebug/settings', json={'every_foul': False})
    play(slabs, 'strikeout')
    last = look()['id']
    now[0] += 3
    play(slabs, 'foul')
    assert look()['id'] == last and not sb.game_state['fouled']
    foul()
    assert look()['id'] == now[0]
    # Hidden, vMix has it. Away for the break, it is back with this pitch
    play(slabs, 'hit', type='single')
    sb.slabs.bug(on=False)
    foul()
    assert len(fired) == 2
    monkeypatch.setitem(sb._break, 'bug', True)
    foul()
    assert len(fired) == 2 and look()['id'] == now[0]
    slabs.post('/api/reset')
    assert look() is None


# ── Whose broadcast it is ──
@pytest.fixture
def owner(slabs, tmp_path, monkeypatch):
    """A scoreboard that has not been set up yet."""
    monkeypatch.setattr(sb, 'CONFIG_PATH', str(tmp_path / 'config.json'))
    monkeypatch.setattr(sb, 'BRANDING', str(tmp_path / 'branding'))
    slabs.save = lambda **d: slabs.post('/api/config/save', json=d).get_json()
    yield slabs
    monkeypatch.undo()
    sb._apply_config()


def picture_file(size=(900, 300), kind='PNG'):
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', size, 'navy').save(out, kind)
    return {'file': (io.BytesIO(out.getvalue()), 'x')}


def test_first_launch_asks_whose_broadcast_it_is(owner):
    assert owner.get('/').headers['Location'].endswith('/setup')
    d = owner.get('/api/setup').get_json()
    assert d['first'] and not d['team'] and [t['name'] for t in d['teams']] == [n for n, _ in sb.CBL_TEAM_NAMES.values()]
    assert d['looks'][0]['id'] == 'barnstormers' and d['look'] == 'barnstormers'
    london = next(t for t in d['teams'] if t['id'] == 'LONDONMAJORS')
    assert (london['network'], london['city'], london['tickets'], london['has_logo']) == ('Majors TV', 'London', '', True)                                                # its logo comes with its look
    assert not next(t for t in d['teams'] if t['id'] == 'WELLANDJACKFISH')['has_logo']
    assert owner.save(team_name='London Majors', look='barnstormers', weather_city='')['success']
    assert owner.get('/').status_code == 200 and not owner.get('/api/setup').get_json()['first']


def test_the_barnstormers_broadcast_is_as_it_was(owner):
    for name in ('Chatham-Kent Barnstormers', 'Barnstormers'):
        owner.save(team_name=name)
        b = sb.broadcast()
        assert (b['name'], b['tickets'], b['colour'], b['look']) == ('Barnstormers TV', 'ckbarnstormers.com/single-game-tickets', '', 'barnstormers')
        assert owner.get('/brand/style.css').data == b'' and owner.get('/brand/logo').status_code == 200
        assert sb.weather.fields()['location'] == 'Chatham, ON'


def test_another_team_never_carries_our_name(owner):
    owner.save(team_name='London Majors')
    setup_game(owner)
    assert sb.weather.fields()['location'] == 'London, ON'
    g = preview(owner, 'matchup')['graphic']
    assert g['title'] == 'Majors TV' and g['network_logo'].startswith('/brand/logo')
    assert sb.broadcast()['logo'].endswith(os.path.join('majors', 'logo.png'))         # its own, whichever look it uses
    css = owner.get('/brand/style.css').get_data(as_text=True)
    assert '#000825' in css and 'hue' in css
    d = owner.get('/api/social').get_json()['brand']
    assert (d['name'], d['tint']) == ('Majors TV', '#000825')
    assert 'arnstormers' not in json.dumps({k: v for k, v in sb.broadcast().items() if k != 'look'})


def test_the_broadcast_logo(owner):
    owner.save(team_name='London Majors')
    before = owner.get('/api/onair').get_json()['brand']
    assert not owner.post('/api/setup/logo', data={'file': (io.BytesIO(b'words'), 'x.png')}).get_json()['success']
    d = owner.post('/api/setup/logo', data=picture_file()).get_json()
    assert d['success'] and d['logo'] and not d['warning']
    assert owner.get('/brand/logo').data[:4] == b'\x89PNG'
    assert owner.get('/api/onair').get_json()['brand'] != before == before           # the page in vMix opens itself again
    assert owner.get('/api/onair').get_json()['brand'] == owner.get('/api/scorebug').get_json()['look']
    owner.post('/api/setup/logo', data=picture_file(kind='WEBP'))
    assert len(os.listdir(sb.BRANDING)) == 1                                         # the old one is not left behind
    assert owner.delete('/api/setup/logo').get_json()['logo'] == '' and not os.listdir(sb.BRANDING)
    owner.save(team_name='Chatham-Kent Barnstormers')
    assert owner.get('/brand/logo').status_code == 200                               # back to the one that comes with the look


def test_setup_checks_what_was_typed(owner):
    assert 'not on this PC' in owner.save(team_name='London Majors', look='../secret')['error']
    assert 'city' in owner.save(team_name='London Majors', weather_city='Paris')['error']
    assert not owner.get('/api/setup').get_json()['values']['team_name']             # nothing is kept from a refused save
    owner.save(team_name=' London  Majors ', ticket_link='https://www.example.com/tickets/', ballpark='Our Park', social_handle='@us', network_name='LTV', weather_city='Guelph')
    b = sb.broadcast()
    assert (b['tickets'], b['name'], b['handle'], sb.club_name()) == ('example.com/tickets', 'LTV', '@us', 'London Majors')
    assert sb.ballpark('London Majors')[0] == 'Our Park' and sb.ballpark('Barrie Baycats')[0] != 'Our Park'
    assert sb.weather.fields()['location'] == 'Guelph, ON'


def test_the_corner_logo(owner):
    look = lambda: owner.get('/api/scorebug').get_json()['corner']
    setup_game(owner)
    assert look() == ''                                                              # not part of the usual look
    owner.save(team_name='London Majors', look='majors')
    assert look() == 'faded'
    owner.post('/api/scorebug/settings', json={'corner': 'solid'})
    assert look() == 'solid'
    owner.get('/api/slab/show?preset=replay')                                        # comes up in the same corner
    assert look() == ''
    owner.get('/api/slab/hide')
    assert look() == 'solid'
    owner.post('/api/scorebug/settings', json={'corner': 'off'})
    assert look() == ''


def test_a_look_can_bring_its_own_scorebug(owner, tmp_path, monkeypatch):
    import brand
    looks = tmp_path / 'looks'
    shutil.copytree(brand.LOOKS, looks)
    (looks / 'other').mkdir()
    (looks / 'other' / 'look.json').write_text(json.dumps({'name': 'Other TV', 'team': 'LONDONMAJORS'}))
    (looks / 'other' / 'scorebug.html').write_text('their own scorebug')
    monkeypatch.setattr(brand, 'LOOKS', str(looks))
    monkeypatch.setattr(brand, '_looks', {})
    owner.save(team_name='London Majors', look='other')
    assert owner.get('/scorebug').data == b'their own scorebug' and b'id="stage"' in owner.get('/onair').data
    assert owner.get('/brand/cover.jpg').status_code == 200                          # what it leaves out comes from the usual one
    assert owner.get('/brand/style.css').data == b''
    shutil.rmtree(looks / 'other')
    brand.looks(again=True)
    assert b'their own scorebug' not in owner.get('/scorebug').data and sb.broadcast()['look'] == 'barnstormers'


def test_weather_for_a_new_city_is_never_the_old_one(monkeypatch):
    w = sb.weather
    def slow(url, **k):
        w.use('Barrie')                 # changed while it was on its way
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'properties': {'lastUpdated': '2027-05-15T12:00:00Z'}})
    was = w._city
    try:
        w.use('London')
        monkeypatch.setattr(w.requests, 'get', slow)
        assert not w._fetch() and w._latest == {}
    finally:
        w.use(was)


def test_the_majors_look(owner):
    import graphics
    owner.save(team_name='London Majors', look='majors')
    for page in ('/scorebug', '/onair', '/onair2', '/brand/logo', '/brand/cover.jpg', '/brand/film.webm', '/brand/art/Archivo.woff2', '/brand/art/strip.webp'):
        assert owner.get(page).status_code == 200, page
    for name in ('look.json', '..%2Flook.json', 'nothing.webp', '..'):
        assert owner.get('/brand/art/' + name).status_code == 404
    assert owner.get('/brand/club').get_json()['logo'] == '/brand/art/mark.webp'     # the L alone in the small boxes
    setup_game(owner)
    logo = lambda: preview(owner, 'matchup')['graphic']['network_logo'].split('?')[0]
    assert logo() == '/brand/logo'
    owner.save(team_name='London Majors', look='barnstormers')
    assert logo() == '/brand/logo-light' and owner.get('/brand/logo-light').status_code == 200      # navy on our white plate
    assert owner.get('/api/social').get_json()['brand']['logo'].startswith('/brand/logo-light')
    assert owner.get('/api/setup').get_json()['own_logo'].startswith('/brand/logo-light')
    owner.save(team_name='London Majors', look='majors')
    page = owner.get('/onair').get_data(as_text=True)
    same = dict(re.findall(r"(\w+): '(\w+)'", re.search(r'const SAME = \{(.*?)\}', page)[1]))
    drawn = set(re.findall(r'^        (\w+)(?:\(g\) \{|: g => )', page.split('const DRAW = {')[1].split('const SAME')[0], re.M))
    assert {same.get(d, d) for d in graphics.DESIGNS} <= drawn                      # nothing falls back to a plain bar
    d = owner.get('/api/graphics/options').get_json()
    assert set(d['views']) >= set(graphics.VIEWS) and d['views']['slab'] != graphics.VIEWS['slab'] and d['bug_plays'] == ['bb', 'dp']
    assert owner.get('/brand/club').get_json()['tint'] == ''
    assert owner.get('/api/social').get_json()['brand']['shades']                    # its posts are navy, not our red
    owner.save(team_name='Welland Jackfish', look='majors')
    assert owner.get('/brand/club').get_json()['tint']
    assert sb.broadcast()['logo'].endswith(os.path.join('cbl', 'logo.png'))          # no broadcast logo of its own yet: the league's
    assert owner.get('/brand/club').get_json()['logo'].startswith('/brand/logo') and owner.get('/brand/logo').status_code == 200
    assert owner.get('/api/setup').get_json()['own_logo'] == '' and owner.get('/brand/league').status_code == 200


def test_the_league_look(owner):
    import graphics
    owner.save(team_name='Welland Jackfish', look='league')
    setup_game(owner)
    page = owner.get('/onair').get_data(as_text=True)
    same = dict(re.findall(r"(\w+): '(\w+)'", re.search(r'const SAME = \{(.*?)\}', page)[1]))
    drawn = set(re.findall(r'^        (\w+)(?:\(g\) \{|: g => )', page.split('const DRAW = {')[1].split('const SAME')[0], re.M))
    assert {same.get(d, d) for d in graphics.DESIGNS} <= drawn
    for path in set(re.findall(r'/brand/art/[\w.-]+', page + owner.get('/scorebug').get_data(as_text=True))):
        assert owner.get(path).status_code == 200, path
    club = lambda: owner.get('/brand/club').get_json()
    assert club()['city'] == '/brand/art/city-WELLANDJACKFISH.webp' and owner.get(club()['city']).mimetype == 'image/webp'
    assert (club()['place'], club()['name']) == ('bottom', 'Jackfish TV')
    assert owner.get('/api/graphics/options').get_json()['bug_plays'] == []          # walks and double plays are London's
    owner.save(team_name='Somewhere Else', look='league')
    assert club()['city'] == '/brand/art/city-park.svg' and owner.get(club()['city']).mimetype == 'image/svg+xml'


def test_the_scorebug_can_sit_in_either_corner(owner):
    owner.save(team_name='Welland Jackfish', look='league')
    setup_game(owner)
    bug, options = lambda: owner.get('/api/scorebug').get_json(), lambda: owner.get('/api/graphics/options').get_json()
    was, low = bug()['look'], options()['views']['stats']
    assert bug()['on'] and not bug()['aside'] and options()['bug_place'] == 'bottom'
    for design, stays in (('matchup', False), ('ticker', True), ('starting-soon', False)):
        owner.get(f'/api/slab/show?preset={design}')
        assert (bug()['on'], bug()['aside']) == (stays, not stays), design
        assert sb.slabs.bug()['on']                                                  # only for as long as the graphic is up
        owner.get('/api/slab/hide')
        assert bug()['on']
    assert 'top or the bottom' in owner.save(bug_place='middle')['error']
    owner.save(bug_place='top')
    assert bug()['look'] != was and options()['bug_place'] == 'top' and options()['views']['stats'] != low      # the pages on air open again
    owner.get('/api/slab/show?preset=matchup')
    assert bug()['on']
    owner.save(look='majors')
    assert options()['bug_place'] == '' and not bug()['aside'] and owner.get('/brand/club').get_json()['place'] == ''


def test_the_cable_14_look(owner):
    import graphics
    owner.save(team_name='Hamilton Cardinals', look='cable14')
    setup_game(owner, home={'name': 'Hamilton Cardinals', 'abbr': 'HAM', 'pitcher': {'name': 'Bo Bullpen', 'number': '31'},
                            'lineup': [{'name': f'Home Hitter{i}', 'number': i, 'position': '1b'} for i in range(1, 10)]})
    bug, options = lambda: owner.get('/api/scorebug').get_json(), lambda: owner.get('/api/graphics/options').get_json()
    page = owner.get('/onair1').get_data(as_text=True)
    drawn = set(re.findall(r'^        (\w+)(?:\(g\) \{|: g => )', page.split('const DRAW = {')[1].split('const SAME')[0], re.M))
    same = dict(re.findall(r"(\w+): '(\w+)'", page.split('const SAME = {')[1].split('}')[0]))
    assert {same.get(d, d) for d in graphics.DESIGNS} <= drawn                       # nothing falls back to a plain bar
    css = owner.get('/brand/art/cable.css').get_data(as_text=True)
    for path in {*re.findall(r'/brand/art/[\w.-]+', page + owner.get('/scorebug').get_data(as_text=True)), *(f'/brand/art/{f}' for f in re.findall(r'url\(["\']?(?:/brand/art/)?([\w.-]+)', css))}:
        assert owner.get(path).status_code == 200, path
    assert (bug()['on'], bug()['strip'], bug()['home']['city'], bug()['home']['nickname']) == (True, '', 'Hamilton', 'Cardinals')
    assert options()['bug_place'] == '' and options()['bug_plays'] == ['bb', 'dp']
    # A batter opens inside the scorebug; other lower thirds and full screens have its place to themselves
    for side in ('away', 'home'):
        sb.game_state['top_inning'] = side == 'away'
        assert owner.get('/api/slab/show?preset=batter').get_json()['success']
        assert (bug()['on'], bug()['aside'], bug()['strip']) == (False, True, side)
        assert on_air(owner)['graphic']['side'] == side and on_air(owner)['graphic']['abbr']
    owner.get('/api/slab/hide')
    for design, stays in (('matchup', False), ('ticker', True), ('starting-soon', False)):
        owner.get(f'/api/slab/show?preset={design}')
        assert (bug()['on'], bug()['strip']) == (stays, ''), design
        owner.get('/api/slab/hide')
        assert bug()['on']


def test_the_cbl_look_2(owner):
    import graphics
    owner.save(team_name='Welland Jackfish', look='league2')
    setup_game(owner)
    bug, options = lambda: owner.get('/api/scorebug').get_json(), lambda: owner.get('/api/graphics/options').get_json()
    page, scorebug = owner.get('/onair1').get_data(as_text=True), owner.get('/scorebug').get_data(as_text=True)
    drawn = set(re.findall(r'^        (\w+)(?:\(g\) \{|: g => )', page.split('const DRAW = {')[1].split('const SAME')[0], re.M))
    same = dict(re.findall(r"(\w+): '(\w+)'", page.split('const SAME = {')[1].split('}')[0]))
    assert {same.get(d, d) for d in graphics.DESIGNS} <= drawn                       # nothing falls back to a plain bar
    assert graphics.DESIGNS.keys() - options()['views'].keys() <= set(graphics.MOVING)    # and each has its own part of the screen in the previews
    cloth = owner.get('/brand/art/cloth.js')
    assert cloth.status_code == 200 and cloth.mimetype == 'text/javascript'          # a browser won't run it as anything else
    asked = {*re.findall(r'/brand/art/[\w.-]+', page + scorebug), *(f'/brand/art/{f}' for f in re.findall(r"'([\w-]+\.(?:webp|png))'", cloth.get_data(as_text=True) + scorebug)), '/brand/art/cbl.webp'}
    assert len(asked) > 20
    for path in asked:
        assert owner.get(path).status_code == 200, path
    assert owner.get('/brand/club').get_json()['place'] == options()['bug_place'] == '' and options()['bug_plays'] == []
    # The scorebug is in the top corner, so only full screens have it make way
    for design, stays in (('matchup', True), ('batter', True), ('ticker', True), ('starting-soon', False)):
        owner.get(f'/api/slab/show?preset={design}')
        assert (bug()['on'], bug()['aside']) == (stays, not stays), design
        owner.get('/api/slab/hide')
        assert bug()['on']


def test_the_words_between_innings_stay_up_in_extra_innings():
    """CBL Look 2's dial says MID 10 until play starts again. The runner an extra inning starts with isn't play."""
    turns_back = re.search(r"if \(bug\.held === 'over' && \((.+)\)\) return back\(\);", in_page('follow', 'looks/league2/scorebug.html'))[1]
    assert 'g.balls' in turns_back and 'S.on[i]' in turns_back and 'some(Boolean)' not in turns_back


def test_an_all_white_logo_is_navy_on_the_white_plates(owner):
    from PIL import Image, ImageDraw
    def upload(colour):
        logo, data = Image.new('RGBA', (300, 100)), io.BytesIO()
        ImageDraw.Draw(logo).ellipse((20, 10, 280, 90), fill=colour)
        logo.save(data, 'PNG')
        assert owner.post('/api/setup/logo', data={'file': (io.BytesIO(data.getvalue()), 'logo.png')}).get_json()['success']
    def middle(url):
        logo = Image.open(io.BytesIO(owner.get(url).data)).convert('RGBA')
        return logo.getpixel((logo.width // 2, logo.height // 2))
    upload('#ffffff')
    assert middle('/brand/logo') == (255, 255, 255, 255) and middle('/brand/logo-light') == (0x1c, 0x3d, 0x6e, 255)
    upload('#c8102e')                                                               # any other is left as it is
    assert middle('/brand/logo') == middle('/brand/logo-light') == (0xc8, 0x10, 0x2e, 255)
    assert len(os.listdir(sb.BRANDING)) == 1
    owner.delete('/api/setup/logo')
    assert os.listdir(sb.BRANDING) == []


def test_setup_starts_each_team_on_a_look(owner):
    d = owner.get('/api/setup').get_json()
    looks = {t['id']: t['look'] for t in d['teams']}
    assert (looks.pop('CHATHAMKENTBARNSTORMERS'), looks.pop('LONDONMAJORS'), looks.pop('HAMILTONCARDINALS')) == ('barnstormers', 'majors', 'cable14')
    assert set(looks.values()) == {'league'} == {d['league_look']}
    assert {k['id']: k['place'] for k in d['looks']} == {'barnstormers': '', 'cable14': '', 'league': 'bottom', 'league2': '', 'majors': ''}
    for k in d['looks']:
        assert owner.get('/brand/look/' + k['id']).status_code == 200


def test_examples_are_about_the_club_on_the_setup_page(owner):
    owner.save(team_name='London Majors', look='majors')
    for design in sb.graphics.DESIGNS:
        said = json.dumps({k: v for k, v in sb.graphic_example(design).items()})
        assert 'arnstormers' not in said and 'Chatham-Kent' not in said, design
    owner.save(team_name='Barrie Baycats')
    g = sb.graphic_example('matchup')
    assert (g['home_last'], g['away_last']) == ('Baycats', 'Barnstormers')
    owner.save(team_name='Chatham-Kent Barnstormers')
    assert sb.graphic_example('matchup')['home_last'] == 'Barnstormers'


def test_walks_and_double_plays_in_the_scorebug(owner):
    owner.save(team_name='London Majors', look='majors')
    setup_game(owner)
    extra = lambda: owner.get('/api/scorebug').get_json()['extra']
    assert extra() is None and owner.get('/api/scorebug').get_json()['banner'] == 'Majors TV'
    owner.post('/api/walk', json={})
    assert (extra()['kind'], extra()['side'], extra()['fresh']) == ('bb', 'away', True)
    owner.post('/api/undo')
    assert extra() is None
    owner.post('/api/walk', json={})
    play(owner, 'gidp')
    assert (extra()['kind'], extra()['side']) == ('dp', 'home')                      # the team that turned it
    owner.post('/api/scorebug/settings', json={'extras': False})
    assert extra() is None
    owner.post('/api/scorebug/settings', json={'extras': True})
    owner.save(team_name='Chatham-Kent Barnstormers', look='barnstormers')
    assert extra() is None                                                           # ours has no animation for it


def test_the_manual_opens_from_every_main_page(owner):
    owner.save(team_name='London Majors')
    r = owner.get('/help')
    assert r.status_code == 200 and r.mimetype == 'application/pdf' and r.data.startswith(b'%PDF')
    for page in ('/', '/graphics', '/gameday'):
        assert b'href="/help"' in owner.get(page).data, page


def test_league_assets_page(owner):
    from PIL import Image
    owner.save(team_name='London Majors', look='majors')
    assert b'/api/assets' in owner.get('/assets').data and b'href="/assets"' in owner.get('/graphics').data
    d = owner.get('/api/assets').get_json()
    assert d['wipes'][0]['team'] == 'LONDONMAJORS'                                   # the team using it comes first
    assert {w['team'] for w in d['wipes']} == {''} | set(sb.CBL_TEAM_NAMES)
    for w in d['wipes']:
        assert w['about'] and 0 < w['cut'] < w['length'], w['id']
        for kind in ('webm', 'jpg'):
            assert owner.get(f"/assets/wipe/{w['id']}.{kind}").status_code == 200
        with Image.open(io.BytesIO(owner.get(f"/assets/wipe/{w['id']}.webp").data)) as film:
            assert film.size == (1920, 1080) and round(film.n_frames * 1000 / 30) == w['length'], w['id']
            clear = {}
            for n in (0, w['cut'] * 30 // 1000, film.n_frames - 1):
                film.seek(n)
                clear[n] = film.convert('RGBA').getchannel('A').getextrema()
            first, cut, last = clear.values()
            assert first == last == (0, 0) and cut[0] >= 250, w['id']                # see-through at both ends, solid at the cut
    for a in d['art']:
        assert owner.get(a['url']).status_code == 200
        assert owner.get(a['url'] + '?save').data.startswith(b'\x89PNG')
    for gone in ('/assets/wipe/nobody.zip', '/assets/art/city-NOBODY', '/assets/art/wordmark-..', '/assets/art/config.json'):
        assert owner.get(gone).status_code == 404


def test_wipe_pictures_for_vmix(owner):
    from zipfile import ZipFile
    w = owner.get('/api/assets').get_json()['wipes'][0]
    with ZipFile(io.BytesIO(owner.get(f"/assets/wipe/{w['id']}.zip").data)) as z:
        names = [n for n in z.namelist() if n.endswith('.png')]
        assert names[0].endswith('wipe_001.png') and round(len(names) * 1000 / 30) == w['length']
        assert z.read(names[5]).startswith(b'\x89PNG')
        assert f"{w['cut']} ms" in z.read(next(n for n in z.namelist() if n.endswith('.txt'))).decode()


def test_full_screens_can_use_a_wipe(slabs):
    setup_game(slabs, home={'name': 'Barnstormers', 'lineup': [{'name': 'Home Hitter1'}]}, away={'name': 'London Majors', 'lineup': [{'name': 'Al Away'}]})
    keys, person = {'design': 'keys', 'text': {'home1': 'Win'}}, slab(design='player')

    def said(spec):
        w = slabs.post('/api/graphics/preview', json={'slab': spec}).get_json()['graphic'].get('wipes')
        return w and tuple(w[way] and w[way]['id'] for way in ('in', 'out'))
    save = lambda **k: slabs.post('/api/config/save', json=k).get_json()
    before = sb.broadcast_stamp()
    try:
        assert said(keys) == (None, None) and said(slab()) is None                     # only full screens have them
        assert save(wipe_in='LONDONMAJORS')['success']
        assert said(keys) == said(person) == ('LONDONMAJORS', None)
        options = slabs.get('/api/graphics/options').get_json()
        assert (options['wipe_in'], options['wipe_out']) == ('LONDONMAJORS', '') and len(options['wipes']) == len(sb.wipes.all())
        assert not save(wipe_out='nobody').get('success') and said(keys)[1] is None
        assert sb.broadcast_stamp() == before                        # the page on air isn't opened again for it
        # one graphic's own choice comes first, and is saved with it
        assert said({**keys, 'wipe_in': 'cbl-slant', 'wipe_out': 'BARRIEBAYCATS'}) == ('cbl-slant', 'BARRIEBAYCATS')
        assert said({**keys, 'wipe_in': 'none'}) == (None, None)
        kept = slabs.post('/api/graphics/presets', json={'name': 'Keys', 'slab': {**keys, 'wipe_in': 'cbl-slant', 'wipe_out': 'nobody'}}).get_json()['preset']['slab']
        assert kept['wipe_in'] == 'cbl-slant' and 'wipe_out' not in kept
        assert 'wipe_in' not in sb.graphics.clean({**slab(), 'wipe_in': 'cbl-slant'}) and 'wipe_in' not in sb.graphics.clean({**keys, 'wipe_in': 'player'})
        # to match: the team a graphic is about, or the league's
        assert save(wipe_in='match')['success']
        assert said(keys) == ('cbl-circle', None) and said(person) == ('CHATHAMKENTBARNSTORMERS', None)
        assert said({'design': 'lineup', 'side': 'away'}) == ('LONDONMAJORS', None)
        assert said({**slab(design='player'), 'team': 'Nobody Special'})[0] == 'cbl-circle'
    finally:
        save(wipe_in='', wipe_out='')
    script = slabs.get('/wipe.js')
    assert script.status_code == 200 and script.mimetype == 'text/javascript'
    for page in ('onair.html', 'looks/cable14/onair.html', 'looks/league/onair.html', 'looks/league2/onair.html', 'looks/majors/onair.html'):
        with open(os.path.join(ROOT, page), encoding='utf-8') as f:
            assert '<script src="/wipe.js">' in f.read()


def test_action_photo_leaves_out_what_is_not_the_player(tmp_path, monkeypatch):
    import numpy as np
    from headshots import Headshots
    from PIL import Image
    shots, looks = Headshots(str(tmp_path / 'out')), []

    def look(photo):
        """Both models find whatever is red."""
        looks.append(photo.size)
        a = np.asarray(photo.resize((320, 320)), np.float32)
        return [(a[..., 0] > a[..., 1] + 60).astype(np.float32)] * 2
    monkeypatch.setattr(shots, '_look', look)
    im = Image.new('RGB', (1000, 600), (0, 90, 0))
    im.paste((220, 20, 20), (300, 100, 450, 500))                    # the player, a fielder far off and the ball
    im.paste((220, 20, 20), (800, 200, 840, 300))
    im.paste((220, 20, 20), (600, 40, 620, 60))
    source = str(tmp_path / 'a.png')
    im.save(source)
    wait_for(lambda: shots.ready(source, 'Al Arm', whole=True) != source)
    done = shots.ready(source, 'Al Arm', whole=True)
    assert done.endswith('-action.png') and shots.status()['finished'] == 1
    wide, high = Image.open(done).size
    assert abs(wide - 150) < 12 and abs(high - 400) < 12             # all of the player and nothing else
    assert looks[0] == (1000, 600) and looks[1][0] < 300             # the second look is up close
    field = np.zeros((320, 320), np.float32); person = field.copy()
    field[100:, :] = 1; person[80:200, 100:140] = 1
    near = Headshots._near(field, person)
    assert near[150, 120] == 1 and near[150, 142] > .5 and near[300, 10] == 0


def test_player_wipe_uses_action_photos_then_the_headshot(slabs, tmp_path, monkeypatch):
    team = slabs.post('/api/teams', json={'name': 'Barnstormers', 'primary': '#112233', 'secondary': '#eeeeee'}).get_json()['team']
    monkeypatch.setattr(sb.headshots, 'ready', lambda source, name='', whole=False: source)
    monkeypatch.setattr(sb, 'cut_out', lambda shot: shot)
    monkeypatch.setitem(sb._batting_cache_full, 'home hitter1', {'headshotUrl': 'https://x.test/h1.jpg'})

    def up(label, colour):
        from PIL import Image
        buf = io.BytesIO(); Image.new('RGBA', (20, 20), colour).save(buf, 'PNG'); buf.seek(0)
        return slabs.post(f"/api/teams/{team['id']}/assets", data={'file': (buf, 'x.png'), 'kind': 'action', 'label': label})
    wipe = lambda **own: slabs.post('/api/graphics/preview', json={'slab': slab(design='player', **own)}).get_json()['graphic'].get('wipe')
    save = lambda value: slabs.post('/api/config/save', json={'wipe_player': value}).get_json().get('success')
    try:
        assert wipe() is None
        assert not save('maybe') and save('on')
        shot = wipe()['photos']
        assert len(shot) == 1 and not wipe()['action']
        assert up(' ', 'red').status_code == 400                      # nobody would ever find it
        assert up('home  HITTER1', 'red').status_code == 200 and up('Somebody Else', 'blue').status_code == 200
        one = wipe()
        assert one['action'] and len(one['photos']) == 2 and one['photos'][1] == shot[0]
        assert up('Home Hitter1', 'green').status_code == 200
        two = wipe()['photos']
        assert not wipe(wipe_in='none') and wipe(wipe_in='player') and save('') and wipe(wipe_in='player') and not wipe()        # for one graphic
        assert len(two) == 2 and two[1] == one['photos'][0] and two[0] not in shot + one['photos']
    finally:
        save('')
        slabs.delete(f"/api/teams/{team['id']}")
    assert slabs.get('/wipe-texture.webp').status_code == 200


def test_player_wipe_never_waits_for_the_cbl(slabs, monkeypatch):
    def slow(*a, **k):
        raise AssertionError('the on-air page would wait for this')
    monkeypatch.setattr(sb, '_team_roster', slow)
    monkeypatch.setattr(sb, 'roster_players', slow)
    monkeypatch.setitem(sb._batting_rosters, 'BARRIEBAYCATS', [{'fullName': 'Cy Cat', 'position': 'CF'}])
    monkeypatch.setitem(sb._jersey_cache, ('Barrie Baycats', sb.SUPABASE_SEASON), (time.time(), {'Cy Cat': '7'}))
    assert sb.number_and_position('Barrie Baycats', 'Cy Cat') == ('7', 'CF')
    assert sb.number_and_position('Barrie Baycats', 'Nobody') == sb.number_and_position('', 'Cy Cat') == ('', '')

    class Loading:
        def join(self, *a):
            raise AssertionError('it waited')
    monkeypatch.setattr(sb, '_in_background', lambda what, load: Loading())
    assert sb.jersey_numbers('Guelph Royals', wait=0) == {}


def test_photo_checklist(slabs, monkeypatch):
    team = slabs.post('/api/teams', json={'name': 'Barrie Baycats', 'primary': '#112233', 'secondary': '#eeeeee'}).get_json()['team']
    monkeypatch.setattr(sb.headshots, 'ready', lambda source, name='', whole=False: source)
    monkeypatch.setattr(sb, 'roster_players', lambda name: [{'name': n, 'number': '', 'position': ''} for n in ('Al Zed', 'Bo Able', 'Cy Mid')])
    monkeypatch.setitem(sb._batting_cache_full, 'bo able', {'headshotUrl': 'https://x.test/b.jpg'})

    def up(kind, label):
        from PIL import Image
        buf = io.BytesIO(); Image.new('RGBA', (20, 20), 'red').save(buf, 'PNG'); buf.seek(0)
        assert slabs.post(f"/api/teams/{team['id']}/assets", data={'file': (buf, 'x.png'), 'kind': kind, 'label': label}).status_code == 200
    try:
        for kind, label in (('action', 'al zed'), ('action', 'Al Zed'), ('headshot', 'Cy Mid'), ('action', 'Someone Gone'), ('logo', 'Logo')):
            up(kind, label)
        d = slabs.get('/api/teams/photos?team=Barrie Baycats').get_json()
        assert [(p['name'], p['action'], p['headshot']) for p in d['players']] == [('Bo Able', 0, 'cbl'), ('Cy Mid', 0, 'yours'), ('Al Zed', 2, '')]
        assert d['strays'] == ['Someone Gone']
        assert slabs.get('/api/teams/photos').get_json()['players'] == []
    finally:
        slabs.delete(f"/api/teams/{team['id']}")


def test_posts_on_white_never_use_a_white_logo(slabs, monkeypatch):
    setup_game(slabs)
    sb.game_state['away']['name'], sb.game_state['home']['name'] = 'London Majors', US
    monkeypatch.setattr(sb, 'load_config', lambda: {'team_name': 'Barnstormers', 'look': 'league'})
    monkeypatch.setattr(sb, 'bug_logo', lambda team: f'/white/{team}')
    monkeypatch.setattr(sb, 'circle_logo', lambda team, source='': f'/dark/{team}')
    d = slabs.get('/api/social').get_json()
    assert d['matchup']['graphic']['away_logo'] == d['lineups']['away']['graphic']['logo'] == '/dark/London Majors'


def test_qr_codes_are_right():
    """These were matched against another QR tool, and read back by a scanner, at every size."""
    import qr
    sums = {n: hashlib.sha1(str(qr.grid('https://' + ('abc1-.x?' * 40)[:n - 8])).encode()).hexdigest()[:10] for n in (14, 20, 42, 60, 84, 100, 122, 150, 180, 213)}
    assert sums == {14: 'b8cc0bcb0c', 20: '710acf433a', 42: 'c56c570f89', 60: 'c68e590908', 84: '5d35db4698', 100: '9acd687b1b', 122: '015cb119e8', 150: '113f2c5f65', 180: 'f1af3fc5e2', 213: '6861514d1b'}
    assert [len(qr.grid('x' * n)) for n in (14, 15, 213)] == [21, 25, 57]
    with pytest.raises(ValueError):
        qr.grid('x' * 214)
    assert qr.picture('https://a.ca').startswith('data:image/svg+xml,')


def test_be_right_back(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    monkeypatch.setattr(sb, 'broadcast', lambda real=sb.broadcast: {**real(), 'tickets': 'us.com/tickets'})
    ask = lambda **over: shown(slabs, design='brb', **over)
    setup_game(slabs)
    assert 'not started' in ask()['why']
    state = sb.game_state
    slabs.post('/api/ball')
    g = ask()['graphic']
    up = [p['name'] for p in state['away']['lineup']]
    assert (g['title'], g['tag'], g['away_R'], g['line'], g['due_title']) == ('Be Right Back', 'Top 1st', '0', 'us.com/tickets', 'Due Up')
    assert [g[f'p{n}_name'] for n in (1, 2, 3)] == up[:3] and g['p1_line'].endswith('First time up')
    g = ask(text={'title': 'Injury delay', 'line': 'Back in a moment'})['graphic']
    assert (g['title'], g['line']) == ('Injury delay', 'Back in a moment')
    # On the air, the next pitch takes it off and leaves anything else up
    on = lambda: sorted(sb.slabs.on_air)
    for screen, design in ((1, 'brb'), (2, 'standings')):
        sb.slabs.show('', {'design': design, 'screen': screen})
        sb.slabs.on_air.add(screen)
    slabs.post('/api/graphics/stars', json={'names': [], 'note': ''})
    assert on() == [1, 2]
    slabs.post('/api/strike')
    assert on() == [2]
    # The game is over: nobody is due up
    state['game_final'] = True
    g = ask()['graphic']
    assert g['tag'].startswith('Final') and not g['due_title'] and g['bye'] == 'Stay with us'


def test_due_up_leaves_be_right_back_alone(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    for name in ('BREAK_DELAY', 'BUG_LEAVES'):
        monkeypatch.setattr(sb, name, 0)
    setup_game(slabs)
    slabs.post('/api/ball')
    sb.slabs.bug(on=True)
    for screen in (1, 2):
        sb.slabs.on_air.clear()
        sb.slabs.show('', {'design': 'brb', 'screen': screen})
        sb.slabs.on_air.add(screen)
        sb._break.update(due=0, bug=False)
        sb.start_break()
        time.sleep(.3)
        assert sb.designs_up() == {'brb'} and not sb.slabs.bug()['on']
        sb.end_break()
        assert not sb.slabs.on_air and sb.slabs.bug()['on']


def test_show_open_and_bumpers(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    monkeypatch.setattr(sb, '_moving_up', {})
    clock = [100.0]
    monkeypatch.setattr(sb.time, 'monotonic', lambda: clock[0])
    setup_game(slabs)
    # Before the first pitch there is no score to show
    g = shown(slabs, design='sting')['graphic']
    assert g['title'] == "We'll Be Right Back" and 'away_R' not in g and g['network_logo'] and not g['tag']
    slabs.post('/api/ball')
    g = shown(slabs, design='sting', source='back', wipe_in='classic', text={'line': 'Now batting'})['graphic']
    assert (g['title'], g['away_R'], g['tag'], g['line']) == ('Welcome Back', '0', 'Top 1st', 'Now batting')
    assert g['video'] and not g.get('wipes')
    for start, words in (('19:05', 'Tonight on '), ('13:05', 'Today on ')):
        monkeypatch.setattr(sb, 'setup_state', lambda real=sb.setup_state, start=start: {**real(), 'first_pitch': start})
        assert shown(slabs, design='opener')['graphic']['title'].startswith(words)
    assert shown(slabs, design='opener')['graphic']['away_last']
    # The open and the bumper back go off by themselves, and the one into a break waits for the break or the next pitch
    up = lambda: slabs.get('/api/onair').get_json()['on']
    for preset, lasts in (('show-open', 12), ('from-break', 6), ('to-break', 0)):
        assert slabs.get('/api/slab/show?preset=' + preset).get_json()['success'] and up()
        clock[0] += (lasts or 600) - 1
        assert up()
        clock[0] += 2
        assert up() == (not lasts)
    slabs.post('/api/strike')
    assert not up()
    # Shown a second time, it plays all the way through again
    assert slabs.get('/api/slab/show?preset=from-break').get_json()['success'] and up()
    clock[0] += 5
    assert up()
    script = slabs.get('/opener.js').get_data(as_text=True)
    assert 'opening' in script
    for page in ('onair.html', 'looks/cable14/onair.html', 'looks/league/onair.html', 'looks/league2/onair.html', 'looks/majors/onair.html'):
        with open(page, encoding='utf-8') as f:
            assert '<script src="/opener.js">' in f.read()


def test_at_bats_graphic(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'DOUBLE_TAP', 0)
    setup_game(slabs)
    monkeypatch.setattr(sb, 'setup_state', lambda real=sb.setup_state: {**real(), 'first_pitch': '19:05'})
    ask = lambda **over: shown(slabs, design='atbats', type='player', **over)
    slabs.post('/api/ball')
    assert 'has not batted yet' in ask(name='@batter')['why']
    assert 'Choose a batter' in slabs.post('/api/graphics/preview', json={'slab': {'design': 'atbats', 'type': 'player', 'name': '@pitcher', 'role': 'pitch'}}).get_json().get('error', '')
    p = sb.current_batter()[1]
    p.update(plate_appearances=5, at_bats=4, hits=2)
    p['at_bat_log'] = [{'result': r, 'inning': i, 'half': 'top', 'is_hit': r in ('1B', '2B'), 'is_ab': r != 'BB'} for i, r in ((1, 'K'), (2, '1B'), (4, 'BB'), (6, '2B'), (8, 'GO'))]
    g = ask(name='@batter')['graphic']
    assert [(r['label'], r['value']) for r in g['rows']] == [('2nd', 'Single'), ('4th', 'Walk'), ('6th', 'Double'), ('8th', 'Groundout')]
    assert g['heading'] == 'At-Bats' and g['tab'].startswith('Tonight: 2 for 4')


def test_break_roll_out(vmix, monkeypatch):
    c, state = vmix.c, lambda: vmix.c.get('/api/onair').get_json()
    asked = []
    monkeypatch.setattr(sb.league, '_fetch_teams', lambda season: None)
    monkeypatch.setattr(sb.http_requests, 'get', lambda url, real=vmix.get, **kw: asked.append(url) or real(url, **kw))
    monkeypatch.setitem(sb.vmix_config, 'enabled', True)
    monkeypatch.setattr(sb.time, 'sleep', lambda s, real=time.sleep, now=vmix.now: (now.__setitem__(0, now[0] + .05), real(.001))[1])
    threads = []
    monkeypatch.setattr(sb.threading, 'Thread', lambda real=threading.Thread, **kw: threads.append(real(**kw)) or threads[-1])
    def press(what='break-out'):
        threads.clear()
        assert c.post('/api/' + what).get_json()['success']
        for t in threads:
            t.join(20)
            assert not t.is_alive()
    c.post('/api/ball')
    sb.ad_round()
    c.post('/api/scorebug/show')
    c.get('/api/slab/show?preset=crew')
    idle = state()['roll']
    assert idle['id'] == 0 and idle['wipe']['id'] == 'CHATHAMKENTBARNSTORMERS' and idle['wipe']['cut'] < idle['wipe']['hold'] and idle['logo'] and idle['sound']
    assert 'roll' not in c.get('/api/onair?screen=2').get_json()
    # Everything comes off, then vMix cuts to the List and plays it from the top
    began = vmix.now[0]
    vmix.sent.clear()
    press()
    assert vmix.sent == ['SelectIndex', 'CutDirect', 'Play'] and vmix.now[0] - began > 4
    assert state()['roll']['id'] == 0 and not sb.slabs.on_air and not sb.slabs.bug()['on']
    # Told not to start the ads, it stays black until the program changes, or for so long
    assert c.post('/api/ads/settings', json={'roll': False}).get_json()['success']
    vmix.sent.clear()
    began = vmix.now[0]
    state()
    press()
    assert vmix.sent == [] and vmix.now[0] - began > sb.ROLL_BLACK + sb.ROLL_WAIT - 1 and state()['roll']['id'] == 0
    # An empty List is never cut to
    c.post('/api/ads/settings', json={'roll': True})
    vmix.items.clear()
    press()
    assert vmix.sent == [] and 'empty' in sb.ad_link['error']
    # A pitch, Clear or Everything off stops it
    monkeypatch.setattr(sb, 'run_roll', lambda *a: None)
    for stop in ('ball', 'slab/hide', 'roll-break'):
        press()
        assert state()['roll']['id']
        c.post('/api/' + stop)
        assert not state()['roll']['id'], stop
    # Its settings
    assert c.post('/api/config/save', json={'wipe_break': 'cbl-slant', 'break_sound': 'off'}).get_json()['success']
    assert state()['roll']['wipe']['id'] == 'cbl-slant' and not state()['roll']['sound']
    assert not c.post('/api/config/save', json={'wipe_break': 'nope'}).get_json()['success']
    c.post('/api/config/save', json={'wipe_break': '', 'break_sound': ''})
    for which in ('full', 'short'):
        assert c.get(f'/rollout-{which}.webm').mimetype == 'audio/webm'
    monkeypatch.setattr(sb.brand, 'usual_logo', lambda *a: '')
    monkeypatch.setattr(sb, '_uploaded_logo', lambda *a: '')
    assert state()['roll']['logo'] == ''
    for w in sb.wipes.all():
        assert w['cut'] < w['hold'] < w['length'], w['id']


def test_the_scorebug_waits_for_its_animation(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'scorebug_milestone', lambda bug: None)
    monkeypatch.setattr(sb, 'look_has', lambda key, usual, real=sb.look_has: ('bb', 'dp') if key == 'plays' else real(key, usual))
    bug, now = sb.slabs.bug(on=True), time.time()
    state = sb.game_state
    state.update(last_homerun={}, last_strikeout=None, last_extra={})
    assert sb.bug_plays_until(bug) == 0
    state['last_extra'] = {'at': now, 'side': 'home', 'kind': 'dp'}
    assert sb.bug_plays_until(bug) == now + sb.EXTRA_TIME > now + 3
    monkeypatch.setattr(sb, 'scorebug_play', lambda bug: {'kind': 'k', 'id': now})
    assert sb.bug_plays_until(bug) == now + sb.STRIKEOUT_TIME
    monkeypatch.setattr(sb, 'scorebug_milestone', lambda bug: {'id': now + 1})
    assert sb.bug_plays_until(bug) == now + sb.STRIKEOUT_TIME + sb.MILESTONE_TIME
    monkeypatch.setattr(sb, 'scorebug_milestone', lambda bug: {'id': now - 500})         # one from earlier
    assert sb.bug_plays_until(bug) == now + sb.STRIKEOUT_TIME


def test_tickets_graphic(slabs, monkeypatch):
    monkeypatch.setattr(sb, 'broadcast', lambda real=sb.broadcast: {**real(), 'tickets': ''})
    assert 'Type a web address' in shown(slabs, design='tickets')['why']
    for bad in ('tickets', 'two words.com', 'javascript:alert(1)', 'http://'):
        assert 'should look like' in shown(slabs, design='tickets', text={'link': bad})['why']
    monkeypatch.setattr(sb, 'next_home_game', lambda: None)
    g = shown(slabs, design='tickets', text={'link': 'https://www.yourteam.com/tickets/?utm=tv', 'offer': 'Kids free'})['graphic']
    assert g['link'] == 'yourteam.com/tickets' and g['code_image'] == sb.qr.picture('https://www.yourteam.com/tickets/?utm=tv')     # short to read, whole in the code
    assert (g['title'], g['call'], g['offer'], g['bye']) == ('Get Your Tickets', 'Scan to Buy', 'Kids free', 'See you at the ballpark')
    assert shown(slabs, design='tickets', text={'link': 'yourteam.com'})['graphic']['code_image'] == sb.qr.picture('https://yourteam.com')
    # Filled in by hand, the code still follows the address
    hand = shown(slabs, design='tickets', manual={'title': 'Tickets', 'link': 'other.ca/buy'})['graphic']
    assert hand['code_image'] == sb.qr.picture('https://other.ca/buy')


def test_photo_graphic(slabs, tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setattr(sb, 'GRAPHIC_IMAGES', str(tmp_path / 'pictures'))
    assert shown(slabs, design='photo')['why'] == 'Upload a photo'
    raw = io.BytesIO()
    Image.new('RGB', (900, 1300), 'navy').save(raw, 'PNG')
    name = slabs.post('/api/graphics/image', data={'file': (io.BytesIO(raw.getvalue()), 'fan.png')}).get_json()['image']
    g = shown(slabs, design='photo', image=name, text={'caption': 'Section 104'})['graphic']
    assert g['caption'] == 'Section 104' and g['title'] and not g['crop']
    for picture in (g['image'], g['back_image']):
        assert slabs.get(picture).status_code == 200
    assert shown(slabs, design='photo', image=name, source='fill')['graphic']['crop'] is True
    assert shown(slabs, design='photo', image='../../config.json')['why'] == 'Upload a photo'


def test_background_removal_sends_no_usage_statistics(monkeypatch, tmp_path):
    """It has to be off before the library loads, which is when it starts."""
    import headshots
    said = []

    class Library(types.ModuleType):
        def __getattr__(self, name):
            said.append((name, os.environ.get('ORT_DISABLE_TELEMETRY')))
            return lambda *a, **k: types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, 'onnxruntime', Library('onnxruntime'))
    monkeypatch.setenv('ORT_DISABLE_TELEMETRY', '')
    shots = headshots.Headshots(str(tmp_path))
    monkeypatch.setattr(shots, '_model', lambda name: name)
    shots._load()
    assert ('disable_telemetry_events', '1') in said and all(on == '1' for _, on in said)


def test_safari_draws_the_scorebug_shadow_in_its_place():
    """Safari ignores the drawing's scale for anything with a position inside a foreignObject, which left a box behind the scorebug."""
    with open(os.path.join(ROOT, 'scorebug.html'), encoding='utf-8') as f:
        page = f.read()
    inside = re.search(r'<foreignObject.*?</foreignObject>', page, re.S).group()
    rules = ''.join(re.findall(r'\.lifts? \{[^}]*\}', page))
    assert inside.count('class="lift"') == 4 and 'grid-area' in rules and not re.search(r'position:|transform:|opacity:|left:|top:', inside + rules)


def test_head_coaches_that_come_with_the_scoreboard(slabs, monkeypatch):
    monkeypatch.setattr(sb.people, 'manager', lambda team, season: '')
    monkeypatch.setattr(sb, 'team_record', lambda name: '')
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2027 Summer')
    assert set(sb.people.COACHES) == set(sb.CBL_TEAM_NAMES)
    says = {name: sb.coach_words(name)[:2] for name, _ in sb.CBL_TEAM_NAMES.values()}
    assert says['Welland Jackfish'] == ('Brian Essery', '8th SEASON AS JACKFISH HEAD COACH')          # 2020 wasn't played
    assert says['London Majors'] == ('Roop Chanderdat', 'TEAM CO-OWNER, 21st SEASON AS MAJORS HEAD COACH')
    assert says['Chatham-Kent Barnstormers'][1] == 'TEAM CO-OWNER, 2nd SEASON AS BARNSTORMERS HEAD COACH'
    assert says['Brantford Red Sox'][1] == 'TEAM OWNER, 3rd SEASON AS RED SOX HEAD COACH'
    assert says['Barrie Baycats'] == ('Josh Matlow', '7th SEASON AS BAYCATS HEAD COACH')
    assert says['Kitchener Panthers'][1] == 'PANTHERS HEAD COACH SINCE AUGUST 2026' and says['Hamilton Cardinals'][1] == 'CARDINALS HEAD COACH SINCE JULY 2025'
    assert says['Toronto Maple Leafs'][1].startswith('1st SEASON') and says['Guelph Royals'][1].startswith('1st SEASON')
    # What is typed wins, and a new name brings nothing over from the old one
    setup_game(slabs, home={'name': 'London Majors'}, away={'name': 'Kitchener Panthers'})
    save = lambda **c: slabs.post('/api/graphics/coach', json=c).get_json()['coaches']
    assert save(side='home', name='', since='', record='500-300')['home']['found'] == 'Roop Chanderdat'
    assert sb.coach_words('London Majors') == ('Roop Chanderdat', 'TEAM CO-OWNER, 21st SEASON AS MAJORS HEAD COACH', 'ALL-TIME: 500-300 (.625)')
    save(side='home', name='Pat Skipper', since='2027')
    assert sb.coach_words('London Majors')[:2] == ('Pat Skipper', '1st SEASON AS MAJORS HEAD COACH')
    save(side='away', name='', since='2026')
    assert sb.coach_words('Kitchener Panthers')[1] == '2nd SEASON AS PANTHERS HEAD COACH'
    # Someone who took over partway isn't given the whole season's record
    monkeypatch.setattr(sb, 'team_record', lambda name: '16-32')
    save(side='away', name='', since='')
    assert sb.coach_words('Kitchener Panthers')[2] == 'ALL-TIME: 22-40 (.355)'
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2026 Summer')
    assert sb.coach_words('Kitchener Panthers') == ('Shanif Hirani', 'PANTHERS HEAD COACH SINCE AUGUST 2026', '')


def test_all_time_coaching_records(slabs, monkeypatch):
    seasons = {'2026 Summer': {'BARRIEBAYCATS': (27, 21), 'WELLANDJACKFISH': (31, 17), 'CHATHAMKENTBARNSTORMERS': (14, 33), 'LONDONMAJORS': (31, 17), 'HAMILTONCARDINALS': (31, 17)},
               '2027 Summer': {'BARRIEBAYCATS': (20, 28)}}
    monkeypatch.setattr(sb.league, 'team', lambda season, tid, finished=False: dict(zip(('wins', 'losses'), seasons.get(season, {}).get(tid, ()))))
    monkeypatch.setattr(sb, 'team_record', lambda name: '2-1')
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2027 Summer')
    says = lambda name: sb.coach_words(name)[2]
    assert says('Barrie Baycats') == 'ALL-TIME: 141-107 (.569)' and says('Welland Jackfish') == 'ALL-TIME: 192-93 (.674)'
    assert says('Chatham-Kent Barnstormers') == 'ALL-TIME: 16-34 (.320)' and says('Kitchener Panthers') == 'ALL-TIME: 8-9 (.471)'
    assert says('London Majors') == 'ALL-TIME: 458-301 (.603)' and says('Hamilton Cardinals') == 'ALL-TIME: 44-25 (.638)'
    # A first season is this season alone
    assert {says(n) for n in ('Toronto Maple Leafs', 'Guelph Royals')} == {'THIS SEASON: 2-1 (.667)'}
    # One that is typed is carried into the next season, on the form too
    setup_game(slabs, home={'name': 'London Majors'}, away={'name': 'Barrie Baycats'})
    form = slabs.post('/api/graphics/coach', json={'side': 'home', 'name': '', 'since': '', 'record': '450-300'}).get_json()['coaches']
    assert form['home']['record'] == '450-300' and (form['away']['record'], form['away']['found_record']) == ('', '139-106')
    seasons['2027 Summer']['LONDONMAJORS'] = (30, 18)
    monkeypatch.setattr(sb, 'SUPABASE_SEASON', '2028 Summer')
    assert says('London Majors') == 'ALL-TIME: 482-319 (.602)' and sb.coaches_now()['home']['record'] == '480-318'
    # The operator can have this season alone, and saved graphics from before there was a choice are all-time
    look = lambda **slab: preview(slabs, 'coach', side='home', **slab)['graphic']['line2']
    assert look(source='season') == 'THIS SEASON: 2-1 (.667)' and look() == look(source='career') == 'ALL-TIME: 482-319 (.602)'
    # The CBL not answering never makes a part look like the whole
    seasons.clear()
    assert says('Barrie Baycats') == 'THIS SEASON: 2-1 (.667)'


def test_a_lower_third_knows_when_a_ticker_is_on_the_other_screen(slabs):
    strip = lambda screen: slabs.get(f'/api/onair?screen={screen}').get_json().get('strip')
    assert not strip(1) and not strip(2)
    assert slabs.get('/api/slab/show?preset=ticker').get_json()['success']         # its own screen is 2
    assert strip(1) and not strip(2)
    slabs.get('/api/slab/hide?screen=2')
    assert not strip(1)


def extras(c, inning=10, top=True, **setup):
    """The game at the start of a half inning, got to the way a scorer does. The eighth hitter was the last one up for that side."""
    if setup:
        setup_game(c, **setup)
    for side in ('away', 'home'):
        sb.game_state[side]['current_batter_index'] = 8
    sb.game_state.update(inning=inning if not top else inning - 1, top_inning=not top, game_final=False)
    assert c.post('/api/change-inning').get_json()['success']
    return sb.game_state


def test_extra_innings_start_with_a_runner_on_second(slabs):
    press = lambda path, **data: slabs.post(f'/api/{path}', json=data).get_json()
    g = extras(slabs)
    assert (g['inning'], g['top_inning'], g['bases']) == (10, True, {'first': None, 'second': 'Player8', 'third': None})
    # Nobody has batted yet, so what the announcer has to read is still up, and he never counts as a trip to the plate
    assert sb.trips_scored() == 27 and sb.reads_now() is not None
    # He belongs to whoever starts the inning, and the CBL doesn't count his run as earned
    press('ball')
    press('add-player-entry', role='pitcher', team='home', name='Rel Iever', number='40')
    press('hit', type='single')
    if g['bases']['third']:
        press('move-runner', **{'from': 'third', 'to': 'scores'})
    first, second = g['home']['pitchers']
    assert (first['runs_allowed'], first['unearned'], second['runs_allowed'], g['away']['score']['R']) == (1, 1, 0, 1)
    assert next(p for p in g['away']['lineup'] if p['name'] == 'Away Player8')['runs'] == 1
    # The next side gets its own, and one who is stranded is left on base
    press('change-inning')
    assert (g['inning'], g['top_inning'], g['bases']['second'], g['away']['lob']) == (10, False, 'Hitter9', 1)
    press('undo')
    assert g['top_inning'] and g['bases']['first'] == 'Player9' and g['away']['placed'] == 1


def test_when_extra_innings_start_empty(slabs, monkeypatch):
    on = lambda **how: extras(slabs, **how)['bases']['second']
    assert on(inning=9) is None and on(inning=10) == 'Player8' and on(inning=12, top=False) == 'Hitter8'
    # A seven inning game gets there in the 8th
    assert on(inning=7, innings=7) is None and on(inning=8, innings=7) == 'Player8'
    # Never in the playoffs, which the scoreboard knows from the schedule or from being told
    sb.setup_state().update(innings=9, playoff='yes')
    assert on() is None
    sb.setup_state()['playoff'] = 'auto'
    day = sb.game_state['game_date'] = f'{sb.season_year(sb.SUPABASE_SEASON)}-08-20'
    monkeypatch.setattr(sb.playoffs, 'games', lambda year: [{'day': day, 'away': 'London Majors', 'home': sb.game_state['home']['name'], 'away_score': None, 'home_score': None}])
    assert sb.playoff_games(int(day[:4]))[1] and on() is None
    sb.setup_state()['playoff'] = 'no'
    assert on() == 'Player8'
    # A league that plays it another way can turn it off
    monkeypatch.setattr(sb, 'load_config', lambda was=sb.load_config: {**was(), 'extra_innings': 'empty'})
    assert on() is None
    assert slabs.post('/api/config/save', json={'extra_innings': 'sometimes'}).get_json()['success'] is False


def test_how_a_new_player_got_here(slabs, monkeypatch):
    import rosters
    year = int(sb.season_year(sb.SUPABASE_SEASON))
    move = lambda kind, words, day, **deal: {'type': kind, 'description': words, 'date': day, 'tradeMetadata': deal or None}
    deal = lambda name, **more: {'acquired_players': [{'name': name}], 'sent_players': [], **more}
    team = rosters.after([('Old Hand', 'active'), ('Hurt Hand', 'injured')], [
        move('trade', 'Trade', '2026-12-02', **deal('Pat Trade', other_team='Kitchener Panthers')), move('signing', 'Sign Pat Trade', '2026-12-02'),
        move('trade', 'Trade', '2026-12-03', **deal('Kit Unknown')), move('signing', 'Sign Away Player1', '2026-11-14'), move('signing', 'Sign Back Again', '2026-11-05'),
        move('signing', 'Sign Other Team', '2026-11-06'), move('signing', 'Sign Long Away', '2026-11-07'), move('signing', 'Sign Same Name', '2026-11-08'),
        move('signing', 'Sign No Date', ''), move('return-from-injured-list', 'Move from Injured List. Hurt Hand', '2026-11-09')])
    assert team['pat trade']['came'] == {'day': '2026-12-02', 'trade': True, 'team': 'Kitchener Panthers'} and not any('came' in team[n] for n in ('old hand', 'hurt hand', 'no date'))
    monkeypatch.setattr(rosters, '_kept', {sb.SUPABASE_SEASON: (0, {'LONDONMAJORS': team})})
    says = lambda name: sb.joined(name, 'London Majors')
    assert says('Pat Trade') == 'December 2, in a trade from the Kitchener Panthers' and says('Kit Unknown') == 'December 3, in a trade'
    assert {says(n) for n in ('Old Hand', 'Hurt Hand', 'No Date', 'Nobody Known')} == {''}
    # Until every season has been read nobody is called new
    assert says('Away Player1') == ''
    played = lambda *years: {'years': {y: {'teams': list(teams)} for y, *teams in years}}
    found = {'back again': played((year - 1, 'London Majors')), 'other team': played((year - 2, 'London Majors'), (year - 1, 'Guelph Royals', 'Barrie Baycats'), (year, 'London Majors')),
             'long away': played((year - 3, 'London Majors')), 'same name': {'years': {year: {'teams': ['London Majors']}}, 'before': {2011: {'teams': ['London Majors']}}}}
    monkeypatch.setattr(sb, 'career_ready', lambda kind, wait=0: True)
    monkeypatch.setattr(sb, '_career_seasons', {'batting': {}, 'pitching': found})
    monkeypatch.setattr(sb, '_career_found', {'batting': {}, 'pitching': found})
    assert says('Away Player1') == 'November 14, new to the CBL' and says('Back Again') == ''
    assert says('Other Team') == 'November 6, after last season with the Barrie Baycats and Guelph Royals'
    assert says('Long Away') == f'November 7, last in the CBL in {year - 3}' and says('Same Name') == 'November 8'
    # It is the first thing in the commentators' pop-up
    monkeypatch.setattr(sb, 'find_career', lambda *a, **k: None)
    facts = slabs.get('/api/player', query_string={'side': 'away', 'name': 'Away Player1', 'role': 'bat'}).get_json()['facts']
    assert facts[0] == ['Joined', 'November 14, new to the CBL']


def test_taking_the_extra_innings_runner_off(slabs):
    g = extras(slabs)
    for press, data in (('toggle-base', {'base': 'second'}), ('remove-runner', {'base': 'second'}), ('clear-bases', {})):
        assert (g['bases']['second'], g['away']['placed'], g['placed'], sb.trips_scored()) == ('Player8', 1, 'Player8', 27)
        slabs.post(f'/api/{press}', json=data)
        assert (g['bases']['second'], g['away']['placed'], g['placed'], sb.trips_scored()) == (None, 0, '', 27)
        slabs.post('/api/undo')
    # Whoever replaces him is the one the inning started with. Anyone put on later is a runner like any other
    slabs.post('/api/toggle-base', json={'base': 'second'})
    slabs.post('/api/toggle-base', json={'base': 'second', 'name': 'Player7'})
    assert (g['bases']['second'], g['away']['placed'], g['placed'], sb.trips_scored(), 'Player7' in g['put_on_by']) == ('Player7', 1, 'Player7', 27, False)
    slabs.post('/api/clear-bases')
    slabs.post('/api/manual-out')
    slabs.post('/api/toggle-base', json={'base': 'second', 'name': 'Player6'})
    assert (g['away']['placed'], g['placed'], sb.trips_scored(), g['put_on_by']['Player6']) == (0, '', 29, g['home']['pitchers'][0]['name'])
    for _ in range(5):
        slabs.post('/api/undo')
    assert (g['bases']['second'], g['away']['placed'], g['outs']) == ('Player8', 1, 0)
    # Setting the inning by hand puts one on too, and never counts two
    slabs.post('/api/manual-inning', json={'inning': 10, 'top': True})
    assert (g['bases']['second'], g['away']['placed']) == ('Player8', 1)
    slabs.post('/api/manual-inning', json={'inning': 9, 'top': True})
    assert (g['bases']['second'], g['away']['placed']) == (None, 0)
    # A pinch runner for him is still the one the inning started with, and batting for himself later makes him a runner like any other
    g = extras(slabs)
    with sb.keep_runners(g['away']):
        g['away']['lineup'][7] = {**sb.init_player(), 'name': 'Quick Legs'}
    assert g['bases']['second'] == g['placed'] == 'Legs'
    slabs.post('/api/ball')
    assert g['put_on_by']['Legs'] == 'Bo Bullpen'
    sb.put_on('Legs')
    with sb.app.app_context():
        sb.charge_runs(['Legs'])
    assert g['placed'] == '' and not g['home']['pitchers'][0].get('unearned')
    # A new game starts without any of it
    slabs.post('/api/reset')
    assert sb.game_state['placed'] == '' and sb.game_state['away']['placed'] == 0


# ── Changes the CBL has that aren't in here yet ──────────────────────────────
class CblGame:
    """The CBL's file for the game setup_game starts. Nothing in it is in the game here until the scorer brings it in."""
    BENCH = {'away': {'Ann Bench': '21', 'Zoe Spare': '22', 'Ace Relief': ''}, 'home': {'Hal Bench': '41', 'New Arm': '44', 'Next Arm': '45'}}

    def __init__(self, client):
        setup_game(client)
        play(client, 'ball')
        self.order = {'away': [f'Away Player{i}' for i in range(1, 10)], 'home': [f'Home Hitter{i}' for i in range(1, 10)]}
        self.arms = {'away': ['Al Arm'], 'home': ['Bo Bullpen']}
        self.been = {side: self.order[side] + self.arms[side] for side in self.order}
        self.batting, self.pitching, self.more = {}, {}, {}
        sb.live_status.update(enabled=True, game_id='g', first_sync=True, last_ok=time.time(), now={}, skipped=set())
        self.send()

    def file(self):
        live = {'playerRegistry': {n: {'name': n, 'team': side} for side in self.been for n in self.been[side]}, 'playerBattingStats': self.batting,
                'playerPitchingStats': self.pitching, 'pitcherTeams': {n: side for side in self.arms for n in self.arms[side]}}
        for side in self.order:
            live |= {f'{side}Lineup': self.order[side], f'{side}PitcherId': self.arms[side][-1], f'{side}Positions': dict.fromkeys(self.order[side], 'ss')}
        teams = {f'{side}Team': {'roster': [{'id': n, 'name': n, 'jerseyNumber': v} for n, v in self.BENCH[side].items()]
                                 + [{'id': n, 'name': n, 'jerseyNumber': ''} for n in self.been[side] if n not in self.BENCH[side]]} for side in self.order}
        return {'snapshot': {**teams, 'liveGame': {**live, **self.more}}}

    def send(self):
        sb.live_apply(cbl_feed.parse_box(self.file()))

    def change(self, side, spot, name):
        self.been[side] = [*self.been[side], name]
        if spot == 'P':
            self.arms[side] = [*self.arms[side], name]
        else:
            self.order[side] = [name if i == spot else n for i, n in enumerate(self.order[side])]
        self.send()


def waiting(c):
    return [(w['side'], w['spot'], w['text']) for w in c.get('/api/state').get_json()['live']['changes']]


def test_a_new_pitcher_the_cbl_has_is_one_tap(client):
    cbl, arms = CblGame(client), lambda: [(p['name'], p['number']) for p in sb.game_state['home']['pitchers']]
    bring = lambda name, **more: play(client, 'live/bring-in', side='home', spot='P', name=name, **more)
    assert waiting(client) == [] and bring('New Arm')['error'] == 'That change is not waiting any more'
    cbl.change('home', 'P', 'New Arm')
    asked = [('home', 'P', 'CBL: #44 New Arm is pitching for Bullpen')]
    assert waiting(client) == asked and arms() == [('Bo Bullpen', '31')]
    assert bring('New Arm') == {'success': True, 'note': 'Now pitching for Barnstormers: #44 New Arm'}
    assert waiting(client) == [] and arms() == [('Bo Bullpen', '31'), ('New Arm', '44')] and sb.game_state['home']['current_pitcher_index'] == 1
    assert bring('New Arm')['success'] is False and len(arms()) == 2                          # a second tap, or another device
    play(client, 'undo')
    assert waiting(client) == asked and len(arms()) == 1
    assert bring('New Arm', skip=True)['success'] and waiting(client) == [] and len(arms()) == 1
    cbl.send()
    assert waiting(client) == []
    cbl.change('home', 'P', 'Next Arm')                                                       # and the one after is asked about
    assert waiting(client) == [('home', 'P', 'CBL: #45 Next Arm is pitching for Bullpen')]
    # The CBL had the wrong one, and puts it right after he was brought in
    assert bring('Next Arm')['success']
    play(client, 'ball')
    cbl.arms['home'], cbl.been['home'] = ['Bo Bullpen'], cbl.been['home'][:-2]
    cbl.send()
    assert waiting(client) == []
    cbl.change('home', 'P', 'New Arm')
    sb.live_status['skipped'].clear()
    assert waiting(client) == [('home', 'P', 'CBL: #44 New Arm is pitching, not Arm')]
    assert bring('New Arm')['success'] and arms() == [('Bo Bullpen', '31'), ('New Arm', '44')] and sb.active_pitcher()['pitch_count'] == 2
    cbl.change('home', 'P', 'Next Arm')
    sb.game_state['game_final'] = True
    assert waiting(client) == []
    sb.game_state['game_final'] = False
    play(client, 'live/disconnect')
    assert waiting(client) == []


def test_a_hitter_the_cbl_has_goes_in_his_own_spot(client):
    cbl = CblGame(client)
    team = sb.game_state['away']
    on_base(second='Player5')
    team['lineup'][4].update(plate_appearances=1, at_bats=1, hits=1)
    sb.game_state['strikes'] = 2
    cbl.change('away', 4, 'Ann Bench')
    cbl.change('away', 0, 'Zoe Spare')
    cbl.change('home', 'P', 'New Arm')
    assert waiting(client)[0][:2] == ('home', 'P')                                            # a pitcher always comes first
    play(client, 'live/bring-in', side='home', spot='P', name='New Arm')
    assert waiting(client) == [('away', 0, 'CBL: #22 Zoe Spare is in for Player1, batting 1st'), ('away', 4, 'CBL: #21 Ann Bench is in for Player5, batting 5th')]
    for spot, name in ((4, 'Ann Bench'), (0, 'Zoe Spare')):
        assert play(client, 'live/bring-in', side='away', spot=spot, name=name)['success']
    assert [(team['lineup'][i]['name'], team['lineup'][i]['number'], team['lineup'][i]['position']) for i in (0, 4)] == [('Zoe Spare', '22', 'SS'), ('Ann Bench', '21', 'SS')]
    assert [(s['name'], s['batting_order_slot']) for s in team['substituted_players']] == [('Away Player5', 5), ('Away Player1', 1)]
    assert sb.game_state['bases']['second'] == 'Bench' and waiting(client) == []           # running for him
    # He has been up since the first pitch, so the strikeout is his
    play(client, 'strikeout')
    assert (team['lineup'][0]['game_stats']['K'], team['substituted_players'][1]['plate_appearances']) == (1, 0)


def test_the_scorer_can_be_ahead_of_the_cbl(client):
    cbl = CblGame(client)
    play(client, 'add-player-entry', team='home', role='pitcher', name='arm')                 # a last name is enough
    play(client, 'add-player-entry', team='away', role='batter', name='Ann Bench', number='21')
    play(client, 'next-batter')
    play(client, 'add-player-entry', team='away', role='batter', name='Somebody Else')
    cbl.send()
    assert waiting(client) == []                                                              # the CBL still has the ones who left
    cbl.change('home', 'P', 'New Arm')
    cbl.change('away', 0, 'Ann Bench')
    cbl.change('away', 1, 'Zoe Spare')
    assert waiting(client) == []                                                              # it can't tell who Somebody Else is, so it says nothing
    # Two who swapped places in the order, and someone who came back, are left to the scorer
    cbl.order['home'][:2] = reversed(cbl.order['home'][:2])
    cbl.change('home', 'P', 'Bo Bullpen')
    assert waiting(client) == []


def test_bringing_a_change_in_late_puts_the_numbers_right(client):
    cbl = CblGame(client)
    sb.live_status['team_hits'] = True
    home, away = sb.game_state['home'], sb.game_state['away']
    play(client, 'hit', type='single')                          # really Ann Bench, off New Arm
    sb.game_state['batter_done'] = False
    away['current_batter_index'] = 1
    play(client, 'ball')
    play(client, 'strike')
    cbl.batting['Ann Bench'] = {'plateAppearances': 1, 'atBats': 1, 'hits': 1}
    cbl.pitching |= {'Bo Bullpen': {'pitchCount': 1}, 'New Arm': {'pitchCount': 3, 'battersFaced': 2, 'hits': 1}}
    cbl.change('away', 0, 'Ann Bench')
    cbl.change('home', 'P', 'New Arm')
    old, was = home['pitchers'][0], away['lineup'][0]
    assert (was['hits'], old['hits_allowed'], old['pitch_count'], away['score']['H']) == (1, 1, 4, 1)
    play(client, 'live/bring-in', side='home', spot='P', name='New Arm')
    play(client, 'live/bring-in', side='away', spot=0, name='Ann Bench')
    assert (old['pitch_count'], home['pitchers'][1]['pitch_count'], home['pitchers'][1]['balls']) == (2, 2, 1)        # this batter's pitches so far
    cbl.send()
    gone = away['substituted_players'][0]
    assert (gone['name'], gone['plate_appearances'], gone['hits'], away['lineup'][0]['hits'], away['score']['H']) == ('Away Player1', 0, 0, 1, 1)
    assert (old['hits_allowed'], home['pitchers'][1]['hits_allowed']) == (0, 1) and sb.live_status['kept'] == []
    # Numbers typed by hand still stand, and so do everyone's who is still in
    gone.update(plate_appearances=2, at_bats=2, stats_locked=True)
    away['lineup'][1].update(plate_appearances=1, at_bats=1)
    cbl.batting['Away Player2'] = {'plateAppearances': 0, 'runs': 1}
    cbl.send()
    assert (gone['at_bats'], away['lineup'][1]['at_bats']) == (2, 1) and sb.live_status['kept'] == ['Away Player1', 'Away Player2']


def test_someone_the_cbl_never_had_in_the_game(client):
    """A late scratch: the name is put right, rather than one coming in for the other."""
    cbl = CblGame(client)
    for side, spot, name, was in (('away', 2, 'Ann Bench', 'Away Player3'), ('home', 'P', 'New Arm', 'Bo Bullpen')):
        cbl.BENCH = {**cbl.BENCH, side: {**cbl.BENCH[side], was: ''}}                         # still on the roster
        cbl.been[side] = [n for n in cbl.been[side] if n != was]
        if spot == 'P':
            cbl.arms[side] = []
        cbl.change(side, spot, name)
    assert waiting(client) == [('home', 'P', 'CBL: #44 New Arm is pitching, not Bullpen'), ('away', 2, 'CBL: #21 Ann Bench is batting 3rd, not Player3')]
    for side, spot, name in (('away', 2, 'Ann Bench'), ('home', 'P', 'New Arm')):
        assert play(client, 'live/bring-in', side=side, spot=spot, name=name)['success']
    assert [(p['name'], p['number'], p['pitch_count']) for p in sb.game_state['home']['pitchers']] == [('New Arm', '44', 1)]
    assert sb.game_state['away']['lineup'][2]['name'] == 'Ann Bench' and sb.game_state['away']['substituted_players'] == [] and waiting(client) == []
    assert sb.starting_lineup('away')[2] == {'name': 'Ann Bench', 'number': '21', 'position': 'SS'} and sb.starting_pitcher('home')['name'] == 'New Arm'


@pytest.mark.parametrize('odd', [
    {'homePitcherId': None}, {'homePitcherId': ['x']}, {'homePitcherId': 'nobody'}, {'awayLineup': None}, {'awayLineup': ['Ann Bench'] * 8},
    {'awayLineup': [{'id': 'Ann Bench'}] * 9}, {'awayLineup': [None] * 9, 'awayPositions': 'x'}, {'awayPositions': {'Away Player1': 3}}, {'pitcherTeams': None}])
def test_an_odd_cbl_file_asks_nothing(client, odd):
    cbl = CblGame(client)
    cbl.more = odd
    cbl.send()
    assert waiting(client) == [] and sb.live_status['kept'] == []


def test_a_practice_game_has_changes_to_bring_in(slabs, monkeypatch):
    names = lambda *all_: [{'fullName': n, 'season_ab': 50 - i, 'position': 'CF'} for i, n in enumerate(all_)]
    hitters, arms = [f'Hitter {c}' for c in 'ABCDEFGHIJ'], ['Starter', 'Reliever']
    monkeypatch.setattr(sb, '_team_roster', lambda name: dict.fromkeys(hitters + arms, 'CF'))
    monkeypatch.setattr(sb, 'team_entries', lambda name, kind: names(*hitters) if kind == 'batting' else [{'fullName': n, 'season_gs': 1 - i, 'position': 'P'} for i, n in enumerate(arms)])
    monkeypatch.setattr(sb.random, 'choice', lambda some: some[0])
    monkeypatch.setattr(sb, 'start_live', lambda game, label='': sb.live_status.update(enabled=True, game_id=str(game), last_ok=time.time(), first_sync=True, now={}, skipped=set()))
    assert play(slabs, 'practice/start', home={'name': 'Chatham-Kent Barnstormers'}, away={'name': 'London Majors'}, inning=1)['success']
    try:
        play(slabs, 'ball')
        sb.live_sync()
        assert waiting(slabs) == []
        play(slabs, 'change-inning')
        sb.live_sync()
        assert waiting(slabs) == []                                                           # a starter pitches first
        play(slabs, 'ball')
        play(slabs, 'change-inning')
        sb.live_sync()
        assert waiting(slabs) == [('home', 'P', 'CBL: Reliever is pitching for Starter')]
        assert play(slabs, 'live/bring-in', side='home', spot='P', name='Reliever')['success']
        play(slabs, 'manual-out')
        sb.live_sync()
        assert waiting(slabs) == [('away', 1, 'CBL: Hitter J is in for B, batting 2nd')]       # whoever is up
        assert play(slabs, 'live/bring-in', side='away', spot=1, name='Hitter J')['success']
        sb.live_sync()
        assert waiting(slabs) == [] and sb.live_status['unmatched'] == []
    finally:
        play(slabs, 'practice/end')
