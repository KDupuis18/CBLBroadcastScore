"""The scoreboard as a web demo. Visitors type the password, choose two teams, and each gets a scoreboard of their own
with a practice game under way. It is thrown away when they finish or leave.

DEMO_PASSWORD (needed), PORT (8080), DEMO_VISITORS (how many at once, 6), DEMO_IDLE (minutes without a press, 45).
Not for a real game: nothing is kept, and vMix, uploads, email and updates are turned off. See README.md in this folder."""
import collections
import hmac
import html
import http.client
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from flask import Flask, Response, jsonify, redirect, request, send_file

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAM = os.path.dirname(HERE)
TEAMS = {'Barrie Baycats': 'BARRIEBAYCATS', 'Brantford Red Sox': 'BRANTFORDREDSOX', 'Chatham-Kent Barnstormers': 'CHATHAMKENTBARNSTORMERS', 'Guelph Royals': 'GUELPHROYALS',
         'Hamilton Cardinals': 'HAMILTONCARDINALS', 'Kitchener Panthers': 'KITCHENERPANTHERS', 'London Majors': 'LONDONMAJORS',
         'Toronto Maple Leafs': 'TORONTOMAPLELEAFS', 'Welland Jackfish': 'WELLANDJACKFISH'}
INNINGS = {'1': 'First pitch', '5': 'Top of the 5th', '9': 'Top of the 9th'}
PASSWORD = os.environ.get('DEMO_PASSWORD', '')
MOST = int(os.environ.get('DEMO_VISITORS') or 6)
IDLE = 60 * int(os.environ.get('DEMO_IDLE') or 45)
LONGEST = 4 * 3600          # even with a page left open
SIGNED_IN = 12 * 3600
TRIES = 8                   # wrong passwords from one address in ten minutes
COOKIE = 'cbl_demo'
# What each scoreboard needs. Its settings, games and pictures are made in the visitor's own folder
SHARED = ('looks', 'league_sponsors', 'wipes', 'fonts', 'wordmarks', 'logos', 'jerseys', 'weather_icons', 'backgrounds', 'icons')
PARTS = ('.py', '.html', '.js', '.json', '.svg', '.pdf', '.csv', '.md', '.txt', '.webp')
KEPT_OUT = ('config.json', 'career_history.json', 'graphics.json', 'rundown.json', 'playoffs.json', 'ads.json', 'ad_report.json', 'pronunciations.json', 'roster_edits.json',
            'other_leagues.json', 'situations.json', 'report_delivery.json', 'shortcuts.txt')
PASS_ON = ('Accept', 'Content-Type', 'Range', 'If-Range', 'If-None-Match', 'If-Modified-Since', 'User-Agent', 'Sec-Fetch-Site')
ENVIRONMENT = ('PATH', 'LANG', 'LC_ALL', 'TZ', 'HTTPS_PROXY', 'https_proxy', 'NO_PROXY', 'no_proxy', 'REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE')

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
_lock = threading.RLock()
_signed_in, _visitors, _wrong = {}, {}, collections.defaultdict(list)


class Full(Exception):
    pass


def looks():
    found = {}
    for name in sorted(os.listdir(os.path.join(PROGRAM, 'looks'))):
        try:
            with open(os.path.join(PROGRAM, 'looks', name, 'look.json'), encoding='utf-8') as f:
                found[name] = json.load(f)
        except OSError:
            continue
    return found


def usual_look(team):
    return next((k for k, v in looks().items() if v.get('team') == TEAMS[team]), next((k for k, v in looks().items() if v.get('league')), 'barnstormers'))


