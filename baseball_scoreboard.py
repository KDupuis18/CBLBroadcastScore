from collections import Counter
from contextlib import contextmanager
import copy
import hashlib
import csv
import io
import os
import re
import sys
import json
import logging
import time
from datetime import datetime
import uuid
import xml.etree.ElementTree as ET
import threading
from urllib.parse import parse_qsl, quote, urlencode
from xml.sax.saxutils import escape

from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory
from flask_cors import CORS
import requests as http_requests

import graphics
import league
import people
import schedule_sheet
import weather
from headshots import Headshots
from sponsors import Sponsors
from live_stats import AB_RESULTS, NON_AB_RESULTS, find_line, merge_batter, merge_pitcher, plain, rebuild_log
import cbl_feed
from lineup_photo import LineupPhotoError, read_lineup
from team_library import ASSET_KINDS, TeamLibrary, first_asset, name_key

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024   # team videos can be large
app.config['JSON_SORT_KEYS'] = False
CORS(app)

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

def load_config():
    try:
        with open(CONFIG_PATH, 'r') as f:
            return json.load(f)
    except Exception:
        return {}

def save_config(data):
    # Preserve _instructions key
    existing = load_config()
    existing.update({k: v for k, v in data.items() if not k.startswith('_')})
    with open(CONFIG_PATH, 'w') as f:
        json.dump(existing, f, indent=4)

def write_json(path, data):
    """Write a file in one step, so a crash or power cut never leaves half of one."""
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + '.tmp', path)

def config_complete(cfg):
    """Return True if the minimum required fields are filled in."""
    return bool(cfg.get('team_name', '').strip())

_cfg = load_config()

def previous_season(season):
    """'2026 Summer' -> '2025 Summer'"""
    return re.sub(r'\d{4}', lambda m: str(int(m.group()) - 1), season, count=1)

# ── Supabase Configuration ────────────────────────────────────────────────────
SUPABASE_KEY    = _cfg.get('supabase_key', '').strip() or "sb_publishable_AfNTt4D76DVoWZtlq4540g_vdSx3Mb6"
_league_season  = '2027 Summer'     # used until the CBL says which season is current
SUPABASE_SEASON = _cfg.get('supabase_season', '').strip() or _league_season
LAST_SEASON     = _cfg.get('last_season', '').strip() or previous_season(SUPABASE_SEASON)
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
CBL_STATS_URL = _cfg.get('cbl_stats_url', '').strip().rstrip('/')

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
_team_assets_tried_at = 0

def _load_team_assets():
    """Fetch team logos from the CBL assets feed and merge with brand colours."""
    global _team_assets, _team_assets_loaded
    try:
        print('[Assets] Fetching CBL team assets...')
        resp = http_requests.get(CBL_ASSETS_API, timeout=20)
        if not resp.ok:
            print(f'[Assets] HTTP {resp.status_code}')
            return
        data = resp.json()
        new_assets = {}
        for t in data.get('teams', []):
            tid = (t.get('teamId') or '').upper()
            if not tid:
                continue
            a = t.get('assets') or {}
            colors = CBL_TEAM_COLORS.get(tid, DEFAULT_TEAM_COLORS)
            full_name = t.get('teamName', '')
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
    global _team_assets_tried_at
    if not _team_assets_loaded and time.time() - _team_assets_tried_at > 60:
        _team_assets_tried_at = time.time()
        _load_team_assets()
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


def refresh_team_assets():
    global _team_assets_loaded
    _team_assets_loaded = False
    _load_team_assets()

# In-memory season pitching cache
_pitching_season_cache_full = {} # full_name_lower -> stats dict
_pitching_rosters = {}           # teamId_upper -> [stats dict, ...] sorted by IP desc
_pitching_season_cache_loaded = False


def _load_pitching_season_stats():
    """Fetch current season pitching stats from CBL API and cache by name and by team."""
    global _pitching_season_cache_full, _pitching_season_cache_loaded
    global _pitching_rosters
    loaded = _fetch_pitching_season(SUPABASE_SEASON)
    if loaded:
        _pitching_rosters, _pitching_season_cache_full = loaded
        _pitching_season_cache_loaded = True

def _fetch_pitching_season(season):
    """One season of pitching stats: (rosters by team, stats by name), or None if the CBL could not be read."""
    try:
        print(f'[Pitching-API] Fetching season pitching stats for {season}...')
        resp = http_requests.get(CBL_PITCHING_API, params={'season': season}, timeout=20)
        if not resp.ok:
            print(f'[Pitching-API] HTTP {resp.status_code}')
            return None
        data = resp.json()
        stats_list = data.get('stats', [])
        new_cache_full = {}
        new_rosters = {}
        listed = {(p.get('fullName') or '').strip().lower() for p in stats_list}
        for p in cbl_feed.combine_trades(stats_list) + _roster_only(season, listed, pitchers=True):
            name = (p.get('fullName') or '').strip()
            if not name:
                continue
            adv = p.get('advancedPitching') or {}
            team_id = (p.get('teamId') or '').upper()
            entry = {
                'fullName':        name,
                'firstName':       p.get('firstName', ''),
                'lastName':        p.get('lastName', ''),
                'teamName':        p.get('teamName', ''),
                'teamId':          team_id,
                'teamLogoUrl':     p.get('teamLogoUrl') or '',
                'headshotUrl':     p.get('headshotUrl') or p.get('playerImageUrl') or '',
                'season_games':    p.get('games', 0),
                'season_w':        p.get('wins', 0),
                'season_l':        p.get('losses', 0),
                'season_era':      round(p.get('era', 0) or 0, 2),
                'season_ip':       p.get('inningsPitched', '0.0'),
                'season_k':        p.get('strikeoutsPitching', 0),
                'season_bb':       p.get('walksAllowed', 0),
                'season_whip':     round(p.get('whip', 0) or 0, 2),
                'season_saves':    p.get('saves', 0),
                'season_save_opp': adv.get('saveOpportunities') or adv.get('save_opportunities') or 0,
                'season_gs':       p.get('gamesStarted', 0),
                'season_h':        p.get('hitsAllowed', 0),
                'season_holds':    adv.get('holds', 0),
                'season_bs':       adv.get('blownSaves') or adv.get('blown_saves') or 0,
            }
            if p.get('roster_only'):
                new_rosters.setdefault(team_id, []).append(entry)
                continue
            # Plain-name keys: keep whichever stint has more innings
            def _ip_of(e):
                try: return float(e.get('season_ip') or 0)
                except: return 0.0
            prev_full = new_cache_full.get(name.lower())
            if prev_full is None or _ip_of(entry) > _ip_of(prev_full):
                new_cache_full[name.lower()] = entry
            if team_id:
                new_rosters.setdefault(team_id, []).append(entry)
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


def fetch_pitcher_season_stats(full_name):
    """Look up a pitcher's current season stats from the CBL API cache."""
    if not full_name:
        return None
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()
    search = full_name.strip().lower()
    search_last = search.split()[-1]
    stats = _pitching_season_cache_full.get(search)
    if not stats:
        # "J. Smith" for "Jake Smith", but never a different Smith
        fits = [st for name, st in _pitching_season_cache_full.items()
                if name.split()[-1] == search_last and name[0] == search[0]]
        stats = fits[0] if len(fits) == 1 else None
    if stats:
        print(f'[Pitching-API] Found "{stats["fullName"]}": ERA={stats["season_era"]} K={stats["season_k"]}')
        return stats
    print(f'[Pitching-API] No match for "{full_name}"')
    return None

def refresh_pitching_season_cache():
    """Force-reload pitching season stats from CBL API."""
    global _pitching_season_cache_loaded
    _pitching_season_cache_loaded = False
    _load_pitching_season_stats()


# ── Batting season rosters (for Preshow player highlights) ───────────────────
# Mirrors the pitching-roster cache above, but for batters. Keyed by the same
# resolved CBL teamId so the Preshow tab can list every hitter on a team with
# their season batting line + headshot, straight from the Supabase batting API.
_batting_rosters = {}          # teamId_upper -> [stats dict, ...] sorted by OPS desc
_batting_cache_full = {}       # full_name_lower -> stats dict (best stint)
_batting_season_loaded = False

SUPABASE_BATTING_API = 'https://wbxajvgduyqycpajxkco.supabase.co/functions/v1/stats-api/stats/batting'

def _avg_str(val):
    """Format a 0.xxx average/obp/ops/slg as a baseball-style string ('.312')."""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return '.000'
    if f >= 1:
        return f'1.{int(round((f - 1) * 1000)):03d}'
    return f'.{int(round(f * 1000)):03d}'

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
        data = resp.json()
        rows = data.get('stats', data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            print(f'[Batting-API] Unexpected response: {str(rows)[:200]}')
            return None
        new_rosters = {}
        new_full = {}
        listed = {(p.get('fullName') or '').strip().lower() for p in rows}
        for p in cbl_feed.combine_trades(rows) + _roster_only(season, listed, pitchers=False):
            name = (p.get('fullName') or '').strip()
            if not name:
                continue
            team_id = (p.get('teamId') or '').upper()
            if not team_id:
                # Derive from team name if the API omits an id
                team_id = _norm_team_id(p.get('teamName') or '')
            adv = p.get('advancedBatting') or {}
            def _i(v):
                try: return int(v or 0)
                except (TypeError, ValueError): return 0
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
                '_ops_num':      float(p.get('ops') or 0),
            }
            if not p.get('roster_only'):
                new_full[name.lower()] = entry
            if team_id:
                new_rosters.setdefault(team_id, []).append(entry)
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
    loaded = _fetch_batting_season(SUPABASE_SEASON)
    if loaded:
        _batting_rosters, _batting_cache_full = loaded
        _batting_season_loaded = True


def fetch_batter_season_stats(full_name):
    """Look up one batter's current-season stats from the batting cache."""
    if not full_name:
        return None
    if not _batting_season_loaded:
        _load_batting_season_stats()
    return _batting_cache_full.get(full_name.strip().lower())

def refresh_batting_season_cache():
    """Force-reload batting season stats."""
    global _batting_season_loaded
    _batting_season_loaded = False
    _load_batting_season_stats()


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
    target = full_name.strip().lower()
    # Exact match first, then substring fallback
    for p in _cbl_stats_player_index:
        if (p.get('name') or '').strip().lower() == target:
            return p.get('id')
    for p in _cbl_stats_player_index:
        if target in (p.get('name') or '').strip().lower():
            return p.get('id')
    return None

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

# Career totals are the sum of every CBL season (2024 on). Totals from before that,
# or from the club's own records, can be uploaded once and are kept in career_history.json.
CAREER_HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'career_history.json')
CAREER_FILE_COLUMNS = {
    'batting': {'career_games': 'G', 'career_ab': 'AB', 'career_runs': 'R', 'career_h': 'H', 'career_2b': '2B',
                'career_3b': '3B', 'career_hr': 'HR', 'career_rbi': 'RBI', 'career_sb': 'SB', 'career_seasons': 'Seasons'},
    'pitching': {'career_k': 'SO', 'career_p_games': 'G', 'career_gs': 'GS', 'career_w': 'W', 'career_l': 'L',
                 'career_bb': 'BB', 'career_h_allowed': 'H', 'career_er': 'ER', 'career_seasons': 'Seasons'}}
CAREER_REQUIRED = {'batting': ('AB', 'H', 'HR', 'RBI', 'SB'), 'pitching': ('IP', 'SO', 'ER')}

_career = {}            # 'batting'/'pitching' -> {plain name: career totals}
_career_years = []      # the seasons those cover
_career_tried = {}      # kind -> time of the last failed attempt
_career_lock = threading.RLock()

def _num(value, kind=int):
    """A CSV cell as a number; 0 for blanks and text."""
    try:
        return kind(float(value or 0))
    except (TypeError, ValueError):
        return kind(0)

