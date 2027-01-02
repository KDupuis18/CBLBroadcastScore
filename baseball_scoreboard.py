from collections import Counter
from contextlib import contextmanager
import copy
import functools
import hashlib
import csv
import io
import importlib.util
import itertools
import mimetypes
import os
import re
import sys
import contextlib
import json
import logging
import random
import shutil
import socket
import subprocess
import time
from datetime import datetime, timedelta
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import threading
import traceback
from urllib.parse import parse_qsl, quote, urlencode
from xml.sax.saxutils import escape

try:
    from flask import Flask, Response, g as this_request, has_request_context, jsonify, redirect, request, send_file, send_from_directory
    from flask_cors import CORS
    import requests as http_requests
except ImportError as missing:          # or the window would close before anyone could read why
    input(f'This PC is missing a part the scoreboard needs ({missing.name}).\nConnect to the internet, then press Enter to install it. ')
    failed = subprocess.call([sys.executable, '-m', 'pip', 'install', '-r', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'requirements.txt')])
    input('\nThat did not work. The lines above say why. Press Enter to close. ' if failed else '\nInstalled. Press Enter to close this, then start the scoreboard again. ')
    raise SystemExit(1)

import ads
import airtime
import backup
import brand
import delivery
import graphics
import highlights
import scoring
import league
import people
import roster_edits
import rosters
import manual
import other_leagues
from network import PORT, in_use, online, pc_address
import playoffs
import problem
import qr
import rundown
import schedule_sheet
import shortcuts
import situations
import weather
from headshots import Headshots
from sponsors import DEFENSE_ID, Sponsors
import practice
import profiles
import updates
import wipes
from live_stats import AB_RESULTS, NON_AB_RESULTS, bare, find_line, merge_batter, merge_pitcher, own_lines, plain, rebuild_log, split_name
import cbl_feed
import dashboard
import disk
from lineup_photo import LineupPhotoError, read_lineup
from team_library import ASSET_KINDS, JERSEYS, TeamLibrary, first_asset, name_key, supplied_looks

for _ending, _kind in (('webp', 'image/webp'), ('woff2', 'font/woff2'), ('webm', 'video/webm')):      # Windows doesn't always know these
    mimetypes.add_type(_kind, '.' + _ending)
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024   # team videos can be large
CORS(app)

# ── One change at a time ──────────────────────────────────────────────────────
# Held while a press, the timer or the CBL changes the game, so two never mix and it is never copied half changed.
_game_lock = threading.RLock()
LOCK_SECONDS = 2                # then it goes ahead anyway: a press has to count even if something is stuck

@contextlib.contextmanager
def changing_game():
    held = _game_lock.acquire(timeout=LOCK_SECONDS)
    try:
        yield
    finally:
        if held:
            _game_lock.release()

@app.before_request
def one_at_a_time():
    """First of all the checks before a request. Nothing here may wait on the network."""
    if request.path.removeprefix('/api/') in CHANGES_GAME:
        this_request.holds_game = _game_lock.acquire(timeout=LOCK_SECONDS)

@app.teardown_request
def next_one(error):
    if this_request.pop('holds_game', False):
        _game_lock.release()

@app.after_request
def panel_hears_why(response):
    """DashBoard only passes on the words of an answer that went well, and the panel has to say why a button did nothing.
    The first of these to be set up runs last, so the break, the lead and the rest still get to see the answer as it was."""
    if response.status_code == 400 and 'panel' in request.args:
        response.status_code = 200
    if response.mimetype == 'application/json' and ('panel' in request.args or request.path == '/api/panel'):
        response.mimetype = 'text/plain'            # it can hand over anything else as bytes, not words
    return response

@app.before_request
def readable_request():
    """Every page here sends an object."""
    if request.method == 'POST' and request.is_json and not isinstance(request.get_json(silent=True), dict):
        return jsonify({'success': False, 'error': 'The scoreboard could not read that'}), 400
    return None

class NotRight(ValueError):
    """Something sent that makes no sense, such as a blank box. The page says why and nothing changes."""

@app.errorhandler(NotRight)
def not_right(error):
    return jsonify({'success': False, 'error': str(error)}), 400

def one_of(value, choices, what):
    """value, if it is one of the choices."""
    if value not in list(choices):
        raise NotRight(f'The scoreboard does not know that {what}')
    return value

def whole(value, what, least=0, most=999):
    """value as a whole number. A page can send it as text."""
    try:
        n = int(value) if not isinstance(value, bool) else None
    except (TypeError, ValueError, OverflowError):
        n = None
    if n is None or not least <= n <= most:
        raise NotRight(f'{what} has to be a number from {least} to {most}')
    return n

def words(value, most=80):
    """Something typed in, as text on one line."""
    return ' '.join(str(value).split())[:most] if isinstance(value, (str, int, float)) else ''

@app.errorhandler(500)
def went_wrong(error):
    """A press that failed part way is taken back, so the game is never left half changed. The window has the details."""
    why, before = getattr(error, 'original_exception', None), this_request.get('before')
    if before is not None and undo_history and undo_history[-1] is before:
        put_back(undo_history.pop())
    if isinstance(why, OSError) and not isinstance(why, http_requests.RequestException):
        return jsonify({'success': False, 'error': f'That could not be saved on this PC: {why.strerror or why}'}), 500
    return jsonify({'success': False, 'error': 'Something went wrong on the scoreboard, so that was not counted' if before else 'Something went wrong on the scoreboard'}), 500

_complained = {}               # what went wrong -> when the window last said so

def complain(where, error):
    """The whole story in the window, but not several times a second."""
    key = (where, type(error).__name__, str(error))
    if time.time() - _complained.get(key, 0) > 60:
        _complained[key] = time.time()
        print(f'[Problem] {where}')
        traceback.print_exception(error)

def safely(what, work, usual=None):
    """Something a page can do without. If it fails, the usual stands in and the rest still shows."""
    try:
        return work()
    except Exception as e:
        complain(what, e)
        return usual

# ── Config loader ─────────────────────────────────────────────────────────────
def _find_config():
    """Find config.json next to the exe or script."""
    candidates = []
    # Next to the running exe (PyInstaller)
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), 'config.json'))
    # Next to this source file
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json'))
    # Current working directory
    candidates.append(os.path.join(os.getcwd(), 'config.json'))
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]  # default write location

CONFIG_PATH = _find_config()
BESIDE = os.path.dirname(os.path.abspath(CONFIG_PATH))       # everything else the scoreboard keeps is beside it

_config_lock = threading.Lock()

def load_config():
    return {k: v for k, v in (disk.read(CONFIG_PATH) or {}).items() if v is not None}

def save_config(data):
    with _config_lock:
        if disk.read(CONFIG_PATH) is None and os.path.exists(CONFIG_PATH) and not os.path.exists(CONFIG_PATH + '.unreadable'):
            raise PermissionError(13, 'config.json is in use by another program')       # saving now would lose the other settings
        # Preserve _instructions key
        disk.write(CONFIG_PATH, {**load_config(), **{k: v for k, v in data.items() if not k.startswith('_')}}, indent=4)

def setting(cfg, key, usual=''):
    """A setting as text. The usual one stands in for one that is missing, blank or not text at all."""
    value = cfg.get(key)
    return str(value).strip() if isinstance(value, (str, int, float)) and str(value).strip() else usual

def whole_setting(cfg, key, usual):
    """The same for a whole number."""
    try:
        return int(float(setting(cfg, key, usual)))
    except (ValueError, OverflowError):
        return usual

def club_name():
    return setting(load_config(), 'team_name', 'Chatham-Kent Barnstormers')

def club_id():
    return _match_team(club_name(), CBL_TEAM_NAMES) or _norm_team_id(club_name())

_cfg = load_config()

def previous_season(season):
    """'2026 Summer' -> '2025 Summer'"""
    return re.sub(r'\d{4}', lambda m: str(int(m.group()) - 1), season, count=1)

# ── Supabase Configuration ────────────────────────────────────────────────────
SUPABASE_KEY    = setting(_cfg, 'supabase_key') or "sb_publishable_AfNTt4D76DVoWZtlq4540g_vdSx3Mb6"
_league_season  = '2027 Summer'     # used until the CBL says which season is current
SUPABASE_SEASON = setting(_cfg, 'supabase_season') or _league_season
LAST_SEASON     = setting(_cfg, 'last_season') or previous_season(SUPABASE_SEASON)
def season_year(season):
    """'2026 Summer' -> '2026'"""
    m = re.search(r'\d{4}', season)
    return m.group() if m else season

SUPABASE_HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Accept": "application/json"
}

# CBL live pitching stats API
CBL_PITCHING_API = "https://cbl.ca/api/stats-api/stats/pitching"
CBL_ASSETS_API   = "https://cbl.ca/api/stats-api/feed/assets"

# Companion "cbl-stats" app (RISP/platoon splits, advanced stats) — hosted
# separately on Render. Set via config.json's "cbl_stats_url", e.g.
# "https://your-app-name.onrender.com" (no trailing slash).
CBL_STATS_URL = setting(_cfg, 'cbl_stats_url').rstrip('/')

# Official CBL brand colours (from the team GFX spreadsheet). The assets feed
# carries logos but no colour values, so these are the approved reference hexes.
CBL_TEAM_COLORS = {
    'BARRIEBAYCATS':           {'primary': '#11133c', 'secondary': '#010c3b'},
    'BRANTFORDREDSOX':         {'primary': '#BD3039', 'secondary': '#73000d'},
    'GUELPHROYALS':            {'primary': '#343d90', 'secondary': '#3a49a1'},
    'HAMILTONCARDINALS':       {'primary': '#d8262f', 'secondary': '#961B21'},
    'KITCHENERPANTHERS':       {'primary': '#4c81bb', 'secondary': '#3a49a1'},
    'LONDONMAJORS':            {'primary': '#000825', 'secondary': '#000838'},
    'TORONTOMAPLELEAFS':       {'primary': '#003e6d', 'secondary': '#000838'},
    'WELLANDJACKFISH':         {'primary': '#2ab56a', 'secondary': '#0a7a00'},
    # Not in the spreadsheet — reasonable defaults until official values arrive
    'CHATHAMKENTBARNSTORMERS': {'primary': '#c8102e', 'secondary': '#cf9b2f'},
    'HAMILTONTHUNDERBIRDS':    {'primary': '#1d3f6e', 'secondary': '#c8102e'},
    'BURLINGTONHERD':          {'primary': '#005f3c', 'secondary': '#f5a800'},
    'BURLINGTONTWINS':         {'primary': '#002b5c', 'secondary': '#d31145'},
    'MISSISSAUGATWINS':        {'primary': '#002b5c', 'secondary': '#d31145'},
    'OTTAWAFATCATS':           {'primary': '#1a1a1a', 'secondary': '#f5a800'},
    'BURLINGTONBANDITS':       {'primary': '#7a1f2b', 'secondary': '#d9c89e'},
}
DEFAULT_TEAM_COLORS = {'primary': '#d1a940', 'secondary': '#15181d'}

_team_assets = {}          # teamId -> {teamName, logo, coverImage, primary, secondary}
_team_assets_loaded = False

def _load_team_assets():
    """Fetch team logos from the CBL assets feed and merge with brand colours."""
    global _team_assets, _team_assets_loaded
    try:
        print('[Assets] Fetching CBL team assets...')
        resp = http_requests.get(CBL_ASSETS_API, timeout=20)
        if not resp.ok:
            print(f'[Assets] HTTP {resp.status_code}')
            return
        new_assets = {}
        for t in cbl_feed.rows(cbl_feed.tidy(resp.json()), 'teams'):
            tid = (t.get('teamId') or '').upper()
            if not tid:
                continue
            a = cbl_feed.group(t, 'assets')
            colors = CBL_TEAM_COLORS.get(tid, DEFAULT_TEAM_COLORS)
            full_name = t.get('teamName') or ''
            city = t.get('city') or ''
            # Split "Barrie Baycats" -> location "Barrie", nickname "Baycats"
            if city and full_name.upper().startswith(city.upper()):
                nickname = full_name[len(city):].strip()
            else:
                parts = full_name.rsplit(' ', 1)
                nickname = parts[-1] if len(parts) > 1 else full_name
                if not city and len(parts) > 1:
                    city = parts[0]
            new_assets[tid] = {
                'teamId':      tid,
                'teamName':    full_name,
                'city':        city,
                'nickname':    nickname,
                'logo':        a.get('logoDefault') or a.get('logoLight') or a.get('logoDark') or '',
                'logoDark':    a.get('logoDark') or '',
                'coverImage':  a.get('coverImage') or '',
                'primary':     colors['primary'],
                'secondary':   colors['secondary'],
                'lowerThird':  colors.get('lowerThird', colors['primary']),
            }
        if not new_assets:
            raise ValueError('no teams in the reply')
        _team_assets = new_assets
        _team_assets_loaded = True
        print(f'[Assets] Loaded {len(new_assets)} teams')
    except Exception as e:
        print(f'[Assets] EXCEPTION: {type(e).__name__}: {e}')

def _hex_luminance(hexstr):
    """Relative luminance (0-1) of a #rrggbb colour."""
    try:
        h = (hexstr or '').lstrip('#')
        if len(h) == 3:
            h = ''.join(ch * 2 for ch in h)
        r, g, b = (int(h[i:i+2], 16) / 255.0 for i in (0, 2, 4))
        def _lin(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)
    except Exception:
        return 0.5

def _lighten(hexstr, amount=0.30):
    """Blend a colour toward white. Used so near-black brand colours stay
    readable as text on the linescore's light background."""
    try:
        h = (hexstr or '').lstrip('#')
        if len(h) == 3:
            h = ''.join(ch * 2 for ch in h)
        r, g, b = (int(h[i:i+2], 16) for i in (0, 2, 4))
        r = int(r + (255 - r) * amount)
        g = int(g + (255 - g) * amount)
        b = int(b + (255 - b) * amount)
        return f'#{r:02x}{g:02x}{b:02x}'
    except Exception:
        return hexstr or '#d1a940'

def readable_on_light(hexstr, threshold=0.05):
    """Return a version of the colour that reads clearly as text on white.

    Only near-black brand colours (Barrie #11133c, London #000825,
    Toronto #003e6d) get blended; strong colours like Brantford red and
    Guelph navy are already legible and pass through untouched.
    """
    return _lighten(hexstr) if _hex_luminance(hexstr) < threshold else hexstr


def _norm_team_id(s):
    """Normalize a team name or id into the CBL teamId format (uppercase, alnum only)."""
    return ''.join(ch for ch in (s or '').upper() if ch.isalnum())

def _match_team(team_name, known_ids):
    """Find a team in `known_ids` by exact id, then by any long word in its name
    ("Barnstormers" -> CHATHAMKENTBARNSTORMERS)."""
    exact = _norm_team_id(team_name)
    if exact in known_ids:
        return exact
    words = [w for w in (team_name or '').upper().replace('-', ' ').split() if len(w) > 3]
    return next((tid for tid in known_ids if any(w in tid for w in words)), None)

def get_team_assets(team_name):
    """Resolve a scoreboard team name to its logo + brand colours."""
    if not _team_assets_loaded:
        _in_background('assets', _load_team_assets)         # the built-in colours stand in until it answers
    tid = _match_team(team_name, _team_assets)
    assets = _team_assets.get(tid) if tid else None
    # Colours and logos saved in the team library win over the CBL feed
    saved = team_library.find(team_name)
    if saved:
        logo, alt, cover = (first_asset(saved, k) for k in ('logo', 'logo_alt', 'background'))
        assets = {**(assets or {'teamId': '', 'city': '', 'nickname': saved['name'], 'logo': '',
                                'logoDark': '', 'coverImage': ''}),
                  'teamName': saved['name'], 'primary': saved['primary'],
                  'secondary': saved['secondary'], 'lowerThird': saved['primary']}
        if logo:  assets['logo'] = logo['url']
        if alt:   assets['logoDark'] = alt['url']
        if cover: assets['coverImage'] = cover['url']
    if assets:
        return assets
    # Feed unavailable: the brand colours are built in, only the logo is missing
    colors = CBL_TEAM_COLORS.get(_norm_team_id(team_name), DEFAULT_TEAM_COLORS)
    return {'teamId': '', 'teamName': team_name or '', 'city': '', 'nickname': team_name or '',
            'logo': '', 'logoDark': '', 'coverImage': '',
            'primary': colors['primary'], 'secondary': colors['secondary'],
            'lowerThird': colors['primary']}


_tried, _loading = {}, {}       # what -> when its last load began, and the thread
_loading_lock = threading.Lock()

def _in_background(what, load):
    """Start a load at most once a minute, so vMix never waits on the network. Returns its thread."""
    with _loading_lock:
        if time.time() - _tried.get(what, 0) > 60:
            _tried[what] = time.time()
            _loading[what] = _started(load)
        return _loading.get(what)

def _started(work):
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread

def season_stats(kind, wait=0):
    """Whether this season's batting or pitching stats are here. If not they start loading, and a caller
    with time to spare can wait that many seconds for them."""
    here = lambda: _batting_season_loaded if kind == 'batting' else _pitching_season_cache_loaded
    if not here():
        loading = _in_background((kind, SUPABASE_SEASON), _load_batting_season_stats if kind == 'batting' else _load_pitching_season_stats)
        if wait and loading:
            loading.join(wait)
    return here()

# In-memory season pitching cache
_pitching_season_cache_full = {} # plain name -> stats dict
_pitching_rosters = {}           # teamId_upper -> [stats dict, ...] sorted by IP desc
_pitching_season_cache_loaded = False


def _load_pitching_season_stats():
    """Fetch current season pitching stats from CBL API and cache by name and by team."""
    global _pitching_season_cache_full, _pitching_season_cache_loaded
    global _pitching_rosters
    season = SUPABASE_SEASON
    loaded = _fetch_pitching_season(season)
    if not loaded or season != SUPABASE_SEASON or _pitching_season_cache_loaded and _pitching_season_cache_full and not loaded[1]:
        return False        # Settings can change it meanwhile, and a season doesn't lose all its stats
    _pitching_rosters, _pitching_season_cache_full = loaded
    _pitching_season_cache_loaded = True
    return True

def _fetch_pitching_season(season):
    """One season of pitching stats: (rosters by team, stats by name), or None if the CBL could not be read."""
    try:
        print(f'[Pitching-API] Fetching season pitching stats for {season}...')
        resp = http_requests.get(CBL_PITCHING_API, params={'season': season}, timeout=20)
        if not resp.ok:
            print(f'[Pitching-API] HTTP {resp.status_code}')
            return None
        data = cbl_feed.tidy(resp.json())
        if not isinstance(data, dict) or not isinstance(data.get('stats'), list):
            print(f'[Pitching-API] Unexpected response: {str(data)[:200]}')
            return None
        stats_list = cbl_feed.rows(data, 'stats')
        new_cache_full = {}
        new_rosters = {}
        listed = {plain(p.get('fullName')) for p in stats_list}
        for p in cbl_feed.combine_trades(stats_list) + _roster_only(season, listed, pitchers=True):
            name = (p.get('fullName') or '').strip()
            if not name:
                continue
            adv = cbl_feed.group(p, 'advancedPitching')
            team_id = (p.get('teamId') or '').upper()
            entry = {
                'fullName':        name,
                'firstName':       p.get('firstName', ''),
                'lastName':        p.get('lastName', ''),
                'teamName':        p.get('teamName', ''),
                'teamId':          team_id,
                'teamLogoUrl':     p.get('teamLogoUrl') or '',
                'headshotUrl':     p.get('headshotUrl') or p.get('playerImageUrl') or '',
                'season_games':    _num(p.get('games')),
                'season_w':        _num(p.get('wins')),
                'season_l':        _num(p.get('losses')),
                'season_era':      round(_num(p.get('era'), float), 2),
                'season_ip':       p.get('inningsPitched') or 0,
                'season_k':        _num(p.get('strikeoutsPitching')),
                'season_bb':       _num(p.get('walksAllowed')),
                'season_whip':     round(_num(p.get('whip'), float), 2),
                'season_saves':    _num(p.get('saves')),
                'season_save_opp': adv.get('saveOpportunities') or adv.get('save_opportunities') or 0,
                'season_gs':       _num(p.get('gamesStarted')),
                'season_h':        _num(p.get('hitsAllowed')),
                'season_holds':    _num(adv.get('holds')),
                'season_bs':       adv.get('blownSaves') or adv.get('blown_saves') or 0,
            }
            if p.get('roster_only'):
                new_rosters.setdefault(team_id, []).append(entry)
                continue
            # Plain-name keys: keep whichever stint has more innings
            def _ip_of(e):
                try: return float(e.get('season_ip') or 0)
                except: return 0.0
            key = cbl_feed.career_name(name)
            if key not in new_cache_full or _ip_of(entry) > _ip_of(new_cache_full[key]):
                new_cache_full[key] = entry
            if team_id:
                new_rosters.setdefault(team_id, []).append(entry)
        new_rosters = settle_rosters(new_rosters, season)
        # Sort each roster: most innings first (starters/workhorses at top)
        for tid, roster in new_rosters.items():
            def _ip(e):
                try: return float(e.get('season_ip') or 0)
                except: return 0.0
            roster.sort(key=_ip, reverse=True)
        print(f'[Pitching-API] Loaded {len(new_cache_full)} pitchers across {len(new_rosters)} teams')
        return new_rosters, new_cache_full
    except Exception as e:
        print(f'[Pitching-API] EXCEPTION: {type(e).__name__}: {e}')
    return None


def season_row(table, name):
    """A player's row in one of the season tables, or None. "J. Smith" finds Jake Smith, but never a different Smith."""
    return table.get(cbl_feed.match_name(name, table))

def fetch_pitcher_season_stats(full_name):
    """Look up a pitcher's current season stats from the CBL API cache. Can wait for them to load."""
    if not full_name:
        return None
    season_stats('pitching', wait=25)
    return season_row(season_table('pitching'), full_name)


# ── Batting season rosters (for Preshow player highlights) ───────────────────
# Mirrors the pitching-roster cache above, but for batters. Keyed by the same
# resolved CBL teamId so the Preshow tab can list every hitter on a team with
# their season batting line + headshot, straight from the Supabase batting API.
_batting_rosters = {}          # teamId_upper -> [stats dict, ...] sorted by OPS desc
_batting_cache_full = {}       # plain name -> stats dict (best stint)
_batting_season_loaded = False

SUPABASE_BATTING_API = 'https://wbxajvgduyqycpajxkco.supabase.co/functions/v1/stats-api/stats/batting'

def _avg_str(val):
    """Format a 0.xxx average/obp/ops/slg as a baseball-style string ('.312')."""
    return strip_leading_zero(_num(val, float))

def _fetch_batting_season(season):
    """Fetch one season of batting stats. Returns (rosters by team, stats by name),
    or None if the API could not be read."""
    try:
        print(f'[Batting-API] Fetching season batting stats for {season}...')
        resp = http_requests.get(SUPABASE_BATTING_API, headers=SUPABASE_HEADERS,
                                 params={'season': season}, timeout=20)
        if not resp.ok:
            print(f'[Batting-API] HTTP {resp.status_code}')
            return None
        data = cbl_feed.tidy(resp.json())
        rows = data.get('stats', data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            print(f'[Batting-API] Unexpected response: {str(rows)[:200]}')
            return None
        rows = cbl_feed.rows({'stats': rows}, 'stats')
        new_rosters = {}
        new_full = {}
        listed = {plain(p.get('fullName')) for p in rows}
        for p in cbl_feed.combine_trades(rows) + _roster_only(season, listed, pitchers=False):
            name = (p.get('fullName') or '').strip()
            if not name:
                continue
            team_id = (p.get('teamId') or '').upper()
            if not team_id:
                # Derive from team name if the API omits an id
                team_id = _norm_team_id(p.get('teamName') or '')
            adv = cbl_feed.group(p, 'advancedBatting')
            _i = _num
            entry = {
                'fullName':      name,
                'firstName':     p.get('firstName', ''),
                'lastName':      p.get('lastName', ''),
                'teamName':      p.get('teamName', ''),
                'teamId':        team_id,
                'position':      p.get('position', '') or '',
                'number':        str(p.get('jerseyNumber') or p.get('number') or '').strip(),
                'headshotUrl':   p.get('headshotUrl') or p.get('playerImageUrl') or '',
                'teamLogoUrl':   p.get('teamLogoUrl') or '',
                'season_gp':     _i(p.get('games')),
                'season_ab':     _i(p.get('atBats')),
                'season_runs':   _i(p.get('runs')),
                'season_h':      _i(p.get('hits')),
                'season_2b':     _i(p.get('doubles')),
                'season_3b':     _i(p.get('triples')),
                'season_hr':     _i(p.get('homeRuns')),
                'season_rbi':    _i(p.get('rbi')),
                'season_sb':     _i(p.get('stolenBases')),
                'season_bb':     _i(p.get('walks')),
                'season_hbp':    _i(p.get('hitByPitch') or adv.get('hitByPitch')),
                'season_avg':    _avg_str(p.get('battingAvg')),
                'season_obp':    _avg_str(p.get('obp')),
                'season_slg':    _avg_str(p.get('slg') or adv.get('slg')),
                'season_ops':    _avg_str(p.get('ops')),
                '_ops_num':      _num(p.get('ops'), float),
            }
            if not p.get('roster_only'):
                new_full[cbl_feed.career_name(name)] = entry
            if team_id:
                new_rosters.setdefault(team_id, []).append(entry)
        new_rosters = settle_rosters(new_rosters, season)
        # Sort each roster best-OPS first so stars surface at the top of the picker
        for roster in new_rosters.values():
            roster.sort(key=lambda e: e.get('_ops_num', 0), reverse=True)
        print(f'[Batting-API] Loaded {len(new_full)} batters across {len(new_rosters)} teams')
        return new_rosters, new_full
    except Exception as e:
        print(f'[Batting-API] EXCEPTION: {type(e).__name__}: {e}')
    return None

def _load_batting_season_stats():
    """Fetch current-season batting stats and cache them by team and by name."""
    global _batting_rosters, _batting_cache_full, _batting_season_loaded
    season = SUPABASE_SEASON
    loaded = _fetch_batting_season(season)
    if not loaded or season != SUPABASE_SEASON or _batting_season_loaded and _batting_cache_full and not loaded[1]:
        return False
    _batting_rosters, _batting_cache_full = loaded
    _batting_season_loaded = True
    return True


def fetch_batter_season_stats(full_name):
    """Look up one batter's current-season stats from the batting cache."""
    if not full_name:
        return None
    season_stats('batting', wait=25)
    return season_row(season_table('batting'), full_name)


# ── The first game of a doubleheader ─────────────────────────────────────────
# The CBL counts each game of a doubleheader on its own, but can still be finishing the first when the second starts.
# Until then the first game's lines are added here. A player's games played tells whether the CBL has it yet.
FIRST_GAME_PATH = os.path.join(BESIDE, 'saved_games', 'first_game')
_with_first = {}               # 'batting'/'pitching' -> (the CBL's table, which first game, the two together)

def note_first_game(game):
    """Everyone's line from a game that is over, for a second one the same day. {} if it doesn't count as one."""
    if game.get('practice') or game.get('game_date') != datetime.now().strftime('%Y-%m-%d') or not (game.get('game_final') or game['inning'] >= 5):
        return {}
    batting, pitching, record = {}, {}, decisions(game)
    for side in ('away', 'home'):
        team = game[side]
        for p in sorted(team['substituted_players'] + team['lineup'], key=lambda p: p.get('plate_appearances') or 0):
            if p.get('name'):
                batting[cbl_feed.career_name(p['name'])] = {
                    'name': p['name'], 'team': team['name'], 'before': p.get('season_gp') or 0,
                    'today': {k: copy.deepcopy(p.get(k)) for k in ('at_bats', 'plate_appearances', 'hits', 'rbi', 'runs', 'sb', 'game_stats')}}
        for i, p in enumerate(team['pitchers']):
            if p.get('name') and (p.get('pitch_count') or p.get('outs_recorded')):
                runs = p.get('runs_allowed') or 0
                pitching[cbl_feed.career_name(p['name'])] = {
                    'name': p['name'], 'team': team['name'], 'before': p.get('season_games') or 0, 'gs': int(i == 0), 'outs': p.get('outs_recorded') or 0,
                    'k': p.get('strikeouts') or 0, 'bb': p.get('walks') or 0, 'h': p.get('hits_allowed') or 0,
                    'er': max(0, runs - (p.get('unearned') or 0)),
                    **{k: int(plain(record[which]) == plain(p['name'])) for k, which in (('w', 'win'), ('l', 'loss'), ('sv', 'save'))}}
    score = ', '.join(f"{game[s]['abbr']} {game[s]['score']['R']}" for s in ('away', 'home'))
    return {'id': game.get('game_id'), 'day': game['game_date'], 'score': score, 'on': True, 'batting': batting, 'pitching': pitching}

def first_game():
    """The game played earlier on the day of this one, or None."""
    first = game_state.get('first_game') or {}
    day = game_state['game_date'] if setup_state()['complete'] else datetime.now().strftime('%Y-%m-%d')
    return first if first.get('day') == day else None

def season_table(kind):
    """This season by player, with the first game of a doubleheader added for anyone the CBL hasn't given it to yet."""
    table, ready = (_batting_cache_full, _batting_season_loaded) if kind == 'batting' else (_pitching_season_cache_full, _pitching_season_cache_loaded)
    first = first_game()
    if not ready or not first or not first['on']:
        return table
    kept = _with_first.get(kind)
    if not kept or kept[0] is not table or kept[1] != first['id']:
        both = dict(table)
        for key, line in first[kind].items():
            key = cbl_feed.match_name(line['name'], table) or key
            row = table.get(key) or {}
            if (row.get('season_gp' if kind == 'batting' else 'season_games') or 0) <= line['before']:
                team = _match_team(line['team'], CBL_TEAM_NAMES) or _norm_team_id(line['team'])
                row = row or {'fullName': line['name'], 'teamName': line['team'], 'teamId': team, 'headshotUrl': '', 'teamLogoUrl': ''}
                both[key] = (_batting_with if kind == 'batting' else _pitching_with)(row, line)
        kept = _with_first[kind] = (table, first['id'], both)
    return kept[2]

def _batting_with(row, line):
    p = {**{f'season_{k}': row.get(f'season_{k}') or 0 for k in ('ab', 'h', '2b', '3b', 'hr', 'rbi', 'sb', 'bb', 'hbp')},
         'season_r': row.get('season_runs') or 0, **line['today']}
    now = batter_stat_line(p, 'season')
    return {**row, 'season_gp': (row.get('season_gp') or 0) + 1, 'season_hbp': p['season_hbp'] + (p['game_stats'].get('HBP') or 0), 'season_runs': now['R'],
            **{f'season_{k.lower()}': now[k] for k in ('AB', 'H', '2B', '3B', 'HR', 'RBI', 'SB', 'BB', 'AVG', 'OBP', 'SLG', 'OPS')}, '_ops_num': _num(now['OPS'], float)}

def _pitching_with(row, line):
    n = lambda key: row.get(f'season_{key}') or 0
    before = cbl_feed.outs_from_ip(n('ip'))
    outs, er, h, bb = before + line['outs'], round(n('era') * before / 27) + line['er'], n('h') + line['h'], n('bb') + line['bb']
    return {**row, 'season_games': n('games') + 1, 'season_gs': n('gs') + line['gs'], 'season_w': n('w') + line['w'], 'season_l': n('l') + line['l'],
            'season_saves': n('saves') + line['sv'], 'season_k': n('k') + line['k'], 'season_h': h, 'season_bb': bb, 'season_ip': float(cbl_feed.ip_from_outs(outs)),
            'season_era': round(27 * er / outs, 2) if outs else n('era'), 'season_whip': round(3 * (h + bb) / outs, 2) if outs else n('whip')}

def career_with_first(kind, name, career):
    """The same for career totals, which the CBL can be ahead or behind with on their own."""
    first = first_game()
    if not first or not first['on'] or kind not in _career:
        return career
    line = first[kind].get(cbl_feed.match_name(name, first[kind]))
    if not line:
        return career
    seasons = _career_seasons.get(kind, {})
    this_year = seasons.get(cbl_feed.match_name(name, seasons), {}).get('years', {}).get(_num(season_year(SUPABASE_SEASON)), {})
    games = 'career_games' if kind == 'batting' else 'career_p_games'
    if (this_year.get(games) or 0) > line['before']:
        return career
    c = dict(career or {**dict.fromkeys(cbl_feed.CAREER_COLUMNS[kind], 0), 'career_seasons': 0, 'fullName': line['name']})
    c['career_seasons'] = (c.get('career_seasons') or 0) + (not this_year)
    if kind == 'batting':
        t = batter_stat_line(line['today'], 'today')
        for key, add in {'games': 1, 'ab': t['AB'], 'runs': t['R'], 'h': t['H'], '2b': t['2B'], '3b': t['3B'], 'hr': t['HR'], 'rbi': t['RBI'], 'sb': t['SB']}.items():
            c[f'career_{key}'] = (c.get(f'career_{key}') or 0) + add
        c['career_avg'] = c['career_h'] / c['career_ab'] if c['career_ab'] else 0.0
        return c
    outs = cbl_feed.outs_from_ip(float(c.get('career_ip') or 0)) + line['outs']
    for key in ('gs', 'w', 'l', 'k', 'bb', 'er'):
        c[f'career_{key}'] = (c.get(f'career_{key}') or 0) + line[key]
    c['career_h_allowed'] = (c.get('career_h_allowed') or 0) + line['h']
    if c.get('career_p_games') or not career:           # 0 is shown as unknown
        c['career_p_games'] = (c.get('career_p_games') or 0) + 1
    c['career_ip'], c['career_era'] = cbl_feed.ip_from_outs(outs), f"{27 * c['career_er'] / outs:.2f}" if outs else '0.00'
    return c


# ── cbl-stats companion app (RISP / platoon splits, advanced stats) ──────────
# Hosted separately (e.g. Render) — see CBL_STATS_URL in config.json.
# Short TTL cache since this reads live from a service that itself caches
# upstream cbl.ca calls; no need to hit it on every single card render.
_cbl_stats_player_index = []       # [{'id','name','team'}, ...]
_cbl_stats_index_loaded_at = 0
_CBL_STATS_INDEX_TTL = 300         # 5 min — player list barely changes mid-game

_cbl_stats_splits_cache = {}       # player_id -> (fetched_at, payload)
_CBL_STATS_SPLITS_TTL = 60         # 1 min — stats update as the game finalizes

def cbl_stats_available():
    return bool(CBL_STATS_URL)

def _cbl_stats_load_player_index():
    """Fetch/refresh the lightweight player search index from cbl-stats."""
    global _cbl_stats_player_index, _cbl_stats_index_loaded_at
    if not cbl_stats_available():
        return
    now = time.time()
    if _cbl_stats_player_index and (now - _cbl_stats_index_loaded_at) < _CBL_STATS_INDEX_TTL:
        return
    try:
        resp = http_requests.get(f"{CBL_STATS_URL}/api/players", timeout=10)
        if resp.ok:
            _cbl_stats_player_index = resp.json().get('players', [])
            _cbl_stats_index_loaded_at = now
            print(f'[cbl-stats] Loaded {len(_cbl_stats_player_index)} players from {CBL_STATS_URL}')
        else:
            print(f'[cbl-stats] Player index HTTP {resp.status_code}')
    except Exception as e:
        print(f'[cbl-stats] Player index EXCEPTION: {type(e).__name__}: {e}')

def cbl_stats_find_player_id(full_name):
    """Resolve a player's name to their cbl-stats player_id via the search index."""
    if not full_name or not cbl_stats_available():
        return None
    _cbl_stats_load_player_index()
    return season_row({cbl_feed.career_name(p.get('name')): p.get('id') for p in _cbl_stats_player_index}, full_name)

def cbl_stats_get_player(player_id):
    """Fetch season stats + platoon splits for one player from cbl-stats.
    Returns the raw JSON payload from /api/player/<id>, or None on failure.
    NOTE: this endpoint does not include RISP — that's only on the full HTML
    player page in cbl-stats (see its api_player() docstring), not the
    lightweight JSON API. Only vsLeft/vsRight (batting) and
    pitchingVsLeft/pitchingVsRight splits are available here.
    """
    if not player_id or not cbl_stats_available():
        return None
    now = time.time()
    hit = _cbl_stats_splits_cache.get(player_id)
    if hit and (now - hit[0]) < _CBL_STATS_SPLITS_TTL:
        return hit[1]
    try:
        resp = http_requests.get(f"{CBL_STATS_URL}/api/player/{player_id}", timeout=10)
        if resp.ok:
            data = resp.json()
            _cbl_stats_splits_cache[player_id] = (now, data)
            return data
        print(f'[cbl-stats] Player fetch HTTP {resp.status_code} for {player_id}')
    except Exception as e:
        print(f'[cbl-stats] Player fetch EXCEPTION: {type(e).__name__}: {e}')
    return None

def cbl_stats_get_player_by_name(full_name):
    """Convenience: name -> id -> full payload, in one call."""
    pid = cbl_stats_find_player_id(full_name)
    if not pid:
        return None
    return cbl_stats_get_player(pid)

# Career totals are the sum of every season the CBL has (2010 on). Totals from before that,
# or from the club's own records, can be uploaded once and are kept in career_history.json.
CAREER_HISTORY_PATH = os.path.join(BESIDE, 'career_history.json')
CAREER_FILE_COLUMNS = {
    'batting': {'career_games': 'G', 'career_ab': 'AB', 'career_runs': 'R', 'career_h': 'H', 'career_2b': '2B',
                'career_3b': '3B', 'career_hr': 'HR', 'career_rbi': 'RBI', 'career_sb': 'SB', 'career_seasons': 'Seasons'},
    'pitching': {'career_k': 'SO', 'career_p_games': 'G', 'career_gs': 'GS', 'career_w': 'W', 'career_l': 'L',
                 'career_bb': 'BB', 'career_h_allowed': 'H', 'career_er': 'ER', 'career_seasons': 'Seasons'}}
CAREER_REQUIRED = {'batting': ('AB', 'H', 'HR', 'RBI', 'SB'), 'pitching': ('IP', 'SO', 'ER')}

_career = {}            # 'batting'/'pitching' -> {plain name: career totals}
_career_seasons = {}     # 'batting'/'pitching' -> {plain name: {years: {year: totals}}}
_career_found = {}       # the same as the CBL has it, before deciding who is the same person
elsewhere = other_leagues.OtherLeagues(BESIDE)
_career_years = []      # the seasons those cover
_career_tried = {}      # kind -> time of the last failed attempt
_career_lock = threading.RLock()
_joining = threading.Lock()              # held only while an uploaded file and the CBL's seasons are put together, never for the network

def _num(value, kind=int):
    """A CSV cell as a number; 0 for blanks and text."""
    try:
        return kind(float(value or 0))
    except (TypeError, ValueError, OverflowError):
        return kind(0)

def load_career_history():
    return {kind: h for kind, h in (disk.read(CAREER_HISTORY_PATH) or {}).items() if isinstance(h, dict) and isinstance(h.get('players'), list) and isinstance(h.get('through'), int)}

def read_career_file(kind, text):
    """Players and totals from a career stats CSV. Title rows above the header are skipped."""
    rows = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
    start = next((i for i, r in enumerate(rows) if r and r[0].strip().lower().startswith('player')), None)
    if start is None:
        raise ValueError('That file has no header row starting with "Player"')
    header = [h.strip() for h in rows[start]]
    missing = [c for c in CAREER_REQUIRED[kind] if c not in header]
    if missing:
        raise ValueError(f'That does not look like a {kind} file. Missing columns: {", ".join(missing)}')
    players = []
    for row in rows[start + 1:]:
        cells = dict(zip(header, (c.strip() for c in row)))
        name = cells.get(header[0], '')
        if not name:
            continue
        players.append({'fullName': name, 'career_pos': cells.get('Pos', ''),
                        **{key: _num(cells.get(col)) for key, col in CAREER_FILE_COLUMNS[kind].items()},
                        'outs': cbl_feed.outs_from_ip(cells['IP']) if kind == 'pitching'
                                and re.fullmatch(r'\d+(\.\d*)?', cells.get('IP', '')) else 0})
    if not players:
        raise ValueError('That file has no players in it')
    return players

def build_career(kind, by_name, history):
    """Add up each player: the uploaded totals, then every CBL season after those."""
    keys = list(cbl_feed.CAREER_COLUMNS[kind])
    uploaded = {cbl_feed.career_name(p['fullName']): p for p in (history or {}).get('players', [])}
    through = (history or {}).get('through', 0)
    totals = {}
    for name in {**uploaded, **by_name}:
        old, league = uploaded.get(name), by_name.get(name, {})
        years = [t for year, t in league.get('years', {}).items() if not old or int(year) > through]
        parts = ([old] if old else []) + years
        career = {k: sum(p.get(k, 0) for p in parts) for k in keys}
        career['career_seasons'] = (old or {}).get('career_seasons', 0) + len(years)
        career['fullName'] = league.get('fullName') or old['fullName']
        outs = sum(p.get('outs', 0) for p in parts)
        if kind == 'batting':
            career['career_avg'] = career['career_h'] / career['career_ab'] if career['career_ab'] else 0.0
            career['career_pos'] = league.get('position') or (old or {}).get('career_pos', '')
        else:
            career['career_ip'] = cbl_feed.ip_from_outs(outs)
            career['career_era'] = f"{27 * career['career_er'] / outs:.2f}" if outs else '0.00'
            if any(p.get('games_unknown') for p in years):
                career['career_p_games'] = 0        # 0 is shown as unknown
        totals[name] = career
    return totals

def load_career(kind, retry=False):
    """Career totals for 'batting' or 'pitching', fetched once per run. {} if the CBL
    cannot be reached; tried again after half a minute. The first time, this waits for them."""
    if kind not in _career:
        with _career_lock:
            if kind not in _career and (retry or time.time() - _career_tried.get(kind, 0) > 30):
                read_career(kind)
    return _career.get(kind, {})

def join_careers(kind, history):
    _career_seasons[kind] = elsewhere.join(_career_found[kind], _num(season_year(SUPABASE_SEASON)))
    _career[kind] = build_career(kind, _career_seasons[kind], history.get(kind))

def read_career(kind):
    """Read every season from the CBL. The totals already here stay if it can't be reached."""
    global _career_years
    try:
        years, by_name = cbl_feed.career_by_year(kind)
        with _joining:                  # or a file uploaded just now would be lost under the one read here
            _career_found[kind] = by_name
            join_careers(kind, load_career_history())
        _career_years = years
        print(f'[Career] {kind}: {len(_career[kind])} players')
        return True
    except Exception as e:
        _career_tried[kind] = time.time()
        print(f'[Career] {type(e).__name__}: {e}')
        return False

def find_career(kind, name, retry=False):
    """A player's career totals, or None."""
    totals = load_career(kind, retry) if plain(name) else {}
    return career_with_first(kind, name, totals.get(cbl_feed.match_name(name, totals))) if plain(name) else None

def career_ready(kind, wait=0):
    """Whether totals are loaded. If not, starts loading them without making scoring wait."""
    if kind not in _career:
        with _loading_lock:
            loading = _loading.get(('career', kind))
            if not (loading and loading.is_alive()) and time.time() - _career_tried.get(kind, 0) > 30:
                loading = _loading['career', kind] = _started(lambda: load_career(kind))
        if wait and loading:
            loading.join(wait)
    return kind in _career


def _after_this_play(check):
    """Look for milestones once the press that earned them is finished, so it never waits for that."""
    def _run():
        with changing_game():
            check()
        autosave()
    threading.Thread(target=_run, daemon=True).start()

def check_pitcher_milestones(pitcher, delta_k=1):
    """Load career stats for pitcher if needed and check K milestones."""
    if is_held(pitcher):
        return
    def _run(p=pitcher, dk=delta_k):
        if not p.get('career_k_loaded') and p.get('name') and career_ready('pitching'):
            p.update(find_career('pitching', p['name']) or {})
            p['career_k_loaded'] = True
        game_k   = p.get('strikeouts', 0)
        career_k = (p.get('career_k', 0) or 0) + game_k
        season_k = (p.get('season_k', 0) or 0) + game_k
        for i in range(dk):
            check_milestone(p, 'career_k', career_k - dk + i + 1)
            check_milestone(p, 'season_k', season_k - dk + i + 1)
        check_franchise_record(p, 'Pitching Strikeouts', season_k, dk)
    _after_this_play(_run)


# ── Milestone thresholds ─────────────────────────────────────────────────────
# stat_key is the running total (career or season, plus today): (thresholds, label)
MILESTONE_THRESHOLDS = {
    'career_k':   (list(range(25, 1001, 25)),
                   "Career Strikeout #{n}"),
    'season_k':   (list(range(10, 201, 10)),
                   "{n} Strikeout this Season"),
    'career_hr':  (list(range(50, 501, 25)),
                   "Career Home Run #{n}"),
    'career_rbi': (list(range(50, 1001, 25)),
                   "Career RBI #{n}"),
    'career_sb':  (list(range(25, 301, 25)),
                   "Career Stolen Base #{n}"),
    'career_h':   (list(range(100, 1001, 100)),
                   "Career Hit #{n}"),
    'season_hr':  (list(range(5, 61, 5)),
                   "{n} Home Run this Season"),
    'season_rbi': (list(range(5, 121, 5)),
                   "{n} RBI this Season"),
    'season_sb':  (list(range(1, 51, 1)),   # every stolen base
                   "{n} Stolen Base this Season"),
}

def ordinal(n):
    """Return ordinal string for n: 1st, 2nd, 3rd, 4th..."""
    n = int(n)
    if 11 <= (n % 100) <= 13:
        return f'{n}th'
    return f'{n}{["th","st","nd","rd","th","th","th","th","th","th"][n % 10]}'

# What the scorebug calls each one
MILESTONE_WORDS = {'k': 'Strikeouts', 'hr': 'Home Runs', 'rbi': 'RBI', 'sb': 'Stolen Bases', 'h': 'Hits'}
# The few worth putting on air: every so many. Anything smaller only shows on the scoreboard page.
BIG_MILESTONES = {'career_hr': 25, 'career_rbi': 100, 'career_h': 100, 'career_sb': 50, 'career_k': 100,
                  'season_hr': 10, 'season_rbi': 50, 'season_sb': 20, 'season_k': 50}

def side_of(player):
    """The side a player in this game is on."""
    for side in ('away', 'home'):
        team = game_state[side]
        if any(p is player for p in [*team['lineup'], *team.get('substituted_players', []), *team['pitchers']]):
            return side
    return 'away' if game_state['top_inning'] else 'home'

# A milestone only plays once the operator says so. The answers are kept apart from the game, so undoing a later play doesn't ask again.
ASK_SECONDS = 600              # give up asking after this long
_answers = {}                  # when each milestone happened: when it was told to play, or 0 for skipped

def milestone_waiting():
    """The milestone waiting to be told to play or skip, or None."""
    m = game_state.get('last_milestone') or {}
    at = m.get('at') or 0
    if not m.get('plays') or at in _answers or time.time() - at > ASK_SECONDS or not slabs.bug()['milestones']:
        return None
    return {'at': at, 'text': m['display'], 'record': bool(m.get('is_record')), 'on': slabs.bug()['on']}

def set_milestone(milestone):
    """The newest one is kept. When one play brings several, a franchise record beats a career one, which beats a season one."""
    rank = lambda m: 2 if m.get('is_record') else 1 if str(m.get('stat_key')).startswith('career_') else 0
    last = game_state.get('last_milestone') or {}
    milestone['at'] = time.time()
    if milestone['at'] - (last.get('at') or 0) < 2 and rank(last) > rank(milestone):
        return
    if milestone_waiting() and not milestone['plays']:
        return                              # a small one doesn't push out one that is still waiting for an answer
    game_state['last_milestone'] = milestone

def check_milestone(player, stat_key, new_total):
    """Check if new_total crosses a milestone threshold for stat_key.
    If so, populate game_state['last_milestone'] and return the milestone dict.
    player is the lineup dict for the batter.
    """
    thresholds, label_template = MILESTONE_THRESHOLDS.get(stat_key, ([], ''))
    if not thresholds:
        return None

    for t in thresholds:
        # Crossed = was below threshold before this event, now at or above
        prev_total = new_total - 1  # each check is called once per unit earned
        if prev_total < t <= new_total:
            player_name = player.get('name', '')
            # "Career Hit #100" but "5th Home Run this Season"
            label = label_template.replace('#{n}', f'#{t}').replace('{n}', ordinal(t))
            milestone = {
                'player_name':   player_name,
                'player_number': player.get('number', ''),
                'stat_key':      stat_key,
                'milestone':     t,
                'label':         label,
                'display':       f"{player_name} - {label}",
                'team':          side_of(player),
                'plays':         t % BIG_MILESTONES[stat_key] == 0,
            }
            set_milestone(milestone)
            print(f'[Milestone] {milestone["display"]}')
            return milestone
    return None


def check_milestones_for_player(player, delta_hr=0, delta_rbi=0, delta_sb=0, delta_h=0, delta_r=0):
    """Compute running totals for a player and check all relevant milestones.
    delta_* is the amount just earned this play (1 for each HR/RBI/SB/H/R).
    Career stats are pulled from the player object (career_* keys) if present,
    otherwise fetched in a background thread and cached back onto the player.
    Game totals come from game_stats and rbi/sb fields.
    """
    if is_held(player):
        return
    def _run(p=player, dhr=delta_hr, drbi=delta_rbi, dsb=delta_sb, dh=delta_h, dr=delta_r):
        # Ensure career stats are loaded
        if not p.get('career_loaded') and p.get('name') and career_ready('batting'):
            p.update(find_career('batting', p['name']) or {})
            p['career_loaded'] = True  # mark even if not found

        gs = p.get('game_stats', {})

        if dhr:
            total_hr  = (p.get('career_hr',  0) or 0) + gs.get('HR', 0)
            season_hr = (p.get('season_hr',  0) or 0) + gs.get('HR', 0)
            for i in range(dhr):
                check_milestone(p, 'career_hr',  total_hr  - dhr + i + 1)
                check_milestone(p, 'season_hr',  season_hr - dhr + i + 1)
            check_franchise_record(p, 'HR', season_hr, dhr)

        if drbi:
            total_rbi  = (p.get('career_rbi', 0) or 0) + p.get('rbi', 0)
            season_rbi = (p.get('season_rbi', 0) or 0) + p.get('rbi', 0)
            for i in range(drbi):
                check_milestone(p, 'career_rbi', total_rbi  - drbi + i + 1)
                check_milestone(p, 'season_rbi', season_rbi - drbi + i + 1)
            check_franchise_record(p, 'RBI', season_rbi, drbi)

        if dsb:
            total_sb  = (p.get('career_sb',  0) or 0) + p.get('sb', 0)
            season_sb = (p.get('season_sb',  0) or 0) + p.get('sb', 0)
            for i in range(dsb):
                check_milestone(p, 'career_sb',  total_sb  - dsb + i + 1)
                check_milestone(p, 'season_sb',  season_sb - dsb + i + 1)
            check_franchise_record(p, 'SB', season_sb, dsb)

        if dh:
            total_h  = (p.get('career_h', 0) or 0) + p.get('hits', 0)
            season_h = (p.get('season_h', 0) or 0) + p.get('hits', 0)
            for i in range(dh):
                check_milestone(p, 'career_h', total_h - dh + i + 1)
            check_franchise_record(p, 'Hits', season_h, dh)

        if dr:
            season_r = (p.get('season_r', 0) or 0) + p.get('runs', 0)
            check_franchise_record(p, 'Runs', season_r, dr)

    _after_this_play(_run)


# ── Single-Season Franchise Records ───────────────────────────────────────────
# The Chatham-Kent Barnstormers' own records, and nobody else's: no other club's
# are known, so no other club's players are checked. When a player's SEASON total passes (not ties) the
# existing mark, a one-time "New Franchise Record" milestone fires through the
# same overlay as the regular HR/RBI/SB milestones.
#
# Update these numbers here as records fall — there is no in-app editor for
# them on purpose, since a franchise record should only ever move by deliberate
# edit, never by accident from the UI.
FRANCHISE_RECORDS = {
    'Hits':                 {'holder': 'Evan Morrison',    'value': 65, 'label': 'Single-Season Hits'},
    'Runs':                 {'holder': 'Seth Strong',      'value': 40, 'label': 'Single-Season Runs'},
    'HR':                   {'holder': 'Seth Strong',      'value': 16, 'label': 'Single-Season Home Runs'},
    'RBI':                  {'holder': 'Yushin Ohta',      'value': 47, 'label': 'Single-Season RBI'},
    'SB':                   {'holder': 'Evan Morrison',    'value': 12, 'label': 'Single-Season Stolen Bases'},
    'Pitching Wins':        {'holder': 'Mizuki Akatsuka',  'value': 6,  'label': 'Single-Season Pitching Wins'},
    'Pitching Strikeouts':  {'holder': 'Mizuki Akatsuka',  'value': 87, 'label': 'Single-Season Strikeouts'},
    'Saves':                {'holder': 'Garret Day',       'value': 6,  'label': 'Single-Season Saves'},
}

RECORDS_CLUB = 'CHATHAMKENTBARNSTORMERS'

# Players who have already broken a given record this run of the app, so the
# milestone only fires once even though their total keeps climbing afterward.
_franchise_records_broken = set()

def check_franchise_record(player_or_pitcher, stat_key, new_total, gained=0):
    """Fire a one-time franchise-record milestone if new_total strictly
    exceeds the current record. gained is how many came on this play: only
    the play that passes the record counts, not the ones after it in later
    games. Only the club that holds the records can break them, on its own broadcast.
    """
    record = FRANCHISE_RECORDS.get(stat_key)
    if not record or gained and new_total - gained > record['value']:
        return None
    side = side_of(player_or_pitcher)
    ours, club = (_match_team(n, CBL_TEAM_NAMES) or _norm_team_id(n) for n in (club_name(), game_state[side]['name']))
    if not ours == club == RECORDS_CLUB:
        return None

    name = player_or_pitcher.get('name', '').strip()
    if not name:
        return None

    broken_key = (stat_key, name)
    if broken_key in _franchise_records_broken:
        return None  # already celebrated this season/session

    if name == record['holder'] and not gained:
        return None  # just loading the holder's own total isn't a new record; passing it on a play is

    if new_total <= record['value']:
        return None  # hasn't passed it yet

    _franchise_records_broken.add(broken_key)

    milestone = {
        'player_name':   name,
        'player_number': player_or_pitcher.get('number', ''),
        'stat_key':      f'record_{stat_key}',
        'milestone':     new_total,
        'label':         f"NEW FRANCHISE RECORD — {record['label']}",
        'display':       f"{name} - NEW FRANCHISE RECORD: {record['label']} ({new_total}, passing {record['holder']}'s {record['value']})",
        'team':          side,
        'is_record':     True,
        'plays':         bool(gained),
        'record_label':  record['label'],
        'previous_holder': record['holder'],
        'previous_value':  record['value'],
    }
    set_milestone(milestone)
    print(f'[FRANCHISE RECORD] {milestone["display"]}')
    return milestone

def check_pitcher_franchise_records(pitcher):
    """Check a pitcher's current season Wins/Strikeouts/Saves (from the CBL
    API merge) against franchise records. Call this whenever season pitching
    stats are freshly loaded for the active pitcher — there's no in-game
    'credit the win' action, so this can't hook off a scoring event.
    """
    name = pitcher.get('name', '').strip()
    if not name:
        return
    if pitcher.get('season_w') is not None:
        check_franchise_record(pitcher, 'Pitching Wins', pitcher.get('season_w', 0) or 0)
    if pitcher.get('season_k') is not None:
        game_k = pitcher.get('strikeouts', 0) or 0
        check_franchise_record(pitcher, 'Pitching Strikeouts', (pitcher.get('season_k', 0) or 0) + game_k)
    if pitcher.get('season_saves') is not None:
        check_franchise_record(pitcher, 'Saves', pitcher.get('season_saves', 0) or 0)


# Saved teams + uploaded assets live next to config.json
team_library = TeamLibrary(os.path.join(BESIDE, 'team_library'))
slabs = graphics.Presets(os.path.join(BESIDE, 'graphics.json'))
running_order = rundown.Rundown(os.path.join(BESIDE, 'rundown.json'))
sponsors = Sponsors(os.path.join(BESIDE, 'sponsors'))
sponsor_time = airtime.Airtime(os.path.join(BESIDE, 'sponsor_report'))
headshots = Headshots(os.path.join(BESIDE, 'headshots'))

# ── Game Line Mode: 'full' includes RBI/Runs, 'simple' is hits only ───────────
game_line_mode = 'full'

# ── VMix Configuration ────────────────────────────────────────────────────────
def _command_lines(value):
    """Commands are kept as a list; accept pasted text with one per line too."""
    lines = value.splitlines() if isinstance(value, str) else value if isinstance(value, list) else []
    return [str(l).strip() for l in lines if str(l).strip()]

# Setting -> (its name here, the usual number, what the operator calls it)
VMIX_NUMBERS = {'vmix_port': ('port', 8088, 'vMix port'),
                'vmix_strikeout_input': ('strikeout_input', 22, 'strikeout input'), 'vmix_strikeout_channel': ('strikeout_overlay_channel', 3, 'strikeout overlay'),
                'vmix_foul_input': ('foul_input', 23, 'foul ball input'), 'vmix_foul_channel': ('foul_overlay_channel', 3, 'foul ball overlay'),
                'vmix_homerun_home_input': ('homerun_home_input', 20, 'home team home run input'), 'vmix_homerun_away_input': ('homerun_away_input', 21, 'away team home run input'),
                'vmix_homerun_channel': ('homerun_overlay_channel', 3, 'home run overlay')}
vmix_config = {'single_line_commands': [], 'full_layout_commands': [], 'host': '127.0.0.1', **{name: usual for name, usual, _ in VMIX_NUMBERS.values()},
               'scorebug_input': 'Scorebug', 'enabled': _cfg.get('vmix_enabled', True) is not False}

def read_vmix_settings(cfg):
    """Whatever is missing or blank stays as it is."""
    program = 'obs' if setting(cfg, 'program') == 'obs' else 'vmix'
    if program != vmix_config.get('program'):               # nothing is sent to vMix by a scoreboard that is used with OBS
        vmix_config.update(program=program, enabled=program == 'vmix' and cfg.get('vmix_enabled', True) is not False)
    vmix_config.update({name: whole_setting(cfg, key, vmix_config[name]) for key, (name, _, _) in VMIX_NUMBERS.items()},
                       # Sent when the batter graphic switches layout (Settings > Single line)
                       single_line_commands=_command_lines(cfg.get('vmix_single_line_commands')), full_layout_commands=_command_lines(cfg.get('vmix_full_layout_commands')),
                       host=setting(cfg, 'vmix_host', vmix_config['host']), scorebug_input=setting(cfg, 'vmix_scorebug_input', vmix_config['scorebug_input']))

read_vmix_settings(_cfg)

vmix_link = {'ok': None, 'error': '', 'seen': False}      # ok is None until the first check. seen is whether it has answered since this started

_stream = {'start': 0, 'on': None}         # when the stream began, and whether vMix said it was streaming at the last check

def stream_started(at):
    """Times in the highlight log are counted from here. Undo must not take it back, so the earlier states get it too."""
    _stream['start'] = at
    for state in (game_state, *undo_history):
        state['stream_start'] = at

def watch_stream(reply):
    """vMix says whether it is streaming. The moment that turns on is the start of the stream."""
    found = re.search(r'<streaming\b[^>]*>\s*(true|false)', reply, re.I)
    on = found[1].lower() == 'true' if found else None
    if on and _stream['on'] is False:
        stream_started(time.time())
    if on is not None:
        _stream['on'] = on

def check_vmix():
    """See whether vMix is answering at the address in Settings."""
    try:
        resp = http_requests.get(f"http://{vmix_config['host']}:{vmix_config['port']}/api/", timeout=2)
        error = '' if resp.ok else ('vMix is asking for a password' if resp.status_code == 401
                                    else f'vMix answered with error {resp.status_code}')
        if resp.ok:
            watch_stream(resp.text)
    except Exception:
        error = 'vMix is closed, its Web Controller is off, or the address is wrong'
    vmix_link.update(ok=not error, error=error, seen=vmix_link['seen'] or not error)

def _watch_vmix():
    while True:
        if vmix_config['enabled']:
            check_vmix()
        time.sleep(5)

def _vmix_send(label, *queries):
    """Send commands in the background, so scoring never waits on vMix."""
    if not vmix_config['enabled']:
        return
    def _fire():
        try:
            for query in queries:
                http_requests.get(f"http://{vmix_config['host']}:{vmix_config['port']}/api/?Function={query}", timeout=2)
        except Exception as e:
            print(f"[VMix] {label} trigger failed: {e}")
    threading.Thread(target=_fire, daemon=True).start()

def _vmix_name(key):
    """An input's name from Settings, safe to put in a web address."""
    return quote(str(vmix_config[key]), safe='')

def trigger_vmix_strikeout():
    _vmix_send('Strikeout', f"OverlayInput{vmix_config['strikeout_overlay_channel']}&Input={_vmix_name('strikeout_input')}")

def trigger_vmix_foul():
    _vmix_send('Foul', f"OverlayInput{vmix_config['foul_overlay_channel']}&Input={_vmix_name('foul_input')}")

def trigger_vmix_homerun(side):
    """Fire the home run overlay for 'home' or 'away'."""
    _vmix_send('Home run', f"OverlayInput{vmix_config['homerun_overlay_channel']}&Input={_vmix_name(f'homerun_{side}_input')}")

def trigger_vmix_bases():
    """Show or hide each base on the scorebug to match the game."""
    _vmix_send('Base', *(
        f"SetImageVisible{'On' if game_state['bases'].get(base) else 'Off'}"
        f"&Input={_vmix_name('scorebug_input')}&SelectedName={title}.Source"
        for base, title in (('first', '1stBase'), ('second', '2ndBase'), ('third', '3rdBase'))))

RESULT_KEYS = ('1B', '2B', '3B', 'HR', 'BB', 'K', 'GO', 'FO', 'GIDP', 'HBP', 'SAC', 'FC', 'ROE', 'SB')

def empty_game_stats():
    return dict.fromkeys(RESULT_KEYS, 0)

def empty_bases():
    return {'first': None, 'second': None, 'third': None}

def batting_team():
    return game_state['away' if game_state['top_inning'] else 'home']

def fielding_team():
    return game_state['home' if game_state['top_inning'] else 'away']

def active_pitcher():
    """Whoever is pitching right now, or None."""
    team = fielding_team()
    return team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else None

def last_name(name):
    return split_name(name)[1]

# Directory for saved games
GAMES_DIR = os.path.join(BESIDE, 'saved_games')
os.makedirs(GAMES_DIR, exist_ok=True)

# Game state
game_state = {
    'game_id': str(uuid.uuid4())[:8],
    'game_date': datetime.now().strftime('%Y-%m-%d'),
    'home': {
        'name': 'Home',
        'abbr': 'HOM',
        'score': {'R': 0, 'H': 0, 'E': 0},
        'inning_runs': [],
        'lineup': [],
        'pitchers': [],
        'current_batter_index': 0,
        'current_pitcher_index': 0,
        'substituted_players': []
    },
    'away': {
        'name': 'Away',
        'abbr': 'AWY',
        'score': {'R': 0, 'H': 0, 'E': 0},
        'inning_runs': [],
        'lineup': [],
        'pitchers': [],
        'current_batter_index': 0,
        'current_pitcher_index': 0,
        'substituted_players': []
    },
    'inning': 1,
    'top_inning': True,
    'outs': 0,
    'balls': 0,
    'strikes': 0,
    'bases': {'first': None, 'second': None, 'third': None},
    'game_final': False,
    'last_homerun': {
        'type': '',
        'batter_name': '',
        'batter_number': '',
        'season_hr': 0,
        'team': ''
    },
    # Filled in on the Game Setup page
    'setup': {
        'complete': False,
        'innings': 9,
        'first_pitch': '',
        'playoff': 'auto',
        'umpires': {'home': '', 'first': '', 'second': '', 'third': ''},
        'broadcasters': [{'name': '', 'role': 'Play-by-Play'}, {'name': '', 'role': 'Colour Commentary'}],
    },
    'batter_done': False,        # the batter has a result and the next one is not up yet
    'batter_leads_off': False,   # a runner made the third out with this batter still up
    'last_play': None,           # {'batter': lineup index, 'result': 'GO'}: who gets the RBI if a runner then scores
    'record': {},                # who was pitching for each side when the lead last changed hands
    'put_on_by': {},             # {runner: the pitcher who let them on}
    'placed': '',                # the runner this half inning started with, in extra innings, until they have reached base by themselves
    'walk_to': {},               # {'name': the pitcher a walk goes to, when it isn't the one on the mound}
    'last_foul': {},             # {'at', 'side'} of the last one the scorebug played
    'last_extra': {},            # {'at', 'side', 'kind'} of the last walk or double play, for a look that has an animation for it
    'fouled': False,             # it has played for this batter
    'strikeout_to': {},          # {'sub': place in substituted_players of a batter who left with two strikes}
    'last_half': None,           # the half that ended last, and who leads off this one
    'first_game': {},            # everyone's line from the first game of a doubleheader
    'walk_off': False,           # the winning run is in, and the game ends once the wait is over
    'last_milestone': {
        'player_name': '',
        'player_number': '',
        'stat_key': '',
        'milestone': 0,
        'label': '',
        'display': '',
        'team': ''
    },
}

NEW_GAME = copy.deepcopy(game_state)

# Initialize lineup with 9 slots
def init_player():
    return {
        'name': '', 'number': '', 'position': '',
        # Today
        'at_bats': 0, 'plate_appearances': 0, 'hits': 0, 'rbi': 0, 'runs': 0, 'sb': 0,
        'game_stats': empty_game_stats(), 'at_bat_log': [],
        # Season before today
        'season_hr': 0, 'season_avg': '', 'season_ops': '', 'season_rbi': 0, 'season_obp': '',
        'season_ab': 0, 'season_h': 0, 'season_2b': 0, 'season_3b': 0, 'season_bb': 0,
        'season_hbp': 0, 'season_gp': 0, 'season_sb': 0,
        # Career before today
        'career_hr': 0, 'career_rbi': 0, 'career_sb': 0, 'career_h': 0, 'career_ab': 0,
        'career_games': 0, 'career_loaded': False,
    }

def init_lineup():
    return [init_player() for _ in range(9)]

def init_pitcher():
    return {
        'name': '',
        'number': '',
        'pitch_count': 0,
        'strikes': 0,
        'balls': 0,
        'outs_recorded': 0,
        'strikeouts': 0,
        'walks': 0,
        'hits_allowed': 0,
        'runs_allowed': 0,
        'season_k': 0,          # season K before today
        'career_k': 0,          # career K before today
        'career_k_loaded': False,
    }

game_state['away']['lineup'] = init_lineup()
game_state['home']['lineup'] = init_lineup()


# Undo history
undo_history = []
max_undo_history = 30

def save_state_to_history():
    """Save current game state to undo history"""
    with changing_game():
        state_copy = copy.deepcopy(game_state)
    undo_history.append(state_copy)
    if len(undo_history) > max_undo_history:
        undo_history.pop(0)  # Remove oldest state
    if has_request_context():
        this_request.before = state_copy

# ============================================================================
# AUTO-SAVE
# The game is written to disk after every change. If the app stops before the game
# is final, the next start offers it back and nothing is lost.
# ============================================================================
AUTOSAVE_PATH   = os.path.join(GAMES_DIR, 'current_game')
UNFINISHED_PATH = os.path.join(GAMES_DIR, 'unfinished_game')    # waiting for "Resume?"
_autosave_lock = threading.Lock()
_autosave_turns = itertools.count(1)
_autosaved = (0, None)          # the turn it was, and the game as saved
autosave_error = ''
unfinished_game = None

def autosave():
    """Write the current game to disk if anything changed. Never raises."""
    global _autosaved, autosave_error
    try:
        with changing_game():
            if is_practice() or not (setup_state()['complete'] or _game_started()):
                return
            turn = next(_autosave_turns)
            data = {'game': copy.deepcopy(game_state), 'game_line_mode': game_line_mode,
                    'live': {k: live_status[k] for k in ('enabled', 'game_id', 'label', 'team_hits')}}
        with _autosave_lock:
            if turn < _autosaved[0] or data == _autosaved[1] and not autosave_error:
                return                      # a newer one got here first, or nothing changed
            disk.write(AUTOSAVE_PATH, {**data, 'saved_at': datetime.now().isoformat()})
            _autosaved, autosave_error = (turn, data), ''
    except Exception as e:
        autosave_error = f'{type(e).__name__}: {e}'
        print(f'[Auto-save] {autosave_error}')

class _OnlyNews(logging.Filter):
    """The pages and vMix ask several times a second, which would bury everything else in the window.
    It lists pages being opened, buttons being pressed and anything that went wrong."""
    def filter(self, record):
        return not re.search(r'"(\x1b\[\d+m)?GET /(?![\w-]*(\?\S*)? )\S* HTTP/[\d.]+(\x1b\[0m)?" (200|206|304) ', record.getMessage())

logging.getLogger('werkzeug').addFilter(_OnlyNews())

@app.after_request
def autosave_after_change(response):
    if request.method != 'GET':
        autosave()
    return response

def mended(state):
    """A saved game with whatever is missing or damaged put back to how it starts. Raises ValueError for a file that isn't a game."""
    if not isinstance(state, dict) or not all(isinstance(state.get(side), dict) for side in ('away', 'home')):
        raise ValueError('That file is not a saved game')
    def fits(value, usual):
        """Whether a saved value is the kind of thing that belongs there. Text can be a number, such as a jersey's."""
        kind = {bool: bool, int: (int, float), str: (str, int, float)}.get(type(usual), type(usual))
        return usual is None or isinstance(value, kind) and (isinstance(usual, bool) or not isinstance(value, bool))
    def filled(usual, saved):
        saved = saved if isinstance(saved, dict) else {}
        return {**copy.deepcopy(usual), **{k: _num(v) if isinstance(v, float) and type(usual.get(k)) is int else v
                                           for k, v in saved.items() if fits(v, usual.get(k))}}
    def player(usual, saved):
        p = filled(usual, saved)
        if 'game_stats' in usual:
            p['game_stats'] = {**empty_game_stats(), **{k: _num(n) for k, n in p['game_stats'].items()}}
        return p
    game = filled({**NEW_GAME, 'setup': {'complete': True}}, state)
    for side in ('away', 'home'):
        team = game[side] = filled(NEW_GAME[side], state[side])
        team['score'] = filled(NEW_GAME[side]['score'], team['score'])
        for people_in, usual in (('lineup', init_player()), ('substituted_players', init_player()), ('pitchers', init_pitcher())):
            team[people_in] = [player(usual, p) for p in team[people_in] if isinstance(p, dict)]
        team['lineup'] = (team['lineup'] + init_lineup())[:max(9, len(team['lineup']))]
        team['inning_runs'] = [_num(n) for n in team['inning_runs']]
        team['current_batter_index'] %= 9
        if not 0 <= team['current_pitcher_index'] < len(team['pitchers']):
            team['current_pitcher_index'] = max(0, len(team['pitchers']) - 1)
    for key, least, most in (('inning', 1, 99), ('outs', 0, 3), ('balls', 0, 3), ('strikes', 0, 2)):
        game[key] = min(max(game[key], least), most)
    game['bases'] = {base: game['bases'].get(base) or None for base in empty_bases()}
    return game

def read_game(path):
    """A game kept for "Resume?", or None. A damaged one is set aside, not lost."""
    saved = disk.read(path)
    try:
        return saved and {**saved, 'game': mended(saved.get('game')), 'saved_at': str(saved.get('saved_at') or '')}
    except ValueError:
        disk.put_aside(path)
        return None

def keep_first_game(first):
    """Hold on to the first game of a doubleheader for the second, on disk too in case the PC restarts in between."""
    if first:
        disk.write(FIRST_GAME_PATH, first)
    else:
        first = disk.read(FIRST_GAME_PATH) or {}
    game_state['first_game'] = first if first.get('day') == datetime.now().strftime('%Y-%m-%d') else {}

def find_unfinished_game():
    """On startup: pick up a game that was cut off before it was final."""
    global unfinished_game
    try:
        safely('The first game', lambda: keep_first_game({}))
        latest, waiting = read_game(AUTOSAVE_PATH), read_game(UNFINISHED_PATH)
        if latest:
            if waiting:                                 # never answered; keep it in the Load Game list
                write_saved_game(waiting['game'])
            disk.swap_in(AUTOSAVE_PATH, UNFINISHED_PATH)
            waiting = latest
        if waiting and waiting['game'].get('game_final'):
            keep_first_game(note_first_game(waiting['game']))
            os.remove(UNFINISHED_PATH)
        else:
            unfinished_game = waiting
    except Exception as e:
        print(f'[Auto-save] Could not read the last game: {type(e).__name__}: {e}')

def unfinished_summary():
    if not unfinished_game:
        return None
    g = unfinished_game['game']
    return {'away': g['away']['name'], 'home': g['home']['name'],
            'away_score': g['away']['score']['R'], 'home_score': g['home']['score']['R'],
            'inning': g['inning'], 'top_inning': g['top_inning'], 'outs': g['outs'],
            'saved_at': unfinished_game['saved_at']}

def write_saved_game(state, prefix='game'):
    """Add a game to the Load Game list. Returns the file name."""
    name = f"{prefix}_{state.get('game_id', '')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    disk.write(os.path.join(GAMES_DIR, name), {**state, 'saved_at': datetime.now().isoformat()})
    return name

def keep_unfinished():
    """Before the game on screen is replaced, keep a copy if it was under way."""
    if _game_started() and not game_state.get('game_final') and not is_practice():
        try:
            write_saved_game(copy.deepcopy(game_state))
        except Exception as e:
            print(f'[Auto-save] Could not keep the old game: {type(e).__name__}: {e}')

def is_practice():
    return bool(game_state.get('practice'))

def restore_game(state):
    """Put a saved game on screen. Raises ValueError if it isn't one."""
    state = mended(state)
    state.pop('saved_at', None)
    live_disconnect()
    with changing_game():
        game_state.update(state)
        for key in set(game_state) - set(state):
            del game_state[key]
        undo_history.clear()
    team_library.dress(setup_state().get('looks') or {})
    trigger_vmix_bases()
    resume_advance()
    _new_game.set()

@app.route('/api/resume', methods=['POST'])
def resume_game():
    """Answer to "Resume game?". A game that is not resumed goes to the Load Game list."""
    global unfinished_game, game_line_mode
    saved = unfinished_game
    if not saved:
        return jsonify({'success': False, 'error': 'There is no game to resume'})
    if (request.json or {}).get('resume'):
        end_practice()
        keep_unfinished()
        restore_game(saved['game'])
        game_line_mode = 'simple' if saved.get('game_line_mode') == 'simple' else 'full'
        live = saved['live'] if isinstance(saved.get('live'), dict) else {}
        if live.get('enabled') and live.get('game_id'):
            start_live(live['game_id'], live.get('label'))
            live_status['team_hits'] = bool(live.get('team_hits'))
        autosave()
    else:
        try:
            write_saved_game(saved['game'])
        except Exception as e:
            return jsonify({'success': False, 'error': f'The game could not be saved: {e}'})
    unfinished_game = None
    try:
        os.remove(UNFINISHED_PATH)
    except OSError:
        pass
    return jsonify({'success': True})

@app.route('/')
def index():
    """Serve the main HTML interface, or redirect to setup if not configured."""
    cfg = load_config()
    if not setting(cfg, 'team_name'):
        return redirect('/setup')
    return html_page('index.html')

@app.route('/stats')
def stats_page():
    """The commentators' stats screen. It only shows things; it can't change the game."""
    return html_page('stats.html')

def html_page(name):
    # Look next to the exe/script first (the documented way teams ship it),
    # then in the PyInstaller bundle in case the page was packed inside the exe.
    candidates = [name]
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.join(getattr(sys, '_MEIPASS', ''), name))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), name))
    for path in candidates:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return f.read()
        except OSError:
            continue
    return f"""
        <h1>Setup Required</h1>
        <p>Please place {name} in the same directory as baseball_scoreboard.py</p>
"""

@app.route('/help')
def help_page():
    """The instruction manual. It comes with the scoreboard, so it opens without internet."""
    return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'manual.pdf'), mimetype='application/pdf',
                     download_name='CBL Scoreboard Manual.pdf')

@app.route('/setup')
def setup_page():
    """Whose broadcast this is and how it looks. It opens by itself the first time, and from Settings after that."""
    return html_page('setup.html')

@app.route('/api/setup')
def setup_state_now():
    cfg = load_config()
    people.stadium('')
    if not _team_assets_loaded:             # the first time, the logos and ballparks are still on their way
        loading = _in_background('assets', _load_team_assets)
        if loading:
            loading.join(4)
    def team(name, abbr, tid):
        own = brand.made_for(tid)[1]
        return {'id': tid, 'name': name, 'abbr': abbr, 'colour': on_air_colour(name), 'logo': get_team_assets(name)['logo'], 'network': own.get('network') or f'{split_team(name)[1]} TV',
                'has_logo': bool(brand.usual_logo(tid)), 'tickets': own.get('tickets', ''), 'ballpark': people.stadium(name)[0] or own.get('ballpark', ''), 'city': usual_city(name), 'look': brand.suits(tid)}
    return jsonify({
        'teams': [team(name, abbr, tid) for tid, (name, abbr) in CBL_TEAM_NAMES.items()], 'cities': list(weather.CITIES),
        'looks': [{'id': k, 'name': v.get('name') or k, 'about': v.get('about', ''), 'place': v.get('place', '')} for k, v in brand.looks(again=True).items()],
        'team': club_id() if setting(cfg, 'team_name') else '', 'look': brand.chosen(cfg.get('look')), 'logo': broadcast_logo({'logo_light': _uploaded_logo(cfg, light=True)}, light=True), 'own_logo': broadcast_logo({'logo_light': brand.usual_logo(club_id(), light=True)}, light=True), 'league_logo': '/brand/league', 'league_look': brand.suits(''),
        'first': not setting(cfg, 'team_name'), 'lost': os.path.exists(CONFIG_PATH + '.unreadable') and not setting(cfg, 'team_name'),
        'reader': photo_reader_ready(), 'password': bool(cfg.get('report_email_password')),
        'program': setting(cfg, 'program') or ('vmix' if setting(cfg, 'team_name') else ''),
        'values': {k: setting(cfg, k, usual) for k, usual in SETUP_FIELDS.items()}})

SETUP_FIELDS = {'team_name': '', 'home_team_abbrev': '', 'network_name': '', 'ticket_link': '', 'social_handle': '', 'ballpark': '', 'weather_city': '', 'bug_place': '',
                'vmix_host': '127.0.0.1', 'vmix_port': '8088', 'report_folder': '', 'report_email_from': '', 'report_email_to': ''}

def _uploaded_logo(cfg, light=False):
    """light: for a white plate, where an all-white logo has a navy copy."""
    path = os.path.join(BRANDING, os.path.basename(setting(cfg, 'network_logo') or 'none'))
    if light and os.path.isfile(path) and os.path.isfile(brand.dark_name(path)):
        return brand.dark_name(path)
    return path if os.path.isfile(path) else ''

@app.route('/api/setup/logo', methods=['POST', 'DELETE'])
def setup_logo():
    """The broadcast's own logo. Taking it off goes back to the one that comes with the team's look, if there is one."""
    old, name, warning = _uploaded_logo(load_config()), '', ''
    try:
        if request.method == 'POST':
            upload = request.files.get('file')
            if not upload:
                raise ValueError('Choose a picture first')
            name, warning = brand.save_logo(BRANDING, upload.read())
        save_config({'network_logo': name})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)})
    except OSError as e:
        return jsonify({'success': False, 'error': f'The logo could not be saved: {e}'})
    if old:
        with contextlib.suppress(OSError):
            os.remove(old)
        with contextlib.suppress(OSError):
            os.remove(brand.dark_name(old))
    return jsonify({'success': True, 'logo': broadcast_logo({'logo_light': _uploaded_logo(load_config(), light=True)}, light=True), 'warning': warning})

@app.route('/api/config', methods=['GET'])
def get_config():
    """Return current config (minus sensitive keys)."""
    cfg = load_config()
    safe = {k: v for k, v in backup.public(cfg).items() if not k.startswith('_')}
    safe['report_password_saved'] = bool(cfg.get('report_email_password'))
    safe['season_in_use'] = SUPABASE_SEASON
    safe['last_season_in_use'] = LAST_SEASON
    safe['photo_reader_ready'] = photo_reader_ready()
    safe['photo_reader'] = 'Google Gemini' if cfg.get('gemini_api_key') else 'Claude' if photo_reader_ready() else ''
    return jsonify(safe)

@app.route('/api/config/save', methods=['POST'])
def save_config_endpoint():
    """Save config from setup page or settings tab."""
    data = request.json or {}
    for key, (_, usual, called) in VMIX_NUMBERS.items():
        if key in data:
            typed = str(data[key] if data[key] is not None else '').strip()
            if typed and not re.fullmatch(r'\d{1,5}', typed):
                return jsonify({'success': False, 'error': f'The {called} has to be a number'})
            data[key] = int(typed or usual)
    try:
        data.update(brand.clean(data, weather.CITIES))
        for way in ('wipe_in', 'wipe_out', 'wipe_break'):
            if data.get(way):
                one_of(data[way], ['match', *(w['id'] for w in wipes.all())], 'wipe')
        if 'program' in data:
            one_of(data['program'], ('vmix', 'obs'), 'broadcast program')
        if 'extra_innings' in data:
            one_of(data['extra_innings'], ('', 'empty'), 'extra innings rule')
        if 'wipe_player' in data:
            one_of(data['wipe_player'], ('', 'on'), 'wipe')
        if 'break_sound' in data:
            one_of(data['break_sound'], ('', 'off'), 'sound')
        now = load_config()             # what is already there isn't checked again: Google Drive may be closed
        changed = {k: v for k, v in data.items() if k.startswith('report_') and v != now.get(k, '')}
        data = {**{k: v for k, v in data.items() if not k.startswith('report_')}, **delivery.clean(changed)}
        save_config(data)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)})
    except OSError as e:
        return jsonify({'success': False, 'error': f'The settings could not be saved: {e}'})
    if data.get('program') == 'obs' and vmix_config['program'] != 'obs':
        slabs.bug(homeruns=True, strikeouts=True)            # nothing else can play them there
    if data.get('program', vmix_config['program']) != vmix_config['program']:
        ad_link.update(loaded=None, now=None, error='', lists=[], try_at=0)
    _apply_config()                     # changes take effect without a restart
    reports_out.retry()
    return jsonify({'success': True})

def follow_league_season():
    """Move to the season the CBL is on, unless Settings names one."""
    global _league_season
    try:
        _league_season = cbl_feed.current_season() or _league_season
        print(f'[Season] The CBL is on {_league_season}')
    except cbl_feed.FeedError as e:
        print(f'[Season] {e}. Using {_league_season}')
    _apply_config()

def _roster_only(season, listed, pitchers):
    """Rostered players with no stats yet, so pickers and lineup photos work from
    opening day. `listed` holds the names the stats feed already has."""
    if season != SUPABASE_SEASON:
        return []
    teams = rosters_now(season)
    if teams:
        return [{'fullName': p['name'], 'firstName': split_name(p['name'])[0], 'lastName': split_name(p['name'])[1], 'teamId': team, 'teamName': CBL_TEAM_NAMES[team][0],
                 'position': p['position'], 'jerseyNumber': p['number'], 'roster_only': True}
                for team, players in teams.items() for p in players.values()
                if p['status'] == rosters.ACTIVE and (p['position'] == 'P') == pitchers and plain(p['name']) not in listed]
    try:
        rows = cbl_feed.roster_rows(season)
    except cbl_feed.FeedError as e:
        print(f'[Roster] {e}')
        return []
    return [{**p, 'roster_only': True} for p in rows
            if (p.get('position', '').upper() == 'P') == pitchers and plain(p.get('fullName')) not in listed]

def rosters_now(season):
    """Each team's roster from the CBL's starting rosters and transactions, or None. Can wait on the network."""
    return rosters.now(season, CBL_TEAM_NAMES, SUPABASE_HEADERS)

def settle_rosters(by_team, season):
    """The season tables list players under whoever they played for. Here each is under the team they are on now, and
    nobody is listed who was released or is on the inactive or injured list. Anyone the transactions don't mention stays."""
    teams = rosters_now(season) if season == SUPABASE_SEASON else None
    if not teams:
        return by_team
    out = {team: [e for e in entries if team not in teams or rosters.status(teams[team], e['fullName']) in ('', rosters.ACTIVE)] for team, entries in by_team.items()}
    everyone = {}
    for entries in by_team.values():
        for e in entries:
            everyone.setdefault(cbl_feed.career_name(e['fullName']), e)
    for team, players in teams.items():
        here = {cbl_feed.career_name(e['fullName']) for e in out.setdefault(team, [])}
        for key, p in players.items():
            e = everyone.get(cbl_feed.match_name(key, everyone)) if p['status'] == rosters.ACTIVE else None
            if e and cbl_feed.career_name(e['fullName']) not in here:
                out[team].append({**e, 'teamId': team, 'teamName': CBL_TEAM_NAMES[team][0]})
    return out

def _apply_config():
    """Re-read config.json and update all global config variables live."""
    global CBL_STATS_URL
    global _batting_season_loaded, _pitching_season_cache_loaded
    global SUPABASE_SEASON, LAST_SEASON
    cfg = load_config()
    season = setting(cfg, 'supabase_season') or _league_season
    if season != SUPABASE_SEASON:
        SUPABASE_SEASON = season
        _batting_season_loaded = _pitching_season_cache_loaded = False
    LAST_SEASON = setting(cfg, 'last_season') or previous_season(SUPABASE_SEASON)
    CBL_STATS_URL = setting(cfg, 'cbl_stats_url').rstrip('/')
    read_vmix_settings(cfg)
    weather.use(weather_city())
    print('[Config] Reloaded from config.json')


# ── Innings Pitched formatter ─────────────────────────────────────────────────
def format_ip(outs_recorded):
    """Convert raw out count to baseball IP notation.
    3 outs = 1.0 IP, 1 out = 0.1, 2 outs = 0.2, 4 outs = 1.1, etc.
    """
    full_innings = outs_recorded // 3
    remainder    = outs_recorded % 3
    return f"{full_innings}.{remainder}"


# ── Combined season+game stat helpers ────────────────────────────────────────
def strip_leading_zero(s):
    """Convert '0.286' to '.286', '0.5' to '.500', leave '1.234' as-is."""
    s = str(s).strip()
    if not s:
        return '.000'
    try:
        f = float(s)
        if f >= 1:
            # e.g. 1.039 -> '1.039'
            return f"{f:.3f}"
        else:
            # e.g. 0.428 -> '.428', 0.5 -> '.500'
            return '1.000' if f >= 0.9995 else f".{round(f * 1000):03d}"
    except:
        return s


def _fmt_avg(total_h, total_ab):
    if total_ab == 0: return '.000'
    avg = total_h / total_ab
    return strip_leading_zero(avg)

def format_combined_avg(p):
    at_bats = p.get('at_bats', 0) or 0
    total_ab = (p.get('season_ab', 0) or 0) + at_bats
    total_h  = (p.get('season_h',  0) or 0) + (p.get('hits',    0) or 0)
    if total_ab == 0:
        stored = p.get('season_avg', '')
        return strip_leading_zero(stored) if stored else '.000'
    return strip_leading_zero(_fmt_avg(total_h, total_ab))

def format_combined_obp(p):
    total_ab  = (p.get('season_ab',  0) or 0) + (p.get('at_bats', 0) or 0)
    total_h   = (p.get('season_h',   0) or 0) + (p.get('hits',    0) or 0)
    total_bb  = (p.get('season_bb',  0) or 0) + (p.get('game_stats', {}).get('BB',  0))
    total_hbp = (p.get('season_hbp', 0) or 0) + (p.get('game_stats', {}).get('HBP', 0))
    denom = total_ab + total_bb + total_hbp
    if denom == 0:
        stored = p.get('season_obp', '')
        return strip_leading_zero(stored) if stored else '.000'
    obp = (total_h + total_bb + total_hbp) / denom
    return strip_leading_zero(obp)

def format_combined_slg(p):
    total_ab = (p.get('season_ab', 0) or 0) + (p.get('at_bats', 0) or 0)
    if total_ab == 0:
        return '.000'
    s2b = p.get('season_2b', 0) or 0
    s3b = p.get('season_3b', 0) or 0
    shr = p.get('season_hr', 0) or 0
    sh  = p.get('season_h',  0) or 0
    s1b = max(0, sh - s2b - s3b - shr)
    season_tb = s1b + (s2b*2) + (s3b*3) + (shr*4)
    gs = p.get('game_stats', {})
    game_tb = gs.get('1B',0) + gs.get('2B',0)*2 + gs.get('3B',0)*3 + gs.get('HR',0)*4
    slg = (season_tb + game_tb) / total_ab
    return strip_leading_zero(slg)

def format_combined_ops(p):
    total_ab = (p.get('season_ab', 0) or 0) + (p.get('at_bats', 0) or 0)
    if total_ab == 0:
        stored = p.get('season_ops', '')
        if stored:
            return strip_leading_zero(stored)
        return '.000'
    obp = float(format_combined_obp(p))
    slg = float(format_combined_slg(p))
    return strip_leading_zero(obp + slg)


# ── Game line builder ────────────────────────────────────────────────────────
STAT_LABELS_FULL = {
    '1B': 'Single', '2B': 'Double', '3B': 'Triple', 'HR': 'Home Run',
    'BB': 'Walk', 'K': 'Strikeout', 'GO': 'Ground Out', 'FO': 'Fly Out',
    'GIDP': 'Double Play', 'HBP': 'HBP', 'ROE': 'Reached on Error',
    'SAC': 'Sacrifice', 'FC': 'Fielders Choice'
}
STAT_LABELS_SHORT = {
    '1B': '1B', '2B': '2B', '3B': '3B', 'HR': 'HR',
    'BB': 'BB', 'K': 'K', 'GO': 'GO', 'FO': 'FO',
    'GIDP': 'GIDP', 'HBP': 'HBP', 'ROE': 'ROE', 'SAC': 'SAC', 'FC': 'FC'
}
# These are plate appearances but NOT official at-bats
NON_AB_STATS = {'BB', 'HBP', 'SAC'}

def build_game_line(batter):
    """Build game line. Full words for 1-3 PAs, abbreviated after 3."""
    log = batter.get('at_bat_log', [])
    plate_appearances = batter.get('plate_appearances', 0) or len(log)

    if not log and plate_appearances == 0:
        return 'First AB'

    use_short = plate_appearances > 3
    labels = STAT_LABELS_SHORT if use_short else STAT_LABELS_FULL

    ab_events     = [e for e in log if e.get('is_ab', e['result'] not in NON_AB_STATS)]
    non_ab_events = [e for e in log if not e.get('is_ab', e['result'] not in NON_AB_STATS)]

    hits    = batter.get('hits', 0)
    at_bats = batter.get('at_bats', 0)

    # If no official ABs yet, describe non-AB PAs only
    if at_bats == 0 and plate_appearances > 0:
        non_ab_counts = Counter(e['result'] for e in non_ab_events)
        non_ab_label_map = {
            'BB': ('Walk', 'Walks'), 'HBP': ('HBP', 'HBP'), 'SAC': ('Sacrifice', 'Sacrifices')
        }
        parts = []
        for stat, count in non_ab_counts.items():
            singular, plural = non_ab_label_map.get(stat, (labels.get(stat, stat), labels.get(stat, stat) + 's'))
            parts.append(f"{count} {plural}" if count > 1 else singular)
        if len(parts) == 1 and plate_appearances == 1:
            result = f"{parts[0]} in first PA"
        else:
            result = ', '.join(parts)
        if game_line_mode == 'full':
            rbi  = batter.get('rbi', 0) or 0
            runs = batter.get('runs', 0) or 0
            if rbi  > 0: result += f", {rbi} RBI" if rbi > 1 else ", RBI"
            if runs > 0: result += f", {runs} Runs" if runs > 1 else ", Run"
        return result

    if use_short:
        # Short: collapse duplicates with abbreviated labels
        ab_counts = Counter(e['result'] for e in ab_events)
        short_plurals = {'K': "K's", '1B': "1B's", '2B': "2B's", '3B': "3B's",
                         'HR': "HR's", 'Out': 'Outs', 'BB': "BB's"}
        ab_parts = []
        for stat, count in ab_counts.items():
            lbl = labels.get(stat, stat)
            ab_parts.append(f"{count} {short_plurals.get(lbl, lbl + 's')}" if count > 1 else lbl)
        non_ab_parts = [labels.get(e['result'], e['result']) for e in non_ab_events]
    else:
        # Full: collapse duplicates with count prefix
        ab_counts = Counter(e['result'] for e in ab_events)
        plurals = {
            'Single': 'Singles', 'Double': 'Doubles', 'Triple': 'Triples',
            'Home Run': 'Home Runs', 'Strikeout': 'Strikeouts'
        }
        ab_parts = []
        for stat, count in ab_counts.items():
            label = labels.get(stat, stat)
            ab_parts.append(f"{count} {plurals.get(label, label)}" if count > 1 else label)
        non_ab_parts = [labels.get(e['result'], e['result']) for e in non_ab_events]

    parts = [f"{hits} for {at_bats}"] + ab_parts + non_ab_parts

    # Append RBI and Runs only in full mode
    if game_line_mode == 'full':
        rbi  = batter.get('rbi', 0) or 0
        runs = batter.get('runs', 0) or 0
        if rbi  > 0: parts.append(f"{rbi} RBI" if rbi > 1 else "RBI")
        if runs > 0: parts.append(f"{runs} Runs" if runs > 1 else "Run")

    return ', '.join(parts)


def build_lt_bar(batter):
    """Build the lower-third bar label for a batter.

    Logic:
    - has in-game PA                → show today's game line
    - 0 PA, gp > 0                  → "This Season (N Games)"
    - 0 PA, gp == 0, has stats      → "Prior Season Stats"
    - 0 PA, no stats                → "Season Stats Unavailable"
    """
    pa      = batter.get('plate_appearances', 0) or 0
    at_bats = batter.get('at_bats', 0) or 0
    gp      = batter.get('season_gp', 0) or 0

    if pa > 0 or at_bats > 0:
        return build_game_line(batter)

    has_stats = (batter.get('season_avg') or batter.get('season_hr') or
                 batter.get('season_rbi') or batter.get('season_ab', 0))

    if gp > 0:
        return f"This Season ({gp} {'Game' if gp == 1 else 'Games'})"

    if has_stats:
        return "Prior Season Stats"

    return "Season Stats Unavailable"

@app.route('/api/state')
def get_state():
    # Nothing here may change the game: this is asked for every second, and a press can be under way
    teams = {side: {**game_state[side], 'lineup': game_state[side]['lineup'] + init_lineup()[len(game_state[side]['lineup']):],
                    'pitchers': [{**p, 'innings_pitched': format_ip(p.get('outs_recorded', 0))} for p in game_state[side]['pitchers']]} for side in ('away', 'home')}
    batter = current_batter()[1]
    return jsonify({**{k: v for k, v in game_state.items() if k not in ('first_game', 'scoring')}, **teams, 'undo_available': len(undo_history) > 0, 'game_line_mode': game_line_mode,
                    'batter_game_line': safely('The game line', lambda: build_game_line(batter), '') if batter else '',
                    'batter_graphic': panel_state(),
                    'season_year': season_year(SUPABASE_SEASON),
                    'colors': {side: {k: get_team_assets(game_state[side]['name'])[k] for k in ('primary', 'secondary', 'logo')}
                               for side in ('away', 'home')},
                    'live': live_public_status(),
                    'quick': safely('The iPad graphics', quick_now, {'up': [], 'bug': False, 'side': 'home', 'warming': ''}),
                    'runner_labels': [runner_label(batting_team(), p) for p in batting_team()['lineup']],
                    'vmix': {**vmix_link, 'enabled': vmix_config['enabled'], 'program': vmix_config['program'],
                             'address': f"{vmix_config['host']}:{vmix_config['port']}"},
                    'other_final': safely('The out of town finals', other_final), 'practice': is_practice(), 'star_ask': safely('Player of the game', star_wanted, False), 'update': None if game_under_way() else {k: updates.state()[k] for k in ('count', 'one_click', 'next', 'ask', 'held', 'failed')}, 'milestone_waiting': safely('Milestones', milestone_waiting), 'inning_sponsor_due': safely('The inning sponsor', inning_sponsor_due),
                    'inning_sponsor_now': safely('The inning sponsor', inning_sponsor_now),
                    'autosave_error': autosave_error, 'unfinished_game': safely('The unfinished game', unfinished_summary)})

def put_back(state):
    """Go back to a state from the undo history."""
    with changing_game():
        game_state.update(state)
        for key in set(game_state) - set(state):
            del game_state[key]
    # Sync VMix bases to the restored state
    trigger_vmix_bases()
    resume_advance()

@app.route('/api/undo', methods=['POST'])
def undo_action():
    """Undo the last action"""
    if len(undo_history) > 0:
        put_back(undo_history.pop())
        return jsonify({'success': True, 'undo_available': len(undo_history) > 0})
    return jsonify({'success': False, 'message': 'No actions to undo'})

@app.route('/api/vmix')
def vmix_output():
    fields = scoreboard_fields()
    names = ('away_team', 'away_abbr', 'home_team', 'home_abbr', 'away_runs', 'away_hits', 'away_errors',
             'home_runs', 'home_hits', 'home_errors', 'inning', 'inning_half', 'outs', 'balls', 'strikes',
             'batter_number', 'batter_position', 'pitcher_number')
    return jsonify({
        **{k: fields[k] for k in names},
        # Here the bases hold the runners' names
        'base_1': game_state['bases']['first'], 'base_2': game_state['bases']['second'], 'base_3': game_state['bases']['third'],
        'current_batter': fields['batter'], 'current_pitcher': fields['pitcher'],
        'pitch_count': (active_pitcher() or init_pitcher())['pitch_count'],
    })

INDICATOR_FOLDER = r'C:\Users\GFX-01\Documents\2026 Barnstormers\Scorebug Assets'

def make_xml(root_tag, fields):
    """Rows of Field and Value, which vMix reads as a two-column table."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f'<{root_tag}>']
    lines += [f'  <row><Field>{key}</Field><Value>{escape(str(value))}</Value></row>' for key, value in fields.items()]
    return '\n'.join(lines + [f'</{root_tag}>'])

def field_csv(fields):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(['Field', 'Value'])
    writer.writerows(fields.items())
    return Response(out.getvalue(), mimetype='text/csv')

def field_xml(root_tag, fields):
    return Response(make_xml(root_tag, fields), mimetype='application/xml')

def without(fields, *names):
    return {k: v for k, v in fields.items() if k not in names}

# vMix titles can be bound to a row number, so the order of the fields in each
# file below must not change. Add new fields at the end.

def scoreboard_fields():
    top = game_state['top_inning']
    bases = game_state['bases']
    away, home = game_state['away'], game_state['home']
    pitcher = active_pitcher() or init_pitcher()
    batter = current_batter()[1] or init_player()
    order = batting_team()['current_batter_index'] + 1
    ks = pitcher['strikeouts']
    batted = batter.get('at_bats') or batter.get('plate_appearances')
    return {
        'inning': game_state['inning'],
        'inning_half': 'TOP' if top else 'BOTTOM',
        'inning_short': f"{'T' if top else 'B'}{game_state['inning']}",
        'is_top': int(top),
        'is_bottom': int(not top),
        'inning_indicator_image': INDICATOR_FOLDER + (r'\top.png' if top else r'\bottom.png'),
        'balls': game_state['balls'],
        'strikes': game_state['strikes'],
        'outs': game_state['outs'],
        'count': f"{game_state['balls']}-{game_state['strikes']}",
        'base_1': int(bool(bases['first'])),
        'base_2': int(bool(bases['second'])),
        'base_3': int(bool(bases['third'])),
        'runners_on': sum(map(bool, bases.values())),
        'bases_loaded': int(all(bases.values())),
        'away_team': away['name'],
        'away_abbr': away['abbr'],
        'away_runs': away['score']['R'],
        'away_hits': away['score']['H'],
        'away_errors': away['score']['E'],
        'home_team': home['name'],
        'home_abbr': home['abbr'],
        'home_runs': home['score']['R'],
        'home_hits': home['score']['H'],
        'home_errors': home['score']['E'],
        'pitcher': pitcher['name'],
        'pitcher_last': last_name(pitcher['name']),
        'pitcher_number': pitcher['number'],
        'pitch_count': f"P: {pitcher['pitch_count']}",
        'pitcher_strikeout_ordinal': ordinal(ks),
        'pitcher_strikeouts': ks,
        'batter': batter['name'],
        'batter_display': f"{order}. {last_name(batter['name']) or f'Player {order}'}",
        'batter_number': batter['number'],
        'batter_position': batter['position'],
        'batter_order': order,
        'batter_stat': f"{batter.get('hits', 0)}-{batter.get('at_bats', 0)}" if batted else format_combined_avg(batter),
        'game_final': int(bool(game_state.get('game_final'))),
        'pitcher_career_k': (pitcher.get('career_k') or 0) + ks,
        'pitcher_season_k': (pitcher.get('season_k') or 0) + ks,
    }

@app.route('/api/scoreboard.json')
def scoreboard_json():
    return jsonify(scoreboard_fields())

@app.route('/api/scoreboard.csv')
def scoreboard_csv():
    return field_csv(without(scoreboard_fields(), 'pitcher_career_k', 'pitcher_season_k'))

@app.route('/api/scoreboard.xml')
def scoreboard_xml():
    return field_xml('scoreboard', without(scoreboard_fields(), 'pitcher_career_k', 'pitcher_season_k',
                                           'inning_indicator_image', 'game_final'))

def starting_pitcher_fields(side):
    """Last year's one-team files, kept for titles that still use them. See startingpitchers.xml."""
    p = (game_state[side]['pitchers'] or [init_pitcher()])[0]
    ks = p.get('strikeouts', 0)
    return {
        'name': p.get('name', ''), 'number': p.get('number', ''),
        'innings_pitched': format_ip(p.get('outs_recorded', 0)), 'strikeouts': ks,
        'career_k': (p.get('career_k') or 0) + ks, 'season_k': (p.get('season_k') or 0) + ks,
        'walks': p.get('walks', 0), 'hits_allowed': p.get('hits_allowed', 0),
    }

@app.route('/api/<any(home, away):side>pitcher.csv')
def starting_pitcher_csv(side):
    return field_csv(starting_pitcher_fields(side))

@app.route('/api/<any(home, away):side>pitcher.xml')
def starting_pitcher_xml(side):
    return field_xml('pitcher', without(starting_pitcher_fields(side), 'career_k', 'season_k'))


def homerun_fields():
    hr = game_state.get('last_homerun', {})
    return {k: hr.get(k, '') for k in ('type', 'batter_name', 'batter_number', 'season_hr', 'season_hr_label', 'team')}

@app.route('/api/homerun.csv')
def homerun_csv():
    return field_csv(homerun_fields())

@app.route('/api/homerun.xml')
def homerun_xml():
    return field_xml('homerun', homerun_fields())


def milestone_fields():
    ms = game_state.get('last_milestone', {})
    fields = {k: ms.get(k, '') for k in ('player_name', 'player_number', 'stat_key', 'milestone', 'label', 'display', 'team')}
    return {**fields, 'is_record': '1' if ms.get('is_record') else '0',
            'previous_holder': ms.get('previous_holder', ''), 'previous_value': ms.get('previous_value', '')}

@app.route('/api/milestone.csv')
def milestone_csv():
    return field_csv(milestone_fields())

@app.route('/api/milestone.xml')
def milestone_xml():
    return field_xml('milestone', milestone_fields())

@app.route('/api/milestone/clear', methods=['POST'])
def milestone_clear():
    """Clear the last milestone (call after vMix has displayed it)."""
    game_state['last_milestone'] = {**NEW_GAME['last_milestone']}
    return jsonify({'success': True})

@app.route('/api/milestone/set', methods=['POST'])
def milestone_set():
    """Manually set a milestone graphic from the UI."""
    data, now = request.json or {}, time.time()
    _answers[now] = now                     # setting it is the go-ahead
    game_state['last_milestone'] = {
        **{k: words(data.get(k), 160) for k in ('player_name', 'player_number', 'stat_key', 'label', 'display')},
        'milestone':     _num(data.get('milestone')),
        'team':          data['team'] if data.get('team') in ('away', 'home') else next((s for s in ('away', 'home') for p in [*game_state[s]['lineup'], *game_state[s]['pitchers']]
                                                   if p.get('name') and plain(p['name']) == plain(words(data.get('player_name')))), 'home'),
        'at':            now,
        'plays':         True,
    }
    return jsonify({'success': True})

@app.route('/api/milestone/answer', methods=['POST'])
def milestone_answer():
    """Play or skip the milestone the scoreboard is asking about."""
    data, waiting = request.json or {}, milestone_waiting()
    if not waiting or waiting['at'] != data.get('at'):
        return jsonify({'success': False, 'error': 'That milestone is no longer waiting'})
    if data.get('play') and not waiting['on']:
        return jsonify({'success': False, 'error': 'The scorebug is off. Play it once it is back on.'})
    _answers[waiting['at']] = time.time() if data.get('play') else 0
    return jsonify({'success': True})

def _career_lookup(kind):
    name = words((request.json or {}).get('name'))
    if not name:
        return jsonify({'found': False, 'error': 'No name provided'})
    stats = find_career(kind, name, retry=True)
    if stats:
        return jsonify({'found': True, **stats})
    if kind not in _career:
        return jsonify({'found': False, 'error': 'The CBL stats feed is not answering'})
    last = bare(name).split()[-1:]
    close = sorted(t['fullName'] for n, t in _career[kind].items() if n.split()[-1:] == last)
    return jsonify({'found': False, 'error': f'No career stats found for "{name}"', 'similar': close})

@app.route('/api/career-lookup', methods=['POST'])
def career_lookup():
    return _career_lookup('batting')

@app.route('/api/pitcher-career-lookup', methods=['POST'])
def pitcher_career_lookup():
    return _career_lookup('pitching')

@app.route('/api/career-refresh', methods=['POST'])
def career_refresh():
    """Load this season's stats again, and add the career totals up again."""
    return jsonify({'success': read_numbers(), **{kind: len(_career.get(kind, {})) for kind in ('batting', 'pitching')}})

@app.route('/api/career-history', methods=['GET'])
def get_career_history():
    """What has been uploaded, and the seasons the CBL covers."""
    history = load_career_history()
    career_ready('batting', wait=8)
    return jsonify({'years': _career_years, 'last_year': _num(season_year(LAST_SEASON)),
                    **{kind: {'through': history[kind]['through'], 'players': len(history[kind]['players'])}
                       if kind in history else None for kind in ('batting', 'pitching')}})

def careers_changed():
    """Players already in the game pick up the new totals."""
    with changing_game():
        for side in ('away', 'home'):
            for p in game_state[side]['lineup'] + game_state[side]['pitchers']:
                for key in [k for k in p if k.startswith('career_')]:
                    del p[key]
                p.update({k: v for k, v in (init_player() if p in game_state[side]['lineup'] else init_pitcher()).items() if k.startswith('career_')})
    fill_in_stats()

@app.route('/api/career-history', methods=['POST'])
def save_career_history():
    """Keep an uploaded career file, or remove it when no file is sent."""
    data = request.json or {}
    kind = str(data.get('kind'))
    if kind not in CAREER_FILE_COLUMNS:
        return jsonify({'success': False, 'error': 'Choose batting or pitching'}), 400
    history = load_career_history()
    count = 0
    if data.get('csv'):
        if not isinstance(data.get('through'), int):
            return jsonify({'success': False, 'error': 'Choose the last season the totals include'}), 400
        try:
            players = read_career_file(kind, data['csv'])
        except (ValueError, csv.Error) as e:
            return jsonify({'success': False, 'error': str(e)}), 400
        history[kind] = {'through': data['through'], 'players': players}
        count = len(players)
    else:
        history.pop(kind, None)
    with _joining:
        disk.write(CAREER_HISTORY_PATH, history)
        if kind in _career_found:
            join_careers(kind, history)
    careers_changed()
    return jsonify({'success': True, 'players': count})

@app.route('/api/team-assets-refresh', methods=['POST'])
def team_assets_refresh():
    _load_team_assets()
    return jsonify({'success': True, 'teams_loaded': len(_team_assets)})

def linescore_fields():
    ls = build_linescore()
    fields = {k: ls[k] for k in ('away_name', 'home_name', 'away_abbr', 'home_abbr')}
    for inning, away, home in zip(ls['innings'], ls['away_line'], ls['home_line']):
        fields[f'away_{inning}'], fields[f'home_{inning}'] = away, home
    fields.update({k: ls[k] for k in ('away_R', 'away_H', 'away_E', 'home_R', 'home_H', 'home_E', 'inning')})
    return {**fields, 'half': 'Top' if ls['top_inning'] else 'Bottom', 'final': int(ls['game_final'])}

@app.route('/api/linescore.json')
def linescore_json():
    """Per-inning runs plus R/H/E."""
    return jsonify(build_linescore())

@app.route('/api/linescore.csv')
def linescore_csv():
    return field_csv(linescore_fields())

@app.route('/api/linescore.xml')
def linescore_xml():
    """One element per value, unlike the Field/Value files."""
    lines = [f'  <{k}>{escape(str(v))}</{k}>' for k, v in linescore_fields().items()]
    return Response('\n'.join(['<?xml version="1.0" encoding="UTF-8"?>', '<linescore>', *lines, '</linescore>']),
                    mimetype='application/xml')


@app.route('/api/linescore/set-inning', methods=['POST'])
def linescore_set_inning():
    """Manually correct a single inning's run total."""
    data = request.json or {}
    side = data.get('team')
    if side not in ('home', 'away'):
        return jsonify({'success': False, 'error': 'team must be home or away'})
    inning, runs = whole(data.get('inning'), 'The inning', 1, max(9, game_state['inning'])), whole(data.get('runs'), 'The runs', 0, 99)
    save_state_to_history()
    team = game_state[side]
    arr  = team.setdefault('inning_runs', [])
    while len(arr) < inning:
        arr.append(0)
    arr[inning - 1] = runs
    return jsonify({'success': True, 'inning_runs': arr})

@app.route('/api/cbl-stats/splits')
def cbl_stats_splits_endpoint():
    """Look up a player's platoon splits from the cbl-stats companion app.
    ?name=Full Name  (resolves via the player search index)
    Returns {'available': bool, 'found': bool, 'payload': {...} or None}
    """
    if not cbl_stats_available():
        return jsonify({'available': False, 'found': False, 'payload': None,
                        'error': 'CBL_STATS_URL not configured'})
    name = request.args.get('name', '').strip()
    if not name:
        return jsonify({'available': True, 'found': False, 'payload': None,
                        'error': 'name parameter required'})
    payload = cbl_stats_get_player_by_name(name)
    return jsonify({'available': True, 'found': payload is not None, 'payload': payload})

# ============================================================================
# ACTION ENDPOINTS
# ============================================================================

def count_pitch(**stats):
    """Add one pitch, plus any other stats, to whoever is pitching."""
    pitcher = active_pitcher()
    if pitcher:
        for stat, n in {'pitch_count': 1, **stats}.items():
            pitcher[stat] += n
        owners, placed = game_state.setdefault('put_on_by', {}), game_state.get('placed')
        if placed and not owners.get(placed):       # belongs to whoever throws the first pitch of the inning
            owners[placed] = pitcher.get('name', '')
    return pitcher

def put_on(runner):
    """A new runner belongs to whoever is pitching, even after that pitcher leaves."""
    game_state.setdefault('put_on_by', {})[runner] = (active_pitcher() or {}).get('name', '')
    if runner == game_state.get('placed'):
        game_state['placed'] = ''

def runner_in_extras():
    """Whether extra innings start with a runner on second in this game. The CBL does that in every game but the playoffs."""
    if setting(load_config(), 'extra_innings') == 'empty' or setup_state()['playoff'] == 'yes':
        return False
    return not playoff_games(int(season_year(SUPABASE_SEASON)))[1]

def start_half():
    """Empty the bases for a new half inning. In extra innings whoever finished that team's last time up starts on second."""
    game_state['bases'], game_state['placed'] = empty_bases(), ''
    if starts_with_runner():
        team = batting_team()
        place(runner_label(team, team['lineup'][(team['current_batter_index'] - 1) % 9]))
    trigger_vmix_bases()

def starts_with_runner():
    """Whether this half inning starts with a runner on second."""
    return game_state['inning'] > regulation() and safely('The extra innings runner', runner_in_extras, False)

def place(runner):
    """Start an extra inning with this runner. They belong to whoever throws its first pitch."""
    team = batting_team()
    game_state['bases']['second'] = game_state['placed'] = runner
    game_state.setdefault('put_on_by', {}).pop(runner, None)
    team['placed'] = (team.get('placed') or 0) + 1

def taken_off(*runners):
    """Runners removed by hand. If the one an extra inning started with is among them, it is as if they were never there."""
    if game_state.get('placed') and game_state['placed'] in runners:
        batting_team()['placed'] -= 1
        game_state['placed'] = ''

def responsible_for(runner):
    """The pitcher charged if this runner scores."""
    name = game_state.get('put_on_by', {}).get(runner)
    return next((p for p in fielding_team()['pitchers'] if name and p.get('name') == name), None) or active_pitcher()

def charge_runs(runners):
    """Charge each run to the pitcher who put that runner on. Whoever scored first comes
    first, and None is the batter."""
    for runner in runners:
        pitcher = responsible_for(runner) if runner else active_pitcher()
        if pitcher:
            pitcher['runs_allowed'] += 1
            if runner and runner == game_state.get('placed'):       # the CBL doesn't count this run as earned
                pitcher['unearned'] = (pitcher.get('unearned') or 0) + 1
            this_request.setdefault('charged', []).append(pitcher.get('name', ''))

def add_out():
    """One more out, credited to the pitcher. Never goes past three."""
    if game_state['outs'] < 3:
        game_state['outs'] += 1
        pitcher = active_pitcher()
        if pitcher:
            pitcher['outs_recorded'] += 1

def clear_count():
    game_state['balls'] = game_state['strikes'] = 0
    game_state['walk_to'], game_state['strikeout_to'] = {}, {}
    game_state['fouled'] = False

# A reliever who comes in on one of these isn't charged if the batter walks
BEHIND_IN_THE_COUNT = {(2, 0), (2, 1), (3, 0), (3, 1), (3, 2)}

# After a result the next batter comes up by itself, and after three outs the sides change.
# The wait runs here and not on the iPad, so it still happens if the iPad sleeps, and
# happens once however many devices are open.
NEXT_BATTER_DELAY, INNING_DELAY = 5, 15
_advance = None         # {'action', 'timer'} while a change is waiting
_advance_lock = threading.Lock()

def cancel_advance():
    """Drop the waiting change. Returns what it was going to do, or None."""
    global _advance
    with _advance_lock:
        waiting, _advance = _advance, None
    if not waiting:
        return None
    waiting['timer'].cancel()
    return waiting['action']

def schedule_advance(action, delay):
    global _advance
    cancel_advance()
    waiting = {'action': action}
    def _run():
        global _advance
        with changing_game():
            with _advance_lock:
                if _advance is not waiting:
                    return             # undone, or already done by hand
                _advance = None
            if not undo_history:
                save_state_to_history()         # after a restart, the play that brought it can't be undone
            next_batter() if action == 'next_batter' else end_half_inning()
        autosave()
    waiting['timer'] = threading.Timer(delay, _run)
    waiting['timer'].daemon = True
    with _advance_lock:
        _advance = waiting
    waiting['timer'].start()

def resume_advance():
    """After an undo or a restart, wait again if the state on screen was waiting."""
    cancel_advance()
    if game_state.get('game_final'):
        return
    if game_state['outs'] >= 3:
        schedule_advance('inning_change', INNING_DELAY)
    elif game_state.get('walk_off'):
        schedule_advance('walk_off', INNING_DELAY)
    elif game_state.get('batter_done'):
        schedule_advance('next_batter', NEXT_BATTER_DELAY)

def next_batter_reply():
    schedule_advance('next_batter', NEXT_BATTER_DELAY)
    return jsonify({'success': True, 'action': 'next_batter', 'delay': NEXT_BATTER_DELAY})

def out_reply():
    if game_state['outs'] >= 3:
        schedule_advance('inning_change', INNING_DELAY)
        return jsonify({'success': True, 'action': 'inning_change', 'delay': INNING_DELAY})
    return next_batter_reply()

PITCHES = {'ball', 'strike', 'foul'}
RESULTS = {'hit', 'in-play', 'ground-out', 'fly-out', 'gidp', 'strikeout', 'walk', 'hbp', 'roe', 'sacrifice', 'sac-fly', 'fielders-choice'}
# Everything that changes the game. Each answers at once: none of them waits on the network
CHANGES_GAME = PITCHES | RESULTS | {
    'move-runner', 'runner-out', 'remove-runner', 'advance-all-runners', 'toggle-base', 'clear-bases', 'set-pitch-count', 'reset-count', 'reset-outs',
    'manual-inning', 'manual-out', 'end-game', 'team-score', 'linescore/set-inning', 'set-batter', 'next-batter', 'change-inning', 'undo', 'reset', 'resume', 'save-game',
    'edit-player-stats', 'edit-pitcher-stats', 'add-player-entry', 'import-lineup', 'team-info', 'update-player', 'update-pitcher', 'add-pitcher',
    'game-setup', 'milestone/set', 'milestone/clear', 'highlights/mark', 'highlights/edit', 'live/unlock', 'live/bring-in', 'practice/start', 'practice/end'}
DOUBLE_TAP = 1                 # seconds
_batter_done_at = 0

@app.before_request
def right_batter():
    """Before any play counts: not after the third out, not twice for a double tap, and if the last
    batter is done, the next one comes up now rather than when the wait ends."""
    play = request.path.removeprefix('/api/')
    if request.method == 'POST' and game_state.get('game_final') and play in PITCHES | RESULTS | {'runner-out', 'manual-out', 'next-batter', 'change-inning'}:
        return jsonify({'success': False, 'error': 'The game is final. Press Undo or Manual Inning if it should go on'})
    if request.method == 'POST' and play in ('move-runner', 'advance-all-runners', 'manual-out'):
        hold_posted_lines(play)
    if request.method != 'POST' or play not in PITCHES | RESULTS | {'runner-out'}:
        return None
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    if play != 'runner-out' and game_state.get('batter_done'):
        if time.time() - _batter_done_at < DOUBLE_TAP:
            return jsonify({'success': False, 'error': 'Double tap ignored'})
        cancel_advance()
        next_batter()
    hold_posted_lines(play)
    return None

def walk_off():
    """Whether the home team is ahead in the bottom of the last inning."""
    return (not game_state['top_inning'] and game_state['inning'] >= regulation() and not game_state.get('game_final')
            and game_state['home']['score']['R'] > game_state['away']['score']['R'])

@app.after_request
def winning_run(reply):
    """A walk-off ends the game by itself. It waits as long as a change of sides does, for the other runners or a correction.
    Another pitch means the game goes on, and then it only ends the usual way."""
    before, press = this_request.get('before'), request.path.removeprefix('/api/')
    if not before or press == 'end-game':
        return reply
    was, had_lead = game_state.get('walk_off'), before['home']['score']['R'] > before['away']['score']['R']
    now = walk_off() and (not had_lead or bool(was) and press not in PITCHES | RESULTS)
    if was or now:
        game_state['walk_off'] = now
        resume_advance()
    if now and not was and reply.is_json:
        reply.set_data(json.dumps({**reply.get_json(), 'note': f'That wins it. The game goes final in {INNING_DELAY} seconds'}))
    return reply

# What the CBL box score fills in. Pitch counts are always the scorer's.
CBL_BATTING = ('at_bats', 'plate_appearances', 'hits', 'rbi', 'runs', 'sb', 'game_stats', 'at_bat_log')
CBL_PITCHING = ('outs_recorded', 'strikeouts', 'walks', 'hits_allowed', 'runs_allowed', 'unearned')

def posted_first(play):
    """Whether the CBL's lines have this play already. For a run or an out, they add up to more than has been scored here."""
    team = batting_team()
    if play in PITCHES | RESULTS:
        return team['lineup'][team['current_batter_index']].get('cbl_posted')
    if play in ('runner-out', 'manual-out'):
        return sum(p.get('outs_recorded') or 0 for p in fielding_team()['pitchers']) > 3 * (game_state['inning'] - 1) + game_state['outs']
    move = request.get_json(silent=True) if play == 'move-runner' else {'from': 'third', 'to': 'scores'}
    runner = game_state['bases'].get(str(move.get('from'))) if isinstance(move, dict) else None
    if not runner:
        return False
    stole = move.get('is_steal') and (find_runner(team, runner) or {}).get('cbl_steal')
    batters = team['lineup'] + team.get('substituted_players', [])
    return stole or move.get('to') == 'scores' and sum(p.get('runs') or 0 for p in batters) > team['score']['R']

def hold_posted_lines(play):
    """The CBL can post a play before it is scored here. Its lines already include it then,
    so scoring it moves the runners, outs and score but must not add to the lines a second time."""
    team = batting_team()
    if not live_status['enabled'] or not posted_first(play):
        return
    sides = ('away', 'home') if game_state['top_inning'] else ('home', 'away')
    players = [(sides[0], p, CBL_BATTING) for p in team['lineup'] + team.get('substituted_players', [])]
    players += [(sides[1], p, CBL_PITCHING) for p in fielding_team()['pitchers']]
    this_request.held = [(p, copy.deepcopy({f: p[f] for f in fields if f in p}))
                         for side, p, fields in players if (side, p.get('name')) in _live_followed]
    this_request.held_hits = (team['score'], team['score']['H'])

def is_held(player):
    """Whether this player's line already has the play being scored, from the CBL."""
    return has_request_context() and any(p is player for p, _ in this_request.get('held', []))

@app.after_request
def restore_posted_lines(reply):
    for player, line in this_request.get('held', []):
        player.update(line)
    if this_request.get('held') and live_status['team_hits']:
        score, hits = this_request.held_hits
        score['H'] = hits
    return reply

@app.route('/api/ball', methods=['POST'])
def add_ball():
    save_state_to_history()
    game_state['balls'] += 1
    count_pitch(balls=1)
    if game_state['balls'] < 4:
        return jsonify({'success': True})
    return walk()

def walk():
    name = (game_state.get('walk_to') or {}).get('name')
    pitcher = next((p for p in fielding_team()['pitchers'] if name and p.get('name') == name), None) or active_pitcher()
    if pitcher:
        pitcher['walks'] += 1
    game_state['last_extra'] = {'at': time.time(), 'side': 'away' if game_state['top_inning'] else 'home', 'kind': 'bb'}
    record_at_bat('BB')
    force_runners()
    if pitcher:
        game_state['put_on_by'][game_state['bases']['first']] = pitcher.get('name', '')
    return next_batter_reply()

@app.route('/api/strike', methods=['POST'])
def add_strike():
    save_state_to_history()
    game_state['strikes'] += 1
    if game_state['strikes'] < 3:
        count_pitch(strikes=1)
        return jsonify({'success': True})
    # record_at_bat() counts the third strike itself
    count_pitch()
    return strikeout()

def strikeout(reached=False):
    """A strikeout. If the third strike got away and the batter reached first, there is no out."""
    pitcher = active_pitcher()
    if pitcher:
        pitcher['strikeouts'] += 1
        check_pitcher_milestones(pitcher, delta_k=1)
        game_state['last_strikeout'] = {'at': time.time(), 'side': 'home' if game_state['top_inning'] else 'away',
                                        'name': pitcher['name'], 'count': pitcher['strikeouts'] - is_held(pitcher)}
    record_at_bat('K', is_out=not reached)
    clear_count()
    bug = slabs.bug()
    if not (bug_is_up() and bug['strikeouts']):      # otherwise the scorebug plays it
        trigger_vmix_strikeout()
    if reached:
        force_runners(rbi=False)
        return next_batter_reply()
    return out_reply()

@app.route('/api/foul', methods=['POST'])
def add_foul():
    save_state_to_history()
    count_pitch(strikes=1)
    if game_state['strikes'] < 2:
        game_state['strikes'] += 1
    bug = slabs.bug()
    if not (bug_is_up() and sponsor_file({'sponsor': bug['f_sponsor']})):      # otherwise the scorebug plays it
        trigger_vmix_foul()
    elif (bug['every_foul'] or not game_state.get('fouled')) and not scorebug_busy(bug):
        game_state.update(fouled=True, last_foul={'at': time.time(), 'side': 'away' if game_state['top_inning'] else 'home'})
    return jsonify({'success': True})

@app.route('/api/hit', methods=['POST'])
def record_hit():
    lengths = {'single': 1, 'double': 2, 'triple': 3, 'hr': 4}
    bases = lengths[one_of((request.json or {}).get('type'), lengths, 'hit')]
    # The DashBoard panel has a home run button for each team, and the iPad may have scored it already
    side, last = request.json.get('team'), game_state.get('last_homerun') or {}
    if side and side != ('away' if game_state['top_inning'] else 'home'):
        return jsonify({'success': False, 'error': f"{game_state['home' if side == 'home' else 'away']['name']} are not batting"})
    if side and time.time() - (last.get('at') or 0) < HOMERUN_TIME:
        return jsonify({'success': False, 'error': f"{last['batter_name'] or 'That'} home run is already scored"})
    save_state_to_history()
    team = batting_team()
    count_pitch(hits_allowed=1)
    record_at_bat({1: '1B', 2: '2B', 3: '3B', 4: 'HR'}[bases], is_hit=True)
    if bases == 4:
        score_home_run(team)
    else:
        advance_bases_hit(bases)
    clear_count()
    return next_batter_reply()

def score_home_run(team):
    batter = team['lineup'][team['current_batter_index']]
    runners = [r for r in reversed(game_state['bases'].values()) if r]
    runs = 1 + len(runners)
    team['score']['R'] += runs
    credit_rbi(runs, batter)
    check_milestones_for_player(batter, delta_hr=1, delta_rbi=runs)
    for runner in runners:
        credit_run_to_runner(team, runner)
    batter['runs'] = batter.get('runs', 0) + 1
    check_milestones_for_player(batter, delta_r=1)
    game_state['bases'] = empty_bases()
    charge_runs([*runners, None])

    side = 'away' if game_state['top_inning'] else 'home'
    bug = slabs.bug()
    if not (bug_is_up() and bug['homeruns']):      # otherwise the scorebug plays it
        trigger_vmix_homerun(side)
    trigger_vmix_bases()
    # season_hr is the total before today; today's are in game_stats
    hr_num = (batter.get('season_hr') or 0) + batter['game_stats'].get('HR', 0) - is_held(batter)
    game_state['last_homerun'] = {
        'type': {1: 'SOLO HOME RUN', 4: 'GRAND SLAM'}.get(runs, f'{runs}-RUN HOME RUN'),
        'batter_name': batter.get('name', ''),
        'batter_number': batter.get('number', ''),
        'season_hr': hr_num,
        'season_hr_label': f'{ordinal(hr_num)} Home Run of the Season',
        'team': side,
        'at': time.time(),
    }

def _field_out(result):
    save_state_to_history()
    count_pitch()
    record_at_bat(result, is_out=True)
    if result == 'GIDP':
        game_state['last_extra'] = {'at': time.time(), 'side': 'home' if game_state['top_inning'] else 'away', 'kind': 'dp'}
        add_out()
        # The other out is the runner forced from first, or the only one there is to put out
        bases = game_state['bases']
        out_from = next((b for b in ('first', 'second', 'third') if bases[b]), None)
        if out_from:
            bases[out_from] = None
            trigger_vmix_bases()
    clear_count()
    return out_reply()

@app.route('/api/in-play', methods=['POST'])
def record_in_play():
    """A ball in play when the CBL box score is supplying the stats: counts the pitch and
    ends the at-bat, but leaves the batter's line (and any RBI) for the CBL to fill in."""
    out = bool((request.get_json(silent=True) or {}).get('out'))
    save_state_to_history()
    count_pitch(strikes=1)
    batter_is_done('IN_PLAY')
    if not out:
        force_runners(rbi=False)
        return next_batter_reply()
    add_out()
    clear_count()
    return out_reply()

@app.route('/api/ground-out', methods=['POST'])
def record_ground_out():
    return _field_out('GO')

@app.route('/api/fly-out', methods=['POST'])
def record_fly_out():
    return _field_out('FO')

@app.route('/api/gidp', methods=['POST'])
def record_gidp():
    return _field_out('GIDP')

@app.route('/api/strikeout', methods=['POST'])
def record_strikeout():
    reached = bool((request.get_json(silent=True) or {}).get('reached'))
    if reached and game_state['bases']['first'] and game_state['outs'] < 2:
        return jsonify({'success': False, 'error': 'With first base occupied and fewer than two out, the batter is out. Use K'})
    save_state_to_history()
    count_pitch()
    return strikeout(reached)

@app.route('/api/walk', methods=['POST'])
def record_walk():
    save_state_to_history()
    if not (request.get_json(silent=True) or {}).get('intentional'):
        count_pitch(balls=1)            # an intentional walk is signalled, with no pitches thrown
    return walk()

@app.route('/api/hbp', methods=['POST'])
def record_hbp():
    save_state_to_history()
    count_pitch(balls=1)
    record_at_bat('HBP')
    force_runners()
    return next_batter_reply()

@app.route('/api/roe', methods=['POST'])
def record_roe():
    save_state_to_history()
    count_pitch()
    record_at_bat('ROE')
    force_runners()
    fielding_team()['score']['E'] += 1
    return next_batter_reply()

@app.route('/api/sacrifice', methods=['POST'])
def record_sacrifice():
    save_state_to_history()
    count_pitch()
    record_at_bat('SAC', is_out=True)
    clear_count()
    return out_reply()

@app.route('/api/sac-fly', methods=['POST'])
def record_sac_fly():
    """Batter out, runner scores from third, one RBI, no at-bat. Other runners stay."""
    if game_state['outs'] >= 2:
        return jsonify({'success': False, 'error': 'No run can score on a fly out with two out. Use FO'})
    team, runner = batting_team(), game_state['bases']['third']
    if not runner:
        return jsonify({'success': False, 'error': 'There is no runner on third. Use FO'})
    save_state_to_history()
    count_pitch()
    batter = team['lineup'][team['current_batter_index']]
    record_at_bat('SAC', is_out=True)
    game_state['bases']['third'] = None
    score_runner(team, runner, batter)
    clear_count()
    trigger_vmix_bases()
    return out_reply()

@app.route('/api/fielders-choice', methods=['POST'])
def record_fielders_choice():
    data = request.json or {}
    from_base = data.get('from_base')          # where the runner who was thrown out came from
    save_state_to_history()
    count_pitch()
    record_at_bat('FC', is_out=True)
    clear_count()

    # If the batter was the one thrown out, the runners stay where they are
    if not data.get('batter_out', False):
        bases = game_state['bases']
        lead_first = lambda: [bases[b] for b in ('third', 'second', 'first') if bases[b]]
        owners = [(responsible_for(r) or {}).get('name', '') for r in lead_first()]
        # Everyone behind the runner who was out moves up one
        if from_base == 'third':
            bases['third'] = bases['second']
        if from_base in ('second', 'third'):
            bases['second'] = bases['first']
        bases['first'] = batter_label()
        put_on(bases['first'])
        # A pitcher answers for how many runners they left, not which ones, so the force
        # doesn't let them off: the runners still on take over the same pitchers in order
        if len(owners) == len(lead_first()):
            game_state['put_on_by'].update(zip(lead_first(), owners))
    trigger_vmix_bases()
    return out_reply()

def score_runner(team, runner, batter):
    """One run in, with the RBI going to batter if there is one."""
    team['score']['R'] += 1
    charge_runs([runner])
    credit_run_to_runner(team, runner)
    if batter:
        credit_rbi(1, batter)
        check_milestones_for_player(batter, delta_rbi=1)

@app.route('/api/move-runner', methods=['POST'])
def move_runner():
    """Move a runner from one base to the next, or score them from third. A steal of home
    (is_steal) or rbi: false scores the run without an RBI."""
    data = request.json or {}
    from_base = one_of(data.get('from'), empty_bases(), 'base')
    to_base   = one_of(data.get('to'), [*empty_bases(), 'scores'], 'base')
    runner = game_state['bases'][from_base]
    if not runner:
        return jsonify({'success': False, 'error': f'No runner on {from_base}'})
    if game_state['bases'].get(to_base):
        return jsonify({'success': False, 'error': f"{game_state['bases'][to_base]} is on {to_base}. Move that runner first"})
    save_state_to_history()
    game_state['bases'][from_base] = None
    team = batting_team()

    steal = data.get('is_steal')
    if steal:
        player = find_runner(team, runner)
        if player:
            player.pop('cbl_steal', None)
            player['sb'] = player.get('sb', 0) + 1
            player['game_stats']['SB'] = player['game_stats'].get('SB', 0) + 1
            check_milestones_for_player(player, delta_sb=1)
    if to_base == 'scores':
        score_runner(team, runner, None if steal or data.get('rbi') is False else rbi_batter(team))
    else:
        game_state['bases'][to_base] = runner

    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/runner-out', methods=['POST'])
def runner_out():
    """Remove a runner and add an out (pickoff or caught stealing)."""
    base = one_of((request.json or {}).get('base'), empty_bases(), 'base')
    if not game_state['bases'][base]:
        return jsonify({'success': False, 'error': f'No runner on {base}'})         # already out, from a second tap
    save_state_to_history()
    game_state['bases'][base] = None
    add_out()
    trigger_vmix_bases()
    if game_state['outs'] >= 3:
        game_state['batter_leads_off'] = not game_state.get('batter_done')
        return out_reply()
    return jsonify({'success': True})

@app.route('/api/remove-runner', methods=['POST'])
def remove_runner():
    """Take a runner off without recording an out."""
    base = one_of((request.json or {}).get('base'), empty_bases(), 'base')
    save_state_to_history()
    taken_off(game_state['bases'][base])
    game_state['bases'][base] = None
    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/advance-all-runners', methods=['POST'])
def advance_all_runners():
    """Advance all runners one base (wild pitch, balk, passed ball). No RBI."""
    save_state_to_history()
    bases = game_state['bases']
    if bases['third']:
        batting_team()['score']['R'] += 1
        credit_run_to_runner(batting_team(), bases['third'])
        charge_runs([bases['third']])
    game_state['bases'] = {'first': None, 'second': bases['first'], 'third': bases['second']}
    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/toggle-base', methods=['POST'])
def toggle_base():
    data = request.json or {}
    base = one_of(data.get('base'), empty_bases(), 'base')
    save_state_to_history()
    if game_state['bases'][base]:
        taken_off(game_state['bases'][base])
        game_state['bases'][base] = None
    else:
        # Use provided name or generic
        runner = words(data.get('name')) or 'Runner'
        nobody_up = not (game_state['outs'] or game_state.get('batter_done') or any(game_state['bases'].values()))
        game_state['bases'][base] = runner
        put_on(runner)
        if base == 'second' and nobody_up and not game_state.get('placed') and starts_with_runner():
            place(runner)           # the one it started with was taken off, and this is who it should have been
    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/clear-bases', methods=['POST'])
def clear_bases():
    save_state_to_history()
    taken_off(*game_state['bases'].values())
    game_state['bases'] = empty_bases()
    trigger_vmix_bases()
    return jsonify({'success': True})

@app.route('/api/set-pitch-count', methods=['POST'])
def set_pitch_count():
    count = whole((request.json or {}).get('count'), 'The pitch count')
    save_state_to_history()
    pitcher = active_pitcher()
    if pitcher:
        pitcher['pitch_count'] = count
    return jsonify({'success': True})

@app.route('/api/reset-count', methods=['POST'])
def reset_count():
    save_state_to_history()
    clear_count()
    return jsonify({'success': True})

@app.route('/api/reset-outs', methods=['POST'])
def reset_outs():
    save_state_to_history()
    game_state['outs'] = 0
    game_state['batter_leads_off'] = False
    resume_advance()                # the sides no longer change by themselves
    return jsonify({'success': True})

@app.route('/api/manual-inning', methods=['POST'])
def manual_inning():
    data = request.json or {}
    inning = whole(data.get('inning'), 'The inning', 1, 99)
    save_state_to_history()
    cancel_advance()                # or the sides would change again when its wait ends
    if game_state.get('batter_done') or game_state.get('batter_leads_off'):
        finish_batter()
    taken_off(*game_state['bases'].values())
    game_state['last_half'] = game_state['last_play'] = None
    game_state['inning'], game_state['top_inning'] = inning, bool(data.get('top'))
    game_state['game_final'] = game_state['walk_off'] = False
    game_state['outs'] = 0
    clear_count()
    start_half()
    return jsonify({'success': True})

def before_today(player, blank):
    """The same player with nothing done yet. Their season and career numbers are from before today, so those stay."""
    return {**blank, **numbers_of(player), **{k: player[k] for k in ('name', 'number', 'position') if k in player}}

@app.route('/api/reset', methods=['POST'])
def reset_game():
    global undo_history
    end_practice()
    cancel_advance()
    keep_unfinished()
    safely('The first game', lambda: keep_first_game(note_first_game(game_state)))
    last_sponsor_pdf()
    for screen in tuple(slabs.on_air):
        if ((slabs.live(screen) or {}).get('slab') or {}).get('design') not in graphics.NOT_THE_GAME:
            slabs.on_air.discard(screen)
    slabs.stars({})
    running_order.restart()
    slabs.warming({})
    slabs.decisions({})
    slabs.innings_done(clear=True)
    for key in ('record', 'put_on_by'):
        game_state[key] = {}
    game_state['placed'] = ''
    setup_state()['looks'] = {}
    team_library.dress({})             # special jerseys are for one game
    game_state['batter_done'] = game_state['batter_leads_off'] = game_state['walk_off'] = False
    game_state['inning'] = 1
    game_state['top_inning'] = True
    game_state['outs'] = 0
    clear_count()
    game_state['bases'] = empty_bases()
    game_state['away']['score'] = {'R': 0, 'H': 0, 'E': 0}
    game_state['home']['score'] = {'R': 0, 'H': 0, 'E': 0}
    game_state['away']['current_batter_index'] = 0
    game_state['home']['current_batter_index'] = 0
    game_state['away']['current_pitcher_index'] = 0
    game_state['home']['current_pitcher_index'] = 0
    
    # Generate new game ID
    game_state['game_id'] = str(uuid.uuid4())[:8]
    game_state['game_date'] = datetime.now().strftime('%Y-%m-%d')
    game_state['game_final'] = False
    for key in ('last_homerun', 'last_milestone'):
        game_state[key] = {**NEW_GAME[key]}
    game_state['last_strikeout'], game_state['last_foul'], game_state['last_extra'] = None, {}, {}
    
    for team in [game_state['away'], game_state['home']]:
        team['lineup'] = [before_today(p, init_player()) for p in team['lineup']]
        team['pitchers'] = [before_today(p, init_pitcher()) for p in team['pitchers'][:1]]      # the starter
        team['inning_runs'], team['lob'], team['placed'] = [], 0, 0
        team['substituted_players'] = []
    
    game_state['last_play'] = None
    game_state['last_half'] = None

    # Next person to open the scoreboard lands on Game Setup; the live feed is
    # disconnected so yesterday's box score can't fill today's stats.
    setup_state().update(complete=False, first_pitch='', playoff='auto')
    for key in ('highlights', 'stream_start', 'scoring'):
        game_state.pop(key, None)
    live_disconnect()

    # Clear undo history
    undo_history = []
    _new_game.set()

    try:
        os.remove(AUTOSAVE_PATH)       # nothing to resume until the next game is set up
    except OSError:
        pass
    return jsonify({'success': True})

@app.route('/api/save-game', methods=['POST'])
def save_game():
    """Save current game to file"""
    if is_practice():
        return jsonify({'success': False, 'error': 'Practice games are not saved'})
    try:
        return jsonify({'success': True, 'filename': f'saved_games/{write_saved_game(copy.deepcopy(game_state))}',
                        'game_id': game_state['game_id']})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/list-games', methods=['GET'])
def list_games():
    """List all saved games. Anything else in the folder is passed over."""
    games = []
    try:
        names = [f for f in os.listdir(GAMES_DIR) if f.endswith('.json')]
    except OSError as e:
        return jsonify({'success': False, 'error': str(e)})
    for name in names:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
            with open(os.path.join(GAMES_DIR, name), encoding='utf-8') as f:
                data = json.load(f)
            games.append({'filename': name, 'game_id': data.get('game_id'), 'game_date': data.get('game_date'), 'saved_at': str(data.get('saved_at') or ''),
                          'away_team': data['away']['name'], 'home_team': data['home']['name'],
                          'away_score': data['away']['score']['R'], 'home_score': data['home']['score']['R'], 'final_inning': data['inning']})
    games.sort(key=lambda g: g['saved_at'], reverse=True)
    return jsonify({'success': True, 'games': games})

@app.route('/api/load-game/<game_id>', methods=['POST'])
def load_game(game_id):
    """Load a saved game by file name, or the latest save of a game ID."""
    try:
        names = [f for f in os.listdir(GAMES_DIR) if f.endswith('.json') and game_id in f]
        if not names:
            return jsonify({'success': False, 'error': 'Game not found'})
        latest = max(names, key=lambda f: os.path.getmtime(os.path.join(GAMES_DIR, f)))
        with open(os.path.join(GAMES_DIR, latest), encoding='utf-8') as f:
            state = mended(json.load(f))
        end_practice()
        keep_unfinished()
        restore_game(state)
        return jsonify({'success': True, 'message': 'Game loaded successfully'})
    except json.JSONDecodeError:
        return jsonify({'success': False, 'error': 'That file is damaged'})
    except (OSError, ValueError) as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/team-score', methods=['POST'])
def team_score():
    """Update score for a specific team (away or home)"""
    data = request.json or {}
    team = game_state[one_of(data.get('team'), ('away', 'home'), 'team')]
    stat = one_of(data.get('stat'), team['score'], 'number')
    delta = whole(data.get('delta'), 'The change', -99, 99)
    save_state_to_history()
    team['score'][stat] = max(0, team['score'][stat] + delta)
    return jsonify({'success': True})

@app.route('/api/manual-out', methods=['POST'])
def manual_out():
    """Add an out without affecting batter stats or resetting the count"""
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over — 3 outs recorded'})
    save_state_to_history()
    add_out()
    if game_state['outs'] >= 3:
        return out_reply()
    return jsonify({'success': True})

@app.route('/api/set-batter', methods=['POST'])
def set_batter():
    """Manually set which batter is up to plate"""
    idx = whole((request.json or {}).get('index'), 'The batter', 0, 8)
    save_state_to_history()
    game_state['batter_done'] = False
    resume_advance()                # nothing to wait for now, unless the inning is over
    batting_team()['current_batter_index'] = idx
    game_state['last_play'] = None
    clear_count()
    return jsonify({'success': True})

def in_game(data, kind):
    """The player a page means by a side and a place in its 'lineup' or 'pitchers'."""
    players = game_state[one_of(data.get('team'), ('away', 'home'), 'team')][kind]
    return players[whole(data.get('index', 0), 'The player', 0, len(players) - 1)]

@app.route('/api/edit-player-stats', methods=['POST'])
def edit_player_stats():
    """Manually override a player's daily stats (emergency use)"""
    data = request.json or {}
    player = in_game(data, 'lineup')
    changes = {k: whole(data[k], 'Each number') for k in ('at_bats', 'hits', 'rbi', 'runs', 'sb') if k in data}
    results = data.get('game_stats') if isinstance(data.get('game_stats'), dict) else {}
    results = {k: whole(results[k], 'Each number') for k in RESULT_KEYS if k in results}
    save_state_to_history()
    player.update(changes)
    player['game_stats'].update(results)

    # Rebuild the at-bat log so the game line reflects the corrected numbers
    rebuild_log(player, game_state['inning'], 'top' if game_state['top_inning'] else 'bottom')
    known = lambda kinds: sum(player['game_stats'].get(r, 0) for r in kinds)
    player['plate_appearances'] = max(player['at_bats'], known(AB_RESULTS)) + known(NON_AB_RESULTS)
    # A hand correction stands until it is released from the live panel
    if live_status['enabled']:
        player['stats_locked'] = True

    return jsonify({'success': True})

@app.route('/api/edit-pitcher-stats', methods=['POST'])
def edit_pitcher_stats():
    """Manually override a pitcher's stats."""
    data = request.json or {}
    p = in_game(data, 'pitchers')
    changes = {k: whole(data[k], 'Each number') for k in ('pitch_count', 'strikes', 'balls', 'outs_recorded', 'strikeouts', 'walks', 'hits_allowed', 'runs_allowed') if k in data}
    save_state_to_history()
    p.update(changes)
    if live_status['enabled']:
        p['stats_locked'] = True
    return jsonify({'success': True})

def side_pitching():
    """After the third out it is already the next half's."""
    return 'home' if game_state['top_inning'] != (game_state['outs'] >= 3) else 'away'

def number_name(p):
    return f"#{p['number']} {p['name']}" if p.get('number') else p.get('name') or ''

def new_pitcher(team, typed):
    """({name, number}, whether the CBL lists them) for a pitcher's name, a number or both. It only uses what is loaded already, so a play never waits."""
    parts = typed.replace('#', ' ').split()
    number = next((p for p in parts if p.isdecimal()), '')
    name = ' '.join(p for p in parts if p != number)
    if not name and not number:
        raise NotRight('Type a name or a number first')
    numbers = jersey_numbers(team['name'], wait=0)
    listed = [e['fullName'] for kind in ('pitching', 'batting') for e in team_entries(team['name'], kind)]
    known = {plain(n): n for n in (*numbers, *listed)}
    worn = {plain(n): str(v) for n, v in numbers.items()}
    wanted = plain(name)
    found = [n for n in known if n == wanted] or [n for n in known if n.split()[-1:] == [wanted]] if name else [n for n in known if worn.get(n) == number]
    found = [n for n in found if worn.get(n) == number] or found if number else found
    if len(found) > 1:
        raise NotRight(f'More than one player fits {typed}. Type the full name')
    if not found and not name:
        raise NotRight(f"Nobody the CBL lists for {team['name']} wears {number}. Type the name")
    who = {'name': known[found[0]] if found else name, 'number': number or (worn.get(found[0], '') if found else '')}
    if team['pitchers'] and plain(team['pitchers'][team['current_pitcher_index']].get('name')) == plain(who['name']):
        raise NotRight(f"{who['name']} is already pitching")
    return who, bool(found)

def warm_up(typed, on_air):
    """Choose who is warming up from what was typed, without touching the game. True if it is someone else than before.
    It can be either team's pitcher, as the side at bat gets one ready too. A number is always the side in the field's."""
    chosen, parts = slabs.warming(), plain(typed.replace('#', ' ')).split()
    name = ' '.join(p for p in parts if not p.isdecimal())
    if chosen['name'] and (name in (plain(chosen['name']), plain(last_name(chosen['name']))) if name else on_air and parts == [chosen['number']]):
        return False                                # the sides may have changed since, and it is still them
    sides = [side_pitching(), 'away' if side_pitching() == 'home' else 'home']
    side, (who, listed) = sides[0], new_pitcher(game_state[sides[0]], typed)
    if name and not listed:
        other, found = new_pitcher(game_state[sides[1]], typed)
        if found:
            side, who = sides[1], other
    slabs.warming({'team': game_state[side]['name'], **who})
    return True

def new_pitcher_in(team, who, midway=True):
    """A reliever. midway: this is the moment they come in, so a count already on the batter was the last pitcher's."""
    leaving = active_pitcher() if midway and team is fielding_team() else None
    if leaving:
        # The count carries over to the new pitcher
        behind = (game_state['balls'], game_state['strikes']) in BEHIND_IN_THE_COUNT
        game_state['walk_to'] = (game_state.get('walk_to') or {'name': leaving.get('name', '')}) if behind else {}
    team['pitchers'].append({**init_pitcher(), **who})
    team['current_pitcher_index'] = len(team['pitchers']) - 1
    threading.Thread(target=hydrate_pitcher, args=(team['pitchers'][-1],), daemon=True).start()

def new_batter_in(team, spot, who, position='', midway=True):
    """A substitute in one spot of the order. The replaced player stays in the box score."""
    old = team['lineup'][spot]
    if old.get('name') or old.get('plate_appearances') or old.get('at_bats'):
        team.setdefault('substituted_players', []).append({
            **old, 'batting_order_slot': spot + 1, 'subbed_out_inning': game_state['inning'],
            'subbed_out_half': 'top' if game_state['top_inning'] else 'bottom'})
        # The count carries over, and with two strikes a strikeout still goes to the batter who left
        if midway and team is batting_team() and game_state['strikes'] == 2 and not game_state.get('strikeout_to'):
            game_state['strikeout_to'] = {'sub': len(team['substituted_players']) - 1}
    player = {**init_player(), **who, 'position': position or old.get('position', '')}
    with keep_runners(team):
        team['lineup'][spot] = player
    threading.Thread(target=hydrate_player, args=(player,), daemon=True).start()

@app.route('/api/add-player-entry', methods=['POST'])
def add_player_entry():
    """Bring in a substitute: a new pitcher, or a new hitter in the current batter's spot.
    The DashBoard panel sends who, a pitcher's name or number as it was typed, in place of the team, name and number."""
    data, note = request.json or {}, ''
    role = one_of(data.get('role'), ('pitcher', 'batter'), 'kind of player')
    if 'who' in data:
        role, side = one_of(role, ('pitcher',), 'kind of player'), side_pitching()
        who, listed = new_pitcher(game_state[side], words(data['who']))
        note = f"Now pitching for {game_state[side]['name']}: {number_name(who)}" + ('' if listed else '. Not on the CBL active roster, so check the spelling')
    else:
        side, who = one_of(data.get('team'), ('away', 'home'), 'team'), {'name': words(data.get('name')), 'number': words(data.get('number'), 4)}
    team = game_state[side]
    save_state_to_history()
    if role == 'pitcher':
        new_pitcher_in(team, who)
    else:
        new_batter_in(team, team['current_batter_index'], who, words(data.get('position'), 6))
    return jsonify({'success': True, **({'note': note} if note else {})})

@app.route('/api/game-line-mode', methods=['GET'])
def get_game_line_mode():
    return jsonify({'mode': game_line_mode})

@app.route('/api/game-line-mode', methods=['POST'])
def set_game_line_mode():
    global game_line_mode
    game_line_mode = one_of((request.json or {}).get('mode'), ('full', 'simple'), 'game line')
    return jsonify({'success': True, 'mode': game_line_mode})

def import_batters(side, batters):
    """Set a lineup from a file. Its season numbers win over the CBL's."""
    with keep_runners(game_state[side]):
        set_lineup(side, batters)
    jobs = []
    for player, entry in zip(game_state[side]['lineup'], batters):
        player['given'] = {k: v for k, v in entry.items() if k.startswith('season_') and v}
        player.update(player['given'])
        jobs.append(player)
    threading.Thread(target=lambda: [hydrate_player(p) for p in jobs], daemon=True).start()

@app.route('/api/import-lineup', methods=['POST'])
def import_lineup():
    """Lineup from an uploaded CSV file, already split into players by the page."""
    data = request.json or {}
    side, rows = one_of(data.get('team'), ('away', 'home'), 'team'), data.get('lineup') if isinstance(data.get('lineup'), list) else []
    batters = [b if isinstance(b, dict) else {} for b in rows[:9]]
    if not any(b.get('name') for b in batters):
        return jsonify({'success': False, 'error': 'No batters found in that file'})
    save_state_to_history()
    import_batters(side, [{**b, 'season_hr': _num(b.get('season_hr'))} for b in batters])
    return jsonify({'success': True})

@app.route('/api/vmix-config/test', methods=['POST'])
def test_vmix_trigger():
    return try_vmix(trigger_vmix_strikeout)

def try_vmix(trigger):
    """For the Test buttons, which say when vMix isn't there to hear it."""
    if vmix_config['enabled']:
        check_vmix()
    error = vmix_link['error'] if vmix_config['enabled'] else 'vMix triggers are turned off'
    if error:
        return jsonify({'success': False, 'error': error})
    trigger()
    return jsonify({'success': True})

@app.route('/api/vmix-config/test-foul', methods=['POST'])
def test_vmix_foul_trigger():
    return try_vmix(trigger_vmix_foul)

@app.route('/api/vmix-config/test-hr-<any(home, away):side>', methods=['POST'])
def test_vmix_hr(side):
    return try_vmix(lambda: trigger_vmix_homerun(side))

@app.route('/api/vmix-config', methods=['GET'])
def get_vmix_config():
    return jsonify(vmix_config)

@app.route('/api/vmix-config', methods=['POST'])
def set_vmix_config():
    data = request.json or {}
    changes = {name: whole(data[name], f'The {called}', 0, 99999) for name, _, called in VMIX_NUMBERS.values() if name in data}
    if words(data.get('scorebug_input')):
        changes['scorebug_input'] = words(data['scorebug_input'])
    if 'enabled' in data:
        changes['enabled'] = bool(data['enabled']) and vmix_config['program'] == 'vmix'
    vmix_config.update(changes)
    keep = {key: changes[name] for key, (name, _, _) in VMIX_NUMBERS.items() if name in changes}
    keep.update({'vmix_' + name: changes[name] for name in ('scorebug_input', 'enabled') if name in changes and (name != 'enabled' or vmix_config['program'] == 'vmix')})
    try:
        save_config(keep)               # so they are the same after a restart
    except OSError as e:
        return jsonify({'success': False, 'error': f'The settings could not be saved: {e}'})
    return jsonify({'success': True, 'config': vmix_config})

@app.route('/api/team-info', methods=['POST'])
def update_team_info():
    data = request.json or {}
    side, field = one_of(data.get('team'), ('away', 'home'), 'team'), one_of(data.get('field'), ('name', 'abbr'), 'box')
    game_state[side][field] = words(data.get('value'))
    return jsonify({'success': True})

def name_player(team, player, name):
    """Put a name in the lineup right. The old one's season and career numbers must not follow it."""
    renamed = plain(name) != plain(player.get('name'))
    with keep_runners(team):
        player['name'] = name
    if renamed:
        player.pop('given', None)
        player.update(numbers_of(init_player()))
        threading.Thread(target=hydrate_player, args=(player,), daemon=True).start()

@app.route('/api/update-player', methods=['POST'])
def update_player():
    data = request.json or {}
    player, field = in_game(data, 'lineup'), one_of(data.get('field'), ('name', 'number', 'position', 'season_hr'), 'box')
    value = whole(data.get('value'), 'Home runs') if field == 'season_hr' else words(data.get('value'))
    if field == 'name':
        name_player(game_state[data['team']], player, value)
        return jsonify({'success': True})
    with keep_runners(game_state[data['team']]):
        player[field] = value
    if field == 'season_hr':
        player.setdefault('given', {})[field] = value
    return jsonify({'success': True})

def name_pitcher(pitcher, name):
    """Put a pitcher's name right. Their runners and any win or loss go with it, and the old one's numbers don't."""
    renamed = plain(name) != plain(pitcher.get('name'))
    if pitcher.get('name'):
        for names in (game_state.get('put_on_by', {}), game_state.get('walk_to') or {}, game_state.get('record') or {}):
            names.update({k: name for k, v in names.items() if v == pitcher['name'] and k != 'ahead'})
    pitcher['name'] = name
    if renamed:
        for key in numbers_of(pitcher):
            del pitcher[key]
        pitcher.update(numbers_of(init_pitcher()))
        def _load():
            hydrate_pitcher(pitcher)
            with changing_game():
                check_pitcher_franchise_records(pitcher)
        threading.Thread(target=_load, daemon=True).start()

@app.route('/api/update-pitcher', methods=['POST'])
def update_pitcher():
    data = request.json or {}
    pitcher, field = in_game(data, 'pitchers'), one_of(data.get('field'), ('name', 'number'), 'box')
    value = words(data.get('value'))
    if field == 'name':
        name_pitcher(pitcher, value)
    else:
        pitcher[field] = value
    return jsonify({'success': True})

@app.route('/api/add-pitcher', methods=['POST'])
def add_pitcher():
    game_state[one_of((request.json or {}).get('team'), ('away', 'home'), 'team')]['pitchers'].append(init_pitcher())
    return jsonify({'success': True})

@app.route('/api/next-batter', methods=['POST'])
def api_next_batter():
    """Advance to next batter"""
    # If a result already has the next batter waiting, this only brings that forward,
    # and it is undone together with the result
    if cancel_advance() is None or not undo_history:
        save_state_to_history()
    game_state['walk_off'] = False
    if game_state['outs'] >= 3:
        end_half_inning()               # the next batter is on the other team
    else:
        next_batter()
    return jsonify({'success': True})

@app.route('/api/change-inning', methods=['POST'])
def api_change_inning():
    if cancel_advance() != 'inning_change' or not undo_history:
        save_state_to_history()
    end_half_inning()
    return jsonify({'success': True, 'game_final': game_state.get('game_final', False)})

def end_half_inning():
    """Change sides, or end the game when the home team leads after the top of the last inning or later."""
    game_state['walk_off'] = False          # nothing is waiting any more
    if (game_state['top_inning'] and game_state['inning'] >= regulation()
            and game_state['home']['score']['R'] > game_state['away']['score']['R']):
        finish_game()
        print(f"[Game Final] Home leads after top of {game_state['inning']}, no bottom half needed")
    else:
        change_inning()

def finish_game():
    """The game ends in this half inning."""
    _snapshot_inning_runs()
    game_state['game_final'] = True
    finish_batter()
    count_left_on()
    game_state['outs'] = 0
    clear_count()
    game_state['bases'] = empty_bases()
    trigger_vmix_bases()
    game_over()

def game_over():
    """However it ended, put it in the highlight log and save it."""
    if setup_state()['complete']:
        safely('The highlight log', lambda: log_highlight('final', f'Final: {score_words()}'))
    threading.Thread(target=auto_save_final, daemon=True).start()

@app.route('/api/end-game', methods=['POST'])
def end_game():
    """For a game that is called by rain or darkness. Undo brings it back."""
    if not _game_started():
        raise NotRight('The game has not started yet')
    if game_state.get('game_final'):
        return jsonify({'success': True})
    waiting = cancel_advance()
    if waiting != 'inning_change' or not undo_history:
        save_state_to_history()
    if waiting == 'inning_change':
        end_half_inning()               # the third out is in already, and undo goes back to before it
    between = half_over()
    if between and not game_state.get('game_final'):
        # Nothing has happened since the last half, so that is where the game ended
        game_state['inning'], game_state['top_inning'] = between
        game_state['game_final'] = True
        game_over()
    elif not game_state.get('game_final'):
        finish_game()
    with _break_lock:
        if _break['timer'] or _break['due']:
            end_break()                 # due up goes, and the scorebug says final
    print(f"[Game Final] Ended by hand in inning {game_state['inning']}")
    return jsonify({'success': True})

def finish_batter():
    """At the end of a half, move on to who leads off next time. A batter whose turn was cut
    short by a runner making the third out leads off again."""
    team = batting_team()
    if not game_state.get('batter_leads_off'):
        turn_over(team['lineup'][team['current_batter_index']])
    practice_turn(half_over=True)
    _live_wake.set()
    if not game_state.get('batter_leads_off'):
        team['current_batter_index'] = (team['current_batter_index'] + 1) % 9
    game_state['batter_done'] = game_state['batter_leads_off'] = False

def batter_is_done(result):
    global _batter_done_at
    _batter_done_at = time.time()
    game_state['batter_done'] = True
    game_state['last_play'] = {'batter': batting_team()['current_batter_index'], 'result': result}

def record_at_bat(result, is_out=False, is_hit=False):
    """Give the current batter a result, and the pitcher the pitch that ended it."""
    pitcher = active_pitcher()
    # Every at-bat ends on a strike except a walk or a hit batter
    if pitcher and result not in ('BB', 'HBP'):
        pitcher['strikes'] = pitcher.get('strikes', 0) + 1

    team = batting_team()
    batter = team['lineup'][team['current_batter_index']]
    left_with_two = (game_state.get('strikeout_to') or {}).get('sub')
    if result == 'K' and left_with_two is not None:
        batter = team['substituted_players'][left_with_two]
    batter_is_done(result)
    is_ab = result not in NON_AB_STATS
    batter['plate_appearances'] = batter.get('plate_appearances', 0) + 1
    if is_ab:
        batter['at_bats'] += 1
    if is_hit:
        batter['hits'] += 1
        team['score']['H'] += 1
        check_milestones_for_player(batter, delta_h=1)
    batter['game_stats'][result] = batter['game_stats'].get(result, 0) + 1
    batter.setdefault('at_bat_log', []).append({
        'result': result,
        'inning': game_state['inning'],
        'half': 'top' if game_state['top_inning'] else 'bottom',
        'is_hit': is_hit,
        'is_ab': is_ab,
    })
    if is_out:
        add_out()

def runner_label(team, player):
    """How a player is shown on base: the last name, with more only if a teammate shares it."""
    name = (player.get('name') or '').strip()
    last = last_name(name)
    if not last:
        return 'Runner'
    same = [p for p in team['lineup'] if p is not player and last_name(p.get('name')).lower() == last.lower()]
    if not same:
        return last
    others = [(p.get('name') or '').strip().lower() for p in same]
    if not any(o[:1] == name[:1].lower() for o in others):
        return f'{name[0]}. {last}'
    return name if name.lower() not in others else f"{name} #{player.get('number', '')}"

def batter_label():
    team = batting_team()
    return runner_label(team, team['lineup'][team['current_batter_index']])

@contextmanager
def keep_runners(team):
    """Wrap a lineup change. A runner whose name is corrected, or who is replaced by a pinch
    runner in the same spot, stays on base under the right name."""
    bases, on_base = game_state['bases'], {}
    if team is batting_team():
        for base, label in bases.items():
            player = find_runner(team, label)
            if player:
                on_base[base] = (player, next(i for i, p in enumerate(team['lineup']) if p is player))
    yield
    owners = game_state.setdefault('put_on_by', {})
    before = dict(owners)
    for base, (player, spot) in on_base.items():
        if not any(p is player for p in team['lineup']):
            player = team['lineup'][spot]
        old, bases[base] = bases[base], runner_label(team, player)
        if old == game_state.get('placed'):
            game_state['placed'] = bases[base]
        owners[bases[base]] = before.get(old, '')


def force_runners(rbi=True):
    """Batter takes first; only runners who are forced move up."""
    team = batting_team()
    bases = game_state['bases']
    if all(bases.values()):
        score_runner(team, bases['third'], team['lineup'][team['current_batter_index']] if rbi else None)
    if bases['first']:
        if bases['second']:
            bases['third'] = bases['second']
        bases['second'] = bases['first']
    bases['first'] = batter_label()
    put_on(bases['first'])
    clear_count()
    trigger_vmix_bases()

def find_runner(team, runner_name):
    """The player behind a name shown on base."""
    if not runner_name:
        return None
    return (next((p for p in team['lineup'] if p.get('name') and runner_label(team, p) == runner_name), None)
            or next((p for p in team['lineup'] if last_name(p.get('name')) == runner_name), None))

def credit_run_to_runner(team, runner_name):
    player = find_runner(team, runner_name)
    if player:
        player['runs'] = player.get('runs', 0) + 1
        check_milestones_for_player(player, delta_r=1)

def rbi_batter(team):
    """Who gets the RBI when a runner is moved home by hand: the batter in the last play, or
    the one at the plate if there is a count on them. None after a double play."""
    if game_state['balls'] or game_state['strikes']:
        return team['lineup'][team['current_batter_index']]
    play = game_state.get('last_play')
    if not play:
        return team['lineup'][(team['current_batter_index'] - 1) % 9]
    return None if play['result'] in ('GIDP', 'IN_PLAY') else team['lineup'][play['batter']]

def credit_rbi(count, batter):
    batter['rbi'] = batter.get('rbi', 0) + count

def advance_bases_hit(bases):
    """Move everyone up by the length of the hit and score whoever gets home."""
    team = batting_team()
    batter = team['lineup'][team['current_batter_index']]
    order = ('first', 'second', 'third')
    moved = empty_bases()
    scored = []
    for i in (2, 1, 0):
        runner = game_state['bases'][order[i]]
        if not runner:
            continue
        if i + bases > 2:
            scored.append(runner)
            credit_run_to_runner(team, runner)
        else:
            moved[order[i + bases]] = runner
    moved[order[bases - 1]] = batter_label()
    runs = len(scored)
    if runs:
        team['score']['R'] += runs
        charge_runs(scored)
        credit_rbi(runs, batter)
        check_milestones_for_player(batter, delta_rbi=runs)
    game_state['bases'] = moved
    put_on(moved[order[bases - 1]])
    clear_count()
    trigger_vmix_bases()

def turn_over(batter):
    """Count the batter's trips here, to tell when the CBL has posted one that isn't scored yet."""
    batter['turns'] = batter.get('turns', 0) + 1
    batter.pop('cbl_posted', None)

def next_batter():
    if batting_team()['lineup']:
        turn_over(batting_team()['lineup'][batting_team()['current_batter_index']])
    practice_turn()
    _live_wake.set()                    # look for the finished at-bat in the CBL box score now
    team = batting_team()
    game_state['batter_done'] = False
    if team['lineup']:
        team['current_batter_index'] = (team['current_batter_index'] + 1) % 9
    clear_count()

def auto_save_final():
    """Save the game to disk when it goes final."""
    if is_practice():
        return
    try:
        with changing_game():
            game = {**copy.deepcopy(game_state), 'game_final': True}
        print(f"[Game Final] Saved {write_saved_game(game, 'FINAL')}")
    except Exception as e:
        print(f"[Game Final] Auto-save failed: {e}")


def _snapshot_inning_runs():
    """Record runs scored in the half-inning that just ended.

    Called from change_inning() BEFORE the side/inning flips. Uses the running
    total minus what was already banked, so it stays correct even if runs were
    added manually or via undo.
    """
    side = 'away' if game_state['top_inning'] else 'home'
    team = game_state[side]
    idx  = game_state['inning'] - 1
    if idx < 0:
        return
    runs = team.setdefault('inning_runs', [])
    while len(runs) <= idx:
        runs.append(0)
    banked = sum(runs[:idx]) + sum(runs[idx+1:])
    runs[idx] = max(0, (team['score']['R'] or 0) - banked)

def build_linescore():
    """Build the linescore: only innings that have actually been played or are
    in progress, plus R/H/E and team branding."""
    away, home = game_state['away'], game_state['home']
    a_runs = list(away.get('inning_runs') or [])
    h_runs = list(home.get('inning_runs') or [])

    # Show only innings reached so far — grows a box as each inning starts.
    n = max(game_state['inning'], len(a_runs), len(h_runs), 1)

    def cells(runs, is_home):
        out = []
        for i in range(n):
            inn = i + 1
            if inn < game_state['inning']:
                # Completed inning. Home may not have batted in a walk-off/final.
                out.append(str(runs[i]) if i < len(runs) else ('X' if is_home else '0'))
            else:
                # Current inning
                batting_home = not game_state['top_inning']
                if is_home == batting_home:
                    team   = home if is_home else away
                    banked = sum(runs[:i]) + sum(runs[i+1:])
                    out.append(str(max(0, (team['score']['R'] or 0) - banked)))
                elif is_home:
                    out.append('')      # home hasn't batted yet this inning
                else:
                    out.append(str(runs[i]) if i < len(runs) else '0')
        return out

    a_assets = get_team_assets(away.get('name', ''))
    h_assets = get_team_assets(home.get('name', ''))

    return {
        'innings':    list(range(1, n + 1)),
        'away_name':  away.get('name', 'Away'),
        'home_name':  home.get('name', 'Home'),
        'away_abbr':  away.get('abbr', 'AWY'),
        'home_abbr':  home.get('abbr', 'HOM'),
        'away_line':  cells(a_runs, False),
        'home_line':  cells(h_runs, True),
        'away_R': away['score']['R'], 'away_H': away['score']['H'], 'away_E': away['score']['E'],
        'home_R': home['score']['R'], 'home_H': home['score']['H'], 'home_E': home['score']['E'],
        'inning':     game_state['inning'],
        'top_inning': game_state['top_inning'],
        'game_final': game_state.get('game_final', False),
        # Branding
        'away_logo':      a_assets['logo'],
        'home_logo':      h_assets['logo'],
        'away_primary':   a_assets['primary'],
        'away_secondary': a_assets['secondary'],
        'home_primary':   h_assets['primary'],
        'home_secondary': h_assets['secondary'],
        # Contrast-safe versions for text on the light linescore background
        'away_text':      readable_on_light(a_assets['primary']),
        'home_text':      readable_on_light(h_assets['primary']),
    }

def count_left_on():
    """Add whoever is still on base to the batting team's left on base, as its half ends."""
    batting_team()['lob'] = batting_team().get('lob', 0) + sum(1 for runner in game_state['bases'].values() if runner)

def change_inning():
    # Bank the runs from the half-inning that just ended, before anything flips
    _snapshot_inning_runs()
    ended, was_bottom = game_state['inning'], not game_state['top_inning']

    count_left_on()

    # The team that just hit starts with its next batter when it comes back up
    finish_batter()

    game_state['outs'] = 0
    game_state['last_play'] = None
    clear_count()

    # A finished game stays on the inning it ended in
    away_runs, home_runs = game_state['away']['score']['R'], game_state['home']['score']['R']
    game_state['game_final'] = was_bottom and ended >= regulation() and home_runs != away_runs
    if not game_state['game_final']:
        game_state['top_inning'] = was_bottom
        if was_bottom:
            game_state['inning'] += 1
    game_state['last_half'] = {'inning': ended, 'top': not was_bottom, 'next': batting_team()['current_batter_index'], 'at': time.time()}

    if not game_state['game_final']:
        return start_half()
    game_state['bases'] = empty_bases()
    trigger_vmix_bases()
    game_over()
    print(f"[Game Final] {game_state['away']['name']} {away_runs} - {game_state['home']['name']} {home_runs}")


# ============================================================================
# CURRENT BATTER GRAPHIC
# One data source that follows whoever is up. The operator picks which numbers
# it shows and whether the graphic uses the full or the single-line layout.
# ============================================================================
STAT_PICKS = ['AVG', 'OBP', 'SLG', 'OPS', 'HR', 'RBI', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G']
PANEL_SOURCES = ('auto', 'season', 'last_season', 'career', 'today', *graphics.RECENT, 'other', 'info')
MAX_STAT_SLOTS = 4
STAT_ROWS = 6                  # rows in the file; 5 and 6 stay blank so the rows after them don't move in vMix
NO_STAT = '-'

# What the Game tab says the batter's lower third shows. It stays that way for every batter until it is changed
batter_graphic = {
    'source': 'auto',
    'games':  'last_5',        # the number of games picked last
    'stats':  {},              # source -> the stats picked for it. One pick covers any number of games
    'layout': 'full',          # 'full' or 'single'
}

def panel_offers(source):
    """The stats that can be picked for a source, none when it chooses its own."""
    offers = {} if source == 'other' else graphics.CATALOG['bat'].get(source, {})
    # The title says how many games it was, and H-AB has the at-bats
    skip = ('AB', 'G') if source in graphics.RECENT else ()
    return [k for k in ('H-AB', *STAT_PICKS, 'K') if k in offers and k not in skip]

def panel_stats(source):
    mine = batter_graphic['stats'].get('games' if source in graphics.RECENT else source)
    return list(mine or USUAL['bat'].get(source, ()))

def panel_state():
    """The batter's lower third, for the pages."""
    source = batter_graphic['source']
    return {**batter_graphic, 'stats': panel_stats(source), 'offers': panel_offers(source)}

def batter_graphic_problem(choice):
    """What is wrong with a change to the batter's lower third, or ''."""
    source = choice.get('source', batter_graphic['source'])
    if source not in PANEL_SOURCES:
        return 'Unknown stat source'
    if 'layout' in choice and choice['layout'] not in ('full', 'single'):
        return 'Unknown layout'
    if 'stats' in choice:
        stats, offers = choice['stats'], panel_offers(source)
        if not offers:
            return 'Choose which numbers to show first'
        if not isinstance(stats, list) or not 1 <= len(stats) <= MAX_STAT_SLOTS or any(st not in offers for st in stats) or any(stats.count(st) > 1 for st in stats):
            return f'Pick 1 to {MAX_STAT_SLOTS} stats'
    return ''

def change_batter_graphic(choice):
    source = choice.get('source', batter_graphic['source'])
    batter_graphic.update({k: choice[k] for k in ('source', 'layout') if k in choice})
    if source in graphics.RECENT:
        batter_graphic['games'] = source
    if 'stats' in choice:
        batter_graphic['stats'] = {**batter_graphic['stats'], 'games' if source in graphics.RECENT else source: list(choice['stats'])}

def read_batter_graphic(saved):
    """Pick up the saved choice, leaving out anything that isn't right. Before it ran the lower third, stats was one list for every source."""
    if not isinstance(saved, dict):
        return
    stats = saved.get('stats')
    old = not isinstance(stats, dict)
    changes = [{'layout': saved.get('layout')}, *([{'source': 'season', 'stats': stats}, {'source': 'auto'}] if old else
               [*({'source': batter_graphic['games'] if k == 'games' else k, 'stats': v} for k, v in stats.items()), {'source': saved.get('games')}, {'source': saved.get('source')}])]
    for change in changes:
        if not batter_graphic_problem(change):
            change_batter_graphic(change)

read_batter_graphic(_cfg.get('batter_graphic'))

_last_season_cache = {}        # season -> stats by plain name
_last_season_rosters = {}      # season -> players by team

def load_last_season():
    season = LAST_SEASON
    if season not in _last_season_cache:
        loaded = _fetch_batting_season(season)
        if loaded:
            _last_season_rosters[season] = loaded[0]
            _last_season_cache[season] = loaded[1]
    return season in _last_season_cache

def last_season_stats(name):
    """Last season's line for a player, or None.

    vMix polls the batter file several times a second, so this never waits on
    the network: the first call starts a background load.
    """
    season = LAST_SEASON
    if season not in _last_season_cache:
        _in_background(('batting', season), load_last_season)
        return None
    return season_row(_last_season_cache[season], name)

def current_batter():
    """(side, player) for whoever is up."""
    side = 'away' if game_state['top_inning'] else 'home'
    team = game_state[side]
    if not team['lineup']:
        return side, None
    return side, team['lineup'][team['current_batter_index'] % len(team['lineup'])]

def career_kind(role):
    return 'batting' if role == 'bat' else 'pitching'

def played(line, role):
    """At-bats, or outs for a pitcher."""
    line = line or {}
    return line.get('season_ab') or 0 if role == 'bat' else cbl_feed.outs_from_ip(float(line.get('season_ip') or 0))

def older_line(t, role):
    """One season out of a career, in the shape of a season's stats. What the CBL doesn't give is None."""
    if role == 'bat':
        ab, h = t['career_ab'], t['career_h']
        bases = h + t['career_2b'] + 2 * t['career_3b'] + 3 * t['career_hr']
        return {'season_avg': _fmt_avg(h, ab), 'season_obp': None, 'season_slg': _fmt_avg(bases, ab), 'season_ops': None if t.get('ops') is None else strip_leading_zero(t['ops']),
                'season_bb': None, 'season_gp': t['career_games'] or None, **{f'season_{k}': t[f'career_{k}'] for k in ('ab', 'h', 'hr', 'rbi', '2b', '3b', 'sb', 'runs')}}
    outs = t['outs']
    return {'season_era': 27 * t['career_er'] / outs if outs else 0, 'season_whip': 3 * (t['career_bb'] + t['career_h_allowed']) / outs if outs else 0,
            'season_ip': cbl_feed.ip_from_outs(outs), 'season_games': None if t.get('games_unknown') else t['career_p_games'], 'season_saves': None,
            **{f'season_{k}': t[f'career_{k}'] for k in ('w', 'l', 'k', 'bb', 'gs')}}

def last_in_cbl(name, role):
    """(year, line) for the latest season before this one that they played in the CBL, or (0, None). It never waits for the CBL."""
    line, kind, last = (last_season_stats if role == 'bat' else last_season_pitching)(name), career_kind(role), _num(season_year(LAST_SEASON))
    if played(line, role):
        return last, line
    if name and career_ready(kind) and LAST_SEASON in (_last_season_cache if role == 'bat' else _last_season_arms):
        seasons = _career_seasons.get(kind, {})
        years = seasons.get(cbl_feed.match_name(name, seasons), {}).get('years', {})
        year = max((y for y, t in years.items() if y < last and (t['career_ab'] if role == 'bat' else t['outs'])), default=0)
        if year:
            return year, older_line(years[year], role)
    return 0, None

def batter_stat_line(p, source, last=None):
    """Every pickable stat for one source. Unknown values come back as '-'."""
    gs = p.get('game_stats', {})
    today = {'AB': p.get('at_bats', 0), 'H': p.get('hits', 0), 'R': p.get('runs', 0),
             'RBI': p.get('rbi', 0), 'SB': p.get('sb', 0), '2B': gs.get('2B', 0),
             '3B': gs.get('3B', 0), 'HR': gs.get('HR', 0), 'BB': gs.get('BB', 0), 'G': 1}
    today = {k: v or 0 for k, v in today.items()}
    line = dict.fromkeys(STAT_PICKS, NO_STAT)

    if source == 'today':
        # The rate helpers read season_* too, so give them today's numbers alone
        only_today = {k: v for k, v in p.items() if not k.startswith('season_')}
        line.update(today)
        line.update({'AVG': format_combined_avg(only_today), 'OBP': format_combined_obp(only_today),
                     'SLG': format_combined_slg(only_today), 'OPS': format_combined_ops(only_today)})
    elif source == 'season':
        base = {'AB': 'season_ab', 'H': 'season_h', 'R': 'season_r', 'RBI': 'season_rbi', 'SB': 'season_sb',
                '2B': 'season_2b', '3B': 'season_3b', 'HR': 'season_hr', 'BB': 'season_bb'}
        for stat, key in base.items():
            if key in p:
                line[stat] = (p.get(key) or 0) + today[stat]
        if p.get('season_gp'):
            line['G'] = p['season_gp']
        line.update({'AVG': format_combined_avg(p), 'OBP': format_combined_obp(p),
                     'SLG': format_combined_slg(p), 'OPS': format_combined_ops(p)})
    elif source == 'last_season':
        st = last or last_season_stats(p.get('name'))
        if st:
            line.update({'AVG': st['season_avg'], 'OBP': st['season_obp'], 'SLG': st['season_slg'],
                         'OPS': st['season_ops'], 'HR': st['season_hr'], 'RBI': st['season_rbi'],
                         'H': st['season_h'], '2B': st['season_2b'], '3B': st['season_3b'],
                         'R': st['season_runs'], 'SB': st['season_sb'], 'BB': st['season_bb'],
                         'AB': st['season_ab'], 'G': st['season_gp']})
            line.update({k: NO_STAT for k, v in line.items() if v is None})
    elif source == 'career' and p.get('career_games'):
        base = {'AB': 'career_ab', 'H': 'career_h', 'R': 'career_runs', 'RBI': 'career_rbi', 'SB': 'career_sb',
                '2B': 'career_2b', '3B': 'career_3b', 'HR': 'career_hr'}
        for stat, key in base.items():
            if key in p:
                line[stat] = (p.get(key) or 0) + today[stat]
        line['G'] = p['career_games']
        line['AVG'] = _fmt_avg(line['H'], line['AB']) if line['AB'] else '.000'
    return line

def batter_stat_title(p, source, line):
    """Heading for the stats on screen, e.g. '2025 Season (34 Games)'."""
    games = line['G']
    suffix = '' if games in (NO_STAT, 0) else f" ({games} {'Game' if games == 1 else 'Games'})"
    if source == 'today':
        return 'Today'
    if source == 'career':
        return f'Career{suffix}' if suffix else 'No Career Stats'
    if source == 'last_season':
        year = season_year(LAST_SEASON)
        return f'{year} Season{suffix}' if suffix else f'No {year} Stats'
    return f'This Season{suffix}'

def cbl_photo(team_name, name):
    """The CBL's newest photo of a player: this season's, which only comes once they have played, then the one on its list of players,
    then last season's. '' when it has none."""
    from_stats = lambda *rows: next((r['headshotUrl'] for r in rows if r and r.get('headshotUrl')), '')
    return (from_stats(season_row(_batting_cache_full, name), season_row(_pitching_season_cache_full, name)) or people.photo(name, team_name)
            or from_stats(last_season_stats(name), last_season_pitching(name)))

def headshot_path(team, name):
    """An uploaded headshot if there is one, otherwise the CBL's, with the background removed."""
    if not name:
        return ''
    saved = team_library.find(team['name'])
    shot = team_library.headshot(saved['id'], name) if saved else None
    return headshots.ready(shot['path'] if shot else cbl_photo(team['name'], name), name)

def action_photos(team_name, name):
    """A player's action photos that have had their background removed, newest first."""
    saved = team_library.find(team_name) if name else None
    ready = [cut_out(headshots.ready(a['path'], name, whole=True)) for a in team_library.action_photos(saved['id'], name)] if saved else []
    return [path for path in ready if path]

def vmix_logo(team_name):
    """The team's logo as something vMix can load: the uploaded file on disk, or the CBL's web address."""
    asset = first_asset(team_library.find(team_name), 'logo')
    if asset and asset.get('faded'):
        _faded[asset['path']] = asset['faded']
    return asset['path'] if asset else get_team_assets(team_name)['logo']

def due_up_fields():
    """The next three to bat, starting with whoever is up. Once the third out is in,
    that is the other team."""
    side = 'away' if game_state['top_inning'] else 'home'
    if game_state['outs'] >= 3:
        side = 'home' if side == 'away' else 'away'
    team = game_state[side]
    brand = get_team_assets(team['name'])
    fields = {'team': team['name'], 'team_abbr': team['abbr'], 'side': side,
              'primary': brand['primary'], 'secondary': brand['secondary'], 'logo': vmix_logo(team['name'])}
    for i in range(3):
        spot = (team['current_batter_index'] + i) % 9
        p = team['lineup'][spot] if spot < len(team['lineup']) else init_player()
        name = (p.get('name') or '').strip()
        first, last = split_name(name)
        season = batter_stat_line(p, 'season')
        up_yet = bool(p.get('at_bats') or p.get('plate_appearances'))
        batter = {'name': name, 'first_name': first, 'last_name': last, 'number': p.get('number', ''),
                  'position': p.get('position', ''), 'order': spot + 1,
                  'today': f"{p.get('hits', 0)}-{p.get('at_bats', 0)}" if up_yet else '',
                  'avg': season['AVG'], 'hr': season['HR'], 'rbi': season['RBI'],
                  'headshot': headshot_path(team, name)}
        fields.update({f'batter{i + 1}_{k}': v if name or k == 'order' else '' for k, v in batter.items()})
    return fields

@app.route('/api/dueup.<fmt>')
def due_up_output(fmt):
    fields = due_up_fields()
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('dueup', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

names_said = profiles.Names(BESIDE)
roster_typed = roster_edits.Edits(BESIDE)       # what was changed on the Teams tab

def say_name(team, p):
    """How to say a player's name, or '' if it is said the way it is spelled."""
    return names_said.said(p['name'], team['name']) if p.get('name') else ''

def commentary_batter(team, p, tag='', status='', base=''):
    today, season = batter_stat_line(p, 'today'), batter_stat_line(p, 'season')
    return {'name': p.get('name', ''), 'number': p.get('number', ''), 'position': p.get('position', ''),
            'tag': tag, 'status': status, 'base': base, 'say': say_name(team, p),
            'today': [today[k] for k in ('AB', 'R', 'H', 'RBI', 'BB')] + [p.get('game_stats', {}).get('K', 0) or 0, today['SB']],
            'season': [season[k] for k in ('AVG', 'OPS', 'HR', 'RBI', 'SB')]}

def pitcher_season(p):
    """Record, ERA, WHIP and strikeouts coming into today."""
    if 'season_era' not in p:
        return [NO_STAT] * 4
    return [f"{p.get('season_w') or 0}-{p.get('season_l') or 0}", f"{p.get('season_era') or 0:.2f}",
            f"{p.get('season_whip') or 0:.2f}", p.get('season_k') or 0]

def commentary_team(side, up_side):
    team = game_state[side]
    lineup, final = team['lineup'], game_state.get('game_final')
    at_bat = up_side == side and game_state['outs'] < 3 and not final
    marks = {}
    if up_side == side and not final:
        tags = ('AT BAT', 'ON DECK', 'IN HOLE') if at_bat else ('1ST UP', '2ND UP', '3RD UP')
        for i, tag in enumerate(tags):
            marks[(team['current_batter_index'] + i) % 9] = (tag, 'up' if at_bat and i == 0 else 'due')
    on_base = {}
    if at_bat:
        for base, label in (('first', '1B'), ('second', '2B'), ('third', '3B')):
            runner = find_runner(team, game_state['bases'][base])
            if runner:
                on_base[id(runner)] = 'ON ' + label
    subs = team.get('substituted_players') or []
    batters = []
    for i, p in enumerate(lineup):
        if p.get('name'):
            batters.append(commentary_batter(team, p, *marks.get(i, ('', '')), on_base.get(id(p), '')))
        batters += [commentary_batter(team, s, 'SUBBED', 'out') for s in subs if s.get('batting_order_slot') == i + 1]
    batters += [commentary_batter(team, s, 'SUBBED', 'out') for s in subs if not s.get('batting_order_slot')]

    # Between halves this is already whoever is due to pitch next
    pitching = None
    if up_side != side and not final and team['pitchers']:
        pitching = team['pitchers'][team['current_pitcher_index']]
    pitchers = []
    for p in team['pitchers']:
        if p.get('name'):
            record, era, _, _ = pitcher_season(p)
            pitchers.append({'name': p['name'], 'number': p.get('number', ''), 'say': say_name(team, p), 'status': 'arm' if p is pitching else '',
                             'today': [format_ip(p.get('outs_recorded', 0) or 0)] + [p.get(k, 0) or 0 for k in (
                                 'hits_allowed', 'runs_allowed', 'walks', 'strikeouts', 'pitch_count', 'strikes')],
                             'season': [era, record]})

    focus = None
    if up_side == side and not final:
        p = lineup[team['current_batter_index']]
        if p.get('name'):
            season, career = batter_stat_line(p, 'season'), batter_stat_line(p, 'career')
            focus = {'kind': 'bat', 'role': 'At bat' if at_bat else 'Leading off next', 'name': p['name'],
                     'number': p.get('number', ''), 'position': p.get('position', ''),
                     'today': build_game_line(p) if p.get('plate_appearances') else 'First time up today',
                     'season': [season[k] for k in ('AVG', 'HR', 'RBI', 'OPS')],
                     'career': [career[k] for k in ('AVG', 'HR', 'RBI')] + [''] if career['AVG'] != NO_STAT else None}
    elif pitching and pitching.get('name'):
        focus = {'kind': 'pitch', 'role': 'Pitching' if game_state['outs'] < 3 else 'Pitching next', 'name': pitching['name'], 'number': pitching.get('number', ''),
                 'today': f"{format_ip(pitching.get('outs_recorded', 0) or 0)} IP, {pitching.get('pitch_count', 0) or 0} pitches, "
                          f"{pitching.get('strikeouts', 0) or 0} K, {pitching.get('walks', 0) or 0} BB",
                 'season': pitcher_season(pitching)}
    if focus:
        focus['say'] = say_name(team, focus)
    brand = get_team_assets(team['name'])
    return {'name': team['name'], 'abbr': team['abbr'], 'colour': brand['primary'], 'logo': brand['logo'],
            'r': team['score']['R'], 'h': team['score']['H'], 'e': team['score']['E'],
            'batters': batters, 'pitchers': pitchers, 'focus': focus}

BATTING_TABLE = ('G', 'AB', 'R', 'H', '2B', '3B', 'HR', 'RBI', 'SB', 'AVG', 'OPS')
PITCHING_TABLE = ('GS', 'W-L', 'IP', 'H', 'BB', 'K', 'ERA', 'WHIP')

def pitching_row(gs, w, l, outs, h, bb, k, er=None, era=None):
    runs = f'{27 * er / outs:.2f}' if outs and er is not None else era if era is not None else NO_STAT
    return [gs, f'{w}-{l}', cbl_feed.ip_from_outs(outs), h, bb, k, runs, f'{3 * (bb + h) / outs:.2f}' if outs else NO_STAT]

def player_table(p, kind):
    """[{label, note, cells}]: today, this season, each season before it and the career."""
    year, rows = season_year(SUPABASE_SEASON), []
    ready = career_ready(kind)
    career = (find_career(kind, p['name']) if ready else None) or {}
    seasons = _career_seasons.get(kind, {})
    past = seasons.get(cbl_feed.match_name(p['name'], seasons) or '', {}).get('years', {})
    if kind == 'batting':
        lines = {s: batter_stat_line(p, s) for s in ('today', 'season', 'career')}
        cells = lambda line: [line[c] for c in BATTING_TABLE]
        rows = [{'label': 'Today', 'cells': cells(lines['today'])}, {'label': year, 'cells': cells(lines['season'])}]
        of = lambda t: [t['career_games'], t['career_ab'], t['career_runs'], t['career_h'], t['career_2b'], t['career_3b'], t['career_hr'], t['career_rbi'],
                        t['career_sb'], _fmt_avg(t['career_h'], t['career_ab']), strip_leading_zero(t['ops']) if t.get('ops') is not None else NO_STAT]
        total = cells(lines['career']) if career else None
    else:
        n = lambda key: p.get(key) or 0
        today = [NO_STAT, NO_STAT, format_ip(n('outs_recorded')), n('hits_allowed'), n('walks'), n('strikeouts'), NO_STAT, NO_STAT]
        rows = [{'label': 'Today', 'cells': today}]
        if 'season_era' in p:
            line = pitching_row(n('season_gs'), n('season_w'), n('season_l'), cbl_feed.outs_from_ip(float(n('season_ip'))), n('season_h'), n('season_bb'), n('season_k'), era=f"{n('season_era'):.2f}")
            rows.append({'label': year, 'cells': line})
        of = lambda t: pitching_row(*(t[f'career_{c}'] for c in ('gs', 'w', 'l')), t['outs'], *(t[f'career_{c}'] for c in ('h_allowed', 'bb', 'k', 'er')))
        total = of({**career, 'outs': cbl_feed.outs_from_ip(float(career['career_ip']))}) if career else None
    rows += [{'label': str(y), 'note': ', '.join(dict.fromkeys(team_abbr(t) for t in past[y]['teams'] if t)), 'cells': of(past[y])}
             for y in sorted(past, reverse=True) if str(y) != year]
    if total:
        rows.append({'label': 'Career', 'cells': total})
    return {'heads': BATTING_TABLE if kind == 'batting' else PITCHING_TABLE, 'rows': rows, 'loading': not ready}

def joined(name, team_name):
    """When and from where someone who is new to a team this season came: 'December 2, in a trade from the Kitchener Panthers'.
    '' for everyone else, and while it isn't known who was here before. It never waits for the CBL."""
    roster = team_standing(team_name)
    came = (roster.get(cbl_feed.match_name(name, roster)) or {}).get('came')
    if not came:
        return ''
    day, year = datetime.strptime(came['day'], '%Y-%m-%d'), _num(season_year(SUPABASE_SEASON))
    day = f'{day:%B} {day.day}'
    if came['trade']:
        return f'{day}, in a trade' + (f" from the {came['team']}" if came['team'] else '')
    if not all([career_ready(kind) for kind in ('batting', 'pitching')]):
        return ''
    past, earlier = {}, False
    for kind in ('batting', 'pitching'):
        seasons = _career_seasons.get(kind, {})
        for y, line in seasons.get(cbl_feed.match_name(name, seasons) or '', {}).get('years', {}).items():
            if int(y) < year:
                past.setdefault(int(y), set()).update(t for t in line.get('teams', ()) if t)
        earlier = earlier or elsewhere.earlier(name, _career_found.get(kind, {}), year)
    if not past:
        return day if earlier else f'{day}, new to the CBL'
    last, teams = max(past), sorted(past[max(past)])
    if last < _num(season_year(LAST_SEASON)):
        return f'{day}, last in the CBL in {last}'
    if not teams or _match_team(team_name, CBL_TEAM_NAMES) in [_match_team(t, CBL_TEAM_NAMES) for t in teams]:
        return ''                       # signed again by the team they were with
    return f"{day}, after last season with the {' and '.join(teams)}"

@app.route('/api/player', methods=['GET', 'POST'])
def player_page():
    """One player for the pop-up on the commentators' screen. A POST keeps how to say the name."""
    if request.method == 'POST':
        d = request.json or {}
        return _slab_reply(lambda: names_said.say(str(d.get('name') or ''), d.get('say')))
    side, name, role = (request.args.get(k, '') for k in ('side', 'name', 'role'))
    team, p = player_in_game(game_state[side]['name'], name, role) if side in ('away', 'home') else (None, None)
    if not p:
        return jsonify({'error': 'That player is no longer in the lineup'}), 404
    kind = 'pitching' if role == 'pitch' else 'batting'
    row = people.row(p['name'], team['name'])
    page = people.page(row.get('csv_player_id') or row.get('id'))
    shot = team_library.headshot(saved['id'], p['name']) if (saved := team_library.find(team['name'])) else None
    other = game_state['home' if side == 'away' else 'away']['name']
    return jsonify({'name': p['name'], 'number': p.get('number', ''), 'position': 'Pitcher' if role == 'pitch' else p.get('position', ''), 'team': team['name'],
                    'colour': get_team_assets(team['name'])['primary'], 'photo': shot['url'] if shot else row.get('headshot_url') or '',
                    'say': say_name(team, p), 'own': cbl_feed.career_name(p['name']) in names_said.own,
                    'facts': [['Joined', came] for came in [safely('How they joined', lambda: joined(p['name'], team['name']), '')] if came]
                    + profiles.facts(row, page) + [['Before', other_leagues.sentence(line)] for line in [elsewhere.line(p['name'], role)] if line], 'games': profiles.games(page, kind, other), 'against': other, 'waiting': bool(row) and page is None,
                    'close': [t.split(': ', 1)[1] for t in nearly_there() if t.startswith(p['name'] + ' (')], 'table': player_table(p, kind)})

NEARLY = {'hr': 1, 'rbi': 3, 'sb': 1, 'h': 2, 'k': 5}      # how close to a milestone is worth a mention: what a good game could bring

def milestone_word(stat, count):
    """'RBI', 'home runs' or 'home run'"""
    word = MILESTONE_WORDS[stat]
    return word if word.isupper() else word.lower() if count > 1 else word.lower()[:-1]

def close_to(p, kind):
    """[(how close, 'career' or 'season', stat, total, milestone)] for a player in this game, with today counted."""
    stats, found = p.get('game_stats') or {}, []
    today = {'k': p.get('strikeouts') or 0} if kind == 'pitching' else {'hr': stats.get('HR') or 0, 'rbi': p.get('rbi') or 0, 'sb': p.get('sb') or 0, 'h': p.get('hits') or 0}
    career = (find_career(kind, p['name']) or {}) if career_ready(kind) else {}
    for stat, done in today.items():
        for span, before in (('career', career.get(f'career_{stat}')), ('season', p.get(f'season_{stat}'))):
            key = f'{span}_{stat}'
            if before is None or key not in MILESTONE_THRESHOLDS:
                continue
            total = before + done
            target = next((t for t in MILESTONE_THRESHOLDS[key][0] if t > total and t % BIG_MILESTONES[key] == 0), None)
            if target and target - total <= NEARLY[stat]:
                found.append(((target - total) / NEARLY[stat], span, stat, total, target))
    return found

def nearly_there():
    """['Al Smith (LON): 2 RBI from 100 in a career'] for whoever is in the game now. The closest come first."""
    found = []
    for side in ('away', 'home'):
        team = game_state[side]
        arm = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
        for p, kind in [*((p, 'batting') for p in team['lineup']), (arm, 'pitching')]:
            for near, span, stat, total, target in close_to(p, kind) if p.get('name') else []:
                found.append(((near, span), f"{p['name']} ({team_abbr(team['name'])}): {target - total} {milestone_word(stat, target - total)} from {target} {'in a career' if span == 'career' else 'this season'}"))
    return [text for _, text in sorted(found)]

def runs_scored():
    """[(half, what happened)] for every play that brought in a run, the latest first."""
    half, out = '', []
    for e in game_state.get('highlights') or []:
        if e['kind'] == 'inning':
            half = e['text'].replace('Bottom', 'Bot')
        elif e['kind'] in ('hr', 'run'):
            out.append((half, e['text']))
    return out[::-1]

def tonight_lines():
    """The weather, the umpires, and how the two teams have done against each other."""
    out, f, umps = [], weather.fields(setup_state()['first_pitch']), setup_state()['umpires']
    if f.get('now_temp'):
        wind = (f.get('now_wind') or '').split(',')[0]
        out.append(('Now', ', '.join(x for x in (f['now_temp'], f.get('now_condition'), wind and f'wind {wind}') if x)))
    out += [('', line) for line in series_lines(both_teams())]
    names = [umps[s].strip() for s in UMPIRE_SPOTS if umps[s].strip()]
    if names:
        out.append(('Umpires', ', '.join(names)))
    return out

def next_break_lines():
    """The break coming up, how long it is, and what to read after it."""
    if not ad_breaks.data['input']:
        return []
    n, names = next(((n, names) for n, names in ad_plan()['coming'].items() if names), (None, []))
    if n is None:
        return []
    seconds = {a['name']: a['seconds'] for a in ad_breaks.all()}
    return [(break_name(n), f"{airtime.clock(sum(seconds.get(x, 0) for x in names))}, {len(names)} ad{'' if len(names) == 1 else 's'}"),
            *(('Then read', r['name']) for r in all_reads().get(n, []) if n)]

_more = {'at': 0, 'cards': [], 'game': None}

def commentary_cards():
    """[{title, rows: [[label, text]]}] for the space under the lineups. Worked out every few seconds, as they change slowly."""
    now = (game_state.get('game_id'), game_state['away']['score']['R'], game_state['home']['score']['R'])
    if time.time() - _more['at'] < 5 and _more['game'] == now:
        return _more['cards']
    def around():
        league.refresh(SUPABASE_SEASON)
        return [(g['status'], f"{g['away']['abbr']} {g['away']['runs']}, {g['home']['abbr']} {g['home']['runs']}") for g in other_scores()]
    cards = []
    for title, make in (('Next break', next_break_lines), ('How they scored', runs_scored), ('Close to a milestone', lambda: [('', x) for x in nearly_there()]), ('Tonight', tonight_lines), ('Around the CBL', around)):
        try:
            rows = make() if setup_state()['complete'] else []
        except NothingToShow:
            rows = []
        except Exception as e:                  # one card going wrong never takes the stats down
            print(f'[Stats page] {title}: {type(e).__name__}: {e}')
            rows = []
        if rows:
            cards.append({'title': title, 'rows': rows[:12]})
    _more.update(at=time.time(), cards=cards, game=now)
    return cards

@app.route('/api/commentary')
def commentary():
    """Everything on the commentators' screen (/stats)."""
    g, top = game_state, game_state['top_inning']
    line, outs = build_linescore(), g['outs']
    # Once the third out is in, the other team is due up
    up_side = 'away' if top == (outs < 3) else 'home'
    if g.get('game_final'):
        period, count = 'FINAL', ''
    elif outs >= 3:
        period, count = f"{'MIDDLE' if top else 'END'} {ordinal(g['inning']).upper()}", ''
    else:
        period = f"{'TOP' if top else 'BOTTOM'} {ordinal(g['inning']).upper()}"
        count = f"{g['balls']}-{g['strikes']}, {outs} out"
    live = live_public_status()
    note = ''
    if live['enabled']:
        note = ('Player lines come from the CBL box score and can run a few minutes behind.' if not live['error'] else
                f"CBL box score: {live['error']}. Player lines may be behind.")
    reads, now = safely('The ad reads', reads_now, ([], False))
    return jsonify({'break': safely('The time left in the break', break_left), 'reads': reads, 'read_now': now, 'between': bool(half_over()), 'cards': safely('The commentators\' cards', commentary_cards, []),
                    'away': commentary_team('away', up_side), 'home': commentary_team('home', up_side),
                    'period': period, 'count': count, 'inning': g['inning'], 'top': top,
                    'final': bool(g.get('game_final')), 'bases': g['bases'] if outs < 3 else empty_bases(), 'note': note,
                    'line': {'innings': line['innings'], 'away': line['away_line'], 'home': line['home_line']}})

def batter_numbers(p, slab, source):
    """{stat: number} for the batter, from one of the picks on the Game tab."""
    picked = {**dict.fromkeys(STAT_PICKS, NO_STAT), **slab_values(slab, source, slab_subject(slab))} if source in graphics.RECENT or source in ON_BASE_LEAST or source == 'other' else {
        **batter_stat_line(p, 'season' if source == 'info' else source, last_in_cbl(p.get('name') or '', 'bat')[1] if source == 'last_season' else None), 'K': p.get('game_stats', {}).get('K') or 0}
    picked.setdefault('H-AB', f"{picked['H']}-{picked['AB']}")
    return picked

def offered_numbers():
    """What goes under each stat on the Game tab: this batter's own, from the numbers picked there even when the graphic has to show others."""
    p, source = current_batter()[1] or {}, batter_graphic['source']
    offers = panel_offers(source) if p.get('name') else ()
    picked = batter_numbers(p, graphics.clean(BATTER_LOWER_THIRD), source) if offers else {}
    return {s: str(picked[s]) for s in offers if picked.get(s) not in (None, '', NO_STAT)}

def current_batter_fields():
    """Field/value pairs behind /api/currentbatter.*"""
    side, p = current_batter()
    p = p or init_lineup()[0]
    team = game_state[side]
    gs = p.get('game_stats', {})
    slab, choice = settle_auto(BATTER_LOWER_THIRD)
    source, stats = (choice['source'], choice['stats']) if choice else ('season', USUAL['bat']['season'])
    picked = batter_numbers(p, slab, source)
    info = about(p, team['name']) if source == 'info' else {}
    season = batter_stat_line(p, 'season')
    name = (p.get('name') or '').strip()
    first, last = split_name(name)
    up_yet = bool(p.get('at_bats') or p.get('plate_appearances'))
    game_line = build_game_line(p) if name else 'No batter'

    fields = {
        'name': name, 'first_name': first, 'last_name': last, 'number': p.get('number', ''),
        'position': p.get('position', ''), 'batting_order': team['current_batter_index'] + 1,
        'team': team['name'], 'team_abbr': team['abbr'], 'side': side,
        'headshot': headshot_path(team, name),

        # Follows the operator's selection
        'layout': batter_graphic['layout'],
        'stat_source': source,
        'stat_title': 'Player Info' if info else (choice or {}).get('label') or (
            slab_label(p.get('name') or '', team['name'], source) or batter_stat_title(p, 'season' if source == 'info' else source, picked)),
    }
    if info:
        stats, picked = list(info), info
    # Always write every slot, so vMix clears the ones not in use
    for i in range(STAT_ROWS):
        stat = stats[i] if i < len(stats) else None
        fields[f'stat_headline_{i+1}'] = stat or ''
        fields[f'stat_{i+1}'] = picked[stat] if stat else ''
    fields['single_line'] = game_line if source == 'today' and not info else '   '.join(
        str(picked[s]) if info or s == 'H-AB' else f'{picked[s]} {s}' for s in stats if picked[s] != NO_STAT)
    fields['lt_bar'] = (fields['stat_title'] if info or (choice or {}).get('label') else build_lt_bar(p) if source == 'season' else
                        game_line if source == 'today' else fields['stat_title'])

    # Same fields as the old home/away batter files: today plus this season
    fields.update({
        'at_bats': p.get('at_bats', 0), 'plate_appearances': p.get('plate_appearances', 0),
        'hits': p.get('hits', 0), 'rbi': p.get('rbi', 0), 'runs': p.get('runs', 0), 'sb': p.get('sb', 0),
        'avg': season['AVG'], 'game_line': game_line,
        'batter_stat': f"{p.get('hits', 0)}-{p.get('at_bats', 0)}" if up_yet else season['AVG'],
        'season_avg': season['AVG'], 'season_obp': season['OBP'], 'season_ops': season['OPS'],
        'season_rbi': season['RBI'], 'season_hr': season['HR'], 'season_sb': season['SB'],
        'new_avg': season['AVG'], 'new_obp': season['OBP'], 'new_ops': season['OPS'],
        'new_hr': season['HR'], 'new_rbi': season['RBI'],
        'singles': gs.get('1B', 0), 'doubles': gs.get('2B', 0), 'triples': gs.get('3B', 0),
        'homeruns': gs.get('HR', 0), 'walks': gs.get('BB', 0), 'strikeouts': gs.get('K', 0),
        'ground_outs': gs.get('GO', 0), 'fly_outs': gs.get('FO', 0), 'gidp': gs.get('GIDP', 0),
        'hbp': gs.get('HBP', 0), 'sacrifices': gs.get('SAC', 0),
        **{k: gs.get(k, 0) for k in ('1B', '2B', '3B', 'HR', 'BB', 'K')},
    })
    # One title serves both teams, so it needs the look of whoever is batting
    brand = get_team_assets(team['name'])
    fields.update({'team_colour': brand['primary'], 'team_colour_2': brand['secondary'],
                   'team_logo': vmix_logo(team['name'])})
    return fields

@app.route('/api/currentbatter.<fmt>')
def current_batter_output(fmt):
    fields = current_batter_fields()
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('batter', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

def parse_vmix_command(text):
    """Turn a pasted vMix command into request parameters.

    Accepts a full API URL, 'Function=X&Input=Y&SelectedName=Z', or
    'X&Input=Y&SelectedName=Z'. The PC address always comes from Settings.
    """
    text = text.strip()
    query = text.split('?', 1)[1] if '?' in text else text
    if not re.match(r'function=', query, re.I):
        query = 'Function=' + query
    params = parse_qsl(query, keep_blank_values=True)
    if not params or not re.fullmatch(r'[A-Za-z0-9]+', params[0][1]):
        raise ValueError(f'Not a vMix command: {text}')
    return params

def send_vmix_commands(commands):
    """Send commands in order. Returns {'sent', 'total', 'error'}."""
    result = {'sent': 0, 'total': len(commands), 'error': ''}
    if not commands:
        return result
    if not vmix_config['enabled']:
        result['error'] = 'vMix triggers are turned off'
        return result
    url = f"http://{vmix_config['host']}:{vmix_config['port']}/api/"
    for command in commands:
        try:
            # vMix wants %20 for spaces in input names, not +
            query = urlencode(parse_vmix_command(command), quote_via=quote)
            resp = http_requests.get(f'{url}?{query}', timeout=2)
            if not resp.ok:
                result['error'] = f'vMix rejected: {command}'
                break
            result['sent'] += 1
        except ValueError as e:
            result['error'] = str(e)
            break
        except Exception:
            result['error'] = f"vMix did not answer at {vmix_config['host']}:{vmix_config['port']}"
            break
    return result

@app.route('/api/batter-graphic', methods=['GET'])
def get_batter_graphic():
    return jsonify({**panel_state(), 'numbers': safely('The numbers under the stats', offered_numbers, {}), 'max_slots': MAX_STAT_SLOTS, 'preview': current_batter_fields(), 'note': panel_note()})

@app.route('/api/batter-graphic', methods=['POST'])
def set_batter_graphic():
    """Change what the batter's lower third shows, the stats picked for it, or the vMix title's layout."""
    data = request.json or {}
    problem = batter_graphic_problem(data)
    if problem:
        return jsonify({'success': False, 'error': problem}), 400
    change_batter_graphic(data)
    if 'source' in data or 'stats' in data:             # takes over from a pick made for this batter alone, and shows at once if it is up
        _auto_mine.pop('bat', None)
        for screen in [n for n, c in list(_auto_up.items()) if c['role'] == 'bat']:
            _auto_up.pop(screen, None)
    with contextlib.suppress(OSError):         # the graphic still changes. Game day says what could not be saved
        save_config({'batter_graphic': batter_graphic})
    # Picking a layout always sends its commands, even if already selected, so
    # the operator can tap again if vMix was not ready the first time.
    vmix = None
    if 'layout' in data:
        vmix = send_vmix_commands(vmix_config['single_line_commands' if data['layout'] == 'single'
                                              else 'full_layout_commands'])
    return jsonify({'success': True, **panel_state(), 'numbers': safely('The numbers under the stats', offered_numbers, {}), 'vmix': vmix, 'preview': current_batter_fields(), 'note': panel_note()})


# ============================================================================
# TEAM LIBRARY
# ============================================================================
CBL_TEAM_NAMES = {
    'BARRIEBAYCATS': ('Barrie Baycats', 'BAR'), 'BRANTFORDREDSOX': ('Brantford Red Sox', 'BRA'),
    'CHATHAMKENTBARNSTORMERS': ('Chatham-Kent Barnstormers', 'CKB'), 'GUELPHROYALS': ('Guelph Royals', 'GUE'),
    'HAMILTONCARDINALS': ('Hamilton Cardinals', 'HAM'), 'KITCHENERPANTHERS': ('Kitchener Panthers', 'KIT'),
    'LONDONMAJORS': ('London Majors', 'LDN'), 'TORONTOMAPLELEAFS': ('Toronto Maple Leafs', 'TOR'),
    'WELLANDJACKFISH': ('Welland Jackfish', 'WEL'),
}

def supplied_files(team):
    """What a team has without uploading anything, for its page on the Teams tab: the CBL's logos and what comes with the scoreboard.
    They are linked, not copied, so a new one from the CBL shows by itself. replaced: an upload is used in its place."""
    team_id = _match_team(team['name'], CBL_TEAM_NAMES)
    if not team_id:
        return []
    cbl, mine = _team_assets.get(team_id) or {}, {a['kind'] for a in team['assets'] if not a.get('look')}
    if not _team_assets_loaded:
        _in_background('assets', _load_team_assets)
    broadcast, light = brand.usual_logo(team_id), brand.usual_logo(team_id, light=True)
    wipe = next((w for w in wipes.all() if w['team'] == team_id), None)
    art = lambda kind: f'/assets/art/{kind}-{team_id}' if league_art(f'{kind}-{team_id}') else ''
    dark = dark_logo(team_id, cbl)
    made_here = dark.startswith(LOGOS)
    found = [('Logo', 'logo', cbl.get('logo', ''), 'light', 'From the CBL'),
             ('Logo for dark backgrounds', 'logo_alt', web_picture(dark) if made_here else dark if dark != cbl.get('logo') else '', 'dark', ('The usual one with its colours swapped' if made_here else 'From the CBL') + '. The scorebug uses it'),
             ('Wordmark', 'wordmark', art('wordmark'), 'dark', 'Home runs use it'),
             ('Background', 'background', cbl.get('coverImage', ''), 'dark', 'From the CBL'),
             ('Broadcast logo', '', art('broadcast') if broadcast else '', 'dark', 'Change it under Settings'),
             ('Broadcast logo for light backgrounds', '', art('broadcastlight') if light and light != broadcast else '', 'light', 'Change it under Settings'),
             ('City drawing', '', art('city'), 'light', 'The CBL look uses it'),
             ('Replay wipe', '', f"/assets/wipe/{wipe['id']}.jpg" if wipe else '', 'dark', 'For vMix or OBS')]
    return [{'name': name, 'kind': kind, 'url': url, 'paper': paper, 'about': about, 'get': '/assets' if name == 'Replay wipe' else f'{url}?save' if url.startswith('/assets/art/') else url,
             'replaced': kind in mine or kind == 'logo_alt' and 'logo' in mine} for name, kind, url, paper, about in found if url]

@app.route('/api/teams', methods=['GET'])
def list_teams():
    """Saved teams first, then CBL teams that have not been saved yet."""
    teams = team_library.list()
    have = {name_key(t['name']) for t in teams}
    # The CBL's list still has teams that no longer play, so only the ones named here are offered
    known = {tid: ((_team_assets.get(tid) or {}).get('teamName') or name, abbr) for tid, (name, abbr) in CBL_TEAM_NAMES.items()}
    for tid, (name, abbr) in sorted(known.items(), key=lambda kv: kv[1][0]):
        if name and name_key(name) not in have:
            colors = CBL_TEAM_COLORS.get(tid, DEFAULT_TEAM_COLORS)
            looks, files = supplied_looks(name)
            teams.append({'id': '', 'name': name, 'abbr': abbr or name[:3].upper(), 'saved': False,
                          'primary': colors['primary'], 'secondary': colors['secondary'], 'assets': files, 'looks': looks, 'wearing': team_library.wearing(name)})
    for t in teams:
        t['feed_logo'] = (_team_assets.get(_match_team(t['name'], CBL_TEAM_NAMES)) or {}).get('logo', '')
        t['supplied'] = safely('Team files', lambda: supplied_files(t), [])
    return jsonify({'teams': teams, 'kinds': ASSET_KINDS})

@app.route('/api/teams', methods=['POST'])
def save_team():
    try:
        return jsonify({'success': True, 'team': team_library.save(request.json or {})})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/teams/<team_id>', methods=['DELETE'])
def delete_team(team_id):
    return jsonify({'success': team_library.delete(team_id)})

@app.route('/api/teams/<team_id>/assets', methods=['POST'])
def upload_team_asset(team_id):
    upload = request.files.get('file')
    if not upload or not upload.filename:
        return jsonify({'success': False, 'error': 'Choose a file first'}), 400
    kind, label = request.form.get('kind', 'other'), request.form.get('label', '')
    if kind == 'action' and not label.strip():
        return jsonify({'success': False, 'error': "Type the player's name as the label first"}), 400
    try:
        asset = team_library.add_asset(team_id, upload, kind, label, request.form.get('look', ''))
        if kind == 'action':
            headshots.ready(asset['path'], label, whole=True)       # its background is gone by the time it is wanted
        return jsonify({'success': True, 'asset': asset})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/teams/photos')
def team_photos():
    """Everyone on a team and which photos there are of them, for the checklist on the Teams tab."""
    team_name = request.args.get('team', '').strip()
    if not team_name:
        return jsonify({'players': [], 'strays': []})
    players = {plain(p['name']): {k: str(p.get(k) or '') for k in ('name', 'number', 'position')} for p in roster_players(team_name)}
    listed = set(players)
    for side in ('away', 'home'):               # someone new can be in tonight's lineup before the CBL lists them
        if _norm_team_id(game_state[side]['name']) == _norm_team_id(team_name):
            for p in game_state[side]['lineup'] + game_state[side]['pitchers']:
                if p.get('name'):
                    players.setdefault(plain(p['name']), {'name': p['name'], 'number': str(p.get('number') or ''), 'position': str(p.get('position') or '')})
    saved = team_library.find(team_name)
    labels = {kind: Counter(name_key(a['label']) for a in (saved or {}).get('assets', []) if a['kind'] == kind) for kind in ('action', 'headshot')}
    for p in players.values():
        key = name_key(p['name'])
        p.update(action=labels['action'][key], headshot='yours' if labels['headshot'][key] else 'cbl' if cbl_photo(team_name, p['name']) else '')
    off = {plain(p['name']): {'name': p['name'], 'number': '', 'position': p['position']} for p in team_standing(team_name).values() if p['status'] != rosters.ACTIVE}
    off.update({plain(p['name']): {'name': p['name'], 'number': '', 'position': ''} for p in typed_about(team_name).values()})
    off = {k: p for k, p in off.items() if k not in players}
    numbers = {plain(n): v for n, v in jersey_numbers(team_name, wait=0, typed=False).items()}
    positions = {plain(e['fullName']): 'P' if kind == 'pitching' else e.get('position') or '' for kind in ('pitching', 'batting') for e in team_entries(team_name, kind, typed=False)}
    for p in [*players.values(), *off.values()]:
        p.update(roster_details(team_name, p['name'], numbers, positions), tonight=plain(p['name']) in players and plain(p['name']) not in listed)
    known = {name_key(p['name']) for p in [*players.values(), *off.values()]}
    strays = sorted({a['label'] for a in (saved or {}).get('assets', []) if a['kind'] in labels and name_key(a['label']) not in known})
    in_order = lambda some: sorted(some.values(), key=lambda p: split_name(p['name'])[::-1])
    return jsonify({'players': in_order(players), 'off': in_order(off), 'strays': strays})

def roster_details(team_name, name, numbers, positions):
    """{cbl, mine, standing} for a player on the Teams tab: what the CBL has, and what was typed in place of it."""
    standing = team_standing(team_name)
    line = people.listing(name, team_name) or people.listing(name)
    theirs = standing.get(cbl_feed.match_name(name, standing)) or {}
    cbl = {row: str(line.get(at) or '') for row, at in roster_edits.LINE.items()}
    cbl.update(number=str(numbers.get(plain(name)) or theirs.get('number') or ''), position=positions.get(plain(name)) or theirs.get('position') or str(line.get('position') or '').upper(),
               height=people.height(line.get('height')), weight=people.weight(line.get('weight')).split(' ')[0], hometown=people.hometown(line), birthdate=cbl['birthdate'][:10], say=str(line.get('pronunciation') or ''))
    mine = {k: v for k, v in roster_typed.of(roster_key(team_name), name, SUPABASE_SEASON).items() if k in roster_edits.FIELDS}
    said = names_said.own.get(cbl_feed.career_name(name))
    return {'cbl': cbl, 'mine': {**mine, **({'say': said} if said else {})}, 'standing': theirs.get('status') or (rosters.ACTIVE if plain(name) in positions else '')}

@app.route('/api/teams/roster', methods=['POST'])
def edit_roster():
    """{team, name, changes: {field: value}} keeps what was typed about a player, or adds one. A blank goes back to the CBL's. {reset: true} clears all of it."""
    d = request.json or {}
    team_name, name = (' '.join(str(d.get(k) or '').split())[:60] for k in ('team', 'name'))
    def change():
        if not team_name or len(name.split()) < 2:
            raise ValueError("Type the player's first and last name")
        typed = d.get('changes') if isinstance(d.get('changes'), dict) else {}
        if d.get('reset') is True:
            typed = dict.fromkeys((*roster_edits.FIELDS, 'say'), '')
        number = lambda: number_listed(team_name, name)
        say, before, changes = typed.get('say'), number(), roster_typed.check(typed)
        roster_typed.keep(roster_key(team_name), name, SUPABASE_SEASON, changes)
        if say is not None:
            names_said.say(name, say)
        after = number()
        if after and after != before:               # tonight's lineup shows it straight away
            with changing_game():
                for side in ('away', 'home'):
                    if roster_key(game_state[side]['name']) == roster_key(team_name):
                        for p in game_state[side]['lineup'] + game_state[side]['pitchers']:
                            if p.get('name') and cbl_feed.career_name(p['name']) == cbl_feed.career_name(name):
                                p['number'] = after
    return _slab_reply(change)

def number_listed(team_name, name):
    return next((str(v) for n, v in jersey_numbers(team_name, wait=0).items() if cbl_feed.career_name(n) == cbl_feed.career_name(name)), '')

@app.route('/api/teams/<team_id>/assets/<asset_id>', methods=['DELETE'])
def delete_team_asset(team_id, asset_id):
    return jsonify({'success': team_library.delete_asset(team_id, asset_id)})

@app.route('/api/teams/<team_id>/looks', methods=['POST'])
def save_team_look(team_id):
    try:
        return jsonify({'success': True, 'look': team_library.save_look(team_id, request.json or {})})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/teams/<team_id>/looks/<look_id>', methods=['DELETE'])
def delete_team_look(team_id, look_id):
    return jsonify({'success': team_library.delete_look(team_id, look_id)})

@app.route('/team-files/<team_id>/<filename>')
def team_file(team_id, filename):
    from flask import abort
    team = team_library.get(team_id)
    if not team or not any(a['file'] == filename for a in team['assets']):
        abort(404)
    resp = send_from_directory(os.path.join(team_library.root, team_id), filename)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


# ============================================================================
# GAME SETUP
# ============================================================================
UMPIRE_SPOTS = ('home', 'first', 'second', 'third')

def photo_reader_ready():
    cfg = load_config()
    return bool(cfg.get('gemini_api_key') or cfg.get('anthropic_api_key') or os.environ.get('ANTHROPIC_API_KEY'))

BATTER_SEASON_KEYS = ('season_hr', 'season_avg', 'season_ops', 'season_rbi', 'season_obp', 'season_ab', 'season_h',
                      'season_2b', 'season_3b', 'season_bb', 'season_hbp', 'season_gp', 'season_sb')

def batter_season_fields(st):
    return {**{k: st[k] for k in BATTER_SEASON_KEYS}, 'season_r': st['season_runs']}

def numbers_of(player):
    """Their season and career numbers, all from before today."""
    return {k: v for k, v in player.items() if k.startswith(('season_', 'career_'))}

def still_to_start(again):
    """Numbers are only read again before the first pitch, unless the first game was just added or taken out."""
    return again == 'now' or not _game_started()

def hydrate_player(p, again=False):
    """Fill in season and career numbers for a player known only by name, or look them up again. This can wait on the CBL,
    so it always has a thread of its own."""
    name = p.get('name')
    if not name:
        return
    st = None if p.get('season_ab') and not again else fetch_batter_season_stats(name)
    career = None if p.get('career_loaded') and not again else find_career('batting', name)
    with changing_game():
        if p.get('name') != name or again and not still_to_start(again):
            return                      # corrected while this was looking, or the first pitch has been thrown
        if again:                       # last season's must not stay if the CBL has none yet for this one
            p.update(numbers_of(init_player()))
        if st:
            p.update(batter_season_fields(st))
        if not p.get('career_loaded'):
            p.update(career or {})
            p['career_loaded'] = 'batting' in _career      # try again later if the CBL was down
        p.update(p.get('given') or {})

PITCHER_SEASON_KEYS = ('season_w', 'season_l', 'season_era', 'season_whip', 'season_ip', 'season_k', 'season_bb',
                       'season_games', 'season_gs', 'season_saves', 'season_h')

def hydrate_pitcher(p, again=False):
    name = p.get('name')
    if not name:
        return
    career = None if p.get('career_k_loaded') and not again else find_career('pitching', name)
    st = None if 'season_era' in p and not again else fetch_pitcher_season_stats(name)          # try again later if the CBL was down
    with changing_game():
        if p.get('name') != name or again and not still_to_start(again):
            return
        if again:
            for key in numbers_of(p):
                del p[key]
            p.update(numbers_of(init_pitcher()))
        if not p.get('career_k_loaded'):
            p.update(career or {})
            p['career_k_loaded'] = 'pitching' in _career
        if st:
            p.update({k: st[k] for k in PITCHER_SEASON_KEYS if k in st})

def fill_in_stats(again=False):
    """Look up whoever in the game still has no season or career numbers, or everyone again. One that can't be read doesn't cost the rest theirs."""
    for side in ('away', 'home'):
        for p in list(game_state[side]['lineup']):
            safely(f"The stats for {p.get('name')}", lambda: hydrate_player(p, again))
        for p in list(game_state[side]['pitchers']):
            safely(f"The stats for {p.get('name')}", lambda: hydrate_pitcher(p, again))

READ_AGAIN = 1200           # seconds
_read_next = time.time() + READ_AGAIN
_new_game = threading.Event()

def read_numbers():
    """The CBL's numbers move on between games and this program can be left open, so they are read again for each new game,
    and now and then until it starts. From the first pitch on they stay put, and today's are added to them."""
    global _read_next
    _read_next = time.time() + 120
    with _career_lock:
        read = [_load_batting_season_stats(), _load_pitching_season_stats(), read_career('batting'), read_career('pitching')]
    if (any(read) or first_game()) and not _game_started():
        fill_in_stats(again=True)
    if all(read):
        _read_next = time.time() + READ_AGAIN
    return all(read)

def _keep_stats_filled():
    """The CBL can be out of reach when a lineup goes in, and Undo can go back to before a player's numbers arrived."""
    while True:
        new = _new_game.wait(30)
        _new_game.clear()
        try:
            if new or time.time() > _read_next and not _game_started():
                read_numbers()
            fill_in_stats()
        except Exception as e:
            print(f'[Stats] {type(e).__name__}: {e}')

def set_lineup(side, batters):
    """Set the batting order. Anyone already in the lineup keeps today's stats."""
    team = game_state[side]
    current = {plain(p.get('name')): p for p in team['lineup'] if p.get('name')}
    lineup = []
    for blank, entry in zip(init_lineup(), batters + [{}] * 9):
        name = (entry.get('name') or '').strip()
        player = current.pop(plain(name), blank) if name else blank
        player.update(name=name, number=str(entry.get('number') or '').strip(),
                      position=str(entry.get('position') or '').strip().upper())
        lineup.append(player)
    # Someone dropped after batting still belongs in the box score
    for p in current.values():
        if p.get('plate_appearances'):
            team['substituted_players'].append(p)
    team['lineup'] = lineup

def set_starting_pitcher(side, entry):
    name = (entry.get('name') or '').strip()
    if not name:
        return
    team = game_state[side]
    pitchers = team['pitchers']
    index = next((i for i, p in enumerate(pitchers) if plain(p.get('name')) == plain(name)), None)
    if not _game_started():                 # nobody has pitched yet, so the starter is the only one
        pitchers = team['pitchers'] = [pitchers[index] if index is not None else {**init_pitcher(), 'name': name}]
        index = team['current_pitcher_index'] = 0
    if index is None:
        first_is_unused = pitchers and not (pitchers[0].get('pitch_count') or pitchers[0].get('outs_recorded'))
        if first_is_unused:
            pitchers[0] = init_pitcher()
        else:
            pitchers.append(init_pitcher())
        index = 0 if first_is_unused else len(pitchers) - 1
        pitchers[index]['name'] = name
        game_state[side]['current_pitcher_index'] = index
    pitchers[index]['number'] = str(entry.get('number') or '').strip()

def setup_state():
    """Setup block, filled out for games saved before Game Setup existed."""
    setup = game_state.setdefault('setup', {})
    setup.setdefault('complete', True)
    setup.setdefault('first_pitch', '')          # '19:05'
    setup.setdefault('playoff', 'auto')          # or 'yes' or 'no'
    if setup.get('innings') not in (7, 9):
        setup['innings'] = 9
    umps = setup.setdefault('umpires', {})
    for spot in UMPIRE_SPOTS:
        umps.setdefault(spot, '')
    crew = setup.setdefault('broadcasters', [])
    while len(crew) < 2:
        crew.append({'name': '', 'role': 'Play-by-Play' if not crew else 'Colour Commentary'})
    return setup

def regulation():
    """How many innings this game is. Doubleheaders are seven."""
    return setup_state()['innings']

def final_words():
    """'Final', with the innings when it wasn't nine."""
    return 'Final' if game_state['inning'] == 9 else f"Final/{game_state['inning']}"

@app.route('/api/game-setup', methods=['GET'])
def get_game_setup():
    setup = setup_state()
    if not setup['complete'] and setup.get('day') != datetime.now().strftime('%Y-%m-%d'):
        # Kept from the last game for the second one of a doubleheader, but not for another day
        setup = {**setup, 'innings': 9, 'umpires': dict.fromkeys(UMPIRE_SPOTS, '')}
    first = first_game()
    out = {'setup': setup, 'photo_reader_ready': photo_reader_ready(), 'first_game': first and {k: first[k] for k in ('on', 'score')}}
    for side in ('away', 'home'):
        team = game_state[side]
        starter = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
        out[side] = {
            'name': team['name'], 'abbr': team['abbr'],
            'lineup': [{k: p.get(k, '') for k in ('name', 'number', 'position')} for p in team['lineup'][:9]],
            'pitcher': {'name': starter.get('name', ''), 'number': starter.get('number', '')},
        }
    if out['home']['name'] == 'Home':
        cfg = load_config()
        out['home']['name'], out['home']['abbr'] = setting(cfg, 'team_name'), setting(cfg, 'home_team_abbrev')
    if out['away']['name'] == 'Away':
        out['away']['name'] = out['away']['abbr'] = ''
    return jsonify(out)

@app.route('/api/game-setup', methods=['POST'])
def save_game_setup():
    data = request.json or {}
    error = setup_error(data)
    if error:
        return jsonify({'success': False, 'error': error}), 400
    save_state_to_history()
    apply_setup(data)
    return jsonify({'success': True})

def setup_error(data):
    for side in ('away', 'home'):
        if not ((data.get(side) or {}).get('name') or '').strip():
            return f'Choose the {side} team'
        names = [plain(b.get('name')) for b in data[side].get('lineup', []) if b.get('name')]
        if len(names) != len(set(names)):
            return f'The same player is in the {side} lineup twice'
    return ''

def apply_setup(data):
    setup = setup_state()
    if not _game_started() and not is_practice():
        game_state['game_date'] = datetime.now().strftime('%Y-%m-%d')
    setup['day'] = game_state['game_date']
    for side in ('away', 'home'):
        entry = data[side]
        name = entry['name'].strip()
        game_state[side]['name'] = name
        game_state[side]['abbr'] = (entry.get('abbr') or name[:3]).strip().upper()[:4]
        with keep_runners(game_state[side]):
            set_lineup(side, entry.get('lineup', []))
        set_starting_pitcher(side, entry.get('pitcher') or {})
    setup['looks'] = {data[side]['name'].strip(): str(data[side].get('look') or '') for side in ('away', 'home')}
    team_library.dress(setup['looks'])
    setup['umpires'] = {s: str((data.get('umpires') or {}).get(s) or '').strip() for s in UMPIRE_SPOTS}
    if 'first_pitch' in data:
        pitch = str(data['first_pitch'] or '').strip()
        setup['first_pitch'] = pitch if weather.first_pitch_time(pitch) else ''
    if 'innings' in data:
        setup['innings'] = 7 if str(data['innings']) == '7' else 9
    crew = (data.get('broadcasters') or [])[:2] + [{}, {}]
    setup['broadcasters'] = [{'name': str(c.get('name') or '').strip(), 'role': str(c.get('role') or '').strip()}
                             for c in crew[:2]]
    was = first_game()
    setup['complete'] = True
    first = first_game()
    changed = was is not first
    if first and 'first_game' in data and first['on'] != bool(data['first_game']):
        first['on'], changed = bool(data['first_game']), True

    def _hydrate():
        fill_in_stats()
        if changed and season_stats('batting') and season_stats('pitching') and career_ready('batting') and career_ready('pitching'):
            fill_in_stats(again='now')
        for side in ('away', 'home'):        # so they are ready before vMix asks
            for p in game_state[side]['lineup'] + game_state[side]['pitchers']:
                headshot_path(game_state[side], p.get('name') or '')
        last_season_stats('')      # start loading last season before it is needed
    threading.Thread(target=_hydrate, daemon=True).start()

def _team_roster(team_name):
    """Everyone the CBL lists for a team this season: {name: position}."""
    season_stats('batting'), season_stats('pitching')
    until = time.time() + 6
    for kind in ('batting', 'pitching'):
        season_stats(kind, wait=max(0, until - time.time()))
    roster = {e['fullName']: 'P' for e in team_entries(team_name, 'pitching')}
    roster.update({e['fullName']: e.get('position', '') for e in team_entries(team_name, 'batting')})
    return roster

def roster_key(team_name):
    """What a team's typed roster details are kept under."""
    return _match_team(team_name, CBL_TEAM_NAMES) or _norm_team_id(team_name)

def typed_about(team_name):
    """{career name: what was typed on the Teams tab} for a team this season."""
    return roster_typed.team(roster_key(team_name), SUPABASE_SEASON)

def typed_line(name, team=''):
    return roster_typed.line(name, roster_key(team) if team else '')

people.typed = typed_line

def team_entries(team_name, kind, typed=True):
    """A team's pitchers or hitters. What was typed on the Teams tab can add one, take one off, or move one between the two."""
    table, other = (_pitching_rosters, _batting_rosters) if kind == 'pitching' else (_batting_rosters, _pitching_rosters)
    listed = table.get(_match_team(team_name, table)) or []
    mine = typed_about(team_name) if typed else {}
    if not mine:
        return listed
    out, here, stats = [], set(), season_table(kind)
    for e in listed:
        p = mine.get(cbl_feed.match_name(e['fullName'], mine)) or {}
        here.add(p.get('name'))
        moved = p.get('position') and (p['position'] == 'P') != (kind == 'pitching') and not season_row(stats, e['fullName'])
        if p.get('status') != roster_edits.OFF and not moved:
            out.append({**e, 'position': p['position']} if p.get('position') else e)
    elsewhere_listed = {cbl_feed.career_name(e['fullName']) for e in other.get(_match_team(team_name, other)) or []}
    for p in mine.values():
        if p['name'] in here or p.get('status') == roster_edits.OFF:
            continue
        if not p.get('position' if cbl_feed.match_name(p['name'], elsewhere_listed) in elsewhere_listed else 'status'):
            continue                                # already listed as the other kind, or not on the team
        if (p.get('position') == 'P') == (kind == 'pitching'):
            out.append({**(season_row(stats, p['name']) or {}), 'fullName': p['name'], 'position': p.get('position', '')})
    return out

_jersey_cache = {}      # (team, season) -> (time, {name: number})

def jersey_numbers(team_name, wait=5, typed=True):
    """From the team's latest game, looked up again every ten minutes, then the CBL's list for anyone who wasn't in it.
    Names still work without them, so this never waits long."""
    key = (team_name, SUPABASE_SEASON)
    if time.time() - _jersey_cache.get(key, (0, {}))[0] > 600:
        def load():
            try:
                _jersey_cache[key] = (time.time(), cbl_feed.jersey_numbers(*key))
            except cbl_feed.FeedError as e:
                print(f'[Roster] {e}')
        loading = _in_background(('numbers', *key), load)
        if loading and wait:
            loading.join(wait)
    found = rosters.numbers(team_standing(team_name), _jersey_cache.get(key, (0, {}))[1])
    return own_numbers(team_name, found) if typed else found

def own_numbers(team_name, found):
    """{name: number} with the ones typed on the Teams tab in place of the CBL's."""
    mine = typed_about(team_name)
    found = {n: v for n, v in found.items() if (mine.get(cbl_feed.match_name(n, mine)) or {}).get('status') != roster_edits.OFF} if mine else found
    spelled = {cbl_feed.career_name(n): n for n in found}
    return {**found, **{spelled.get(cbl_feed.match_name(p['name'], spelled), p['name']): p['number'] for p in mine.values() if p.get('number') and p.get('status') != roster_edits.OFF}}

def team_standing(team_name):
    """{career name: {name, status, position, number}} for a team, as last looked up."""
    teams = rosters.kept(SUPABASE_SEASON) or {}
    return teams.get(_match_team(team_name, teams)) or {}

@app.route('/api/roster')
def team_roster():
    """Names and numbers to suggest while typing a lineup."""
    team_name = request.args.get('team', '').strip()
    return jsonify({'success': True, 'players': roster_players(team_name) if team_name else []})

def roster_players(team_name):
    roster, numbers, standing = _team_roster(team_name), jersey_numbers(team_name), team_standing(team_name)
    here = {plain(n) for n in roster}
    numbers = {n: v for n, v in numbers.items() if plain(n) in here or rosters.status(standing, n) in ('', rosters.ACTIVE)}         # the latest game can have someone released since
    return [{'name': n, 'number': numbers.get(n, ''), 'position': roster.get(n, '')}
            for n in sorted(set(roster) | set(numbers))]

def number_and_position(team_name, name):
    """What is known already, from tonight's lineups and then the CBL. The on-air pages ask for this, so it never waits."""
    p = next(filter(None, (player_in_game(team_name, name, role)[1] for role in ('bat', 'pitch'))), {})
    listed = [e for kind in ('batting', 'pitching') for e in team_entries(team_name, kind)] if team_name else []
    found = next((e for e in listed if plain(e['fullName']) == plain(name)), None)
    numbers = jersey_numbers(team_name, wait=0) if team_name else {}
    return (str(p.get('number') or '') or next((str(n) for who, n in numbers.items() if plain(who) == plain(name)), ''),
            p.get('position') or (found.get('position') or 'P' if found else ''))

def _game_started():
    return (game_state['inning'] > 1 or not game_state['top_inning']
            or any(game_state[k] for k in ('balls', 'strikes', 'outs'))
            or any(p.get('plate_appearances') or p.get('at_bats')
                   for side in ('away', 'home') for p in game_state[side]['lineup'])
            or any(p.get('pitch_count') for side in ('away', 'home') for p in game_state[side]['pitchers']))

def game_under_way():
    return bool(_game_started() and not game_state.get('game_final') or is_practice())

def _current_lineup(side):
    lineup = [{k: str(p.get(k) or '') for k in ('name', 'number', 'position')} for p in game_state[side]['lineup'][:9]]
    return lineup + [{'name': '', 'number': '', 'position': ''} for _ in range(9 - len(lineup))]

def _current_pitcher(side):
    team = game_state[side]
    p = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
    return {'name': str(p.get('name') or ''), 'number': str(p.get('number') or ''), 'position': 'P'}

@app.before_request
def remember_starters():
    """Keep the starting nine from the first pitch on, before any change can replace one.
    Until then the lineup can still be edited, so nothing is kept."""
    if request.method == 'POST':
        if not _game_started():
            setup_state().pop('starters', None)
        elif not setup_state().get('starters'):
            setup_state()['starters'] = {
                **{side: _current_lineup(side) for side in ('away', 'home')},
                'pitchers': {side: _current_pitcher(side) for side in ('away', 'home')}}

def starting_lineup(side):
    now = _current_lineup(side)
    starters = (setup_state().get('starters') or {}).get(side) if _game_started() else None
    if not starters:
        return now
    # A corrected jersey number still comes through while that starter is in the game
    return [{**s, 'number': n['number']} if n['name'] == s['name'] else s for s, n in zip(starters, now)]

def starting_pitcher(side):
    """The starter's own record, whoever is pitching now."""
    if not _game_started():
        team = game_state[side]
        return team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
    kept = ((setup_state().get('starters') or {}).get('pitchers') or {}).get(side) or {}
    pitchers = game_state[side]['pitchers']
    # A starter entered after the first pitch, or a corrected number, still comes through
    starter = next((p for p in pitchers if kept.get('name') and plain(p.get('name')) == plain(kept['name'])),
                   None if kept.get('name') else pitchers[0] if pitchers else None)
    return starter or kept

def starting_pitcher_row(side):
    p = starting_pitcher(side)
    return {'name': str(p.get('name') or ''), 'number': str(p.get('number') or ''), 'position': 'P'}

@app.route('/api/startinglineups.xml')
def starting_lineups_xml():
    """Both starting lineups: page 1 is the home team, page 2 the away team. Always
    ten rows of four columns: the batting order, then the starting pitcher. ?page=1 or ?page=2 returns just that page."""
    page = request.args.get('page', '')
    if page not in ('', '1', '2'):
        return Response('page must be 1 (home) or 2 (away)', status=400, mimetype='text/plain')
    root = ET.Element('lineups')
    for number, side in (('1', 'home'), ('2', 'away')):
        if page and page != number:
            continue
        parent = root if page else ET.SubElement(root, 'page', number=number, side=side,
                                                 team=game_state[side]['name'])
        for p in starting_lineup(side) + [starting_pitcher_row(side)]:
            row = ET.SubElement(parent, 'player')
            for column in ('name', 'number', 'position'):
                ET.SubElement(row, f'player_{column}').text = p[column]
            ET.SubElement(row, 'player_headshot').text = headshot_path(game_state[side], p['name'])
    ET.indent(root)
    return Response(ET.tostring(root, encoding='utf-8', xml_declaration=True, short_empty_elements=False),
                    mimetype='application/xml')

def starting_pitcher_columns(number, side):
    team, p = game_state[side], starting_pitcher(side)
    name = str(p.get('name') or '').strip()
    first, last = split_name(name)
    brand = get_team_assets(team['name'])
    row = {'page': number, 'side': side, 'team': team['name'], 'team_abbr': team['abbr'],
           'team_colour': brand['primary'], 'team_colour_2': brand['secondary'], 'team_logo': vmix_logo(team['name']),
           'pitcher_name': name, 'first_name': first, 'last_name': last, 'pitcher_number': p.get('number') or '',
           'headshot': headshot_path(team, name)}
    blank = NO_STAT if name else ''
    # Season and career are both coming into today
    has_season, has_career = 'season_era' in p, bool(p.get('career_ip'))
    season = {'record': f"{p.get('season_w') or 0}-{p.get('season_l') or 0}", 'era': f"{p.get('season_era') or 0:.2f}",
              'whip': f"{p.get('season_whip') or 0:.2f}", 'ip': p.get('season_ip') or '0.0',
              'strikeouts': p.get('season_k') or 0, 'walks': p.get('season_bb') or 0,
              'games': p.get('season_games') or 0, 'starts': p.get('season_gs') or 0}
    row.update({f'season_{k}': v if has_season else blank for k, v in season.items()})
    career = {'record': f"{p.get('career_w') or 0}-{p.get('career_l') or 0}", 'era': p.get('career_era'),
              'ip': p.get('career_ip'), 'strikeouts': p.get('career_k') or 0}
    row.update({f'career_{k}': v if has_career else blank for k, v in career.items()})
    today = {'ip': format_ip(p.get('outs_recorded') or 0), 'pitches': p.get('pitch_count') or 0,
             'strikeouts': p.get('strikeouts') or 0, 'walks': p.get('walks') or 0,
             'hits': p.get('hits_allowed') or 0, 'runs': p.get('runs_allowed') or 0}
    row.update({f'today_{k}': v if name else '' for k, v in today.items()})
    return row

@app.route('/api/startingpitchers.xml')
def starting_pitchers_xml():
    """Both starting pitchers, a row each: the home team, then the away team.
    ?page=1 (home) or ?page=2 (away) returns just that row."""
    page = request.args.get('page', '')
    if page not in ('', '1', '2'):
        return Response('page must be 1 (home) or 2 (away)', status=400, mimetype='text/plain')
    root = ET.Element('starting_pitchers')
    for number, side in (('1', 'home'), ('2', 'away')):
        if page in ('', number):
            row = ET.SubElement(root, 'pitcher')
            for column, value in starting_pitcher_columns(number, side).items():
                ET.SubElement(row, column).text = str(value)
    ET.indent(root)
    return Response(ET.tostring(root, encoding='utf-8', xml_declaration=True, short_empty_elements=False),
                    mimetype='application/xml')

LEAGUE_GAMES, LEAGUE_TEAMS = 6, 9       # rows, so a title never has to grow

def team_abbr(name):
    saved = team_library.find(name)
    known = CBL_TEAM_NAMES.get(_match_team(name, CBL_TEAM_NAMES), ('', ''))[1]
    return (saved or {}).get('abbr') or known or name[:3].upper()

def team_columns(prefix, name):
    """Name, short name, colour and logo for any team in the league."""
    values = {'team': name, 'abbr': '', 'colour': '', 'logo': ''}
    if name:
        values.update(abbr=team_abbr(name), colour=get_team_assets(name)['primary'], logo=vmix_logo(name))
    return {f'{prefix}{k}': v for k, v in values.items()}

def todays_games():
    """Every CBL game today. A practice game has made-up ones around it, so the out of town scores can be rehearsed too."""
    others = game_state['practice'].get('others') if is_practice() else None
    if not others:
        return league.games()
    return practice.other_games(others['teams'], others['seed'], others['began'], time.time())

def around_the_league():
    """Today's games apart from this one, by start time."""
    ours = {_norm_team_id(game_state[s]['name']) for s in ('away', 'home')}
    games = [g for g in todays_games() if {_norm_team_id(g['away']), _norm_team_id(g['home'])} != ours]
    rows = []
    for g in (games + [{}] * LEAGUE_GAMES)[:LEAGUE_GAMES]:
        rows.append({**team_columns('away_', g.get('away', '')), 'away_score': g.get('away_score', ''),
                     **team_columns('home_', g.get('home', '')), 'home_score': g.get('home_score', ''),
                     'status': g.get('status', '')})
    return rows

def standings_rows():
    teams = league.standings(SUPABASE_SEASON)
    rows = []
    for t in teams + [{}] * (LEAGUE_TEAMS - len(teams)):
        def value(key):
            return '' if t.get(key) is None else t[key]
        back, runs = t.get('gamesBack'), t.get('runDifferential')
        rows.append({'rank': value('rank'), **team_columns('', t.get('teamName') or ''),
                     'wins': value('wins'), 'losses': value('losses'),
                     'record': f"{t.get('wins') or 0}-{t.get('losses') or 0}" if t else '',
                     'pct': f"{t.get('pct') or 0:.3f}".removeprefix('0') if t else '',
                     'games_back': '' if back is None else f'{back:g}' if back else '-',
                     'streak': value('streak'), 'last_10': value('last10'),
                     'home_record': value('homeRecord'), 'away_record': value('roadRecord'),
                     'run_diff': '' if runs is None else f'{runs:+d}' if runs else '0',
                     'clinched': 'x' if t.get('clinchedPlayoffBerth') else ''})
    return rows

NEXT_GAMES = 5
HOME_COLOUR, AWAY_COLOUR = '#d43329', '#d1af72'      # red and gold from the team's schedule poster

def schedule_link():
    return setting(load_config(), 'schedule_sheet')

def next_games():
    return schedule_sheet.upcoming(schedule_link(), league.game_day())

def opponent_columns(g):
    name = get_team_assets(g['opponent'])['teamName'] if g else ''
    columns = team_columns('opponent_', name)
    return {'opponent': columns.pop('opponent_team'), **columns}

def next_games_rows():
    rows = []
    for g in (next_games() + [{}] * NEXT_GAMES)[:NEXT_GAMES]:
        rows.append({**opponent_columns(g), 'home_away': ('vs' if g['home'] else '@') if g else '',
                     'game_date': schedule_sheet.date_text(g['day'], short=True) if g else '',
                     'first_pitch': schedule_sheet.time_text(g['time']) if g else '', 'theme': g.get('theme', ''),
                     'game_colour': (HOME_COLOUR if g['home'] else AWAY_COLOUR) if g else ''})
    return rows

def next_home_game_rows():
    g = next((g for g in next_games() if g['home']), {})
    opponent = opponent_columns(g)
    us = get_team_assets(club_name())['teamName']
    day = schedule_sheet.date_text(g['day']) if g else ''
    first_pitch = schedule_sheet.time_text(g['time']) if g else ''
    return [{'headline': f"{us} vs. {opponent['opponent']}" if g else '',
             'date_time': f'{day} - ' + (f'{first_pitch} first pitch' if g['time'] else 'first pitch TBA') if g else '',
             'theme': g.get('theme', ''), **opponent, 'team_logo': vmix_logo(us) if g else '',
             'game_date': day, 'first_pitch': first_pitch, 'game_colour': HOME_COLOUR if g else ''}]

@app.route('/api/schedule')
def schedule_status():
    """What was read from the schedule sheet, for Settings. ?refresh=1 reads it again first."""
    link = schedule_link()
    schedule_sheet.refresh(link, now=request.args.get('refresh') == '1')
    return jsonify({'linked': bool(link), 'upcoming': len(next_games()), **schedule_sheet.status(link)})

def sponsor_rows():
    return [{'sponsor_slot': s['name'], 'sponsor_logo': s['logo']} for s in sponsors.all(game_state['inning'])]

@app.route('/api/extrastats.xml')
def extra_stats_xml():
    """Page 1: around the league. 2: standings. 3: next five games. 4: next home game.
    5: sponsors. ?page=1 returns just that page."""
    page = request.args.get('page', '')
    if page not in ('', '1', '2', '3', '4', '5'):
        return Response('page must be 1 (around the league), 2 (standings), 3 (next 5 games), 4 (next home game) or 5 (sponsors)',
                        status=400, mimetype='text/plain')
    if page in ('', '1', '2'):
        league.refresh(SUPABASE_SEASON)
    if page in ('', '3', '4'):
        schedule_sheet.refresh(schedule_link())
    root = ET.Element('extra_stats')
    for number, title, tag, rows in (('1', 'Around the league', 'game', around_the_league),
                                     ('2', 'Standings', 'standing', standings_rows),
                                     ('3', 'Next 5 games', 'game', next_games_rows),
                                     ('4', 'Next home game', 'game', next_home_game_rows),
                                     ('5', 'Sponsors', 'sponsor', sponsor_rows)):
        if page and page != number:
            continue
        parent = root if page else ET.SubElement(root, 'page', number=number, name=title)
        for columns in rows():
            row = ET.SubElement(parent, tag)
            for column, value in columns.items():
                ET.SubElement(row, column).text = str(value)
    ET.indent(root)
    return Response(ET.tostring(root, encoding='utf-8', xml_declaration=True, short_empty_elements=False),
                    mimetype='application/xml')

# ── Slab graphics (/graphics) ─────────────────────────────────────────────────
_last_season_arms = {}         # season -> pitching stats by plain name

def last_season_pitching(name):
    season = LAST_SEASON
    if season not in _last_season_arms:
        def load():
            loaded = _fetch_pitching_season(season)
            if loaded:
                _last_season_arms[season] = loaded[1]
        _in_background(('pitching', season), load)
        return None
    return season_row(_last_season_arms[season], name)

def player_in_game(team_name, name, role):
    """(team, their record in this game), or (None, None)."""
    for side in ('away', 'home'):
        team = game_state[side]
        if team_name and _norm_team_id(team['name']) != _norm_team_id(team_name):
            continue
        listed = team['pitchers'] if role == 'pitch' else team['lineup'] + (team.get('substituted_players') or [])
        for p in listed:
            if p.get('name') and plain(p['name']) == plain(name):
                return team, p
    return None, None

def player_from_season(name, role):
    """Someone who isn't in this game, from the numbers already loaded."""
    p = {'name': name}
    if role == 'bat':
        season_stats('batting')
        st = season_row(season_table('batting'), name)
        if st:
            p.update(batter_season_fields(st))
    else:
        season_stats('pitching')
        p.update(season_row(season_table('pitching'), name) or {})
    kind = 'batting' if role == 'bat' else 'pitching'
    if career_ready(kind):
        p.update(find_career(kind, name) or {})
    return p

def pitcher_stat_line(p, source, last=None):
    """Season and career are coming into today, as on the commentary page."""
    def record(w, l): return f'{w or 0}-{l or 0}'
    if source == 'today':
        return {'IP': format_ip(p.get('outs_recorded') or 0), 'K': p.get('strikeouts') or 0, 'BB': p.get('walks') or 0,
                'H': p.get('hits_allowed') or 0, 'R': p.get('runs_allowed') or 0,
                'Pitches': p.get('pitch_count') or 0, 'Strikes': p.get('strikes') or 0}
    if source == 'career':
        return {} if not p.get('career_ip') else {
            'W-L': record(p.get('career_w'), p.get('career_l')), 'ERA': p.get('career_era'), 'K': p.get('career_k') or 0,
            'BB': p.get('career_bb') or 0, 'IP': p['career_ip'], 'GS': p.get('career_gs') or 0}
    st = (last or last_season_pitching(p.get('name')) or {}) if source == 'last_season' else p
    return {} if 'season_era' not in st else {
        'W-L': record(st.get('season_w'), st.get('season_l')), 'ERA': f"{st['season_era'] or 0:.2f}",
        'WHIP': f"{st.get('season_whip') or 0:.2f}", 'K': st.get('season_k') or 0, 'BB': st.get('season_bb') or 0,
        'IP': st.get('season_ip') or '0.0', 'GS': st.get('season_gs') or 0,
        **{pick: st.get(key, 0) if last else st.get(key) or 0 for pick, key in (('G', 'season_games'), ('SV', 'season_saves'))}}

def team_stat_line(name, source):
    if source == 'today':
        team = next((game_state[s] for s in ('away', 'home') if _norm_team_id(game_state[s]['name']) == _norm_team_id(name)), None)
        return {k: team['score'][k] for k in ('R', 'H', 'E')} if team else {}
    tid = _match_team(name, CBL_TEAM_NAMES) or _norm_team_id(name)
    if source == 'last_season':
        t = league.team(LAST_SEASON, tid, finished=True)
    else:
        league.refresh(SUPABASE_SEASON)
        t = league.team(SUPABASE_SEASON, tid)
    line = {}
    if t.get('wins') is not None:
        back, diff = t.get('gamesBack'), t.get('runDifferential')
        line.update({'Record': f"{t['wins']}-{t.get('losses') or 0}", 'Pct': strip_leading_zero(f"{t.get('pct') or 0:.3f}"),
                     'Place': ordinal(t['rank']) if t.get('rank') else None,
                     'GB': None if back is None else f'{back:g}', 'Streak': t.get('streak'), 'Last 10': t.get('last10'),
                     'Home': t.get('homeRecord'), 'Away': t.get('roadRecord'), 'Runs': t.get('runsScored'),
                     'Runs allowed': t.get('runsAgainst'),
                     'Run diff': None if diff is None else f'{diff:+g}' if diff else '0'})
    for group, columns in (('batting', {'AVG': 'battingAvg', 'OPS': 'ops', 'HR': 'homeRuns', 'SB': 'stolenBases'}),
                           ('pitching', {'ERA': 'era', 'WHIP': 'whip', 'Pitching K': 'strikeouts'}),
                           ('fielding', {'Errors': 'errors', 'Fielding %': 'fieldingPct'})):
        for pick, column in columns.items():
            v = (t.get(group) or {}).get(column)
            if v is not None:
                line[pick] = (strip_leading_zero(f'{v:.3f}') if pick in ('AVG', 'OPS', 'Fielding %')
                              else f'{v:.2f}' if pick in ('ERA', 'WHIP') else v)
    return line

def slab_subject(slab):
    """(team name, abbreviation, player record or None, whether they are in this game)."""
    if slab['type'] == 'team':
        side = slab['team'].lstrip('@') if slab['team'].startswith('@') else ''
        name = game_state[side]['name'] if side else slab['team']
        return name, game_state[side]['abbr'] if side else team_abbr(name), None, bool(side)
    if slab['name'] == '@batter':
        side, p = current_batter()
        team = game_state[side]
    elif slab['name'] == '@pitcher':
        team, p = fielding_team(), active_pitcher()
    else:
        team, p = player_in_game(slab['team'], slab['name'], slab['role'])
        if not p:
            return slab['team'], team_abbr(slab['team']) if slab['team'] else '', \
                {**player_from_season(slab['name'], slab['role']), 'number': slab['number'], 'position': slab['position']}, False
    return team['name'], team['abbr'], p or {}, True

def source_titles():
    return {'season': f'{season_year(SUPABASE_SEASON)} Season', 'last_season': f'{season_year(LAST_SEASON)} Season',
            'career': 'Career', 'today': 'Today', **{k: f'Last {n} Games' if n > 1 else 'Last Game' for k, n in graphics.RECENT.items()},
            'full': 'Bases Loaded', 'risp': 'Runners in Scoring Position', 'other': 'Other League'}

on_base = situations.Situations(os.path.join(BESIDE, 'situations.json'))

def lately(name, team_name, source, kind='batting'):
    """(label, {pick: value}) for a player's latest games, coming into today. ('', {}) when there are none."""
    year, rows = profiles.log(people.page_of(name, team_name), kind)
    rows = rows[:graphics.RECENT[source]]
    if not rows:
        return '', {}
    starts = kind == 'pitching' and all(g.get('starts') for g in rows)
    label = f"Last {'' if len(rows) == 1 else f'{len(rows)} '}{'Start' if starts else 'Game'}{'' if len(rows) == 1 else 's'}"
    return label + ('' if year == season_year(SUPABASE_SEASON) else f', {year}'), profiles.add_up(rows, kind)

ON_BASE_LEAST = {'full': 5, 'risp': 10}          # at-bats before these say much

def with_runners(name, team_name, kind):
    """(label, {pick: value}) this season, or last season until there are enough at-bats this year."""
    lines = [(season_year(s), on_base.line(name, team_name, kind, season_year(s))) for s in (SUPABASE_SEASON, LAST_SEASON)]
    lines = [(year, line) for year, line in lines if line and line[0]]
    if not lines:
        return '', {}
    year, (ab, h, hr, rbi) = next((x for x in lines if x[1][0] >= ON_BASE_LEAST[kind]), lines[0])
    return f'{source_titles()[kind]}, {year}', {'AB': ab, 'H': h, 'H-AB': f'{h}-{ab}', 'AVG': _fmt_avg(h, ab), 'HR': hr, 'RBI': rbi}

USUAL = {'bat': {
         'season': ('AVG', 'HR', 'RBI', 'OPS'), 'last_season': ('AVG', 'HR', 'RBI', 'OPS'), 'career': ('AVG', 'HR', 'RBI', 'H'), 'today': ('H-AB', 'HR', 'RBI', 'R'),
         **dict.fromkeys(('last_1', 'last_2', 'last_3'), ('H-AB', 'HR', 'RBI', 'R')),        # an average over so few says little
         'last_5': ('AVG', 'HR', 'RBI', 'R'), 'last_10': ('AVG', 'HR', 'RBI', 'R'), 'last_20': ('AVG', 'HR', 'RBI', 'R'),
         'full': ('H-AB', 'HR', 'RBI', 'AVG'), 'risp': ('H-AB', 'AVG', 'HR', 'RBI')},
         # The slab has room for the first three
         'pitch': {'season': ('ERA', 'W-L', 'K', 'IP'), 'last_season': ('ERA', 'W-L', 'K', 'IP'), 'career': ('ERA', 'W-L', 'K', 'IP'),
                   'today': ('IP', 'K', 'Pitches', 'R'), 'last_3': ('ERA', 'IP', 'K', 'BB')}}
OFFERED = {'bat': ('season', 'today', 'last_5', 'last_10', 'last_20', 'career'), 'pitch': ('season', 'today', 'last_3', 'career')}
INFO_ON = ('stats', 'slab')      # the graphics that can show height, weight and hometown in place of numbers
ENOUGH_AT_BATS = 15             # before a season's numbers are worth showing
ENOUGH_OUTS = 15
HOT_ERA, COLD_ERA = 2.25, 8.5   # over three games and nine innings. About one stretch in eight is this good, and one in eight this bad
_auto_up = {}                   # screen -> the pick that is on air, which stays put until the next batter, or the pitcher's next inning
_auto_mine = {}                 # 'bat' or 'pitch' -> {'who', 'source'}: what the operator picked instead, for this turn only
_auto_used = {}                 # (game, player, kind) -> the turn it was shown in. Each kind is shown once a game

def auto_who(slab):
    """(game, team, player, turn). A turn is a batter's plate appearance or a pitcher's inning, and 0 is their first."""
    team_name, _, p, in_game = slab_subject(slab)
    name = plain(p.get('name'))
    if slab['role'] == 'bat':
        return (game_state.get('game_id'), team_name, name, p.get('plate_appearances') or 0 if in_game else 0)
    # Every out they have came in this half inning, so it is the first one they have worked
    first = not in_game or (p.get('outs_recorded') or 0) <= game_state['outs']
    return (game_state.get('game_id'), team_name, 'P ' + name, 0 if first else game_state['inning'])

def first_look(slab, pick, opening, word):
    """What to open with: this season, or whatever says the most about them until there is enough of it."""
    team_name, _, p, _ = slab_subject(slab)
    name, role = p.get('name') or '', slab['role']
    least, now = (ENOUGH_AT_BATS, ENOUGH_OUTS)[role == 'pitch'], played(p, role)
    if now >= least:
        return pick('season', opening)
    year, last = last_in_cbl(name, role)
    line, enough, few = elsewhere.line(name, role), played(last, role) >= least, f'{opening}, and not many {word} this season yet'
    if enough and year == _num(season_year(LAST_SEASON)):
        return pick('last_season', few)
    if line and (line['year'] > year or not enough):
        return pick('other', f"{opening}, from {line['team']}", stats=[k for k, _ in line['stats']])
    if enough:
        return pick('last_season', f'{opening}, last in the CBL in {year}')
    if (p.get('career_ab') or 0 if role == 'bat' else cbl_feed.outs_from_ip(float(p.get('career_ip') or 0))) >= least:
        return pick('career', few)
    if not now and not year and slab['design'] in INFO_ON and _career_seasons.get(career_kind(role)) and people.details(name, team_name):
        return pick('info', f'{opening}, and no stats anywhere yet', stats=[])
    return pick('season', opening)

def auto_pick(slab):
    """{'source', 'stats', 'why', 'kind', 'label'}: what an automatic graphic shows for this player right now. A bad run is shown like a good one."""
    team_name, _, p, in_game = slab_subject(slab)
    who, name, role = auto_who(slab), p.get('name') or '', slab['role']
    def pick(source, why, kind='', stats=None, label=''):
        return {'who': who, 'role': role, 'source': source, 'why': why, 'kind': kind, 'stats': list(USUAL[role][source] if stats is None else stats), 'label': label}
    def fresh(kind):
        return _auto_used.get((who[0], who[2], kind), who[3]) == who[3]
    def milestone():
        near = min(close_to(p, 'batting' if role == 'bat' else 'pitching'), default=None) if fresh('milestone') else None
        if not near:
            return None
        _, span, stat, total, target = near
        lead, more = stat.upper(), target - total
        word = milestone_word(stat, more)
        stats = [lead, *(k for k in (('AVG', 'HR', 'RBI', 'H') if role == 'bat' else ('ERA', 'W-L', 'IP')) if k != lead)][:4]
        return pick(span, f'{more} {word} from {target}', 'milestone', stats, f"{'Career' if span == 'career' else source_titles()['season']} ({more} {word if word.isupper() else word.title()} From {target})")
    if role == 'pitch':
        return auto_pick_pitcher(slab, p, team_name, who, pick, fresh, milestone)
    if not in_game or not who[3]:
        return first_look(slab, pick, 'First time up', 'at-bats')
    bases, me = game_state['bases'], current_batter()[1] is p and game_state['outs'] < 3
    close = game_state['inning'] >= 7 and abs(game_state['away']['score']['R'] - game_state['home']['score']['R']) <= 3
    def runners(kind, now, why):
        values = with_runners(name, team_name, kind)[1] if me and now and fresh(kind) else {}
        return pick(kind, f"{why}: {values['H-AB']}", kind) if values.get('AB', 0) >= ON_BASE_LEAST[kind] else None
    # The bases are only loaded now, and a milestone can wait for the next time up
    full = runners('full', all(bases.values()), 'Bases loaded')
    if full:
        return full
    near = milestone()
    if near:
        return near
    late = runners('risp', close and (bases['second'] or bases['third']), 'Runners in scoring position, late in a close game')
    if late:
        return late
    if fresh('streak'):
        label, five = lately(name, team_name, 'last_5')
        if five.get('G') == 5 and ', ' not in label:
            average = five['H'] / five['AB'] if five['AB'] else 0
            if five['AB'] >= 10 and average >= .4 or five['AB'] >= 12 and average <= .15:
                return pick('last_5', f"{'Hot' if average >= .4 else 'Cold'}: {five['H-AB']} in the last 5 games", 'streak')
    return pick('today', "Today's at-bats")

def auto_pick_pitcher(slab, p, team_name, who, pick, fresh, milestone):
    if not who[3]:
        return first_look(slab, pick, 'First inning on the mound', 'innings')
    near = milestone()
    if near:
        return near
    if fresh('streak'):
        label, three = lately(p.get('name') or '', team_name, 'last_3', 'pitching')
        if three.get('G') == 3 and ', ' not in label and cbl_feed.outs_from_ip(three['IP']) >= 27 and not HOT_ERA < float(three['ERA']) < COLD_ERA:
            return pick('last_3', f"{'Hot' if float(three['ERA']) <= HOT_ERA else 'Cold'}: {three['ERA']} ERA in the {label.lower()}", 'streak')
    return pick('today', "Today's pitching")

BATTER_LOWER_THIRD = graphics.clean({'design': 'stats', 'type': 'player', 'name': '@batter', 'lines': [{'kind': 'stats', 'source': 'auto', 'stats': []}]})

def slab_label(name, team_name, source, kind='batting'):
    """'Last 4 Games' or 'Bases Loaded, 2027': what these numbers really cover. '' for a source without one."""
    role = 'bat' if kind == 'batting' else 'pitch'
    if source == 'last_season':
        year = last_in_cbl(name, role)[0]
        return f'{year} Season' if year and year != _num(season_year(LAST_SEASON)) else ''
    if source == 'other':
        line = elsewhere.line(name, role)
        return other_leagues.label(line) if line else ''
    return (lately(name, team_name, source, kind)[0] if source in graphics.RECENT else
            with_runners(name, team_name, source)[0] if source in ON_BASE_LEAST else '')

def titles_for(name, team_name, sources, role):
    """source_titles(), with the year a returning player last played, and where a new one came from."""
    labels = {s: slab_label(name, team_name, s, career_kind(role)) for s in sources if s in ('last_season', 'other') and role != 'team'}
    return {**source_titles(), **{s: label for s, label in labels.items() if label}}

def panel_missing(slab):
    """Why what the Game tab asks for can't be shown for this batter, or ''. The automatic pick is shown in its place."""
    source = batter_graphic['source']
    team_name, _, p, _ = slab_subject(slab)
    name = (p or {}).get('name')
    if not name:
        return ''
    if source == 'info':
        return '' if people.details(name, team_name) else 'No height, weight or hometown from the CBL'
    if source == 'other':
        return '' if elsewhere.line(name, 'bat') else 'Nothing is typed in from another league (Game day > New players)'
    if source in graphics.RECENT:
        return '' if lately(name, team_name, source)[1] else 'No recent games from the CBL'
    if source == 'last_season':
        return '' if last_in_cbl(name, 'bat')[1] else 'No earlier season in the CBL'
    return 'No career stats from the CBL' if source == 'career' and not p.get('career_games') else ''

def panel_note():
    """A line under the choice on the Game tab: why Automatic picked what it did, or that there was nothing to show."""
    missing, choice = panel_missing(BATTER_LOWER_THIRD), settle_auto(BATTER_LOWER_THIRD)[1]
    if not choice:
        return ''
    if missing:
        return f"{missing} for {current_batter()[1]['name']}. Automatic shows instead."
    return '' if choice['panel'] else auto_public(choice, 0)['why']

def picked_for(who, role):
    """The numbers the operator picked for this turn alone, on the Graphics or Rundown page."""
    mine = _auto_mine.get(role)
    return mine['source'] if mine and mine['who'] == who else ''

def about(p, team_name):
    """{'HT', 'WT', 'FROM'} for player info."""
    found = people.details(p.get('name') or '', team_name)
    return {k: found[v] for k, v in (('HT', 'height'), ('WT', 'weight'), ('FROM', 'hometown')) if found.get(v)}

def auto_public(choice, screen):
    """What the pages show about an automatic pick: why, and the buttons to change it."""
    if not choice:
        return None
    titles, mine, panel = source_titles(), choice['why'] == 'Picked by you', choice.get('panel')
    return {'source': choice['source'], 'mine': mine, 'screen': screen,
            'why': ('Picked by you, for this ' + ('batter' if choice['role'] == 'bat' else 'inning') + ' only') if mine else f"Set on the Game tab: {titles.get(panel, 'Player Info')}" if panel else 'Why: ' + choice['why'],
            'offer': [{'source': '', 'name': 'Game tab' if panel or mine and choice.get('batter') and batter_graphic['source'] != 'auto' else 'Automatic', 'on': not mine}] + [{'source': k, 'name': titles[k], 'on': mine and choice['source'] == k} for k in OFFERED[choice['role']]]}

def settle_auto(slab):
    """The slab with its automatic lines filled in, and the pick, or None when nothing on it is automatic."""
    if slab.get('manual') or not any(line.get('source') == 'auto' for line in slab.get('lines') or []):
        return slab, None
    if not slab_subject(slab)[2].get('name'):
        return {**slab, 'lines': [{**line, 'source': 'season', 'stats': []} if line.get('source') == 'auto' else line for line in slab['lines']]}, None
    who, role = auto_who(slab), slab['role']
    mine, up = picked_for(who, role), next((c for c in list(_auto_up.values()) if c['who'] == who and (c['source'] != 'info' or slab['design'] in INFO_ON)), None)
    follows = slab['name'] == '@batter'
    panel = batter_graphic['source'] if follows and batter_graphic['source'] != 'auto' and (batter_graphic['source'] != 'info' or slab['design'] in INFO_ON) and not panel_missing(slab) else ''
    if mine or panel:
        source = mine or panel
        choice = {'who': who, 'role': role, 'source': source, 'why': 'Picked by you' if mine else '', 'kind': '', 'stats': list(USUAL[role][source]) if mine else panel_stats(source), 'label': ''}
    elif up:
        choice = up
    else:
        choice = auto_pick(slab)
    choice = {**choice, 'panel': '' if mine else panel, 'batter': follows}
    source, subject = choice['source'], slab_subject(slab)
    if source == 'info':
        found = about(subject[2], subject[0])
        words = [', '.join(found[k] for k in ('HT', 'WT') if k in found), f"From {found['FROM']}" if 'FROM' in found else '']
        return {**slab, 'lines': [{'kind': 'text', 'text': w} for w in words] if slab['design'] == 'slab' else [{'kind': 'stats', 'source': 'season', 'stats': []}]}, choice
    if source == 'other':
        choice['stats'] = [k for k, _ in elsewhere.line(subject[2]['name'], role)['stats']] if elsewhere.line(subject[2]['name'], role) else []
    if source == 'last_season' and last_in_cbl(subject[2]['name'], role)[1]:           # an older season doesn't have them all
        values = slab_values({**slab, 'role': role}, source, subject)
        choice['stats'] = [k for k in choice['stats'] if values.get(k) not in (None, NO_STAT)] or choice['stats']
    stats = choice['stats'][:graphics.MOST_STATS.get(slab['design'], graphics.STATS_PER_LINE)]
    return {**slab, 'lines': [{'kind': 'stats', 'source': choice['source'], 'stats': stats} if line.get('source') == 'auto' else line for line in slab['lines']]}, choice

def slab_values(slab, source, subject):
    """{pick: value} for whoever is on it."""
    team_name, _, p, in_game = subject
    role = graphics.role_of(slab)
    if role == 'team':
        return team_stat_line(team_name, source)
    if source == 'today' and not in_game:
        return {}
    if source == 'other':
        return dict((elsewhere.line(p.get('name') or '', role) or {'stats': []})['stats'])
    if source in graphics.RECENT:
        return lately(p.get('name') or '', team_name, source, 'pitching' if role == 'pitch' else 'batting')[1]
    if source in ON_BASE_LEAST:
        return with_runners(p.get('name') or '', team_name, source)[1]
    if role == 'pitch':
        return pitcher_stat_line(p, source, last_in_cbl(p.get('name') or '', role)[1] if source == 'last_season' else None)
    if source == 'season' and 'season_ab' not in p and not p.get('plate_appearances'):
        return {}               # nothing from the CBL yet, which is not the same as hitting .000
    values = batter_stat_line(p, source, last_in_cbl(p.get('name') or '', role)[1] if source == 'last_season' else None)
    return {**values, 'H-AB': f"{values['H']}-{values['AB']}", 'K': (p.get('game_stats') or {}).get('K') or 0}

def slab_fields(slab):
    """Everything on the slab. The same fields every time, blank when there is nothing to show."""
    return safely('The slab file', lambda: fill_slab(slab), None) or fill_slab(None)

def fill_slab(slab):
    fields = dict.fromkeys(('type', 'header', 'name', 'first_name', 'last_name', 'position', 'number', 'headshot', 'team',
                            'team_abbr', 'team_colour', 'team_colour_2', 'team_logo'), '')
    for i in range(1, graphics.LINES + 1):
        fields.update(dict.fromkeys([f'line_{i}', f'line_{i}_title'] + [
            f'line_{i}_{part}_{n}' for n in range(1, graphics.STATS_PER_LINE + 1) for part in ('value', 'label')], ''))
    if not slab or slab.get('manual') or slab['design'] not in graphics.ONE_SUBJECT:
        return fields
    slab = settle_auto(slab)[0]
    team_name, abbr, p, in_game = slab_subject(slab)
    brand = get_team_assets(team_name)
    if p is None:
        name = team_name
        first, _, last = name.partition(' ')
    else:
        name = str(p.get('name') or '')
        first, last = split_name(name)
    if not name:
        return fields            # following the batter or pitcher, and there isn't one yet
    logo = vmix_logo(team_name)
    fields.update({'type': slab['type'], 'name': name, 'first_name': first, 'last_name': last, 'team': team_name,
                   'team_abbr': abbr, 'team_colour': brand['primary'], 'team_colour_2': brand['secondary'], 'team_logo': logo,
                   'headshot': logo if p is None else headshot_path({'name': team_name}, name)})
    role = graphics.role_of(slab)
    if p is not None:
        fields.update(position=str(p.get('position') or slab['position'] or ('P' if role == 'pitch' else '')).upper(),
                      number=str(p.get('number') or slab['number'] or ''))
    used = {line['source'] for line in slab['lines'] if line['kind'] == 'stats' and line['stats']}
    titles = titles_for(name, team_name, used, role)
    mixed = len(used) > 1
    fields['header'] = slab['header'] or ('' if not used else titles[min(used)] if not mixed else
                                          {'bat': 'Batting', 'pitch': 'Pitching', 'team': 'Team stats'}[role])
    for i, line in enumerate(slab['lines'], 1):
        if line['kind'] == 'text':
            fields[f'line_{i}'] = line['text']
            continue
        if not line['stats']:
            continue
        source = line['source']
        values = slab_values(slab, source, (team_name, abbr, p, in_game))
        parts = []
        for n, pick in enumerate(line['stats'][:graphics.STATS_PER_LINE], 1):
            value, label = values.get(pick), graphics.CATALOG[role][source][pick]
            value = NO_STAT if value is None or value == '' else str(value)
            fields[f'line_{i}_value_{n}'], fields[f'line_{i}_label_{n}'] = value, label
            parts.append(f'{value} {label}'.strip())
        fields[f'line_{i}_title'] = titles[source]
        # With today, season and career on one slab, each line has to say which it is
        fields[f'line_{i}'] = (titles[source].removesuffix(' Season') + ': ' if mixed else '') + ', '.join(parts)
    return fields

# The designs use a darker red than the scoreboard. A colour picked in Settings wins over this.
SLAB_COLOURS = {'#c8102e': '#890000'}

def web_picture(source):
    """A picture on this PC, or on the web, as an address a browser can load."""
    if not source or source.startswith(('http://', 'https://')):
        return source
    # The pages look for the second part wherever they draw a logo faintly
    return '/api/graphics/picture?path=' + quote(source, safe='') + (f'&faded={quote(_faded[source], safe="")}' if source in _faded else '')

_faded = {}                     # logo file -> the picture that goes faintly behind the words in its place

GRAPHIC_IMAGES = os.path.join(BESIDE, 'graphic_images')

_circle_logos = {}              # logo -> when it may be tried again, for ones that failed or are being made

def trim_logo(source, path):
    """Save a logo without its see-through border, which would leave it small inside a circle."""
    from PIL import Image
    if source.startswith(('http://', 'https://')):
        reply = http_requests.get(source, timeout=15)
        reply.raise_for_status()
        source = io.BytesIO(reply.content)
    picture = Image.open(source).convert('RGBA')
    box = picture.getchannel('A').point(lambda a: 255 if a > 8 else 0).getbbox()
    picture = picture.crop(box) if box else picture
    picture.thumbnail((800, 800))
    os.makedirs(GRAPHIC_IMAGES, exist_ok=True)
    part = f'{path}.{uuid.uuid4().hex[:6]}.part'
    picture.save(part, 'PNG')
    disk.swap_in(part, path)

def circle_logo(team_name, source=''):
    """A team's logo without its see-through border. The original stands in until the trimmed one is made."""
    source = source or vmix_logo(team_name)
    if not source:
        return ''
    stamp = os.path.getmtime(source) if os.path.isfile(source) else ''
    path = os.path.join(GRAPHIC_IMAGES, f'logo-{hashlib.sha1(f"{source} {stamp}".encode()).hexdigest()[:12]}.png')
    if source in _faded:
        _faded[path] = _faded[source]
    if os.path.isfile(path):
        return web_picture(path)
    if time.time() > _circle_logos.get(path, 0):
        _circle_logos[path] = time.time() + 60
        def make():
            try:
                trim_logo(source, path)
            except Exception as e:
                print(f'[Graphics] The {team_name} logo could not be trimmed: {type(e).__name__}: {e}')
        threading.Thread(target=make, daemon=True).start()
    return web_picture(source)

_bullpens = None               # the two teams whose pitchers' photos have been asked for

def prepare_bullpens():
    """Cut out every pitcher's photo before the game reaches them, so a reliever's is ready when they come in."""
    global _bullpens
    teams = tuple(game_state[s]['name'] for s in ('away', 'home'))
    if teams == _bullpens or not _pitching_season_cache_loaded or not people.listed():
        return
    _bullpens = teams
    for name in teams:
        for entry in team_entries(name, 'pitching'):
            headshot_path({'name': name}, entry['fullName'])

def cut_out(path):
    """A headshot only once its background is gone. A photo with sky behind it looks wrong on the slab, so the outline fills in."""
    return path if path and os.path.realpath(path).startswith(os.path.realpath(headshots.root) + os.sep) else ''

NO_PHOTO = '/no-photo.svg'      # a grey outline of a person

def player_photo(team_name, name):
    """A player's headshot for a graphic, or the outline when there isn't one ready."""
    return web_picture(cut_out(headshot_path({'name': team_name}, name))) or NO_PHOTO

@app.route(NO_PHOTO)
def no_photo():
    return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'no-photo.svg'), mimetype='image/svg+xml', max_age=3600)

def sponsor_file(slab):
    return next((s['logo'] for s in sponsors.all(game_state['inning']) if s['id'] == slab['sponsor']), '')

def sponsor_picture(slab):
    return web_picture(sponsor_file(slab))

def report_game():
    """The game that time on screen counts towards. None in a practice game or before one is set up."""
    names = {s: game_state[s]['name'] for s in ('away', 'home')}
    if is_practice() or not setup_state()['complete'] or any(n in ('', 'Home', 'Away') for n in names.values()):
        return None
    return {'day': str(game_state.get('game_date') or '')[:10], **names}

_page_seen = {}                 # each on-air page -> when it last asked
_play_counted = {}              # 'hr', 'k' or 'f' -> the last one whose sponsor was counted
PLAY_SPONSORS = {'hr': ('Home runs', 6.3), 'k': ('Strikeouts', 4.4), 'f': ('Foul balls', 1.7)}       # seconds the logo is up in each animation

def on_air_colour(team_name):
    colour = get_team_assets(team_name)['primary'] or '#242432'
    return SLAB_COLOURS.get(colour.lower(), colour)

def split_team(name):
    """('Chatham-Kent', 'Barnstormers')"""
    first, _, rest = (name or '').partition(' ')
    return (first, rest) if rest else ('', first)

def team_record(name):
    return str(team_stat_line(name, 'season').get('Record') or '')

def nice_date(text):
    """Friday, May 14th, 2027 from the game date, or '' if it can't be read."""
    day = schedule_sheet.read_date(str(text or ''), datetime.now().date())
    return f'{schedule_sheet.date_text(day)}, {day.year}' if day else ''

class NothingToShow(ValueError):
    """Why a graphic can't go up yet, for the operator."""

class CouldNotDraw(NothingToShow):
    """Something is wrong with a graphic. One that is on air stays as it was."""

# ── Whose broadcast it is ─────────────────────────────────────────────────────
BRANDING = os.path.join(BESIDE, 'branding')

def broadcast():
    """The team's own broadcast: what the setup page has, then what comes with the look that was made for them."""
    cfg, club = load_config(), club_id()
    own = brand.made_for(club)[1]
    look = brand.chosen(cfg.get('look'))
    logo, logo_light = (_uploaded_logo(cfg, light) or brand.usual_logo(club, light) or brand.league_logo(light) for light in (False, True))
    return {'look': look, 'logo': logo, 'logo_light': logo_light, 'name': setting(cfg, 'network_name') or own.get('network') or f'{split_team(club_name())[1]} TV',
            'tickets': setting(cfg, 'ticket_link') or own.get('tickets', ''), 'handle': setting(cfg, 'social_handle'),
            'ballpark': setting(cfg, 'ballpark') or own.get('ballpark', ''),
            'colour': '' if brand.looks().get(look, {}).get('team') == club else on_air_colour(club_name())}       # blank when the look already has the team's colours

def broadcast_logo(b, light=False):
    """Its address, for a dark background or a light one."""
    path = b['logo_light'] if light else b['logo']
    return f"/brand/logo{'-light' if light else ''}?v={int(os.path.getmtime(path))}" if path else ''

def network_logo():
    """For the graphics that carry it: on dark panels in some looks, on white plates in the others."""
    return broadcast_logo(broadcast(), light=not look_has('dark_logos', False))

def broadcast_mark(b):
    """What fits a small box: the look's own mark if the logo is the one that came with it, or the logo, or the team's."""
    if brand.art(b['look'], 'mark.webp') and b['logo'] == brand.usual_logo(club_id()) and not b['colour']:
        return '/brand/art/mark.webp'
    return broadcast_logo(b) or bug_logo(club_name())

def broadcast_stamp():
    """Changes when a page on air has to be opened again to look right."""
    b = broadcast()
    return '|'.join((b['look'], b['colour'], broadcast_logo(b), bug_place()))

def bug_place():
    """'bottom' or 'top' for a look whose scorebug can sit in either corner, '' for one that has only the one place."""
    usual = look_has('place', '')
    return usual and (setting(load_config(), 'bug_place') or usual)

def ballpark(team_name):
    """(stadium, city). Ours can be typed on the setup page."""
    stadium, city = people.stadium(team_name)
    if _match_team(team_name, {club_id()}):
        stadium = setting(load_config(), 'ballpark') or stadium or broadcast()['ballpark']
    return stadium, city

def weather_city():
    """The city chosen for the weather, or the one in the team's name."""
    return setting(load_config(), 'weather_city') or usual_city(club_name() if club_id() not in CBL_TEAM_NAMES else CBL_TEAM_NAMES[club_id()][0])

def usual_city(team_name):
    return next((c for c in weather.CITIES if team_name.lower().startswith(c.lower())), '')

weather.use(weather_city())

@app.route('/brand/<name>')
def brand_file(name):
    b = broadcast()
    if name == 'style.css':
        return Response(brand.style(b['colour']), mimetype='text/css', headers={'Cache-Control': 'no-cache'})
    path = b['logo'] if name == 'logo' else b['logo_light'] if name == 'logo-light' else brand.league_logo(light=True) if name == 'league' else brand.file(b['look'], name) if name in ('cover.jpg', 'film.webm') else ''
    return send_file(path, max_age=0) if path else (jsonify({'error': 'Not found'}), 404)

@app.route('/brand/look/<look_id>')
def look_picture(look_id):
    path = os.path.join(brand.LOOKS, look_id, 'preview.jpg') if look_id in brand.looks() else ''
    return send_file(path) if os.path.isfile(path) else (jsonify({'error': 'Not found'}), 404)

@app.route('/brand/club')
def brand_club():
    """The home team's colour and logo, and the colours to turn the look's artwork to when it was made for another team."""
    b = broadcast()
    return jsonify({'colour': on_air_colour(club_name()), 'tint': b['colour'], 'dark': brand.shades(b['colour'])[2] if b['colour'] else '', 'logo': broadcast_mark(b),
                    'name': b['name'], 'team_logo': bug_logo(club_name()), 'place': bug_place(), 'city': next((f'/brand/art/{n}' for n in (f'city-{club_id()}.webp', 'city-park.svg') if brand.art(b['look'], n)), '')})

@app.route('/brand/art/<name>')
def look_art(name):
    path = brand.art(broadcast()['look'], name)
    return send_file(path, mimetype={'.woff2': 'font/woff2', '.svg': 'image/svg+xml', '.js': 'text/javascript'}.get(os.path.splitext(name)[1]), max_age=0) if path else (jsonify({'error': 'Not found'}), 404)

def look_has(key, usual):
    """Something a look says about itself in its look.json."""
    return brand.looks().get(broadcast()['look'], {}).get(key, usual)

def look_page(name):
    """An on-air page, from the look in use if it has its own."""
    path = brand.file(broadcast()['look'], name)
    return html_page(path or name)

FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fonts')

def build_graphic(slab):
    """What the on-air page draws. Raises NothingToShow with the reason when it would be empty."""
    try:
        graphic = for_dark(draw_graphic(slab))
    except NothingToShow:
        raise
    except Exception as e:
        complain(f"The {graphics.DESIGNS[slab['design']][0]} graphic", e)
        raise CouldNotDraw('Something is wrong with that graphic. The scoreboard window has the details') from e
    if slab.get('video') or slab['design'] in graphics.MOVING:
        graphic.update(video=f"/brand/film.webm?v={brand.chosen(load_config().get('look'))}", cover=False)
    if slab['design'] in graphics.FULL_SCREEN and slab['design'] not in graphics.MOVING:
        add_wipes(slab, graphic)
    if slab['design'] in look_has('strips', ()):
        graphic.update(abbr=team_abbr(graphic.get('team', '')), side=slab_side(slab))
    return graphic

def for_dark(graphic):
    """The same graphic with each team's logo for dark backgrounds, for a look that has mostly dark panels. The usual one stays beside it as light_...,
    for a panel that is not."""
    if not look_has('dark_logos', False):
        return graphic
    better = {}
    for team, _ in CBL_TEAM_NAMES.values():
        dark = bug_logo(team)
        better.update({was: dark for was in (web_picture(vmix_logo(team)), circle_logo(team)) if was and dark})
    def swap(value):
        if isinstance(value, list):
            return [swap(v) for v in value]
        if isinstance(value, dict):
            usual = {f'light_{k}': v for k, v in value.items() if isinstance(v, str) and better.get(v, v) != v}
            return {k: swap(v) if k != 'key' else v for k, v in value.items()} | usual
        return better.get(value, value) if isinstance(value, str) else value
    return swap(graphic)

ENOUGH_GAMES = 5                # before a team's season, or the league's, says much

def games_so_far(team_name=''):
    """How many games a team has finished this season, or the CBL average. None until the CBL has answered."""
    league.refresh(SUPABASE_SEASON)
    if not league.answered(SUPABASE_SEASON):
        return None
    games = {t.get('teamId'): (t.get('wins') or 0) + (t.get('losses') or 0) for t in league.standings(SUPABASE_SEASON)}
    if team_name:
        return games.get(_match_team(team_name, CBL_TEAM_NAMES) or _norm_team_id(team_name), 0)
    return sum(games.values()) / len(games) if games else 0

def too_early(least, *teams):
    """Whether any of these teams, or the whole CBL, has played fewer games than that this season and has last season's to show instead."""
    played_so_far = [games_so_far(t) for t in teams or ('',)]
    if None in played_so_far or min(played_so_far) >= least:
        return False
    return all(team_stat_line(t, 'last_season').get('Record') for t in teams) if teams else bool(league.table(LAST_SEASON, finished=True))

def first_meeting(names):
    """Whether these two have yet to play each other this season, and both have last season's numbers."""
    return people.meetings(int(season_year(SUPABASE_SEASON)), *names) == [] and all(team_stat_line(t, 'last_season').get('Record') for t in names)

def little_yet(p, role, least):
    """Whether a player has done less than that this season and more last season."""
    if not season_stats(career_kind(role)):
        return False
    now = played(p, role)
    return now < least and played((last_season_stats if role == 'bat' else last_season_pitching)(p.get('name') or ''), role) > now

def last_says_more(players, role):
    """Whether players side by side are better compared on last season: one has done little yet, and both were here last season. With nothing from
    any of them this season, one who was is enough."""
    had = [played((last_season_stats if role == 'bat' else last_season_pitching)(p.get('name') or ''), role) for p in players]
    return any(little_yet(p, role, ENOUGH_AT_BATS if role == 'bat' else ENOUGH_OUTS) for p in players) and (all(had) or not any(played(p, role) for p in players))

def use_last_season(slab):
    """Whether last season's numbers say more than this season's do yet. Each graphic has its season written on it."""
    design, least = slab['design'], {'bat': ENOUGH_AT_BATS, 'pitch': ENOUGH_OUTS}
    if design in graphics.ONE_SUBJECT:
        role, subject = graphics.role_of(slab), slab_subject(slab)
        # Stats picked by hand are only swapped when this season has nothing at all
        if role == 'team':
            return too_early(ENOUGH_GAMES if design == 'average' else 1, subject[0])
        return little_yet(subject[2] or {}, role, least[role] if design == 'average' else 1)
    names = both_teams()
    if design == 'standings':                       # real from the first game on
        return too_early(.01)
    if design in ('leaders', 'topfive'):
        return too_early(ENOUGH_GAMES, *([names[slab['of']]] if slab['of'] in names else []))
    if design == 'teamleaders':
        return too_early(ENOUGH_GAMES, names[slab['side']])
    if design == 'pitchers':
        return last_says_more([starting_pitcher(side) for side in names], 'pitch')
    show = slab['show']
    if show in ('both', 'average'):
        return too_early(ENOUGH_GAMES, *names.values()) or first_meeting(names.values())
    if show in names:
        return too_early(ENOUGH_GAMES, names[show])
    who = [current_batter()[1] if show == 'batter' else active_pitcher()] if show != 'players' else [player_from_season(p['name'], 'bat') for p in slab['people'] if p['name']]
    who = [p or {} for p in who]
    role = 'pitch' if show == 'pitcher' else 'bat'
    if show == 'players' and not any(played(last_season_stats(p.get('name') or ''), 'bat') for p in who):
        who, role = [player_from_season(p['name'], 'pitch') for p in slab['people'] if p['name']], 'pitch'
    return last_says_more(who, role)

def right_season(slab):
    """The graphic with last season's numbers in place of this season's while there is little of it, unless this season was asked for."""
    lines = slab.get('lines') or []
    if slab['design'] in graphics.EITHER_SEASON:
        if slab['source'] == 'this_season':
            return {**slab, 'source': 'season'}
        return {**slab, 'source': 'last_season'} if slab['source'] == 'season' and use_last_season(slab) else slab
    picked = {line.get('source') for line in lines if line.get('stats') or slab['design'] == 'average'}
    if slab['design'] not in ('slab', 'stats', 'player', 'average') or 'season' not in picked or 'last_season' in picked or not use_last_season(slab):
        return slab
    return {**slab, 'lines': [{**line, 'source': 'last_season'} if line.get('source') == 'season' else line for line in lines]}

def draw_graphic(slab):
    design = slab['design']
    if slab.get('manual'):
        graphic = manual.build(design, slab['manual'])
        if not graphic:
            raise NothingToShow('Nothing is typed in yet')
        if design == 'soon':
            graphic.update(countdown(graphic['time']))
        if design in ('count_corner', 'count_bar') and graphic['time']:
            graphic.update(count_to(graphic['time'], graphic['caption']))
        if design == 'tickets' and graphic['link']:
            graphic.update(ticket_code(graphic['link']))
        if design == 'bumper':
            bumper_graphic(slab)
        return {**graphic, 'design': design, 'sponsor': sponsor_picture(slab)}
    slab = right_season(slab)
    if design == 'stats':
        settled, choice = settle_auto(slab)
        if choice and choice['source'] == 'info':
            return {**slab_graphic({**settled, 'design': 'info'}), 'design': 'info', 'sponsor': sponsor_picture(slab), 'choice': choice}
    graphic = {'slab': slab_graphic, 'text_slab': slab_graphic, 'stats': slab_graphic, 'info': slab_graphic, 'player': player_graphic, 'record': record_graphic, 'atbats': at_bats_graphic, 'opener': opener_graphic, 'sting': sting_graphic, 'replay': replay_graphic, 'ticker': ticker_graphic, 'pitchers': pitchers_graphic,
               'matchup': matchup_graphic, 'lineup': lineup_graphic, 'defense': defense_graphic, 'coach': coach_graphic, 'bar': bar_graphic, 'bumper': bumper_graphic, 'standings': standings_graphic,
               'soon': soon_graphic, 'guest': guest_graphic, 'name': name_graphic, 'count_corner': count_graphic, 'count_bar': count_graphic, 'versus': versus_graphic, 'keys': keys_graphic, 'series': series_graphic, 'week': week_graphic, 'schedule': schedule_graphic, 'event': event_graphic, 'crew': crew_graphic,
               'due': due_graphic, 'change': change_graphic, 'star': star_graphic, 'linescore': linescore_graphic, 'warming': warming_graphic, 'weather': weather_graphic,
               'umpires': umpires_graphic, 'leaders': leaders_graphic, 'topfive': topfive_graphic, 'average': average_graphic, 'teamleaders': team_leaders_graphic, 'summary': summary_graphic, 'scoring': scoring_graphic, 'around': around_graphic, 'tape': tape_graphic, 'signoff': signoff_graphic, 'brb': brb_graphic, 'tickets': tickets_graphic, 'photo': photo_graphic, 'bracket': bracket_graphic}[design](slab)
    graphic.update(design=design, sponsor=sponsor_picture(slab))
    return graphic

def slab_graphic(slab):
    """One player or team: up to three rows (four on the lower third), each a stat or a line of words."""
    slab, choice = settle_auto(slab)
    fields = fill_slab(slab)
    if not fields['name']:
        raise NothingToShow('There is nobody to show yet')
    role, most = graphics.role_of(slab), graphics.MOST_STATS.get(slab['design'], graphics.LINES)
    sources = {line['source'] for line in slab['lines'] if line['kind'] == 'stats' and line['stats']}
    titles = titles_for(fields['name'], fields['team'], sources, role)
    rows, tab, seen = [], '', slab_subject(slab)
    for line in slab['lines']:
        if line['kind'] == 'text':
            rows += [{'text': line['text']}] if line['text'] else []
            continue
        values = slab_values(slab, line['source'], seen) if line['stats'] else {}
        for pick in line['stats']:
            value, label = values.get(pick), graphics.CATALOG[role][line['source']][pick] or pick
            if len(sources) > 1:
                label = titles[line['source']].removesuffix(' Season') + ' ' + label
            rows.append({'label': label.upper(), 'value': NO_STAT if value is None or value == '' else str(value)})
    if len(sources) == 1:
        source = min(sources)
        tab = (choice or {}).get('label') or titles[source]
        tab = slab_label(fields['name'], fields['team'], source, 'pitching' if role == 'pitch' else 'batting') or tab
        games = slab_values(slab, source, seen).get('G') if source in ('season', 'last_season', 'career') and role != 'team' and tab == titles[source] else 0
        if games not in (None, 0, NO_STAT):
            tab += f" ({games} Game{'' if games == 1 else 's'})"
    heading = {'bat': 'Batting', 'pitch': 'Pitching', 'team': 'Team Stats'}[role] if sources else ''
    if role == 'pitch':
        _, _, p, in_game = seen
        if in_game and any(t['pitchers'] and t['pitchers'][0] is p for t in (game_state['away'], game_state['home'])):
            heading = 'Starting Pitcher'
        elif in_game and p is active_pitcher():
            heading = 'Now Pitching'
    team = slab['type'] == 'team'
    out = {'type': slab['type'], 'team': fields['team'], 'first_name': fields['first_name'], 'last_name': fields['last_name'],
           'position': fields['position'], 'number': fields['number'], 'tab': tab, 'heading': slab['header'] or heading, 'rows': rows[:most],
           'colour': SLAB_COLOURS.get(fields['team_colour'].lower(), fields['team_colour']), 'logo': web_picture(fields['team_logo']),
           'headshot': '' if team else web_picture(cut_out(fields['headshot'])) or NO_PHOTO}
    if slab['design'] == 'info':
        found = people.details(fields['name'], fields['team'])
        if not found:
            raise NothingToShow(f"The CBL has no height, weight or hometown for {fields['name']}")
        out['line1'] = '     '.join(x for x in (found['height'], found['weight']) if x)
        out['line2'] = f"Hometown: {found['hometown']}" if found['hometown'] else ''
    out['key'] = [out['team'], fields['name'], *(r.get('label') or r['text'] for r in out['rows'])]
    if choice:
        out['choice'] = {k: choice[k] for k in ('who', 'role', 'source', 'why', 'kind', 'stats', 'label', 'panel', 'batter')}
        out['key'].append(choice['source'])
    return out

def tonight_or_today():
    start = weather.first_pitch_time(setup_state()['first_pitch'])
    return 'Today' if start and start.hour < 17 else 'Tonight'

AT_BATS = 4                     # the most that fit; the latest ones
WHAT_HAPPENED = {**STAT_LABELS_FULL, 'GO': 'Groundout', 'FO': 'Flyout', 'ROE': 'Error', 'SAC': 'Sacrifice', 'FC': "Fielder's Choice", 'HBP': 'Hit By Pitch'}

def at_bats_graphic(slab):
    """What a batter has done each time up in this game: the inning and the result, with the day's line above them."""
    p, in_game = slab_subject(slab)[2:]
    out = slab_graphic({**slab, 'lines': []})
    if not in_game:
        raise NothingToShow(f"{slab['name']} is not in this game's lineup")
    log = p.get('at_bat_log') or []
    if not log and not p.get('plate_appearances') and not p.get('at_bats'):
        raise NothingToShow(f"{p.get('name')} has not batted yet")
    did, line = today_line(p, 'bat')
    first, _, rest = line.partition(', ')
    if log:
        rows = [{'label': ordinal(e['inning']), 'value': WHAT_HAPPENED.get(e['result'], e['result'])} for e in log[-AT_BATS:]]
    else:                                       # their day was typed in, so there are only the totals
        rows = [{'label': k, 'value': str(v)} for k, v in did[:AT_BATS]]
    return {**out, 'heading': 'At-Bats', 'tab': f"{tonight_or_today()}: {first.replace('-', ' for ')}" + (f', {rest}' if rest else ''), 'rows': rows, 'key': [out['team'], p.get('name')]}

FULL_NAMES = {'AVG': 'Batting Average', 'HR': 'Home Runs', 'RBI': 'Runs Batted In', 'OBP': 'On-Base Pct', 'SLG': 'Slugging', 'H': 'Hits', '2B': 'Doubles',
              '3B': 'Triples', 'R': 'Runs', 'SB': 'Stolen Bases', 'BB': 'Walks', 'AB': 'At-Bats', 'G': 'Games', 'W-L': 'Win-Loss', 'K': 'Strikeouts',
              'IP': 'Innings Pitched', 'GS': 'Games Started', 'SV': 'Saves', 'H-AB': 'Hits - At-Bats'}

def wipe_trim(team_name, colour):
    """The team's other colour for the edges of a player's wipe, or white if it wouldn't show up."""
    other = get_team_assets(team_name)['secondary']
    bright = lambda c: sum(w * int(c[i:i + 2], 16) for i, w in ((1, .3), (3, .59), (5, .11)))
    try:
        return other if bright(other) > 110 and abs(bright(other) - bright(colour)) > 50 else '#ffffff'
    except ValueError:
        return '#ffffff'

def player_graphic(slab):
    """One player over the whole screen, with up to four numbers. An arrow can mark any of them, for career highs and the like."""
    slab, choice = settle_auto(slab)
    out, picks, source = slab_graphic(slab), slab['lines'][0].get('stats'), slab['lines'][0].get('source')
    if not picks:
        raise NothingToShow('Pick up to four stats')
    if choice:
        out['choice'] = choice
    for pick, row in zip(picks, out['rows']):
        row.update(label=FULL_NAMES.get(pick, pick), mark=pick in slab['marked'])
    older = source == 'last_season' and out['tab'].split(' ')[0] != season_year(LAST_SEASON)
    title = slab['header'] or (out['tab'] if older else '') or {'season': 'Season Stats', 'last_season': 'Last Season', 'career': 'Career Stats', 'today': "Tonight's Game"}.get(source) or out['tab']
    return {**out, 'title': title, 'mark_note': (slab['mark_note'] or 'Career Highs') if slab['marked'] else '', 'key': [*out['key'], title]}

WHICH_RECORD = {'season': 'Single season franchise record', 'last_season': 'Single season franchise record', 'career': 'Franchise career record', 'today': 'Single game franchise record'}

def record_graphic(slab):
    """A player, a record and its number. The operator decides what is a record: the CBL doesn't publish them."""
    out, line = slab_graphic(slab), slab['lines'][0]
    if not out['rows']:
        raise NothingToShow('Pick the stat')
    row = out.pop('rows')[0]
    if row['value'] == NO_STAT:
        raise NothingToShow('There is no number for that yet')
    out.update(value=row['value'], label=row['label'] or line['stats'][0], heading=slab['header'] or WHICH_RECORD.get(line['source'], 'New record'))
    return {**out, 'key': [*out['key'], out['heading']]}

def both_teams():
    names = {side: game_state[side]['name'] for side in ('away', 'home')}
    if any(n in ('', 'Home', 'Away') for n in names.values()):
        raise NothingToShow('Set up the game first, so both teams are known')
    return names

def side_card(side, team_name, first, last):
    """One half of a two-sided graphic."""
    return {f'{side}_first': first, f'{side}_last': last, f'{side}_logo': web_picture(vmix_logo(team_name)), f'{side}_colour': on_air_colour(team_name)}

def pitchers_graphic(slab):
    names, source = both_teams(), slab['source']
    out = {'rows': [{'label': k} for k in ('ERA', 'IP', 'K', 'BB', 'WHIP', 'GS')], 'key': [source]}
    for side, team_name in names.items():
        p = starting_pitcher(side)
        if not p.get('name'):
            raise NothingToShow(f'{team_name} has no starting pitcher yet')
        values = pitcher_stat_line(p, source)
        for row in out['rows']:
            value = values.get(row['label'])
            row[side] = NO_STAT if value is None else str(value)
        out.update(side_card(side, team_name, *split_name(p['name'])))
        out[f'{side}_shot'] = player_photo(team_name, p['name'])
        out['key'].append(p['name'])
    out['title'] = slab['text']['title'] or 'Starting Pitchers'
    out['note'] = f'{season_year(SUPABASE_SEASON if source == "season" else LAST_SEASON)} Regular Season'
    return out

def field_cards(team_name, batters, pitcher):
    """Whoever is at each position, as fcf_first, fcf_last and so on. Nothing for a position nobody is listed at."""
    cards, out = {p['position'].upper(): p for p in reversed(batters) if p['name']}, {}       # the first one listed wins
    if pitcher['name']:
        cards['P'] = pitcher
    for spot in ('P', 'C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF', 'DH'):
        p = cards.get(spot)
        if p:
            first, last = split_name(p['name'])
            out.update({f'f{spot.lower()}_{k}': v for k, v in (('first', first), ('last', last), ('number', p['number']), (
                'shot', player_photo(team_name, p['name'])))})
    return out

def defense_graphic(slab):
    """Whoever is in the field now. The on-air page shows the outfield, the infield, then the battery and DH."""
    side = slab['side']
    team_name = both_teams()[side]
    cards = field_cards(team_name, _current_lineup(side), _current_pitcher(side))
    if not cards:
        raise NothingToShow(f'{team_name} has no lineup yet')
    spots = [k[1:-5] for k in cards if k.endswith('_last')]
    return {'team': team_name, 'colour': on_air_colour(team_name), 'logo': circle_logo(team_name), 'title1': 'Outfield', 'title2': 'Infield', 'title3': 'Battery & DH',
            **cards, **{f'f{s}_position': s.upper() for s in spots}, 'key': [team_name, *(f"{s} {cards[f'f{s}_first']} {cards[f'f{s}_last']}" for s in spots)]}

def wins_losses(text):
    won, _, lost = str(text or '').partition('-')
    return (int(won), int(lost)) if won.isdecimal() and lost.isdecimal() else (0, 0)

def known_coach(team_name):
    """The head coach who comes with the scoreboard, unless someone else was typed for the team."""
    saved, known = slabs.coach(team_name), people.COACHES.get(_match_team(team_name, CBL_TEAM_NAMES), {})
    return known if plain(saved['name'] or known.get('name')) == plain(known.get('name')) else {}

def coach_before(team_name, saved, known, since, year):
    """A coach's (wins, losses) before this season: what was typed or comes with the scoreboard, then each full season since from the CBL.
    None when some of it isn't known, so a part is never shown as the whole."""
    if saved['record'] and saved['year'] <= year:
        total, first = wins_losses(saved['record']), saved['year']
    elif known.get('record') and known['year'] <= year:
        total, first = wins_losses(known['record']), known['year']
    elif people.FULL_SEASONS <= since < year and not known.get('started'):
        total, first = (0, 0), since
    else:
        return None
    for past in range(first, year):
        if past < people.FULL_SEASONS:
            return None
        row = league.team(SUPABASE_SEASON.replace(str(year), str(past)), _match_team(team_name, CBL_TEAM_NAMES) or _norm_team_id(team_name), finished=True)
        if row.get('wins') is None:
            return None
        total = total[0] + row['wins'], total[1] + (row.get('losses') or 0)
    return total

def coach_words(team_name, role='', source='career'):
    """(name, line 1, line 2) for a head coach. The record is everything before this season plus this season as it goes, or this season alone."""
    saved, year = slabs.coach(team_name), int(season_year(SUPABASE_SEASON))
    known = known_coach(team_name)
    name = saved['name'] or known.get('name') or people.manager(team_name, SUPABASE_SEASON)
    job = f"{split_team(team_name)[1]} {role or 'Head Coach'}".upper()
    since = saved['since'] or known.get('since', 0)
    line = job
    if 0 < since <= year:
        line = f"{job} SINCE {known['started'].upper()}" if known.get('started') and not saved['since'] else f"{ordinal(people.seasons(since, year))} SEASON AS {job}"
    if known.get('owner'):
        line = f"{known['owner'].upper()}, {line}"
    now = wins_losses(team_record(team_name))
    before = coach_before(team_name, saved, known, since, year) if source == 'career' else None
    if known.get('started') and since == year and not saved['record']:
        return name, line, ''               # the season's record isn't all theirs
    won, lost = (sum(x) for x in zip(before or (0, 0), now))
    if not won + lost:
        return name, line, ''
    return name, line, f"{'ALL-TIME' if before else 'THIS SEASON'}: {won}-{lost} ({strip_leading_zero(f'{won / (won + lost):.3f}')})"

def coach_graphic(slab):
    team_name = both_teams()[slab['side']]
    name, line1, line2 = coach_words(team_name, slab['text']['role'], slab['source'])
    if not name:
        raise NothingToShow(f'Type the name of the {team_name} head coach')
    first, last = split_name(name)
    return {'team': team_name, 'colour': on_air_colour(team_name), 'logo': circle_logo(team_name), 'first_name': first, 'last_name': last,
            'line1': line1, 'line2': line2, 'key': [team_name, name]}

def coaches_now():
    """What is saved for tonight's two head coaches, for the form."""
    year = int(season_year(SUPABASE_SEASON))
    out = {}
    for side in ('away', 'home'):
        team_name = game_state[side]['name']
        saved, known = slabs.coach(team_name), known_coach(team_name)
        before = coach_before(team_name, saved, known, saved['since'] or known.get('since', 0), year)
        before = '-'.join(map(str, before)) if before else ''
        out[side] = {**saved, 'since': saved['since'] or '', 'record': before if saved['record'] else '', 'found_record': before, 'team': team_name, 'season': year,
                     'found': known.get('name') or people.manager(team_name, SUPABASE_SEASON), 'found_since': known.get('since', '')}
    return out

@app.route('/api/graphics/coach', methods=['POST'])
def graphics_coach():
    def save():
        data = request.json or {}
        if data.get('side') not in ('away', 'home'):
            raise ValueError('Choose a team')
        if str(data.get('record') or '').strip() and not re.fullmatch(r'\s*\d{1,4}\s*-\s*\d{1,4}\s*', str(data['record'])):
            raise ValueError('Type the record as wins-losses, such as 52-40')
        if str(data.get('since') or '').strip() and not re.fullmatch(r'\s*(19|20)\d\d\s*', str(data['since'])):
            raise ValueError('Type the first season as a year, such as 2024')
        slabs.coach(game_state[data['side']]['name'], {**{k: data.get(k) for k in ('name', 'since', 'record')}, 'year': season_year(SUPABASE_SEASON)})
        return {'coaches': coaches_now()}
    return _slab_reply(save)

def bar_graphic(slab):
    names, text = both_teams(), slab['text']['headline']
    if not text:
        raise NothingToShow('Type the headline')
    team_name = names.get(slab['side'], '')
    return {'team': team_name, 'league': not team_name, 'colour': on_air_colour(team_name or names['home']), 'logo': circle_logo(team_name) if team_name else '',
            'headline': text, 'key': [team_name, text]}

def edge_colour(team_name):
    """A bright line to go beside the team's colour: its second colour, or a lighter version of the first if the second is no brighter."""
    first, second = on_air_colour(team_name), get_team_assets(team_name)['secondary'] or ''
    parts = lambda c: [int(c[i:i + 2], 16) for i in (1, 3, 5)] if re.fullmatch('#[0-9a-fA-F]{6}', c) else [0, 0, 0]
    bright = lambda c: sum(v * w for v, w in zip(parts(c), (.3, .59, .11)))
    return second if bright(second) > bright(first) + 40 else '#' + ''.join(f'{round(v + (255 - v) * .38):02x}' for v in parts(first))

def bumper_graphic(slab):
    logo = sponsor_picture(slab)
    if not logo:
        inning = game_state['inning']
        raise NothingToShow(f"There is no sponsor logo for {f'the {ordinal(inning)} inning' if inning < 10 else 'extra innings'} yet" if slab['sponsor'] == 'inning' else 'Choose a sponsor slot with a logo in it')
    home = both_teams()['home']
    return {'colour': on_air_colour(home), 'colour2': edge_colour(home), 'key': [home, logo]}         # a new inning's sponsor comes in as a new graphic

def guest_graphic(slab):
    names, text = both_teams(), slab['text']
    if not text['name']:
        raise NothingToShow('Type the name')
    team_name, (first, last) = names.get(slab['side'], ''), split_name(text['name'])
    return {'team': team_name, 'league': not team_name, 'colour': on_air_colour(team_name or names['home']), 'logo': circle_logo(team_name) if team_name else '',
            'first_name': first, 'last_name': last, 'line1': text['line1'] or text['line2'], 'line2': text['line2'] if text['line1'] else '', 'key': [team_name, text['name']]}

def name_graphic(slab):
    """One name in the commentary lower third: an anthem singer, a special guest."""
    if not slab['text']['name']:
        raise NothingToShow('Type the name')
    return {'name1': slab['text']['name'], 'sub1': slab['text']['line'], 'key': [slab['text']['name']]}

def clock_time(text):
    """'7:05 PM', '7:05' or '19:05' as 19:05. '' if it isn't a time."""
    m = re.fullmatch(r'(\d{1,2})(?::([0-5]\d))?\s*(?:([ap])\.?m\.?)?', (text or '').strip().lower())
    if not m or not (m[2] or m[3]):
        return ''
    hour = int(m[1])
    if m[3]:
        hour = hour % 12 + 12 * (m[3] == 'p') if 0 < hour < 13 else 24
    elif 0 < hour < 11:
        hour += 12              # nobody plays at 7 in the morning
    return f'{hour:02d}:{m[2] or "00"}' if hour < 24 else ''

COUNT_FROM = 6 * 3600           # further ahead than this it shows the time and doesn't count

def time_words(text):
    at = weather.first_pitch_time(clock_time(text))
    return f"{at.hour % 12 or 12}:{at:%M} {'AM' if at.hour < 12 else 'PM'}" if at else ''

def first_pitch_words():
    """First pitch from Game setup, which is kept as 10:30 or 19:05, so a morning game isn't taken for one at night."""
    at = weather.first_pitch_time(setup_state()['first_pitch'])
    return f"{at.hour % 12 or 12}:{at:%M} {'AM' if at.hour < 12 else 'PM'}" if at else ''

def countdown(text):
    """What the page needs to count down to a time: the moment itself, or the time in words when it is still hours away."""
    at = weather.first_pitch_time(clock_time(text))
    if not at:
        return {}
    return {'until': at.timestamp(), 'big': 'Moments Away'} if at.timestamp() - time.time() < COUNT_FROM else {'big': time_words(text)}

def count_to(text, title=''):
    """The countdown to first pitch, for the corner and the bar. Hours ahead of time it says when that is instead."""
    clock = countdown(text)
    title = title or 'First Pitch'
    return {'title': title, 'caption': title + (' in' if 'until' in clock else ''), **clock, **({'big': 'Soon'} if 'until' in clock else {})}

def count_graphic(slab):
    """Counts down to first pitch, then says Soon until it is thrown, which takes it off."""
    names, text = both_teams(), slab['text']
    if text['time'] and not clock_time(text['time']):
        raise NothingToShow('Type the time like 7:05 PM')
    if _game_started():
        raise NothingToShow('The game has started')
    at = text['time'] or first_pitch_words()
    if not clock_time(at):
        raise NothingToShow('Add the first pitch time in Game setup')
    out = {'colour': on_air_colour(names['home']), 'time': at, **count_to(at, text['title']), 'key': [names['home']]}
    if slab['design'] == 'count_bar':
        out.update(line=text['line'] or f"{names['away']} at {names['home']}", presented='Pre-show presented by')
    return out

def replay_graphic(slab):
    return {'word': slab['text']['word'] or 'Replay', 'colour': on_air_colour(game_state['home']['name'] if setup_state()['complete'] else club_name()), 'key': ['replay']}

def ticker_graphic(slab):
    """Words that run along the bottom: what is typed, then the score here and around the league. New ones join the next time around."""
    names, text = both_teams(), slab['text']
    items = [text[f'line{n}'] for n in (1, 2, 3, 4) if text[f'line{n}']]
    if slab['source'] == 'scores':
        score = lambda g: f"{nickname(g['away'])} {g['away_score']}, {nickname(g['home'])} {g['home_score']} ({g['status']})"
        started = _game_started()
        items = items or ['Play will resume as soon as possible' if started else 'We will start as soon as possible']
        here = {**names, **{f'{s}_score': game_state[s]['score']['R'] for s in names}, 'status': f"{linescore_fields()['half']} of the {ordinal(game_state['inning'])}"}
        items.append(score(here) if started else f"{names['away']} at {names['home']}")
        league.refresh(SUPABASE_SEASON)
        others = [g for g in other_games() if g['away_score'] != '']
        items += ['Around the CBL: ' + '; '.join(score(g) for g in others)] if others else []
    if not items:
        raise NothingToShow('Type what it should say')
    return {'title': text['title'] or 'Rain delay', 'items': items, 'colour': on_air_colour(names['home']), 'key': list(names.values())}

def soon_graphic(slab):
    """Before the game it counts down to first pitch. In a delay it holds the score, or says to stand by."""
    names, text, delay = both_teams(), slab['text'], slab['source'] == 'delay'
    if text['time'] and not clock_time(text['time']):
        raise NothingToShow('Type the time like 7:05 PM')
    stadium, city = ballpark(names['home'])
    out = {'colour': on_air_colour(names['home']), 'cover': slab['behind'] == 'cover', 'key': [slab['source'], *names.values()], 'time': text['time'],
           'place': ', '.join(x for x in (stadium, city_words(city)) if x), 'network_logo': network_logo()}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_record'], out[f'{side}_logo'] = team_record(team_name), circle_logo(team_name)
    if not delay:
        time_set = text['time'] or first_pitch_words()
        clock = countdown(time_set)
        out.update(title=text['title'] or 'Starting Soon', time=time_set, note=text['line'] or nice_date(game_state['game_date']), **{'big': 'Moments Away', **clock},
                   caption=('Starting' if text['time'] else 'First Pitch') + (' in' if 'until' in clock else '') if clock else '')
        return out
    words = time_words(text['time'])
    out.update(title=text['title'] or 'Rain Delay', time='')
    ls, runs = linescore_fields(), [game_state[s]['score']['R'] for s in ('away', 'home')]
    if _game_started():
        out.update(caption=f"{ls['half']} of the {ordinal(game_state['inning'])}", big=f'{runs[0]} - {runs[1]}',
                   note=text['line'] or (f'Expected back at {words}' if words else 'Play will resume as soon as possible'))
    else:
        out.update(caption='New start time' if words else '', big=words or 'Stand By', note=text['line'] or ('' if words else 'We will start as soon as possible'))
    return out

def keys_graphic(slab):
    names, text = both_teams(), slab['text']
    out = {'title': text['title'] or 'Keys to Success', 'colour': on_air_colour(names['home']), 'key': list(names.values())}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_logo'] = circle_logo(team_name)
        typed = [text[f'{side}{n}'] for n in (1, 2, 3) if text[f'{side}{n}']] + ['', '', '']
        out.update({f'{side}{n}': typed[n - 1] for n in (1, 2, 3)})
    if not out['away1'] and not out['home1']:
        raise NothingToShow('Type at least one key for a team')
    return out

TEAM_ROWS = (('Record', 'Record'), ('Last 10', 'Last 10'), ('Runs a game', 'Runs per Game'), ('AVG', 'Batting Average'), ('HR', 'Home Runs'), ('SB', 'Stolen Bases'), ('ERA', 'ERA'))
PLAYER_ROWS = {'bat': (('AVG', 'Batting Average'), ('OBP', 'On-Base'), ('SLG', 'Slugging'), ('OPS', 'OPS'), ('HR', 'Home Runs'), ('RBI', 'RBI'), ('SB', 'Stolen Bases')),
               'pitch': (('ERA', 'ERA'), ('WHIP', 'WHIP'), ('IP', 'Innings'), ('K', 'Strikeouts'), ('BB', 'Walks'))}

def team_line(team_name, source):
    line = team_stat_line(team_name, source)
    games = sum(wins_losses(line.get('Record') or ''))
    if games and line.get('Runs') is not None:
        line['Runs a game'] = f"{line['Runs'] / games:.1f}"
    return line

def cbl_average(role, source):
    """{pick: (number, wording)} for the whole CBL. A rate is everyone's together. A count, such as home runs, is the average
    of the players with enough plate appearances or innings, or of the teams."""
    def words(pick, n):
        if pick == 'IP':
            return format_ip(round(n))
        return strip_leading_zero(f'{n:.3f}') if pick in ('AVG', 'OBP', 'SLG', 'OPS', 'Fielding %') else f'{n:.2f}' if pick in ('ERA', 'WHIP') else f'{n:.1f}'
    mean = lambda values: sum(values) / len(values)
    out = {}
    if role == 'team':
        season = LAST_SEASON if source == 'last_season' else SUPABASE_SEASON
        league.refresh(SUPABASE_SEASON)
        lines = [team_line(t.get('teamName') or '', source) for t in league.table(season, finished=source == 'last_season')]
        for pick in ('Runs a game', *graphics.AVERAGES['team']):
            values = [_num(line[pick], float) for line in lines if line.get(pick) not in (None, '')]
            if values:
                out[pick] = mean(values)
        return {k: (v, words(k, v)) for k, v in out.items()}
    rows, played = season_rows(role, source), Counter()
    if rows is None:
        raise NothingToShow('The season numbers have not come in yet')
    for p in [*rows, *((season_rows('bat', source) or []) if role == 'pitch' else [])]:
        played[p['teamId']] = max(played[p['teamId']], p.get('season_gp') or 0)
    if role == 'bat':
        total = {k: sum(p.get(f'season_{k}') or 0 for p in rows) for k in ('ab', 'h', '2b', '3b', 'hr', 'bb', 'hbp')}
        ups = lambda p: p['season_ab'] + p['season_bb'] + p['season_hbp']
        if not total['ab']:
            return {}
        out = {'AVG': total['h'] / total['ab'], 'SLG': (total['h'] + total['2b'] + 2 * total['3b'] + 3 * total['hr']) / total['ab'],
               'OBP': sum(_num(p['season_obp'], float) * ups(p) for p in rows) / sum(map(ups, rows))}
        out['OPS'] = out['OBP'] + out['SLG']
        regulars = [p for p in rows if p['season_ab'] and ups(p) >= 3.1 * played[p['teamId']]]
        counts = {'HR': 'hr', 'RBI': 'rbi', 'SB': 'sb', 'H': 'h', '2B': '2b', '3B': '3b', 'R': 'runs', 'BB': 'bb'}
    else:
        outs = {id(p): cbl_feed.outs_from_ip(p.get('season_ip') or 0) for p in rows}
        if not sum(outs.values()):
            return {}
        out = {pick: sum((p.get(key) or 0) * outs[id(p)] for p in rows) / sum(outs.values()) for pick, key in (('ERA', 'season_era'), ('WHIP', 'season_whip'))}
        regulars = [p for p in rows if outs[id(p)] and outs[id(p)] >= 3 * played[p['teamId']]]
        counts = {'K': 'k', 'BB': 'bb'}
        if regulars:
            out['IP'] = mean([outs[id(p)] for p in regulars])
    if regulars:
        out.update({pick: mean([p.get(f'season_{key}') or 0 for p in regulars]) for pick, key in counts.items()})
    return {k: (v, words(k, v)) for k, v in out.items()}

def past_average(role, pick, value, usual):
    """1 if a number is better than the average as it is written, -1 if worse, 0 if the same or there is no telling."""
    if pick == 'IP':
        a, b = cbl_feed.outs_from_ip(value), cbl_feed.outs_from_ip(usual)
    else:
        a, b = _num(value, float), _num(usual, float)
    fewer = pick in ('ERA', 'WHIP', 'Errors', 'Runs allowed') or role == 'pitch' and pick == 'BB'
    return ((a > b) - (a < b)) * (-1 if fewer else 1)

def bats_or_pitches(name, source):
    """What a player does more of, from at-bats and outs recorded."""
    bat = {'type': 'player', 'design': 'versus', 'team': '', 'name': name, 'number': '', 'position': '', 'role': 'bat'}
    ab = _num(slab_values(bat, source, slab_subject(bat)).get('AB'), float)
    arm = {**bat, 'role': 'pitch'}
    return 'pitch' if cbl_feed.outs_from_ip(slab_values(arm, source, slab_subject(arm)).get('IP') or 0) > ab else 'bat'

def one_or_two_graphic(slab):
    """One team or player against the CBL average, or two players with the average between them."""
    show, source, text = slab['show'], slab['source'], slab['text']
    year = season_year(LAST_SEASON if source == 'last_season' else SUPABASE_SEASON)
    if show in ('home', 'away'):
        role, team_name = 'team', both_teams()[show]
        on = [(team_name, split_team(team_name), team_line(team_name, source))]
    else:
        if show == 'players':
            people = [(p['team'], p['name']) for p in slab['people'] if p['name']]
            roles = {bats_or_pitches(name, source) for _, name in people}
            if len(roles) > 1:
                raise NothingToShow('Choose two batters or two pitchers')
            role = roles.pop()
        else:
            people, role = [('', '@' + show)], 'bat' if show == 'batter' else 'pitch'
        on = []
        for team_name, name in people:
            one = {'type': 'player', 'design': 'versus', 'team': team_name, 'name': name, 'number': '', 'position': '', 'role': role}
            found = slab_subject(one)
            name = (found[2] or {}).get('name') or ''
            if not name:
                raise NothingToShow('There is nobody to show yet')
            on.append((found[0], split_name(name), slab_values(one, source, found)))
        for _, who, line in on:
            if all(line.get(pick) in (None, '', NO_STAT) for pick, _ in PLAYER_ROWS[role]):
                raise NothingToShow(f"The CBL has no {year} numbers for {' '.join(who)}")
    usual = cbl_average(role, source)
    out = {'title': text['title'] or 'Compared to the CBL', 'heading': f'{year} Season', 'colour': on_air_colour(on[0][0]), 'rows': [], 'key': [show, source, *(' '.join(who) for _, who, _ in on)]}
    for side, (team_name, who, _) in zip(('away', 'home'), on):
        out.update(side_card(side, team_name, *who))
        out[f'{side}_logo'] = circle_logo(team_name)
    if len(on) < 2:
        out.update(home_first='CBL', home_last='Average', home_logo='/brand/art/cbl.webp' if look_has('dark_logos', False) else '/brand/league', home_colour='#35363f')
    for pick, label in TEAM_ROWS if role == 'team' else PLAYER_ROWS[role]:
        values = [line.get(pick) for _, _, line in on]
        if pick not in usual or any(v in (None, '', NO_STAT) for v in values):
            continue
        left, average = str(values[0]), usual[pick][1]
        right = str(values[1]) if len(on) > 1 else average
        ahead = past_average(role, pick, left, right)
        out['rows'].append({'label': label, 'away': left, 'home': right, 'away_best': ahead > 0, 'home_best': len(on) > 1 and ahead < 0, 'avg': average if len(on) > 1 else ''})
    if not out['rows']:
        raise NothingToShow(f'The CBL has no {year} numbers for that yet')
    return out

def average_graphic(slab):
    """One player or team, with the CBL average beside each number. The ones better than average are picked out."""
    role, line = graphics.role_of(slab), slab['lines'][0]
    source = line.get('source') or 'season'
    subject = slab_subject(slab)
    name = subject[0] if role == 'team' else (subject[2] or {}).get('name') or ''
    if not name:
        raise NothingToShow('There is nobody to show yet')
    values, usual, rows = slab_values(slab, source, subject), cbl_average(role, source), []
    for pick in line.get('stats') or graphics.AVERAGES[role][:5]:
        value = values.get(pick)
        if pick not in usual or value in (None, '', NO_STAT):
            continue
        rows.append({'cat': graphics.CATALOG[role][source][pick] or pick, 'name': f'CBL {usual[pick][1]}', 'num': str(value), 'best': past_average(role, pick, value, usual[pick][1]) > 0})
    if not rows:
        raise NothingToShow(f'The CBL has no {season_year(LAST_SEASON if source == "last_season" else SUPABASE_SEASON)} numbers for {name} yet')
    first, last = split_team(name) if role == 'team' else split_name(name)
    return {'colour': on_air_colour(subject[0]), 'head1': first, 'head2': last, 'league': False, 'logo': circle_logo(subject[0]), 'heading': slab['header'] or 'Compared to the CBL average',
            'tab': source_titles()[source], 'rows': rows, 'key': [name, source, *(r['cat'] for r in rows)]}

def team_leaders_graphic(slab):
    """One team's best in five stats. Anyone tied with them is counted after the name."""
    team, rows = both_teams()[slab['side']], []
    for pick in graphics.TEAM_LEADERS[slab['stat']]:
        found = leaders(pick, slab['source'], team)
        if found:
            tied = sum(f[1] == found[0][1] for f in found) - 1
            rows.append({'cat': pick, 'name': found[0][2] + (f' +{tied}' if tied else ''), 'num': found[0][1], 'best': True})
    if not rows:
        raise NothingToShow(no_numbers(slab))
    return {'colour': on_air_colour(team), 'head1': split_team(team)[1] or team, 'head2': 'Leaders', 'league': False, 'logo': circle_logo(team),
            'heading': f"{'Batting' if slab['stat'] == 'bat' else 'Pitching'}, {source_titles()[slab['source']]}", 'tab': '', 'rows': rows, 'key': [team, slab['stat'], slab['source']]}

def versus_graphic(slab):
    """Both teams' numbers side by side, with the better one picked out."""
    if slab['show'] not in ('both', 'average'):
        return one_or_two_graphic(slab)
    names, text = both_teams(), slab['text']
    season = LAST_SEASON if slab['source'] == 'last_season' else SUPABASE_SEASON
    usual = cbl_average('team', slab['source']) if slab['show'] == 'average' else {}
    out = {'title': text['title'] or ('Compared to the CBL' if usual else 'Team Comparison'), 'heading': f'{season_year(season)} Season', 'colour': on_air_colour(names['home']), 'rows': [], 'key': [season, *names.values()]}
    lines = {}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_logo'] = circle_logo(team_name)
        lines[side] = team_line(team_name, slab['source'])
    def worth(value):
        if '-' in str(value):
            won, lost = wins_losses(value)
            return won / ((won + lost) or 1)
        return float(value)
    for pick, label in TEAM_ROWS:
        away, home = lines['away'].get(pick), lines['home'].get(pick)
        if away in (None, '') or home in (None, ''):
            continue
        ahead = (worth(away) - worth(home)) * (-1 if pick == 'ERA' else 1)
        out['rows'].append({'label': label, 'away': str(away), 'home': str(home), 'away_best': ahead > 0, 'home_best': ahead < 0, 'avg': usual[pick][1] if pick in usual else ''})
    if not out['rows']:
        raise NothingToShow(f'The CBL has no {season_year(season)} team stats yet')
    return out

def around_graphic(slab):
    """The other CBL games today, or every result from the last day there were any."""
    league.refresh(SUPABASE_SEASON)
    league.refresh_schedule()
    day, known = league.game_day(), lambda name: get_team_assets(name)['teamName'] or name
    if slab['source'] == 'last':
        made_up = game_state['practice'].get('others') if is_practice() else None
        done = (practice.last_results([name for name, _ in CBL_TEAM_NAMES.values()], made_up['seed'], day) if made_up else
                [g for g in league.schedule() if g['day'] < day and g['away_score'] is not None and g['home_score'] is not None])
        day = max((g['day'] for g in done), default='')
        games = [{'status': 'Final', **g} for g in done if g['day'] == day]
        if not games:
            raise NothingToShow('The CBL has no results from the last week')
    else:
        games = other_games()
        if not games:
            raise NothingToShow('There are no other CBL games today')
    rows = []
    for g in games[:graphics.AROUND_GAMES]:
        row = {'status': g['status']}
        for side, other in (('away', 'home'), ('home', 'away')):
            name, runs = known(g[side]), g[f'{side}_score']
            row.update({side: split_team(name)[1], f'{side}_score': str(runs), f'{side}_logo': circle_logo(name), f'{side}_colour': on_air_colour(name),
                        f'{side}_won': g['status'].startswith('Final') and runs > g[f'{other}_score']})
        rows.append(row)
    us = club_name()
    return {'title': slab['text']['title'] or 'Around the CBL', 'heading': nice_date(day), 'colour': on_air_colour(game_state['home']['name'] if setup_state()['complete'] else us),
            'rows': rows, 'key': [slab['source'], day]}

def tape_graphic(slab):
    """The batter against the pitcher. The visitor is always on the left, whichever of the two they are."""
    names = both_teams()
    up, batter = current_batter()
    arm = active_pitcher()
    if not batter or not batter.get('name'):
        raise NothingToShow(f'{names[up]} has no lineup yet')
    if not arm or not arm.get('name'):
        raise NothingToShow('Choose the pitcher on the scoreboard first')
    out = {'title': slab['text']['title'] or 'Tale of the Tape', 'colour': on_air_colour(names['home']), 'key': [batter['name'], arm['name']]}
    seasons, numbers, bodies = {}, {}, {}
    for side, team_name in names.items():
        p, hits = (batter, True) if side == up else (arm, False)
        first, last = split_name(p['name'])
        out.update(side_card(side, team_name, first, last))
        # Last season's numbers stand in until this one has some, so opening day isn't all zeros
        new = p.get('season_ab') if hits else 'season_era' in p
        old = not new and (last_season_stats if hits else last_season_pitching)(p['name'])
        source = 'last_season' if old else 'season'
        known = new or old or hits and p.get('plate_appearances')
        values = (batter_stat_line if hits else pitcher_stat_line)(p, source) if known else {}
        numbers[side] = [(k, str(values[k])) for k in (('AVG', 'HR', 'RBI', 'OPS') if hits else ('ERA', 'W-L', 'K', 'WHIP')) if values.get(k) not in (None, '', NO_STAT)]
        if numbers[side]:
            seasons[side] = source_titles()[source]
        bodies[side] = people.details(p['name'], team_name)
        position = str(p.get('position') or '').upper() if hits else 'P'
        out.update({f'{side}_logo': circle_logo(team_name), f'{side}_shot': player_photo(team_name, p['name']),
                    f'{side}_tag': ' '.join(x for x in (position, f"#{p['number']}" if p.get('number') else '') if x),
                    f'{side}_line': f"Today: {today_line(p, 'bat' if hits else 'pitch', 2)[1]}" if p.get('plate_appearances' if hits else 'outs_recorded') else ''})
    same = set(seasons.values())
    out['heading'] = same.pop() if len(same) == 1 else ', '.join(f"{out[f'{s}_last']} {year.removesuffix(' Season')}" for s, year in seasons.items())
    blank = {'label': '', 'away_label': '', 'home_label': '', 'away': '', 'home': ''}
    out['rows'] = [{**blank, 'label': k.title(), **{s: bodies[s][k] for s in names}} for k in ('height', 'weight') if all(bodies[s].get(k) for s in names)]
    for away, home in itertools.zip_longest(numbers['away'], numbers['home'], fillvalue=('', '')):
        out['rows'].append({**blank, 'away_label': away[0], 'away': away[1], 'home_label': home[0], 'home': home[1]})
    if not out['rows']:
        raise NothingToShow(f"The CBL has no numbers for {batter['name']} or {arm['name']} yet")
    return out

def our_team():
    return get_team_assets(club_name())['teamName']

def coming_games(home=False):
    """Our games still to play, soonest first. Tonight's is left out once it is over."""
    today = datetime.strptime(league.game_day(), '%Y-%m-%d').date()
    return [g for g in team_schedule(our_team()) if not g['score'] and not g['off'] and (g['home'] or not home)
            and (g['day'] > today or g['day'] == today and not _game_started())]

def opener_graphic(slab):
    """Starts the broadcast: one team, the other, then the two together. It goes off by itself."""
    m, now = matchup_graphic({**slab, 'text': {**slab['text'], 'city': ''}}), playoff_now()
    return {**{k: v for k, v in m.items() if k != 'network_logo'}, 'title': slab['text']['title'] or (now['label'] if now else f"{tonight_or_today()} on {broadcast()['name']}"),
            'between': 'at', 'colour': m['home_colour']}

def sting_graphic(slab):
    """Into a break, or back from one. The one into it stays until the break is rolled, so the camera isn't seen again."""
    back, text = slab['source'] == 'back', slab['text']
    out = {'title': text['title'] or ('Welcome Back' if back else "We'll Be Right Back"), 'line': text['line'], 'colour': on_air_colour(club_name()), 'network_logo': network_logo(), 'tag': ''}
    with contextlib.suppress(NothingToShow):                # before the game there is no score, only the broadcast's logo
        out.update({k: v for k, v in score_so_far().items() if k != 'network_logo'}, network_logo='')
    return {**out, 'key': [slab['source']]}

def signoff_graphic(slab):
    """Good night: the score, our next home game, and where to find us."""
    text, b = slab['text'], broadcast()
    out = {'title': text['title'] or 'Thanks for Watching', **score_so_far(), 'link': text['link'] or b['tickets'], 'handle': text['handle'] or b['handle']}
    out.update(next_home_game() or {'next_title': '', 'next_name': '', 'bye': 'See you next time'})
    return out

def score_so_far():
    """The score and the inning, down the left of a full screen."""
    names = both_teams()
    if not _game_started():
        raise NothingToShow('The game has not started yet')
    final, inning = game_state.get('game_final'), game_state['inning']
    half = half_over()
    runs = {s: game_state[s]['score']['R'] for s in names}
    out = {'network_logo': network_logo(), 'colour': on_air_colour(names['home']), 'key': [*names.values()],
           'tag': final_words() if final else f"{('Mid' if half[1] else 'End') if half else 'Top' if game_state['top_inning'] else 'Bot'} {ordinal(half[0] if half else inning)}"}
    for side, other in (('away', 'home'), ('home', 'away')):
        out.update({f'{side}_nick': split_team(names[side])[1], f'{side}_R': str(runs[side]), f'{side}_logo': circle_logo(names[side]),
                    f'{side}_colour': on_air_colour(names[side]), f'{side}_won': bool(final and runs[side] > runs[other])})
    return out

def number_tag(p):
    return ' '.join(x for x in (f"#{p['number']}" if p.get('number') else '', str(p.get('position') or '').upper()) if x)

def brb_graphic(slab):
    """For a gap in the game: the score, and who bats next. The next pitch takes it off."""
    out = {'title': slab['text']['title'] or 'Be Right Back', **score_so_far(), 'line': slab['text']['line'] or broadcast()['tickets'], 'due_title': '', 'bye': 'Stay with us'}
    try:
        side, coming = coming_up()
    except NothingToShow:                        # the game is over, or there is no lineup
        return out
    team = game_state[side]
    out.update(due_title='Due Up', due_logo=circle_logo(team['name']), due_colour=on_air_colour(team['name']))
    for i, p in enumerate(coming, 1):
        line = ('Today: ' if p.get('plate_appearances') else '') + batter_note(p) or 'First time up'
        out.update({f'p{i}_name': p['name'], f'p{i}_number': str(p.get('number') or ''), f'p{i}_line': '\u2003'.join(x for x in (number_tag(p), line) if x),
                    f'p{i}_shot': player_photo(team['name'], p['name'])})
    return out

def next_home_game():
    """Our next game at home, for a panel of its own. None when there isn't one."""
    game = next(iter(coming_games(home=True)), None)
    if not game:
        return None
    opponent = get_team_assets(game['opponent'])['teamName'] or game['opponent']
    return {'next_title': 'Next Home Game', 'next_name': f'vs {split_team(opponent)[1]}', 'next_logo': circle_logo(opponent), 'next_date': f"{game['day']:%A, %B} {game['day'].day}",
            'next_time': game['time'] or 'Time TBA', 'next_info': game['theme']}

def ticket_code(link):
    """The address as it reads on screen, and as a code to scan."""
    address = link if link.lower().startswith(('https://', 'http://')) else 'https://' + link
    if not re.fullmatch(r'(?i)https?://[^\s/.]+(\.[^\s/.]+)+([/?#]\S*)?', address):
        raise NothingToShow('The web address should look like yourteam.com/tickets')
    return {'link': re.sub(r'(?i)^https?://(www\.)?', '', link).split('?')[0].rstrip('/'), 'code_image': qr.picture(address)}

def tickets_graphic(slab):
    """A code that opens the ticket page, beside our next home game."""
    text = slab['text']
    link = text['link'] or broadcast()['tickets']
    if not link:
        raise NothingToShow('Type a web address, or add your ticket link in Settings')
    out = {'title': text['title'] or 'Get Your Tickets', 'call': text['call'] or 'Scan to Buy', 'offer': text['offer'], 'network_logo': network_logo(), 'colour': on_air_colour(club_name()), **ticket_code(link),
           **(next_home_game() or {'next_title': '', 'next_name': '', 'bye': 'See you at the ballpark'})}
    return {**out, 'key': [out['title'], out['link'], out['next_name']]}

def photo_graphic(slab):
    """Any picture, in a frame. One that is a different shape has a soft copy of itself behind it."""
    image = os.path.join(GRAPHIC_IMAGES, slab['image']) if slab['image'] else ''
    if not os.path.isfile(image):
        raise NothingToShow('Upload a photo')
    back, us = image[:-len('.jpg')] + '-back.jpg', get_team_assets(club_name())['teamName'] or club_name()
    return {'title': slab['text']['title'] or us, 'caption': slab['text']['caption'], 'image': web_picture(image), 'back_image': web_picture(back) if os.path.isfile(back) else '',
            'crop': slab['source'] == 'fill', 'colour': on_air_colour(us), 'key': [slab['image']]}

PLAYOFF_LINE_FROM = 30          # games a team, on average, before the standings show who is in

def playoff_spots(season, table):
    """How many teams make the playoffs. Before 2027 it is however many the CBL says did. 0 when that isn't known."""
    return 6 if int(season_year(season)) >= playoffs.SIX_TEAMS else sum(t.get('clinchedPlayoffBerth') is True for t in table)

def standings_graphic(slab):
    names, last = both_teams(), slab['source'] == 'last_season'
    season = LAST_SEASON if last else SUPABASE_SEASON
    if not last:
        league.refresh(season)
    rows = []
    for t in league.table(season, finished=last)[:graphics.STANDINGS_ROWS]:
        name, back = get_team_assets(t.get('teamName') or '')['teamName'], t.get('gamesBack')
        rows.append({'rank': f"{t['rank']}." if t.get('rank') else '', 'colour': on_air_colour(name), 'icon': circle_logo(name), 'name': name, 'record': f"{t.get('wins') or 0}-{t.get('losses') or 0}",
                     'pct': strip_leading_zero(f"{t.get('pct') or 0:.3f}"), 'back': f'{back:g}' if back else '-', 'last10': t.get('last10') or '-', 'streak': t.get('streak') or '-',
                     **{side: _norm_team_id(name) == _norm_team_id(names[side]) for side in ('away', 'home')}})
        if rows[-1]['away'] or rows[-1]['home']:
            rows[-1]['icon'] = bug_logo(name)           # their rows are in the team's colour
    if not rows:
        raise NothingToShow(f'The CBL has no {season_year(season)} standings yet')
    table = league.table(season, finished=last)[:len(rows)]
    played = sum((t.get('wins') or 0) + (t.get('losses') or 0) for t in table) / len(rows)
    spots, clinched = playoff_spots(season, table) if last or played >= PLAYOFF_LINE_FROM else 0, [t.get('clinchedPlayoffBerth') is True for t in table]
    for i, r in enumerate(rows):
        r['cut'] = i + 1 == spots < len(rows)
        if clinched[i]:
            r['name'] += ' ★'
    return {'colour': on_air_colour(names['home']), 'away_colour': on_air_colour(names['away']), 'home_colour': on_air_colour(names['home']),
            'title': slab['text']['title'] or 'CBL Standings', 'heading': f'{season_year(season)} Season' + (', ★ Clinched playoffs' if any(clinched) else ''), 'rows': rows, 'key': [season, *names.values()]}

def lineup_graphic(slab):
    """The batting order, and whoever starts at each position on the field. A position nobody is listed at has no card."""
    side = slab['side']
    team_name = both_teams()[side]
    batters = [p for p in starting_lineup(side) if p['name']]
    if not batters:
        raise NothingToShow(f'{team_name} has no lineup yet')
    out = {'team': team_name, 'colour': on_air_colour(team_name), 'logo': circle_logo(team_name), 'head1': 'STARTING', 'head2': 'LINEUP',
           'title': 'DEFENSIVE LINEUP', 'rows': [{k: p[k].upper() if k == 'position' else p[k] for k in ('number', 'name', 'position')} for p in batters]}
    out.update(field_cards(team_name, batters, starting_pitcher_row(side)))
    out['key'] = [team_name, *(p['name'] for p in batters)]
    return out

def city_words(city):
    return 'Chatham, ON' if city == 'Chatham-Kent' else f'{city}, ON' if city else ''

def matchup_graphic(slab):
    names, text = both_teams(), slab['text']
    out = {'key': list(names.values())}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_record'] = team_record(team_name)
        out[f'{side}_logo'] = circle_logo(team_name)
    stadium, city = ballpark(names['home'])
    now = playoff_now()
    if now:
        city, game_day = '', now['words'] or nice_date(game_state['game_date'])
    else:
        city, game_day = city_words(city), nice_date(game_state['game_date'])
    # The network's logo stands in for the title, until one is typed
    b = broadcast()
    out.update(title=text['title'] or b['name'], network_logo='' if text['title'] else network_logo(), venue=text['venue'] or stadium,
               city=text['city'] or city, date=text['date'] or game_day,
               round=now['label'] if now and not text['city'] else '')
    return out

# Our regular season games against each team up to the end of 2026, won and lost. The CBL's own lists are missing some of these.
ALL_TIME = {'Baycats': (5, 11), 'Red Sox': (7, 9), 'Royals': (9, 7), 'Cardinals': (8, 8), 'Panthers': (10, 8), 'Majors': (4, 14), 'Maple Leafs': (10, 5), 'Jackfish': (3, 13)}

def all_time_line(names, short):
    """Our regular season record against the other team. The CBL's results are added from 2027 on."""
    us = next((n for n in names.values() if short[n] == 'Barnstormers'), '')
    them = next((n for n in names.values() if short[n] in ALL_TIME), '')
    if not us or not them:
        return ''
    won, lost = ALL_TIME[short[them]]
    for year in range(2027, int(season_year(SUPABASE_SEASON)) + 1):
        met = people.meetings(year, *names.values())
        if met is None:
            return ''
        for g in met:
            if g['playoff']:
                continue
            if (split_team(g['home_team_name'])[1] == 'Barnstormers') == (g['home_score'] > g['away_score']):
                won += 1
            else:
                lost += 1
    if won == lost:
        return f'All-time series tied {won}-{lost}'
    return f"{short[us if won > lost else them]} lead the all-time series {max(won, lost)}-{min(won, lost)}"

def series_lines(names):
    """Up to four facts about the two teams, best first."""
    short = {n: split_team(n)[1] for n in names.values()}
    met = people.meetings(int(season_year(SUPABASE_SEASON)), *names.values())
    lines = []
    def winner(g): return g['away_team_name'] if g['away_score'] > g['home_score'] else g['home_team_name']
    if met:
        won = Counter(winner(g) for g in met if not g['playoff'])
        a, b = sorted(names.values(), key=lambda n: -won[n])
        if won:
            lines.append(f'Season series tied {won[a]}-{won[b]}' if won[a] == won[b] else f'{short[a]} lead the season series {won[a]}-{won[b]}')
        last = met[0]
        high, low = max(last['away_score'], last['home_score']), min(last['away_score'], last['home_score'])
        day = schedule_sheet.read_date(str(last.get('game_date') or ''), datetime.now().date())
        lines.append(f"Last meeting: {short.get(winner(last), winner(last))} {high}-{low}" + (f', {day:%B} {day.day}' if day else ''))
    elif met is not None:
        lines.append('First meeting of the season')
        year = season_year(LAST_SEASON)
        won = Counter(winner(g) for g in people.meetings(int(year), *names.values()) or [] if not g['playoff'])
        if won:
            a, b = sorted(names.values(), key=lambda n: -won[n])
            lines.append(f'{year} season series tied {won[a]}-{won[b]}' if won[a] == won[b] else f'{short[a]} won the {year} season series {won[a]}-{won[b]}')
    ever = all_time_line(names, short)
    if ever:
        lines.insert(1, ever)
    recent = [(short[n], team_stat_line(n, 'season').get('Last 10')) for n in names.values()]
    if all(r for _, r in recent):
        lines.append('Last 10: ' + ', '.join(f'{n} {r}' for n, r in recent))
    return lines

PLAYOFFS_PATH = os.path.join(BESIDE, 'playoffs.json')

def playoff_settings():
    """{year: {round number: {name, best}}} for the rounds named by hand."""
    return {year: {n: r for n, r in rounds.items() if isinstance(r, dict)} for year, rounds in (disk.read(PLAYOFFS_PATH) or {}).items() if isinstance(rounds, dict)}

def nickname(team_name):
    return split_team(get_team_assets(team_name)['teamName'] or team_name)[1]

def playoff_games(year):
    """That year's playoff games, with tonight's result as soon as it is known here."""
    found = [dict(g) for g in playoffs.games(year) or []]
    choice, names = setup_state()['playoff'], {s: game_state[s]['name'] for s in ('away', 'home')}
    if not setup_state()['complete'] or choice == 'no' or is_practice() and choice != 'yes' or any(n in ('', 'Home', 'Away') for n in names.values()):
        return found, None
    day = str(game_state.get('game_date') or '')[:10]
    if day[:4] != str(year):
        return found, None
    def sides(g):
        teams = {_norm_team_id(g[s]): g[s] for s in ('away', 'home')}
        return {s: teams.get(_match_team(n, teams)) for s, n in names.items()}
    tonight = next((g for g in found if g['day'] == day and sides(g) == {s: g[s] for s in names}), None)
    if not tonight and choice == 'yes':
        # The CBL hasn't listed it. Use its spelling of the teams if they have met already, so the wins are counted together
        known = next((x for x in map(sides, found) if None not in x.values() and x['away'] != x['home']), names)
        tonight = {'day': day, **known}
        found = sorted([*found, tonight], key=lambda g: g['day'])
    if tonight:
        score = {s: game_state[s]['score']['R'] for s in names} if game_state.get('game_final') else dict.fromkeys(names)
        tonight.update(away_score=score['away'], home_score=score['home'])
    return found, tonight

def playoff_table(year):
    """That season's standings, first place first."""
    now, last = (int(season_year(s)) for s in (SUPABASE_SEASON, LAST_SEASON))
    table = league.table(SUPABASE_SEASON) if year == now else league.table(LAST_SEASON, finished=True) if year == last else []
    return sorted((t for t in table if t.get('rank') and t.get('teamName')), key=lambda t: t['rank'])

def playoff_rounds(year, found):
    """The rounds of that year's playoffs, placed by its standings."""
    listed = {_norm_team_id(g[s]): g[s] for g in found for s in ('away', 'home')}
    return playoffs.rounds(found, playoff_settings().get(str(year)), year, [listed.get(_match_team(t['teamName'], listed), t['teamName']) for t in playoff_table(year)])

def playoff_now():
    """Tonight's series, or None when this isn't a playoff game."""
    year = int(season_year(SUPABASE_SEASON))
    found, tonight = playoff_games(year)
    if not tonight:
        return None
    for r in playoff_rounds(year, found):
        for s in r['series']:
            if any(g is tonight for g in s['games']):
                number = next(i for i, g in enumerate(s['games'], 1) if g is tonight)
                side = {tonight[k]: k for k in ('away', 'home')}
                return {'name': r['name'], 'best': r['best'], 'series': s, 'number': number, 'words': playoffs.words(s, r['best'], nickname),
                        'label': r['name'] if r['best'] == 1 else f"{r['name']}, Game {number}", 'wins': {side[t]: n for t, n in s['wins'].items()}}

def playoff_lines(now):
    """Where the series stands and the last three games, for the series graphic."""
    lines = [now['words'] or ('Winner moves on' if now['best'] == 1 else f"Game {now['number']} of a best of {now['best']}")]
    played = [(i, g) for i, g in enumerate(now['series']['games'], 1) if playoffs.winner(g)]
    for i, g in played[-3:]:
        won, lost = ('away', 'home') if playoffs.winner(g) == g['away'] else ('home', 'away')
        lines.append(f"Game {i}: {nickname(g[won])} {g[won + '_score']}, {nickname(g[lost])} {g[lost + '_score']}")
    return lines

def bracket_graphic(slab):
    """Every series, a column for each round. Rounds still to come have blank spots."""
    year = int(season_year(LAST_SEASON if slab['source'] == 'last_season' else SUPABASE_SEASON))
    found, _ = playoff_games(year)
    if not found:
        raise NothingToShow(f'The CBL has no {year} playoff games yet')
    table = playoff_rounds(year, found)[-playoffs.MOST_ROUNDS:]
    rows, heads = [], [r['name'] for r in table]
    standing = {_norm_team_id(t['teamName']): f"{ordinal(t['rank'])}, {t.get('wins') or 0}-{t.get('losses') or 0}" for t in playoff_table(year)}
    def card(number, teams, series=None):
        row = {'round': str(number)}
        for side, t in zip(('away', 'home'), teams):
            row.update({side: nickname(t) if t else 'TBD', f'{side}_wins': str(series['wins'][t]) if series and series['games'] else '', f'{side}_logo': circle_logo(t) if t else '',
                        f'{side}_line': standing.get(_match_team(t, standing), '') if t else '', f'{side}_colour': on_air_colour(t) if t else '#3a3a3d', f'{side}_won': bool(t and series and series['winner'] == t)})
        rows.append(row)
    for n, r in enumerate(table, 1):
        for s in r['series']:
            card(n, s['teams'], s)
    while len(table[-1]['series']) > 1 and len(heads) < playoffs.MOST_ROUNDS:
        # Winners go in as soon as they are known
        through = [s['winner'] for s in table[-1]['series']]
        coming = [through[i:i + 2] for i in range(0, len(through) - 1, 2)]
        for pair in coming:
            card(len(heads) + 1, pair)
        heads.append('Championship Series' if len(coming) == 1 else 'Semifinals')
        table.append({'series': [{'winner': ''}] * len(coming)})
    return {'title': slab['text']['title'] or f'{year} CBL Playoffs', 'colour': on_air_colour(game_state['home']['name'] if setup_state()['complete'] else our_team()),
            **{f'head{n}': (heads + [''] * 4)[n - 1] for n in (1, 2, 3, 4)}, 'rows': rows[:7], 'key': [year, slab['source']]}

def series_graphic(slab):
    names, text = both_teams(), slab['text']
    out = {'key': list(names.values())}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_record'] = team_record(team_name)
        out[f'{side}_logo'] = circle_logo(team_name)
    now = playoff_now()
    automatic = (playoff_lines(now) if now else series_lines(names)) + [''] * 4
    out['title'] = text['title'] or (now['name'] if now else 'Series Matchup')
    out.update({f'line{i}': text[f'line{i}'] or automatic[i - 1] for i in (1, 2, 3, 4)})
    return out

def week_graphic(slab):
    text, out = slab['text'], {'key': [p['name'] for p in slab['people']]}
    for side, p in zip(('away', 'home'), slab['people']):
        out.update(side_card(side, p['team'], *split_name(p['name'])))
        out[f'{side}_shot'] = player_photo(p['team'], p['name'])
    typed = text['title1'] or text['title2']
    out.update(title1=text['title1'] if typed else 'Player & Pitcher', title2=text['title2'] if typed else 'of the Week')
    return out

def team_schedule(club):
    """One team's games as {day, time, opponent, home, theme, off, score: (theirs, the opponent's)}. The CBL has every team's.
    The schedule sheet adds our theme nights, and stands in for the CBL if it has nothing."""
    league.refresh_schedule()
    schedule_sheet.refresh(schedule_link())
    known = sorted({_norm_team_id(g[s]) for g in league.schedule() for s in ('home', 'away')})
    team_id = lambda name: _match_team(name, known) or _norm_team_id(name)       # "Barnstormers" is enough
    ours = team_id(club)
    us = ours == team_id(our_team())
    sheet = schedule_sheet.upcoming(schedule_link(), '') if us else []
    themes = {g['day'].isoformat(): g['theme'] for g in sheet if g['theme']}
    games = []
    for g in league.schedule():
        sides = {_norm_team_id(g['home']): 'home', _norm_team_id(g['away']): 'away'}
        side = sides.get(ours)
        if side:
            other = 'away' if side == 'home' else 'home'
            score = (g[f'{side}_score'], g[f'{other}_score']) if g[f'{side}_score'] is not None else None
            games.append({'day': datetime.strptime(g['day'], '%Y-%m-%d').date(), 'time': g['time'], 'opponent': g[other], 'home': side == 'home',
                          'theme': themes.get(g['day'], ''), 'off': g['off'], 'score': score})
    if not games:
        games = [{**g, 'time': re.sub('([ap])m$', lambda m: f' {m[1].upper()}M', schedule_sheet.time_text(g['time'])), 'opponent': get_team_assets(g['opponent'])['teamName'] or g['opponent'],
                  'off': False, 'score': None} for g in sheet]
    # Tonight's result is known here before the CBL posts it
    if game_state.get('game_final'):
        now = {s: team_id(get_team_assets(game_state[s]['name'])['teamName']) for s in ('home', 'away')}
        for side, other in (('home', 'away'), ('away', 'home')):
            tonight = [g for g in games if now[side] == ours and team_id(g['opponent']) == now[other] and g['day'].isoformat() == league.game_day()]
            if len(tonight) == 1 and not tonight[0]['score']:
                tonight[0]['score'] = (game_state[side]['score']['R'], game_state[other]['score']['R'])
    return games

def schedule_card(day, games):
    """One day. Two games against the same team share a card."""
    out = {'dow': f'{day:%A}', 'day': str(day.day)}
    if not games:
        return out
    g, times, tags = games[0], [], []
    for each in games:
        if each['score']:
            us, them = each['score']
            tags.append('W' if us > them else 'L' if us < them else 'T')
            times.append(f'{max(us, them)}-{min(us, them)}')
        else:
            times.append(each['off'].title() if each['off'] else each['time'] or 'Time TBA')
    if len(times) > 1 and all(t[-3:] == times[-1][-3:] in (' AM', ' PM') for t in times):
        times = [t[:-3] for t in times[:-1]] + times[-1:]
    host = split_team(get_team_assets(g['opponent'])['teamName'] or g['opponent'])
    return {**out, 'game': True, 'home': g['home'], 'away': not g['home'], 'icon': circle_logo(get_team_assets(g['opponent'])['teamName'] or g['opponent']),
            'name': ('vs ' if g['home'] else 'at ') + host[1], 'time': ' & '.join(times), 'tag': ' '.join(tags), 'info': g['theme'] or ('Home' if g['home'] else host[0])}

def schedule_graphic(slab):
    """Seven days of games: the week from Sunday, or the seven days from today. When nothing is left to play in them, the next ones that have a game."""
    club = get_team_assets(slab['club'] or club_name())['teamName']
    games = team_schedule(club)
    if not games:
        raise NothingToShow('The schedule has not come in from the CBL yet. Try again in a moment')
    today = datetime.strptime(league.game_day(), '%Y-%m-%d').date()
    coming = next((g['day'] for g in games if g['day'] >= today and not g['score'] and not g['off']), None)
    if not coming:
        raise NothingToShow(f'{club} has no more games on the schedule')
    if slab['source'] == 'days':
        first = today if (coming - today).days < 7 else coming
    else:
        first = coming - timedelta(days=(coming.weekday() + 1) % 7)
    days = [first + timedelta(days=i) for i in range(7)]
    last, (city, nick) = days[-1], split_team(club)
    return {'colour': on_air_colour(club), 'logo': circle_logo(club), 'city': city, 'nick': nick, 'title': slab['text']['title'] or 'Upcoming Schedule',
            'heading': f'{first:%B} {first.day} - ' + (f'{last:%B} ' if last.month != first.month else '') + str(last.day),
            'rows': [schedule_card(d, [g for g in games if g['day'] == d]) for d in days], 'key': [club, first.isoformat()]}

def event_graphic(slab):
    """An event, or the next home game from the schedule sheet for anything left blank."""
    text = slab['text']
    us = get_team_assets(club_name())['teamName']
    schedule_sheet.refresh(schedule_link())
    game = next((g for g in next_games() if g['home']), None)
    if not text['headline'] and not game:
        raise NothingToShow('Type a headline, or add the schedule sheet in Settings')
    out = {'headline': text['headline'], 'date': text['date'], 'details': text['details'], 'link': text['link'] or broadcast()['tickets']}
    if game and not text['headline']:
        stadium = ballpark(us)[0]
        when = f"{game['day']:%a, %b} {game['day'].day}" + (f" | {schedule_sheet.time_text(game['time'])[:-2]} {schedule_sheet.time_text(game['time'])[-2:].upper()}" if game['time'] else '')
        out['headline'] = game['theme'] or f"Next home game vs. {split_team(game['opponent'])[1]}"
        out['date'] = text['date'] or ' - '.join(x for x in (when, stadium) if x)
    image = os.path.join(GRAPHIC_IMAGES, slab['image']) if slab['image'] else ''
    out.update(image=web_picture(image) if os.path.isfile(image) else '', colour=on_air_colour(us))
    out['key'] = [out['headline'], out['date']]
    return out

def interview_graphic(slab):
    """Tonight's featured player and who is talking to them. The player can be typed as a name or a number."""
    text = slab['text']
    if not text['name1']:
        raise NothingToShow('Type the name or number of the featured player')
    found = find_players(text['name1'])
    if len(found) > 1 and text['name1'].isdecimal():
        raise NothingToShow(f"Both teams have a number {text['name1']}. Type the name")
    out = {'name1': found[0][2]['name'] if len(found) == 1 else text['name1'], 'sub1': text['sub1'] or 'Featured Player'}
    if text['name2']:
        job = next((c.get('role') for c in setup_state()['broadcasters'] if (c.get('name') or '').strip().casefold() == text['name2'].casefold()), '')
        out.update(name2=text['name2'], sub2=text['sub2'] or (job or '').strip() or broadcast()['name'])
    return {**out, 'key': [out['name1'], text['name2']]}

def crew_graphic(slab):
    if slab.get('source') == 'interview':
        return interview_graphic(slab)
    if slab['text']['name1'] or slab['text']['name2']:
        out = {k: v for k, v in slab['text'].items() if v}
        if not slab['text']['name1']:
            out = {'name1': out['name2'], 'sub1': out.get('sub2', '')}
        return {**out, 'key': [slab['text']['name1'], slab['text']['name2']]}
    crew = [c for c in setup_state()['broadcasters'][:2] if (c.get('name') or '').strip()]
    if not crew:
        raise NothingToShow('Add the broadcast crew in Game setup')
    out = {'key': [c['name'] for c in crew]}
    for i, c in enumerate(crew, 1):
        out[f'name{i}'] = c['name'].strip()
        out[f'sub{i}'] = slab['text'][f'sub{i}'] or (c.get('role') or '').strip()
    return out

def side_up():
    """The side at bat, or once the third out is in, the side coming up."""
    return 'away' if game_state['top_inning'] == (game_state['outs'] < 3) else 'home'

def left_on(side):
    """A team's left on base. Runners still on count once the third out is in."""
    over = game_state['outs'] > 2 and game_state[side] is batting_team()
    return game_state[side].get('lob', 0) + (sum(1 for runner in game_state['bases'].values() if runner) if over else 0)

def half_over():
    """(inning, whether it was the top) from a third out until the next half gets under way. None the rest of the time."""
    if game_state.get('game_final'):
        return None
    if game_state['outs'] > 2:
        return game_state['inning'], game_state['top_inning']
    last = game_state.get('last_half')
    started = game_state['outs'] or game_state['balls'] or game_state['strikes'] or game_state.get('batter_done')
    if not last or started or batting_team()['current_batter_index'] != last['next']:
        return None
    return last['inning'], last['top']

def break_line():
    """Both teams' runs, hits, errors and left on base while a half is over, or None."""
    ended = half_over()
    if not ended:
        return None
    return {'bug': True, 'bug_title': f"{'Middle' if ended[1] else 'End'} of the {ordinal(ended[0])}", **both_lines()}

def both_lines():
    """Each team's name, logo, colour, runs, hits, errors and left on base."""
    out = {}
    for side in ('away', 'home'):
        team = game_state[side]
        out.update({f'{side}_nick': split_team(team['name'])[1], f'{side}_logo': web_picture(vmix_logo(team['name'])),
                    f'{side}_colour': on_air_colour(team['name']), f'{side}_LOB': str(left_on(side)),
                    **{f'{side}_{k}': str(team['score'][k]) for k in ('R', 'H', 'E')}})
    return out

LINESCORE_INNINGS = 15          # as many as fit across. A longer game shows its last 15.

def linescore_graphic(slab):
    """Runs by inning for both teams, with room for every inning from the start."""
    names, line, g = both_teams(), build_linescore(), game_state
    final, bottom = line['game_final'], not line['top_inning']
    spare = [''] * (regulation() - len(line['innings']))
    innings = [str(i) for i in range(1, len(line['innings']) + len(spare) + 1)]
    runs = {side: line[side + '_line'] + spare for side in ('away', 'home')}
    if final and not bottom:
        runs['home'][g['inning'] - 1] = 'X'                 # they were ahead, so they didn't bat
    at = g['inning'] - 1 if g['outs'] < 3 and not final else -1
    first = max(0, len(innings) - LINESCORE_INNINGS)
    between = break_line()
    if final:
        title = 'Final' + (f" ({g['inning']} innings)" if g['inning'] != 9 else '')
    else:
        title = between['bug_title'] if between else f"{'Bottom' if bottom else 'Top'} of the {ordinal(g['inning'])}"
    return {**both_lines(), 'title': title, 'innings': innings[first:], 'away_runs': runs['away'][first:], 'home_runs': runs['home'][first:],
            'now': at - first if at >= 0 and not between else -1, 'batting': 'home' if bottom else 'away', 'key': list(names.values())}

def weather_graphic(slab):
    """The weather at the ballpark: now, or the hours around first pitch."""
    names, f = both_teams(), weather.fields(setup_state()['first_pitch'])
    out = {'colour': on_air_colour(names['home']), 'tab': 'Environment Canada', 'key': [slab['source']]}
    if slab['source'] == 'hours':
        hours = [{k: f[f'hour{i}_{k}'] for k in ('time', 'temp', 'condition', 'icon', 'rain_chance')} for i in range(1, weather.HOURS + 1)]
        hours = [h for h in hours if h['time'] and h['temp']]
        if not hours:
            raise NothingToShow('The forecast has not come in yet')
        rows = [{'label': h['time'], 'value': h['temp'], 'icon': web_picture(h['icon']),
                 'extra': '' if h['rain_chance'] in ('', '0%') else f"{h['rain_chance']} rain"} for h in hours]
        top, heading = hours[0], f"{f['location']} forecast"
    else:
        top, heading = {k: f[f'now_{k}'] for k in ('temp', 'condition', 'icon')}, f"{f['location']} right now"
        if not top['temp']:
            raise NothingToShow('There is no weather reading from the last two hours')
        rows = [{'label': label, 'value': value} for label, value in (
            ('Feels like', f['now_feels_like']), ('Wind', f['now_wind'].split(',')[0]), ('Humidity', f['now_humidity'])) if value]
    return {**out, 'temp': top['temp'], 'condition': top['condition'], 'icon': web_picture(top['icon']), 'heading': heading, 'rows': rows}

def umpires_graphic(slab):
    """Tonight's umpires from Game setup. A base nobody is listed at is left out, so three or four both work."""
    names, umps, start = both_teams(), setup_state()['umpires'], weather.first_pitch_time(setup_state()['first_pitch'])
    rows = [{'pill': label, 'name': umps[spot].strip()} for spot, label in zip(UMPIRE_SPOTS, ('Home Plate', 'First Base', 'Second Base', 'Third Base')) if umps[spot].strip()]
    if not rows:
        raise NothingToShow('Add the umpires in Game setup')
    return {'colour': on_air_colour(names['home']), 'head1': "Today's" if start and start.hour < 17 else "Tonight's", 'head2': 'Umpires', 'league': True,
            'heading': slab['text']['heading'] or f"{split_team(names['away'])[1]} at {split_team(names['home'])[1]}", 'rows': rows, 'key': [r['name'] for r in rows]}

def season_rows(role, source):
    """Every batter's or pitcher's season line. None while it is still being fetched."""
    if source == 'last_season':
        last_season_stats('') if role == 'bat' else last_season_pitching('')         # starts the load the first time
        found = (_last_season_cache if role == 'bat' else _last_season_arms).get(LAST_SEASON)
    elif role == 'bat':
        found = season_table('batting') if season_stats('batting') else None
    else:
        found = season_table('pitching') if season_stats('pitching') else None
    return None if found is None else list(found.values())

def leaders(pick, source, team_name=''):
    """[(number, wording, name, team)] from first to last. Rate stats need enough plate appearances or innings to count.
    For this season, batters in tonight's game have tonight added, the same as on their own graphics."""
    role = graphics.LEADERS[pick][1]
    rows = season_rows(role, source)
    if rows is None:
        raise NothingToShow('The season numbers have not come in yet')
    played = Counter()                                   # games by each team, for who has enough to count
    for p in rows:
        played[p['teamId']] = max(played[p['teamId']], p.get('season_gp') or 0)
    if role == 'pitch':
        for p in season_rows('bat', source) or []:
            played[p['teamId']] = max(played[p['teamId']], p.get('season_gp') or 0)
    found, wanted = [], _match_team(team_name, CBL_TEAM_NAMES) or _norm_team_id(team_name)
    for p in rows:
        if wanted and p['teamId'] != wanted:
            continue
        if role == 'pitch':
            outs = cbl_feed.outs_from_ip(p.get('season_ip') or 0)
            wording = str(p.get('season_w') or 0) if pick == 'W' else str(pitcher_stat_line({**p, 'name': p['fullName']}, 'season').get(pick, 0))
            number, enough = outs if pick == 'IP' else float(wording), outs and outs >= 3 * played[p['teamId']]
        else:
            now = player_in_game(p['teamName'], p['fullName'], 'bat')[1] if source == 'season' else None
            if now and 'season_ab' in now:
                line = batter_stat_line(now, 'season')
            else:
                line = {k: p[f] for k, f in (('AVG', 'season_avg'), ('OBP', 'season_obp'), ('SLG', 'season_slg'), ('OPS', 'season_ops'), ('HR', 'season_hr'), ('RBI', 'season_rbi'), (
                    'H', 'season_h'), ('2B', 'season_2b'), ('3B', 'season_3b'), ('R', 'season_runs'), ('SB', 'season_sb'), ('BB', 'season_bb'))}
            wording = str(line[pick])
            number = _num(wording, float)
            enough = p['season_ab'] and p['season_ab'] + p['season_bb'] + p['season_hbp'] >= 3.1 * played[p['teamId']]
        if (enough if pick in ('AVG', 'OBP', 'SLG', 'OPS', 'ERA', 'WHIP') else number > 0):
            found.append((number, wording, p['fullName'], p['teamName']))
    return sorted(found, key=lambda f: (f[0] if pick in ('ERA', 'WHIP') else -f[0], plain(f[2])))

def no_numbers(slab):
    this_season = slab['source'] == 'season'
    loading = this_season and (season_rows('bat', 'last_season') is None or not league.table(LAST_SEASON, finished=True))            # they would be up in its place
    return f"There are no {season_year(SUPABASE_SEASON if this_season else LAST_SEASON)} numbers yet" + (". Last season's are still loading, so try again in a moment" if loading else '')

def leaders_graphic(slab):
    """The top five in the CBL, or on one of tonight's teams, with a line for anyone tied with fifth."""
    names, pick = both_teams(), slab['stat']
    team = names.get(slab['of'], '')
    found = leaders(pick, slab['source'], team)
    if not found:
        raise NothingToShow(no_numbers(slab))
    top = found[:5]
    tied = sum(1 for f in found[5:] if f[1] == top[-1][1])
    return {'colour': on_air_colour(team or names['home']), 'head1': graphics.LEADERS[pick][0], 'head2': 'Leaders', 'league': not team, 'logo': circle_logo(team) if team else '',
            'heading': f"{split_team(team)[1] or 'CBL'}, {source_titles()[slab['source']]}", 'tab': f'{tied} more tied with {top[-1][1]}' if tied else '',
            'rows': [{'icon': web_picture(vmix_logo(team_name)), 'name': name, 'value': wording} for _, wording, name, team_name in top],
            'key': [pick, slab['source'], team]}

def team_now(name):
    """The id of the team someone is on this season, '' if they have left the one they were with, or None if nobody has said. Never waits."""
    for side in ('away', 'home'):
        if any(player_in_game(game_state[side]['name'], name, role)[1] for role in ('bat', 'pitch')):
            return _match_team(game_state[side]['name'], CBL_TEAM_NAMES)
    gone = None
    for team_id, (team_name, _) in CBL_TEAM_NAMES.items():
        mine = typed_about(team_name)
        typed = (mine.get(cbl_feed.match_name(name, mine)) or {}).get('status')
        listed = rosters.status(team_standing(team_name), name)
        if typed == roster_edits.OFF or not typed and listed == rosters.GONE:
            gone = ''
        elif typed or listed:
            return team_id
    return gone

def topfive_graphic(slab):
    """The same five across the whole screen with their photos. Anyone on either of tonight's teams has their number lit up. T2 is a tie for second."""
    names, pick = both_teams(), slab['stat']
    team = names.get(slab['of'], '')
    found = leaders(pick, slab['source'], team)
    if not found:
        raise NothingToShow(no_numbers(slab))
    numbers, rows = [f[1] for f in found], []
    tonight = {_match_team(n, CBL_TEAM_NAMES) or _norm_team_id(n) for n in names.values()}
    for _, wording, name, team_name in found[:5]:
        first, last = split_name(name)
        then, now = _match_team(team_name, CBL_TEAM_NAMES) or _norm_team_id(team_name), team_now(name)
        nick = lambda n: split_team(n)[1] or n
        rows.append({'rank': ('T' if numbers.count(wording) > 1 else '') + str(numbers.index(wording) + 1), 'first': first, 'last': last, 'value': wording, 'team': f'Now with {nick(CBL_TEAM_NAMES[now][0])}' if now and now != then else nick(team_name),
                     'icon': bug_logo(team_name), 'colour': on_air_colour(team_name), 'shot': player_photo(team_name, name),
                     'playing': (then if now is None else now) in tonight})
    tied = numbers[5:].count(numbers[len(rows) - 1])
    return {'colour': on_air_colour(team or names['home']), 'league': not team, 'logo': circle_logo(team) if team else '', 'title': slab['text']['title'] or f'{graphics.LEADERS[pick][0]} Leaders', 'heading': f"{split_team(team)[1] or 'CBL'}, {source_titles()[slab['source']]}",
            'note': f'{tied} more tied with {rows[-1]["value"]}' if tied else '', 'rows': rows, 'key': [pick, slab['source'], team]}

_leaders_next = 0               # when to look again

def prepare_leaders():
    """Cut out the photos of everyone on the saved leaders full screens, who can be on any team, before one goes up."""
    global _leaders_next
    if time.time() < _leaders_next:
        return
    _leaders_next = time.time() + 30
    for p in slabs.all()['presets']:
        if p['slab']['design'] == 'topfive' and not p['slab'].get('manual'):
            try:
                topfive_graphic(right_season(p['slab']))
                _leaders_next = time.time() + 600
            except NothingToShow:
                pass

def coming_up():
    """The side coming to bat and its next three batters."""
    both_teams()
    if game_state.get('game_final'):
        raise NothingToShow('The game is over')
    side = side_up()
    team = game_state[side]
    order = team['lineup']
    first = team['current_batter_index'] + bool(game_state.get('batter_done') and game_state['outs'] < 3)
    coming = [order[(first + i) % len(order)] for i in range(min(3, len(order)))]
    coming = [p for p in coming if p.get('name')]
    if not coming:
        raise NothingToShow(f"{team['name']} has no lineup yet")
    return side, coming

def batter_note(p):
    """What a batter has done today, such as '1-3, 2B', or their season if they haven't been up."""
    if p.get('plate_appearances'):
        did = batter_stat_line(p, 'today')
        extra = [(k, did[k]) for k in ('HR', 'RBI', '3B', '2B', 'R', 'BB', 'SB') if did[k]][:2]
        return ', '.join([f"{did['H']}-{did['AB']}", *(k if v == 1 else f'{v} {k}' for k, v in extra)])
    season = batter_stat_line(p, 'season') if 'season_ab' in p else {}
    if season.get('AB') in (None, 0, NO_STAT):
        return ''
    return ', '.join([season['AVG'], *(f'{season[k]} {k}' for k in ('HR', 'RBI') if season[k] not in (0, NO_STAT))])

def due_graphic(slab):
    """The next three batters, with what they have done today, or their season if they haven't been up."""
    side, coming = coming_up()
    team, inning = game_state[side], game_state['inning'] + (game_state['outs'] > 2 and not game_state['top_inning'])
    out = {'colour': on_air_colour(team['name']), 'logo': web_picture(vmix_logo(team['name'])), 'title': 'Due Up',
           'tab': f"{'Top' if side == 'away' else 'Bottom'} of the {ordinal(inning)}", 'key': [team['name'], *(p['name'] for p in coming)]}
    line = break_line()
    if line:                                     # going to break: the line comes first, then it rolls out
        out.update(line)
        out['key'].append('break')
    for i, p in enumerate(coming, 1):
        first_name, last = split_name(p['name'])
        line = ('Today: ' if p.get('plate_appearances') else '') + batter_note(p) or 'First time up'
        out.update({f'p{i}_first': first_name, f'p{i}_last': last, f'p{i}_number': str(p.get('number') or ''), f'p{i}_line': line,
                    f'p{i}_position': str(p.get('position') or '').upper(),
                    f'p{i}_shot': player_photo(team['name'], p['name'])})
    return out

def how_it_stands(side):
    """'Leading 5-4, runners on 1st & 3rd, 1 out', from one team's side."""
    us, them = game_state[side]['score']['R'], game_state['home' if side == 'away' else 'away']['score']['R']
    score = f'Tied {us}-{them}' if us == them else f"{'Leading' if us > them else 'Trailing'} {us}-{them}"
    outs, on = game_state['outs'], [label for base, label in (('first', '1st'), ('second', '2nd'), ('third', '3rd')) if game_state['bases'][base]]
    if outs > 2 or not outs and not on:
        return score
    runners = 'bases empty' if not on else 'bases loaded' if len(on) == 3 else f"runner{'s' if len(on) > 1 else ''} on {' & '.join(on)}"
    return f"{score}, {runners}, {('nobody out', '1 out', '2 outs')[outs]}"

def today_line(p, role, most=4):
    """(rows of label and value, the same as one line of words) for what someone did today."""
    if role == 'pitch':
        values = pitcher_stat_line(p, 'today')
        rows = [(k, values[k]) for k in ('IP', 'K', 'H', 'R', 'BB')]
        return rows, ', '.join(f'{values[k]} {k}' for k in ('IP', 'H', 'R', 'BB', 'K'))
    values = batter_stat_line(p, 'today')
    did = [(k, values[k]) for k in ('HR', '3B', '2B', 'RBI', 'R', 'BB', 'SB') if values[k]][:most]
    at_bats = f"{values['H']}-{values['AB']}"
    return [('H-AB', at_bats), *did], ', '.join([at_bats, *(k if v == 1 else f'{v} {k}' for k, v in did)])

def pitcher_card(team, p):
    """Whoever is coming in, or getting ready to: photo, name and four season numbers."""
    line = elsewhere.line(p['name'], 'pitch')
    year, last = (0, None) if played(p, 'pitch') else last_in_cbl(p['name'], 'pitch')
    source = 'season' if played(p, 'pitch') else 'other' if line and line['year'] > year else 'last_season' if last else 'season'
    values = dict(line['stats']) if source == 'other' else pitcher_stat_line(p, source, last)
    picks = list(values) if source == 'other' else ('ERA', 'IP', 'K', 'SV' if values.get('SV') else 'WHIP')
    first, last = split_name(p['name'])
    games = values.get('G') if source != 'other' else 0
    return {'team': team['name'], 'colour': on_air_colour(team['name']), 'logo': web_picture(vmix_logo(team['name'])),
            'headshot': player_photo(team['name'], p['name']), 'first_name': first, 'last_name': last,
            'position': 'P', 'number': str(p.get('number') or ''), 'rows': [{'label': k, 'value': str(values.get(k, NO_STAT))} for k in picks],
            'tab': titles_for(p['name'], team['name'], [source], 'pitch')[source] + (f" ({games} Game{'' if games == 1 else 's'})" if games else '')}

def change_graphic(slab):
    """Whoever just came in to pitch, who they replaced, and what they are walking into."""
    side = 'home' if side_up() == 'away' else 'away'
    team = game_state[side]
    at = team['current_pitcher_index']
    p = team['pitchers'][at] if team['pitchers'] else {}
    if not at or not p.get('name'):
        raise NothingToShow(f"No pitching change yet for {team['name']}")
    before = team['pitchers'][at - 1]
    return {**pitcher_card(team, p), 'title': 'Pitching Change', 'stands': how_it_stands(side), 'key': [team['name'], p['name'], at],
            'replaces': f"Replaces {split_name(before['name'])[1]}: {today_line(before, 'pitch')[1]}" if before.get('name') else ''}

def warming_graphic(slab):
    """Whoever was chosen as warming up. Goes off by itself once they come in."""
    both_teams()
    chosen = slabs.warming()
    side = next((s for s in ('away', 'home') if _norm_team_id(game_state[s]['name']) == _norm_team_id(chosen['team'])), '')
    if not chosen['name'] or not side:
        raise NothingToShow('Choose who is warming up')
    team = game_state[side]
    now = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
    if plain(now.get('name')) == plain(chosen['name']):
        raise NothingToShow(f"{chosen['name']} is in the game now. Choose who is warming up")
    p = player_in_game(team['name'], chosen['name'], 'pitch')[1] or {**player_from_season(chosen['name'], 'pitch'), 'number': chosen['number']}
    return {**pitcher_card(team, p), 'title': 'Now Warming Up', 'key': [team['name'], p['name']]}

def home_players():
    """{plain name: (their record, 'bat' or 'pitch')} for everyone who has played for the home team today."""
    team, found = game_state['home'], {}
    for p in team['lineup'] + (team.get('substituted_players') or []):
        if p.get('name'):
            found.setdefault(plain(p['name']), (p, 'bat'))
    for p in team['pitchers']:
        batted = found.get(plain(p.get('name')))
        # Someone who did both is there for pitching, unless it was only an inning or two
        if p.get('name') and not (batted and batted[0].get('plate_appearances') and (p.get('outs_recorded') or 0) < 9):
            found[plain(p['name'])] = (p, 'pitch')
    return found

@app.after_request
def follow_decisions(reply):
    """Remember who was pitching for each side when the lead last changed hands, and what each reliever came into."""
    if request.method == 'POST' and reply.is_json and setup_state()['complete']:
        note_lead()
    return reply

def note_lead():
    now = {}
    for side in ('away', 'home'):
        team = game_state[side]
        now[side] = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
    lead = {'away': game_state['away']['score']['R'] - game_state['home']['score']['R']}
    lead['home'] = -lead['away']
    for side, p in now.items():
        if p.get('name') and 'came_in' not in p:
            p['came_in'] = {'lead': lead[side], 'on': sum(1 for r in game_state['bases'].values() if r)}
    ahead = '' if not lead['away'] else 'away' if lead['away'] > 0 else 'home'
    if ahead != (game_state.get('record') or {}).get('ahead', ''):
        behind = 'home' if ahead == 'away' else 'away'
        # The loss goes with the go-ahead run, which can be a runner an earlier pitcher left on
        charged, by = this_request.get('charged', []), abs(lead['away'])
        loss = charged[-by] if by and by <= len(charged) else now[behind].get('name', '')
        game_state['record'] = {'ahead': ahead, 'win': now[ahead].get('name', ''), 'loss': loss} if ahead else {}

def pitchers_of_record(game=None):
    """{'win', 'loss', 'save': name} by the usual rules. A starter needs five innings, or the win goes to the reliever who got the most outs.
    Scorers can see it differently, so any of them can be picked by hand on the Graphics page."""
    game = game or game_state
    record = game.get('record') or {}
    ahead = record.get('ahead')
    if not ahead:
        return {'win': '', 'loss': '', 'save': ''}
    arms = [p for p in game[ahead]['pitchers'] if p.get('name')]
    win = record['win']
    if len(arms) > 1 and plain(win) == plain(arms[0]['name']) and (arms[0].get('outs_recorded') or 0) < 15:
        win = max(arms[1:], key=lambda p: (p.get('outs_recorded') or 0, -(p.get('runs_allowed') or 0)))['name']
    save, last = '', active_or_last(ahead, game)
    outs, came_in = last.get('outs_recorded') or 0, last.get('came_in') or {}
    if len(arms) > 1 and plain(last.get('name')) != plain(win) and came_in.get('lead', 0) > 0:
        if outs >= 9 or outs >= 3 and came_in['lead'] <= 3 or outs and came_in['lead'] <= came_in['on'] + 2:
            save = last['name']
    return {'win': win, 'loss': record['loss'], 'save': save}

def active_or_last(side, game=None):
    team = (game or game_state)[side]
    return team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}

def decisions(game=None):
    """Who gets the win, loss and save, with anything picked by hand in place of what was worked out."""
    found, picked = pitchers_of_record(game), slabs.decisions()
    return {k: '' if picked[k] == '-' else picked[k] or found[k] for k in found}

def worth(p, role='bat'):
    """How good a day it was, so the best ones can go first. Seven strong innings are worth about the same as a home run and three driven in."""
    if role == 'pitch':
        did = pitcher_stat_line(p, 'today')
        return .45 * (p.get('outs_recorded') or 0) + .5 * did['K'] - 2 * did['R'] - .5 * did['H'] - .5 * did['BB']
    did = batter_stat_line(p, 'today')
    return did['H'] + did['2B'] + 2 * did['3B'] + 3 * did['HR'] + did['RBI'] + did['R'] + .5 * did['BB'] + .5 * did['SB']

def top_hitters(side, most=4):
    """The best days at the plate, best first: (last name, what they did)."""
    team = game_state[side]
    batters = [p for p in team['lineup'] + (team.get('substituted_players') or []) if p.get('name') and p.get('plate_appearances') and worth(p) > 0]
    best = sorted(batters, key=lambda p: -worth(p))[:most]
    return [(split_name(p['name'])[1], today_line(p, 'bat', 3)[1]) for p in best]

def summary_graphic(slab):
    """The final score, the pitchers of record and the best bats. Works before the end too, with how it stands."""
    names, text, score = both_teams(), slab['text'], {s: game_state[s]['score']['R'] for s in ('away', 'home')}
    if not _game_started():
        raise NothingToShow('The game has not started yet')
    final, record = game_state.get('game_final'), decisions()
    tied = score['away'] == score['home']
    left = 'away' if score['away'] >= score['home'] else 'home'
    right = 'home' if left == 'away' else 'away'
    half = half_over()
    stadium = ballpark(names['home'])[0]
    out = {**both_lines(), 'title': 'Game Summary', 'heading': text['heading'] or ', '.join(x for x in (stadium, nice_date(game_state['game_date'])) if x),
           'tag': final_words() if final else f"{('Mid' if half[1] else 'End') if half else 'Top' if game_state['top_inning'] else 'Bot'} {ordinal(half[0] if half else game_state['inning'])}",
           'away_name': names['away'], 'home_name': names['home'], 'left_colour': on_air_colour(names[left]), 'right_colour': on_air_colour(names[right]),
           'left_logo': web_picture(vmix_logo(names[left])), 'right_logo': web_picture(vmix_logo(names[right])), 'key': [*names.values(), bool(final)]}
    stars = slabs.stars()['names']
    out['note'] = text['note'] or (f"Player{'s' if len(stars) > 1 else ''} of the Game: {' & '.join(stars)}" if stars else '')
    if final and not tied:
        out[f'{left}_won'] = True
    captions = ('Starter', 'Starter') if tied else ('Winning Pitcher', 'Losing Pitcher') if final else ('In Line to Win', 'In Line to Lose')
    for spot, side, name, caption in (('left', left, record['win'], captions[0]), ('right', right, record['loss'], captions[1])):
        arms = [p for p in game_state[side]['pitchers'] if p.get('name')]
        p = next((p for p in arms if plain(p['name']) == plain(name)), None) if name else (arms or [None])[0] if tied else None
        for i, (last, did) in enumerate(top_hitters(side)):
            out.update({f'{spot}_bat{i}': last, f'{spot}_did{i}': did})
        if p:
            did = pitcher_stat_line(p, 'today')
            first, last = split_name(p['name'])
            out.update({f'{spot}_first': first, f'{spot}_last': last, f'{spot}_number': str(p.get('number') or ''), f'{spot}_caption': caption,
                        f'{spot}_shot': player_photo(names[side], p['name']),
                        f'{spot}_line0': f"{did['IP']} IP, {did['K']} K", f'{spot}_line1': f"{did['H']} H, {did['R']} R, {did['BB']} BB"})
    saver = next((p for p in game_state[left]['pitchers'] if record['save'] and plain(p.get('name')) == plain(record['save'])), None)
    if saver and final and not tied:
        out['save'] = f"Save: {split_name(saver['name'])[1]}, {format_ip(saver.get('outs_recorded') or 0)} IP"
    return out

def scoring_play(e):
    """(who, what they did) for one entry of the scoring log, going by the CBL once it has posted an In play."""
    if e['batter']:
        team, result = game_state[e['side']], e['result']
        if result == 'IN_PLAY':
            p = next((p for p in team['lineup'] + team.get('substituted_players', []) if p.get('name') == e['batter']), {})
            trips = (p.get('trips') or {}).get('log') or []
            result = trips[e['turn']] if 0 <= e['turn'] < len(trips) else ''
        return e['batter'], scoring.words(result, e['runs'])
    name = e['runner'] or split_team(game_state[e['side']]['name'])[1] or game_state[e['side']]['name']
    return name, 'Steals home' if e['how'] == 'steal' else 'Scores' if e['how'] == 'scores' else 'Run scores' if e['runs'] == 1 else f"{e['runs']} runs score"

def scoring_graphic(slab):
    """Every play that brought in a run, in order, with the score after it."""
    names, score = both_teams(), {s: game_state[s]['score']['R'] for s in ('away', 'home')}
    log = game_state.get('scoring') or []
    if not log:
        raise NothingToShow('How these runs scored was not kept. Tick Type it in to enter them' if any(score.values()) else 'Nobody has scored yet')
    short, rows = {s: team_abbr(names[s]) for s in names}, []
    for group in scoring.fit(log):
        e, after = group[0], group[-1]['score']
        ahead = 'away' if after['away'] > after['home'] else 'home'
        who, how = scoring_play(e)
        if len(group) > 1:
            who, how = f"{sum(p['runs'] for p in group)} runs", ', '.join(dict.fromkeys(split_name(scoring_play(p)[0])[1] for p in group))
        rows.append({'half': f"{'Top' if e['top'] else 'Bot'} {e['inning']}", 'name': who, 'how': how, 'colour': on_air_colour(names[e['side']]),
                     'score': f"{short[ahead]} {after[ahead]}-{after['home' if ahead == 'away' else 'away']}" if after['away'] != after['home'] else f"Tied {after['home']}-{after['home']}"})
    half = half_over()
    stands = final_words() if game_state.get('game_final') else f"{('Mid' if half[1] else 'End') if half else 'Top' if game_state['top_inning'] else 'Bot'} {ordinal(half[0] if half else game_state['inning'])}"
    return {'title': slab['text']['title'] or 'Scoring Summary', 'heading': slab['text']['heading'] or f'{score_words()}  |  {stands}', 'colour': on_air_colour(names['home']),
            'rows': rows, 'key': list(names.values())}

def star_graphic(slab):
    """The home team's player of the game, or two of them."""
    team_name, chosen, played = both_teams()['home'], slabs.stars(), home_players()
    if not chosen['names']:
        raise NothingToShow('Choose the player of the game')
    missing = next((n for n in chosen['names'] if plain(n) not in played), '')
    if missing:
        raise NothingToShow(f"{missing} is not in this game. Choose the player of the game again")
    two = len(chosen['names']) == 2
    sides = [(split_team(game_state[s]['name'])[1], game_state[s]['score']['R']) for s in ('home', 'away')]
    score = ('Final: ' if game_state.get('game_final') else '') + ', '.join(f'{n} {r}' for n, r in sorted(sides, key=lambda t: -t[1]))
    out = {'colour': on_air_colour(team_name), 'logo': web_picture(vmix_logo(team_name)), 'one': not two, 'two': two,
           'title': f"Player{'s' if two else ''} of the Game", 'tab': '  |  '.join(x for x in (score, chosen['note']) if x), 'key': [team_name, *chosen['names']]}
    for spot, name in zip('ab', chosen['names']):
        p, role = played[plain(name)]
        rows, words = today_line(p, role)
        out[f'{spot}_first'], out[f'{spot}_last'] = split_name(p['name'])
        out[f'{spot}_name'], out[f'{spot}_line'] = p['name'], words
        out[f'{spot}_shot'] = player_photo(team_name, p['name'])
        if not two:
            out['rows'] = [{'label': k, 'value': str(v)} for k, v in rows]
            out.update(number=str(p.get('number') or ''), position='P' if role == 'pitch' else str(p.get('position') or '').upper())
    return out

_star_later = ['']              # the game whose pop-up was closed with nobody chosen

def star_wanted():
    """Whether the scoring page should ask for the player of the game: it is over and nobody has been chosen."""
    if not game_state.get('game_final'):
        _star_later[0] = ''                 # it was undone, so ask again at the real end
        return False
    return setup_state()['complete'] and not slabs.stars()['names'] and _star_later[0] != str(game_state['game_id'])

@app.route('/api/star')
def star_choices():
    """The home team's players for the pop-up at the end of the game, best day first."""
    best = sorted(home_players().values(), key=lambda t: -worth(*t))
    return jsonify({'team': both_teams()['home'], 'score': f'{final_words()}: {score_words()}', 'chosen': slabs.stars(),
                    'players': [{'name': p['name'], 'number': str(p.get('number') or ''), 'line': today_line(p, role)[1], 'good': worth(p, role) > 0} for p, role in best]})

@app.route('/api/star/later', methods=['POST'])
def star_later():
    _star_later[0] = str(game_state['game_id'])
    return jsonify({'success': True})

@app.route('/api/graphics/stars', methods=['POST'])
def graphics_stars():
    return jsonify({'success': True, 'stars': slabs.stars(request.json or {})})

@app.route('/api/graphics/decisions', methods=['POST'])
def graphics_decisions():
    return jsonify({'success': True, 'decisions': slabs.decisions(request.json or {})})

@app.route('/api/graphics/warming', methods=['POST'])
def graphics_warming():
    return jsonify({'success': True, 'warming': slabs.warming(request.json or {})})

DEFENSE_GROUPS = (('lf', 'cf', 'rf'), ('3b', 'ss', '2b', '1b'), ('c', 'p', 'dh'))
DEFENSE_SECONDS = 8                     # for each group; the same as EACH_GROUP in onair.html
_defense_up = {}                        # screen -> (which lineup, when it went up)

GOES_OFF = {'opener': 12, 'sting': 6}   # seconds, with the background video coming on. The parts are timed in opener.js
_moving_up = {}                         # screen -> (what is up, when it went up)

def moving_done(screen, graphic, slab):
    """Whether the show open, or the bumper back from a break, has played through and should go off by itself."""
    if screen not in slabs.on_air or not graphic or graphic['design'] not in GOES_OFF or slab.get('source') == 'out':
        _moving_up.pop(screen, None)
        return False
    now = time.monotonic()
    if _moving_up.get(screen, (None,))[0] != graphic['key']:
        _moving_up[screen] = (graphic['key'], now)
    return now - _moving_up[screen][1] > GOES_OFF[graphic['design']]

def defense_done(screen, graphic):
    """Whether the defensive lineup has shown every group and should go off by itself."""
    if screen not in slabs.on_air or not graphic or graphic['design'] != 'defense':
        _defense_up.pop(screen, None)
        return False
    now = time.monotonic()
    if _defense_up.get(screen, (None,))[0] != graphic['key']:
        _defense_up[screen] = (graphic['key'], now)
    groups = sum(any(graphic.get(f'f{s}_last') for s in spots) for spots in DEFENSE_GROUPS)
    return now - _defense_up[screen][1] > groups * DEFENSE_SECONDS + .5       # and a moment for the graphic to open

def get_ready():
    """Start loading what the graphics are going to want."""
    prepare_bullpens()
    prepare_leaders()
    people.details(''), people.stadium('')
    league.refresh(SUPABASE_SEASON), league.team(LAST_SEASON, '', finished=True), last_season_stats(''), last_season_pitching('')
    if setup_state()['complete']:
        for season in (SUPABASE_SEASON, LAST_SEASON):
            people.meetings(int(season_year(season)), game_state['away']['name'], game_state['home']['name'])
        for side in ('away', 'home'):
            circle_logo(game_state[side]['name'])
        people.warm([(p['name'], game_state[s]['name']) for s in ('away', 'home') for p in [*game_state[s]['lineup'], *game_state[s]['pitchers'][-1:]] if p.get('name')])
        for side in ('away', 'home'):
            for season in (SUPABASE_SEASON, LAST_SEASON):
                on_base.line('', game_state[side]['name'], 'full', season_year(season))

_last_drawn = {}               # screen -> (what was loaded, the graphic) the last time it could be drawn

def on_air(screen=1):
    """What the on-air page should be showing. Goes off by itself once there is nobody to show, so it can't pop back up later."""
    safely('Getting graphics ready', get_ready)
    live = slabs.live(screen)
    if screen not in slabs.on_air:
        _auto_up.pop(screen, None)
    graphic, why = None, ''
    try:
        graphic = build_graphic(live['slab']) if live else None
        _last_drawn[screen] = (live, graphic and {**graphic})
    except CouldNotDraw as e:
        why, (was, kept) = str(e), _last_drawn.get(screen, (None, None))
        graphic = {**kept} if kept and was == live and screen in slabs.on_air else None
    except NothingToShow as e:
        why = str(e)
    if not graphic or defense_done(screen, graphic) or moving_done(screen, graphic, live['slab']):
        slabs.on_air.discard(screen)
        _moving_up.pop(screen, None)
        _defense_up.pop(screen, None)
    choice = graphic.pop('choice', None) if graphic else None
    if choice and screen in slabs.on_air:
        _auto_up[screen] = choice
        if choice['kind']:
            _auto_used.setdefault((choice['who'][0], choice['who'][2], choice['kind']), choice['who'][3])
    safely('The inning sponsor', inning_sponsor_due)     # notices a bumper that is up, even with no scoring page open
    return {'on': screen in slabs.on_air, 'cut': cut_at, 'now': time.time(), 'preset': live['preset'] if live else '', 'graphic': graphic, 'why': why,
            'choice': auto_public(choice, screen)}

SPONSOR_SECONDS = 4            # how long an inning's bumper has to be up to count, so a slip or the end of the inning before doesn't
_sponsor_up = {'inning': None, 'since': 0}

def is_inning_bumper(slab):
    return slab['design'] == 'bumper' and slab['sponsor'] == 'inning'

def inning_sponsor_due():
    """The inning whose sponsor still needs its bumper, for the reminder on the Game tab. From the third out in the top half until it has run."""
    inning = game_state['inning']
    if not sponsor_picture({'sponsor': 'inning'}):
        return None
    if any(live and is_inning_bumper(live['slab']) for live in map(slabs.live, tuple(slabs.on_air))):
        if _sponsor_up['inning'] != inning:
            _sponsor_up.update(inning=inning, since=time.time())
        elif time.time() - _sponsor_up['since'] >= SPONSOR_SECONDS:
            slabs.innings_done(inning)
        return None
    _sponsor_up['inning'] = None
    if game_state['top_inning'] and game_state['outs'] < 3 or inning in slabs.innings_done():
        return None
    return {'inning': inning, 'name': ordinal(inning)}

SPONSOR_NOTICE = 10             # seconds before the last ad ends that the pop-up comes up
_sponsor_later = {'at': None}   # the break whose pop-up was put off

def inning_sponsor_now():
    """{'inning', 'name', 'wait': seconds until the ads are over} as the break before an inning ends, for the pop-up on the scoring page.
    vMix says when the ads are done. Without that, it goes by how long a break is."""
    half, last = half_over(), game_state.get('last_half') or {}
    inning, at = game_state['inning'], last.get('at')
    if not half or half[1] or game_state['outs'] > 2 or not at or _sponsor_later['at'] == at or inning in slabs.innings_done() or not sponsor_picture({'sponsor': 'inning'}):
        return None
    if any(live and is_inning_bumper(live['slab']) for live in map(slabs.live, tuple(slabs.on_air))):
        return None
    airing, wait = break_left(), 0
    if airing:
        if airing['seconds'] is None or airing['seconds'] > SPONSOR_NOTICE:
            return None
        wait = airing['seconds']
    elif not any(p['break'] == ads.number(*half) for p in ad_breaks.plays(ad_game()['id'])):
        began = at - INNING_DELAY                                   # the third out
        began = cut_at if cut_at > began else began                 # or when the break was rolled
        if time.time() - began < ad_breaks.data['longest'] - ad_breaks.data['read']:
            return None
    words = (ad_breaks.data['words'].get(str(inning) if inning < 10 else 'extra') or {}).get('name', '')
    return {'inning': inning, 'name': words, 'label': ordinal(inning), 'wait': round(wait)}

@app.route('/api/inning-sponsor/answer', methods=['POST'])
def inning_sponsor_answer():
    """Show the bumper the reminder is about, or skip it for this inning."""
    data = request.json or {}
    def answer():
        due = inning_sponsor_now() or inning_sponsor_due()
        if data.get('later'):
            _sponsor_later['at'] = (game_state.get('last_half') or {}).get('at')
            return {}
        if not due or due['inning'] != data.get('inning'):
            raise ValueError('That inning sponsor is no longer waiting')
        if not data.get('show'):
            slabs.innings_done(due['inning'])
            return {}
        preset = next((p['id'] for p in slabs.all()['presets'] if is_inning_bumper(p['slab'])), '')
        put_up(slabs.show(preset, None if preset else {'design': 'bumper', 'sponsor': 'inning'}))
        return {}
    return _slab_reply(answer)

def put_up(screen):
    """Put what is loaded on that screen on air, or say why it can't go."""
    now = on_air(screen)
    if not now['graphic']:
        raise ValueError(now['why'])
    slabs.on_air.add(screen)

@app.route('/onair')
@app.route('/onair1')
@app.route('/onair2')
def on_air_page():
    """The see-through pages vMix shows as Web Browser inputs, one for each screen. /onair is screen 1."""
    return look_page('onair.html')

@app.route('/api/onair')
def on_air_state():
    safely('The weather', weather.refresh)     # only asks now and then, so a forecast is never hours old when it is wanted
    screen = asked_screen()
    state, live = on_air(screen), slabs.live(screen)
    if any(on_air(n)['on'] and (slabs.live(n) or {}).get('slab', {}).get('design') in ('ticker', 'count_bar') for n in graphics.SCREENS if n != screen):
        state['strip'] = True              # along the bottom on the other screen, so lower thirds step over it
    if 'mirror' in request.args:                # the rundown's small screens, which nobody at home sees
        return jsonify({**state, 'brand': broadcast_stamp(), **({'roll': roll_state()} if screen == 1 else {})})
    _page_seen[f'screen {screen}'] = time.time()
    up = state['on'] and live
    safely('Sponsor time', lambda: sponsor_time.seen(f'screen {screen}', sponsor_file(live['slab']) if up else '', graphics.DESIGNS[live['slab']['design']][0] if up else '', report_game()))
    return jsonify({**state, 'brand': broadcast_stamp(), **({'roll': roll_state()} if screen == 1 else {})})

def add_wipes(slab, graphic):
    """What a full screen comes on and goes off with: its own choice, or what is set for all of them. None is its look's own animation."""
    cfg, design = load_config(), slab['design']
    graphic['wipes'] = {}
    for way in ('in', 'out'):
        usual, pick = setting(cfg, f'wipe_{way}'), slab.get(f'wipe_{way}')
        if pick == 'player' or (not pick and way == 'in' and design == 'player' and setting(cfg, 'wipe_player') == 'on'):
            graphic['wipe'] = player_wipe(wipe_team(slab, graphic), graphic)
            pick = ''                                   # with no photo of them it comes on like the others
        pick = pick or usual
        wipe = matching_wipe(wipe_team(slab, graphic)) if pick == 'match' else wipes.get(pick)
        graphic['wipes'][way] = wipe and {k: wipe[k] for k in ('id', 'cut', 'length')}

def wipe_team(slab, graphic):
    """The team a full screen is about, or '' when it is about both or the whole league."""
    design = slab['design']
    if design == 'schedule':
        return slab.get('club') or club_name()
    if design == 'lineup':
        return game_state[slab.get('side') or 'home']['name']
    if design in ('soon', 'signoff', 'tickets', 'photo', 'brb'):
        return club_name()
    team = graphic.get('team') or slab.get('team') or ''
    return '' if team.startswith('@') else team

def matching_wipe(team_name):
    """That team's wipe, or the league's."""
    team_id, every = team_name and _match_team(team_name, CBL_TEAM_NAMES), wipes.all()
    return next((w for w in every if team_id and w['team'] == team_id), None) or next((w for w in every if not w['team']), None)

def player_wipe(team_name, out):
    """A wipe made from a player: up to two photos, the one in front first, and what is written on it."""
    name = f"{out.get('first_name') or ''} {out.get('last_name') or ''}".strip()
    action, shot = [web_picture(path) for path in action_photos(team_name, name)[:2]], out.get('headshot')
    shot = '' if shot == NO_PHOTO else shot
    number, position = number_and_position(team_name, name)
    return {'photos': (action + [shot] * bool(shot))[:2], 'action': bool(action), 'number': out.get('number') or number,
            'position': out.get('position') or position, 'trim': wipe_trim(team_name, out.get('colour') or '#8a0f16')}

@app.route('/wipe.js')
def wipe_script():
    return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wipe.js'), mimetype='text/javascript', max_age=0)

@app.route('/opener.js')
def opener_script():
    return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'opener.js'), mimetype='text/javascript', max_age=0)

@app.route('/wipe-texture.webp')
def wipe_texture():
    return send_file(os.path.join(wipes.ROOT, 'texture.webp'), max_age=86400)

def asked_screen():
    return 2 if request.args.get('screen') == '2' else 1

@app.route('/api/slab/<action>', methods=['GET', 'POST'])
def slab_button(action):
    """Stream Deck buttons: show, hide or toggle. ?preset= loads that one first, on the screen it is set to.
    Without a preset, show and toggle are for ?screen= (1 if not given), and hide clears both screens.
    These are GET so a plain web address works."""
    def press():
        preset = slabs.find(request.args['preset']) if request.args.get('preset') else ''
        typed = {k: v for k, v in request.args.items() if k not in ('preset', 'screen', 'panel')}          # on the DashBoard panel
        screens = slabs.screens_with(preset) if preset else [asked_screen()]
        who = words(typed.pop('who', ''))
        another = bool(who) and warm_up(who, bool(slabs.on_air.intersection(screens)))
        now = [(slabs.live(n) or {}).get('slab', {}).get('text', {}) for n in slabs.on_air.intersection(screens)]
        retyped = another or any(graphics.same_words(text, typed) is False for text in now)          # so new words take the place of the old ones
        if action == 'hide' and not preset and not request.args.get('screen'):
            screens = graphics.SCREENS
        if action == 'hide' or action == 'toggle' and slabs.on_air.intersection(screens) and not retyped:
            slabs.on_air.difference_update(screens)
            if not preset and 1 in screens:
                _roll['id'] = 0                         # Clear takes the roll-out off too
            return {'on': False}
        if preset:
            slabs.say(preset, typed)
            screen = slabs.show(preset)
        else:
            screen = asked_screen()
            if not slabs.live(screen):
                raise ValueError('Choose a graphic first')
        put_up(screen)
        return {'on': True}
    if action not in ('show', 'hide', 'toggle'):
        return jsonify({'success': False, 'error': 'Use show, hide or toggle'}), 404
    return _slab_reply(press)

# ── Any player in the game ────────────────────────────────────────────────────
PLAYER_SHOWS = ('stats', 'today', 'full')

def player_spots():
    """{side: [(spot, role, player)]}: each batting order, then the pitcher as spot P. An empty place has no name."""
    out = {}
    for side in ('away', 'home'):
        team = game_state[side]
        order = (team['lineup'] + [{}] * 9)[:9]
        arm = team['pitchers'][team['current_pitcher_index']] if team['pitchers'] else {}
        out[side] = [*((str(n), 'bat', p) for n, p in enumerate(order, 1)), ('P', 'pitch', arm)]
    return out

def find_players(typed):
    """[(side, spot, player)] tonight who a name or a number could mean, best kind of match only."""
    plain = lambda text: ' '.join(unicodedata.normalize('NFKD', str(text or '')).encode('ascii', 'ignore').decode().casefold().split())
    wanted, found = plain(typed).lstrip('#'), {}
    everyone = {(side, plain(p['name'])): (side, spot, p) for side, spots in reversed(player_spots().items()) for spot, _, p in reversed(spots) if p.get('name')}
    for fits in (lambda name, p: name == wanted, lambda name, p: str(p.get('number') or '') == wanted, lambda name, p: name.split()[-1:] == [wanted], lambda name, p: wanted in name):
        found = {who: row for who, row in everyone.items() if wanted and fits(who[1], row[2])}
        if found:
            break
    return list(found.values())

def player_slab(side, spot, show, screen):
    """The graphic for one player, whoever is up. show is stats, today or full."""
    role, p = next(((role, p) for n, role, p in player_spots().get(side, ()) if n == spot), ('', {}))
    if not p.get('name'):
        raise ValueError('Nobody is in that spot yet')
    if show not in PLAYER_SHOWS:
        raise ValueError('Use stats, today or full')
    usual = next((q['slab'] for q in slabs.all()['presets'] if q['id'] == ('batter' if role == 'bat' else 'pitcher')), {})
    slab = {'design': 'player' if show == 'full' else 'stats' if role == 'bat' else 'slab', 'type': 'player', 'team': game_state[side]['name'], 'name': p['name'], 'role': role,
            'number': p.get('number'), 'position': p.get('position'), 'screen': screen, 'sponsor': usual.get('sponsor', 'player-lower-third')}
    if show == 'today' and role == 'bat':
        return graphics.clean({**slab, 'design': 'atbats'})
    source, stats = ('today', None) if show == 'today' else first_look(slab, lambda source, why, kind='', stats=None: (source, stats), '', '')
    source = 'season' if source == 'info' else source
    most = graphics.MOST_STATS.get(slab['design'], graphics.STATS_PER_LINE)
    return graphics.clean({**slab, 'lines': [{'kind': 'stats', 'source': source, 'stats': list(stats or USUAL[role][source])[:most]}]})

def player_shown(slab):
    """Which of the three a loaded graphic is, or '' when it isn't one player by name."""
    if not slab or slab.get('type') != 'player' or slab['name'].startswith('@'):
        return ''
    today = slab['design'] == 'atbats' or slab['design'] == 'slab' and slab['lines'][0].get('source') == 'today'
    return 'full' if slab['design'] == 'player' else 'today' if today else 'stats' if slab['design'] in ('stats', 'slab') else ''

def players_now():
    """Both teams for the player buttons, with what is loaded or on air for each player."""
    up = [(n, live['slab'], player_shown(live['slab'])) for n in graphics.SCREENS if (live := slabs.live(n)) and not live['preset']]
    batting, now = current_batter()
    out = {}
    for side, spots in player_spots().items():
        team, out[side] = game_state[side]['name'], {'team': game_state[side]['abbr'] or team_abbr(game_state[side]['name']), 'players': []}
        for spot, role, p in spots:
            mine = [(n, show) for n, slab, show in up if show and p.get('name') and (slab['team'], slab['name'], slab['role']) == (team, p['name'], role)]
            air = next((m for m in mine if m[0] in slabs.on_air), None)
            out[side]['players'].append({'spot': spot, 'name': p.get('name') or '', 'number': str(p.get('number') or ''), 'position': 'P' if role == 'pitch' else p.get('position') or '',
                                         'up': side == batting and p is now, 'on': 'air' if air else 'loaded' if mine else '', 'show': (air or (mine or [(0, '')])[0])[1]})
    return out

def quick_now():
    """For the graphics on the iPad's Game tab: what is up, whether the scorebug is, whose pitcher it is, and who was last warming up."""
    arm, warm, up = active_pitcher() or {}, slabs.warming()['name'], []
    for n in sorted(slabs.on_air):
        live = slabs.live(n) or {}
        if live.get('preset'):
            up.append(live['preset'])
        elif live and arm.get('name') and (live['slab'].get('name'), live['slab'].get('role')) == (arm['name'], 'pitch'):
            up.append('pitcher-' + player_shown(live['slab']))
    if time.time() < out_of_town['until']:
        up.append('bug-' + out_of_town['kind'])
    return {'up': up, 'bug': slabs.bug()['on'], 'side': side_pitching(), 'warming': '' if plain(warm) == plain(arm.get('name')) else warm}

@app.route('/api/player/<any(load, show, toggle):action>/<side>/<spot>', methods=['GET', 'POST'])
def player_button(action, side, spot):
    """Any player in the game, by their place in the order, or P for the pitcher. ?as= is stats, today or full, and ?screen= is 1 or 2.
    toggle takes them off when that same graphic is up. What is on air stays there if this one has nothing to show."""
    def press():
        where = (side, spot)
        if side == 'any':               # typed: a name or a number
            found = find_players(spot)
            if len(found) != 1:
                raise ValueError(f'More than one player fits {spot}. Type the full name' if found else f'Nobody in tonight\'s lineups fits {spot}')
            where = found[0][:2]
        slab = player_slab(*where, request.args.get('as') or 'stats', asked_screen())
        same = lambda live: live and not live['preset'] and {**live['slab'], 'screen': 0} == {**slab, 'screen': 0}
        up = [n for n in tuple(slabs.on_air) if same(slabs.live(n))]
        if action == 'toggle' and up:
            slabs.on_air.difference_update(up)
            return {'on': False}
        try:
            build_graphic(slab)
        except NothingToShow as e:
            raise ValueError(str(e)) from None
        screen = slabs.show(slab=slab)
        if action != 'load':
            put_up(screen)
        return {'on': screen in slabs.on_air}
    return _slab_reply(press)

# ── Scorebug ──────────────────────────────────────────────────────────────────
@app.route('/scorebug')
def scorebug_page():
    """The see-through scorebug, for its own vMix Web Browser input."""
    return look_page('scorebug.html')

LOGOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logos')

def dark_logo(team_id, cbl):
    """The CBL's logo for dark backgrounds, or the one that comes with the scoreboard when the CBL only has the usual one."""
    usual, dark, ours = cbl.get('logo', ''), cbl.get('logoDark', ''), os.path.join(LOGOS, f'{team_id}.png')
    return ours if dark in ('', usual) and team_id and os.path.isfile(ours) else dark

def bug_logo(team_name):
    """The logo for the team's own colour: the alternate from the Teams tab, or the CBL's version for dark backgrounds."""
    saved = first_asset(team_library.find(team_name), 'logo_alt')
    if not saved and first_asset(team_library.find(team_name), 'logo'):
        return circle_logo(team_name)
    return circle_logo(team_name, saved['path'] if saved else dark_logo(_match_team(team_name, CBL_TEAM_NAMES), get_team_assets(team_name)))

WORDMARKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wordmarks')

def special_logo(team_name):
    """Whether tonight's jersey brought its own logo, so the home run doesn't draw the regular one behind it."""
    team = team_library.find(team_name)
    return bool(team and team['wearing'] and (first_asset(team, 'logo') or {}).get('look'))

def wordmark(team_name):
    """The one from the Teams tab, or the one that comes with the scoreboard, named by team."""
    saved = first_asset(team_library.find(team_name), 'wordmark')
    if saved:
        return circle_logo(team_name, saved['path'])
    name = f'{_norm_team_id(team_name)}.png'
    return f'/wordmarks/{name}' if os.path.isfile(os.path.join(WORDMARKS, name)) else ''

@app.route('/fonts/<name>')
def font_file(name):
    """The pages' lettering, kept here so they open at once with no internet."""
    kind = {'.css': 'text/css', '.woff2': 'font/woff2'}.get(os.path.splitext(name)[1])       # Windows can have its own idea of these
    return send_from_directory(FONTS, name, mimetype=kind, max_age=86400)

@app.route('/jerseys/<name>')
def jersey_file(name):
    """A special jersey's logo or wordmark that comes with the scoreboard."""
    return send_from_directory(JERSEYS, name)

@app.route('/wordmarks/<name>')
def wordmark_file(name):
    return send_from_directory(WORDMARKS, name)

def scorebug_play(bug):
    """The latest home run or strikeout, whichever came last. Undo puts the one before it back."""
    hr, k = game_state.get('last_homerun') or {}, game_state.get('last_strikeout') or {}
    plays = []
    if hr.get('at') and bug['homeruns']:
        plays.append({'kind': 'hr', 'id': hr['at'], 'side': hr['team'], 'type': hr['type'], 'name': hr['batter_name'], 'label': hr['season_hr_label']})
    if k and bug['strikeouts']:
        plays.append({'kind': 'k', 'id': k['at'], 'side': k['side'], 'name': split_name(k['name'])[1], 'count': k['count']})
    if not plays:
        return None
    last = max(plays, key=lambda p: p['id'])
    return {**last, 'fresh': 0 <= time.time() - last['id'] < 5}      # so a page opened later doesn't play it

def scorebug_foul():
    """The latest foul ball that was given to its sponsor."""
    foul = game_state.get('last_foul') or {}
    return {'kind': 'f', 'id': foul['at'], 'side': foul['side'], 'fresh': 0 <= time.time() - foul['at'] < 5} if foul.get('at') else None

def scorebug_extra(bug):
    """The latest walk or double play, when the look has an animation for it."""
    play = game_state.get('last_extra') or {}
    if not play.get('at') or not bug['extras'] or play['kind'] not in look_has('plays', ()):
        return None
    return {'kind': play['kind'], 'id': play['at'], 'side': play['side'], 'fresh': 0 <= time.time() - play['at'] < 5}

def designs_up():
    """The kinds of graphic on air now, on either screen."""
    return {((slabs.live(screen) or {}).get('slab') or {}).get('design') for screen in list(slabs.on_air)}

def bug_makes_way():
    """Whether a graphic needs the scorebug's place. Only in a look where it sits among them, at the bottom."""
    clears = look_has('clears', ())
    return bool(clears) and bool(designs_up().intersection((*graphics.FULL_SCREEN, *(() if bug_place() == 'top' else clears))))

def bug_strip():
    """'away' or 'home', the team of a graphic that opens in the scorebug's own place, in a look that has them. '' when there is none."""
    kinds = look_has('strips', ())
    for screen in list(slabs.on_air) if kinds else ():
        slab = (slabs.live(screen) or {}).get('slab') or {}
        if slab.get('design') in kinds:
            return slab_side(slab)
    return ''

def slab_side(slab):
    """Which of tonight's teams a player or team graphic is about. Anyone else's goes with the home team."""
    return 'home' if slab.get('manual') or slab_subject(slab)[0] != game_state['away']['name'] else 'away'

def corner_logo(bug):
    """How the broadcast's logo shows in the top right corner: faded, solid, or '' while a graphic is there."""
    up = designs_up()
    return '' if bug['corner'] == 'off' or not look_has('corner', False) or up.intersection((*graphics.FULL_SCREEN, 'replay', 'count_corner')) else bug['corner']

def bug_banner():
    """What it says along the top of a scorebug that has room for it: the playoff series, or the broadcast's name."""
    now = playoff_now()
    return f"{now['label']} | {now['words']}" if now and now['words'] else now['label'] if now else broadcast()['name']

def bug_plays_until(bug):
    """When the last thing bigger than a foul ball finishes playing in the scorebug."""
    play, extra, m = scorebug_play(bug), scorebug_extra(bug), scorebug_milestone(bug)
    until = play['id'] + {'hr': HOMERUN_TIME, 'k': STRIKEOUT_TIME}[play['kind']] if play else 0
    until = max(until, m['id']) + MILESTONE_TIME if m and m['id'] >= (play['id'] if play else 0) else until
    return max(until, extra['id'] + EXTRA_TIME if extra else 0)

def scorebug_busy(bug):
    return time.time() < bug_plays_until(bug)

def bug_is_up():
    """Whether the scorebug is on, or comes back with this pitch because it went off for the break."""
    return slabs.bug()['on'] or _break['bug']

def record_words(label):
    """'Single-Season Home Runs' as 'Single Season Home Run Record'"""
    return label.replace('-', ' ').removesuffix('s') + ' Record'

def scorebug_milestone(bug):
    """The latest milestone the operator said to play, or set by hand. It waits for a home run or strikeout to finish."""
    m = game_state.get('last_milestone') or {}
    told = _answers.get(m.get('at'))
    if not told or not bug['milestones'] or m.get('team') not in ('away', 'home'):
        return None
    span, _, stat = m['stat_key'].partition('_')
    words = MILESTONE_WORDS.get(stat, stat)
    label = record_words(m['record_label']) if m.get('is_record') else f'Career {words}' if span == 'career' else f'{words} this season'
    return {'kind': 'm', 'id': told, 'side': m['team'], 'name': m['player_name'],
            'count': int(m['milestone'] or 0), 'label': label, 'fresh': 0 <= time.time() - told < 5}

SCORE_SECONDS, DUE_SECONDS, LINE_SECONDS = 5, 10, 8       # each out of town game, due up, and hits, errors and left on
FINAL_SECONDS = 8               # one on its own, just gone final
out_of_town = {'id': 0, 'until': 0, 'kind': 'games', 'seconds': SCORE_SECONDS, 'games': []}     # what the last press of a button slid out

def other_games():
    """Today's CBL games without the one on the scoreboard."""
    def ours(g):
        teams = {_norm_team_id(g[s]) for s in ('away', 'home')}
        return {_match_team(game_state[s]['name'], teams) for s in ('away', 'home')} == teams       # "Barnstormers" is enough
    return [g for g in todays_games() if not ours(g)]

def score_card(g):
    return {'status': g['status'], **{s: {'abbr': team_abbr(g[s]), 'colour': on_air_colour(g[s]), 'logo': bug_logo(g[s]), 'runs': g[f'{s}_score']} for s in ('away', 'home')}}

def other_scores():
    """Today's other games that have a score: the ones being played, then the finals."""
    games = [g for g in other_games() if g['away_score'] != '']
    return [score_card(g) for g in sorted(games, key=lambda g: g['status'].startswith('Final'))]

_finals = {}                    # {which game: 0 while it is being played, when it went final, or None once that has been answered}
_finals_lock = threading.Lock()

def other_final(answer=''):
    """The newest CBL game to go final that hasn't been shown or skipped, for the iPad and the Graphics page to ask about.
    One that was over before the scoreboard first saw it isn't news. answer is the id of one that has been dealt with."""
    now, found = time.time(), None
    seed = ((game_state.get('practice') or {}).get('others') or {}).get('seed')
    games = {' '.join((g['away'], g['home'], g['start'], *([str(seed)] if seed else []))): g for g in other_games()}
    with _finals_lock:
        for key, g in games.items():
            over = g['status'].startswith('Final')
            if key not in _finals:
                _finals[key] = None if over else 0
            elif over and _finals[key] == 0:
                _finals[key] = now
        if answer in _finals:
            _finals[answer] = None
        waiting = [(at, key) for key, at in _finals.items() if at and now - at < ASK_SECONDS and key in games]
    bug = slabs.bug()
    if waiting and bug['on'] and bug['finals'] and setup_state()['complete'] and not game_state.get('game_final'):
        key = max(waiting)[1]
        g = games[key]
        first, second = ('home', 'away') if g['home_score'] > g['away_score'] else ('away', 'home')
        found = {'id': key, 'text': f"{g['status']}: {nickname(g[first])} {g[f'{first}_score']}, {nickname(g[second])} {g[f'{second}_score']}"}
    return found

@app.route('/api/scorebug/final', methods=['POST'])
def answer_other_final():
    """{"id", "show"}: slide that final out of the scorebug, or leave it. Either way it isn't asked about again."""
    data = request.json or {}
    key = str(data.get('id') or '')
    game = next((g for g in other_games() if key.startswith(' '.join((g['away'], g['home'], g['start'])))), None)
    if data.get('show'):
        if not game or not game['status'].startswith('Final'):
            return jsonify({'success': False, 'error': 'That game has no final score any more'})
        if not slabs.bug()['on']:
            return jsonify({'success': False, 'error': 'The scorebug is hidden. Show it first'})
        now = time.time()
        out_of_town.update(id=now, until=now + FINAL_SECONDS + .5, kind='games', seconds=FINAL_SECONDS, games=[score_card(game)])
    other_final(answer=key)
    return jsonify({'success': True})

def bug_due():
    """The next three batters, for the scorebug."""
    side, coming = coming_up()
    team = game_state[side]
    return [{'colour': on_air_colour(team['name']), 'logo': bug_logo(team['name']),
             'batters': [{'order': team['lineup'].index(p) + 1, 'name': split_name(p['name'])[1], 'line': batter_note(p)} for p in coming]}]

def bug_line():
    """Hits, errors and left on base for both teams. The runs are already on the scorebug."""
    both_teams()
    return [{side: {'abbr': team_abbr(team['name']), 'colour': on_air_colour(team['name']), 'logo': bug_logo(team['name']),
                    'H': team['score']['H'], 'E': team['score']['E'], 'LOB': left_on(side)}
             for side, team in (('away', game_state['away']), ('home', game_state['home']))}]

def bug_series():
    """Each team's wins in the playoff series, in place of a score."""
    now = playoff_now()
    if not now:
        raise NothingToShow('This is not a playoff game')
    return [{'status': 'Series', **{s: {'abbr': team_abbr(game_state[s]['name']), 'colour': on_air_colour(game_state[s]['name']), 'logo': bug_logo(game_state[s]['name']),
                                        'runs': now['wins'][s]} for s in ('away', 'home')}}]

@app.route('/api/scorebug/<any(scores, due, line, series):what>', methods=['GET', 'POST'])
def scorebug_scores(what):
    """Stream Deck buttons for what slides out of the end of the scorebug: the other games, due up, or both teams' hits,
    errors and left on base, or the playoff series. It closes by itself, or when pressed again. Another one's button swaps to that one."""
    now, kind = time.time(), {'scores': 'games'}.get(what, what)
    if now < out_of_town['until'] and out_of_town['kind'] == kind:
        out_of_town['until'] = 0
        return jsonify({'success': True, 'games': 0})
    if not slabs.bug()['on']:
        return jsonify({'success': False, 'error': 'The scorebug is hidden. Show it first'})
    build, seconds = {'games': (other_scores, SCORE_SECONDS), 'due': (bug_due, DUE_SECONDS), 'line': (bug_line, LINE_SECONDS), 'series': (bug_series, LINE_SECONDS)}[kind]
    try:
        cards = build()
    except NothingToShow as e:
        return jsonify({'success': False, 'error': str(e)})
    if not cards:
        return jsonify({'success': False, 'error': 'No other games have a score right now'})
    out_of_town.update(id=now, until=now + len(cards) * seconds + .5, kind=kind, seconds=seconds, games=cards)
    return jsonify({'success': True, 'games': len(cards)})

@app.route('/api/scorebug')
def scorebug_state():
    safely('CBL scores', lambda: league.refresh(SUPABASE_SEASON))
    f, bug = scoreboard_fields(), slabs.bug()
    batting, fielding = ('away', 'home') if f['is_top'] else ('home', 'away')
    sponsor = lambda slot: safely('A scorebug sponsor', lambda: sponsor_picture({'sponsor': bug[slot]}), '')
    aside = safely('The scorebug making way', bug_makes_way, False)
    bug['on'] = bug['on'] and not aside
    out = {'on': bug['on'], 'aside': aside, 'strip': safely('The scorebug making way', bug_strip, ''), 'cut': cut_at, 'sponsor': sponsor('sponsor'), 'top': bool(f['is_top']), 'final': bool(f['game_final']),
           'bases': [bool(f[f'base_{n}']) for n in (1, 2, 3)], **{k: f[k] for k in ('inning', 'balls', 'strikes', 'outs')}}
    for side in ('away', 'home'):
        team = f[f'{side}_team']
        out[side] = {'colour': on_air_colour(team), 'logo': bug_logo(team), 'abbr': f[f'{side}_abbr'], 'runs': f[f'{side}_runs'], 'name': '', 'stat': '',
                     'colour2': get_team_assets(team)['secondary'] or '#242432', 'wordmark': wordmark(team), 'special': special_logo(team), 'behind_score': (first_asset(team_library.find(team), 'logo') or {}).get('behind_score', ''), 'city': split_team(team)[0], 'nickname': split_team(team)[1] or team}
    if f['batter']:
        out[batting].update(name=f"{f['batter_order']}. {split_name(f['batter'])[1]}", stat=f['batter_stat'])
    if f['pitcher']:
        out[fielding].update(name=split_name(f['pitcher'])[1], stat=f['pitch_count'])
    for k in ('hr_sponsor', 'k_sponsor', 'f_sponsor'):
        out[k] = sponsor(k)
    out['play'] = safely('The scorebug animation', lambda: scorebug_play(bug))
    out['look'] = safely('The graphic look', broadcast_stamp)
    out['foul'] = safely('The foul ball animation', scorebug_foul)
    out['extra'] = safely('The scorebug animation', lambda: scorebug_extra(bug))
    out['banner'] = safely('The scorebug banner', bug_banner, '')
    out['corner'] = safely('The corner logo', lambda: corner_logo(bug), '')
    out['milestone'] = safely('The scorebug milestone', lambda: scorebug_milestone(bug))
    out['scores'] = {k: out_of_town[k] for k in ('id', 'kind', 'seconds', 'games')} if time.time() < out_of_town['until'] else None
    _page_seen['scorebug'] = time.time()
    safely('Sponsor time', lambda: count_bug_sponsors(bug, out['play'], out['foul']))
    return jsonify(out)

def count_bug_sponsors(bug, *plays):
    sponsor_time.seen('scorebug', sponsor_file(bug) if bug['on'] else '', 'Scorebug', report_game())
    for play in plays:
        if bug['on'] and play and play['fresh'] and play['kind'] in PLAY_SPONSORS and _play_counted.get(play['kind']) != play['id']:
            _play_counted[play['kind']] = play['id']
            where, seconds = PLAY_SPONSORS[play['kind']]
            sponsor_time.played(sponsor_file({'sponsor': bug[play['kind'] + '_sponsor']}), where, report_game(), seconds)

@app.route('/api/scorebug/<any(show, hide, toggle):action>', methods=['GET', 'POST'])
def scorebug_button(action):
    """Stream Deck buttons. GET, so a plain web address works."""
    on = action == 'show' or action == 'toggle' and not slabs.bug()['on']
    return jsonify({'success': True, 'on': slabs.bug(on=on)['on']})

@app.route('/api/scorebug/settings', methods=['POST'])
def scorebug_settings():
    data = request.json or {}
    return jsonify({'success': True, **slabs.bug(**{k: data[k] for k in ('sponsor', 'hr_sponsor', 'k_sponsor', 'f_sponsor', 'homeruns', 'strikeouts', 'milestones', 'finals', 'breaks', 'every_foul', 'extras', 'corner') if k in data})})

# ── Going to break ────────────────────────────────────────────────────────────
BREAK_DELAY = 3                # seconds the scorebug stays up after a half inning ends, or until what is playing in it is done
HOMERUN_TIME = 16.6
STRIKEOUT_TIME = 8.4
MILESTONE_TIME = 7.9           # after the home run or strikeout that brought it
EXTRA_TIME = 4.2               # a walk or double play, in a look that plays them
BUG_LEAVES = .5                # how long the scorebug takes to go

cut_at = 0                     # when Roll break was last pressed. The pages drop everything at once when this changes.
_break_lock = threading.RLock()
_break = {'timer': None, 'due': 0, 'bug': False}       # waiting to go, the screen due up was put on, whether the scorebug should come back

def cancel_break():
    with _break_lock:
        if _break['timer']:
            _break['timer'].cancel()
        _break['timer'] = None

def hide_bug():
    if slabs.bug()['on']:
        _break['bug'] = True
        slabs.bug(on=False)
    out_of_town['until'] = 0

def game_ending():
    """Whether the third out that is in was the last one."""
    away, home = (game_state[s]['score']['R'] for s in ('away', 'home'))
    return game_state['outs'] > 2 and game_state['inning'] >= regulation() and (home > away if game_state['top_inning'] else home != away)

def start_break():
    """The scorebug goes a few seconds after a half ends, then due up comes on."""
    cancel_break()
    if not slabs.bug()['breaks'] or game_ending() or _break['due'] or _break['bug']:
        return
    def later(seconds, action):
        def run():
            with _break_lock:
                if _break['timer'] is timer:            # not undone, and break not rolled already
                    _break['timer'] = None
                    action()
        timer = _break['timer'] = threading.Timer(seconds, run)
        timer.daemon = True
        timer.start()
    def bug_out():
        try:
            coming_up()
        except NothingToShow:
            return                                      # no lineup, so the scorebug stays
        bug = slabs.bug()
        left = bug_plays_until(bug) - time.time() if bug['on'] else 0          # it waits for the strikeout, and the milestone after it
        if left > 0:
            return later(left, bug_out)
        hide_bug()
        later(BUG_LEAVES, due_in)
    def due_in():
        if designs_up().intersection(('brb', 'sting')):
            return                                      # due up is on one, and would cover the other
        preset = next((p['id'] for p in slabs.all()['presets'] if p['slab']['design'] == 'due'), '')
        _break['due'] = slabs.show(preset, None if preset else {'design': 'due'})
        slabs.on_air.add(_break['due'])
    with _break_lock:
        later(BREAK_DELAY, bug_out)

def end_break():
    """Play is under way again, or the third out was undone: due up, Be right back and the bumpers go, and the scorebug is back."""
    with _break_lock:
        cancel_break()
        _roll['id'] = 0
        for screen in list(slabs.on_air):
            if ((slabs.live(screen) or {}).get('slab') or {}).get('design') in ('brb', 'sting'):
                slabs.on_air.discard(screen)
        if _break['due'] and ((slabs.live(_break['due']) or {}).get('slab') or {}).get('design') == 'due':
            slabs.on_air.discard(_break['due'])
        if _break['bug']:
            slabs.bug(on=True)
        _break.update(due=0, bug=False)

def everything_off():
    """Every graphic and the scorebug off at once, with no animation."""
    global cut_at
    with _break_lock:
        cancel_break()
        cut_at = time.time()
        slabs.on_air.clear()
        hide_bug()
        _break['due'] = 0

@app.route('/api/roll-break', methods=['GET', 'POST'])
def roll_break():
    """Stream Deck button for a break that is rolled by hand."""
    _roll['id'] = 0
    everything_off()
    return jsonify({'success': True})

# ── Break roll-out ──
# The team's wipe stops with the logo on screen, turns into the broadcast's logo, holds, and goes to black. Under the black vMix cuts to the ads.
# The page draws it (roll in wipe.js) and has these same times, counted from half a second before the wipe covers the screen.
ROLL_BLACK, ROLL_BLACK_SHORT = 4.5, 3.2         # when it is all black, with a broadcast logo and without
ROLL_LATE = .5                  # the page asks five times a second, and the wipe takes a moment to start
ROLL_WAIT = 10                  # how long it stays black for whoever cuts to the break by hand
_roll = {'id': 0, 'at': 0}      # the one that is on, 0 for none

def own_logo():
    """The broadcast's logo for a dark background, '' if all there is to use is the league's."""
    return broadcast_logo(broadcast()) if _uploaded_logo(load_config()) or brand.usual_logo(club_id()) else ''

def roll_state():
    """What the page needs to have ready, and which roll-out is on."""
    cfg = load_config()
    pick = setting(cfg, 'wipe_break')
    wipe = pick and pick != 'match' and wipes.get(pick) or matching_wipe(club_name())
    return {'id': _roll['id'], 'age': time.time() - _roll['at'] if _roll['id'] else 0, 'wipe': {k: wipe[k] for k in ('id', 'cut', 'hold')}, 'logo': own_logo(),
            'colour': on_air_colour(club_name()), 'sound': setting(cfg, 'break_sound') != 'off'}

@app.route('/api/break-out', methods=['GET', 'POST'])
def break_out():
    """Stream Deck button: the roll-out, then the ads."""
    with _break_lock:
        if _roll['id']:
            return jsonify({'success': True})           # pressed twice
        mine = _roll['id'] = int(time.time() * 1000)
        _roll['at'] = time.time()
        cancel_break()
        hide_bug()
        _break['due'] = 0
    drawn = time.time() - _page_seen.get('screen 1', 0) < 3             # with no page to draw it, the break still rolls
    threading.Thread(target=run_roll, args=(mine, roll_state(), drawn), daemon=True).start()
    return jsonify({'success': True})

def run_roll(mine, roll, drawn):
    on = lambda: _roll['id'] == mine                    # the next pitch, Clear or Roll break stops it
    start = _roll['at']
    def until(seconds):
        while on() and time.time() < start + seconds:
            time.sleep(.02)
        return on()
    try:
        before = program_now()
        if not until(roll['wipe']['cut'] / 1000 + ROLL_LATE if drawn else 0):
            return
        everything_off()
        if not until(roll['wipe']['cut'] / 1000 - .5 + (ROLL_BLACK if roll['logo'] else ROLL_BLACK_SHORT) + ROLL_LATE if drawn else 0):
            return
        if start_ads():
            return
        while until(time.time() - start + .25) and time.time() < start + ROLL_BLACK + ROLL_WAIT:
            now = program_now()
            if now is None or now != before:            # someone cut to the break, or there is no telling
                break
    except Exception as e:                              # never left black by a mistake
        print(f'[Break] {type(e).__name__}: {e}')
    finally:
        if on():
            _roll['id'] = 0

def program_now():
    """What the program is showing, to notice when it changes. None if that can't be told."""
    if uses_obs():
        return ad_page_open() and bool(ad_page['on_air'])       # changing scene takes the black with it, or the ads page says it is on
    if not vmix_config['enabled']:
        return None
    try:
        return ET.fromstring(_vmix_ask()).findtext('active')
    except (http_requests.RequestException, ValueError, ET.ParseError):
        return None

def start_ads():
    """Cut to the ads List in vMix and play it. False if it is left to the operator."""
    to = ad_breaks.data['input']
    if uses_obs() or not vmix_config['enabled'] or not to or not ad_breaks.data['roll']:
        return False
    try:
        there = ads.read_vmix(_vmix_ask(), to)[1]
        if not there or not there['items']:
            ad_link['error'] = 'The break was not started: the List is empty' if there else f'There is no List called {to} in vMix'
            return False
        if there['on_air']:
            return True
        if ad_breaks.data['on']:                        # the scoreboard filled it, so it plays from the top
            _vmix_ask('SelectIndex', Input=to, Value=1)
        _vmix_ask('CutDirect', Input=to)
    except (http_requests.RequestException, ValueError, ET.ParseError) as e:
        ad_link['error'] = 'vMix is not answering' if isinstance(e, http_requests.RequestException) else str(e)
        return False
    with contextlib.suppress(http_requests.RequestException, ValueError):
        _vmix_ask('Play', Input=to)
    return True

@app.route('/rollout-<any(full, short):which>.webm')
def rollout_sound(which):
    return send_file(os.path.join(wipes.ROOT, f'rollout-{which}.webm'), mimetype='audio/webm', max_age=86400)

@app.before_request
def before_play():
    if request.method == 'POST':
        this_request.half = half_over()

@app.after_request
def after_play(reply):
    """Start a break when a half ends, and finish it when the next one starts."""
    if request.method != 'POST' or 'half' not in this_request or not reply.is_json:
        return reply
    before, after, name = this_request.half, half_over(), request.path.removeprefix('/api/')
    if not after:
        if before and name != 'end-game' or name in PITCHES | RESULTS and (reply.get_json() or {}).get('success'):
            end_break()
    elif after != before and name in PITCHES | RESULTS | {'runner-out', 'manual-out', 'change-inning', 'next-batter'}:
        start_break()
    return reply

@app.route('/graphics')
def graphics_page():
    return html_page('graphics.html')

# ── League assets ─────────────────────────────────────────────────────────────
@app.route('/assets')
def assets_page():
    return html_page('assets.html')

@app.route('/api/assets')
def assets_list():
    """Every wipe, this team's first, and the league's artwork that comes with the scoreboard."""
    teams = {team_id: name for team_id, (name, _) in CBL_TEAM_NAMES.items()}
    art = [{'name': 'CBL logo, for dark backgrounds', 'url': '/assets/art/cbl', 'paper': 'dark'}, {'name': 'CBL logo, for light backgrounds', 'url': '/assets/art/cbl-light', 'paper': 'light'}]
    for team_id, name in sorted(teams.items(), key=lambda t: (t[0] != club_id(), t[1])):
        art += [{'name': f'{name} {what}', 'url': f'/assets/art/{kind}-{team_id}', 'paper': 'light' if kind == 'city' else 'dark'} for kind, what in (('wordmark', 'wordmark'), ('city', 'city drawing')) if league_art(f'{kind}-{team_id}')]
    return jsonify({'wipes': own_wipe_first(), 'art': art, 'port': PORT, 'program': vmix_config['program']})

def own_wipe_first():
    ours = club_id()
    return sorted(wipes.all(), key=lambda w: w['team'] != ours)

def league_art(name):
    """The path of a piece of artwork on the League assets page, or ''."""
    kind, _, team_id = name.partition('-')
    here = os.path.dirname(os.path.abspath(__file__))
    path = (brand.league_logo(light=bool(team_id)) if name in ('cbl', 'cbl-light') else '' if team_id not in CBL_TEAM_NAMES else
            os.path.join(here, 'wordmarks', f'{team_id}.png') if kind == 'wordmark' else os.path.join(brand.LOOKS, 'league', 'art', f'city-{team_id}.webp') if kind == 'city' else
            brand.usual_logo(team_id, light=kind == 'broadcastlight') if kind in ('broadcast', 'broadcastlight') else '')
    return path if path and os.path.isfile(path) else ''

@app.route('/assets/art/<name>')
def assets_art(name):
    """?save gives it as a PNG to keep, because not every program opens a WebP."""
    path = league_art(name)
    if not path:
        return jsonify({'error': 'Not found'}), 404
    if 'save' not in request.args:
        return send_file(path)
    if path.endswith('.png'):
        return send_file(path, as_attachment=True, download_name=f'{name}.png')
    from PIL import Image
    png = io.BytesIO()
    with Image.open(path) as picture:
        picture.save(png, 'PNG')
    png.seek(0)
    return send_file(png, mimetype='image/png', as_attachment=True, download_name=f'{name}.png')

@app.route('/assets/wipe/field.jpg')
def wipe_field():
    return send_file(os.path.join(wipes.ROOT, 'field.jpg'))

@app.route('/assets/wipe/<wipe_id>.<any(webp, webm, jpg, zip):kind>')
def wipe_file(wipe_id, kind):
    """zip is the pictures for vMix, webm is for OBS, and the other two are for the page."""
    wipe = wipes.get(wipe_id)
    if not wipe or not wipes.file(wipe_id, 'webp' if kind == 'zip' else kind):
        return jsonify({'error': 'Not found'}), 404
    name = f"{wipe['name']} wipe.{kind}"
    if kind == 'zip':
        return send_file(wipes.pictures(wipe), mimetype='application/zip', as_attachment=True, download_name=name)
    return send_file(wipes.file(wipe_id, kind), as_attachment=kind == 'webm', download_name=name)

@app.route('/api/slab.<fmt>')
def slab_output(fmt):
    fields = slab_fields((slabs.live(asked_screen()) or {}).get('slab'))
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('slab', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

@app.route('/social')
def social_page():
    return html_page('social.html')

@app.route('/api/social')
def social_state():
    """What the posts are drawn from: the same graphics that go on air, and why any of them can't be made yet."""
    def look(design, **choices):
        try:
            graphic = build_graphic(graphics.clean({'design': design, **choices}))
        except NothingToShow as e:
            return {'why': str(e)}
        # These sit on white, whatever the look's own panels are
        graphic.update({f'{s}_logo': circle_logo(names[s]) for s in names if f'{s}_logo' in graphic})
        if design == 'lineup':
            graphic['logo'] = circle_logo(names[choices['side']])
        return {'graphic': graphic}
    names = {s: game_state[s]['name'] for s in ('away', 'home')}
    sides = {_norm_team_id(name): s for s, name in reversed(names.items())}
    now, b = playoff_now(), broadcast()
    return jsonify({'matchup': look('matchup', text={'date': nice_date(game_state['game_date']), 'city': city_words(ballpark(names['home'])[1])}), 'playoff': now['label'] if now else '', 'final': look('summary'), 'lineups': {s: look('lineup', side=s) for s in names},
                    'pitchers': {s: starting_pitcher_row(s) for s in names}, 'ours': sides.get(_match_team(our_team(), sides), 'home'),
                    'time': time_words(setup_state()['first_pitch']), 'is_final': bool(game_state.get('game_final')), 'practice': is_practice(),
                    'brand': {'name': b['name'], 'logo': broadcast_logo(b, light=True), 'cover': f"/brand/cover.jpg?v={b['look']}", 'tint': b['colour'], 'shades': brand.shades(b['colour'] or look_has('colour', '')) if b['colour'] or look_has('colour', '') else None}})

@app.route('/api/graphics/picture')
def graphics_picture():
    """A logo or headshot from this PC for the preview. Only from the scoreboard's own picture folders."""
    path = os.path.realpath(request.args.get('path', ''))
    folders = [os.path.realpath(f) for f in (team_library.root, JERSEYS, LOGOS, headshots.root, sponsors.root, GRAPHIC_IMAGES, *weather.ICON_FOLDERS)]
    if not any(path.startswith(f + os.sep) for f in folders) or not path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg')):
        return jsonify({'error': 'Not found'}), 404
    return send_file(path) if os.path.isfile(path) else (jsonify({'error': 'Not found'}), 404)

@app.route('/api/graphics')
def graphics_state():
    saved = slabs.all()
    live = saved['live']
    ours = lambda: [{'name': p['name'], 'number': str(p.get('number') or ''), 'line': today_line(p, role)[1]} for p, role in home_players().values()]
    return jsonify({'presets': saved['presets'], 'playing': teams_playing(), 'stars': {**saved['stars'], 'players': safely('Player of the game', ours, [])},
                    'decisions': {'picked': saved['decisions'], 'found': safely('The pitchers of record', pitchers_of_record, {'win': '', 'loss': '', 'save': ''}), 'ahead': (game_state.get('record') or {}).get('ahead', ''),
                                  'pitchers': {s: [p['name'] for p in game_state[s]['pitchers'] if p.get('name')] for s in ('away', 'home')}},
                    'warming': saved['warming'], 'coaches': safely('The coaches', coaches_now, {}), 'bug': saved['bug'], 'live': live, 'screens': [{'live': slabs.live(n), 'air': on_air(n)} for n in graphics.SCREENS], 'fields': slab_fields(live['slab'] if live else None),
                    'other_final': safely('The out of town finals', other_final), 'inning': game_state['inning'], 'players': safely('The players', players_now, {})})

def teams_playing():
    return [game_state[s]['name'] for s in ('home', 'away') if setup_state()['complete'] and game_state[s]['name'] not in ('Home', 'Away', '')]

@app.route('/api/graphics/options')
def graphics_options():
    league.refresh_schedule()           # so it's in by the time it's wanted
    names = {name for name, _ in CBL_TEAM_NAMES.values()} | {t['name'] for t in team_library.list()}
    playing = teams_playing()
    return jsonify({'teams': playing + sorted(names - set(playing)), 'playing': playing,
                    'designs': {k: {'name': name, 'text': list(text), 'sponsor': slot, 'most': graphics.MOST_STATS.get(k, graphics.STATS_PER_LINE)}
                                for k, (name, text, slot) in graphics.DESIGNS.items()},
                    'full_screen': [d for d in graphics.FULL_SCREEN if d not in graphics.MOVING], 'views': graphic_views(), 'bug_shape': look_has('bug', [1070, 200]), 'bug_plays': look_has('plays', []), 'bug_corner': look_has('corner', False), 'bug_place': bug_place(), 'wipes': [{'id': w['id'], 'name': w['name']} for w in own_wipe_first()],
                    **{way: setting(load_config(), way) for way in ('wipe_in', 'wipe_out', 'wipe_player', 'wipe_break', 'break_sound')}, 'roll_ads': ad_breaks.data['roll'], 'program': vmix_config['program'], 'manual': {k: manual.form(k) for k in graphics.DESIGNS},
                    'catalog': {role: {src: list(picks) for src, picks in sources.items()} for role, sources in graphics.CATALOG.items()},
                    'averages': graphics.AVERAGES, 'leaders': {k: title for k, (title, _) in graphics.LEADERS.items()},
                    'years': {'season': season_year(SUPABASE_SEASON), 'last_season': season_year(LAST_SEASON)}})

@app.route('/api/graphics/players')
def graphics_players():
    """Everyone for one team: today's players first, then the rest of the roster."""
    team_name = request.args.get('team', '').strip()
    players, seen = [], set()
    team = next((game_state[s] for s in ('away', 'home') if team_name and _norm_team_id(game_state[s]['name']) == _norm_team_id(team_name)), None)
    if team:
        for p in team['lineup'] + team['pitchers'] + (team.get('substituted_players') or []):
            if p.get('name') and plain(p['name']) not in seen:
                seen.add(plain(p['name']))
                arm = any(p is x for x in team['pitchers'])
                players.append({'name': p['name'], 'number': str(p.get('number') or ''), 'today': True,
                                'position': 'P' if arm else str(p.get('position') or '')})
    if team_name:
        players += [{**p, 'today': False} for p in roster_players(team_name) if plain(p['name']) not in seen]
    return jsonify({'players': players})

def _slab_reply(action):
    try:
        return jsonify({'success': True, **(action() or {})})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/graphics/preview', methods=['POST'])
def graphics_preview():
    def look():
        slab = graphics.clean((request.json or {}).get('slab'))
        try:
            return {'fields': slab_fields(slab), 'graphic': build_graphic(slab), 'why': ''}
        except NothingToShow as e:
            return {'fields': slab_fields(slab), 'graphic': None, 'why': str(e)}
    return _slab_reply(look)

@app.route('/api/graphics/manual', methods=['POST'])
def graphics_manual():
    """The fields to start typing over: the graphic as live data fills it in now, or just its titles and labels."""
    def start():
        asked = (request.json or {}).get('slab')
        slab = {k: v for k, v in asked.items() if k != 'manual'} if isinstance(asked, dict) else {}
        if str(slab.get('design')) not in graphics.DESIGNS:
            raise ValueError('Choose a graphic')
        with contextlib.suppress(ValueError):
            graphic = build_graphic(graphics.clean(slab))
            if graphic:
                return {'manual': manual.take(slab['design'], graphic), 'filled': True}
        return {'manual': manual.take(slab['design'], graphic_example(slab['design']), blank=True), 'filled': False}
    return _slab_reply(start)

@app.route('/api/graphics/image', methods=['POST'])
def graphics_image():
    """A photo for an event or photo graphic, kept on this PC."""
    upload = request.files.get('file')
    if not upload:
        return jsonify({'success': False, 'error': 'Choose a picture first'}), 400
    try:
        from PIL import Image, ImageFilter, ImageOps
        picture = ImageOps.exif_transpose(Image.open(upload.stream))
        picture.thumbnail((1600, 1600))
        name = f'event-{uuid.uuid4().hex[:8]}.jpg'
        os.makedirs(GRAPHIC_IMAGES, exist_ok=True)
        if request.form.get('clear'):                   # a logo or a cut-out photo keeps its clear background
            path = os.path.join(GRAPHIC_IMAGES, f'manual-{uuid.uuid4().hex[:8]}.png')
            picture.convert('RGBA').save(path)
            return jsonify({'success': True, 'address': web_picture(path)})
        flat = Image.new('RGB', picture.size, 'white')
        picture = picture.convert('RGBA')
        flat.paste(picture, mask=picture)
        flat.save(os.path.join(GRAPHIC_IMAGES, name), quality=90)
        flat.thumbnail((240, 240))
        flat.filter(ImageFilter.GaussianBlur(7)).point(lambda v: v * .6).save(os.path.join(GRAPHIC_IMAGES, name.replace('.jpg', '-back.jpg')), quality=90)
    except ImportError:
        return jsonify({'success': False, 'error': 'Pictures need Pillow installed on this PC'}), 400
    except Exception:
        return jsonify({'success': False, 'error': 'That file is not a picture the scoreboard can use. Use PNG or JPG.'}), 400
    return jsonify({'success': True, 'image': name})

@app.route('/api/graphics/live', methods=['POST'])
def graphics_live():
    """Put a preset or an unsaved slab on. An empty request clears it."""
    data = request.json or {}
    return _slab_reply(lambda: slabs.show(str(data.get('preset') or ''), data.get('slab'), 2 if data.get('screen') == 2 else 1) and None)

@app.route('/api/graphics/screen', methods=['POST'])
def graphics_screen():
    """{"preset", "screen"}: the 1 and 2 beside each graphic."""
    data = request.json or {}
    return _slab_reply(lambda: slabs.move(str(data.get('preset') or ''), data.get('screen')))

@app.route('/api/graphics/source', methods=['POST'])
def graphics_source():
    """Pick the numbers for the batter or pitcher who is up now, in place of the automatic ones. Blank goes back to automatic.

    {"screen"} is what is loaded there, and {"item"} is an item in the rundown.
    """
    data = request.json or {}
    def change():
        source = data.get('source') or ''
        if data.get('item'):
            slab = rundown_item(running_order.get(data['item']), {p['id']: p for p in slabs.all()['presets']})['slab']
        else:
            slab = (slabs.live(2 if data.get('screen') == 2 else 1) or {}).get('slab')
        if not slab or not settle_auto(slab)[1]:
            raise ValueError('Load the current batter or pitcher first')
        role, who = slab['role'], auto_who(slab)
        if source and source not in USUAL[role]:
            raise ValueError('Those stats are not available here')
        for screen in [n for n, c in list(_auto_up.items()) if c['who'] == who]:
            _auto_up.pop(screen, None)
        _auto_mine[role] = {'who': who, 'source': source} if source else None
    return _slab_reply(change)

@app.route('/api/graphics/presets', methods=['POST'])
def graphics_save_preset():
    data = request.json or {}
    return _slab_reply(lambda: {'preset': slabs.save(data.get('name'), data.get('slab'), str(data.get('id') or ''), data.get('every_game'))})

@app.route('/api/graphics/presets/<preset_id>', methods=['DELETE'])
def graphics_delete_preset(preset_id):
    return jsonify({'success': slabs.delete(preset_id)})

@app.route('/api/slab/background', methods=['GET', 'POST'])
def slab_background():
    """The background video behind whatever is loaded on ?screen=, on or off. Turns it over unless told which with {"on": true}."""
    return _slab_reply(lambda: {'on': slabs.video(asked_screen(), (request.get_json(silent=True) or {}).get('on'))})

# ── Rundown ───────────────────────────────────────────────────────────────────
_rundown_note = {'text': '', 'at': 0}       # why the last button did nothing, for the page: a Stream Deck can't say

def rundown_item(item, presets):
    """An item as it stands now: its own copy if it was changed here, otherwise its preset."""
    preset = presets.get(item['preset'])
    slab = item['slab'] or (preset['slab'] if preset else None)
    design = slab['design'] if slab else item['design']
    return {'id': item['id'], 'manual': bool(slab and slab.get('manual')), 'preset': item['preset'], 'changed': bool(item['preset'] and item['slab']), 'slab': slab, 'design': design,
            'name': item['name'] or (preset['name'] if preset else '') or graphics.DESIGNS[design][0], 'screen': slab['screen'] if slab else 1,
            'why': '' if slab else 'The preset was deleted' if item['preset'] else 'Not filled in yet'}

def graphic_words(g):
    """What a graphic says, in one line."""
    keys = ('title', 'title1', 'title2', 'head1', 'head2', 'headline', 'city', 'nick', 'away_last', 'home_last', 'away_name', 'home_name', 'first_name', 'last_name',
            'a_name', 'b_name', 'name1', 'name2', 'left_last', 'right_last', 'heading', 'date', 'tab', 'tag')
    words = [str(g.get(k) or '') for k in keys]
    for r in g.get('rows') or []:
        if isinstance(r, dict):
            words.append(' '.join(str(r[k]) for k in ('pill', 'label', 'name', 'value') if r.get(k) not in (None, '')))
    return ' | '.join(dict.fromkeys(w for w in words if w.strip()))[:200]

def rundown_state():
    presets, plan = {p['id']: p for p in slabs.all()['presets']}, running_order.all()
    up = {(slabs.live(n) or {}).get('item') for n in tuple(slabs.on_air)}
    cued = auto = None
    for section in plan['sections']:
        rows = []
        for item in section['items']:
            row, graphic = rundown_item(item, presets), None
            if row['slab']:
                try:
                    graphic = build_graphic(row['slab'])
                except NothingToShow as e:
                    row['why'] = str(e)
                if not graphic and not row['why']:
                    row['why'] = 'Nobody is up yet'
            choice = graphic.pop('choice', None) if graphic else None
            if row['id'] == plan['cue']:
                auto = choice and {**auto_public(choice, 0), 'item': row['id']}
                cued = {**row, 'graphic': graphic}
            rows.append({**{k: v for k, v in row.items() if k != 'slab'}, 'on': row['id'] in up, 'done': row['id'] in running_order.taken,
                         'design_name': graphics.DESIGNS[row['design']][0], 'content': graphic_words(graphic) if graphic else ''})
        section['items'] = rows
    screens = [on_air(n) for n in graphics.SCREENS]
    # The selected item's buttons, or those for what is on air once the rundown has moved past it
    auto = auto or next((s['choice'] for s in screens if s['on'] and s['choice']), None)
    usual = [{'id': s['id'], 'name': s['name'], 'count': len(s['items'])} for s in plan['usual']]
    return {**plan, 'usual': usual, 'cued': cued, 'auto': auto, 'screens': [{'on': s['on'], 'graphic': s['graphic'] if s['on'] else None} for s in screens],
            'note': _rundown_note['text'] if time.time() - _rundown_note['at'] < 8 else ''}

def panel_now():
    """Who is up, who is pitching and who is on, in words."""
    batter, pitcher, fielding = current_batter()[1], active_pitcher() or {}, game_state[side_pitching()]
    on = [f'{short} {game_state["bases"][base]}' for base, short in (('first', '1st'), ('second', '2nd'), ('third', '3rd')) if game_state['bases'][base]]
    named, thrown = batter and batter.get('name'), pitcher.get('pitch_count') or 0
    return {'now_batter': f"Up: {number_name(batter)}, {batter.get('hits') or 0} for {batter.get('at_bats') or 0}" if named and batter.get('plate_appearances') else f'Up: {number_name(batter)}' if named else 'No batter',
            'now_pitcher': f"Pitching: {number_name(pitcher)}, {thrown} pitch{'' if thrown == 1 else 'es'}" if pitcher.get('name') else 'No pitcher',
            'now_bases': ', '.join(on) if on else 'Bases empty',
            'fielding': fielding['abbr'] or team_abbr(fielding['name'])}

def panel_lights():
    """{light: (state, words)}. good, bad, or '' for something that hasn't been used since the scoreboard started, so it can't have dropped out."""
    now, program = time.time(), 'OBS' if uses_obs() else 'vMix'
    pages = [at for page, at in list(_page_seen.items()) if page != 'ads']
    gone = vmix_config['enabled'] and vmix_link['seen'] and not vmix_link['ok'] or bool(pages) and any(now - at > 5 for page, at in list(_page_seen.items()) if page in ('scorebug', 'screen 1'))
    used = bool(pages) or vmix_config['enabled'] and vmix_link['seen']
    pads = list(_scoring_from.values())
    live = live_public_status()
    stale = now - league.updated > 300 or live['state'] in ('lost', 'frozen')
    say = lambda name, used, bad: ('bad', f'{name} LOST') if used and bad else ('good', f'{name} OK') if used else ('', f'{name} not used')
    return {'vmix': say(program, used, gone), 'ipad': say('iPad', pads, pads and now - max(pads) > 10), 'cbl': say('Stats', league.updated or live['enabled'], stale)}

@app.route('/api/panel', methods=['GET', 'POST'])
def control_panel():
    """What a control panel such as Ross DashBoard shows, asked for once a second. Small and flat, and it only looks: nothing here counts as a page or vMix being open.
    DashBoard asks for a GET, but Java sends it as a POST because it comes with a place for data."""
    f, presets = scoreboard_fields(), {p['id']: p['name'] for p in slabs.all()['presets']}
    out = {'away': f['away_abbr'], 'home': f['home_abbr'], 'away_runs': f['away_runs'], 'home_runs': f['home_runs'], 'away_errors': f['away_errors'], 'home_errors': f['home_errors'], 'balls': f['balls'], 'strikes': f['strikes'], 'outs': f['outs'],
           'inning': 'Final' if f['game_final'] else f"{'Top' if f['is_top'] else 'Bot'} {f['inning']}", 'bug': slabs.bug()['on'], 'presets': []}
    for n in graphics.SCREENS:
        loaded, up = slabs.live(n) or {}, n in slabs.on_air
        out[f'screen_{n}'] = {'on': up, 'name': presets.get(loaded.get('preset')) or ((loaded['slab']['name'] if player_shown(loaded['slab']) else graphics.DESIGNS[loaded['slab']['design']][0]) if loaded else '')}
        if up and loaded.get('preset'):
            out['presets'].append(loaded['preset'])
    items = [i for s in running_order.all()['sections'] for i in s['items']]
    cue = next((i for i in items if i['id'] == running_order.all()['cue']), None)
    saved, ready = slabs.all()['presets'], {p['id'] for p in graphics.READY_MADE}
    cued = safely('The panel', lambda: rundown_item(cue, {p['id']: p for p in saved}), None) if cue else None
    out['cue'] = cued['name'] if cued else ''
    out['cue_picture'] = dashboard.picture_of({'id': cued['preset'] or cued['design'], 'slab': {'design': cued['design']}}) if cued else 'blank'
    out['yours'] = [{'id': p['id'], 'name': dashboard.face(p['name']), 'picture': dashboard.picture_of(p), 'full': p['slab'].get('design') in graphics.FULL_SCREEN} for p in saved if p['id'] not in ready]
    for side in ('away', 'home'):
        out[f'{side}_style'] = dashboard.plate(on_air_colour(f[f'{side}_team']))
    out.update(safely('Who is up', panel_now, {'now_batter': '', 'now_pitcher': '', 'now_bases': '', 'fielding': ''}))
    out['lights'] = safely('The lights', panel_lights, {})
    out['players'] = safely('The players', players_now, {})
    left = safely('The time left in the break', break_left)
    out['break'] = '' if not left or left['seconds'] is None else '{}:{:02}'.format(*divmod(round(left['seconds']), 60))
    return jsonify(out)

@app.route('/api/address')
def own_address():
    return jsonify({'address': pc_address()})

_panel_art = {}                 # which -> the picture

@app.route('/api/dashboard-art/<team>.jpg')
@app.route('/api/dashboard-art/<any(back, page):part>/<team>.jpg')
def dashboard_art(team, part='top'):
    """The DashBoard panel's pictures: the strip along the top, what is behind everything, and the cloth behind the buttons.
    They are always the league's. Panels from before 1.12.6 ask for a team's."""
    if part not in _panel_art:
        logo, texture = (p if os.path.isfile(p) else '' for p in (os.path.join(brand.LOOKS, 'league', 'art', f) for f in ('cbl.webp', 'wear.webp')))
        _panel_art[part] = {'page': lambda: dashboard.cloth(dashboard.STEEL), 'back': lambda: dashboard.backdrop(dashboard.STEEL, texture), 'top': lambda: dashboard.art(dashboard.RED, logo, texture)}[part]()
    return Response(_panel_art[part], mimetype='image/jpeg', headers={'Cache-Control': 'no-cache'})

@app.route('/api/dashboard-art/graphic/<name>.jpg')
def dashboard_graphic(name):
    """What a graphic looks like, above its button on the DashBoard panel."""
    return send_from_directory(dashboard.PICTURES, f'{name}.jpg', max_age=3600)

def remember_dashboard():
    """From here on the pre-game check looks for the panel."""
    _dashboard['given'] = True
    if not load_config().get('dashboard'):
        safely('Remembering the DashBoard panel', lambda: save_config({'dashboard': True}))

@app.route('/api/dashboard-panel')
def dashboard_panel():
    """The Ross DashBoard panel with tonight's graphics on it. ?size=touch or mouse, ?address= is this PC as DashBoard will reach it."""
    size = 'mouse' if request.args.get('size') == 'mouse' else 'touch'
    remember_dashboard()
    made = dashboard.panel(sorted(slabs.all()['presets'], key=lambda p: not p['every_game']), request.args.get('address') or 'localhost', PORT, size, graphics.FULL_SCREEN, [p['id'] for p in graphics.READY_MADE])
    return send_file(io.BytesIO(made), mimetype='application/xml', as_attachment=True, download_name=f'Scoreboard {size}.grid', max_age=0)

@app.route('/rundown')
def rundown_page():
    return html_page('rundown.html')

@app.route('/api/rundown')
def rundown_now():
    return jsonify(rundown_state())

@app.route('/api/rundown/item/<item_id>')
def rundown_one(item_id):
    """One item, for the editor."""
    presets = {p['id']: p for p in slabs.all()['presets']}
    return _slab_reply(lambda: {'item': rundown_item(running_order.get(item_id), presets)})

def graphic_views():
    """The part of the screen each graphic fills in this look."""
    return {**graphics.VIEWS, **look_has('views', {}), **(look_has('views_top', {}) if bug_place() == 'top' else {})}

def graphic_example(design):
    """A graphic with stand-in names, for a template that can't fill itself in yet."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'graphic_examples.json'), encoding='utf-8') as f:
        example = json.load(f)[design]
    ours, theirs = CBL_TEAM_NAMES['CHATHAMKENTBARNSTORMERS'][0], 'Barrie Baycats'       # who the examples are written about
    club = get_team_assets(club_name())['teamName'] or ours
    logos = {'@home': club, '@away': ours if club == theirs else theirs}
    words = {}
    for was, now in ((ours, logos['@home']), (theirs, logos['@away'])):
        words.update({was: now, **{a: b for a, b in zip(split_team(was), split_team(now)) if b}, on_air_colour(was).lower(): on_air_colour(now)})
    words.update({'#12123c': on_air_colour(logos['@away']), 'Chatham': usual_city(club) or 'Your city', 'Fergie Jenkins Field': broadcast()['ballpark'] or 'Your ballpark', 'ckbarnstormers.com/single-game-tickets': broadcast()['tickets'] or 'yourteam.com/tickets'})
    swap = re.compile('|'.join(re.escape(w) for w in sorted(words, key=len, reverse=True)), re.I)
    def fill(value):
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if value == '@network':
            return network_logo()
        if value == '@sunny':
            return web_picture(os.path.join(weather.ICON_FOLDERS[0], 'sunny.png'))
        if value in logos:
            return web_picture(vmix_logo(logos[value]))
        return swap.sub(lambda m: words.get(m[0]) or words.get(m[0].lower(), m[0]), value) if isinstance(value, str) and club != ours else value
    example = for_dark(fill(example))
    if design == 'tickets':
        example.update(ticket_code(example['link']))
    if design in look_has('strips', ()):
        example.update(abbr=team_abbr(logos['@home']), side='home')
    return {**example, 'design': design, 'sponsor': sponsor_picture({'sponsor': DEFENSE_ID}) if design == 'defense' else '', 'key': []}

@app.route('/api/rundown/look')
def rundown_look():
    """What a preset or a blank template looks like, for the popup beside the list: as it is now, or else an example."""
    def look():
        preset = next((p for p in slabs.all()['presets'] if p['id'] == request.args.get('preset')), None)
        design = preset['slab']['design'] if preset else request.args.get('design')
        if design not in graphics.DESIGNS:
            raise ValueError('That preset was deleted')
        with contextlib.suppress(ValueError):             # a player to choose first, or nothing to show yet
            graphic = build_graphic(preset['slab'] if preset else graphics.clean({'design': design}))
            if graphic:
                return {'graphic': graphic, 'view': graphic_views()[design], 'example': False}
        return {'graphic': graphic_example(design), 'view': graphic_views()[design], 'example': True}
    return _slab_reply(look)

@app.route('/api/rundown/<any(take, next, last):action>', methods=['GET', 'POST'])
def rundown_button(action):
    """Stream Deck buttons. take puts the selected item on air, on its screen. next and last move the selection and leave the air alone.
    If an item can't be shown, whatever is on air stays there."""
    def press():
        if action != 'take':
            if not running_order.step(1 if action == 'next' else -1):
                raise ValueError('That is the end of the rundown' if action == 'next' else 'That is the top of the rundown')
            return {'cue': running_order.cue()}
        if request.args.get('item'):                # from the rundown page: that one, whatever is selected
            running_order.set_cue(request.args['item'])
        cue = running_order.cue()
        if not cue:
            raise ValueError('The rundown is empty')
        item = rundown_item(running_order.get(cue), {p['id']: p for p in slabs.all()['presets']})
        if not item['slab']:
            raise ValueError(f"{item['name']}: {item['why']}")
        try:
            graphic, why = build_graphic(item['slab']), 'Nobody is up yet'
        except NothingToShow as e:
            graphic, why = None, str(e)
        if not graphic:
            raise ValueError(f"{item['name']}: {why}")
        screen = slabs.show(slab=item['slab'], item=cue) if item['changed'] or not item['preset'] else slabs.show(item['preset'], item=cue)
        slabs.on_air.add(screen)
        running_order.took(cue)
        return {'on': True, 'screen': screen, 'cue': running_order.cue()}
    try:
        reply = press()
        _rundown_note['text'] = ''
        return jsonify({'success': True, **reply})
    except ValueError as e:
        _rundown_note.update(text=str(e), at=time.time())
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/rundown/edit', methods=['POST'])
def rundown_edit():
    """Every change made on the page: {do, id, ...}."""
    data = request.json or {}
    text = lambda key: str(data.get(key) or '')
    def change():
        presets = {p['id']: p for p in slabs.all()['presets']}
        base = lambda: (presets.get(running_order.get(text('id'))['preset']) or {}).get('slab')
        def add():
            preset = presets.get(text('preset'))
            if text('preset') and not preset:
                raise ValueError('That preset was deleted')
            return running_order.add(text('preset'), preset['slab']['design'] if preset else text('design'), text('after'), text('section'))
        todo = {'cue': lambda: running_order.set_cue(text('id')), 'add': add, 'copy': lambda: running_order.copy(text('id')),
                'remove': lambda: running_order.remove(text('id')), 'move': lambda: running_order.move(text('id'), text('section'), text('before')),
                'change': lambda: running_order.change(text('id'), base(), data.get('slab'), data.get('name')), 'revert': lambda: running_order.revert(text('id')),
                'advance': lambda: running_order.advance(data.get('on') is True), 'restart': running_order.restart,
                'add-section': lambda: running_order.add_section(text('name'))['id'], 'name-section': lambda: running_order.name_section(text('id'), text('name')),
                'move-section': lambda: running_order.move_section(text('id'), -1 if data.get('by') == -1 else 1), 'remove-section': lambda: running_order.remove_section(text('id')),
                'save-usual': lambda: running_order.save_usual(text('id')), 'remove-usual': lambda: running_order.remove_usual(text('id')),
                'empty': lambda: running_order.empty(text('id')), 'load-usual': lambda: running_order.load_usual(text('id')), 'load-all-usual': running_order.load_all_usual}
        if text('do') not in todo:
            raise ValueError('The scoreboard does not know that change')
        made = todo[text('do')]()
        return {'id': made} if isinstance(made, str) else None
    return _slab_reply(change)

# ── Sponsors (on the Graphics page) ───────────────────────────────────────────
def _sponsor_reply(action):
    try:
        warning = action()
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    return jsonify({'success': True, 'slots': sponsors.all(), 'warning': warning or ''})

@app.route('/api/sponsors', methods=['GET'])
def list_sponsors():
    return jsonify({'success': True, 'slots': sponsors.all()})

@app.route('/api/sponsors', methods=['POST'])
def save_sponsor_slot():
    """Add a slot, or rename the one with this id."""
    data = request.json or {}
    return _sponsor_reply(lambda: sponsors.save(data.get('name'), str(data.get('id') or '')))

@app.route('/api/sponsors/<slot_id>', methods=['DELETE'])
def delete_sponsor_slot(slot_id):
    return _sponsor_reply(lambda: sponsors.delete(slot_id))

@app.route('/api/sponsors/<slot_id>/logo', methods=['POST', 'DELETE'])
def sponsor_logo(slot_id):
    """The inning slot also needs ?inning=1 to 9, or extra."""
    inning = request.args.get('inning', '')
    if request.method == 'DELETE':
        return _sponsor_reply(lambda: sponsors.clear_logo(slot_id, inning))
    upload = request.files.get('file')
    if not upload:
        return jsonify({'success': False, 'error': 'Choose a picture first'}), 400
    return _sponsor_reply(lambda: sponsors.set_logo(slot_id, upload.read(), inning))

@app.route('/api/headshots')
def headshot_status():
    return jsonify(headshots.status())

@app.route('/api/weather.<fmt>')
def weather_output(fmt):
    fields = weather.fields(setup_state()['first_pitch'])
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('weather', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

@app.route('/api/cbl-lineups')
def cbl_lineups():
    """Today's lineups from the CBL. Returns a draft; nothing is applied to the game."""
    try:
        found = cbl_feed.fetch_lineups(request.args.get('game_id', ''))
        for side in ('away', 'home'):
            team = found[side]
            for p in [*team['lineup'], team['pitcher'], *team['roster']]:
                p['number'] = roster_typed.of(roster_key(team['name']), p['name'], SUPABASE_SEASON).get('number') or p['number']
        return jsonify({'success': True, **found})
    except cbl_feed.FeedError as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/lineup-photo', methods=['POST'])
def lineup_photo():
    """Read a lineup card. Returns a draft; nothing is applied to the game."""
    upload = request.files.get('photo')
    if not upload:
        return jsonify({'success': False, 'error': 'Choose a photo first'}), 400
    team_name = request.form.get('team', '').strip()
    roster = _team_roster(team_name)
    cfg = load_config()
    try:
        draft = read_lineup(upload.read(), upload.mimetype, team_name, request.form.get('opponent', '').strip(),
                            sorted(roster), cfg.get('anthropic_api_key', ''), gemini_key=cfg.get('gemini_api_key', ''),
                            numbers={p['name']: p['number'] for p in roster_players(team_name)} if roster else {})
        return jsonify({'success': True, 'roster_known': bool(roster), **draft})
    except LineupPhotoError as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/gameinfo.<fmt>')
def game_info_output(fmt):
    """Teams, umpires, broadcast crew and team assets for vMix titles."""
    setup = setup_state()
    fields = {}
    for side in ('away', 'home'):
        team = game_state[side]
        brand = get_team_assets(team['name'])
        saved = team_library.find(team['name'])
        fields.update({f'{side}_team': team['name'], f'{side}_abbr': team['abbr'],
                       f'{side}_primary': brand['primary'], f'{side}_secondary': brand['secondary']})
        # File paths, because vMix image fields load from disk
        for kind in ('logo', 'logo_alt', 'background', 'video'):
            asset = first_asset(saved, kind)
            fields[f'{side}_{kind}'] = asset['path'] if asset else (brand['logo'] if kind == 'logo' else '')
    umps = setup['umpires']
    fields.update({'umpire_home': umps['home'], 'umpire_first': umps['first'],
                   'umpire_second': umps['second'], 'umpire_third': umps['third'],
                   'umpires_line': '   '.join(f'{label}: {umps[s]}' for s, label in
                                              zip(UMPIRE_SPOTS, ('HP', '1B', '2B', '3B')) if umps[s])})
    for i, c in enumerate(setup['broadcasters'][:2], 1):
        fields[f'broadcaster{i}_name'] = c['name']
        fields[f'broadcaster{i}_role'] = c['role']
    fields['broadcasters_line'] = ' & '.join(c['name'] for c in setup['broadcasters'][:2] if c['name'])
    fields['game_date'] = game_state['game_date']
    fields['first_pitch'] = weather.clock(weather.first_pitch_time(setup['first_pitch']))
    forecast = weather.fields(setup['first_pitch'])
    for i in range(1, weather.HOURS + 1):
        for k in ('time', 'temp', 'wind', 'icon'):
            fields[f'hour{i}_{k}'] = forecast[f'hour{i}_{k}']
    fields['weather_credit'] = forecast['credit']
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('gameinfo', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

# ============================================================================
# LIVE PLAYER STATS (CBL)
# Fills in each player's daily line from the official box score. The count,
# outs, score, inning and bases are never touched; see live_stats.py.
# ============================================================================
LIVE_INTERVAL = 20
live_status = {'enabled': False, 'game_id': '', 'label': '', 'last_ok': 0, 'error': '',
               'version': 0, 'first_sync': True, 'team_hits': False, 'unmatched': [], 'kept': [],
               'moved': 0, 'turns_then': 0,          # when the box score last changed, and how many had batted here by then
               'now': {}, 'skipped': set()}          # who the CBL has in the game for each side, and which of its changes not to ask about
LIVE_LOST = 75                  # seconds without an answer, so one slow answer isn't called a lost connection
LIVE_FROZEN = 300, 4            # no change for this long while this many batters finished here. Time alone would be any rain delay
_live_wake = threading.Event()
_live_lock = threading.Lock()
_live_thread = None
_live_seen = None
_live_followed = set()          # (side, name) of everyone whose line is the CBL's

def turns_done():
    """How many at-bats have been finished here, by both teams."""
    return sum(p.get('turns') or 0 for side in ('away', 'home') for p in game_state[side]['lineup'] + game_state[side].get('substituted_players', []))

def live_state():
    """off, waiting (for its first box score), live, lost (no answer) or frozen (it answers, but the game has moved on without it)."""
    now = time.time()
    if not live_status['enabled']:
        return 'off'
    if not live_status['last_ok']:
        return 'waiting'
    if now - live_status['last_ok'] > LIVE_LOST:
        return 'lost'
    long, batters = LIVE_FROZEN
    return 'frozen' if now - live_status['moved'] >= long and turns_done() - live_status['turns_then'] >= batters else 'live'

def live_public_status():
    out = {k: live_status[k] for k in ('enabled', 'game_id', 'label', 'error', 'team_hits', 'unmatched', 'kept')}
    out['age'] = round(time.time() - live_status['last_ok']) if live_status['last_ok'] else None
    out['state'], out['still'] = live_state(), round((time.time() - live_status['moved']) / 60) if live_status['moved'] else 0
    out['changes'] = safely('The CBL changes', cbl_changes, [])
    out['locked'] = [{'side': side, 'kind': kind, 'index': i, 'name': p.get('name', '')}
                     for side in ('away', 'home') for kind in ('lineup', 'pitchers')
                     for i, p in enumerate(game_state[side][kind]) if p.get('stats_locked')]
    return out

def live_disconnect():
    live_status.update(enabled=False, game_id='', label='', last_ok=0, error='', unmatched=[], kept=[], now={}, skipped=set())

NOTHING = ('pa', 'ab', 'r', 'h', '2b', '3b', 'hr', 'rbi', 'bb', 'sb', 'hbp', 'k', 'sac', 'outs', 'er')       # a line for someone with none

def up_so_far():
    team = batting_team()
    return team['lineup'] + team.get('substituted_players', [])

def trips_scored():
    """How many at-bats the team batting has finished, going by what was scored here: each is a run, an out, left on, or on base now.
    The runners extra innings start with didn't bat."""
    team = batting_team()
    return (team['score']['R'] + 3 * (game_state['inning'] - 1) + game_state['outs'] + (team.get('lob') or 0)
            + sum(1 for runner in game_state['bases'].values() if runner) - (team.get('placed') or 0))

def as_known(now):
    """A side as the CBL has it, by plain name, to hold against the one here."""
    people = {}
    for p in now['people']:
        name, twice = plain(p['name']), people.get(plain(p['name']), {})
        people[name] = {**p, 'number': p['number'] or twice.get('number', ''), **{k: p[k] or twice.get(k, False) for k in ('played', 'pitched')}}
    return {'people': people, 'lineup': [plain(p['name']) for p in now['lineup']], 'positions': [p['position'] for p in now['lineup']], 'pitcher': plain(now['pitcher'])}

def cbl_name(player, people):
    """How the CBL has someone who is in the game here, as a plain name. '' if it can't tell."""
    name = plain(player.get('name'))
    return name if name in people else plain((find_line(player, list(people.values())) or {}).get('name')) if name else ''

def cbl_changes():
    """Changes the CBL has that aren't in here yet, pitchers first and then each side from whoever is up: [{side, spot, name, number, position, out, never, text}].
    The spot is 'P' or a place in the order from 0. never: the CBL never had the one in here, as with a late scratch or a wrong name it has put right.
    It says nothing about a name the CBL doesn't know, or where its player has been in here already, as then the scorer is the one ahead."""
    found = []
    if not live_status['enabled'] or game_state.get('game_final'):
        return found
    for side, now in live_status['now'].items():
        team, people, order_now = game_state[side], now['people'], now['lineup']
        arms, at = [cbl_name(p, people) for p in team['pitchers']], team['current_pitcher_index']
        if arms and arms[at] and now['pitcher'] not in ('', *arms):
            found.append((side, 'P', now['pitcher'], team['pitchers'][at], not people[arms[at]]['pitched']))
        order = [cbl_name(p, people) for p in team['lineup']]
        been = {*order, *(cbl_name(p, people) for p in team.get('substituted_players', []))}
        for spot in ((team['current_batter_index'] + n) % 9 for n in range(len(order_now))):
            new, old = order_now[spot], order[spot] if spot < len(order) else ''
            if new and old and new not in been and old not in order_now:
                found.append((side, spot, new, team['lineup'][spot], not people[old]['played']))
    return [cbl_change(*c) for c in sorted(found, key=lambda c: c[1] != 'P') if c[:3] not in live_status['skipped']]

def cbl_change(side, spot, name, old, never):
    now, team = live_status['now'][side], game_state[side]
    p, typed = now['people'][name], typed_about(team['name'])
    numbers = {plain(n): v for n, v in jersey_numbers(team['name'], wait=0).items()}
    who = {'name': p['name'], 'number': (typed.get(cbl_feed.match_name(p['name'], typed)) or {}).get('number') or p['number'] or str(numbers.get(name, ''))}
    does, leaving = 'pitching' if spot == 'P' else f'batting {ordinal(spot + 1)}', last_name(old['name'])
    text = (f"{number_name(who)} is {does}, not {leaving}" if never else f"{number_name(who)} is pitching for {leaving}" if spot == 'P'
            else f"{number_name(who)} is in for {leaving}, {does}")
    return {'side': side, 'spot': spot, **who, 'position': '' if spot == 'P' else now['positions'][spot].upper(), 'out': old['name'], 'never': never, 'text': f'CBL: {text}'}

@app.route('/api/live/bring-in', methods=['POST'])
def bring_in():
    """Put in a change the CBL has. With skip, stop asking about it."""
    data = request.json or {}
    change = next((c for c in cbl_changes() if all(c[k] == data.get(k) for k in ('side', 'spot', 'name'))), None)
    if not change:
        raise NotRight('That change is not waiting any more')
    side, spot = change['side'], change['spot']
    if data.get('skip'):
        live_status['skipped'].add((side, spot, plain(change['name'])))
        return jsonify({'success': True, 'note': 'Skipped. You can still type it in on the Controls tab'})
    save_state_to_history()
    team, who, arm = game_state[side], {k: change[k] for k in ('name', 'number')}, spot == 'P'
    old = team['pitchers'][team['current_pitcher_index']] if arm else team['lineup'][spot]
    if change['never']:
        who |= {} if arm else {'position': change['position'] or old.get('position', '')}
        kept = setup_state().get('starters') or {}
        row = (kept.get('pitchers') or {}).get(side) if arm else (kept.get(side) or [None] * 9)[spot]
        if row and row['name'] == old['name']:
            row.update(who)                         # so they aren't shown as having started
        name_pitcher(old, who['name']) if arm else name_player(team, old, who['name'])
        old.update(who)
    elif arm:
        new_pitcher_in(team, who, midway=False)
        if team is fielding_team() and not game_state.get('batter_done'):
            # Nearly every change is between batters, so with a count on already, those pitches were the new pitcher's
            balls, strikes = game_state['balls'], game_state['strikes']
            for key, n in (('balls', balls), ('strikes', strikes), ('pitch_count', balls + strikes)):
                n = min(n, old.get(key) or 0)
                old[key], team['pitchers'][-1][key] = (old.get(key) or 0) - n, n
    else:
        new_batter_in(team, spot, who, change['position'], midway=False)
    _live_wake.set()
    return jsonify({'success': True, 'note': f"Now {'pitching' if arm else f'batting {ordinal(spot + 1)}'} for {team['name']}: {number_name(who)}"})

def live_apply(box, force=False):
    """Merge a parsed box score into both teams."""
    global _live_seen
    fingerprint = json.dumps(box, sort_keys=True)
    changed = fingerprint != _live_seen
    if changed:
        _live_seen = fingerprint
        live_status['version'] += 1
    quiet = live_status['first_sync']      # joining mid-game must not replay old milestones
    in_step = trips_scored() - sum(p.get('plate_appearances') or 0 for p in up_so_far()) == 0       # every at-bat so far was scored here
    half = 'top' if game_state['top_inning'] else 'bottom'
    live_status['now'] = {side: as_known(box[side]['now']) for side in ('away', 'home') if box[side].get('now')}
    unmatched, kept = [], []
    for side in ('away', 'home'):
        team, lines = game_state[side], box[side]
        used, dropped, now = [], 0, live_status['now'].get(side) or {'people': {}, 'lineup': [], 'pitcher': ''}
        def done(p, role, still_in):
            """Out of the game here and for the CBL, so its line is the whole of it, even one that says they did nothing."""
            name = cbl_name(p, now['people'])
            return bool(any(still_in) and name and now['people'][name][role] and name not in still_in)
        # The batter at the plate, unless already scored, and the two after, in case the scoring here is behind
        at = team['current_batter_index'] + bool(team is batting_team() and game_state.get('batter_done'))
        coming_up = [team['lineup'][(at + n) % 9] for n in range(3)] if len(team['lineup']) == 9 else []
        for p, line in own_lines(team['lineup'] + team.get('substituted_players', []), lines['batters']):
            gone = any(p is s for s in team.get('substituted_players', [])) and done(p, 'played', now['lineup'])
            line = line or (dict.fromkeys(NOTHING, 0) if gone and p.get('plate_appearances') else None)
            if not line:
                continue
            used.append(id(line))
            hits, trips = p.get('hits') or 0, p.get('plate_appearances') or 0
            gained = merge_batter(p, line, live_status['version'], game_state['inning'], half, force, done=gone)
            (_live_followed.discard if gained is None else _live_followed.add)((side, p['name']))
            scoring.follow(p)
            if gained is not None:
                dropped += max(0, hits - p['hits'])
                if quiet and not in_step:
                    p['turns'] = max(p.get('turns', 0), p['plate_appearances'])
                elif p['plate_appearances'] > trips and p['plate_appearances'] > p.get('turns', 0) and any(p is b for b in coming_up):
                    p['cbl_posted'] = True
                if gained.get('sb') and (in_step or not quiet):
                    p['cbl_steal'] = True
            if gained is None:
                kept.append(p['name'])
            elif gained and not quiet:
                check_milestones_for_player(p, **{f'delta_{k}': v for k, v in gained.items()})
        for p, line in own_lines(team['pitchers'], lines['pitchers']):
            gone = p is not team['pitchers'][team['current_pitcher_index']] and done(p, 'pitched', [now['pitcher']])
            line = line or (dict.fromkeys(NOTHING, 0) if gone and p.get('pitch_count') else None)
            if not line:
                continue
            used.append(id(line))
            strikeouts = merge_pitcher(p, line, live_status['version'], force, done=gone)
            (_live_followed.discard if strikeouts is None else _live_followed.add)((side, p['name']))
            if strikeouts is None:
                kept.append(p['name'])
            elif strikeouts and not quiet:
                check_pitcher_milestones(p, delta_k=strikeouts)
        unmatched += [f"{l['name']} ({team['abbr']})" for l in lines['batters'] + lines['pitchers']
                      if id(l) not in used]
        if live_status['team_hits']:
            # A hit scored here that the CBL ruled an error comes off the team's total too
            team['score']['H'] = max(team['score']['H'] - dropped, sum(l['h'] for l in lines['batters']))
    live_status.update(first_sync=False, unmatched=sorted(set(unmatched)), kept=sorted(set(kept)))
    if changed:
        live_status.update(moved=time.time(), turns_then=turns_done())

def live_sync(force=False):
    """Fetch and apply once. Problems are shown to the operator, never raised."""
    game_id = live_status['game_id']
    if not game_id:
        return
    with _live_lock:
        try:
            box, made_up = None if game_id == practice.FEED else cbl_feed.fetch_box_score(game_id), 0
            with changing_game():
                if live_status['game_id'] != game_id:
                    return                 # switched or disconnected while waiting
                if box is None:
                    practice.substitute(game_state)
                    box, made_up = practice.box_score(game_state)
                live_apply(box, force)
                if made_up:
                    del game_state['practice']['waiting'][:made_up]
            live_status.update(last_ok=time.time(), error='')
            autosave()
        except cbl_feed.FeedError as e:
            live_status['error'] = str(e)
        except Exception as e:
            print(f'[Live] {type(e).__name__}: {e}')
            live_status['error'] = 'The CBL box score could not be read'

def start_live(game_id, label=''):
    """Follow a CBL game's box score."""
    global _live_thread, _live_seen
    _live_seen = None
    _live_followed.clear()
    live_status.update(enabled=True, game_id=str(game_id), label=str(label or ''),
                       last_ok=0, error='', first_sync=True, unmatched=[], kept=[], now={}, skipped=set())
    if _live_thread is None:
        _live_thread = threading.Thread(target=_live_loop, daemon=True)
        _live_thread.start()
    _live_wake.set()

def _live_loop():
    while True:
        if live_status['enabled']:
            live_sync()
            _live_wake.wait(LIVE_INTERVAL)
        else:
            _live_wake.wait()
        _live_wake.clear()

@app.route('/api/live/games')
def live_games():
    try:
        return jsonify({'success': True, 'games': cbl_feed.list_games(SUPABASE_SEASON),
                        'my_team': setting(load_config(), 'team_name')})
    except cbl_feed.FeedError as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/live/connect', methods=['POST'])
def live_connect():
    data = request.json or {}
    if not data.get('game_id'):
        return jsonify({'success': False, 'error': 'Choose a game'}), 400
    if is_practice():
        return jsonify({'success': False, 'error': 'End the practice game first'})
    start_live(data['game_id'], data.get('label'))
    live_status['team_hits'] = True     # with no hit buttons pressed, only the CBL knows the total
    return jsonify({'success': True, 'live': live_public_status()})

@app.route('/api/live/disconnect', methods=['POST'])
def live_disconnect_endpoint():
    live_disconnect()
    return jsonify({'success': True})

@app.route('/api/live/options', methods=['POST'])
def live_options():
    live_status['team_hits'] = bool((request.json or {}).get('team_hits'))
    return jsonify({'success': True})

@app.route('/api/live/sync', methods=['POST'])
def live_sync_endpoint():
    """Sync now. With force, the box score replaces every manual entry."""
    force = bool((request.json or {}).get('force'))
    if force:
        save_state_to_history()
    live_sync(force)
    return jsonify({'success': not live_status['error'], 'error': live_status['error']})

@app.route('/api/live/unlock', methods=['POST'])
def live_unlock():
    data = request.json or {}
    if data.get('side') not in ('away', 'home') or data.get('kind') not in ('lineup', 'pitchers'):
        return jsonify({'success': False, 'error': 'Unknown player'}), 400
    players = game_state[data['side']][data['kind']]
    index = data.get('index')
    if not isinstance(index, int) or not 0 <= index < len(players):
        return jsonify({'success': False, 'error': 'Unknown player'}), 400
    players[index].pop('stats_locked', None)
    _live_wake.set()
    return jsonify({'success': True})

# ============================================================================
# PRACTICE GAMES
# A rehearsal with real rosters. The game that was on screen is set aside and comes
# back afterwards, and nothing from the practice is written to disk as a game.
# ============================================================================
_set_aside = None

def practice_turn(half_over=False):
    """In a practice game, make up what the batter who is finishing did."""
    if not is_practice():
        return
    label = batter_label()
    in_play = bool(game_state.get('batter_done') and (game_state.get('last_play') or {}).get('result') == 'IN_PLAY')
    practice.finish_turn(game_state, next((b for b, runner in game_state['bases'].items() if runner == label), ''),
                         needs_result=in_play or not (game_state.get('batter_done') or half_over and game_state.get('batter_leads_off')),
                         in_play=in_play, half_over=half_over)

def practice_side(entry, name):
    """A side for the practice game: the lineup typed in Game setup, or one picked from the CBL roster. Also its bullpen, and a hitter on the bench."""
    roster = _team_roster(name)
    typed, hitters = [b for b in entry.get('lineup') or [] if b.get('name')], team_entries(name, 'batting')
    lineup = typed if len(typed) >= 9 else practice.pick_lineup(hitters)
    arms = [e for e in team_entries(name, 'pitching') if e['fullName'] in roster]
    starters = sorted(arms, key=lambda e: -(e.get('season_gs') or 0))[:4]
    starter = (entry.get('pitcher') or {}).get('name') or (random.choice(starters)['fullName'] if starters else '')
    if len(lineup) < 9 or not starter:
        raise ValueError(f'The CBL roster for {name} could not be read. Type that lineup in, or try again in a minute')
    numbers = {p['name']: p['number'] for p in roster_players(name)}
    number = lambda p: str(p.get('number') or numbers.get(p['name'], ''))
    known = next((t for t in CBL_TEAM_NAMES.values() if t[0] == name), ('', ''))
    bullpen = [e['fullName'] for e in sorted(arms, key=lambda e: (e.get('season_gs') or 0, -(e.get('season_games') or 0)))
               if plain(e['fullName']) != plain(starter)]
    playing = {plain(b['name']) for b in lineup[:9]} | {plain(starter)}
    spare = max((e for e in hitters if e['fullName'] in roster and plain(e['fullName']) not in playing and e.get('position') != 'P'), key=lambda e: e.get('season_ab') or 0, default=None)
    bat = {'name': spare['fullName'], 'number': numbers.get(spare['fullName'], '')} if spare else None
    return {'name': name, 'abbr': entry.get('abbr') or known[1], 'look': entry.get('look') or '',
            'lineup': [{**b, 'number': number(b)} for b in lineup[:9]],
            'pitcher': {'name': starter, 'number': number({**(entry.get('pitcher') or {}), 'name': starter})}}, [(n, numbers.get(n, '')) for n in bullpen[:3]], bat

@app.route('/api/practice/start', methods=['POST'])
def start_practice():
    """Start a practice game at first pitch or a later inning, with everything before it made up."""
    global _set_aside
    data = request.json or {}
    if _game_started() and not game_state.get('game_final') and not is_practice():
        return jsonify({'success': False, 'error': 'A game is under way. Finish it before you practise'})
    inning = data.get('inning') if data.get('inning') in (1, 5, 9) else 1
    try:
        home = ((data.get('home') or {}).get('name') or setting(load_config(), 'team_name')).strip()
        away = ((data.get('away') or {}).get('name') or '').strip()
        if not away:
            away = random.choice([name for name, _ in CBL_TEAM_NAMES.values() if name != home])
        sides, bullpens, bats = {}, {}, {}
        for side, name in (('away', away), ('home', home)):
            sides[side], bullpens[side], bats[side] = practice_side(data.get(side) or {}, name)
        game = {**data, **sides}
        error = setup_error(game)
        if error:
            raise ValueError(error)
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)})

    end_practice()
    autosave()
    _set_aside = {'game': copy.deepcopy(game_state), 'live': {k: live_status[k] for k in ('enabled', 'game_id', 'label', 'team_hits')},
                  'stars': slabs.stars(), 'warming': slabs.warming(), 'decisions': slabs.decisions(), 'innings_done': slabs.innings_done(),
                  'loaded': slabs.loaded()}
    restore_game({'game_id': 'practice', 'game_date': datetime.now().strftime('%Y-%m-%d'), 'practice': {'waiting': []},
                  **{side: {**copy.deepcopy(NEW_GAME[side]), 'lineup': init_lineup()} for side in ('away', 'home')}})
    clear_for_practice()
    apply_setup(game)
    for side in ('away', 'home'):
        for p in game_state[side]['lineup']:
            hydrate_player(p)
    setup_state()['starters'] = {**{side: _current_lineup(side) for side in ('away', 'home')},
                                 'pitchers': {side: _current_pitcher(side) for side in ('away', 'home')}}

    def relieve(side):
        if bullpens[side]:
            name, number = bullpens[side].pop(0)
            p = {**init_pitcher(), 'name': name, 'number': number}
            hydrate_pitcher(p)
            game_state[side]['pitchers'].append(p)
            game_state[side]['current_pitcher_index'] = len(game_state[side]['pitchers']) - 1
            note_lead()
    note_lead()
    practice.play_innings(game_state, inning, relieve, note_lead)
    practice.mark(game_state)
    game_state['practice']['bench'] = {side: {'arm': dict(zip(('name', 'number'), bullpens[side][0])) if bullpens[side] else None, 'bat': bats[side]} for side in bullpens}
    playing = {_norm_team_id(game[side]['name']) for side in ('away', 'home')}
    game_state['practice']['others'] = {'seed': random.randrange(10 ** 6), 'began': time.time(), 'teams': [n for n, _ in CBL_TEAM_NAMES.values() if _norm_team_id(n) not in playing]}
    start_live(practice.FEED, 'a practice game')
    live_status['team_hits'] = True
    return jsonify({'success': True})

def clear_for_practice():
    """Take every graphic off and forget tonight's picks, so nothing carries over between practice and a real game."""
    slabs.on_air.clear()
    running_order.restart()
    slabs.stars({}), slabs.warming({}), slabs.decisions({})
    slabs.innings_done(clear=True)

def end_practice():
    """Put the game that was set aside back on screen."""
    global _set_aside
    if not is_practice():
        return
    saved, _set_aside = _set_aside, None
    clear_for_practice()
    restore_game(saved['game'])
    for k in ('stars', 'warming', 'decisions', 'loaded'):
        getattr(slabs, k)(saved[k])
    for inning in saved['innings_done']:
        slabs.innings_done(inning)
    if saved['live']['enabled']:
        start_live(saved['live']['game_id'], saved['live']['label'])
    live_status['team_hits'] = bool(saved['live']['team_hits'])

@app.route('/api/practice/end', methods=['POST'])
def end_practice_endpoint():
    end_practice()
    return jsonify({'success': True})

# ── Game day page ─────────────────────────────────────────────────────────────
# Checks before first pitch, the highlight log, time on screen for sponsors, the playoffs, and backups.
@app.route('/gameday')
def gameday_page():
    return html_page('gameday.html')

@app.before_request
def before_highlight():
    if request.method == 'POST':
        with contextlib.suppress(Exception):            # the log can miss a play, but it can't stop one
            this_request.began = _play_mark()

def _play_mark():
    """What the highlight log compares, before and after each press."""
    teams = [game_state[s] for s in ('away', 'home')]
    return {'half': [game_state['inning'], game_state['top_inning']], 'runs': {s: game_state[s]['score']['R'] for s in ('away', 'home')},
            'played': sum(p.get('pitch_count') or 0 for t in teams for p in t['pitchers']) + sum(p.get('plate_appearances') or 0 for t in teams for p in t['lineup']),
            'rbi': {f'{s}|{p["name"]}': p.get('rbi') or 0 for s in ('away', 'home') for p in game_state[s]['lineup'] if p.get('name')},
            'hr': (game_state.get('last_homerun') or {}).get('at') or 0, 'k': (game_state.get('last_strikeout') or {}).get('at') or 0,
            'bases': dict(game_state['bases']), 'game': game_state.get('game_id')}

def short_names():
    return {s: split_team(game_state[s]['name'])[1] or game_state[s]['name'] for s in ('away', 'home')}

def score_words():
    return ', '.join(f"{name} {game_state[s]['score']['R']}" for s, name in short_names().items())

def log_highlight(kind, text):
    game_state.setdefault('highlights', []).append({'id': uuid.uuid4().hex[:8], 'at': time.time(), 'kind': kind, 'text': text})

@app.after_request
def log_highlights(reply):
    if this_request.get('began') and reply.status_code < 400:
        try:
            log_play(this_request.began)
        except Exception as e:
            print(f'[Highlights] {type(e).__name__}: {e}')
    return reply

def log_runs(was, now):
    """Keep who brought in each run, for the scoring summary."""
    press, data = request.path.removeprefix('/api/'), request.get_json(silent=True)
    data, log = data if isinstance(data, dict) else {}, game_state.setdefault('scoring', [])
    side, _ = current_batter()
    team = game_state[side]
    batter = team['lineup'][team['current_batter_index']]
    if press in RESULTS and not is_held(batter):
        scoring.follow(batter)
    for s, runs in now['runs'].items():
        more = runs - was['runs'][s]
        if more < 0:
            scoring.take_off(log, s, -more, now['runs'])
        if more <= 0:
            continue
        note = functools.partial(scoring.add, log, s, game_state['inning'], s == 'away', more, now['runs'])
        label = was['bases']['third'] if press == 'advance-all-runners' else was['bases'].get(str(data.get('from'))) if press == 'move-runner' else ''
        last = game_state.get('last_play')
        on_play = press == 'move-runner' and data.get('rbi') is not False and not data.get('is_steal') and not (game_state['balls'] or game_state['strikes'])
        if s == side and last and (press in PITCHES | RESULTS or on_play):
            p = team['lineup'][last['batter']]
            over = p is not batter or not (game_state.get('batter_done') or game_state['outs'] > 2)       # the next batter is up already
            note(batter=p.get('name') or short_names()[s], turn=(p.get('turns') or 0) - over, result='SF' if press == 'sac-fly' else last['result'])
        elif label:
            note(runner=(find_runner(team, label) or {}).get('name') or ('' if label == 'Runner' else label), how='steal' if data.get('is_steal') else 'scores')
        else:
            note(how='manual')

def log_play(was):
    """Log each inning's first pitch, and every run, home run and strikeout. It is kept in the game, so Undo takes a play back out."""
    if not setup_state()['complete'] or request.path.startswith(('/api/undo', '/api/resume', '/api/load-game', '/api/reset', '/api/practice')):
        return
    now, log = _play_mark(), game_state.setdefault('highlights', [])
    if now['game'] != was['game']:
        return
    if _stream['start'] and 'stream_start' not in game_state and time.time() - _stream['start'] < 12 * 3600:
        game_state['stream_start'] = _stream['start']
    names, score, add = short_names(), score_words(), log_highlight
    half = f"{'Top' if now['half'][1] else 'Bottom'} {ordinal(now['half'][0])}"
    if now['played'] > was['played'] and was['half'] == now['half'] and not any(e['kind'] == 'inning' and e['text'] == half for e in log):
        add('inning', half)
    log_runs(was, now)
    more = {s: now['runs'][s] - was['runs'][s] for s in names}
    if now['hr'] > was['hr']:
        hr = game_state['last_homerun']
        add('hr', f"{split_name(hr['batter_name'])[1] or names[hr['team']]} {hr['type'].lower()}. {score}")
        more[hr['team']] = 0
    for side, runs in more.items():
        if runs > 0:
            drove = [split_name(k.partition('|')[2])[1] for k, n in now['rbi'].items() if k.startswith(side) and n > was['rbi'].get(k, 0)]
            add('run', f"{drove[0]} drives in {runs}. {score}" if len(drove) == 1 else f"{names[side]} score{f' {runs}' if runs > 1 else ''}. {score}")
    if now['k'] > was['k']:
        k = game_state['last_strikeout']
        add('k', f"{split_name(k['name'])[1] or names[k['side']]} strikeout, {ordinal(k['count'])} of the game" if k.get('count') else 'Strikeout')

HIGHLIGHT_KINDS = ('inning', 'hr', 'run', 'k', 'final', 'mark')
HIGHLIGHT_LEAD = 15             # seconds a play starts before it is pressed

@app.route('/api/highlights')
def highlights_state():
    lead = request.args.get('lead', HIGHLIGHT_LEAD, type=int)
    lead = min(max(lead, 0), 120)
    kinds = [k for k in request.args.get('kinds', 'inning,hr,run,final,mark').split(',') if k in HIGHLIGHT_KINDS]
    log, start = game_state.get('highlights') or [], game_state.get('stream_start') or 0
    return jsonify({'entries': highlights.times(log, start, lead), 'chapters': highlights.chapters(log, start, lead, kinds),
                    'start': datetime.fromtimestamp(start).strftime('%H:%M:%S') if start else '', 'streaming': _stream['on'], 'practice': is_practice(),
                    'game': ' at '.join(game_state[s]['name'] for s in ('away', 'home')) if setup_state()['complete'] else ''})

@app.route('/api/highlights/mark', methods=['GET', 'POST'])
def mark_highlight():
    """A Stream Deck button for anything the log can't see, such as a diving catch. GET, so a plain web address works."""
    text = ' '.join(str((request.get_json(silent=True) or {}).get('text') or request.args.get('text') or '').split())[:80]
    half = f"{'Top' if game_state['top_inning'] else 'Bottom'} {ordinal(game_state['inning'])}"
    entry = {'id': uuid.uuid4().hex[:8], 'at': time.time(), 'kind': 'mark', 'text': text or f'Highlight, {half}'}
    for state in (game_state, *undo_history):               # Undo is for the scoring, not for this
        state.setdefault('highlights', []).append(dict(entry))
    autosave()
    return jsonify({'success': True})

@app.route('/api/highlights/edit', methods=['POST'])
def edit_highlight():
    """Reword or remove one, or set when the stream started."""
    data = request.json or {}
    def edit():
        if data.get('do') == 'start':
            if not data.get('time'):
                return stream_started(time.time())
            m = re.fullmatch(r'(\d{1,2}):(\d{2})(?::(\d{2}))?', str(data['time']).strip())
            if not m or int(m[1]) > 23 or int(m[2]) > 59 or int(m[3] or 0) > 59:
                raise ValueError('Type the time as 18:45 or 18:45:30')
            at = datetime.now().replace(hour=int(m[1]), minute=int(m[2]), second=int(m[3] or 0), microsecond=0)
            return stream_started((at - timedelta(days=at > datetime.now())).timestamp())
        if data.get('do') not in ('text', 'delete') or not any(e['id'] == data.get('id') for e in game_state.get('highlights') or []):
            raise ValueError('That one is gone already')
        text = ' '.join(str(data.get('text') or '').split())[:80]
        for state in (game_state, *undo_history):
            if data['do'] == 'delete':
                state['highlights'] = [e for e in state.get('highlights') or [] if e['id'] != data['id']]
            else:
                state['highlights'] = [{**e, 'text': text or e['text']} if e['id'] == data['id'] else e for e in state.get('highlights') or []]
    return _slab_reply(edit)

# ── Commercial breaks ─────────────────────────────────────────────────────────
ad_breaks = ads.Ads(BESIDE)
ad_link = {'lists': [], 'error': '', 'loaded': None, 'now': None, 'seen': 0, 'try_at': 0, 'asked': False}      # loaded is (game, break, ads) as last put in vMix

def ad_game():
    return {'id': game_state['game_id'], 'day': str(game_state.get('game_date') or league.game_day())[:10], 'away': game_state['away']['name'], 'home': game_state['home']['name'], 'practice': is_practice()}

def last_break():
    """After the top of the last inning, unless the game goes to extras."""
    return ads.number(regulation(), True)

def next_break():
    """The break that is on, or the one coming up."""
    if game_state.get('game_final'):
        return ads.POST
    half = half_over()
    if not half and not _game_started():
        return ads.PRE
    return ads.slots(ad_breaks.data['skip'], ads.number(*(half or (game_state['inning'], game_state['top_inning']))), last_break())[0]

def all_reads():
    """{break: [what is read coming out of it]}, with 0 for before the first pitch. An inning's sponsor is read at the start of the
    inning with its bumper, so the 2nd inning's comes out of Bot 1."""
    logos, out = next((s['innings'] for s in sponsors.all() if 'innings' in s), {}), {}
    for inning in range(1, max(9, game_state['inning']) + 2):
        key = str(inning) if inning < 10 else 'extra'
        if logos.get(key):
            words = ad_breaks.data['words'].get(key) or {}
            out.setdefault((inning - 1) * 2, []).append({'inning': inning, 'name': words.get('name') or f'{ordinal(inning)} inning sponsor', 'words': words.get('words', ''), 'logo': web_picture(logos[key])})
    for r in ad_breaks.data['reads']:
        if r['name'] or r['words']:
            out.setdefault(r['n'], []).append({'inning': 0, 'name': r['name'] or 'Ad read', 'words': r['words'], 'logo': ''})
    return out

def ad_reads():
    """{break: seconds it ends early}, to leave time for what is read coming out of it. The pre-show isn't followed by one."""
    return {n: ad_breaks.data['read'] * len(reads) for n, reads in all_reads().items() if n and ad_breaks.data['read']}

def reads_now():
    """(what the announcers have to read, whether it is time for it) for their screen."""
    g = game_state
    if g.get('game_final') or not setup_state()['complete']:
        return [], False
    half, reads, done = half_over(), all_reads(), slabs.innings_done()
    n = ads.number(*half) if half else ads.number(g['inning'], g['top_inning']) - 1
    start = (g.get('last_half') or {}).get('next', 0)
    # The words stay up until the first batter is done. Nobody has reached base until then, so they are in nobody's way
    fresh = bool(half) or not (g['outs'] or g.get('batter_done') or any(r and r != g.get('placed') for r in g['bases'].values()) or batting_team()['current_batter_index'] != start)
    inning = n // 2 + 1
    missed = [r for r in reads.get((inning - 1) * 2, []) if r['inning'] and inning not in done]
    if fresh:
        return reads.get(n, []) + (missed if n % 2 else []), True
    if any(live and is_inning_bumper(live['slab']) for live in map(slabs.live, tuple(slabs.on_air))):
        return [r for r in reads.get((inning - 1) * 2, []) if r['inning']], True
    return missed, False

def break_left():
    """None if the ads aren't on air, or {'more': ads after this one, 'seconds': until they all end}, which is None if a video's length isn't known."""
    now = ad_link['now']
    if not now or not now['on_air'] or not now['name']:
        return None
    left = now['seconds'] - now['position'] - (time.time() - ad_link['seen'] if now['running'] else 0)
    after = [ad_breaks.length(p) for p in now['paths'][now['index']:]]
    return {'seconds': round(max(0, left) + sum(after), 1) if all(after) else None, 'more': len(after)}

@app.route('/api/ad-reads', methods=['GET', 'POST'])
def change_ad_reads():
    if request.method == 'POST':
        return _slab_reply(lambda: ad_breaks.read(request.json or {}))
    logos = next((s['innings'] for s in sponsors.all() if 'innings' in s), {})
    label = lambda n: 'Before the first pitch' if not n else f"{'Bottom' if n % 2 else 'Top'} of the {ordinal(n // 2 + 1)}"
    return jsonify({'innings': [{'inning': k, 'label': 'Extra innings' if k == 'extra' else label((int(k) - 1) * 2), 'logo': web_picture(v), **{'name': '', 'words': '', **(ad_breaks.data['words'].get(k) or {})}}
                                for k, v in logos.items() if v],
                    'reads': ad_breaks.data['reads'], 'when': [label(n) for n in range(ads.NINTH + 1)]})

def ad_plan():
    game, n = ad_game(), next_break()
    plays = ad_breaks.plays(game['id'])
    # Once this break's ads have started it stays as it was, and the plan is for the ones after it
    begun = any(p['break'] == n for p in plays) or ad_breaks.busy()
    ready = ad_breaks.ready(game['day'])
    d = ad_breaks.data
    # Whoever was on in the top of the inning sits out the bottom
    tops = {p['break'] for p in plays} | ({n} if begun else set())
    top = ads.before(n + begun, [x for x in tops if (x + 1) // 2 == game_state['inning']])
    reads = ad_reads()
    near = {ads.advertiser(p) for p in plays if p['break'] == top and p['sponsor']}
    coming, short, extra = ads.plan(ready, [p['name'] for p in plays if p['full']], n + begun, d['longest'], ad_breaks.edits(game['id']), d['skip'], d['pre'], near, reads, last_break())
    who = {a['name']: a['sponsor'] for a in ready}
    again, last = {}, {x.lower() for x in near}
    for x, names in coming.items():
        beside = {who[y].lower() for y in coming.get(ads.before(x, coming), [])} or (last if x == n + begun else set())
        again[x] = sorted({who[y] for y in names if who.get(y) and who[y].lower() in beside})
    return {'game': game, 'n': n, 'begun': begun, 'coming': coming, 'again': again, 'reads': reads, 'short': short, 'extra': extra, 'plays': plays, 'ready': ready}

def _vmix_ask(function='', **values):
    query = '&'.join(f"{k}={quote(str(v), safe='')}" for k, v in {'Function': function, **values}.items()) if function else ''
    reply = http_requests.get(f"http://{vmix_config['host']}:{vmix_config['port']}/api/" + (f'?{query}' if query else ''), timeout=3)
    if not reply.ok:
        raise ValueError(f'vMix answered with error {reply.status_code}' + (f' to {function}' if function else ''))
    return reply.text

# ── Ad breaks in OBS ──
# OBS has no List, so the scoreboard plays the ads itself on /ads, a Browser source in a scene of its own. The page says what it is doing
# in the same terms as a vMix List, so the plan, the countdown and the report don't know the difference.
ad_page = {'list': {'key': '', 'names': []}, 'id': '', 'at': 0, 'on_air': False, 'key': '', 'bad': []}
_ad_page_lock = threading.Lock()

def uses_obs():
    return vmix_config['program'] == 'obs'

def ad_page_open():
    return time.time() - ad_page['at'] < 5

@app.route('/ads')
def ads_page():
    return html_page('ads.html')

@app.route('/ads/video/<path:name>')
def ad_video(name):
    if name not in {a['name'] for a in ad_breaks.all() if not a['missing']}:
        return jsonify({'error': 'Not found'}), 404
    return send_file(os.path.join(ad_breaks.folder, name), mimetype='video/mp4' if name.lower().endswith(('.mp4', '.mov', '.m4v')) else None, conditional=True, max_age=0)

@app.route('/api/ads/page')
def ads_page_says():
    """What the ads page in OBS is doing, in reply to which it hears what to play next."""
    if not uses_obs():
        return jsonify({'list': {'key': '', 'names': []}})
    said, now = request.args, time.time()
    with _ad_page_lock:
        up = said.get('on_air') == '1'
        # Two scenes may each have the page. The one on air is the one that counts
        if said.get('id') == ad_page['id'] or not ad_page_open() or up and not ad_page['on_air']:
            known = {a['name'] for a in ad_breaks.all()}
            listed = lambda key: [x for x in json.loads(said.get(key) or '[]') if x in known]
            try:
                names, bad, index = listed('names'), listed('bad'), int(said.get('index') or 0)
                there = {'items': names, 'paths': [os.path.join(ad_breaks.folder, x) for x in names], 'index': index, 'name': names[index - 1] if 0 < index <= len(names) else '',
                         'running': said.get('running') == '1', 'on_air': up, 'position': float(said.get('position') or 0), 'seconds': float(said.get('seconds') or 0)}
            except (ValueError, TypeError):
                return jsonify({'error': 'Not understood'}), 400
            ad_page.update(id=said.get('id'), at=now, on_air=up, key=said.get('key', ''), bad=bad)
            ad_link.update(now=there, seen=now)
            ad_breaks.watch(there, ad_game(), next_break())
        return jsonify({'list': ad_page['list']})

def obs_list():
    """(no Lists, what the ads page is doing), like read_vmix. Says so when the page isn't open."""
    if not ad_page_open():
        with _ad_page_lock:
            ad_breaks.watch(None, ad_game(), next_break())
            ad_page['on_air'] = False
        ad_link.update(now=None, error='The ads page is not open in OBS' if ad_breaks.data['on'] else '')
        return [], None
    ad_link['error'] = f"OBS can't play {', '.join(ad_page['bad'])}. Save it again as an MP4 with H.264 video." if ad_page['bad'] else ''
    return [], ad_link['now']

def load_break(names):
    """Swap what is in the vMix List for these ads, and look that they are really there."""
    if uses_obs():
        ad_page['list'] = {'key': uuid.uuid4().hex, 'names': names}
        return
    to = ad_breaks.data['input']
    _vmix_ask('ListRemoveAll', Input=to)
    for name in names:
        _vmix_ask('ListAdd', Input=to, Value=os.path.join(ad_breaks.folder, name))
    _vmix_ask('AutoPlayNextOn', Input=to)
    _vmix_ask('SelectIndex', Input=to, Value=1)
    _, there = ads.read_vmix(_vmix_ask(), to)
    if not there or there['items'] != names:
        raise ValueError("vMix didn't take all the ads. Check that vMix is on this PC and can open the ads folder")

def ad_round():
    """Once a second: see what the List is playing, and put the next break in it when it is free."""
    if uses_obs():
        _, there = obs_list()
        if not there:
            return
    else:
        lists, there = ads.read_vmix(_vmix_ask(), ad_breaks.data['input'])
        ad_link.update(lists=lists, now=there, seen=time.time())
        ad_breaks.watch(there, ad_game(), next_break())
    if not there:
        ad_link['error'] = f"There is no List called {ad_breaks.data['input']} in vMix" if ad_breaks.data['input'] else ''
        return
    p = ad_plan()
    names, wanted = p['coming'].get(p['n']), None
    if names and (ad_link['asked'] or ad_breaks.data['on'] and setup_state()['complete']):
        wanted = (p['game']['id'], p['n'], tuple(names))
    if not wanted or there['on_air'] or wanted == ad_link['loaded'] and not ad_link['asked']:
        # Never touched while it is on screen
        if ad_link['error'].startswith('There is no List'):
            ad_link['error'] = ''
        return
    if time.time() < ad_link['try_at'] and not ad_link['asked']:
        return
    ad_link.update(asked=False, try_at=time.time() + 10)
    load_break(list(names))
    ad_link.update(loaded=wanted, **({} if uses_obs() else {'error': ''}))

ADS_EVERY = 1                   # seconds

def _watch_ads():
    while True:
        try:
            wanted = time.time() - _page_seen.get('ads', 0) < 10
            if uses_obs() and (wanted or ad_breaks.data['on'] or ad_page_open()) or vmix_config['enabled'] and (ad_breaks.data['input'] or wanted):
                ad_round()
        except http_requests.RequestException:
            ad_link.update(error='vMix is not answering', now=None)
        except (ValueError, ET.ParseError) as e:
            ad_link['error'] = str(e)
        except Exception as e:                  # whatever goes wrong here, keep watching
            print(f'[Ads] {type(e).__name__}: {e}')
            ad_link['error'] = 'Something went wrong with the ads. It is trying again'
        try:
            keep_sponsor_pdf()
        except Exception as e:
            print(f'[Sponsor PDF] {type(e).__name__}: {e}')
        time.sleep(ADS_EVERY)

def break_name(n):
    return {ads.PRE: 'Pre-show', ads.POST: 'After the game'}.get(n) or f"{'Top' if n % 2 else 'Bot'} {(n + 1) // 2}"

@app.route('/api/ads')
def ads_state():
    _page_seen['ads'] = time.time()
    p, now = ad_plan(), ad_link['now']
    seconds = {a['name']: a['seconds'] for a in ad_breaks.all()}
    full, cut = (Counter(x['name'] for x in p['plays'] if x['full'] == f) for f in (True, False))
    ready = {a['name'] for a in p['ready']}
    done = {}
    for x in p['plays']:
        done.setdefault(x['break'], []).append({'name': x['name'], 'full': x['full'], 'seconds': x['seconds']})
    playing = None
    if now and now['on_air'] and now['name']:
        after = now['items'][now['index']:]
        left = max(0, now['seconds'] - now['position'])
        playing = {'name': now['name'], 'left': left, 'next': after[0] if after else '', 'total': left + sum(seconds.get(x, 0) for x in after)}
    edits = ad_breaks.edits(p['game']['id'])
    names = p['coming'].get(p['n'])
    return jsonify({'settings': {**{k: ad_breaks.data[k] for k in ('on', 'input', 'longest', 'pre', 'read', 'roll')}, 'folder': ad_breaks.folder}, 'lists': ad_link['lists'], 'vmix': vmix_config['enabled'], 'program': vmix_config['program'], 'open': ad_page_open(),
                    'error': ad_link['error'], 'playing': playing, 'set_up': setup_state()['complete'], 'extra': p['extra'], 'next': break_name(p['n']), 'begun': p['begun'],
                    'loaded': bool(names) and ad_link['loaded'] == (p['game']['id'], p['n'], tuple(names)) and (not uses_obs() or ad_page_open() and ad_page['key'] == ad_page['list']['key']),
                    'ads': [{**a, 'ready': a['name'] in ready, 'full': full[a['name']], 'cut': cut[a['name']], 'short': p['short'].get(a['name'], 0)} for a in ad_breaks.all()],
                    'done': [{'n': n, 'name': break_name(n), 'plays': plays} for n, plays in sorted(done.items())],
                    'coming': [{'n': n, 'name': break_name(n), 'ads': names, 'again': p['again'][n], 'read': p['reads'].get(n, 0), 'read_for': [r['name'] for r in all_reads().get(n, [])] if p['reads'].get(n) else [], 'edited': n in edits, 'seconds': sum(seconds.get(x, 0) for x in names)} for n, names in p['coming'].items()],
                    'skip': [{'n': n, 'name': break_name(n)} for n in ad_breaks.data['skip']]})

@app.route('/api/ads/<any(ad, settings, break, load):what>', methods=['POST'])
def change_ads(what):
    data = request.json or {}
    def change():
        if what == 'ad':
            ad_breaks.save(str(data.get('name')), data)
        elif what == 'settings':
            ad_breaks.settings(data)
            ad_link.update(loaded=None, error='', try_at=0)
        elif what == 'break':
            names = data.get('ads')
            if not isinstance(data.get('n'), int) or names is not None and not isinstance(names, list):
                raise ValueError('Choose a break')
            if 'skip' in data:
                if not ads.PRE <= data['n'] <= ads.NINTH:
                    raise ValueError('That one is always there')
                return ad_breaks.skip(data['n'], bool(data['skip']))
            ad_breaks.edit(game_state['game_id'], data['n'], names)
        else:
            if uses_obs() and not ad_page_open():
                raise ValueError('The ads page is not open in OBS')
            if not uses_obs() and not ad_breaks.data['input']:
                raise ValueError('Choose the List first')
            if ad_link['now'] and ad_link['now']['on_air']:
                raise ValueError('The ads are on screen now')
            ad_link['asked'] = True
    return _slab_reply(change)

def full_sponsor_report(year=''):
    """Time on screen for the logos, with the ads each sponsor had."""
    logo_years = sponsor_time.report()['years']
    ad_years, _ = ad_breaks.totals()
    years = sorted({*logo_years, *ad_years}, reverse=True)
    year = year if year in years else (years or [''])[0]
    out = sponsor_time.report(year) if year in logo_years else {'games': 0, 'sponsors': []}
    out.update(years=years, year=year, pdf_error=pdf_state['error'], delivery=reports_out.state())
    with contextlib.suppress(OSError):
        out['pdfs'] = sorted((f for f in os.listdir(REPORTS) if f.endswith('.pdf')), reverse=True)
    by_name = {s['name'].lower(): s for s in out['sponsors'] if s['name']}
    for a in ad_breaks.totals(year)[1] if year else []:
        s = by_name.get(a['name'].lower())
        if not s:
            s = {'name': a['name'], 'logos': [], 'times': 0, 'seconds': 0, 'clock': '0:00', 'places': [], 'games': []}
            out['sponsors'].append(s)
        s['ads'] = {**a, 'clock': airtime.clock(a['seconds'])}
        out['games'] = max(out['games'], len(a['games']))
    return out

# ── Sponsor PDF ──
REPORTS = os.path.join(BESIDE, 'reports')
pdf_state = {'live': '', 'game': '', 'holds': None, 'next': 0, 'error': ''}      # live is the game being scored, holds is what the last PDF had in it
_pdf_lock = threading.Lock()
reports_out = delivery.Delivery(os.path.join(BESIDE, 'report_delivery.json'), lambda: REPORTS, load_config)

def sponsor_pdf_data():
    """Everything in the PDF for the game that is loaded."""
    game = ad_game()
    away, home = game['away'], game['home']
    plays, sold = ad_breaks.plays(game['id']), ad_breaks.sold(game['day'])
    names = {a['name']: os.path.splitext(a['name'])[0] for a in sold}
    title = lambda x: names.get(x) or os.path.splitext(x)[0]
    at = lambda p: datetime.fromtimestamp(p['at']).strftime('%I:%M:%S %p').lstrip('0')
    log = []
    for a in [*sold, *({'name': n, 'sponsor': '', 'per_game': 0, 'seconds': 0, 'missing': False} for n in dict.fromkeys(p['name'] for p in plays) if n not in names)]:
        aired = [p for p in plays if p['name'] == a['name'] and p['full']]
        if a['per_game'] or aired:
            log.append({'name': title(a['name']), 'sponsor': a['sponsor'] or next((p['sponsor'] for p in aired), ''), 'owed': a['per_game'], 'played': len(aired), 'missing': a['missing'],
                        'time_owed': airtime.clock(a['per_game'] * a['seconds']) if a['per_game'] and a['seconds'] else '-', 'seconds': sum(p['seconds'] for p in aired),
                        'time_played': airtime.clock(sum(p['seconds'] for p in aired)), 'at': [at(p) for p in aired]})
    log.sort(key=lambda a: (not a['owed'], (a['sponsor'] or a['name']).lower(), a['name'].lower()))
    graphics_up = sponsor_time.one_game(game['day'], away, home)
    for i, g in enumerate(graphics_up, 1):
        g['name'] = g['name'] or f'Logo {i} (name it on the Sponsor report page)'
    totals = {}
    def total(name):
        return totals.setdefault(name.lower(), {'name': name, 'owed': 0, 'played': 0, 'seconds': 0, 'times': 0, 'logo_time': '-'})
    for a in log:
        if a['sponsor'] or a['owed']:
            s = total(a['sponsor'] or a['name'])
            s['owed'] += a['owed']
            s['played'] += min(a['played'], a['owed']) if a['owed'] else 0
            s['extra'] = s.get('extra', 0) + (max(0, a['played'] - a['owed']))
            s['seconds'] += a['seconds']
    for g in graphics_up:
        total(g['name']).update(times=g['times'], logo_time=g['clock'])
    for s in totals.values():
        # A second ad played too often doesn't make up for one that wasn't
        s['played'] += s.pop('extra', 0) if s['played'] >= s['owed'] else 0
        s['ad_time'] = airtime.clock(s['seconds']) if s['seconds'] else '-'
    aired = {}
    for p in plays:
        aired.setdefault(p['break'], []).append(p)
    last = max([n for n in aired if n != ads.POST] + [ads.number(game_state['inning'], game_state['top_inning']) if _game_started() else 0])
    breaks = [{'name': break_name(n), 'skip': n in ad_breaks.data['skip'], 'total': airtime.clock(sum(p['seconds'] for p in aired.get(n, []))),
               'plays': [{'name': title(p['name']), 'full': p['full'], 'at': at(p), 'time': airtime.clock(p['seconds'])} for p in aired.get(n, [])]} for n in [*range(last + 1), ads.POST]]
    runs, b = {s: game_state[s]['score']['R'] for s in ('away', 'home')}, broadcast()
    day = datetime.strptime(game['day'], '%Y-%m-%d')
    return {'title': 'Sponsor report', 'game': f'{away} at {home}, {day:%B} {day.day}, {day.year}', 'score': f"{'Final' if game_state.get('game_final') else 'Not final'}: {away} {runs['away']}, {home} {runs['home']}",
            'made': datetime.now().strftime('%Y-%m-%d %H:%M'), 'logo': b['logo_light'], 'colour': b['colour'] and brand.shades(b['colour'])[1] or look_has('colour', ''),
            'sponsors': sorted(totals.values(), key=lambda s: s['name'].lower()), 'breaks': breaks, 'total': airtime.clock(sum(p['seconds'] for p in plays)), 'ads': log, 'graphics': graphics_up}

def pdf_path(game):
    """One file per game. The second game of a doubleheader gets its own."""
    index = os.path.join(REPORTS, 'index.json')
    known = disk.read(index) or {}
    name = next((n for n, i in known.items() if i == game['id']), None)
    if not name:
        plain_name = re.sub(r'[\\/:*?"<>|]', '', f"{game['day']} {game['away']} at {game['home']}")
        name = next(n for i in itertools.count(1) if (n := plain_name + (f' game {i}' if i > 1 else '') + '.pdf') not in known and not os.path.exists(os.path.join(REPORTS, n)))
        disk.write(index, {**known, name: game['id']})
    return os.path.join(REPORTS, name)

def write_sponsor_pdf(over=False):
    """Raises ValueError with the reason if it can't be made. over is for a game that ended without going final."""
    if is_practice() or not setup_state()['complete']:
        raise ValueError('There is no PDF for a practice game' if is_practice() else 'Fill in Game setup first')
    with _pdf_lock:
        try:
            import sponsor_pdf as maker
        except ImportError:
            raise ValueError('The PDF needs one more part. On this PC run: python -m pip install reportlab')
        try:
            os.makedirs(REPORTS, exist_ok=True)
            data = sponsor_pdf_data()
            path = pdf_path(ad_game())
            maker.write(path, data)
            reports_out.made(os.path.basename(path), game_state['game_id'], data['game'], data['score'], over or bool(game_state.get('game_final')))
        except PermissionError:
            raise ValueError('The PDF is open in another program. Close it there')
        except OSError as e:
            raise ValueError(f'The PDF could not be saved: {e}')
        return os.path.basename(path)

def keep_sponsor_pdf(now=False):
    """Make the PDF when the game goes final, and again if more is shown after that, such as the last break and the post-show."""
    if is_practice():
        return
    if _game_started() and not game_state.get('game_final'):
        pdf_state['live'] = game_state['game_id']
    elif pdf_state['live'] != game_state['game_id']:
        return                  # an old game that was opened again keeps the PDF it has
    if not now and (not game_state.get('game_final') or time.time() < pdf_state['next'] and pdf_state['game'] == game_state['game_id']):
        return
    game = ad_game()
    holds = [game['id'], game_state['away']['score']['R'], game_state['home']['score']['R'], bool(game_state.get('game_final')), len(ad_breaks.plays(game['id'])),
             [(g['times'], round(g['seconds'])) for g in sponsor_time.one_game(game['day'], game['away'], game['home'])]]
    pdf_state.update(game=game['id'], next=time.time() + 30)
    if holds == pdf_state['holds']:
        return
    try:
        print(f'[Sponsor PDF] Saved {write_sponsor_pdf(over=True)}')
        pdf_state.update(holds=holds, error='')
    except ValueError as e:
        pdf_state['error'] = str(e)
        print(f'[Sponsor PDF] {e}')

def last_sponsor_pdf():
    """Before a game is cleared: one that was called early never went final, and still has sponsors to answer to."""
    if _game_started() and not is_practice() and setup_state()['complete']:
        game = ad_game()
        if ad_breaks.plays(game['id']) or sponsor_time.one_game(game['day'], game['away'], game['home']):
            try:
                keep_sponsor_pdf(now=True)
            except Exception as e:              # a new game has to start whatever happens here
                print(f'[Sponsor PDF] {type(e).__name__}: {e}')

@app.route('/api/reports', methods=['POST'])
def make_sponsor_pdf():
    return _slab_reply(lambda: {'file': write_sponsor_pdf()})

@app.route('/api/reports/send', methods=['POST'])
def send_sponsor_pdf():
    """Email the latest one now, or again."""
    def send():
        name = reports_out.state()['last']
        if not name:
            raise ValueError('There is no report to send yet')
        reports_out.send(name)
    return _slab_reply(send)

@app.route('/api/reports/test', methods=['POST'])
def test_delivery():
    return _slab_reply(lambda: {'said': reports_out.test()})

def _watch_reports():
    while True:
        try:
            reports_out.round('' if game_state.get('game_final') else game_state['game_id'])
        except Exception as e:                  # whatever goes wrong here, keep trying
            print(f'[Reports] {type(e).__name__}: {e}')
        time.sleep(5)

@app.route('/reports/<name>')
def sponsor_pdf_file(name):
    if not name.endswith('.pdf'):
        return jsonify({'error': 'Not found'}), 404
    return send_from_directory(REPORTS, name)

# ── Sponsor report ──
@app.route('/api/sponsor-report')
def sponsor_report():
    return jsonify(full_sponsor_report(request.args.get('year', '')))

@app.route('/api/sponsor-report.csv')
def sponsor_report_csv():
    found = full_sponsor_report(request.args.get('year', ''))
    year = found['year']
    return Response('\ufeff' + airtime.table(found['sponsors']), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename="sponsors-{year or "none"}.csv"'})

@app.route('/api/sponsor-report/name', methods=['POST'])
def sponsor_report_name():
    data = request.json or {}
    def rename():
        for logo in data['logos'] if isinstance(data.get('logos'), list) else []:
            sponsor_time.name(str(logo), data.get('name'))
    return _slab_reply(rename)

@app.route('/api/sponsor-report/logo/<name>')
def sponsor_report_logo(name):
    if not re.fullmatch(r'[0-9a-f]{12}\.(png|jpe?g|webp|gif)', name):
        return jsonify({'error': 'Not found'}), 404
    return send_from_directory(sponsor_time.root, name)

# ── Playoffs ──
@app.route('/api/playoffs', methods=['GET', 'POST'])
def playoffs_state():
    year = season_year(SUPABASE_SEASON)
    if request.method == 'POST':
        data = request.json or {}
        def change():
            if data.get('tonight') in ('auto', 'yes', 'no'):
                for state in (game_state, *undo_history):
                    state.setdefault('setup', {})['playoff'] = data['tonight']
            if str(data.get('round')) in ('1', '2', '3', '4'):
                saved = playoff_settings()
                chosen = saved.setdefault(year, {}).setdefault(str(data['round']), {})
                if 'name' in data:
                    chosen['name'] = ' '.join(str(data['name'] or '').split())[:40]
                if data.get('best') in playoffs.BEST_OF:
                    chosen['best'] = data['best']
                disk.write(PLAYOFFS_PATH, saved)
        reply = _slab_reply(change)
        if request.args.get('quiet') or isinstance(reply, tuple):
            return reply
    found, _ = playoff_games(int(year))
    now = playoff_now()
    return jsonify({'success': True, 'year': year, 'answered': playoffs.games(int(year)) is not None, 'choice': setup_state()['playoff'], 'best_of': playoffs.BEST_OF,
                    'tonight': {k: now[k] for k in ('label', 'words', 'best')} if now else None,
                    'rounds': [{'name': r['name'], 'best': r['best'], 'series': [{'teams': [nickname(t) if t else 'TBD' for t in s['teams']], 'wins': [s['wins'][t] for t in s['teams']],
                                                                                 'words': playoffs.words(s, r['best'], nickname)} for s in r['series']]}
                               for r in (playoff_rounds(int(year), found) if found else [])]})

# ── Backups ──
def backup_places():
    beside = os.path.dirname(os.path.abspath(CONFIG_PATH))
    return {**{name: os.path.join(beside, name) for name in (*backup.FILES, *backup.FOLDERS)}, 'config.json': CONFIG_PATH, 'saved_games': os.path.abspath(GAMES_DIR)}

def from_elsewhere():
    """Whether another web site is asking. Nothing but this scoreboard's own page has any reason to touch a backup."""
    return request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site')

BACKUPS = os.path.join(BESIDE, 'backups')

def write_backup(prefix='scoreboard'):
    os.makedirs(BACKUPS, exist_ok=True)
    sponsor_time.save()
    path = os.path.join(BACKUPS, f"{prefix}-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}.zip")
    backup.make(backup_places(), path + '.part', {'made': datetime.now().isoformat(timespec='seconds'), 'team': setting(load_config(), 'team_name')})
    disk.swap_in(path + '.part', path)
    # The newest few are plenty, and only files named this way are ever removed
    kept = sorted(f for f in os.listdir(BACKUPS) if re.fullmatch(prefix + r'-\d{4}-\d\d-\d\d-\d{6}\.zip', f))
    for old in kept[:-5]:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(BACKUPS, old))
    return path

@app.route('/api/backup')
def download_backup():
    if from_elsewhere():
        return jsonify({'error': 'Open the Game day page to make a backup'}), 403
    try:
        path = write_backup()
    except (OSError, ValueError) as e:
        return jsonify({'error': f'The backup could not be made: {e}'}), 500
    save_config({'last_backup': datetime.now().isoformat(timespec='seconds')})
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))

@app.route('/api/restore', methods=['POST'])
def restore_backup():
    """Load a backup made here or on another PC. What was here is backed up first."""
    global team_library, slabs, running_order, sponsors, sponsor_time, ad_breaks
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the Game day page to load a backup'}), 403
    request.max_content_length = backup.MOST_BYTES
    upload = request.files.get('file')
    if not upload:
        return jsonify({'success': False, 'error': 'Choose a backup file'}), 400
    if game_under_way():
        return jsonify({'success': False, 'error': 'A game is under way. Load the backup before or after it'}), 400
    os.makedirs(BACKUPS, exist_ok=True)
    work = os.path.join(BACKUPS, f'loading-{uuid.uuid4().hex[:8]}.zip')
    def load():
        try:
            upload.save(work)
            note, _ = backup.read(work)
            before = os.path.basename(write_backup('before-loading'))
            return {'files': backup.load(work, backup_places()), 'made': str(note.get('made') or '')[:16].replace('T', ' '), 'before': before}
        except OSError as e:
            raise ValueError(f'The backup could not be loaded: {e}')
        finally:
            with contextlib.suppress(OSError):
                os.remove(work)
    reply = _slab_reply(load)
    if not isinstance(reply, tuple):
        beside = backup_places()
        team_library, sponsors = TeamLibrary(beside['team_library']), Sponsors(beside['sponsors'])
        slabs, running_order = graphics.Presets(beside['graphics.json']), rundown.Rundown(beside['rundown.json'])
        sponsor_time, ad_breaks = airtime.Airtime(beside['sponsor_report']), ads.Ads(os.path.dirname(beside['ads.json']))
        names_said.__init__(os.path.dirname(beside['ads.json']))
        roster_typed.__init__(os.path.dirname(beside['ads.json']))
        elsewhere.__init__(os.path.dirname(beside['ads.json']))
        for kind in list(_career_found):
            join_careers(kind, load_career_history())
        team_library.dress(setup_state().get('looks') or {})
        _apply_config()
    return reply

# ── Players the CBL knows little about ──
def known_for(name, role, p=None):
    """What there is to show for a player: 'This season', a year, where they came from, or '' when there is nothing."""
    if played(p, role) or played(season_row(season_table(career_kind(role)), name), role):
        return 'This season'
    year, _ = last_in_cbl(name, role)
    line = elsewhere.line(name, role)
    if line and line['year'] >= year:
        return other_leagues.label(line)
    return f'CBL, {year}' if year else 'Career totals' if (find_career(career_kind(role), name) if career_ready(career_kind(role)) else None) else ''

def stats_are_in():
    """Whether every season has been read. Until then nobody can be said to have no stats. Whatever is missing starts loading."""
    here = [season_stats(k) for k in ('batting', 'pitching')] + [career_ready(k) for k in ('batting', 'pitching')]
    last_season_stats(''), last_season_pitching('')
    return all(here) and LAST_SEASON in _last_season_cache and LAST_SEASON in _last_season_arms

def tonights(side):
    """[(name, role, record)] for the lineup and the pitchers."""
    team = game_state[side]
    return [(p['name'], role, p) for role, them in (('bat', team['lineup'][:9]), ('pitch', team['pitchers'])) for p in them if p.get('name')]

@app.route('/api/new-players')
def new_players():
    """One team's players, those with nothing to show first."""
    names = {side: game_state[side]['name'] for side in ('away', 'home')}
    teams = sorted({full for full, _ in CBL_TEAM_NAMES.values()} | {n for n in names.values() if n not in ('', 'Home', 'Away')})
    team = request.args.get('team') or names['home']
    team = team if team in teams else teams[0]
    ready, year, found = stats_are_in(), _num(season_year(SUPABASE_SEASON)), {}
    for role, kind in (('bat', 'batting'), ('pitch', 'pitching')):
        for e in team_entries(team, kind):
            if role == 'pitch' or (e.get('position') or '').upper() != 'P':
                found.setdefault((cbl_feed.career_name(e['fullName']), role), (e['fullName'], None))
    for side in names:
        if names[side] == team:
            for name, role, p in tonights(side):
                found[cbl_feed.career_name(name), role] = (name, p)
    typed = request.args.get('name') or ''
    if plain(typed):
        role = request.args.get('role')
        for role in [role] if role in other_leagues.PICKS else other_leagues.PICKS:
            found.setdefault((cbl_feed.career_name(typed), role), (' '.join(typed.split())[:60], None))
    rows = []
    for (key, role), (name, p) in found.items():
        gap = elsewhere.earlier(name, _career_found.get(career_kind(role), {}), year)
        rows.append({'name': name, 'role': role, 'known': known_for(name, role, p), 'line': elsewhere.line(name, role), 'tonight': p is not None,
                     'earlier': f'{gap[0]} to {gap[-1]}' if len(gap) > 1 else str(gap[0]) if gap else '', 'same': key in elsewhere.same})
    return jsonify({'team': team, 'teams': teams, 'ready': ready, 'picks': other_leagues.PICKS, 'year': year,
                    'players': sorted(rows, key=lambda r: (bool(r['known']), not r['tonight'], r['role'], split_name(r['name'])[::-1]))})

@app.route('/api/new-players', methods=['POST'])
def keep_new_player():
    """{name, role, team, year, stats: [[stat, value]]} keeps a line, blank to remove it. {name, same} says whether a returning name is the same person."""
    d = request.json or {}
    def change():
        name = str(d.get('name') or '')
        if 'same' in d:
            elsewhere.same_person(name, d['same'] is True)
            for kind in list(_career_found):
                join_careers(kind, load_career_history())
            careers_changed()
        else:
            elsewhere.keep(name, d.get('role'), d.get('team'), d.get('year'), d.get('stats') if isinstance(d.get('stats'), list) else [])
        for screen in list(_auto_up):           # one that is up shows it straight away
            _auto_up.pop(screen, None)
    return _slab_reply(change)

# ── Before the game ──
_scoring_from = {}              # another device's address -> when it last asked for the game
_dashboard = {'at': 0, 'given': False}      # when a DashBoard panel last asked, and whether one was downloaded
_online = {'at': 0, 'is': None}

@app.before_request
def who_is_asking():
    if request.path == '/api/state' and request.remote_addr not in ('127.0.0.1', '::1', None, request.host.rpartition(':')[0]):
        _scoring_from[request.remote_addr] = time.time()
    elif request.path == '/api/panel':
        _dashboard['at'] = time.time()

def internet():
    """Whether this PC is online, None until it is known. Looked at in the background, no more than every 15 seconds."""
    def look():
        _online['is'] = online()
    if time.time() - _online['at'] > 15:
        _online['at'] = time.time()
        threading.Thread(target=look, daemon=True).start()
    return _online['is']

def pre_game_checks():
    """[{group, name, state, detail}]. state is good, look (worth a look) or bad."""
    out = []
    try:
        run_checks(out)
    except Exception as e:
        complain('The checks before a game', e)
        out.append({'group': 'This PC', 'name': 'Checks', 'state': 'bad', 'detail': 'Could not finish. The scoreboard window has the details'})
    return out

def run_checks(out):
    setup = setup_state()
    def check(group, name, state, detail=''):
        out.append({'group': group, 'name': name, 'state': state, 'detail': detail})
    def some(names, most=4):
        return ', '.join(names[:most]) + (f' and {len(names) - most} more' if len(names) > most else '')
    ready = setup['complete'] and all(game_state[s]['name'] not in ('', 'Home', 'Away') for s in ('away', 'home'))
    check('Game', 'Teams', 'good' if ready else 'bad', ' at '.join(game_state[s]['name'] for s in ('away', 'home')) if ready else 'Fill in Game setup')
    first = first_game()
    if first and first['on']:
        safely('The first game', lambda: [season_table(k) for k in ('batting', 'pitching')])
        ours = sum(1 for kind in _with_first for key, row in _with_first[kind][2].items() if _with_first[kind][1] == first['id'] and row is not _with_first[kind][0].get(key))
        check('Game', 'Doubleheader', 'good', f"Game one's stats added here for {ours} players until the CBL has them" if ours else "The CBL has game one's stats")
    if is_practice():
        check('Game', 'Practice game', 'look', 'End it before the real one')
    no_photo, waiting, unknown, no_logo = [], 0, [], []
    for side in ('away', 'home') if ready else ():
        team = game_state[side]
        batters, short = [p for p in team['lineup'][:9] if p.get('name')], split_team(team['name'])[1]
        spots = [str(p.get('position') or '').upper() for p in batters]
        wrong = [f'only {len(batters)} batters'] if len(batters) < 9 else []
        wrong += [f"no position for {some([split_name(p['name'])[1] for p, spot in zip(batters, spots) if not spot])}"] if '' in spots else []
        twice = sorted({s for s in spots if s and spots.count(s) > 1})
        wrong += [f"two players at {', '.join(twice)}"] if twice else []
        unnumbered = [split_name(p['name'])[1] for p in batters if not str(p.get('number') or '').strip()]
        wrong += [f'no number for {some(unnumbered)}'] if unnumbered else []
        check('Game', f'{short} lineup', 'bad' if not batters else 'look' if wrong else 'good', '; '.join(w[0].upper() + w[1:] for w in wrong) if batters else 'No lineup yet')
        arm = _current_pitcher(side)
        check('Game', f'{short} starter', 'good' if arm['name'] else 'bad', arm['name'] or 'No starting pitcher yet')
        listed = {plain(e['fullName']) for kind in ('batting', 'pitching') for e in team_entries(team['name'], kind)}
        for name in dict.fromkeys([p['name'] for p in batters] + ([arm['name']] if arm['name'] else [])):
            if listed and plain(name) not in listed:
                unknown.append(name)
            shot = headshot_path({'name': team['name']}, name)
            if not shot:
                no_photo.append(name)
            elif not cut_out(shot):
                waiting += 1
        if not vmix_logo(team['name']):
            no_logo.append(short)
    if ready:
        check('Game', 'Names', 'look' if unknown else 'good', f'Not on the CBL active roster, so check the spelling: {some(unknown)}' if unknown else '')
        if stats_are_in():
            new = list(dict.fromkeys(name for side in ('away', 'home') for name, role, p in tonights(side) if not known_for(name, role, p)))
            back = [name for side in ('away', 'home') for name, role, _ in tonights(side) if cbl_feed.career_name(name) not in elsewhere.same
                    and elsewhere.earlier(name, _career_found[career_kind(role)], _num(season_year(SUPABASE_SEASON)))]
            check('Game', 'New players', 'look' if new or back else 'good', '. '.join(filter(None, [
                f'No stats anywhere for {some(new)}. Add where they came from on the New players tab' if new else '',
                f'{some(list(dict.fromkeys(back)))}: the CBL has someone of that name from years ago. Say if it is them on the New players tab' if back else ''])))
        pitch = time_words(setup['first_pitch'])
        check('Game', 'First pitch', 'good' if pitch else 'look', pitch or 'No time, so Starting soon can’t count down')
        check('Game', 'Length', 'good', f"{regulation()} innings, then {'a runner on second' if runner_in_extras() else 'extra innings with the bases empty'}")
        umps = [u for u in setup['umpires'].values() if u]
        check('Game', 'Umpires', 'good' if umps else 'look', f'{len(umps)} named' if umps else 'None named')
        crew = [c['name'] for c in setup['broadcasters'] if c['name']]
        check('Game', 'Broadcasters', 'good' if crew else 'look', ' and '.join(crew) or 'None named')
        check('Pictures', 'Headshots', 'look' if no_photo or waiting else 'good',
              '; '.join(filter(None, [f'No photo of {some(no_photo)}' if no_photo else '', headshots.message or f'{waiting} still having the background removed' if waiting else ''])))
        check('Pictures', 'Team logos', 'bad' if no_logo else 'good', f"None for {' or '.join(no_logo)}" if no_logo else '')
    age = time.time() - league.updated
    check('CBL', 'Scores and standings', 'good' if age < 300 else 'bad', '' if age < 300 else 'The CBL has not answered' + (f' for {round(age / 60)} minutes' if league.updated else ' yet'))
    loaded = _batting_season_loaded and _pitching_season_cache_loaded
    check('CBL', 'Season stats', 'good' if loaded else 'look', '' if loaded else 'Still loading')
    live = live_public_status()
    check('CBL', 'Live player stats', 'bad' if live['enabled'] and live['error'] else 'good' if live['enabled'] else 'look', live['error'] if live['enabled'] else "Not connected. Press Find today's game in Game setup")
    if vmix_config['enabled']:
        check('vMix', 'vMix', 'good' if vmix_link['ok'] else 'bad', '' if vmix_link['ok'] else vmix_link['error'] or 'Checking')
    program = 'OBS' if vmix_config['program'] == 'obs' else 'vMix'
    for page, name in (('scorebug', 'Scorebug page'), ('screen 1', 'Graphics screen 1'), ('screen 2', 'Graphics screen 2')):
        is_open = time.time() - _page_seen.get(page, 0) < 5
        check(program, name, 'good' if is_open else 'bad' if page != 'screen 2' else 'look', '' if is_open else f'Not open in {program}')
    elsewhere_too = [a for a, at in list(_scoring_from.items()) if time.time() - at < 10]
    check('Devices', 'iPad', 'good' if elsewhere_too else 'look', 'Connected' if elsewhere_too else f'No iPad or phone has the scoreboard open. The address is http://{pc_address()}:{PORT}')
    if _dashboard['given'] or _dashboard['at'] or load_config().get('dashboard'):
        heard = time.time() - _dashboard['at'] < 5
        check('Devices', 'DashBoard panel', 'good' if heard else 'look', 'Connected' if heard else f'Not connected. Open the panel in DashBoard with this address: {pc_address()}:{PORT}')
    slots = sponsors.all()
    pictures = [(s['name'], s['logo']) for s in slots if s['id'] != 'inning'] + [(f'inning {k}', v) for s in slots if s['id'] == 'inning' for k, v in s['innings'].items()]
    gone = [name for name, path in pictures if path and not path.startswith('http') and not os.path.isfile(path)]
    if gone:
        check('Sponsors', 'Logo files', 'bad', f'The picture is gone for {some(gone)}. Upload it again on the Graphics page')
    empty = [s['name'] for s in slots if s['id'] not in ('inning', 'foul-balls') and not s['logo']]         # nothing plays without a foul ball sponsor, so that isn't missing
    check('Sponsors', 'Sponsor slots', 'look' if empty else 'good', f'No logo in {some(empty)}' if empty else '')
    blank = [k for s in slots if s['id'] == 'inning' for k, v in s['innings'].items() if not v and k != 'extra']
    check('Sponsors', 'Inning sponsors', 'look' if blank else 'good', '' if not blank else 'None yet' if len(blank) == 9 else f"No logo for inning{'s' if len(blank) > 1 else ''} {', '.join(blank)}")
    if ad_breaks.data['on']:
        p = ad_plan()
        wrong = [ad_link['error']] if ad_link['error'] else [] if ad_breaks.data['input'] or uses_obs() else ['No vMix List chosen']
        wrong += [f"No room for {sum(p['short'].values())} of the ads sold"] if p['short'] else []
        check('Sponsors', 'Ad breaks', 'bad' if wrong else 'good' if p['ready'] else 'look', '; '.join(wrong) or ('' if p['ready'] else 'No ads to play today'))
        lost, unread = ([a['name'] for a in ad_breaks.all() if not a['off'] and test(a)] for test in (lambda a: a['missing'], lambda a: not a['missing'] and not a['seconds']))
        if lost or unread:
            check('Sponsors', 'Ad videos', 'bad' if lost else 'look', '. '.join(filter(None, [f'Not in the ads folder: {some(lost)}' if lost else '', f'No length found for {some(unread)}, so play them once to check' if unread else ''])))
    check('Sponsors', 'Sponsor PDF', 'good' if importlib.util.find_spec('reportlab') else 'bad', '' if importlib.util.find_spec('reportlab') else 'On this PC run: python -m pip install reportlab')
    if any(reports_out.on()):
        wrong = reports_out.state()['error']
        try:
            delivery.folder_path(setting(load_config(), 'report_folder'))
        except ValueError as e:
            wrong = wrong or str(e)
        check('Sponsors', 'Report delivery', 'bad' if wrong else 'good', wrong)
    reached = internet()
    if reached is not None:
        check('This PC', 'Internet', 'good' if reached else 'bad', '' if reached else 'This PC is not online. Scoring and graphics still work, but nothing new comes from the CBL')
    check('This PC', 'Auto-save', 'bad' if autosave_error else 'good', autosave_error)
    check('This PC', 'Files', 'bad' if disk.problems else 'good', '; '.join(f'{name}: {why}' for name, why in list(disk.problems.items())))
    u = updates.state()
    early = updates.early()
    check('This PC', 'Updates', 'look' if u['count'] or u['error'] or u['held'] or early else 'good', (f'Version {updates.VERSION}. ' if updates.VERSION else '') + update_words(u) + ('. This PC tries new versions early (Settings)' if early else ''))
    with contextlib.suppress(OSError):
        free = shutil.disk_usage(os.path.abspath(GAMES_DIR)).free / 1024 ** 3
        check('This PC', 'Disk space', 'bad' if free < 1 else 'look' if free < 10 else 'good', f'{free:.0f} GB free')
    try:
        days = (datetime.now() - datetime.fromisoformat(load_config().get('last_backup') or '')).days
        check('This PC', 'Backup', 'good' if days < 14 else 'look', 'Made today' if not days else f"Made {days} day{'' if days == 1 else 's'} ago")
    except (TypeError, ValueError):
        check('This PC', 'Backup', 'look', 'None made yet')

@app.route('/api/gameday')
def gameday_state():
    league.refresh(SUPABASE_SEASON)
    return jsonify({'checks': pre_game_checks(), 'program': vmix_config['program']})

def update_words(u):
    """What the pages say about updates."""
    if u['next']:
        return f"Version {u['next']} is ready"
    if u['count']:
        return f"{'An update is' if u['count'] == 1 else str(u['count']) + ' updates are'} ready"
    if u['held']:
        what = f"Version {u['held']}" if u['held'][0].isdigit() else u['held']
        return f"{what} {'did not open on this PC, so the last one was put back' if u['failed'] else 'is on hold, because this PC went back from it'}. Check for updates offers it again"
    return f"Could not check: {u['error']}" if u['error'] else 'Up to date' if u['checked'] else 'Not checked yet'

@app.route('/versions')
def versions_page():
    return html_page('versions.html')

@app.route('/api/versions')
def versions():
    return jsonify({'now': updates.VERSION, 'versions': updates.history()})

@app.route('/api/update')
def update_state():
    u = updates.state()
    return jsonify({**u, **updates.about(), 'words': update_words(u), 'early': updates.early(), 'back': updates.back() if u['one_click'] else ''})

@app.route('/api/update/early', methods=['POST'])
def update_early():
    """Try new versions before they are ready for air, or stop."""
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to change this'}), 403
    try:
        updates.go_early((request.json or {}).get('on') is True)
    except updates.Failed as e:
        return jsonify({'success': False, 'error': str(e)})
    u = updates.check()
    return jsonify({'success': True, 'words': update_words(u), 'early': updates.early()})

@app.route('/api/update/check', methods=['POST'])
def update_check():
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to check'}), 403
    u = updates.check(again=True)
    return jsonify({**u, 'words': update_words(u)})

@app.route('/api/update/later', methods=['POST'])
def update_later():
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to change this'}), 403
    updates.later()
    return jsonify({'success': True})

@app.route('/api/update/install', methods=['POST'])
def update_install():
    """Get the newest version, then close so the launcher starts it."""
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to update it'}), 403
    if game_under_way():
        return jsonify({'success': False, 'error': 'A game is under way. Update before or after it'})
    try:
        updates.install()
    except updates.Failed as e:
        return jsonify({'success': False, 'error': str(e)})
    if game_under_way():
        return jsonify({'success': False, 'error': 'The update is in, but a game has started. It takes effect the next time the scoreboard starts'})
    return open_again()

PROBLEMS = os.path.join(BESIDE, 'problem_reports')

@app.route('/api/problem', methods=['POST'])
def problem_report():
    """Keep a problem or an idea as a file, and send it."""
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to report something'}), 403
    data, cfg = request.json or {}, load_config()
    away, home = game_state['away'], game_state['home']
    how = (f"{away['name']} {away['score']['R']}, {home['name']} {home['score']['R']}. {'Top' if game_state['top_inning'] else 'Bottom'} {game_state['inning']}, "
           f"{game_state['balls']}-{game_state['strikes']}, {game_state['outs']} out." + (' Practice game.' if is_practice() else ''))
    try:
        parts = [] if data.get('kind') == 'idea' else [
            ('The game', how), ('What went wrong on the page', '\n'.join(str(e)[:500] for e in (data.get('errors') or [])[-20:]) or 'Nothing'),
            ('The browser', request.headers.get('User-Agent', '')),
            ('Pre-game check', '\n'.join(f"{c['state']}: {c['name']}. {c['detail']}" for c in safely('Pre-game check', pre_game_checks, []) if c['state'] != 'good') or 'All good'),
            ('Settings', problem.settings(backup.public(cfg))), ('The end of the log', problem.end_of(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scoreboard.log')))]
        file, text = problem.write(PROBLEMS, data.get('kind'), data.get('words'), data.get('name'), updates.VERSION, parts,
                                   [v for k, v in cfg.items() if k not in backup.public(cfg) or k == 'schedule_link'])
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)})
    except OSError as e:
        return jsonify({'success': False, 'error': f'It could not be saved: {e.strerror or e}'})
    sent = safely('Reports', lambda: problem.send(PROBLEMS, file, data['kind'], data['words'], data.get('name'), setting(cfg, 'team_name'), text), False)
    return jsonify({'success': True, 'file': file, 'text': text, 'sent': sent})

@app.route('/api/problem/<name>')
def problem_file(name):
    if not re.fullmatch(r'(problem|idea)-[\d-]+\.txt', name):
        return jsonify({'error': 'Not found'}), 404
    return send_from_directory(PROBLEMS, name, as_attachment=True, mimetype='text/plain')

def open_again():
    """Close, and the launcher starts it once more."""
    autosave()
    restart = threading.Timer(1, os._exit, (updates.RESTART,))
    restart.daemon = True
    restart.start()
    return jsonify({'success': True})

@app.route('/api/update/back', methods=['POST'])
def update_back():
    """Put the last version back, then close so the launcher starts it."""
    if from_elsewhere():
        return jsonify({'success': False, 'error': 'Open the scoreboard to change this'}), 403
    if game_under_way():
        return jsonify({'success': False, 'error': 'A game is under way. Go back before or after it'})
    if not updates.state()['one_click']:
        return jsonify({'success': False, 'error': 'Open the scoreboard from its icon first'})
    try:
        updates.go_back()
    except updates.Failed as e:
        return jsonify({'success': False, 'error': str(e)})
    return open_again()

@app.route('/api/hello')
def hello():
    """How the launcher knows this from any other program."""
    return f'CBL Broadcast Score {os.getpid()}'

def steady_window():
    """The window this runs in can't be allowed to stop it. A click in a Windows console pauses the program until
    a key is pressed, and a name with a letter the console doesn't know is an error."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    if os.name == 'nt':
        import ctypes
        kernel, mode = ctypes.windll.kernel32, ctypes.c_uint32()
        kernel.GetStdHandle.restype = ctypes.c_void_p
        keys = ctypes.c_void_p(kernel.GetStdHandle(-10))
        if kernel.GetConsoleMode(keys, ctypes.byref(mode)):
            kernel.SetConsoleMode(keys, mode.value & ~0x40 | 0x80)      # quick edit off

def already_running():
    """Whether something is using the port. Windows lets two copies share it, and then the iPad scores on one while vMix shows the other."""
    return in_use(PORT)

if __name__ == '__main__':
    try:
        safely('Setting up the window', steady_window)
        if already_running():
            print('The scoreboard is already open in another window, or another program is using its place on this PC.')
            print('Use the one that is open, or close it and start this again.')
            print('On a Mac, also turn off AirPlay Receiver in System Settings > General > AirDrop & Handoff.')
            raise SystemExit
        here = f'http://{pc_address()}:{PORT}'
        print('Baseball Scoreboard Server')
        print('=' * 50)
        print(f'On the iPad:           {here}')
        print(f'For the commentators:  {here}/stats')
        print(f'In vMix or OBS here:   http://localhost:{PORT}/onair1 and /scorebug')
        print('Keep this window open during the game.')
        print('=' * 50)
        # debug stays off: its auto-restart would wipe a game in progress, and its
        # error console would let anyone on the network run code on this PC
        find_unfinished_game()
        follow_league_season()
        for watch in (_watch_vmix, _keep_stats_filled, _watch_reports, updates.watch, lambda: problem.watch(PROBLEMS)):
            threading.Thread(target=watch, daemon=True).start()
        threading.Thread(target=lambda: safely('Making the shortcuts', shortcuts.make), daemon=True).start()
        os.makedirs(ad_breaks.default, exist_ok=True)
        threading.Thread(target=_watch_ads, daemon=True).start()
        weather.refresh()
        league.refresh(SUPABASE_SEASON)
        league.refresh_schedule()
        schedule_sheet.refresh(schedule_link())
        for kind in ('batting', 'pitching'):
            career_ready(kind)
        socket.getfqdn = lambda name='': name or 'localhost'       # the server only asks so it can say its own name, and a Mac with no internet waits a minute for the answer
        app.run(host='0.0.0.0', port=PORT, threaded=True)
    except Exception as e:
        print("\n" + "=" * 50)
        print("ERROR - Could not start server:")
        print(str(e))
        print("=" * 50)
        input("\nPress Enter to close...")
    except SystemExit:
        input("\nPress Enter to close...")