class Visitor:
    def __init__(self, home, away, look, inning):
        self.began = self.pressed = time.time()
        self.folder = tempfile.mkdtemp(prefix='cbl-demo-')
        for name in os.listdir(PROGRAM):
            if name in SHARED or name.endswith(PARTS) and name not in KEPT_OUT:
                os.symlink(os.path.join(PROGRAM, name), os.path.join(self.folder, name))
        with open(os.path.join(self.folder, 'config.json'), 'w', encoding='utf-8') as f:
            json.dump({'team_name': home, 'look': look, 'program': 'vmix', 'vmix_enabled': False}, f)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        # The password stays here
        env = {**{k: os.environ[k] for k in ENVIRONMENT if k in os.environ}, 'HOME': self.folder, 'PYTHONIOENCODING': 'utf-8',
               'PYTHONPYCACHEPREFIX': os.path.join(tempfile.gettempdir(), 'cbl-demo-compiled')}
        self.process = subprocess.Popen([sys.executable, os.path.join(HERE, 'visitor.py'), self.folder, str(self.port), home, away, inning], cwd=self.folder, env=env,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def over(self, now):
        return self.process.poll() is not None or now - self.pressed > IDLE or now - self.began > LONGEST

    def state(self):
        if self.process.poll() is not None:
            return {'ready': False, 'error': 'The demo stopped. Start it again'}
        try:
            line = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
            line.request('GET', '/demo-state')
            return json.load(line.getresponse())
        except (OSError, ValueError, http.client.HTTPException):
            return {'ready': False, 'error': ''}

    def close(self):
        self.process.kill()
        self.process.wait(10)
        shutil.rmtree(self.folder, ignore_errors=True)


def sweep():
    now = time.time()
    with _lock:
        gone = [_visitors.pop(k) for k, v in list(_visitors.items()) if v.over(now)]
        for k in [k for k, until in _signed_in.items() if until < now]:
            _signed_in.pop(k)
        for k in [k for k, when in _wrong.items() if not when or now - when[-1] > 600]:
            _wrong.pop(k)
    for v in gone:
        v.close()


def leave(key):
    with _lock:
        visitor = _visitors.pop(key, None)
    if visitor:
        visitor.close()


def arrive(key, *choices):
    leave(key)
    sweep()
    with _lock:
        if len(_visitors) >= MOST:
            raise Full
        _visitors[key] = Visitor(*choices)


def who():
    """This visitor's key if they have typed the password."""
    key = request.cookies.get(COOKIE, '')
    return key if _signed_in.get(key, 0) > time.time() else ''


def address():
    """Who is asking. The host's own proxy adds the last one, so that is the one that can't be made up."""
    return request.headers.get('X-Forwarded-For', '').rpartition(',')[2].strip() or request.remote_addr or ''


def page(name, status=200, **words):
    with open(os.path.join(HERE, name), encoding='utf-8') as f:
        text = f.read()
    for k, v in words.items():
        text = text.replace('{{' + k + '}}', v)
    return Response(text, status, mimetype='text/html', headers={'Cache-Control': 'no-store'})


def options(pairs, now):
    return ''.join(f'<option value="{html.escape(k)}"{" selected" if k == now else ""}>{html.escape(v)}</option>' for k, v in pairs)


@app.after_request
def private(reply):
    reply.headers['X-Robots-Tag'] = 'noindex, nofollow'
    reply.headers['X-Frame-Options'] = 'SAMEORIGIN'
    reply.headers['Referrer-Policy'] = 'same-origin'
    return reply


@app.route('/demo/health')
def health():
    return 'ok'


@app.route('/demo/style.css')
def style():
    return send_file(os.path.join(HERE, 'style.css'), max_age=300)


@app.route('/demo/sign-in', methods=['GET', 'POST'])
def sign_in():
    if request.method == 'GET':
        return page('sign-in.html', error='')
    now, tries = time.time(), _wrong[address()]
    tries[:] = [t for t in tries if now - t < 600]
    if len(tries) >= TRIES:
        return page('sign-in.html', 429, error='Too many tries. Wait ten minutes')
    if not hmac.compare_digest(request.form.get('password', '').encode(), PASSWORD.encode()):
        tries.append(now)
        return page('sign-in.html', 401, error='That is not the password')
    sweep()
    key = secrets.token_urlsafe(32)
    _signed_in[key] = now + SIGNED_IN
    reply = redirect('/demo/start')
    reply.set_cookie(COOKIE, key, max_age=SIGNED_IN, httponly=True, samesite='Lax', secure=request.headers.get('X-Forwarded-Proto') == 'https')
    return reply


@app.route('/demo/start', methods=['GET', 'POST'])
def start():
    key = who()
    if not key:
        return redirect('/demo/sign-in')
    error, picked = '', {'home': 'Chatham-Kent Barnstormers', 'away': 'London Majors', 'look': '', 'inning': '5'}
    if request.method == 'POST':
        picked = {k: request.form.get(k, '') for k in picked}
        if picked['home'] not in TEAMS or picked['away'] not in TEAMS or picked['home'] == picked['away']:
            error = 'Choose two different teams'
        elif picked['look'] and picked['look'] not in looks() or picked['inning'] not in INNINGS:
            error = 'Choose from the lists'
        else:
            try:
                arrive(key, picked['home'], picked['away'], picked['look'] or usual_look(picked['home']), picked['inning'])
                return redirect('/demo/')
            except Full:
                error = 'Every demo is in use right now. Try again in a few minutes'
    names = [(t, t) for t in TEAMS]
    return page('start.html', error=html.escape(error), home=options(names, picked['home']), away=options(names, picked['away']), inning=options(INNINGS.items(), picked['inning']),
                look=options([('', "The home team's own, or the CBL's"), *((k, v.get('name', k)) for k, v in looks().items())], picked['look']))


@app.route('/demo/')
def stage():
    if not who():
        return redirect('/demo/sign-in')
    return page('stage.html') if who() in _visitors else redirect('/demo/start')


@app.route('/demo/state')
def state():
    visitor = _visitors.get(who())
    return jsonify(visitor.state() if visitor else {'ready': False, 'error': 'This demo has ended', 'over': True})


@app.route('/demo/finish', methods=['POST'])
def finish():
    leave(who())
    return redirect('/demo/start')


@app.route('/', defaults={'path': ''}, methods=['GET', 'POST', 'DELETE'])
@app.route('/<path:path>', methods=['GET', 'POST', 'DELETE'])
def scoreboard(path):
    """Everything else is the visitor's own scoreboard."""
    key = who()
    visitor = _visitors.get(key) if key else None
    is_page = 'text/html' in request.headers.get('Accept', '')
    if not visitor or path.startswith(('demo/', 'demo-')):
        return redirect('/demo/' if key else '/demo/sign-in') if is_page else (jsonify({'success': False, 'error': 'This demo has ended'}), 401)
    if request.method != 'GET' or is_page:
        visitor.pressed = time.time()
    line = http.client.HTTPConnection('127.0.0.1', visitor.port, timeout=60)
    try:
        line.request(request.method, request.full_path if request.query_string else request.environ.get('RAW_URI') or request.path.encode().decode('latin-1').replace(' ', '%20'),
                     request.get_data() if request.method != 'GET' else None, {**{k: request.headers[k] for k in PASS_ON if k in request.headers}, 'Host': request.host})
        answer = line.getresponse()
    except (OSError, ValueError, http.client.HTTPException):
        line.close()
        return jsonify({'success': False, 'error': 'The demo is not answering'}), 502
    skip = ('connection', 'keep-alive', 'transfer-encoding', 'server', 'date', 'set-cookie', 'access-control-allow-origin')

    def body():
        try:
            while part := answer.read(65536):
                yield part
        finally:
            line.close()
    return Response(body(), answer.status, [(k, v) for k, v in answer.getheaders() if k.lower() not in skip])


def keep_sweeping():
    while True:
        time.sleep(30)
        try:
            sweep()
        except Exception as e:
            print(e)


def main():
    if len(PASSWORD) < 8:
        raise SystemExit('Set DEMO_PASSWORD to a password of 8 characters or more first')
    from waitress import serve
    threading.Thread(target=keep_sweeping, daemon=True).start()
    try:
        serve(app, host='0.0.0.0', port=int(os.environ.get('PORT') or 8080), threads=48, ident=None)
    finally:
        for key in list(_visitors):
            leave(key)


if __name__ == '__main__':
    main()