def load_career_history():
    try:
        with open(CAREER_HISTORY_PATH, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f'[Career] Could not read career_history.json: {e}')
        return {}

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
    uploaded = {plain(p['fullName']): p for p in (history or {}).get('players', [])}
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
    cannot be reached; tried again after half a minute."""
    global _career_years
    with _career_lock:
        if kind not in _career and (retry or time.time() - _career_tried.get(kind, 0) > 30):
            try:
                years, by_name = cbl_feed.career_by_year(kind)
                _career[kind] = build_career(kind, by_name, load_career_history().get(kind))
                _career_years = years
                print(f'[Career] {kind}: {len(_career[kind])} players')
            except Exception as e:
                _career_tried[kind] = time.time()
                print(f'[Career] {type(e).__name__}: {e}')
        return _career.get(kind, {})

def find_career(kind, name, retry=False):
    """A player's career totals, or None. A short first name ("J. Smith", "Josh" for "Joshua")
    is accepted when only one player fits; anyone else with the surname is a different person."""
    search = plain(name)
    if not search:
        return None
    totals = load_career(kind, retry)
    if search in totals:
        return totals[search]
    first, _, last = search.rpartition(' ')
    fits = [t for n, t in totals.items() if n.rpartition(' ')[2] == last
            and (n.startswith(first) or first.startswith(n.rpartition(' ')[0]))]
    return fits[0] if len(fits) == 1 else None

def career_ready(kind):
    """Whether totals are loaded. If not, starts loading them without making scoring wait."""
    if kind not in _career:
        threading.Thread(target=load_career, args=(kind,), daemon=True).start()
    return kind in _career

def refresh_career():
    """Read every season again."""
    with _career_lock:
        _career.clear()
        return {kind: len(load_career(kind, retry=True)) for kind in ('batting', 'pitching')}


def check_pitcher_milestones(pitcher, delta_k=1):
    """Load career stats for pitcher if needed and check K milestones."""
    def _run(p=pitcher, dk=delta_k):
        if not p.get('career_k_loaded') and p.get('name') and career_ready('pitching'):
            career = find_career('pitching', p['name'])
            if career:
                p.update(career)
            p['career_k_loaded'] = True
        game_k   = p.get('strikeouts', 0)
        career_k = (p.get('career_k', 0) or 0) + game_k
        season_k = (p.get('season_k', 0) or 0) + game_k
        for i in range(dk):
            check_milestone(p, 'career_k', career_k - dk + i + 1)
            check_milestone(p, 'season_k', season_k - dk + i + 1)
        check_franchise_record(p, 'Pitching Strikeouts', season_k)
    threading.Thread(target=_run, daemon=True).start()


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
    if 11 <= (n % 100) <= 13:
        return f'{n}th'
    return f'{n}{["th","st","nd","rd","th","th","th","th","th","th"][n % 10]}'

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
                'team':          'away' if game_state['top_inning'] else 'home',
            }
            game_state['last_milestone'] = milestone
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
    def _run(p=player, dhr=delta_hr, drbi=delta_rbi, dsb=delta_sb, dh=delta_h, dr=delta_r):
        # Ensure career stats are loaded
        if not p.get('career_loaded') and p.get('name') and career_ready('batting'):
            career = find_career('batting', p['name'])
            if career:
                p.update(career)
            p['career_loaded'] = True  # mark even if not found

        gs = p.get('game_stats', {})

        if dhr:
            total_hr  = (p.get('career_hr',  0) or 0) + gs.get('HR', 0)
            season_hr = (p.get('season_hr',  0) or 0) + gs.get('HR', 0)
            for i in range(dhr):
                check_milestone(p, 'career_hr',  total_hr  - dhr + i + 1)
                check_milestone(p, 'season_hr',  season_hr - dhr + i + 1)
            check_franchise_record(p, 'HR', season_hr)

        if drbi:
            total_rbi  = (p.get('career_rbi', 0) or 0) + p.get('rbi', 0)
            season_rbi = (p.get('season_rbi', 0) or 0) + p.get('rbi', 0)
            for i in range(drbi):
                check_milestone(p, 'career_rbi', total_rbi  - drbi + i + 1)
                check_milestone(p, 'season_rbi', season_rbi - drbi + i + 1)
            check_franchise_record(p, 'RBI', season_rbi)

        if dsb:
            total_sb  = (p.get('career_sb',  0) or 0) + p.get('sb', 0)
            season_sb = (p.get('season_sb',  0) or 0) + p.get('sb', 0)
            for i in range(dsb):
                check_milestone(p, 'career_sb',  total_sb  - dsb + i + 1)
                check_milestone(p, 'season_sb',  season_sb - dsb + i + 1)
            check_franchise_record(p, 'SB', season_sb)

        if dh:
            total_h  = (p.get('career_h', 0) or 0) + p.get('hits', 0)
            season_h = (p.get('season_h', 0) or 0) + p.get('hits', 0)
            for i in range(dh):
                check_milestone(p, 'career_h', total_h - dh + i + 1)
            check_franchise_record(p, 'Hits', season_h)

        if dr:
            season_r = (p.get('season_r', 0) or 0) + p.get('runs', 0)
            check_franchise_record(p, 'Runs', season_r)

    threading.Thread(target=_run, daemon=True).start()


# ── Single-Season Franchise Records ───────────────────────────────────────────
# Hardcoded club records. When a player's SEASON total passes (not ties) the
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
    'RBI':                  {'holder': 'Seth Strong',      'value': 37, 'label': 'Single-Season RBI'},
    'SB':                   {'holder': 'Evan Morrison',    'value': 12, 'label': 'Single-Season Stolen Bases'},
    'Pitching Wins':        {'holder': 'Mizuki Akatsuka',  'value': 6,  'label': 'Single-Season Pitching Wins'},
    'Pitching Strikeouts':  {'holder': 'Mizuki Akatsuka',  'value': 87, 'label': 'Single-Season Pitching Strikeouts'},
    'Saves':                {'holder': 'Garret Day',       'value': 6,  'label': 'Single-Season Saves'},
}

# Players who have already broken a given record this run of the app, so the
# milestone only fires once even though their total keeps climbing afterward.
_franchise_records_broken = set()

def check_franchise_record(player_or_pitcher, stat_key, new_total):
    """Fire a one-time franchise-record milestone if new_total strictly
    exceeds the current record AND the record isn't already held by this
    same player (so the incumbent racking up more of their own record
    doesn't re-trigger the popup every time).
    """
    record = FRANCHISE_RECORDS.get(stat_key)
    if not record:
        return None

    name = player_or_pitcher.get('name', '').strip()
    if not name:
        return None

    broken_key = (stat_key, name)
    if broken_key in _franchise_records_broken:
        return None  # already celebrated this season/session

    if name == record['holder']:
        return None  # the record holder padding their own total isn't a "new" record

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
        'team':          'away' if game_state['top_inning'] else 'home',
        'is_record':     True,
        'previous_holder': record['holder'],
        'previous_value':  record['value'],
    }
    game_state['last_milestone'] = milestone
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
team_library = TeamLibrary(os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'team_library'))
slabs = graphics.Presets(os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'graphics.json'))
sponsors = Sponsors(os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'sponsors'))
headshots = Headshots(os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'headshots'))

# ── Game Line Mode: 'full' includes RBI/Runs, 'simple' is hits only ───────────
game_line_mode = 'full'

# ── VMix Configuration ────────────────────────────────────────────────────────
def _command_lines(value):
    """Commands are kept as a list; accept pasted text with one per line too."""
    lines = value.splitlines() if isinstance(value, str) else (value or [])
    return [str(l).strip() for l in lines if str(l).strip()]

vmix_config = {
    # Sent when the batter graphic switches layout (Settings > Single line)
    'single_line_commands':     _command_lines(_cfg.get('vmix_single_line_commands')),
    'full_layout_commands':     _command_lines(_cfg.get('vmix_full_layout_commands')),
    'host':                     _cfg.get('vmix_host', '127.0.0.1'),
    'port':                     int(_cfg.get('vmix_port', 8088)),
    'strikeout_input':          int(_cfg.get('vmix_strikeout_input', 22)),
    'strikeout_overlay_channel':int(_cfg.get('vmix_strikeout_channel', 3)),
    'foul_input':               int(_cfg.get('vmix_foul_input', 23)),
    'foul_overlay_channel':     int(_cfg.get('vmix_foul_channel', 3)),
    'homerun_home_input':       int(_cfg.get('vmix_homerun_home_input', 20)),
    'homerun_away_input':       int(_cfg.get('vmix_homerun_away_input', 21)),
    'homerun_overlay_channel':  int(_cfg.get('vmix_homerun_channel', 3)),
    'scorebug_input':           _cfg.get('vmix_scorebug_input', 'Scorebug'),
    'enabled':                  bool(_cfg.get('vmix_enabled', True)),
}

vmix_link = {'ok': None, 'error': ''}      # ok is None until the first check

def check_vmix():
    """See whether vMix is answering at the address in Settings."""
    try:
        resp = http_requests.get(f"http://{vmix_config['host']}:{vmix_config['port']}/api/", timeout=2)
        error = '' if resp.ok else ('vMix is asking for a password' if resp.status_code == 401
                                    else f'vMix answered with error {resp.status_code}')
    except Exception:
        error = 'vMix is closed, its Web Controller is off, or the address is wrong'
    vmix_link.update(ok=not error, error=error)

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

def trigger_vmix_strikeout():
    _vmix_send('Strikeout', f"OverlayInput{vmix_config['strikeout_overlay_channel']}&Input={vmix_config['strikeout_input']}")

def trigger_vmix_foul():
    _vmix_send('Foul', f"OverlayInput{vmix_config['foul_overlay_channel']}&Input={vmix_config['foul_input']}")

def trigger_vmix_homerun(side):
    """Fire the home run overlay for 'home' or 'away'."""
    _vmix_send('Home run', f"OverlayInput{vmix_config['homerun_overlay_channel']}&Input={vmix_config[f'homerun_{side}_input']}")

def trigger_vmix_bases():
    """Show or hide each base on the scorebug to match the game."""
    _vmix_send('Base', *(
        f"SetImageVisible{'On' if game_state['bases'].get(base) else 'Off'}"
        f"&Input={vmix_config['scorebug_input']}&SelectedName={title}.Source"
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
    return ((name or '').split() or [''])[-1]

# Directory for saved games
GAMES_DIR = 'saved_games'
if not os.path.exists(GAMES_DIR):
    os.makedirs(GAMES_DIR)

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
        'umpires': {'home': '', 'first': '', 'second': '', 'third': ''},
        'broadcasters': [{'name': '', 'role': 'Play-by-Play'}, {'name': '', 'role': 'Colour Commentary'}],
    },
    'batter_done': False,        # the batter has a result and the next one is not up yet
    'batter_leads_off': False,   # a runner made the third out with this batter still up
    'last_play': None,           # {'batter': lineup index, 'result': 'GO'}: who gets the RBI if a runner then scores
    'last_half': None,           # the half that ended last, and who leads off this one
    'linescore_visible': False,  # index of batter who hit most recently — for RBI credit on delayed scores
    'last_milestone': {
        'player_name': '',
        'player_number': '',
        'stat_key': '',
        'milestone': 0,
        'label': '',
        'display': '',
        'team': ''
    },
    'last_warming_up': {
        'name': '',
        'number': '',
        'first_name': '',
        'last_name': '',
        'role': '',
        'team_name': '',
        'career_p_games': 0,
        'career_w': 0,
        'career_l': 0,
        'career_ip': '0.0',
        'career_k': 0,
        'career_era': '0.00',
        'career_bb': 0,
        'strikeouts': 0,
        'outs_recorded': 0,
        'visible': False,
    },
    'last_highlight': {
        'name': '', 'number': '', 'first_name': '', 'last_name': '',
        'position': '', 'role': 'Player Spotlight', 'team_name': '',
        'headshot_url': '', 'accent_color': '#d1a940', 'logo_url': '',
        # Season batting line
        'season_gp': 0, 'season_avg': '.000', 'season_obp': '.000',
        'season_slg': '.000', 'season_ops': '.000', 'season_hr': 0,
        'season_rbi': 0, 'season_h': 0, 'season_r': 0, 'season_sb': 0,
        'season_2b': 0, 'season_3b': 0, 'season_bb': 0,
        # Career batting line
        'career_seasons': 0, 'career_games': 0, 'career_avg': '.000',
        'career_hr': 0, 'career_rbi': 0, 'career_h': 0, 'career_sb': 0,
        'visible': False,
    }
}

NEW_GAME = copy.deepcopy(game_state)

# Initialize lineup with 9 slots
def init_player():
    return {
        'name': '', 'number': '', 'position': '', 'prev_team': '',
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


# Undo history (stores up to 10 states)
undo_history = []
max_undo_history = 30

def save_state_to_history():
    """Save current game state to undo history"""
    state_copy = copy.deepcopy(game_state)
    undo_history.append(state_copy)
    if len(undo_history) > max_undo_history:
        undo_history.pop(0)  # Remove oldest state

# ============================================================================
# AUTO-SAVE
# The game is written to disk after every change. If the app stops before the game
# is final, the next start offers it back and nothing is lost.
# ============================================================================
AUTOSAVE_PATH   = os.path.join(GAMES_DIR, 'current_game')
UNFINISHED_PATH = os.path.join(GAMES_DIR, 'unfinished_game')    # waiting for "Resume?"
_autosave_lock = threading.Lock()
_autosaved = None
autosave_error = ''
unfinished_game = None

def autosave():
    """Write the current game to disk if anything changed. Never raises."""
    global _autosaved, autosave_error
    if not (setup_state()['complete'] or _game_started()):
        return
    with _autosave_lock:
        try:
            data = {'game': copy.deepcopy(game_state), 'game_line_mode': game_line_mode,
                    'live': {k: live_status[k] for k in ('enabled', 'game_id', 'label', 'team_hits')}}
            if data == _autosaved and not autosave_error:
                return
            write_json(AUTOSAVE_PATH, {**data, 'saved_at': datetime.now().isoformat()})
            _autosaved, autosave_error = data, ''
        except Exception as e:
            autosave_error = f'{type(e).__name__}: {e}'
            print(f'[Auto-save] {autosave_error}')

class _NotOnAirChecks(logging.Filter):
    """The on-air page asks several times a second, which would bury everything else in the window."""
    def filter(self, record):
        return '/api/onair' not in record.getMessage()

logging.getLogger('werkzeug').addFilter(_NotOnAirChecks())

@app.after_request
def autosave_after_change(response):
    if request.method != 'GET':
        autosave()
    return response

def find_unfinished_game():
    """On startup: pick up a game that was cut off before it was final."""
    global unfinished_game
    try:
        if os.path.exists(AUTOSAVE_PATH):
            if os.path.exists(UNFINISHED_PATH):         # never answered; keep it in the Load Game list
                with open(UNFINISHED_PATH, encoding='utf-8') as f:
                    write_saved_game(json.load(f)['game'])
            os.replace(AUTOSAVE_PATH, UNFINISHED_PATH)
        with open(UNFINISHED_PATH, encoding='utf-8') as f:
            saved = json.load(f)
        if saved['game'].get('game_final'):
            os.remove(UNFINISHED_PATH)
        else:
            unfinished_game = saved
    except FileNotFoundError:
        pass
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
    write_json(os.path.join(GAMES_DIR, name), {**state, 'saved_at': datetime.now().isoformat()})
    return name

def keep_unfinished():
    """Before the game on screen is replaced, keep a copy if it was under way."""
    if _game_started() and not game_state.get('game_final'):
        try:
            write_saved_game(copy.deepcopy(game_state))
        except Exception as e:
            print(f'[Auto-save] Could not keep the old game: {type(e).__name__}: {e}')

def restore_game(state):
    """Put a saved game on screen."""
    state = {**copy.deepcopy(NEW_GAME), 'setup': {}, **state}
    state.pop('saved_at', None)
    live_disconnect()
    game_state.update(state)
    for key in set(game_state) - set(state):
        del game_state[key]
    undo_history.clear()
    trigger_vmix_bases()
    resume_advance()

@app.route('/api/resume', methods=['POST'])
def resume_game():
    """Answer to "Resume game?". A game that is not resumed goes to the Load Game list."""
    global unfinished_game, game_line_mode
    saved = unfinished_game
    if not saved:
        return jsonify({'success': False, 'error': 'There is no game to resume'})
    if (request.json or {}).get('resume'):
        keep_unfinished()
        restore_game(saved['game'])
        game_line_mode = saved.get('game_line_mode', game_line_mode)
        live = saved.get('live') or {}
        if live.get('enabled'):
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
    if not config_complete(cfg):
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

@app.route('/setup')
def setup_page():
    """First-run setup wizard."""
    cfg = load_config()
    def v(key, default=''):
        return str(cfg.get(key, default) or '').replace('"', '&quot;')
    return f"""<!DOCTYPE html>
<html>
<head>
<title>Scoreboard Setup</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: #0e1814; color: #f4efdf; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; padding: 32px 16px; }}
  .wrap {{ max-width: 640px; margin: 0 auto; }}
  h1 {{ font-size: 24px; font-weight: 800; color: #f4c542; margin-bottom: 6px; }}
  .sub {{ color: #9db3a7; font-size: 14px; margin-bottom: 32px; }}
  .section {{ background: #16241e; border-radius: 12px; padding: 20px; margin-bottom: 20px; border: 1px solid #2b4238; }}
  .section-title {{ font-size: 11px; font-weight: 700; color: #9db3a7; margin-bottom: 14px; }}
  label {{ display: block; font-size: 13px; color: #9db3a7; margin-bottom: 4px; margin-top: 12px; }}
  label:first-of-type {{ margin-top: 0; }}
  input {{ width: 100%; background: #0b1310; border: 1px solid #2b4238; border-radius: 7px; padding: 10px 12px; color: #f4efdf; font-size: 13px; outline: none; }}
  input:focus {{ border-color: #f4c542; }}
  .hint {{ font-size: 11px; color: #718a7e; margin-top: 3px; }}
  .required {{ color: #f4c542; }}
  .btn {{ width: 100%; padding: 14px; border-radius: 9px; border: none; background: #253a31; color: #f4c542; font-size: 16px; font-weight: 700; cursor: pointer; margin-top: 8px; }}
  .btn:hover {{ background: #2f7d4f; }}
  .success {{ background: #1a3a1a; border: 1px solid #4ade80; color: #4ade80; padding: 14px; border-radius: 9px; text-align: center; font-weight: 700; display: none; margin-top: 16px; }}
  .row2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Scoreboard Setup</h1>
  <p class="sub">One-time setup for this PC. Only the team name is required, and you can change all of it later in Settings.</p>

  <div class="section">
    <div class="section-title">Team Info <span class="required">*</span></div>
    <label>Home Team Name <span class="required">*</span></label>
    <input id="team_name" placeholder="e.g. Chatham-Kent Barnstormers" value="{v('team_name')}">
    <label>Home Team Abbreviation</label>
    <input id="home_team_abbrev" placeholder="e.g. CKB" value="{v('home_team_abbrev')}">
  </div>

  <div class="section">
    <div class="section-title">vMix Integration</div>
    <div class="row2">
      <div>
        <label>vMix IP Address</label>
        <input id="vmix_host" placeholder="127.0.0.1" value="{v('vmix_host', '127.0.0.1')}">
      </div>
      <div>
        <label>vMix Port</label>
        <input id="vmix_port" placeholder="8088" value="{v('vmix_port', '8088')}">
      </div>
    </div>
    <div class="row2">
      <div>
        <label>HR Home Input #</label>
        <input id="vmix_homerun_home_input" placeholder="20" value="{v('vmix_homerun_home_input', '20')}">
      </div>
      <div>
        <label>HR Away Input #</label>
        <input id="vmix_homerun_away_input" placeholder="21" value="{v('vmix_homerun_away_input', '21')}">
      </div>
    </div>
    <div class="row2">
      <div>
        <label>Strikeout Input #</label>
        <input id="vmix_strikeout_input" placeholder="22" value="{v('vmix_strikeout_input', '22')}">
      </div>
      <div>
        <label>Foul Ball Input #</label>
        <input id="vmix_foul_input" placeholder="23" value="{v('vmix_foul_input', '23')}">
      </div>
    </div>
    <label>Scorebug Input Name</label>
    <input id="vmix_scorebug_input" placeholder="Scorebug" value="{v('vmix_scorebug_input', 'Scorebug')}">
  </div>

  <button class="btn" onclick="saveSetup()">Save and open scoreboard</button>
  <div class="success" id="success-msg">Saved! Launching scoreboard...</div>
</div>
<script>
  async function saveSetup() {{
    const fields = ['team_name','home_team_abbrev','vmix_host','vmix_port',
                    'vmix_homerun_home_input','vmix_homerun_away_input',
                    'vmix_strikeout_input','vmix_foul_input','vmix_scorebug_input'];
    const required = ['team_name'];
    const data = {{}};
    for (const f of fields) {{
      const el = document.getElementById(f);
      if (el) data[f] = el.value.trim();
    }}
    for (const r of required) {{
      if (!data[r]) {{ alert('Please fill in: ' + r.replace(/_/g,' ')); return; }}
    }}
    const resp = await fetch('/api/config/save', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(data)
    }});
    const d = await resp.json();
    if (d.success) {{
      document.getElementById('success-msg').style.display = 'block';
      setTimeout(() => window.location.href = '/', 1500);
    }} else {{
      alert('Error saving: ' + (d.error || 'unknown'));
    }}
  }}
</script>
</body>
</html>"""

@app.route('/api/config', methods=['GET'])
def get_config():
    """Return current config (minus sensitive keys)."""
    cfg = load_config()
    safe = {k: v for k, v in cfg.items() if not k.startswith('_') and 'key' not in k.lower()}
    safe['season_in_use'] = SUPABASE_SEASON
    safe['last_season_in_use'] = LAST_SEASON
    safe['photo_reader_ready'] = photo_reader_ready()
    return jsonify(safe)

@app.route('/api/config/save', methods=['POST'])
def save_config_endpoint():
    """Save config from setup page or settings tab."""
    try:
        data = request.json or {}
        # Coerce numeric fields
        for num_field in ['vmix_port','vmix_homerun_home_input','vmix_homerun_away_input',
                          'vmix_strikeout_input','vmix_foul_input']:
            if num_field in data:
                try: data[num_field] = int(data[num_field])
                except: pass
        save_config(data)
        # Hot-reload config globals so changes take effect without restart
        _apply_config()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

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
    try:
        rows = cbl_feed.roster_rows(season)
    except cbl_feed.FeedError as e:
        print(f'[Roster] {e}')
        return []
    return [{**p, 'roster_only': True} for p in rows
            if (p.get('position', '').upper() == 'P') == pitchers and p.get('fullName', '').lower() not in listed]

def _apply_config():
    """Re-read config.json and update all global config variables live."""
    global CBL_STATS_URL
    global _batting_season_loaded, _pitching_season_cache_loaded
    global SUPABASE_SEASON, LAST_SEASON
    cfg = load_config()
    season = cfg.get('supabase_season', '').strip() or _league_season
    if season != SUPABASE_SEASON:
        SUPABASE_SEASON = season
        _batting_season_loaded = _pitching_season_cache_loaded = False
    LAST_SEASON = cfg.get('last_season', '').strip() or previous_season(SUPABASE_SEASON)
    vmix_config['single_line_commands'] = _command_lines(cfg.get('vmix_single_line_commands'))
    vmix_config['full_layout_commands'] = _command_lines(cfg.get('vmix_full_layout_commands'))
    CBL_STATS_URL     = cfg.get('cbl_stats_url', CBL_STATS_URL).strip().rstrip('/')
    vmix_config['host']                      = cfg.get('vmix_host', vmix_config['host'])
    vmix_config['port']                      = int(cfg.get('vmix_port', vmix_config['port']))
    vmix_config['homerun_home_input']        = int(cfg.get('vmix_homerun_home_input', vmix_config['homerun_home_input']))
    vmix_config['homerun_away_input']        = int(cfg.get('vmix_homerun_away_input', vmix_config['homerun_away_input']))
    vmix_config['strikeout_input']           = int(cfg.get('vmix_strikeout_input', vmix_config['strikeout_input']))
    vmix_config['foul_input']                = int(cfg.get('vmix_foul_input', vmix_config['foul_input']))
    vmix_config['scorebug_input']            = cfg.get('vmix_scorebug_input', vmix_config['scorebug_input'])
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
    # If player came from another team and has stepped up (any PA), show only today's stats
    if (p.get('prev_team') or '').strip() and (p.get('plate_appearances', 0) or 0) > 0:
        hits = p.get('hits', 0) or 0
        if at_bats == 0:
            return '.000'
        return strip_leading_zero(_fmt_avg(hits, at_bats))
    total_ab = (p.get('season_ab', 0) or 0) + at_bats
    total_h  = (p.get('season_h',  0) or 0) + (p.get('hits',    0) or 0)
    if total_ab == 0:
        stored = p.get('season_avg', '')
        return strip_leading_zero(stored) if stored else '.000'
    return strip_leading_zero(_fmt_avg(total_h, total_ab))

def _prev_active(p):
    """True if this is a prev_team player who has stepped up to bat — reset all stats.
    Uses plate_appearances so walks and HBP also trigger the reset, not just official ABs.
    """
    return bool((p.get('prev_team') or '').strip()) and (p.get('plate_appearances', 0) or 0) > 0

def format_combined_obp(p):
    if _prev_active(p):
        ab  = p.get('at_bats', 0) or 0
        h   = p.get('hits', 0) or 0
        gs  = p.get('game_stats', {})
        bb  = gs.get('BB', 0); hbp = gs.get('HBP', 0)
        denom = ab + bb + hbp
        if denom == 0: return '.000'
        return strip_leading_zero((h + bb + hbp) / denom)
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
    if _prev_active(p):
        ab = p.get('at_bats', 0) or 0
        if ab == 0: return '.000'
        gs = p.get('game_stats', {})
        tb = gs.get('1B',0) + gs.get('2B',0)*2 + gs.get('3B',0)*3 + gs.get('HR',0)*4
        return strip_leading_zero(tb / ab)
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
    if _prev_active(p):
        obp = float(format_combined_obp(p))
        slg = float(format_combined_slg(p))
        return strip_leading_zero(obp + slg)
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
    - prev_team set, has in-game PA  → show today's game line only (prior stats no longer relevant)
    - prev_team set, 0 PA            → "With [prev_team] (N Games)" — pre-game context
    - No prev_team, has in-game PA   → show today's game line
    - No prev_team, 0 PA, gp > 0    → "This Season (N Games)"
    - No prev_team, 0 PA, gp == 0, has stats → "Prior Season Stats"
    - No prev_team, 0 PA, no stats  → "Season Stats Unavailable"
    """
    pa      = batter.get('plate_appearances', 0) or 0
    at_bats = batter.get('at_bats', 0) or 0
    prev    = (batter.get('prev_team') or '').strip()
    gp      = batter.get('season_gp', 0) or 0

    # Player joined from another team
    if prev:
        if pa > 0 or at_bats > 0:
            # First AB with the Barnstormers — prior stats irrelevant, show today only
            return build_game_line(batter)
        # Pre-game: show where stats came from
        game_word = 'Game' if gp == 1 else 'Games'
        return f"With {prev} ({gp} {game_word})" if gp > 0 else f"From {prev}"

    # Regular Barnstormer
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
    # Ensure both teams have exactly 9 lineup slots
    for team in ['away', 'home']:
        while len(game_state[team]['lineup']) < 9:
            game_state[team]['lineup'].append({
                'name': '',
                'number': '',
                'position': '',
                'at_bats': 0,
                'hits': 0,
                'game_stats': empty_game_stats(),
                'at_bat_log': []
            })
        # Backfill at_bat_log for any existing players missing it
        for player in game_state[team]['lineup']:
            if 'at_bat_log' not in player:
                player['at_bat_log'] = []
        # Inject formatted innings_pitched into each pitcher
        for pitcher in game_state[team]['pitchers']:
            pitcher['innings_pitched'] = format_ip(pitcher.get('outs_recorded', 0))
        # Strip leading zeros from stored season stats at read time
        for player in game_state[team]['lineup']:
            for field in ('season_avg', 'season_obp', 'season_ops'):
                v = player.get(field, '')
                if v and str(v).startswith('0.'):
                    player[field] = str(v)[1:]
    batter = current_batter()[1]
    return jsonify({**game_state, 'undo_available': len(undo_history) > 0, 'game_line_mode': game_line_mode,
                    'batter_game_line': build_game_line(batter) if batter else '',
                    'batter_graphic': batter_graphic,
                    'season_year': season_year(SUPABASE_SEASON),
                    'colors': {side: {k: get_team_assets(game_state[side]['name'])[k] for k in ('primary', 'secondary', 'logo')}
                               for side in ('away', 'home')},
                    'live': live_public_status(),
                    'runner_labels': [runner_label(batting_team(), p) for p in batting_team()['lineup']],
                    'vmix': {**vmix_link, 'enabled': vmix_config['enabled'],
                             'address': f"{vmix_config['host']}:{vmix_config['port']}"},
                    'autosave_error': autosave_error, 'unfinished_game': unfinished_summary()})

@app.route('/api/undo', methods=['POST'])
def undo_action():
    """Undo the last action"""
    if len(undo_history) > 0:
        restored = undo_history.pop()
        game_state.update(restored)
        for key in set(game_state) - set(restored):
            del game_state[key]
        # Sync VMix bases to the restored state
        trigger_vmix_bases()
        resume_advance()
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
    game_state['last_milestone'] = {
        'player_name': '', 'player_number': '', 'stat_key': '',
        'milestone': 0, 'label': '', 'display': '', 'team': ''
    }
    return jsonify({'success': True})

@app.route('/api/milestone/set', methods=['POST'])
def milestone_set():
    """Manually set a milestone graphic from the UI."""
    data = request.json
    game_state['last_milestone'] = {
        'player_name':   data.get('player_name', ''),
        'player_number': data.get('player_number', ''),
        'stat_key':      data.get('stat_key', ''),
        'milestone':     data.get('milestone', 0),
        'label':         data.get('label', ''),
        'display':       data.get('display', ''),
        'team':          data.get('team', ''),
    }
    return jsonify({'success': True})

def _career_lookup(kind):
    name = ((request.json or {}).get('name') or '').strip()
    if not name:
        return jsonify({'found': False, 'error': 'No name provided'})
    stats = find_career(kind, name, retry=True)
    if stats:
        return jsonify({'found': True, **stats})
    if kind not in _career:
        return jsonify({'found': False, 'error': 'The CBL stats feed is not answering'})
    last = plain(name).split()[-1:]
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
    """Add the career totals up again from the CBL."""
    counts = refresh_career()
    return jsonify({'success': all(kind in _career for kind in counts), **counts})

@app.route('/api/career-history', methods=['GET'])
def get_career_history():
    """What has been uploaded, and the seasons the CBL covers."""
    history = load_career_history()
    load_career('batting')
    return jsonify({'years': _career_years, 'last_year': _num(season_year(LAST_SEASON)),
                    **{kind: {'through': history[kind]['through'], 'players': len(history[kind]['players'])}
                       if kind in history else None for kind in ('batting', 'pitching')}})

@app.route('/api/career-history', methods=['POST'])
def save_career_history():
    """Keep an uploaded career file, or remove it when no file is sent."""
    data = request.json or {}
    kind = data.get('kind')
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
    write_json(CAREER_HISTORY_PATH, history)
    refresh_career()
    # Players already in the game pick up the new totals
    for side in ('away', 'home'):
        for p in game_state[side]['lineup']:
            p['career_loaded'] = False
            hydrate_player(p)
        for p in game_state[side]['pitchers']:
            p['career_k_loaded'] = False
            hydrate_pitcher(p)
    return jsonify({'success': True, 'players': count})

@app.route('/api/warming-up-pitchers', methods=['GET'])
def warming_up_pitchers():
    """Return the full active pitching staff for each team, straight from the CBL API.

    Rosters are keyed by the CBL teamId resolved from the scoreboard's team names,
    so relievers who never appear in the lineup are still selectable.
    Any pitcher currently in tonight's game gets their live stats merged in.
    """
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()

    result = {'home': [], 'away': [], 'meta': {}}

    for side in ['home', 'away']:
        team      = game_state[side]
        team_name = team.get('name', '')
        team_id   = _match_team(team_name, _pitching_rosters)
        roster    = _pitching_rosters.get(team_id, []) if team_id else []

        # Live in-game stats keyed by lowercase name, so we can merge tonight's line
        live = {}
        for p in team.get('pitchers', []):
            nm = (p.get('name') or '').strip().lower()
            if nm:
                live[nm] = p

        seen = set()
        out  = []

        def build(entry, number='', game_p=None):
            name = entry.get('fullName', '')
            career = find_career('pitching', name) or {}
            return {
                'name':            name,
                'number':          number or '',
                'is_starter':      (entry.get('season_gs', 0) or 0) > 0,
                'in_game':         game_p is not None,
                # Tonight
                'strikeouts':      (game_p or {}).get('strikeouts', 0),
                'outs_recorded':   (game_p or {}).get('outs_recorded', 0),
                # Season (CBL API)
                'headshotUrl':     entry.get('headshotUrl', ''),
                'teamLogoUrl':     entry.get('teamLogoUrl', ''),
                'season_games':    entry.get('season_games', 0),
                'season_w':        entry.get('season_w', 0),
                'season_l':        entry.get('season_l', 0),
                'season_era':      entry.get('season_era', 0),
                'season_ip':       entry.get('season_ip', '0.0'),
                'season_k':        entry.get('season_k', 0),
                'season_bb':       entry.get('season_bb', 0),
                'season_whip':     entry.get('season_whip', 0),
                'season_saves':    entry.get('season_saves', 0),
                'season_save_opp': entry.get('season_save_opp', 0),
                'season_gs':       entry.get('season_gs', 0),
                'season_holds':    entry.get('season_holds', 0),
                # Career
                'career_k':        career.get('career_k', 0),
                'career_p_games':  career.get('career_p_games', 0),
                'career_w':        career.get('career_w', 0),
                'career_l':        career.get('career_l', 0),
                'career_ip':       career.get('career_ip', '0.0'),
                'career_era':      career.get('career_era', '0.00'),
                'career_bb':       career.get('career_bb', 0),
            }

        # 1) Everyone on the CBL roster for this team
        for entry in roster:
            nm = entry.get('fullName', '')
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            game_p = live.get(nm.lower())
            number = (game_p or {}).get('number', '')
            out.append(build(entry, number, game_p))

        # 2) Anyone pitching tonight who isn't in the API yet (call-ups, new signings)
        for p in team.get('pitchers', []):
            nm = (p.get('name') or '').strip()
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            entry = fetch_pitcher_season_stats(nm) or {'fullName': nm}
            out.append(build(entry, p.get('number', ''), p))

        result[side] = out
        result['meta'][side] = {
            'team_name':     team_name,
            'team_id':       team_id or '',
            'roster_source': 'cbl' if roster else 'game',
            'count':         len(out),
        }

    return jsonify(result)

@app.route('/linescore.html')
def linescore_page():
    """Live vMix browser source for the linescore. ?debug=1 to always show."""
    html = """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Oswald:wght@600;700&family=Inter:wght@600;700;800&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0;}
html,body{background:transparent;overflow:hidden;font-family:Inter,sans-serif;}
#wrap{display:none;padding:14px;}
#wrap.on{display:inline-block;}
.ls{position:relative;}
.sponsor{position:absolute;top:-14px;left:14px;z-index:2;background:#fff;border-radius:5px;padding:5px 10px;display:flex;align-items:center;gap:7px;box-shadow:0 4px 10px rgba(0,0,0,.35);}
.sponsor img{height:22px;display:block;}
.sponsor.hidden{display:none;}
.grid{display:grid;border-radius:6px;overflow:hidden;box-shadow:0 10px 26px -8px rgba(0,0,0,.6);
  border:1px solid #6b6e73;}
.hcell{background:#4a4d52;color:#fff;font-family:Oswald,sans-serif;font-weight:700;font-size:15px;text-align:center;display:flex;align-items:center;justify-content:center;min-width:38px;letter-spacing:.02em;
  border-right:1px solid #8d9095;border-bottom:1px solid #8d9095;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.22), inset 0 -1px 0 rgba(0,0,0,.35), inset 1px 0 0 rgba(255,255,255,.10), inset -1px 0 0 rgba(0,0,0,.30);}
.hcell.corner{background:transparent;box-shadow:none;border:none;}
.hcell.rhe{background:#3a3d42;min-width:44px;}
.hcell.rhe.first{border-left:2px solid #a7abb1;}
.team{background:var(--tc,#c8102e);color:#fff;display:flex;align-items:center;gap:10px;padding:0 16px;min-height:52px;
  border-right:1px solid rgba(255,255,255,.35);border-bottom:1px solid rgba(0,0,0,.35);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.30), inset 0 -2px 0 rgba(0,0,0,.30);}
.team img{height:34px;width:34px;object-fit:contain;flex:0 0 34px;filter:drop-shadow(0 1px 2px rgba(0,0,0,.4));}
.team span{font-family:Oswald,sans-serif;font-weight:700;font-size:22px;text-transform:uppercase;letter-spacing:.01em;white-space:nowrap;}
.cell{background:#8a8d92;color:#fff;font-family:Oswald,sans-serif;font-weight:700;font-size:26px;text-align:center;display:flex;align-items:center;justify-content:center;min-width:38px;
  border-right:1px solid #a7abb1;border-bottom:1px solid #6b6e73;border-top:1px solid #b5b8bd;
  box-shadow:inset 1px 0 0 rgba(255,255,255,.18), inset -1px 0 0 rgba(0,0,0,.22), inset 0 1px 0 rgba(255,255,255,.28), inset 0 -1px 0 rgba(0,0,0,.30);}
.cell.rhe{background:#75787d;min-width:44px;font-size:28px;}
.cell.rhe.first{border-left:2px solid #a7abb1;}
.cell.blank{background:#8a8d92;}
.cell.live{background:#a9863a;
  box-shadow:inset 1px 0 0 rgba(255,235,180,.35), inset -1px 0 0 rgba(0,0,0,.25), inset 0 1px 0 rgba(255,235,180,.4), inset 0 -1px 0 rgba(0,0,0,.3);}
.statuswrap{display:flex;justify-content:flex-end;margin-top:5px;}
.status{font-family:Oswald,sans-serif;font-weight:700;font-size:12px;letter-spacing:.14em;color:#fff;background:#c8102e;padding:3px 10px;border-radius:3px;text-transform:uppercase;}
.status.final{background:#1a1a1a;}
</style></head><body>
<div id="wrap"><div class="ls">
  <div class="sponsor hidden" id="sponsor"><img id="sponsor-img" src="" alt=""></div>
  <div class="grid" id="grid"></div>
  <div class="statuswrap"><span class="status" id="status"></span></div>
</div></div>
<script>
const debug = new URLSearchParams(location.search).get('debug') === '1';
const SPONSOR_LOGO = '';
function el(tag, cls, txt) {
  const e = document.createElement('div');
  if (cls) e.className = cls;
  if (txt !== undefined) e.textContent = txt;
  return e;
}
function render(d) {
  const grid = document.getElementById('grid');
  grid.innerHTML = '';
  const n = d.innings.length;
  grid.style.gridTemplateColumns = '170px repeat(' + n + ', 38px) 44px 44px 44px';
  grid.appendChild(el('div', 'hcell corner'));
  d.innings.forEach(function(i){ grid.appendChild(el('div', 'hcell', i)); });
  ['R','H','E'].forEach(function(k,i){ grid.appendChild(el('div', 'hcell rhe' + (i===0?' first':''), k)); });
  [['away', d.away_line, d.away_logo, d.away_primary, d.away_abbr || d.away_name, [d.away_R, d.away_H, d.away_E]],
   ['home', d.home_line, d.home_logo, d.home_primary, d.home_abbr || d.home_name, [d.home_R, d.home_H, d.home_E]]
  ].forEach(function(row){
    const side = row[0], line = row[1], logo = row[2], color = row[3], name = row[4], rhe = row[5];
    const isBatting = (side === 'away') === d.top_inning;
    const team = el('div', 'team');
    team.style.setProperty('--tc', color || '#c8102e');
    if (logo) {
      const img = document.createElement('img');
      img.src = logo; img.crossOrigin = 'anonymous';
      img.onerror = function(){ img.style.display = 'none'; };
      team.appendChild(img);
    }
    team.appendChild(el('span', '', name));
    grid.appendChild(team);
    line.forEach(function(v, i){
      const live = (d.innings[i] === d.inning) && isBatting && !d.game_final;
      const c = el('div', 'cell' + (live ? ' live' : (v === '' ? ' blank' : '')), v);
      grid.appendChild(c);
    });
    rhe.forEach(function(v, i){ grid.appendChild(el('div', 'cell rhe' + (i===0?' first':''), v)); });
  });
  const st = document.getElementById('status');
  st.textContent = d.game_final ? 'FINAL' : (d.top_inning ? 'TOP ' : 'BOT ') + d.inning;
  st.className = 'status' + (d.game_final ? ' final' : '');
  const spon = document.getElementById('sponsor');
  if (SPONSOR_LOGO) {
    document.getElementById('sponsor-img').src = SPONSOR_LOGO;
    spon.classList.remove('hidden');
  } else {
    spon.classList.add('hidden');
  }
  document.getElementById('wrap').className = (d.visible || debug) ? 'on' : '';
}
async function poll() {
  try { const r = await fetch('/api/linescore/state'); render(await r.json()); } catch (e) {}
  setTimeout(poll, 1000);
}
poll();
</script></body></html>"""
    return html, 200

@app.route('/api/team-assets')
def team_assets_endpoint():
    """Return resolved logos and brand colours for both teams."""
    return jsonify({
        'home': get_team_assets(game_state['home'].get('name', '')),
        'away': get_team_assets(game_state['away'].get('name', '')),
    })

@app.route('/api/team-assets-refresh', methods=['POST'])
def team_assets_refresh():
    refresh_team_assets()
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
    try:
        inning = int(data.get('inning', 0))
        runs   = max(0, int(data.get('runs', 0)))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'inning and runs must be numbers'})
    if inning < 1:
        return jsonify({'success': False, 'error': 'inning must be >= 1'})
    team = game_state[side]
    arr  = team.setdefault('inning_runs', [])
    while len(arr) < inning:
        arr.append(0)
    arr[inning - 1] = runs
    return jsonify({'success': True, 'inning_runs': arr})

@app.route('/api/linescore/show', methods=['POST'])
def linescore_show():
    game_state['linescore_visible'] = True
    return jsonify({'success': True})

@app.route('/api/linescore/hide', methods=['POST'])
def linescore_hide():
    game_state['linescore_visible'] = False
    return jsonify({'success': True})

@app.route('/api/linescore/state')
def linescore_state():
    ls = build_linescore()
    ls['visible'] = game_state.get('linescore_visible', False)
    return jsonify(ls)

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

@app.route('/api/pitching-season-refresh', methods=['POST'])
def pitching_season_refresh():
    """Force-reload pitching season stats from CBL API."""
    refresh_pitching_season_cache()
    return jsonify({'success': True, 'pitchers_loaded': len(_pitching_season_cache_full)})

@app.route('/api/warming-up/set', methods=['POST'])
def warming_up_set():
    """Set the current warming-up pitcher for the live overlay page."""
    data = request.json or {}
    name = data.get('name', '')
    name_parts = name.strip().split(' ')
    last  = name_parts.pop() if name_parts else ''
    first = ' '.join(name_parts)
    game_state['last_warming_up'] = {
        'name':            name,
        'number':          data.get('number', ''),
        'first_name':      first,
        'last_name':       last,
        'role':            data.get('role', 'Now Warming Up'),
        'team_name':       data.get('team_name', ''),
        'headshotUrl':     data.get('headshotUrl', ''),
        'accent_color':    data.get('accent_color', '#d1a940'),
        # Season stats
        'season_games':    data.get('season_games', 0),
        'season_w':        data.get('season_w', 0),
        'season_l':        data.get('season_l', 0),
        'season_era':      data.get('season_era', 0),
        'season_ip':       data.get('season_ip', '0.0'),
        'season_k':        data.get('season_k', 0),
        'season_bb':       data.get('season_bb', 0),
        'season_whip':     data.get('season_whip', 0),
        'season_saves':    data.get('season_saves', 0),
        'season_save_opp': data.get('season_save_opp', 0),
        # Tonight
        'strikeouts':      data.get('strikeouts', 0),
        'outs_recorded':   data.get('outs_recorded', 0),
        'visible':         data.get('visible', True),
    }
    return jsonify({'success': True})

@app.route('/api/warming-up/hide', methods=['POST'])
def warming_up_hide():
    """Hide the warming-up overlay."""
    game_state['last_warming_up']['visible'] = False
    return jsonify({'success': True})

@app.route('/api/warming-up/state', methods=['GET'])
def warming_up_state():
    """Return current warming-up state for the live overlay page to poll."""
    return jsonify(game_state.get('last_warming_up', {}))


# ── Preshow: player highlight graphics ───────────────────────────────────────
LAST_SEASON_FIELDS = ('season_gp', 'season_avg', 'season_obp', 'season_slg', 'season_ops', 'season_hr', 'season_rbi',
                      'season_h', 'season_runs', 'season_sb', 'season_2b', 'season_3b', 'season_bb')

@app.route('/api/highlight-batters', methods=['GET'])
def highlight_batters():
    """Return every batter on each team for the Preshow player picker, with
    their season batting line + headshot. Mirrors /api/warming-up-pitchers but
    for hitters. Anyone in tonight's lineup is flagged and sorted to the top.
    With ?season=last the same players carry last season's numbers.
    """
    if not _batting_season_loaded:
        _load_batting_season_stats()
    last = request.args.get('season') == 'last'
    if last and not load_last_season():
        return jsonify({'home': [], 'away': [], 'meta': {}, 'error': "Last season's stats could not be loaded"})

    result = {'home': [], 'away': [], 'meta': {}, 'season_year': season_year(LAST_SEASON if last else SUPABASE_SEASON)}
    for side in ['home', 'away']:
        team      = game_state[side]
        team_name = team.get('name', '')
        team_id   = _match_team(team_name, _batting_rosters)
        roster    = _batting_rosters.get(team_id, []) if team_id else []
        if last and not roster:            # before this season's rosters are out
            old_id = _match_team(team_name, _last_season_rosters[LAST_SEASON])
            roster = _last_season_rosters[LAST_SEASON].get(old_id, [])

        # Names in tonight's lineup, so we can flag + float them to the top
        in_lineup = {}
        for p in team.get('lineup', []):
            nm = (p.get('name') or '').strip().lower()
            if nm:
                in_lineup[nm] = p

        seen = set()
        out  = []

        def build(entry, number='', lineup_p=None):
            name = entry.get('fullName', '')
            career = find_career('batting', name) or {}
            if last:
                then = last_season_stats(name)
                # No line last season shows as dashes, not as a .000 average
                stats = then or {k: '\u2014' for k in LAST_SEASON_FIELDS}
                entry = {**entry, **{k: stats[k] for k in LAST_SEASON_FIELDS},
                         'headshotUrl': entry.get('headshotUrl') or (then or {}).get('headshotUrl', '')}
            return {
                'has_stats':    not last or then is not None,
                'name':         name,
                'number':       number or entry.get('number', '') or '',
                'position':     (lineup_p or {}).get('position', '') or entry.get('position', ''),
                'in_lineup':    lineup_p is not None,
                'headshot_url': entry.get('headshotUrl', ''),
                'logo_url':     entry.get('teamLogoUrl', ''),
                # Season (Supabase batting API)
                'season_gp':    entry.get('season_gp', 0),
                'season_avg':   entry.get('season_avg', '.000'),
                'season_obp':   entry.get('season_obp', '.000'),
                'season_slg':   entry.get('season_slg', '.000'),
                'season_ops':   entry.get('season_ops', '.000'),
                'season_hr':    entry.get('season_hr', 0),
                'season_rbi':   entry.get('season_rbi', 0),
                'season_h':     entry.get('season_h', 0),
                'season_r':     entry.get('season_runs', 0),
                'season_sb':    entry.get('season_sb', 0),
                'season_2b':    entry.get('season_2b', 0),
                'season_3b':    entry.get('season_3b', 0),
                'season_bb':    entry.get('season_bb', 0),
                # Career
                'career_seasons': career.get('career_seasons', 0),
                'career_games':   career.get('career_games', 0),
                'career_avg':     _avg_str(career.get('career_avg', 0)) if career else '.000',
                'career_hr':      career.get('career_hr', 0),
                'career_rbi':     career.get('career_rbi', 0),
                'career_h':       career.get('career_h', 0),
                'career_sb':      career.get('career_sb', 0),
            }

        # 1) Full CBL roster for this team
        for entry in roster:
            nm = entry.get('fullName', '')
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            lp = in_lineup.get(nm.lower())
            out.append(build(entry, (lp or {}).get('number', ''), lp))

        # 2) Anyone in tonight's lineup not in the API (call-ups, typos)
        for p in team.get('lineup', []):
            nm = (p.get('name') or '').strip()
            if not nm or nm.lower() in seen:
                continue
            seen.add(nm.lower())
            entry = fetch_batter_season_stats(nm) or {'fullName': nm}
            out.append(build(entry, p.get('number', ''), p))

        # Float tonight's lineup to the top, otherwise keep OPS order
        out.sort(key=lambda b: (not b['in_lineup'],))
        result[side] = out
        result['meta'][side] = {
            'team_name':     team_name,
            'team_id':       team_id or '',
            'roster_source': 'cbl' if roster else 'lineup',
            'count':         len(out),
        }
    return jsonify(result)

@app.route('/api/highlight/set', methods=['POST'])
def highlight_set():
    """Set the current player highlight for the live overlay page."""
    data = request.json or {}
    name = (data.get('name') or '').strip()
    parts = name.split(' ')
    last  = parts.pop() if parts else ''
    first = ' '.join(parts)
    game_state['last_highlight'] = {
        'name':          name,
        'number':        data.get('number', ''),
        'first_name':    first,
        'last_name':     last,
        'position':      data.get('position', ''),
        'role':          data.get('role', 'Player Spotlight'),
        'team_name':     data.get('team_name', ''),
        'headshot_url':  data.get('headshot_url', ''),
        'logo_url':      data.get('logo_url', ''),
        'accent_color':  data.get('accent_color', '#d1a940'),
        'season_gp':     data.get('season_gp', 0),
        'season_avg':    data.get('season_avg', '.000'),
        'season_obp':    data.get('season_obp', '.000'),
        'season_slg':    data.get('season_slg', '.000'),
        'season_ops':    data.get('season_ops', '.000'),
        'season_hr':     data.get('season_hr', 0),
        'season_rbi':    data.get('season_rbi', 0),
        'season_h':      data.get('season_h', 0),
        'season_r':      data.get('season_r', 0),
        'season_sb':     data.get('season_sb', 0),
        'season_2b':     data.get('season_2b', 0),
        'season_3b':     data.get('season_3b', 0),
        'season_bb':     data.get('season_bb', 0),
        'career_seasons':data.get('career_seasons', 0),
        'career_games':  data.get('career_games', 0),
        'career_avg':    data.get('career_avg', '.000'),
        'career_hr':     data.get('career_hr', 0),
        'career_rbi':    data.get('career_rbi', 0),
        'career_h':      data.get('career_h', 0),
        'career_sb':     data.get('career_sb', 0),
        'season_year':   data.get('season_year') or season_year(SUPABASE_SEASON),
        'visible':       data.get('visible', True),
    }
    return jsonify({'success': True})

@app.route('/api/highlight/hide', methods=['POST'])
def highlight_hide():
    game_state['last_highlight']['visible'] = False
    return jsonify({'success': True})

@app.route('/api/highlight/state', methods=['GET'])
def highlight_state():
    return jsonify(game_state.get('last_highlight', {}))

@app.route('/api/batting-season-refresh', methods=['POST'])
def batting_season_refresh():
    refresh_batting_season_cache()
    return jsonify({'success': True, 'batters_loaded': len(_batting_cache_full)})

@app.route('/warming-up.html')
def warming_up_page():
    """Live vMix browser source for warming-up card. Add ?debug=1 to always show."""
    return """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Teko:wght@500;600;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@700&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0;}
html,body{background:transparent;width:440px;overflow:hidden;}
.wu{width:440px;background:#e9ebee;border-radius:20px;padding:9px;box-shadow:0 30px 60px -20px rgba(0,0,0,.65);font-family:Inter,sans-serif;}
.wu-inner{border-radius:13px;overflow:hidden;background:#fff;}
.top{display:flex;height:52px;}
.badge{flex:0 0 44%;background:var(--c,#d1a940);display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:2px 6px;}
.wu-line{font-family:Teko,sans-serif;font-weight:700;font-size:19px;line-height:1.05;color:#fff;text-transform:uppercase;}
.brand{flex:1;background:#fff;display:flex;align-items:center;justify-content:center;padding:8px 14px;border-bottom:1px solid #e2e4e8;}
.brand span{font-size:12px;font-weight:700;color:#aaa;letter-spacing:.06em;text-transform:uppercase;}
.strip{background:#15181d;color:#c7cdd2;text-align:center;padding:5px 0;font-family:JetBrains Mono,monospace;font-size:10px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;}
.hero{position:relative;height:210px;overflow:hidden;background:var(--c,#d1a940);}
.bignum{position:absolute;left:-6px;bottom:-10px;font-family:Teko,sans-serif;font-size:195px;font-weight:700;color:rgba(255,255,255,.12);line-height:1;}
.hs{position:absolute;right:0;bottom:0;height:100%;object-fit:cover;object-position:top center;}
.plate{display:flex;align-items:stretch;}
.jnum{width:70px;flex-shrink:0;background:#15181d;color:#fff;font-family:Teko,sans-serif;font-weight:700;font-size:36px;display:flex;align-items:center;justify-content:center;}
.nbar{flex:1;background:var(--c,#d1a940);display:flex;flex-direction:column;justify-content:center;padding:4px 16px;min-width:0;}
.nbar .fn{font-family:Teko,sans-serif;font-weight:600;font-size:14px;letter-spacing:.1em;color:rgba(255,255,255,.85);text-transform:uppercase;line-height:1;}
.nbar .ln{font-family:Teko,sans-serif;font-weight:700;font-size:26px;color:#fff;text-transform:uppercase;line-height:1.08;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.grid{display:grid;grid-template-columns:repeat(4,1fr);}
.cell{background:#fff;padding:9px 4px 11px;text-align:center;border-right:1px solid #e2e4e8;border-bottom:1px solid #e2e4e8;}
.cell:nth-child(4n){border-right:none;}
.cell.alt{background:#eceef1;}
.cell:nth-child(n+5){border-bottom:none;}
.lbl{font-family:Inter,sans-serif;font-weight:700;font-size:9px;letter-spacing:.08em;color:#7d8590;text-transform:uppercase;margin-bottom:3px;}
.val{font-family:Teko,sans-serif;font-weight:700;font-size:24px;color:#1c1f24;line-height:1;}
.val.acc{color:var(--c,#c49030);}
#wrap{display:none;}
#wrap.on{display:block;}
</style></head><body>
<div id="wrap"><div class="wu" id="card"><div class="wu-inner">
  <div class="strip" id="strip">@@YEAR@@ SEASON</div>
  <div class="top">
    <div class="badge"><div class="wu-line" id="r1"></div><div class="wu-line" id="r2"></div></div>
    <div class="brand"><span id="tname"></span></div>
  </div>
  <div class="hero"><div class="bignum" id="bnum"></div><img class="hs" id="hs" src="" style="display:none" crossorigin="anonymous"></div>
  <div class="plate"><div class="jnum" id="jnum"></div><div class="nbar"><div class="fn" id="fn"></div><div class="ln" id="ln"></div></div></div>
  <div class="grid" id="grid"></div>
</div></div></div>
<script>
  const debug=new URLSearchParams(location.search).get("debug")==="1";
  function s(id,v){const e=document.getElementById(id);if(e)e.textContent=String(v??""||"");}
  function or(v,fb){return(v!==null&&v!==undefined&&v!=="")? v:fb;}
  function render(d){
    document.getElementById("card").style.setProperty("--c",d.accent_color||"#d1a940");
    const rw=(d.role||"Now Warming Up").split(" ");
    s("r1",rw[0]||""); s("r2",rw.slice(1).join(" ")||"");
    s("tname",d.team_name||""); s("bnum",d.number||""); s("jnum",d.number||"-");
    s("fn",d.first_name||""); s("ln",d.last_name||"");
    const hs=document.getElementById("hs");
    if(d.headshotUrl){hs.src=d.headshotUrl;hs.style.display="block";}else{hs.style.display="none";}
    const sv=(d.season_saves||0)>0||(d.season_save_opp||0)>0;
    const wl=(d.season_w!==undefined)?d.season_w+"-"+d.season_l:"\u2014";
    const k9=(d.season_ip&&parseFloat(d.season_ip)>0)?((d.season_k||0)/parseFloat(d.season_ip)*9).toFixed(1):"\u2014";
    const cells=sv?[
      {l:"G",v:or(d.season_games,"\u2014"),a:false},{l:"W-L",v:wl,a:false},
      {l:"IP",v:or(d.season_ip,"\u2014"),a:false},{l:"ERA",v:or(d.season_era,"\u2014"),a:true},
      {l:"WHIP",v:or(d.season_whip,"\u2014"),a:false},{l:"K",v:or(d.season_k,"\u2014"),a:true},
      {l:"BB",v:or(d.season_bb,"\u2014"),a:false},{l:"SV-OPP",v:(d.season_saves||0)+"-"+(d.season_save_opp||0),a:true}
    ]:[
      {l:"G",v:or(d.season_games,"\u2014"),a:false},{l:"W-L",v:wl,a:false},
      {l:"IP",v:or(d.season_ip,"\u2014"),a:false},{l:"ERA",v:or(d.season_era,"\u2014"),a:true},
      {l:"WHIP",v:or(d.season_whip,"\u2014"),a:false},{l:"K",v:or(d.season_k,"\u2014"),a:true},
      {l:"BB",v:or(d.season_bb,"\u2014"),a:false},{l:"K/9",v:k9,a:false}
    ];
    document.getElementById("grid").innerHTML=cells.map((c,i)=>
      `<div class="cell${i%2===1?" alt":""}"><div class="lbl">${c.l}</div><div class="val${c.a?" acc":""}">${c.v}</div></div>`
    ).join("");
    document.getElementById("wrap").className=(d.visible||debug)?"on":"";
  }
  async function poll(){try{const r=await fetch("/api/warming-up/state");render(await r.json());}catch(e){}setTimeout(poll,1000);}
  poll();
</script></body></html>""".replace('@@YEAR@@', season_year(SUPABASE_SEASON)), 200


@app.route('/highlight.html')
def highlight_page():
    """Live vMix browser source for the Preshow player highlight card.
    Add ?debug=1 to always show it. Transparent background for keying."""
    return """<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Teko:wght@500;600;700&family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@700&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box;margin:0;padding:0;}
html,body{background:transparent;width:460px;overflow:hidden;font-family:Inter,sans-serif;}
#wrap{display:none;padding:14px;}
#wrap.on{display:inline-block;}
.hl{width:432px;background:#e9ebee;border-radius:20px;padding:9px;box-shadow:0 30px 60px -20px rgba(0,0,0,.65);}
.hl-in{border-radius:13px;overflow:hidden;background:#fff;}
.strip{background:#15181d;color:#c7cdd2;text-align:center;padding:6px 0;font-family:JetBrains Mono,monospace;font-size:10px;font-weight:700;letter-spacing:.18em;text-transform:uppercase;}
.top{display:flex;height:52px;}
.badge{flex:0 0 46%;background:var(--c,#d1a940);display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:2px 6px;}
.badge .ln{font-family:Teko,sans-serif;font-weight:700;font-size:18px;line-height:1.05;color:#fff;text-transform:uppercase;letter-spacing:.02em;}
.brand{flex:1;background:#fff;display:flex;align-items:center;justify-content:center;padding:8px 14px;border-bottom:1px solid #e2e4e8;}
.brand span{font-size:12px;font-weight:700;color:#aaa;letter-spacing:.06em;text-transform:uppercase;text-align:center;}
.hero{position:relative;height:216px;overflow:hidden;background:var(--c,#d1a940);}
.bignum{position:absolute;left:-6px;bottom:-14px;font-family:Teko,sans-serif;font-size:200px;font-weight:700;color:rgba(255,255,255,.13);line-height:1;}
.hs{position:absolute;right:0;bottom:0;height:100%;object-fit:cover;object-position:top center;}
.plate{display:flex;align-items:stretch;}
.jnum{width:72px;flex-shrink:0;background:#15181d;color:#fff;font-family:Teko,sans-serif;font-weight:700;font-size:38px;display:flex;align-items:center;justify-content:center;}
.nbar{flex:1;background:var(--c,#d1a940);display:flex;flex-direction:column;justify-content:center;padding:4px 16px;min-width:0;}
.nbar .pos{font-family:Teko,sans-serif;font-weight:600;font-size:13px;letter-spacing:.1em;color:rgba(255,255,255,.85);text-transform:uppercase;line-height:1;}
.nbar .fn{font-family:Teko,sans-serif;font-weight:600;font-size:14px;letter-spacing:.08em;color:rgba(255,255,255,.9);text-transform:uppercase;line-height:1.05;}
.nbar .ln{font-family:Teko,sans-serif;font-weight:700;font-size:27px;color:#fff;text-transform:uppercase;line-height:1.08;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.seasonlbl{background:#eceef1;color:#7d8590;font-family:Inter,sans-serif;font-weight:700;font-size:9px;letter-spacing:.1em;text-transform:uppercase;padding:5px 12px;border-bottom:1px solid #e2e4e8;}
.grid{display:grid;grid-template-columns:repeat(4,1fr);}
.cell{background:#fff;padding:9px 4px 11px;text-align:center;border-right:1px solid #e6e8ec;border-bottom:1px solid #e6e8ec;}
.cell:nth-child(4n){border-right:none;}
.cell.alt{background:#f4f5f7;}
.lbl{font-family:Inter,sans-serif;font-weight:700;font-size:9px;letter-spacing:.06em;color:#7d8590;text-transform:uppercase;margin-bottom:3px;}
.val{font-family:Teko,sans-serif;font-weight:700;font-size:25px;color:#1c1f24;line-height:1;}
.val.acc{color:var(--c,#c49030);}
.careerbar{background:#15181d;color:#c7cdd2;display:flex;justify-content:space-around;padding:7px 10px;font-family:Teko,sans-serif;}
.careerbar .ci{text-align:center;}
.careerbar .cl{font-family:Inter,sans-serif;font-size:8px;font-weight:700;letter-spacing:.06em;color:#8b96a5;text-transform:uppercase;}
.careerbar .cv{font-size:19px;font-weight:700;color:#fff;line-height:1.1;}
</style></head><body>
<div id="wrap"><div class="hl" id="card"><div class="hl-in">
  <div class="strip" id="strip">@@YEAR@@ SEASON</div>
  <div class="top">
    <div class="badge"><div class="ln" id="r1"></div><div class="ln" id="r2"></div></div>
    <div class="brand"><span id="tname"></span></div>
  </div>
  <div class="hero"><div class="bignum" id="bnum"></div><img class="hs" id="hs" src="" style="display:none" crossorigin="anonymous"></div>
  <div class="plate">
    <div class="jnum" id="jnum"></div>
    <div class="nbar"><div class="fn" id="fn"></div><div class="ln" id="ln"></div></div>
  </div>
  <div class="seasonlbl">Season Batting</div>
  <div class="grid" id="grid"></div>
  <div class="careerbar" id="careerbar"></div>
</div></div></div>
<script>
  var debug = new URLSearchParams(location.search).get("debug") === "1";
  function s(id,v){var e=document.getElementById(id);if(e)e.textContent=(v===null||v===undefined)?"":String(v);}
  function cellHtml(lbl,val,alt,acc){
    return '<div class="cell'+(alt?' alt':'')+'"><div class="lbl">'+lbl+'</div><div class="val'+(acc?' acc':'')+'">'+(val===null||val===undefined||val===''?"\\u2014":val)+'</div></div>';
  }
  function careerHtml(lbl,val){
    return '<div class="ci"><div class="cl">'+lbl+'</div><div class="cv">'+(val===null||val===undefined||val===''?"\\u2014":val)+'</div></div>';
  }
  function render(d){
    document.getElementById("card").style.setProperty("--c", d.accent_color || "#d1a940");
    var role = (d.role || "Player Spotlight").split(" ");
    if(d.season_year) s("strip", d.season_year + " SEASON");
    s("r1", role[0] || "");
    s("r2", role.slice(1).join(" ") || "");
    s("tname", d.team_name || "");
    s("bnum", d.number || "");
    s("jnum", d.number || "\\u2013");
    s("fn", d.first_name || "");
    s("ln", d.last_name || "");
    var hs = document.getElementById("hs");
    if(d.headshot_url){hs.src=d.headshot_url;hs.style.display="block";}else{hs.style.display="none";}
    var cells = [
      cellHtml("AVG", d.season_avg, false, true),
      cellHtml("OBP", d.season_obp, true, false),
      cellHtml("SLG", d.season_slg, false, false),
      cellHtml("OPS", d.season_ops, true, true),
      cellHtml("HR", d.season_hr, false, true),
      cellHtml("RBI", d.season_rbi, true, false),
      cellHtml("H", d.season_h, false, false),
      cellHtml("SB", d.season_sb, true, false)
    ];
    document.getElementById("grid").innerHTML = cells.join("");
    var hasCareer = (d.career_games || 0) > 0 || (d.career_hr || 0) > 0 || (d.career_h || 0) > 0;
    var cb = document.getElementById("careerbar");
    if(hasCareer){
      cb.style.display = "flex";
      cb.innerHTML = [
        careerHtml("Career AVG", d.career_avg),
        careerHtml("Career H", d.career_h),
        careerHtml("Career HR", d.career_hr),
        careerHtml("Career RBI", d.career_rbi),
        careerHtml("Career SB", d.career_sb)
      ].join("");
    } else {
      cb.style.display = "none";
    }
    document.getElementById("wrap").className = (d.visible || debug) ? "on" : "";
  }
  function poll(){
    fetch("/api/highlight/state").then(function(r){return r.json();}).then(render).catch(function(){});
    setTimeout(poll, 1000);
  }
  poll();
</script></body></html>""".replace('@@YEAR@@', season_year(SUPABASE_SEASON)), 200


# ============================================================================
# ACTION ENDPOINTS
# ============================================================================

def count_pitch(**stats):
    """Add one pitch, plus any other stats, to whoever is pitching."""
    pitcher = active_pitcher()
    if pitcher:
        for stat, n in {'pitch_count': 1, **stats}.items():
            pitcher[stat] += n
    return pitcher

def charge_runs(runs):
    """Runs allowed by whoever is pitching."""
    pitcher = active_pitcher()
    if pitcher:
        pitcher['runs_allowed'] += runs

def add_out():
    """One more out, credited to the pitcher. Never goes past three."""
    if game_state['outs'] < 3:
        game_state['outs'] += 1
        pitcher = active_pitcher()
        if pitcher:
            pitcher['outs_recorded'] += 1

def clear_count():
    game_state['balls'] = game_state['strikes'] = 0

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
        with _advance_lock:
            if _advance is not waiting:
                return                 # undone, or already done by hand
            _advance = None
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

def inning_over():
    return jsonify({'success': False, 'error': 'Inning already over'})

@app.route('/api/ball', methods=['POST'])
def add_ball():
    save_state_to_history()
    game_state['balls'] += 1
    count_pitch(balls=1)
    if game_state['balls'] < 4:
        return jsonify({'success': True})
    return walk()

def walk():
    pitcher = active_pitcher()
    if pitcher:
        pitcher['walks'] += 1
    record_at_bat('BB')
    force_runners()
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
                                        'name': pitcher['name'], 'count': pitcher['strikeouts']}
    record_at_bat('K', is_out=not reached)
    clear_count()
    bug = slabs.bug()
    if not (bug['on'] and bug['strikeouts']):      # otherwise the scorebug plays it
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
    trigger_vmix_foul()
    return jsonify({'success': True})

@app.route('/api/hit', methods=['POST'])
def record_hit():
    save_state_to_history()
    bases = {'single': 1, 'double': 2, 'triple': 3, 'hr': 4}.get(request.json['type'], 1)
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
    runners = [r for r in game_state['bases'].values() if r]
    runs = 1 + len(runners)
    team['score']['R'] += runs
    credit_rbi(runs, batter)
    check_milestones_for_player(batter, delta_hr=1, delta_rbi=runs)
    for runner in runners:
        credit_run_to_runner(team, runner)
    batter['runs'] = batter.get('runs', 0) + 1
    check_milestones_for_player(batter, delta_r=1)
    game_state['bases'] = empty_bases()
    charge_runs(runs)

    side = 'away' if game_state['top_inning'] else 'home'
    bug = slabs.bug()
    if not (bug['on'] and bug['homeruns']):      # otherwise the scorebug plays it
        trigger_vmix_homerun(side)
    trigger_vmix_bases()
    # season_hr is the total before today; today's are in game_stats
    hr_num = (batter.get('season_hr') or 0) + batter['game_stats'].get('HR', 0)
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
    if game_state['outs'] >= 3:
        return inning_over()
    save_state_to_history()
    count_pitch()
    record_at_bat(result, is_out=True)
    if result == 'GIDP':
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
    if game_state['outs'] >= 3:
        return inning_over()
    out = bool((request.get_json(silent=True) or {}).get('out'))
    save_state_to_history()
    count_pitch(strikes=1)
    game_state['batter_done'] = True
    game_state['last_play'] = {'batter': batting_team()['current_batter_index'], 'result': 'IN_PLAY'}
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
    if game_state['outs'] >= 3:
        return inning_over()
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
        count_pitch()                   # an intentional walk is signalled, with no pitches thrown
    return walk()

@app.route('/api/hbp', methods=['POST'])
def record_hbp():
    save_state_to_history()
    count_pitch()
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
    save_state_to_history()
    data = request.json or {}
    from_base = data.get('from_base')          # where the runner who was thrown out came from
    count_pitch()
    record_at_bat('FC', is_out=True)
    clear_count()

    # If the batter was the one thrown out, the runners stay where they are
    if not data.get('batter_out', False):
        bases = game_state['bases']
        # Everyone behind the runner who was out moves up one
        if from_base == 'third':
            bases['third'] = bases['second']
        if from_base in ('second', 'third'):
            bases['second'] = bases['first']
        bases['first'] = batter_label()
    trigger_vmix_bases()
    return out_reply()

def score_runner(team, runner, batter):
    """One run in, with the RBI going to batter if there is one."""
    team['score']['R'] += 1
    charge_runs(1)
    credit_run_to_runner(team, runner)
    if batter:
        credit_rbi(1, batter)
        check_milestones_for_player(batter, delta_rbi=1)

@app.route('/api/move-runner', methods=['POST'])
def move_runner():
    """Move a runner from one base to the next, or score them from third. A steal of home
    (is_steal) or rbi: false scores the run without an RBI."""
    save_state_to_history()
    data = request.json
    from_base = data.get('from')   # 'first', 'second', 'third'
    to_base   = data.get('to')     # 'second', 'third', 'scores'
    runner = game_state['bases'].get(from_base)
    if not runner:
        return jsonify({'success': False, 'error': f'No runner on {from_base}'})
    game_state['bases'][from_base] = None
    team = batting_team()

    steal = data.get('is_steal')
    if steal:
        player = find_runner(team, runner)
        if player:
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
    save_state_to_history()
    game_state['bases'][request.json.get('base')] = None
    add_out()
    trigger_vmix_bases()
    if game_state['outs'] >= 3:
        game_state['batter_leads_off'] = not game_state.get('batter_done')
        return out_reply()
    return jsonify({'success': True})

@app.route('/api/remove-runner', methods=['POST'])
def remove_runner():
    """Take a runner off without recording an out."""
    save_state_to_history()
    game_state['bases'][request.json.get('base')] = None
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
        charge_runs(1)
    game_state['bases'] = {'first': None, 'second': bases['first'], 'third': bases['second']}
    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/toggle-base', methods=['POST'])
def toggle_base():
    save_state_to_history()
    data = request.json
    base = data.get('base')
    if base in game_state['bases']:
        if game_state['bases'][base]:
            game_state['bases'][base] = None
        else:
            # Use provided name or generic
            game_state['bases'][base] = data.get('name', 'Runner')
    trigger_vmix_bases()
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/clear-bases', methods=['POST'])
def clear_bases():
    save_state_to_history()
    game_state['bases'] = empty_bases()
    trigger_vmix_bases()
    return jsonify({'success': True})

@app.route('/api/set-pitch-count', methods=['POST'])
def set_pitch_count():
    save_state_to_history()
    pitcher = active_pitcher()
    if pitcher:
        pitcher['pitch_count'] = max(0, int(request.json.get('count', 0)))
    return jsonify({'success': True})

@app.route('/api/reset-count', methods=['POST'])
def reset_count():
    save_state_to_history()
    game_state['balls'] = 0
    game_state['strikes'] = 0
    return jsonify({'success': True})

@app.route('/api/reset-outs', methods=['POST'])
def reset_outs():
    save_state_to_history()
    game_state['outs'] = 0
    return jsonify({'success': True})

@app.route('/api/manual-inning', methods=['POST'])
def manual_inning():
    save_state_to_history()
    data = request.json
    game_state['last_half'] = None
    game_state['inning'] = data['inning']
    game_state['top_inning'] = data['top']
    game_state['outs'] = 0
    game_state['balls'] = 0
    game_state['strikes'] = 0
    game_state['bases'] = empty_bases()
    return jsonify({'success': True})

@app.route('/api/reset', methods=['POST'])
def reset_game():
    global undo_history
    cancel_advance()
    keep_unfinished()
    slabs.stars({})
    game_state['batter_done'] = game_state['batter_leads_off'] = False
    game_state['inning'] = 1
    game_state['top_inning'] = True
    game_state['outs'] = 0
    game_state['balls'] = 0
    game_state['strikes'] = 0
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
    game_state['last_homerun'] = {'type': '', 'batter_name': '', 'batter_number': '', 'season_hr': 0, 'team': ''}
    game_state['last_strikeout'] = None
    
    for team in [game_state['away'], game_state['home']]:
        for player in team['lineup']:
            for stat in ('at_bats', 'hits', 'plate_appearances', 'rbi', 'runs', 'sb'):
                player[stat] = 0
            player.pop('stats_locked', None)
            player.pop('live_hold', None)
            player['game_stats'] = empty_game_stats()
            player['at_bat_log'] = []
        team['inning_runs'], team['lob'] = [], 0
        team['substituted_players'] = []
        for pitcher in team['pitchers']:
            pitcher.pop('stats_locked', None)
            pitcher['pitch_count'] = 0
            pitcher['strikes'] = 0
            pitcher['balls'] = 0
            pitcher['outs_recorded'] = 0
            pitcher['strikeouts'] = 0
            pitcher['walks'] = 0
            pitcher['hits_allowed'] = 0
            pitcher['runs_allowed'] = 0
    
    game_state['last_play'] = None
    game_state['last_half'] = None

    # Next person to open the scoreboard lands on Game Setup; the live feed is
    # disconnected so yesterday's box score can't fill today's stats.
    setup_state().update(complete=False, first_pitch='')
    live_disconnect()

    # Clear undo history
    undo_history = []

    try:
        os.remove(AUTOSAVE_PATH)       # nothing to resume until the next game is set up
    except OSError:
        pass
    return jsonify({'success': True})

@app.route('/api/save-game', methods=['POST'])
def save_game():
    """Save current game to file"""
    try:
        return jsonify({'success': True, 'filename': f'{GAMES_DIR}/{write_saved_game(copy.deepcopy(game_state))}',
                        'game_id': game_state['game_id']})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/list-games', methods=['GET'])
def list_games():
    """List all saved games"""
    try:
        games = []
        for filename in os.listdir(GAMES_DIR):
            if filename.endswith('.json'):
                filepath = os.path.join(GAMES_DIR, filename)
                with open(filepath, 'r') as f:
                    data = json.load(f)
                    games.append({
                        'filename': filename,
                        'game_id': data.get('game_id'),
                        'game_date': data.get('game_date'),
                        'saved_at': data.get('saved_at'),
                        'away_team': data['away']['name'],
                        'home_team': data['home']['name'],
                        'away_score': data['away']['score']['R'],
                        'home_score': data['home']['score']['R'],
                        'final_inning': data['inning']
                    })
        
        # Sort by date, newest first
        games.sort(key=lambda x: x['saved_at'], reverse=True)
        return jsonify({'success': True, 'games': games})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/load-game/<game_id>', methods=['POST'])
def load_game(game_id):
    """Load a saved game by file name, or the latest save of a game ID."""
    try:
        files = [f for f in os.listdir(GAMES_DIR) if f.endswith('.json') and game_id in f]
        if not files:
            return jsonify({'success': False, 'error': 'Game not found'})
        latest = max(files, key=lambda f: os.path.getmtime(os.path.join(GAMES_DIR, f)))
        with open(os.path.join(GAMES_DIR, latest), encoding='utf-8') as f:
            state = json.load(f)
        keep_unfinished()
        restore_game(state)
        return jsonify({'success': True, 'message': 'Game loaded successfully'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/team-score', methods=['POST'])
def team_score():
    """Update score for a specific team (away or home)"""
    save_state_to_history()
    data = request.json
    team = game_state[data['team']]
    team['score'][data['stat']] = max(0, team['score'][data['stat']] + data['delta'])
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
    save_state_to_history()
    data = request.json
    team_key = 'away' if game_state['top_inning'] else 'home'
    idx = data.get('index', 0)
    if 0 <= idx < len(game_state[team_key]['lineup']):
        game_state['batter_done'] = False
        resume_advance()                # nothing to wait for now, unless the inning is over
        game_state[team_key]['current_batter_index'] = idx
        game_state['last_play'] = None
        game_state['balls'] = 0
        game_state['strikes'] = 0
    return jsonify({'success': True})

@app.route('/api/edit-player-stats', methods=['POST'])
def edit_player_stats():
    """Manually override a player's daily stats (emergency use)"""
    save_state_to_history()
    data = request.json
    team = data['team']
    index = data['index']
    player = game_state[team]['lineup'][index]
    if 'at_bats' in data: player['at_bats'] = int(data['at_bats'])
    if 'hits'    in data: player['hits']    = int(data['hits'])
    if 'rbi'     in data: player['rbi']     = int(data['rbi'])
    if 'runs'    in data: player['runs']    = int(data['runs'])
    if 'sb'      in data: player['sb']      = int(data['sb'])
    if 'game_stats' in data:
        for k, v in data['game_stats'].items():
            player['game_stats'][k] = int(v)

    # Rebuild the at-bat log so the game line reflects the corrected numbers
    rebuild_log(player, game_state['inning'], 'top' if game_state['top_inning'] else 'bottom')
    player['plate_appearances'] = sum(player['game_stats'].get(r, 0)
                                      for r in AB_RESULTS + NON_AB_RESULTS)
    # A hand correction stands until it is released from the live panel
    if live_status['enabled']:
        player['stats_locked'] = True

    return jsonify({'success': True})

@app.route('/api/edit-pitcher-stats', methods=['POST'])
def edit_pitcher_stats():
    """Manually override a pitcher's stats."""
    save_state_to_history()
    data = request.json
    team  = data.get('team')
    index = int(data.get('index', 0))
    pitchers = game_state[team]['pitchers']
    if index >= len(pitchers):
        return jsonify({'success': False, 'error': 'Pitcher not found'})
    p = pitchers[index]
    if 'pitch_count'   in data: p['pitch_count']   = int(data['pitch_count'])
    if 'strikes'       in data: p['strikes']        = int(data['strikes'])
    if 'balls'         in data: p['balls']           = int(data['balls'])
    if 'outs_recorded' in data: p['outs_recorded']  = int(data['outs_recorded'])
    if 'strikeouts'    in data: p['strikeouts']      = int(data['strikeouts'])
    if 'walks'         in data: p['walks']           = int(data['walks'])
    if 'hits_allowed'  in data: p['hits_allowed']    = int(data['hits_allowed'])
    if 'runs_allowed'  in data: p['runs_allowed']    = int(data['runs_allowed'])
    if live_status['enabled']:
        p['stats_locked'] = True
    return jsonify({'success': True})

@app.route('/api/add-player-entry', methods=['POST'])
def add_player_entry():
    """Bring in a substitute: a new pitcher, or a new hitter in the current batter's spot."""
    save_state_to_history()
    data = request.json
    team = game_state[data.get('team')]
    who = {'name': data.get('name', ''), 'number': data.get('number', '')}
    if data.get('role') == 'pitcher':
        team['pitchers'].append({**init_pitcher(), **who})
        team['current_pitcher_index'] = len(team['pitchers']) - 1
        threading.Thread(target=hydrate_pitcher, args=(team['pitchers'][-1],), daemon=True).start()
        clear_count()
    elif data.get('role') == 'batter':
        idx = team['current_batter_index']
        old = team['lineup'][idx]
        # The replaced player stays in the box score
        if old.get('name') or old.get('plate_appearances') or old.get('at_bats'):
            team.setdefault('substituted_players', []).append({
                **old, 'batting_order_slot': idx + 1, 'subbed_out_inning': game_state['inning'],
                'subbed_out_half': 'top' if game_state['top_inning'] else 'bottom'})
        player = {**init_player(), **who, 'position': data.get('position') or old.get('position', '')}
        with keep_runners(team):
            team['lineup'][idx] = player
        threading.Thread(target=hydrate_player, args=(player,), daemon=True).start()
        clear_count()
    return jsonify({'success': True})

@app.route('/api/game-line-mode', methods=['GET'])
def get_game_line_mode():
    return jsonify({'mode': game_line_mode})

@app.route('/api/game-line-mode', methods=['POST'])
def set_game_line_mode():
    global game_line_mode
    data = request.json
    game_line_mode = data.get('mode', 'full')
    return jsonify({'success': True, 'mode': game_line_mode})

def import_batters(side, batters):
    """Set a lineup from a file. Its season numbers win over the CBL's."""
    with keep_runners(game_state[side]):
        set_lineup(side, batters)
    jobs = []
    for player, entry in zip(game_state[side]['lineup'], batters):
        given = {k: v for k, v in entry.items() if k.startswith('season_') and v}
        player.update(given)
        jobs.append((player, given))
    def _hydrate():
        for player, given in jobs:
            hydrate_player(player)
            player.update(given)
    threading.Thread(target=_hydrate, daemon=True).start()

@app.route('/api/import-lineup', methods=['POST'])
def import_lineup():
    """Lineup from an uploaded CSV file, already split into players by the page."""
    batters = request.json['lineup'][:9]
    if not any(b.get('name') for b in batters):
        return jsonify({'success': False, 'error': 'No batters found in that file'})
    import_batters(request.json['team'], [{**b, 'season_hr': _num(b.get('season_hr'))} for b in batters])
    return jsonify({'success': True})

@app.route('/api/vmix-config/test', methods=['POST'])
def test_vmix_trigger():
    trigger_vmix_strikeout()
    return jsonify({'success': True})

@app.route('/api/vmix-config/test-foul', methods=['POST'])
def test_vmix_foul_trigger():
    trigger_vmix_foul()
    return jsonify({'success': True})

@app.route('/api/vmix-config/test-hr-home', methods=['POST'])
def test_vmix_hr_home():
    trigger_vmix_homerun('home')
    return jsonify({'success': True})

@app.route('/api/vmix-config/test-hr-away', methods=['POST'])
def test_vmix_hr_away():
    trigger_vmix_homerun('away')
    return jsonify({'success': True})

@app.route('/api/vmix-config', methods=['GET'])
def get_vmix_config():
    return jsonify(vmix_config)

@app.route('/api/vmix-config', methods=['POST'])
def set_vmix_config():
    data = request.json
    if 'strikeout_input' in data:
        vmix_config['strikeout_input'] = int(data['strikeout_input'])
    if 'strikeout_overlay_channel' in data:
        vmix_config['strikeout_overlay_channel'] = int(data['strikeout_overlay_channel'])
    if 'foul_input' in data:
        vmix_config['foul_input'] = int(data['foul_input'])
    if 'foul_overlay_channel' in data:
        vmix_config['foul_overlay_channel'] = int(data['foul_overlay_channel'])
    if 'homerun_home_input' in data:
        vmix_config['homerun_home_input'] = int(data['homerun_home_input'])
    if 'homerun_away_input' in data:
        vmix_config['homerun_away_input'] = int(data['homerun_away_input'])
    if 'homerun_overlay_channel' in data:
        vmix_config['homerun_overlay_channel'] = int(data['homerun_overlay_channel'])
    if 'scorebug_input' in data:
        vmix_config['scorebug_input'] = str(data['scorebug_input'])
    if 'enabled' in data:
        vmix_config['enabled'] = bool(data['enabled'])
    return jsonify({'success': True, 'config': vmix_config})

@app.route('/api/team-info', methods=['POST'])
def update_team_info():
    data = request.json
    game_state[data['team']][data['field']] = data['value']
    return jsonify({'success': True})

@app.route('/api/update-player', methods=['POST'])
def update_player():
    data = request.json
    player = game_state[data['team']]['lineup'][data['index']]
    renamed = data['field'] == 'name' and plain(data['value']) != plain(player.get('name'))
    with keep_runners(game_state[data['team']]):
        player[data['field']] = data['value']
    if renamed:
        # The old player's season and career numbers must not follow the new name
        player.update({k: v for k, v in init_player().items() if k.startswith(('season_', 'career_'))})
        threading.Thread(target=hydrate_player, args=(player,), daemon=True).start()
    return jsonify({'success': True})


@app.route('/api/update-pitcher', methods=['POST'])
def update_pitcher():
    data = request.json
    pitcher = game_state[data['team']]['pitchers'][data['index']]
    renamed = data['field'] == 'name' and plain(data['value']) != plain(pitcher.get('name'))
    pitcher[data['field']] = data['value']
    if renamed:
        for key in [k for k in pitcher if k.startswith(('season_', 'career_'))]:
            del pitcher[key]
        for key in [k for k in pitcher if k.startswith(('season_', 'career_'))]:
            del pitcher[key]
        pitcher.update(season_k=0, career_k=0, career_k_loaded=False)
        def _load():
            hydrate_pitcher(pitcher)
            check_pitcher_franchise_records(pitcher)
        threading.Thread(target=_load, daemon=True).start()
    return jsonify({'success': True})

@app.route('/api/add-pitcher', methods=['POST'])
def add_pitcher():
    data = request.json
    game_state[data['team']]['pitchers'].append(init_pitcher())
    return jsonify({'success': True})

@app.route('/api/next-batter', methods=['POST'])
def api_next_batter():
    """Advance to next batter"""
    # If a result already has the next batter waiting, this only brings that forward,
    # and it is undone together with the result
    if cancel_advance() is None:
        save_state_to_history()
    if game_state['outs'] >= 3:
        end_half_inning()               # the next batter is on the other team
    else:
        next_batter()
    return jsonify({'success': True})

@app.route('/api/change-inning', methods=['POST'])
def api_change_inning():
    if cancel_advance() != 'inning_change':
        save_state_to_history()
    end_half_inning()
    return jsonify({'success': True, 'game_final': game_state.get('game_final', False)})

def end_half_inning():
    """Change sides, or end the game when the home team leads after the top of the 9th or later."""
    if (game_state['top_inning'] and game_state['inning'] >= 9
            and game_state['home']['score']['R'] > game_state['away']['score']['R']):
        game_state['game_final'] = True
        finish_batter()
        count_left_on()
        game_state['outs'] = 0
        clear_count()
        game_state['bases'] = empty_bases()
        trigger_vmix_bases()
        threading.Thread(target=auto_save_final, daemon=True).start()
        print(f"[Game Final] Home leads after top of {game_state['inning']}, no bottom half needed")
    else:
        change_inning()

def finish_batter():
    """At the end of a half, move on to who leads off next time. A batter whose turn was cut
    short by a runner making the third out leads off again."""
    _live_wake.set()
    team = batting_team()
    if not game_state.get('batter_leads_off'):
        team['current_batter_index'] = (team['current_batter_index'] + 1) % 9
    game_state['batter_done'] = game_state['batter_leads_off'] = False

def record_at_bat(result, is_out=False, is_hit=False):
    """Give the current batter a result, and the pitcher the pitch that ended it."""
    pitcher = active_pitcher()
    # Every at-bat ends on a strike except a walk, whose balls are counted as they happen
    if pitcher and result != 'BB':
        pitcher['strikes'] = pitcher.get('strikes', 0) + 1

    team = batting_team()
    batter = team['lineup'][team['current_batter_index']]
    game_state['batter_done'] = True
    game_state['last_play'] = {'batter': team['current_batter_index'], 'result': result}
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
    for base, (player, spot) in on_base.items():
        if not any(p is player for p in team['lineup']):
            player = team['lineup'][spot]
        bases[base] = runner_label(team, player)


def force_runners(rbi=True):
    """Batter takes first; only runners who are forced move up."""
    team = batting_team()
    bases = game_state['bases']
    if all(bases.values()):
        team['score']['R'] += 1
        credit_run_to_runner(team, bases['third'])
        charge_runs(1)
        if rbi:
            credit_rbi(1, team['lineup'][team['current_batter_index']])
    if bases['first']:
        if bases['second']:
            bases['third'] = bases['second']
        bases['second'] = bases['first']
    bases['first'] = batter_label()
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
    runs = 0
    for i in (2, 1, 0):
        runner = game_state['bases'][order[i]]
        if not runner:
            continue
        if i + bases > 2:
            runs += 1
            credit_run_to_runner(team, runner)
        else:
            moved[order[i + bases]] = runner
    moved[order[bases - 1]] = batter_label()
    if runs:
        team['score']['R'] += runs
        charge_runs(runs)
        credit_rbi(runs, batter)
        check_milestones_for_player(batter, delta_rbi=runs)
    game_state['bases'] = moved
    clear_count()
    trigger_vmix_bases()

def next_batter():
    _live_wake.set()                    # look for the finished at-bat in the CBL box score now
    team = batting_team()
    game_state['batter_done'] = False
    if team['lineup']:
        team['current_batter_index'] = (team['current_batter_index'] + 1) % 9
    game_state['balls'] = 0
    game_state['strikes'] = 0

def auto_save_final():
    """Save the game to disk when it goes final."""
    try:
        print(f"[Game Final] Saved {write_saved_game({**copy.deepcopy(game_state), 'game_final': True}, 'FINAL')}")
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
    game_state['bases'] = empty_bases()
    trigger_vmix_bases()

    game_state['top_inning'] = was_bottom
    if was_bottom:
        game_state['inning'] += 1
    game_state['last_half'] = {'inning': ended, 'top': not was_bottom, 'next': batting_team()['current_batter_index']}

    away_runs, home_runs = game_state['away']['score']['R'], game_state['home']['score']['R']
    game_state['game_final'] = was_bottom and ended >= 9 and home_runs != away_runs
    if game_state['game_final']:
        threading.Thread(target=auto_save_final, daemon=True).start()
        print(f"[Game Final] {game_state['away']['name']} {away_runs} - {game_state['home']['name']} {home_runs}")


# ============================================================================
# CURRENT BATTER GRAPHIC
# One data source that follows whoever is up. The operator picks which numbers
# it shows and whether the graphic uses the full or the single-line layout.
# ============================================================================
STAT_PICKS = ['AVG', 'OBP', 'SLG', 'OPS', 'HR', 'RBI', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G']
STAT_SOURCES = ('season', 'last_season', 'career', 'today')
MAX_STAT_SLOTS = 4
STAT_ROWS = 6                  # rows in the file; 5 and 6 stay blank so the rows after them don't move in vMix
NO_STAT = '-'

batter_graphic = {
    'source': 'season',
    'stats':  ['AVG', 'HR', 'RBI', 'OPS'],
    'layout': 'full',          # 'full' or 'single'
    **{k: v for k, v in (_cfg.get('batter_graphic') or {}).items() if k in ('source', 'stats', 'layout')},
}
batter_graphic['stats'] = batter_graphic['stats'][:MAX_STAT_SLOTS]

_last_season_cache = {}        # season -> stats by lower-case name
_last_season_rosters = {}      # season -> players by team
_last_season_tried = {}        # season -> time of last attempt

def load_last_season():
    season = LAST_SEASON
    if season not in _last_season_cache:
        loaded = _fetch_batting_season(season)
        if loaded:
            _last_season_rosters[season] = loaded[0]
            _last_season_cache[season] = {plain(n): st for n, st in loaded[1].items()}
    return season in _last_season_cache

def last_season_stats(name):
    """Last season's line for a player, or None.

    vMix polls the batter file several times a second, so this never waits on
    the network: the first call starts a background load.
    """
    season = LAST_SEASON
    if season not in _last_season_cache:
        if time.time() - _last_season_tried.get(season, 0) > 60:
            _last_season_tried[season] = time.time()
            threading.Thread(target=load_last_season, daemon=True).start()
        return None
    return _last_season_cache[season].get(plain(name))

def current_batter():
    """(side, player) for whoever is up."""
    side = 'away' if game_state['top_inning'] else 'home'
    team = game_state[side]
    if not team['lineup']:
        return side, None
    return side, team['lineup'][team['current_batter_index'] % len(team['lineup'])]

def batter_stat_line(p, source):
    """Every pickable stat for one source. Unknown values come back as '-'."""
    gs = p.get('game_stats', {})
    today = {'AB': p.get('at_bats', 0), 'H': p.get('hits', 0), 'R': p.get('runs', 0),
             'RBI': p.get('rbi', 0), 'SB': p.get('sb', 0), '2B': gs.get('2B', 0),
             '3B': gs.get('3B', 0), 'HR': gs.get('HR', 0), 'BB': gs.get('BB', 0), 'G': 1}
    today = {k: v or 0 for k, v in today.items()}
    line = dict.fromkeys(STAT_PICKS, NO_STAT)

    if source == 'today' or (source == 'season' and _prev_active(p)):
        # The rate helpers read season_* too, so give them today's numbers alone
        only_today = {k: v for k, v in p.items() if not k.startswith('season_') and k != 'prev_team'}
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
        st = last_season_stats(p.get('name'))
        if st:
            line.update({'AVG': st['season_avg'], 'OBP': st['season_obp'], 'SLG': st['season_slg'],
                         'OPS': st['season_ops'], 'HR': st['season_hr'], 'RBI': st['season_rbi'],
                         'H': st['season_h'], '2B': st['season_2b'], '3B': st['season_3b'],
                         'R': st['season_runs'], 'SB': st['season_sb'], 'BB': st['season_bb'],
                         'AB': st['season_ab'], 'G': st['season_gp']})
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

def headshot_path(team, name):
    """An uploaded headshot if there is one, otherwise the CBL's, with the background removed."""
    if not name:
        return ''
    saved = team_library.find(team['name'])
    shot = team_library.headshot(saved['id'], name) if saved else None
    source = shot['path'] if shot else next(
        (e['headshotUrl'] for e in (_batting_cache_full.get(name.lower()), _pitching_season_cache_full.get(name.lower()))
         if e and e.get('headshotUrl')), '')
    return headshots.ready(source, name)

def vmix_logo(team_name):
    """The team's logo as something vMix can load: the uploaded file on disk, or the CBL's web address."""
    asset = first_asset(team_library.find(team_name), 'logo')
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
        first, _, last = name.rpartition(' ')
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

def commentary_batter(team, p, tag='', status='', base=''):
    today, season = batter_stat_line(p, 'today'), batter_stat_line(p, 'season')
    return {'name': p.get('name', ''), 'number': p.get('number', ''), 'position': p.get('position', ''),
            'tag': tag, 'status': status, 'base': base,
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
            pitchers.append({'name': p['name'], 'number': p.get('number', ''), 'status': 'arm' if p is pitching else '',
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
    brand = get_team_assets(team['name'])
    return {'name': team['name'], 'abbr': team['abbr'], 'colour': brand['primary'], 'logo': brand['logo'],
            'r': team['score']['R'], 'h': team['score']['H'], 'e': team['score']['E'],
            'batters': batters, 'pitchers': pitchers, 'focus': focus}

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
    return jsonify({'away': commentary_team('away', up_side), 'home': commentary_team('home', up_side),
                    'period': period, 'count': count, 'inning': g['inning'], 'top': top,
                    'final': bool(g.get('game_final')), 'bases': g['bases'] if outs < 3 else empty_bases(), 'note': note,
                    'line': {'innings': line['innings'], 'away': line['away_line'], 'home': line['home_line']}})

def current_batter_fields():
    """Field/value pairs behind /api/currentbatter.*"""
    side, p = current_batter()
    p = p or init_lineup()[0]
    team = game_state[side]
    gs = p.get('game_stats', {})
    source, stats = batter_graphic['source'], batter_graphic['stats']
    picked = batter_stat_line(p, source)
    season = batter_stat_line(p, 'season')
    name = (p.get('name') or '').strip()
    first, _, last = name.rpartition(' ')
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
        'stat_title': batter_stat_title(p, source, picked),
    }
    # Always write every slot, so vMix clears the ones not in use
    for i in range(STAT_ROWS):
        stat = stats[i] if i < len(stats) else None
        fields[f'stat_headline_{i+1}'] = stat or ''
        fields[f'stat_{i+1}'] = picked[stat] if stat else ''
    fields['single_line'] = game_line if source == 'today' else '   '.join(
        f'{picked[s]} {s}' for s in stats if picked[s] != NO_STAT)
    fields['lt_bar'] = (build_lt_bar(p) if source == 'season' else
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
    return jsonify({**batter_graphic, 'picks': STAT_PICKS, 'max_slots': MAX_STAT_SLOTS,
                    'preview': current_batter_fields()})

@app.route('/api/batter-graphic', methods=['POST'])
def set_batter_graphic():
    """Change the stat source, the stats shown, or the layout."""
    data = request.json or {}
    if 'source' in data and data['source'] not in STAT_SOURCES:
        return jsonify({'success': False, 'error': 'Unknown stat source'}), 400
    if 'layout' in data and data['layout'] not in ('full', 'single'):
        return jsonify({'success': False, 'error': 'Unknown layout'}), 400
    if 'stats' in data:
        stats = data['stats']
        if (not isinstance(stats, list) or not 1 <= len(stats) <= MAX_STAT_SLOTS
                or any(st not in STAT_PICKS for st in stats) or len(set(stats)) != len(stats)):
            return jsonify({'success': False, 'error': f'Pick 1 to {MAX_STAT_SLOTS} stats'}), 400
    batter_graphic.update({k: data[k] for k in ('source', 'stats', 'layout') if k in data})
    save_config({'batter_graphic': batter_graphic})
    # Picking a layout always sends its commands, even if already selected, so
    # the operator can tap again if vMix was not ready the first time.
    vmix = None
    if 'layout' in data:
        vmix = send_vmix_commands(vmix_config['single_line_commands' if data['layout'] == 'single'
                                              else 'full_layout_commands'])
    return jsonify({'success': True, **batter_graphic, 'vmix': vmix, 'preview': current_batter_fields()})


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

@app.route('/api/teams', methods=['GET'])
def list_teams():
    """Saved teams first, then CBL teams that have not been saved yet."""
    teams = team_library.list()
    have = {name_key(t['name']) for t in teams}
    known = ({t['teamId']: (t['teamName'], CBL_TEAM_NAMES.get(t['teamId'], ('', ''))[1]) for t in _team_assets.values()}
             or CBL_TEAM_NAMES)
    for tid, (name, abbr) in sorted(known.items(), key=lambda kv: kv[1][0]):
        if name and name_key(name) not in have:
            colors = CBL_TEAM_COLORS.get(tid, DEFAULT_TEAM_COLORS)
            teams.append({'id': '', 'name': name, 'abbr': abbr or name[:3].upper(), 'saved': False,
                          'primary': colors['primary'], 'secondary': colors['secondary'], 'assets': [],
                          'feed_logo': _team_assets.get(tid, {}).get('logo', '')})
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
    try:
        asset = team_library.add_asset(team_id, upload, request.form.get('kind', 'other'),
                                       request.form.get('label', ''))
        return jsonify({'success': True, 'asset': asset})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/teams/<team_id>/assets/<asset_id>', methods=['DELETE'])
def delete_team_asset(team_id, asset_id):
    return jsonify({'success': team_library.delete_asset(team_id, asset_id)})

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
    return bool(load_config().get('anthropic_api_key') or os.environ.get('ANTHROPIC_API_KEY'))

BATTER_SEASON_KEYS = ('season_hr', 'season_avg', 'season_ops', 'season_rbi', 'season_obp', 'season_ab', 'season_h',
                      'season_2b', 'season_3b', 'season_bb', 'season_hbp', 'season_gp', 'season_sb')

def batter_season_fields(st):
    return {**{k: st[k] for k in BATTER_SEASON_KEYS}, 'season_r': st['season_runs']}

def hydrate_player(p):
    """Fill in season and career numbers for a player known only by name."""
    name = p.get('name')
    if not name:
        return
    if not p.get('season_ab'):
        st = fetch_batter_season_stats(name)
        if st:
            p.update(batter_season_fields(st))
    if not p.get('career_loaded'):
        p.update(find_career('batting', name) or {})
        p['career_loaded'] = 'batting' in _career      # try again later if the CBL was down

PITCHER_SEASON_KEYS = ('season_w', 'season_l', 'season_era', 'season_whip', 'season_ip', 'season_k', 'season_bb',
                       'season_games', 'season_gs', 'season_saves')

def hydrate_pitcher(p):
    name = p.get('name')
    if not name:
        return
    if not p.get('career_k_loaded'):
        p.update(find_career('pitching', name) or {})
        p['career_k_loaded'] = 'pitching' in _career
    if 'season_era' not in p:           # try again later if the CBL was down
        st = fetch_pitcher_season_stats(name) or {}
        p.update({k: st[k] for k in PITCHER_SEASON_KEYS if k in st})

def set_lineup(side, batters):
    """Set the batting order. Anyone already in the lineup keeps today's stats."""
    team = game_state[side]
    current = {plain(p.get('name')): p for p in team['lineup'] if p.get('name')}
    lineup = []
    for blank, entry in zip(init_lineup(), batters + [{}] * 9):
        name = (entry.get('name') or '').strip()
        player = current.pop(plain(name), blank) if name else blank
        player.update(name=name, number=str(entry.get('number') or '').strip(),
                      position=(entry.get('position') or '').strip().upper())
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
    pitchers = game_state[side]['pitchers']
    index = next((i for i, p in enumerate(pitchers) if plain(p.get('name')) == plain(name)), None)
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
    umps = setup.setdefault('umpires', {})
    for spot in UMPIRE_SPOTS:
        umps.setdefault(spot, '')
    crew = setup.setdefault('broadcasters', [])
    while len(crew) < 2:
        crew.append({'name': '', 'role': 'Play-by-Play' if not crew else 'Colour Commentary'})
    return setup

@app.route('/api/game-setup', methods=['GET'])
def get_game_setup():
    out = {'setup': setup_state(), 'photo_reader_ready': photo_reader_ready()}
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
        out['home']['name'] = cfg.get('team_name', '')
        out['home']['abbr'] = cfg.get('home_team_abbrev', '')
    if out['away']['name'] == 'Away':
        out['away']['name'] = out['away']['abbr'] = ''
    return jsonify(out)

@app.route('/api/game-setup', methods=['POST'])
def save_game_setup():
    data = request.json or {}
    for side in ('away', 'home'):
        if not ((data.get(side) or {}).get('name') or '').strip():
            return jsonify({'success': False, 'error': f'Choose the {side} team'}), 400
        names = [plain(b.get('name')) for b in data[side].get('lineup', []) if b.get('name')]
        if len(names) != len(set(names)):
            return jsonify({'success': False, 'error': f'The same player is in the {side} lineup twice'}), 400

    save_state_to_history()
    setup = setup_state()
    for side in ('away', 'home'):
        entry = data[side]
        name = entry['name'].strip()
        game_state[side]['name'] = name
        game_state[side]['abbr'] = (entry.get('abbr') or name[:3]).strip().upper()[:4]
        with keep_runners(game_state[side]):
            set_lineup(side, entry.get('lineup', []))
        set_starting_pitcher(side, entry.get('pitcher') or {})
    setup['umpires'] = {s: str((data.get('umpires') or {}).get(s) or '').strip() for s in UMPIRE_SPOTS}
    if 'first_pitch' in data:
        pitch = str(data['first_pitch'] or '').strip()
        setup['first_pitch'] = pitch if weather.first_pitch_time(pitch) else ''
    crew = (data.get('broadcasters') or [])[:2] + [{}, {}]
    setup['broadcasters'] = [{'name': str(c.get('name') or '').strip(), 'role': str(c.get('role') or '').strip()}
                             for c in crew[:2]]
    setup['complete'] = True

    batters = [p for side in ('away', 'home') for p in game_state[side]['lineup']]
    pitchers = [p for side in ('away', 'home') for p in game_state[side]['pitchers']]
    def _hydrate():
        for p in batters:  hydrate_player(p)
        for p in pitchers: hydrate_pitcher(p)
        for side in ('away', 'home'):        # so they are ready before vMix asks
            for p in game_state[side]['lineup'] + game_state[side]['pitchers']:
                headshot_path(game_state[side], p.get('name') or '')
        last_season_stats('')      # start loading last season before it is needed
    threading.Thread(target=_hydrate, daemon=True).start()
    return jsonify({'success': True})

def _team_roster(team_name):
    """Everyone the CBL lists for a team this season: {name: position}."""
    if not _batting_season_loaded:
        _load_batting_season_stats()
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()
    roster = {e['fullName']: 'P' for e in _pitching_rosters.get(_match_team(team_name, _pitching_rosters), [])}
    roster.update({e['fullName']: e.get('position', '')
                   for e in _batting_rosters.get(_match_team(team_name, _batting_rosters), [])})
    return roster

_jersey_cache = {}      # (team, season) -> (time, {name: number})

@app.route('/api/roster')
def team_roster():
    """Names and numbers to suggest while typing a lineup."""
    team_name = request.args.get('team', '').strip()
    return jsonify({'success': True, 'players': roster_players(team_name) if team_name else []})

def roster_players(team_name):
    roster = _team_roster(team_name)
    saved_at, numbers = _jersey_cache.get((team_name, SUPABASE_SEASON), (0, {}))
    if time.time() - saved_at > 600:
        try:
            numbers = cbl_feed.jersey_numbers(team_name, SUPABASE_SEASON)
            _jersey_cache[(team_name, SUPABASE_SEASON)] = (time.time(), numbers)
        except cbl_feed.FeedError as e:
            print(f'[Roster] {e}')         # names still work without numbers
    return [{'name': n, 'number': numbers.get(n, ''), 'position': roster.get(n, '')}
            for n in sorted(set(roster) | set(numbers))]

def _game_started():
    return (game_state['inning'] > 1 or not game_state['top_inning']
            or any(game_state[k] for k in ('balls', 'strikes', 'outs'))
            or any(p.get('plate_appearances') or p.get('at_bats')
                   for side in ('away', 'home') for p in game_state[side]['lineup'])
            or any(p.get('pitch_count') for side in ('away', 'home') for p in game_state[side]['pitchers']))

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
    first, _, last = name.rpartition(' ')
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

def around_the_league():
    """Today's games apart from this one, by start time."""
    ours = {_norm_team_id(game_state[s]['name']) for s in ('away', 'home')}
    games = [g for g in league.games() if {_norm_team_id(g['away']), _norm_team_id(g['home'])} != ours]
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
    return str(load_config().get('schedule_sheet') or '').strip()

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
    us = get_team_assets(load_config().get('team_name', ''))['teamName']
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
_season_tried = {}             # what -> time of last attempt

def _in_background(what, load):
    """Start a load at most once a minute, so vMix never waits on the network."""
    if time.time() - _season_tried.get(what, 0) > 60:
        _season_tried[what] = time.time()
        threading.Thread(target=load, daemon=True).start()

def last_season_pitching(name):
    season = LAST_SEASON
    if season not in _last_season_arms:
        def load():
            loaded = _fetch_pitching_season(season)
            if loaded:
                _last_season_arms[season] = {plain(n): st for n, st in loaded[1].items()}
        _in_background(('pitching', season), load)
        return None
    return _last_season_arms[season].get(plain(name))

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
    p, key = {'name': name}, name.strip().lower()
    if role == 'bat':
        if not _batting_season_loaded:
            _in_background(('batting', SUPABASE_SEASON), _load_batting_season_stats)
        st = _batting_cache_full.get(key)
        if st:
            p.update(batter_season_fields(st))
    else:
        if not _pitching_season_cache_loaded:
            _in_background(('pitching', SUPABASE_SEASON), _load_pitching_season_stats)
        p.update(_pitching_season_cache_full.get(key) or {})
    kind = 'batting' if role == 'bat' else 'pitching'
    if career_ready(kind):
        p.update(find_career(kind, name) or {})
    return p

def pitcher_stat_line(p, source):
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
    st = (last_season_pitching(p.get('name')) or {}) if source == 'last_season' else p
    return {} if 'season_era' not in st else {
        'W-L': record(st.get('season_w'), st.get('season_l')), 'ERA': f"{st['season_era'] or 0:.2f}",
        'WHIP': f"{st.get('season_whip') or 0:.2f}", 'K': st.get('season_k') or 0, 'BB': st.get('season_bb') or 0,
        'IP': st.get('season_ip') or '0.0', 'G': st.get('season_games') or 0, 'GS': st.get('season_gs') or 0,
        'SV': st.get('season_saves') or 0}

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
                     'Run diff': None if diff is None else f'{diff:+d}' if diff else '0'})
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
            'career': 'Career', 'today': 'Today'}

def slab_values(slab, source, subject):
    """{pick: value} for whoever is on it."""
    team_name, _, p, in_game = subject
    role = graphics.role_of(slab)
    if role == 'team':
        return team_stat_line(team_name, source)
    if source == 'today' and not in_game:
        return {}
    if role == 'pitch':
        return pitcher_stat_line(p, source)
    if source == 'season' and 'season_ab' not in p and not p.get('plate_appearances'):
        return {}               # nothing from the CBL yet, which is not the same as hitting .000
    values = batter_stat_line(p, source)
    return {**values, 'H-AB': f"{values['H']}-{values['AB']}", 'K': (p.get('game_stats') or {}).get('K') or 0}

def slab_fields(slab):
    """Everything on the slab. The same fields every time, blank when there is nothing to show."""
    fields = dict.fromkeys(('type', 'header', 'name', 'first_name', 'last_name', 'position', 'number', 'headshot', 'team',
                            'team_abbr', 'team_colour', 'team_colour_2', 'team_logo'), '')
    for i in range(1, graphics.LINES + 1):
        fields.update(dict.fromkeys([f'line_{i}', f'line_{i}_title'] + [
            f'line_{i}_{part}_{n}' for n in range(1, graphics.STATS_PER_LINE + 1) for part in ('value', 'label')], ''))
    if not slab or slab['design'] not in graphics.ONE_SUBJECT:
        return fields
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
    titles = source_titles()
    used = {line['source'] for line in slab['lines'] if line['kind'] == 'stats' and line['stats']}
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
    return source if not source or source.startswith(('http://', 'https://')) else '/api/graphics/picture?path=' + quote(source, safe='')

GRAPHIC_IMAGES = os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), 'graphic_images')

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
    os.replace(part, path)

def circle_logo(team_name, source=''):
    """A team's logo without its see-through border. The original stands in until the trimmed one is made."""
    source = source or vmix_logo(team_name)
    if not source:
        return ''
    stamp = os.path.getmtime(source) if os.path.isfile(source) else ''
    path = os.path.join(GRAPHIC_IMAGES, f'logo-{hashlib.sha1(f"{source} {stamp}".encode()).hexdigest()[:12]}.png')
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
    if teams == _bullpens or not _pitching_season_cache_loaded:
        return
    _bullpens = teams
    for name in teams:
        for entry in _pitching_rosters.get(_match_team(name, _pitching_rosters)) or []:
            headshot_path({'name': name}, entry['fullName'])

def cut_out(path):
    """A headshot only once its background is gone. A photo with sky behind it looks wrong on the slab, so the logo fills in."""
    return path if path and os.path.realpath(path).startswith(os.path.realpath(headshots.root) + os.sep) else ''

def sponsor_picture(slab):
    return web_picture(next((s['logo'] for s in sponsors.all(game_state['inning']) if s['id'] == slab['sponsor']), ''))

def on_air_colour(team_name):
    colour = get_team_assets(team_name)['primary'] or '#242432'
    return SLAB_COLOURS.get(colour.lower(), colour)

def split_team(name):
    """('Chatham-Kent', 'Barnstormers')"""
    first, _, rest = (name or '').partition(' ')
    return (first, rest) if rest else ('', first)

def split_name(name):
    """('Eduardo', 'De Oleo')"""
    words = (name or '').split()
    at = len(words) - 1
    while at > 1 and words[at - 1].lower() in ('de', 'del', 'la', 'las', 'los', 'da', 'dos', 'van', 'von', 'der', 'den', 'st.'):
        at -= 1
    if at > 1 and words[at].rstrip('.').lower() in ('jr', 'sr', 'ii', 'iii', 'iv'):
        at -= 1
    return ' '.join(words[:max(at, 0)]), ' '.join(words[max(at, 0):])

def team_record(name):
    return str(team_stat_line(name, 'season').get('Record') or '')

def nice_date(text):
    """Friday, May 14th, 2027 from the game date, or '' if it can't be read."""
    day = schedule_sheet.read_date(str(text or ''), datetime.now().date())
    return f'{schedule_sheet.date_text(day)}, {day.year}' if day else ''

class NothingToShow(ValueError):
    """Why a graphic can't go up yet, for the operator."""

def build_graphic(slab):
    """What the on-air page draws. Raises NothingToShow with the reason when it would be empty."""
    design = slab['design']
    graphic = {'slab': slab_graphic, 'text_slab': slab_graphic, 'stats': slab_graphic, 'info': slab_graphic, 'pitchers': pitchers_graphic,
               'matchup': matchup_graphic, 'lineup': lineup_graphic, 'series': series_graphic, 'week': week_graphic, 'event': event_graphic, 'crew': crew_graphic,
               'due': due_graphic, 'change': change_graphic, 'star': star_graphic}[design](slab)
    graphic.update(design=design, sponsor=sponsor_picture(slab))
    return graphic

def slab_graphic(slab):
    """One player or team: up to three rows (four on the lower third), each a stat or a line of words."""
    fields = slab_fields(slab)
    if not fields['name']:
        raise NothingToShow('There is nobody to show yet')
    role, most = graphics.role_of(slab), graphics.MOST_STATS.get(slab['design'], graphics.LINES)
    sources = {line['source'] for line in slab['lines'] if line['kind'] == 'stats' and line['stats']}
    titles = source_titles()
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
        tab = titles[source]
        games = slab_values(slab, source, seen).get('G') if source != 'today' and role != 'team' else 0
        if games:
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
           'headshot': '' if team else web_picture(cut_out(fields['headshot']))}
    if slab['design'] == 'info':
        found = people.details(fields['name'], fields['team'])
        if not found:
            raise NothingToShow(f"The CBL has no height, weight or hometown for {fields['name']}")
        out['line1'] = '     '.join(x for x in (found['height'], found['weight']) if x)
        out['line2'] = f"Hometown: {found['hometown']}" if found['hometown'] else ''
    out['key'] = [out['team'], fields['name'], *(r.get('label') or r['text'] for r in out['rows'])]
    return out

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
        out[f'{side}_shot'] = web_picture(cut_out(headshot_path({'name': team_name}, p['name'])))
        out['key'].append(p['name'])
    out['title'] = slab['text']['title'] or 'Starting Pitchers'
    out['note'] = f'{season_year(SUPABASE_SEASON if source == "season" else LAST_SEASON)} Regular Season'
    return out

def lineup_graphic(slab):
    """The batting order, and whoever starts at each position on the field. A position nobody is listed at has no card."""
    side = slab['side']
    team_name = both_teams()[side]
    batters = [p for p in starting_lineup(side) if p['name']]
    if not batters:
        raise NothingToShow(f'{team_name} has no lineup yet')
    out = {'team': team_name, 'colour': on_air_colour(team_name), 'logo': circle_logo(team_name), 'head1': 'STARTING', 'head2': 'LINEUP',
           'title': 'DEFENSIVE LINEUP', 'rows': [{k: p[k].upper() if k == 'position' else p[k] for k in ('number', 'name', 'position')} for p in batters]}
    pitcher = starting_pitcher_row(side)
    cards = {p['position'].upper(): p for p in reversed(batters)}       # the first one listed wins
    if pitcher['name']:
        cards['P'] = pitcher
    for spot in ('P', 'C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF', 'DH'):
        p = cards.get(spot)
        if p:
            first, last = split_name(p['name'])
            out.update({f'f{spot.lower()}_{k}': v for k, v in (('first', first), ('last', last), ('number', p['number']), (
                'shot', web_picture(cut_out(headshot_path({'name': team_name}, p['name'])))))})
    out['key'] = [team_name, *(p['name'] for p in batters)]
    return out

def matchup_graphic(slab):
    names, text = both_teams(), slab['text']
    out = {'key': list(names.values())}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_record'] = team_record(team_name)
        out[f'{side}_logo'] = circle_logo(team_name)
    stadium, city = people.stadium(names['home'])
    out.update(title=text['title'] or 'Barnstormers TV', venue=text['venue'] or stadium,
               city=text['city'] or ('Chatham, ON' if city == 'Chatham-Kent' else f'{city}, ON' if city else ''),
               date=text['date'] or nice_date(game_state['game_date']))
    return out

def series_lines(names):
    """Three facts about the two teams, best first."""
    short = {n: split_team(n)[1] for n in names.values()}
    met = people.meetings(int(season_year(SUPABASE_SEASON)), *names.values())
    lines = []
    if met:
        def winner(g): return g['away_team_name'] if g['away_score'] > g['home_score'] else g['home_team_name']
        won = Counter(winner(g) for g in met)
        a, b = sorted(names.values(), key=lambda n: -won[n])
        lines.append(f'Season series tied {won[a]}-{won[b]}' if won[a] == won[b] else f'{short[a]} lead the season series {won[a]}-{won[b]}')
        last = met[0]
        high, low = max(last['away_score'], last['home_score']), min(last['away_score'], last['home_score'])
        day = schedule_sheet.read_date(str(last.get('game_date') or ''), datetime.now().date())
        lines.append(f"Last meeting: {short.get(winner(last), winner(last))} {high}-{low}" + (f', {day:%B} {day.day}' if day else ''))
    elif met is not None:
        lines.append('First meeting of the season')
    recent = [(short[n], team_stat_line(n, 'season').get('Last 10')) for n in names.values()]
    if all(r for _, r in recent):
        lines.append('Last 10: ' + ', '.join(f'{n} {r}' for n, r in recent))
    return lines

def series_graphic(slab):
    names, text = both_teams(), slab['text']
    out = {'key': list(names.values())}
    for side, team_name in names.items():
        out.update(side_card(side, team_name, *split_team(team_name)))
        out[f'{side}_record'] = team_record(team_name)
        out[f'{side}_logo'] = circle_logo(team_name)
    automatic = series_lines(names) + ['', '', '']
    out['title'] = text['title'] or 'Series Matchup'
    out.update({f'line{i}': text[f'line{i}'] or automatic[i - 1] for i in (1, 2, 3)})
    return out

def week_graphic(slab):
    text, out = slab['text'], {'key': [p['name'] for p in slab['people']]}
    for side, p in zip(('away', 'home'), slab['people']):
        out.update(side_card(side, p['team'], *split_name(p['name'])))
        out[f'{side}_shot'] = web_picture(cut_out(headshot_path({'name': p['team']}, p['name'])))
    typed = text['title1'] or text['title2']
    out.update(title1=text['title1'] if typed else 'Player & Pitcher', title2=text['title2'] if typed else 'of the Week')
    return out

def event_graphic(slab):
    """An event, or the next home game from the schedule sheet for anything left blank."""
    text = slab['text']
    us = get_team_assets(load_config().get('team_name') or 'Chatham-Kent Barnstormers')['teamName']
    schedule_sheet.refresh(schedule_link())
    game = next((g for g in next_games() if g['home']), None)
    if not text['headline'] and not game:
        raise NothingToShow('Type a headline, or add the schedule sheet in Settings')
    out = {'headline': text['headline'], 'date': text['date'], 'details': text['details'], 'link': text['link'] or 'ckbarnstormers.com/single-game-tickets'}
    if game and not text['headline']:
        stadium = people.stadium(us)[0] or 'Fergie Jenkins Field'
        when = f"{game['day']:%a, %b} {game['day'].day}" + (f" | {schedule_sheet.time_text(game['time'])[:-2]} {schedule_sheet.time_text(game['time'])[-2:].upper()}" if game['time'] else '')
        out['headline'] = game['theme'] or f"Next home game vs. {split_team(game['opponent'])[1]}"
        out['date'] = text['date'] or f'{when} - {stadium}'
    image = os.path.join(GRAPHIC_IMAGES, slab['image']) if slab['image'] else ''
    out.update(image=web_picture(image) if os.path.isfile(image) else '', colour=on_air_colour(us))
    out['key'] = [out['headline'], out['date']]
    return out

def crew_graphic(slab):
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

def break_line():
    """Both teams' runs, hits, errors and left on base, from a third out until the next half gets
    under way. None the rest of the time."""
    ended = (game_state['inning'], game_state['top_inning'])
    if game_state['outs'] < 3:
        last = game_state.get('last_half')
        started = game_state['outs'] or game_state['balls'] or game_state['strikes'] or game_state.get('batter_done')
        if not last or started or batting_team()['current_batter_index'] != last['next']:
            return None
        ended = (last['inning'], last['top'])
    out = {'bug': True, 'bug_title': f"{'Middle' if ended[1] else 'End'} of the {ordinal(ended[0])}"}
    for side in ('away', 'home'):
        team = game_state[side]
        out.update({f'{side}_nick': split_team(team['name'])[1], f'{side}_logo': web_picture(vmix_logo(team['name'])),
                    f'{side}_colour': on_air_colour(team['name']), f'{side}_LOB': str(left_on(side)),
                    **{f'{side}_{k}': str(team['score'][k]) for k in ('R', 'H', 'E')}})
    return out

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
                    f'p{i}_shot': web_picture(cut_out(headshot_path({'name': team['name']}, p['name'])))})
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

def today_line(p, role):
    """(rows of label and value, the same as one line of words) for what someone did today."""
    if role == 'pitch':
        values = pitcher_stat_line(p, 'today')
        rows = [(k, values[k]) for k in ('IP', 'K', 'H', 'R', 'BB')]
        return rows, ', '.join(f'{values[k]} {k}' for k in ('IP', 'H', 'R', 'BB', 'K'))
    values = batter_stat_line(p, 'today')
    did = [(k, values[k]) for k in ('HR', '3B', '2B', 'RBI', 'R', 'BB', 'SB') if values[k]][:4]
    at_bats = f"{values['H']}-{values['AB']}"
    return [('H-AB', at_bats), *did], ', '.join([at_bats, *(k if v == 1 else f'{v} {k}' for k, v in did)])

def change_graphic(slab):
    """Whoever just came in to pitch, who they replaced, and what they are walking into."""
    side = 'home' if side_up() == 'away' else 'away'
    team = game_state[side]
    at = team['current_pitcher_index']
    p = team['pitchers'][at] if team['pitchers'] else {}
    if not at or not p.get('name'):
        raise NothingToShow(f"No pitching change yet for {team['name']}")
    source = 'season' if 'season_era' in p or not last_season_pitching(p['name']) else 'last_season'
    values = pitcher_stat_line(p, source)
    picks = ('ERA', 'IP', 'K', 'SV' if values.get('SV') else 'WHIP')
    first, last = split_name(p['name'])
    before = team['pitchers'][at - 1]
    games = values.get('G')
    return {'team': team['name'], 'colour': on_air_colour(team['name']), 'logo': web_picture(vmix_logo(team['name'])),
            'headshot': web_picture(cut_out(headshot_path({'name': team['name']}, p['name']))), 'first_name': first, 'last_name': last,
            'position': 'P', 'number': str(p.get('number') or ''), 'title': 'Pitching Change',
            'rows': [{'label': k, 'value': str(values.get(k, NO_STAT))} for k in picks],
            'tab': source_titles()[source] + (f" ({games} Game{'' if games == 1 else 's'})" if games else ''),
            'replaces': f"Replaces {split_name(before['name'])[1]}: {today_line(before, 'pitch')[1]}" if before.get('name') else '',
            'stands': how_it_stands(side), 'key': [team['name'], p['name'], at]}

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
        out[f'{spot}_shot'] = web_picture(cut_out(headshot_path({'name': team_name}, p['name'])))
        if not two:
            out['rows'] = [{'label': k, 'value': str(v)} for k, v in rows]
            out.update(number=str(p.get('number') or ''), position='P' if role == 'pitch' else str(p.get('position') or '').upper())
    return out

@app.route('/api/graphics/stars', methods=['POST'])
def graphics_stars():
    return jsonify({'success': True, 'stars': slabs.stars(request.json or {})})

def on_air(screen=1):
    """What the on-air page should be showing. Goes off by itself once there is nobody to show, so it can't pop back up later."""
    prepare_bullpens()
    people.details(''), people.stadium('')      # loaded ahead of the first time they're wanted
    if setup_state()['complete']:
        people.meetings(int(season_year(SUPABASE_SEASON)), game_state['away']['name'], game_state['home']['name'])
        for side in ('away', 'home'):
            circle_logo(game_state[side]['name'])
    live = slabs.live(screen)
    graphic, why = None, ''
    try:
        graphic = build_graphic(live['slab']) if live else None
    except NothingToShow as e:
        why = str(e)
    if not graphic:
        slabs.on_air.discard(screen)
    return {'on': screen in slabs.on_air, 'preset': live['preset'] if live else '', 'graphic': graphic, 'why': why}

@app.route('/onair')
@app.route('/onair1')
@app.route('/onair2')
def on_air_page():
    """The see-through pages vMix shows as Web Browser inputs, one for each screen. /onair is screen 1."""
    return html_page('onair.html')

@app.route('/api/onair')
def on_air_state():
    return jsonify(on_air(asked_screen()))

def asked_screen():
    return 2 if request.args.get('screen') == '2' else 1

@app.route('/api/slab/<action>', methods=['GET', 'POST'])
def slab_button(action):
    """Stream Deck buttons: show, hide or toggle. ?preset= loads that one first, on the screen it is set to.
    Without a preset, show and toggle are for ?screen= (1 if not given), and hide clears both screens.
    These are GET so a plain web address works."""
    def press():
        preset = slabs.find(request.args['preset']) if request.args.get('preset') else ''
        screens = slabs.screens_with(preset) if preset else [asked_screen()]
        if action == 'hide' and not preset and not request.args.get('screen'):
            screens = graphics.SCREENS
        if action == 'hide' or action == 'toggle' and slabs.on_air.intersection(screens):
            slabs.on_air.difference_update(screens)
            return {'on': False}
        if preset:
            screen = slabs.show(preset)
        else:
            screen = asked_screen()
            if not slabs.live(screen):
                raise ValueError('Choose a graphic first')
        now = on_air(screen)
        if not now['graphic']:
            raise ValueError(now['why'])
        slabs.on_air.add(screen)
        return {'on': True}
    if action not in ('show', 'hide', 'toggle'):
        return jsonify({'success': False, 'error': 'Use show, hide or toggle'}), 404
    return _slab_reply(press)

# ── Scorebug ──────────────────────────────────────────────────────────────────
@app.route('/scorebug')
def scorebug_page():
    """The see-through scorebug, for its own vMix Web Browser input."""
    return html_page('scorebug.html')

def bug_logo(team_name):
    """The logo for the team's own colour: the alternate from the Teams tab, or the CBL's version for dark backgrounds."""
    saved = first_asset(team_library.find(team_name), 'logo_alt')
    if not saved and first_asset(team_library.find(team_name), 'logo'):
        return circle_logo(team_name)
    return circle_logo(team_name, saved['path'] if saved else get_team_assets(team_name)['logoDark'])

WORDMARKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wordmarks')

def wordmark(team_name):
    """The one from the Teams tab, or the one that comes with the scoreboard, named by team."""
    saved = first_asset(team_library.find(team_name), 'wordmark')
    if saved:
        return circle_logo(team_name, saved['path'])
    name = f'{_norm_team_id(team_name)}.png'
    return f'/wordmarks/{name}' if os.path.isfile(os.path.join(WORDMARKS, name)) else ''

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

SCORE_SECONDS, DUE_SECONDS, LINE_SECONDS = 5, 10, 8       # each out of town game, due up, and hits, errors and left on
out_of_town = {'id': 0, 'until': 0, 'kind': 'games', 'seconds': SCORE_SECONDS, 'games': []}     # what the last press of a button slid out

def other_scores():
    """Today's other games that have a score: the ones being played, then the finals."""
    ours = {_norm_team_id(game_state[s]['name']) for s in ('away', 'home')}
    games = [g for g in league.games() if g['away_score'] != '' and {_norm_team_id(g['away']), _norm_team_id(g['home'])} != ours]
    return [{'status': g['status'], **{s: {'abbr': team_abbr(g[s]), 'colour': on_air_colour(g[s]), 'logo': bug_logo(g[s]), 'runs': g[f'{s}_score']}
                                       for s in ('away', 'home')}}
            for g in sorted(games, key=lambda g: g['status'].startswith('Final'))]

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

@app.route('/api/scorebug/<any(scores, due, line):what>', methods=['GET', 'POST'])
def scorebug_scores(what):
    """Stream Deck buttons for what slides out of the end of the scorebug: the other games, due up, or both teams' hits,
    errors and left on base. It closes by itself, or when pressed again. Another one's button swaps to that one."""
    now, kind = time.time(), {'scores': 'games'}.get(what, what)
    if now < out_of_town['until'] and out_of_town['kind'] == kind:
        out_of_town['until'] = 0
        return jsonify({'success': True, 'games': 0})
    if not slabs.bug()['on']:
        return jsonify({'success': False, 'error': 'The scorebug is hidden. Show it first'})
    build, seconds = {'games': (other_scores, SCORE_SECONDS), 'due': (bug_due, DUE_SECONDS), 'line': (bug_line, LINE_SECONDS)}[kind]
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
    league.refresh(SUPABASE_SEASON)
    f, bug = scoreboard_fields(), slabs.bug()
    batting, fielding = ('away', 'home') if f['is_top'] else ('home', 'away')
    out = {'on': bug['on'], 'sponsor': sponsor_picture(bug), 'top': bool(f['is_top']), 'final': bool(f['game_final']),
           'bases': [bool(f[f'base_{n}']) for n in (1, 2, 3)], **{k: f[k] for k in ('inning', 'balls', 'strikes', 'outs')}}
    for side in ('away', 'home'):
        team = f[f'{side}_team']
        out[side] = {'colour': on_air_colour(team), 'logo': bug_logo(team), 'abbr': f[f'{side}_abbr'], 'runs': f[f'{side}_runs'], 'name': '', 'stat': '',
                     'colour2': get_team_assets(team)['secondary'] or '#242432', 'wordmark': wordmark(team), 'nickname': split_team(team)[1] or team}
    if f['batter']:
        out[batting].update(name=f"{f['batter_order']}. {split_name(f['batter'])[1]}", stat=f['batter_stat'])
    if f['pitcher']:
        out[fielding].update(name=split_name(f['pitcher'])[1], stat=f['pitch_count'])
    for k in ('hr_sponsor', 'k_sponsor'):
        out[k] = sponsor_picture({'sponsor': bug[k]})
    out['play'] = scorebug_play(bug)
    out['scores'] = {k: out_of_town[k] for k in ('id', 'kind', 'seconds', 'games')} if time.time() < out_of_town['until'] else None
    return jsonify(out)

@app.route('/api/scorebug/<any(show, hide, toggle):action>', methods=['GET', 'POST'])
def scorebug_button(action):
    """Stream Deck buttons. GET, so a plain web address works."""
    on = action == 'show' or action == 'toggle' and not slabs.bug()['on']
    return jsonify({'success': True, 'on': slabs.bug(on=on)['on']})

@app.route('/api/scorebug/settings', methods=['POST'])
def scorebug_settings():
    data = request.json or {}
    return jsonify({'success': True, **slabs.bug(**{k: data[k] for k in ('sponsor', 'hr_sponsor', 'k_sponsor', 'homeruns', 'strikeouts') if k in data})})

@app.route('/graphics')
def graphics_page():
    return html_page('graphics.html')

@app.route('/api/slab.<fmt>')
def slab_output(fmt):
    fields = slab_fields((slabs.live(asked_screen()) or {}).get('slab'))
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return field_xml('slab', fields)
    return jsonify({'error': 'Use .csv, .xml or .json'}), 404

@app.route('/api/graphics/picture')
def graphics_picture():
    """A logo or headshot from this PC for the preview. Only from the scoreboard's own picture folders."""
    path = os.path.realpath(request.args.get('path', ''))
    folders = [os.path.realpath(f) for f in (team_library.root, headshots.root, sponsors.root, GRAPHIC_IMAGES)]
    if not any(path.startswith(f + os.sep) for f in folders) or not path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg')):
        return jsonify({'error': 'Not found'}), 404
    return send_file(path) if os.path.isfile(path) else (jsonify({'error': 'Not found'}), 404)

@app.route('/api/graphics')
def graphics_state():
    saved = slabs.all()
    live = saved['live']
    return jsonify({'presets': saved['presets'], 'stars': {**saved['stars'], 'players': [
                        {'name': p['name'], 'number': str(p.get('number') or ''), 'line': today_line(p, role)[1]} for p, role in home_players().values()]},
                    'bug': saved['bug'], 'live': live, 'screens': [{'live': slabs.live(n), 'air': on_air(n)} for n in graphics.SCREENS], 'fields': slab_fields(live['slab'] if live else None),
                    'inning': game_state['inning']})

@app.route('/api/graphics/options')
def graphics_options():
    names = {name for name, _ in CBL_TEAM_NAMES.values()} | {t['name'] for t in team_library.list()}
    playing = [game_state[s]['name'] for s in ('home', 'away') if setup_state()['complete'] and game_state[s]['name'] not in ('Home', 'Away', '')]
    return jsonify({'teams': playing + sorted(names - set(playing)), 'playing': playing,
                    'designs': {k: {'name': name, 'text': list(text), 'sponsor': slot, 'most': graphics.MOST_STATS.get(k, graphics.STATS_PER_LINE)}
                                for k, (name, text, slot) in graphics.DESIGNS.items()},
                    'catalog': {role: {src: list(picks) for src, picks in sources.items()} for role, sources in graphics.CATALOG.items()},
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

@app.route('/api/graphics/image', methods=['POST'])
def graphics_image():
    """A photo for an event graphic, kept on this PC."""
    upload = request.files.get('file')
    if not upload:
        return jsonify({'success': False, 'error': 'Choose a picture first'}), 400
    try:
        from PIL import Image, ImageOps
        picture = ImageOps.exif_transpose(Image.open(upload.stream))
        picture.thumbnail((1600, 1600))
        name = f'event-{uuid.uuid4().hex[:8]}.jpg'
        os.makedirs(GRAPHIC_IMAGES, exist_ok=True)
        flat = Image.new('RGB', picture.size, 'white')
        picture = picture.convert('RGBA')
        flat.paste(picture, mask=picture)
        flat.save(os.path.join(GRAPHIC_IMAGES, name), quality=90)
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

@app.route('/api/graphics/presets', methods=['POST'])
def graphics_save_preset():
    data = request.json or {}
    return _slab_reply(lambda: {'preset': slabs.save(data.get('name'), data.get('slab'), str(data.get('id') or ''), data.get('every_game'))})

@app.route('/api/graphics/presets/<preset_id>', methods=['DELETE'])
def graphics_delete_preset(preset_id):
    return jsonify({'success': slabs.delete(preset_id)})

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
        return jsonify({'success': True, **cbl_feed.fetch_lineups(request.args.get('game_id', ''))})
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
    try:
        draft = read_lineup(upload.read(), upload.mimetype, team_name, request.form.get('opponent', '').strip(),
                            sorted(roster), load_config().get('anthropic_api_key', ''))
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
               'version': 0, 'first_sync': True, 'team_hits': False, 'unmatched': [], 'kept': []}
_live_wake = threading.Event()
_live_lock = threading.Lock()
_live_thread = None
_live_seen = None

def live_public_status():
    out = {k: live_status[k] for k in ('enabled', 'game_id', 'label', 'error', 'team_hits', 'unmatched', 'kept')}
    out['age'] = round(time.time() - live_status['last_ok']) if live_status['last_ok'] else None
    out['locked'] = [{'side': side, 'kind': kind, 'index': i, 'name': p.get('name', '')}
                     for side in ('away', 'home') for kind in ('lineup', 'pitchers')
                     for i, p in enumerate(game_state[side][kind]) if p.get('stats_locked')]
    return out

def live_disconnect():
    live_status.update(enabled=False, game_id='', label='', last_ok=0, error='', unmatched=[], kept=[])

def live_apply(box, force=False):
    """Merge a parsed box score into both teams."""
    global _live_seen
    fingerprint = json.dumps(box, sort_keys=True)
    if fingerprint != _live_seen:
        _live_seen = fingerprint
        live_status['version'] += 1
    quiet = live_status['first_sync']      # joining mid-game must not replay old milestones
    half = 'top' if game_state['top_inning'] else 'bottom'
    unmatched, kept = [], []
    for side in ('away', 'home'):
        team, lines = game_state[side], box[side]
        used = []
        for p in team['lineup'] + team.get('substituted_players', []):
            line = find_line(p, lines['batters'])
            if not line:
                continue
            used.append(id(line))
            gained = merge_batter(p, line, live_status['version'], game_state['inning'], half, force)
            if gained is None:
                kept.append(p['name'])
            elif gained and not quiet:
                check_milestones_for_player(p, **{f'delta_{k}': v for k, v in gained.items()})
        for p in team['pitchers']:
            line = find_line(p, lines['pitchers'])
            if not line:
                continue
            used.append(id(line))
            strikeouts = merge_pitcher(p, line, force)
            if strikeouts is None:
                kept.append(p['name'])
            elif strikeouts and not quiet:
                check_pitcher_milestones(p, delta_k=strikeouts)
        unmatched += [f"{l['name']} ({team['abbr']})" for l in lines['batters'] + lines['pitchers']
                      if id(l) not in used]
        if live_status['team_hits']:
            team['score']['H'] = max(team['score']['H'], sum(l['h'] for l in lines['batters']))
    live_status.update(first_sync=False, unmatched=sorted(set(unmatched)), kept=sorted(set(kept)))

def live_sync(force=False):
    """Fetch and apply once. Problems are shown to the operator, never raised."""
    game_id = live_status['game_id']
    if not game_id:
        return
    with _live_lock:
        try:
            box = cbl_feed.fetch_box_score(game_id)
            if live_status['game_id'] != game_id:
                return                     # switched or disconnected while waiting
            live_apply(box, force)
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
    live_status.update(enabled=True, game_id=str(game_id), label=str(label or ''),
                       last_ok=0, error='', first_sync=True, unmatched=[], kept=[])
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
                        'my_team': load_config().get('team_name', '')})
    except cbl_feed.FeedError as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/live/connect', methods=['POST'])
def live_connect():
    data = request.json or {}
    if not data.get('game_id'):
        return jsonify({'success': False, 'error': 'Choose a game'}), 400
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

if __name__ == '__main__':
    try:
        print("Baseball Scoreboard Server")
        print("=" * 50)
        print("Server starting on http://0.0.0.0:5000")
        print("Access from iPad: http://[YOUR_PC_IP]:5000")
        print("")
        print("Stats for the commentators: http://[YOUR_PC_IP]:5000/stats")
        print("")
        print("VMix JSON Endpoints:")
        print("  Scoreboard:   http://[YOUR_PC_IP]:5000/api/scoreboard.json")
        print("  Current Batter: http://[YOUR_PC_IP]:5000/api/currentbatter.xml  (or .csv / .json)")
        print("  Game Info:      http://[YOUR_PC_IP]:5000/api/gameinfo.xml  (or .csv / .json)")
        print("=" * 50)
        # debug stays off: its auto-restart would wipe a game in progress, and its
        # error console would let anyone on the network run code on this PC
        find_unfinished_game()
        follow_league_season()
        threading.Thread(target=_watch_vmix, daemon=True).start()
        weather.refresh()
        league.refresh(SUPABASE_SEASON)
        schedule_sheet.refresh(schedule_link())
        for kind in ('batting', 'pitching'):
            career_ready(kind)
        app.run(host='0.0.0.0', port=5000, threaded=True)
    except Exception as e:
        print("\n" + "=" * 50)
        print("ERROR - Could not start server:")
        print(str(e))
        print("=" * 50)
        input("\nPress Enter to close...")
    except SystemExit:
        input("\nPress Enter to close...")