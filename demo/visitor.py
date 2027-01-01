"""One visitor's scoreboard: the real program in a folder of its own, with a practice game under way and everything that
reaches outside turned off. gateway.py starts one for each visitor: python visitor.py FOLDER PORT HOME AWAY INNING"""
import os
import re
import shutil
import sys
import threading
import time
from datetime import date
from urllib.parse import urlsplit

# What a visitor can change. Anything not listed is turned off, so a new page of the scoreboard starts out turned off here
PLAYS = ('undo|ball|strike|foul|hit|in-play|ground-out|fly-out|gidp|strikeout|walk|hbp|roe|sacrifice|sac-fly|fielders-choice|move-runner|runner-out|remove-runner|'
         'advance-all-runners|toggle-base|clear-bases|set-pitch-count|reset-count|reset-outs|manual-inning|reset|team-score|manual-out|set-batter|edit-player-stats|'
         'edit-pitcher-stats|add-player-entry|game-line-mode|team-info|update-player|update-pitcher|add-pitcher|next-batter|change-inning|end-game|player|'
         'batter-graphic|game-setup|live/bring-in|linescore/set-inning|milestone/\\w+|star/later|inning-sponsor/answer|roll-break|break-out|playoffs|career-lookup|pitcher-career-lookup')
ALLOWED = re.compile(rf'/api/(?:{PLAYS}|player/\w+/\w+/\w+|slab/\w+|scorebug/\w+|rundown/\w+|highlights/\w+|practice/(?:start|end)|'
                     r'graphics/(?:coach|stars|decisions|warming|preview|manual|live|source|screen|presets(?:/[\w-]+)?))')
HIDDEN = re.compile(r'/api/(?:backup|dashboard-panel|address|problem|update|reports|sponsor-report\.csv|live/connect)(?:/|$)|/reports/')
SETTINGS = {'team_name', 'home_team_abbrev', 'look', 'bug_place', 'network_name', 'wipe_in', 'wipe_out', 'wipe_player', 'wipe_break', 'break_sound', 'program'}
OFF = 'That is turned off in the demo'
# The only places a demo ever asks for anything, whatever address someone types in
OUTSIDE = ('cbl.ca', 'supabase.co', 'weather.gc.ca', 'open-meteo.com', 'r2.dev')


def may_reach(address):
    host = (urlsplit(address).hostname or '').lower()
    return urlsplit(address).scheme == 'https' and any(host == h or host.endswith('.' + h) for h in OUTSIDE)


def stay_home():
    """Every request goes through Session.send, and so does every redirect."""
    import requests
    send = requests.Session.send

    def only_known(self, request, **kw):
        if not may_reach(request.url):
            raise requests.ConnectionError('The demo does not go there')
        return send(self, request, **kw)
    requests.Session.send = only_known


def limit(sb):
    """Answer for everything that is turned off, ahead of the scoreboard's own checks."""
    from flask import jsonify, request

    def check():
        path = request.path
        if HIDDEN.match(path):
            return jsonify({'success': False, 'error': OFF}), 403
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return None
        if path == '/api/config/save' and request.is_json:
            sent = request.get_json(silent=True)
            if isinstance(sent, dict) and sent and set(sent) <= SETTINGS:
                return None
        elif ALLOWED.fullmatch(path) and not request.files:
            return None
        return jsonify({'success': False, 'error': OFF})        # as an ordinary answer, so the page shows the words
    sb.app.before_request_funcs.setdefault(None, []).insert(0, check)
    sb.app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024


def season_with_numbers(season, today):
    """The CBL moves on to the next season in the fall. Until its games are under way there are no stats to show, so the one before is used."""
    year = int(re.search(r'\d{4}', season).group())
    return season if today >= date(year, 6, 1) else season.replace(str(year), str(year - 1))


def close_with(gateway):
    """If the gateway is stopped, its scoreboards don't stay behind."""
    while os.getppid() == gateway:
        time.sleep(2)
    shutil.rmtree(os.getcwd(), ignore_errors=True)
    os._exit(0)


def main(folder, port, home, away, inning):
    sys.path.insert(0, folder)
    os.chdir(folder)
    threading.Thread(target=close_with, args=(os.getppid(),), daemon=True).start()
    stay_home()
    import baseball_scoreboard as sb
    from flask import jsonify
    limit(sb)
    state = {'ready': False, 'error': ''}

    @sb.app.route('/demo-state')
    def demo_state():
        return jsonify(state)

    def begin():
        sb.follow_league_season()
        season = season_with_numbers(sb.SUPABASE_SEASON, date.today())
        if season != sb.SUPABASE_SEASON:
            sb.save_config({'supabase_season': season})
            sb._apply_config()
        sb.league.refresh(sb.SUPABASE_SEASON)
        sb.league.refresh_schedule()
        sb.weather.refresh()
        sb.slabs.bug(on=True)
        until = time.time() + 75
        while not state['ready']:
            try:
                answer = sb.app.test_client().post('/api/practice/start', json={'home': {'name': home}, 'away': {'name': away}, 'inning': inning}).get_json()
            except Exception as e:              # the page that is waiting has to hear something
                print(e)
                answer = {'error': 'The practice game could not start'}
            if answer.get('success'):
                sb.slabs.bug(on=True)
                state.update(ready=True)
            elif time.time() > until:
                state['error'] = answer.get('error') or 'The practice game could not start'
                return
            else:
                time.sleep(3)
    threading.Thread(target=begin, daemon=True).start()
    threading.Thread(target=sb._keep_stats_filled, daemon=True).start()
    sb.app.run(host='127.0.0.1', port=port, threaded=True)


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], int(sys.argv[5]))
