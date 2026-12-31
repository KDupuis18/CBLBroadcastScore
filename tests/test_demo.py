"""The web demo: who gets in, and what a visitor can do."""
import os
import sys
import types
from datetime import date

import pytest
from flask import Flask

from test_scoreboard import ROOT, sb

sys.path.insert(0, os.path.join(ROOT, 'demo'))
import gateway
import visitor


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(gateway, 'PASSWORD', 'play-ball')
    for kept in (gateway._signed_in, gateway._visitors, gateway._wrong):
        kept.clear()
    made = []

    class Stand:
        def __init__(self, *choices):
            self.choices, self.closed, self.port, self.pressed = choices, False, 1, 0
            made.append(self)

        def over(self, now):
            return False

        def close(self):
            self.closed = True
    monkeypatch.setattr(gateway, 'Visitor', Stand)
    yield types.SimpleNamespace(made=made, new=gateway.app.test_client)
    for kept in (gateway._signed_in, gateway._visitors, gateway._wrong):
        kept.clear()


GAME = {'home': 'Guelph Royals', 'away': 'London Majors', 'look': '', 'inning': '5'}


def test_nobody_gets_in_without_the_password(web):
    c = web.new()
    assert c.get('/', headers={'Accept': 'text/html'}).headers['Location'] == '/demo/sign-in'
    assert c.get('/api/state').status_code == 401 and c.post('/demo/start', data=GAME).headers['Location'] == '/demo/sign-in' and not web.made
    assert c.post('/demo/sign-in', data={'password': 'nope'}).status_code == 401
    c.set_cookie(gateway.COOKIE, 'made-up')
    assert c.get('/api/state').status_code == 401
    for _ in range(gateway.TRIES):
        c.post('/demo/sign-in', data={'password': 'nope'}, headers={'X-Forwarded-For': 'made-up, 9.9.9.9'})
    right = {'data': {'password': 'play-ball'}}
    assert c.post('/demo/sign-in', **right, headers={'X-Forwarded-For': 'other, 9.9.9.9'}).status_code == 429
    reply = c.post('/demo/sign-in', **right, headers={'X-Forwarded-Proto': 'https'})
    assert reply.status_code == 302 and all(w in reply.headers['Set-Cookie'] for w in ('HttpOnly', 'Secure', 'SameSite=Lax'))
    monkey = gateway.PASSWORD
    gateway.PASSWORD = ''
    with pytest.raises(SystemExit):
        gateway.main()
    gateway.PASSWORD = monkey


def test_each_visitor_has_a_game_and_there_is_a_limit(web, monkeypatch):
    monkeypatch.setattr(gateway, 'MOST', 2)
    people = [web.new() for _ in range(3)]
    for c in people:
        c.post('/demo/sign-in', data={'password': 'play-ball'})
    assert b'two different' in people[0].post('/demo/start', data={**GAME, 'away': GAME['home']}).data
    assert b'from the lists' in people[0].post('/demo/start', data={**GAME, 'look': '../x'}).data and not web.made
    assert [c.post('/demo/start', data=GAME).status_code for c in people] == [302, 302, 200]
    assert len(web.made) == 2 and web.made[0].choices == ('Guelph Royals', 'London Majors', 'league', '5')
    people[0].post('/demo/finish')
    assert web.made[0].closed and not web.made[1].closed and people[2].post('/demo/start', data=GAME).status_code == 302
    assert people[1].get('/demo-state').status_code == 401                # the demo's own business


def test_what_a_visitor_can_change():
    app = Flask('visitor')
    visitor.limit(types.SimpleNamespace(app=app))
    app.add_url_rule('/<path:p>', 'all', lambda p: {'success': True}, methods=['GET', 'POST', 'DELETE'])
    c = app.test_client()
    post = lambda path, sent=None: c.post('/api/' + path, json=sent or {}).get_json()['success']
    assert all(post(p) for p in ('ball', 'undo', 'game-setup', 'slab/show', 'scorebug/settings', 'graphics/preview', 'graphics/presets', 'rundown/edit', 'practice/start', 'break-out'))
    assert not any(post(p) for p in ('restore', 'problem', 'update/install', 'reports/send', 'vmix-config', 'vmix-config/test', 'graphics/image', 'sponsors', 'setup/logo', 'live/connect',
                                     'lineup-photo', 'ads/settings', 'teams', 'career-history', 'ball/../restore', 'something-new'))
    assert post('config/save', {'look': 'league', 'team_name': 'Guelph Royals'})
    assert not any(post('config/save', s) for s in ({'cbl_stats_url': 'http://10.0.0.1'}, {'look': 'league', 'vmix_host': '10.0.0.1'}, {'supabase_key': 'x'}, {}))
    assert not c.post('/api/slab/show', data={'file': (__import__('io').BytesIO(b'x'), 'x.png')}).get_json()['success']
    assert c.get('/api/state').status_code == 200 and all(c.get('/' + p).status_code == 403 for p in ('api/backup', 'api/problem/idea-1.txt', 'reports/x.pdf', 'api/dashboard-panel'))
    # Everything it names is really there
    there = {r.rule for r in sb.app.url_map.iter_rules()}
    assert all(f'/api/{p}' in there for p in visitor.PLAYS.split('|') if '\\' not in p)


def test_where_a_demo_can_go():
    assert all(visitor.may_reach(u) for u in (sb.CBL_ASSETS_API, sb.CBL_PITCHING_API, sb.SUPABASE_BATTING_API, 'https://api.weather.gc.ca/x'))
    assert not any(visitor.may_reach(u) for u in ('http://cbl.ca/', 'https://169.254.169.254/', 'https://cbl.ca.example.com/', 'https://notcbl.ca/', 'https://cbl.ca@10.0.0.1/', 'http://localhost:8080/'))


def test_the_demo_matches_the_scoreboard():
    assert {name: key for key, (name, _) in sb.CBL_TEAM_NAMES.items()} == gateway.TEAMS
    assert gateway.usual_look('London Majors') == 'majors' and gateway.usual_look('Hamilton Cardinals') == 'cable14' and gateway.usual_look('Guelph Royals') == 'league'
    assert visitor.season_with_numbers('2027 Summer', date(2026, 12, 30)) == '2026 Summer' == visitor.season_with_numbers('2027 Summer', date(2027, 5, 20))
    assert visitor.season_with_numbers('2027 Summer', date(2027, 6, 1)) == '2027 Summer'
    with open(os.path.join(ROOT, 'demo', 'Dockerfile.dockerignore'), encoding='utf-8') as f:
        left_out = f.read().split()
    assert set(gateway.KEPT_OUT) <= set(left_out) and {'config.json', 'headshots', 'backups'} <= set(left_out)
