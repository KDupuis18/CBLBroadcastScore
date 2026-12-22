from flask import Flask, jsonify, request, Response
from flask_cors import CORS
import csv
import io
import os
import re
import sys
import json
import time
from datetime import datetime
import uuid
import xml.etree.ElementTree as ET
import threading
from urllib.parse import parse_qsl, quote, urlencode
try:
    import requests as http_requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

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
    import sys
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

def config_complete(cfg):
    """Return True if the minimum required fields are filled in."""
    # Lineups come from the Game Setup page now, so the sheet URLs are optional
    return bool(cfg.get('team_name', '').strip())

_cfg = load_config()

def previous_season(season):
    """'2026 Summer' -> '2025 Summer'"""
    return re.sub(r'\d{4}', lambda m: str(int(m.group()) - 1), season, count=1)

# ── Supabase Configuration ────────────────────────────────────────────────────
SUPABASE_URL    = _cfg.get('supabase_url', '').strip() or "https://wbxajvgduyqycpajxkco.supabase.co/rest/v1"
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

# ── Apps Script Proxy URL ─────────────────────────────────────────────────────
APPS_SCRIPT_URL = _cfg.get('apps_script_url', '').strip() or "https://script.google.com/macros/s/AKfycbzCzCGPwbJ7w3cu7JNeKzQ4UIRG6koID9y0B0uEpuAz--u85v3qn3-QaLLYojIiuCcU/exec"

# Career stats — loaded from config.json
CAREER_STATS_CSV    = _cfg.get('career_batting_csv', '').strip() or "https://docs.google.com/spreadsheets/d/e/2PACX-1vTDv3jHF53-DqGi4qysgndad_7qPMTkqUG06cuEk0DZaAr0nRR6rr6hSPSPi51eRZD9tjMKI9MXXaKZ/pub?gid=666138019&single=true&output=csv"

# Pitcher career stats CSV
CAREER_PITCHER_CSV  = _cfg.get('career_pitching_csv', '').strip() or "https://docs.google.com/spreadsheets/d/e/2PACX-1vTDv3jHF53-DqGi4qysgndad_7qPMTkqUG06cuEk0DZaAr0nRR6rr6hSPSPi51eRZD9tjMKI9MXXaKZ/pub?gid=392093940&single=true&output=csv"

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
    'CHATHAMKENTBARNSTORMERS': {'primary': '#c8102e', 'secondary': '#0b2341'},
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
    if not REQUESTS_AVAILABLE:
        return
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

def _hex_luminance_safe(hexstr):
    return _hex_luminance(hexstr)

def get_team_assets(team_name):
    """Resolve a scoreboard team name to its logo + brand colours."""
    global _team_assets_tried_at
    if not _team_assets_loaded and time.time() - _team_assets_tried_at > 60:
        _team_assets_tried_at = time.time()
        _load_team_assets()
    tid = _resolve_team_id_assets(team_name)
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

def _resolve_team_id_assets(team_name):
    """Match a team name against the assets feed teamIds."""
    if not team_name:
        return None
    exact = ''.join(ch for ch in team_name.upper() if ch.isalnum())
    if exact in _team_assets:
        return exact
    words = [w for w in team_name.upper().replace('-', ' ').split() if len(w) > 3]
    for tid in _team_assets:
        for w in words:
            if w in tid:
                return tid
    return None

def refresh_team_assets():
    global _team_assets_loaded
    _team_assets_loaded = False
    _load_team_assets()

# In-memory season pitching cache
_pitching_season_cache = {}      # last_name_lower -> stats dict
_pitching_season_cache_full = {} # full_name_lower -> stats dict
_pitching_rosters = {}           # teamId_upper -> [stats dict, ...] sorted by IP desc
_pitching_team_names = {}        # teamId_upper -> display team name
_pitching_season_cache_loaded = False

def _norm_team_id(s):
    """Normalize a team name or id into the CBL teamId format (uppercase, alnum only)."""
    return ''.join(ch for ch in (s or '').upper() if ch.isalnum())

def _load_pitching_season_stats():
    """Fetch current season pitching stats from CBL API and cache by name and by team."""
    global _pitching_season_cache, _pitching_season_cache_full, _pitching_season_cache_loaded
    global _pitching_rosters, _pitching_team_names
    if not REQUESTS_AVAILABLE:
        return
    try:
        season = SUPABASE_SEASON
        print(f'[Pitching-API] Fetching season pitching stats for {season}...')
        resp = http_requests.get(CBL_PITCHING_API, params={'season': season}, timeout=20)
        if not resp.ok:
            print(f'[Pitching-API] HTTP {resp.status_code}')
            return
        data = resp.json()
        stats_list = data.get('stats', [])
        new_cache = {}
        new_cache_full = {}
        new_rosters = {}
        new_team_names = {}
        listed = {(p.get('fullName') or '').strip().lower() for p in stats_list}
        for p in stats_list + _roster_only(season, listed, pitchers=True):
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
                new_team_names[team_id] = p.get('teamName', '')
                continue
            last = name.lower().split()[-1]
            # Team+name key handles traded players who appear once per team
            new_cache[f"{last}_{team_id.lower()}"] = entry
            # Plain-name keys: keep whichever stint has more innings
            def _ip_of(e):
                try: return float(e.get('season_ip') or 0)
                except: return 0.0
            prev_full = new_cache_full.get(name.lower())
            if prev_full is None or _ip_of(entry) > _ip_of(prev_full):
                new_cache_full[name.lower()] = entry
                new_cache[last] = entry
            if team_id:
                new_rosters.setdefault(team_id, []).append(entry)
                new_team_names[team_id] = p.get('teamName', '')
        # Sort each roster: most innings first (starters/workhorses at top)
        for tid, roster in new_rosters.items():
            def _ip(e):
                try: return float(e.get('season_ip') or 0)
                except: return 0.0
            roster.sort(key=_ip, reverse=True)
        _pitching_season_cache = new_cache
        _pitching_season_cache_full = new_cache_full
        _pitching_rosters = new_rosters
        _pitching_team_names = new_team_names
        _pitching_season_cache_loaded = True
        print(f'[Pitching-API] Loaded {len(new_cache_full)} pitchers across {len(new_rosters)} teams')
    except Exception as e:
        print(f'[Pitching-API] EXCEPTION: {type(e).__name__}: {e}')

def _resolve_team_id(team_name):
    """Match a scoreboard team name to a CBL teamId. Falls back to fuzzy word match."""
    if not team_name:
        return None
    exact = _norm_team_id(team_name)
    if exact in _pitching_rosters:
        return exact
    # Try matching on significant words (e.g. "Barnstormers" -> CHATHAMKENTBARNSTORMERS)
    words = [w for w in (team_name or '').upper().replace('-', ' ').split() if len(w) > 3]
    for tid in _pitching_rosters:
        for w in words:
            if w in tid:
                return tid
    return None

def fetch_pitcher_season_stats(full_name):
    """Look up a pitcher's current season stats from the CBL API cache."""
    global _pitching_season_cache_loaded
    if not full_name:
        return None
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()
    search = full_name.strip().lower()
    search_last = search.split()[-1]
    stats = _pitching_season_cache_full.get(search) or _pitching_season_cache.get(search_last)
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
    if not REQUESTS_AVAILABLE:
        return None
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
        for p in rows + _roster_only(season, listed, pitchers=False):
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

def _resolve_team_id_batting(team_name):
    """Match a scoreboard team name to a batting-roster teamId (fuzzy fallback)."""
    if not team_name:
        return None
    exact = _norm_team_id(team_name)
    if exact in _batting_rosters:
        return exact
    words = [w for w in (team_name or '').upper().replace('-', ' ').split() if len(w) > 3]
    for tid in _batting_rosters:
        for w in words:
            if w in tid:
                return tid
    return None

def fetch_batter_season_stats(full_name):
    """Look up one batter's current-season stats from the batting cache."""
    global _batting_season_loaded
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
    return bool(CBL_STATS_URL) and REQUESTS_AVAILABLE

def _cbl_stats_load_player_index(force=False):
    """Fetch/refresh the lightweight player search index from cbl-stats."""
    global _cbl_stats_player_index, _cbl_stats_index_loaded_at
    if not cbl_stats_available():
        return
    now = time.time()
    if not force and _cbl_stats_player_index and (now - _cbl_stats_index_loaded_at) < _CBL_STATS_INDEX_TTL:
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

def cbl_stats_get_player(player_id, force=False):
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
    if not force and hit and (now - hit[0]) < _CBL_STATS_SPLITS_TTL:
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

def cbl_stats_get_player_by_name(full_name, force=False):
    """Convenience: name -> id -> full payload, in one call."""
    pid = cbl_stats_find_player_id(full_name)
    if not pid:
        return None
    return cbl_stats_get_player(pid, force=force)

# In-memory cache so we only fetch the sheet once per server run (refresh on demand)
_career_cache = {}      # last_name_lower -> stats dict
_career_cache_full = {} # full_name_lower -> stats dict
_career_cache_loaded = False

def _load_career_csv():
    """Fetch and parse the career stats CSV into the in-memory cache."""
    global _career_cache, _career_cache_full, _career_cache_loaded
    if not REQUESTS_AVAILABLE:
        return
    try:
        print('[Career-CSV] Fetching career sheet...')
        resp = http_requests.get(CAREER_STATS_CSV, timeout=15)
        if not resp.ok:
            print(f'[Career-CSV] HTTP {resp.status_code}')
            return
        lines = resp.text.strip().splitlines()
        # Skip title row, subtitle row; row index 2 is the header
        # Header: Player,Pos,Seasons,G,AB,R,H,2B,3B,HR,RBI,SB,AVG
        header_idx = None
        for i, line in enumerate(lines):
            if line.startswith('Player,'):
                header_idx = i
                break
        if header_idx is None:
            print('[Career-CSV] Could not find header row')
            return
        import csv, io
        reader = csv.DictReader(io.StringIO('\n'.join(lines[header_idx:])))
        new_cache = {}
        new_cache_full = {}
        for row in reader:
            name = (row.get('Player') or '').strip()
            if not name:
                continue
            def _i(v):
                try: return int(float(v or 0))
                except: return 0
            def _f(v):
                try: return float(v or 0)
                except: return 0.0
            stats = {
                'career_games': _i(row.get('G')),
                'career_ab':    _i(row.get('AB')),
                'career_runs':  _i(row.get('R')),
                'career_h':     _i(row.get('H')),
                'career_2b':    _i(row.get('2B')),
                'career_3b':    _i(row.get('3B')),
                'career_hr':    _i(row.get('HR')),
                'career_rbi':   _i(row.get('RBI')),
                'career_sb':    _i(row.get('SB')),
                'career_avg':   _f(row.get('AVG')),
                'career_seasons': _i(row.get('Seasons')),
                'career_pos':   (row.get('Pos') or '').strip(),
                'fullName':     name,
            }
            last = name.lower().split()[-1]
            new_cache[last] = stats
            new_cache_full[name.lower()] = stats
        _career_cache = new_cache
        _career_cache_full = new_cache_full
        _career_cache_loaded = True
        print(f'[Career-CSV] Loaded {len(new_cache)} players')
    except Exception as e:
        print(f'[Career-CSV] EXCEPTION: {type(e).__name__}: {e}')

def fetch_career_stats(full_name):
    """Look up a player's career stats from the cached CSV sheet.
    Matches on full name first, then last name.
    Returns a stats dict or None if not found.
    """
    global _career_cache_loaded
    if not full_name:
        return None
    if not _career_cache_loaded:
        _load_career_csv()
    search      = full_name.strip().lower()
    search_last = search.split()[-1]
    stats = _career_cache_full.get(search)
    if not stats:
        # "Smith" or "J. Smith" may match on last name, but a different
        # first initial is a different player (often on the other team)
        stats = _career_cache.get(search_last)
        if stats and ' ' in search and stats['fullName'].strip().lower()[0] != search[0]:
            stats = None
    if stats:
        print(f'[Career-CSV] Found "{stats["fullName"]}": HR={stats["career_hr"]} RBI={stats["career_rbi"]} SB={stats["career_sb"]}')
        return stats
    print(f'[Career-CSV] No match for "{full_name}". Known: {list(_career_cache.keys())}')
    return None

def refresh_career_cache():
    """Force-reload the career CSV (call via /api/career-refresh)."""
    global _career_cache_loaded
    _career_cache_loaded = False
    _load_career_csv()


# ── Pitcher career stats cache ────────────────────────────────────────────────
_pitcher_cache = {}       # last_name_lower -> stats dict
_pitcher_cache_full = {}  # full_name_lower -> stats dict
_pitcher_cache_loaded = False

def _load_pitcher_csv():
    """Fetch and parse the pitcher career stats CSV into memory."""
    global _pitcher_cache, _pitcher_cache_full, _pitcher_cache_loaded
    if not REQUESTS_AVAILABLE:
        return
    try:
        print('[Pitcher-CSV] Fetching pitcher career sheet...')
        resp = http_requests.get(CAREER_PITCHER_CSV, timeout=15)
        if not resp.ok:
            print(f'[Pitcher-CSV] HTTP {resp.status_code}')
            return
        lines = resp.text.strip().splitlines()
        # Find the header row — it starts with "Player"
        header_idx = None
        for i, line in enumerate(lines):
            if line.startswith('Player'):
                header_idx = i
                break
        if header_idx is None:
            print('[Pitcher-CSV] Could not find header row')
            return
        import csv, io
        reader = csv.DictReader(io.StringIO('\n'.join(lines[header_idx:])))
        new_cache = {}
        new_cache_full = {}
        for row in reader:
            name = (row.get('Player') or '').strip()
            if not name:
                continue
            def _i(v):
                try: return int(float((v or '0').strip()))
                except: return 0
            stats = {
                'career_k':       _i(row.get('SO')),
                'career_p_games': _i(row.get('G')),
                'career_gs':      _i(row.get('GS')),
                'career_w':       _i(row.get('W')),
                'career_l':       _i(row.get('L')),
                'career_ip':      (row.get('IP') or '0').strip(),
                'career_bb':      _i(row.get('BB')),
                'career_h_allowed': _i(row.get('H')),
                'career_er':      _i(row.get('ER')),
                'career_era':     (row.get('ERA') or '0.00').strip(),
                'career_seasons': _i(row.get('Seasons')),
                'fullName':       name,
            }
            last = name.lower().split()[-1]
            new_cache[last] = stats
            new_cache_full[name.lower()] = stats
        _pitcher_cache = new_cache
        _pitcher_cache_full = new_cache_full
        _pitcher_cache_loaded = True
        print(f'[Pitcher-CSV] Loaded {len(new_cache)} pitchers: {list(new_cache.keys())}')
    except Exception as e:
        print(f'[Pitcher-CSV] EXCEPTION: {type(e).__name__}: {e}')

def fetch_pitcher_career_stats(full_name):
    """Look up a pitcher's career stats from the cached CSV."""
    global _pitcher_cache_loaded
    if not full_name:
        return None
    if not _pitcher_cache_loaded:
        _load_pitcher_csv()
    search = full_name.strip().lower()
    search_last = search.split()[-1]
    stats = _pitcher_cache_full.get(search) or _pitcher_cache.get(search_last)
    if stats:
        print(f'[Pitcher-CSV] Found "{stats["fullName"]}": career_k={stats["career_k"]}')
        return stats
    print(f'[Pitcher-CSV] No match for "{full_name}". Known: {list(_pitcher_cache.keys())}')
    return None

def refresh_pitcher_cache():
    """Force-reload the pitcher career CSV."""
    global _pitcher_cache_loaded
    _pitcher_cache_loaded = False
    _load_pitcher_csv()


# ── Pitcher career milestone thresholds ───────────────────────────────────────
PITCHER_MILESTONE_THRESHOLDS = {
    'career_k': (list(range(25, 1001, 25)), "Career Strikeout #{n}"),
    'season_k': (list(range(10, 201, 10)),  "{n} Strikeouts this Season"),
}

def check_pitcher_milestone(pitcher, stat_key, new_total):
    """Check if a pitcher crossed a career/season K milestone."""
    thresholds, label_template = PITCHER_MILESTONE_THRESHOLDS.get(stat_key, ([], ''))
    for t in thresholds:
        prev = new_total - 1
        if prev < t <= new_total:
            player_name = pitcher.get('name', '')
            label = label_template.replace('{n}', ordinal(t))
            milestone = {
                'player_name':   player_name,
                'player_number': pitcher.get('number', ''),
                'stat_key':      stat_key,
                'milestone':     t,
                'label':         label,
                'display':       f"{player_name} - {label}",
                'team':          'away' if game_state['top_inning'] else 'home',
            }
            game_state['last_milestone'] = milestone
            print(f'[Pitcher Milestone] {milestone["display"]}')
            return milestone
    return None

def check_pitcher_milestones(pitcher, delta_k=1):
    """Load career stats for pitcher if needed and check K milestones."""
    def _run(p=pitcher, dk=delta_k):
        if not p.get('career_k_loaded') and p.get('name'):
            career = fetch_pitcher_career_stats(p['name'])
            if career:
                p.update(career)
            p['career_k_loaded'] = True
        game_k   = p.get('strikeouts', 0)
        career_k = (p.get('career_k', 0) or 0) + game_k
        season_k = (p.get('season_k', 0) or 0) + game_k
        for i in range(dk):
            check_pitcher_milestone(p, 'career_k', career_k - dk + i + 1)
            check_pitcher_milestone(p, 'season_k', season_k - dk + i + 1)
        check_franchise_record(p, 'Pitching Strikeouts', season_k)
    threading.Thread(target=_run, daemon=True).start()

def fetch_player_stats_from_supabase(full_name):
    """Fetch a player's season stats via the Google Apps Script proxy.
    Falls back to direct Supabase call if APPS_SCRIPT_URL is not set.
    """
    if not REQUESTS_AVAILABLE or not full_name:
        return None

    # ── Apps Script proxy path ────────────────────────────────
    if APPS_SCRIPT_URL:
        try:
            url = APPS_SCRIPT_URL
            params = {'action': 'lookup', 'name': full_name.strip()}
            print(f'[Proxy] Looking up "{full_name}" via Apps Script proxy')
            resp = http_requests.get(url, params=params, timeout=15)
            print(f'[Proxy] HTTP {resp.status_code}')
            data = resp.json()
            if not data.get('found'):
                avail = data.get('allNames', [])
                print(f'[Proxy] Not found. Players in DB: {avail[:10]}')
                return None
            stats = {k: data[k] for k in (
                'season_avg','season_obp','season_ops','season_hr',
                'season_rbi','season_ab','season_h','season_2b',
                'season_3b','season_bb','season_hbp','season_gp'
            ) if k in data}
            print(f'[Proxy] Stats for "{data.get("fullName")}": {stats}')
            return stats if stats else None
        except Exception as e:
            print(f'[Proxy] EXCEPTION: {type(e).__name__}: {e}')
            return None

    # ── Direct Supabase fallback ──────────────────────────────
    try:
        base   = 'https://wbxajvgduyqycpajxkco.supabase.co'
        url    = f'{base}/functions/v1/stats-api/stats/batting'
        params = {'season': SUPABASE_SEASON}
        print(f'[Supabase] Direct GET for "{full_name}"')
        resp = http_requests.get(url, headers=SUPABASE_HEADERS, params=params, timeout=10)
        print(f'[Supabase] HTTP {resp.status_code}')
        if not resp.ok:
            print(f'[Supabase] Error: {resp.text[:300]}')
            return None
        players = resp.json()
        if isinstance(players, dict):
            players = players.get('stats')
        if not isinstance(players, list):
            print(f'[Supabase] Unexpected response: {str(players)[:200]}')
            return None
        search = full_name.strip().lower()
        row = None
        for p in players:
            candidate = (p.get('fullName') or '').strip().lower()
            last = candidate.split()[-1] if candidate else ''
            if candidate == search or last == search:
                row = p
                break
        if row is None:
            names = [p.get('fullName','') for p in players if full_name.split()[-1].lower() in (p.get('fullName') or '').lower()]
            print(f'[Supabase] No match for "{full_name}". Partial matches: {names[:10]}')
            return None
        def _f(val):
            try:
                f = float(val)
                return f'1.{int((f-1)*1000):03d}' if f >= 1 else f'.{int(round(f,3)*1000):03d}'
            except: return ''
        def _i(val):
            try: return int(val) if val is not None else 0
            except: return 0
        adv = row.get('advancedBatting') or {}
        stats = {
            'season_avg': _f(row.get('battingAvg')), 'season_obp': _f(row.get('obp')),
            'season_ops': _f(row.get('ops')),        'season_hr':  _i(row.get('homeRuns')),
            'season_rbi': _i(row.get('rbi')),        'season_ab':  _i(row.get('atBats')),
            'season_h':   _i(row.get('hits')),       'season_2b':  _i(row.get('doubles')),
            'season_3b':  _i(row.get('triples')),    'season_bb':  _i(row.get('walks')),
            'season_hbp': _i(row.get('hitByPitch') or adv.get('hitByPitch')),
            'season_gp':  _i(row.get('games')),
        }
        print(f'[Supabase] Stats for "{row.get("fullName")}": {stats}')
        return stats
    except Exception as e:
        print(f'[Supabase] EXCEPTION: {type(e).__name__}: {e}')
        return None


# ── Milestone thresholds — checked on every HR, RBI, and SB event ────────────
# Format: (stat_key, threshold_list, label_template)
# stat_key is the running total (career + game so far), label uses {n} and {player}.
MILESTONE_THRESHOLDS = {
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
                   "{n} Stolen Bases this Season"),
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
            label = label_template.replace('{n}', ordinal(t))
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
        if not p.get('career_loaded') and p.get('name'):
            career = fetch_career_stats(p['name'])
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
            season_h = (p.get('season_h', 0) or 0) + p.get('hits', 0)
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

sheets_config = {
    'away_url': _cfg.get('away_lineup_url', '').strip() or 'https://docs.google.com/spreadsheets/d/e/2PACX-1vRA9vgT_kjAAA9HTpg_STXxvndPS6P_fBNBTrkMtCX4PMQfmv0vfcBUSEIh8xSgSvQmskTlwoJgH80o/pub?gid=0&single=true&output=csv',
    'home_url': _cfg.get('home_lineup_url', '').strip() or 'https://docs.google.com/spreadsheets/d/e/2PACX-1vSr1FXoNpqLf2-nc8XNOGzpz8uMHXzSZjSpWMPcCqDrIjuN9uhsIYaZwgT041J3bKtD7jPEc2VKzaIr/pub?gid=0&single=true&output=csv'
}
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

def trigger_vmix_strikeout():
    """Fire the strikeout overlay in VMix."""
    if not vmix_config['enabled'] or not REQUESTS_AVAILABLE:
        return
    def _fire():
        try:
            url = (f"http://{vmix_config['host']}:{vmix_config['port']}/api/"
                   f"?Function=OverlayInput{vmix_config['strikeout_overlay_channel']}"
                   f"&Input={vmix_config['strikeout_input']}")
            http_requests.get(url, timeout=2)
        except Exception as e:
            print(f"[VMix] Strikeout trigger failed: {e}")
    threading.Thread(target=_fire, daemon=True).start()

def trigger_vmix_foul():
    """Fire the foul ball overlay in VMix."""
    if not vmix_config['enabled'] or not REQUESTS_AVAILABLE:
        return
    def _fire():
        try:
            url = (f"http://{vmix_config['host']}:{vmix_config['port']}/api/"
                   f"?Function=OverlayInput{vmix_config['foul_overlay_channel']}"
                   f"&Input={vmix_config['foul_input']}")
            http_requests.get(url, timeout=2)
        except Exception as e:
            print(f"[VMix] Foul trigger failed: {e}")
    threading.Thread(target=_fire, daemon=True).start()

def trigger_vmix_homerun(batting_team):
    """Fire the home run overlay in VMix. batting_team is 'home' or 'away'."""
    if not vmix_config['enabled'] or not REQUESTS_AVAILABLE:
        return
    input_num = vmix_config['homerun_home_input'] if batting_team == 'home' else vmix_config['homerun_away_input']
    def _fire():
        try:
            url = (f"http://{vmix_config['host']}:{vmix_config['port']}/api/"
                   f"?Function=OverlayInput{vmix_config['homerun_overlay_channel']}"
                   f"&Input={input_num}")
            http_requests.get(url, timeout=2)
        except Exception as e:
            print(f"[VMix] Home run trigger failed: {e}")
    threading.Thread(target=_fire, daemon=True).start()

def trigger_vmix_bases(bases):
    """Update base visibility on the VMix scorebug GT title using SetImageVisibleOn/Off."""
    if not vmix_config['enabled'] or not REQUESTS_AVAILABLE:
        return
    base_map = {
        'first':  '1stBase.Source',
        'second': '2ndBase.Source',
        'third':  '3rdBase.Source',
    }
    def _fire():
        try:
            host = vmix_config['host']
            port = vmix_config['port']
            inp  = vmix_config['scorebug_input']
            for base_key, selected_name in base_map.items():
                fn = 'SetImageVisibleOn' if bases.get(base_key, False) else 'SetImageVisibleOff'
                url = (f"http://{host}:{port}/api/"
                       f"?Function={fn}"
                       f"&Input={inp}"
                       f"&SelectedName={selected_name}")
                http_requests.get(url, timeout=2)
        except Exception as e:
            print(f"[VMix] Base trigger failed: {e}")
    threading.Thread(target=_fire, daemon=True).start()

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
    'last_hit_batter_idx': None,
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

# Initialize lineup with 9 slots
def init_lineup():
    lineup = []
    for i in range(9):
        lineup.append({
            'name': '',
            'number': '',
            'position': '',
            'season_hr': 0,
            'season_avg': '',
            'season_ops': '',
            'season_rbi': 0,
            'season_obp': '',
            'season_ab': 0,
            'season_h': 0,
            'season_2b': 0,
            'season_3b': 0,
            'season_bb': 0,
            'season_hbp': 0,
            'season_gp': 0,
            'at_bats': 0,
            'plate_appearances': 0,
            'hits': 0,
            'game_stats': {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
            'rbi': 0,
            'runs': 0,
            'sb': 0,
            'season_sb': 0,
            'career_hr': 0, 'career_rbi': 0, 'career_sb': 0,
            'career_h': 0, 'career_ab': 0, 'career_games': 0,
            'career_loaded': False,
            'prev_team':     '',
            'at_bat_log': []
        })
    return lineup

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
        'season_k': 0,          # pre-game season K baseline from sheet
        'career_k': 0,          # career K baseline from pitcher CSV
        'career_k_loaded': False,
    }

game_state['away']['lineup'] = init_lineup()
game_state['home']['lineup'] = init_lineup()

def auto_fetch_sheets():
    """Fetch both lineups from Google Sheets on startup."""
    import csv, io, threading
    def _fetch(team, url):
        if not url:
            return
        try:
            resp = http_requests.get(url, timeout=10)
            resp.raise_for_status()
            reader = csv.reader(io.StringIO(resp.text))
            rows = list(reader)
            if not rows:
                return
            header = [h.strip().upper() for h in rows[0]]
            def col(names):
                for name in names:
                    for i, h in enumerate(header):
                        if name in h:
                            return i
                return None
            c_name   = col(['PLAYER NAME', 'NAME'])
            c_number = col(['PLAYER #', 'PLAYER#', 'NUMBER'])
            c_pos    = col(['POSITION', 'POS'])
            c_avg    = col(['AVG'])
            c_hr     = col(['HR'])
            c_rbi    = col(['RBI'])
            c_ops    = col(['OPS'])
            c_obp    = col(['OBP'])
            # Season AB and H are always in columns N (13) and O (14)
            # Season 2B, 3B, BB are in columns P (15), Q (16), R (17)
            c_season_ab = 13
            c_season_h  = 14
            c_season_2b = 15
            c_season_3b = 16
            c_season_bb  = 17
            c_season_hbp = 18
            # Try header lookup first, fall back to known column positions
            c_sb = col(['SB', 'STOLEN BASES', 'SB#'])
            if c_sb is None:
                c_sb = 19 if team == 'home' else 20  # T=19, U=20
            # GP: Home = column J (9), Away = column L (11)
            c_gp = 9 if team == 'home' else 11
            def safe(row, idx, default=''):
                try: return row[idx].strip() if idx is not None and idx < len(row) else default
                except: return default
            def safe_float(row, idx):
                try:
                    v = safe(row, idx).strip()
                    if not v: return ''
                    # Store exactly as-is from sheet, stripped of leading zero
                    return v[1:] if v.startswith('0.') else v
                except: return ''
            def safe_int(row, idx):
                try:
                    v = safe(row, idx)
                    return int(float(v)) if v else 0
                except: return 0
            batter_rows = [r for r in rows[1:] if r and safe(r, 0) and safe(r, 0).isdigit()][:9]
            for i, row in enumerate(batter_rows):
                existing = game_state[team]['lineup'][i]
                game_state[team]['lineup'][i] = {
                    'name':              safe(row, c_name),
                    'number':            safe(row, c_number),
                    'position':          safe(row, c_pos),
                    'season_hr':         safe_int(row, c_hr),
                    'season_avg':        safe_float(row, c_avg),
                    'season_ops':        safe_float(row, c_ops),
                    'season_rbi':        safe_int(row, c_rbi),
                    'season_obp':        safe_float(row, c_obp),
                    'season_ab':         safe_int(row, c_season_ab),
                    'season_h':          safe_int(row, c_season_h),
                    'season_2b':         safe_int(row, c_season_2b),
                    'season_3b':         safe_int(row, c_season_3b),
                    'season_bb':         safe_int(row, c_season_bb),
                    'season_hbp':        safe_int(row, c_season_hbp),
                    'season_gp':         safe_int(row, c_gp),
                    'season_sb':         safe_int(row, c_sb),
                    'at_bats':           0,
                    'plate_appearances': 0,
                    'hits':              0,
                    'rbi':               0,
                    'runs':              0,
                    'sb':                0,
                    'career_hr':         0,
                    'career_rbi':        0,
                    'career_sb':         0,
                    'career_h':          0,
                    'career_ab':         0,
                    'career_runs':       0,
                    'career_games':      0,
                    'career_loaded':     False,
                    'prev_team':         '',
                    'game_stats':        {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
                    'at_bat_log':        [],
                }
            print(f"[Sheets] Loaded {len(batter_rows)} players for {team} team")
            # Pre-load career stats for all imported players in background
            def _preload_career(lineup_ref):
                import time
                time.sleep(1)  # small delay to let lineup settle
                for player in lineup_ref:
                    if player.get('name') and not player.get('career_loaded'):
                        career = fetch_career_stats(player['name'])
                        if career:
                            player.update(career)
                        player['career_loaded'] = True
                print(f"[Sheets] Career stats preloaded for {team} team")
            threading.Thread(target=_preload_career, args=(game_state[team]['lineup'],), daemon=True).start()
        except Exception as e:
            print(f"[Sheets] Failed to load {team} lineup: {e}")
    threading.Thread(target=_fetch, args=('away', sheets_config['away_url']), daemon=True).start()
    threading.Thread(target=_fetch, args=('home', sheets_config['home_url']), daemon=True).start()

auto_fetch_sheets()

# Undo history (stores up to 10 states)
undo_history = []
max_undo_history = 10

def save_state_to_history():
    """Save current game state to undo history"""
    import copy
    state_copy = copy.deepcopy(game_state)
    undo_history.append(state_copy)
    if len(undo_history) > max_undo_history:
        undo_history.pop(0)  # Remove oldest state

@app.route('/')
def index():
    """Serve the main HTML interface, or redirect to setup if not configured."""
    cfg = load_config()
    if not config_complete(cfg):
        from flask import redirect
        return redirect('/setup')
    # Look for index.html next to the exe/script first (the documented way
    # teams ship it), then fall back to the PyInstaller bundle dir if the
    # file was packed inside the exe instead.
    candidates = ['index.html']
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.join(getattr(sys, '_MEIPASS', ''), 'index.html'))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'index.html'))
    for path in candidates:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return f.read()
        except (FileNotFoundError, OSError):
            continue
    return """
        <h1>Setup Required</h1>
        <p>Please place index.html in the same directory as baseball_scoreboard.py</p>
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
    <div class="section-title">Lineup Sheets (optional)</div>
    <p class="hint" style="margin-bottom:10px">In Google Sheets: File → Share → Publish to web → CSV format</p>
    <label>Home Lineup Google Sheet URL</label>
    <input id="home_lineup_url" placeholder="https://docs.google.com/spreadsheets/d/e/.../pub?output=csv" value="{v('home_lineup_url')}">
    <label>Away Lineup Google Sheet URL</label>
    <input id="away_lineup_url" placeholder="https://docs.google.com/spreadsheets/d/e/.../pub?output=csv" value="{v('away_lineup_url')}">
  </div>

  <div class="section">
    <div class="section-title">Career Stats</div>
    <label>Career Batting Stats CSV URL</label>
    <input id="career_batting_csv" placeholder="https://docs.google.com/spreadsheets/..." value="{v('career_batting_csv')}">
    <p class="hint">Published CSV of your career batting stats sheet</p>
    <label>Career Pitching Stats CSV URL</label>
    <input id="career_pitching_csv" placeholder="https://docs.google.com/spreadsheets/..." value="{v('career_pitching_csv')}">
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
    const fields = ['team_name','home_team_abbrev','home_lineup_url','away_lineup_url',
                    'career_batting_csv','career_pitching_csv','vmix_host','vmix_port',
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
    global APPS_SCRIPT_URL, CAREER_STATS_CSV, CAREER_PITCHER_CSV, CBL_STATS_URL
    global _career_cache_loaded, _pitcher_cache_loaded, _batting_season_loaded, _pitching_season_cache_loaded
    global SUPABASE_SEASON, LAST_SEASON
    cfg = load_config()
    season = cfg.get('supabase_season', '').strip() or _league_season
    if season != SUPABASE_SEASON:
        SUPABASE_SEASON = season
        _batting_season_loaded = _pitching_season_cache_loaded = False
    LAST_SEASON = cfg.get('last_season', '').strip() or previous_season(SUPABASE_SEASON)
    vmix_config['single_line_commands'] = _command_lines(cfg.get('vmix_single_line_commands'))
    vmix_config['full_layout_commands'] = _command_lines(cfg.get('vmix_full_layout_commands'))
    APPS_SCRIPT_URL   = cfg.get('apps_script_url', '').strip() or APPS_SCRIPT_URL
    CAREER_STATS_CSV  = cfg.get('career_batting_csv', '').strip() or CAREER_STATS_CSV
    CAREER_PITCHER_CSV= cfg.get('career_pitching_csv', '').strip() or CAREER_PITCHER_CSV
    CBL_STATS_URL     = cfg.get('cbl_stats_url', CBL_STATS_URL).strip().rstrip('/')
    if cfg.get('home_lineup_url'): sheets_config['home_url'] = cfg['home_lineup_url'].strip()
    if cfg.get('away_lineup_url'): sheets_config['away_url'] = cfg['away_lineup_url'].strip()
    vmix_config['host']                      = cfg.get('vmix_host', vmix_config['host'])
    vmix_config['port']                      = int(cfg.get('vmix_port', vmix_config['port']))
    vmix_config['homerun_home_input']        = int(cfg.get('vmix_homerun_home_input', vmix_config['homerun_home_input']))
    vmix_config['homerun_away_input']        = int(cfg.get('vmix_homerun_away_input', vmix_config['homerun_away_input']))
    vmix_config['strikeout_input']           = int(cfg.get('vmix_strikeout_input', vmix_config['strikeout_input']))
    vmix_config['foul_input']                = int(cfg.get('vmix_foul_input', vmix_config['foul_input']))
    vmix_config['scorebug_input']            = cfg.get('vmix_scorebug_input', vmix_config['scorebug_input'])
    # Bust career caches so they reload with new URLs
    _career_cache_loaded  = False
    _pitcher_cache_loaded = False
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

def clean_csv_stats(csv):
    """Post-process CSV to fix leading zeros, pad short decimals, and quote
    stat fields so VMix treats them as text strings not numbers."""
    import re
    stat_fields = {'avg','season_avg','season_obp','season_ops','new_avg',
                   'new_obp','new_ops','batter_stat'}
    def fix_value(m):
        field = m.group(1)
        val   = m.group(2).strip()
        if field not in stat_fields:
            return m.group(0)
        try:
            f = float(val)
            if f >= 1:
                formatted = f"{f:.3f}"
            else:
                formatted = f".{round(f * 1000):03d}"
        except:
            formatted = val
        # Output clean formatted value
        return f"{field},{formatted}"
    return re.sub(r'^([^,\n]+),([\d.]+)$', fix_value, csv, flags=re.MULTILINE)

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
# Keep STAT_LABELS pointing to full for any code still using it
STAT_LABELS = STAT_LABELS_FULL
# These are plate appearances but NOT official at-bats
NON_AB_STATS = {'BB', 'HBP', 'SAC'}

def build_game_line(batter):
    """Build game line. Full words for 1-3 PAs, abbreviated after 3."""
    from collections import Counter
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
                'game_stats': {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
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
                    'live': live_public_status()})

@app.route('/api/undo', methods=['POST'])
def undo_action():
    """Undo the last action"""
    global game_state
    if len(undo_history) > 0:
        game_state.clear()
        game_state.update(undo_history.pop())
        # Sync VMix bases to the restored state
        trigger_vmix_bases(game_state['bases'])
        return jsonify({'success': True, 'undo_available': len(undo_history) > 0})
    return jsonify({'success': False, 'message': 'No actions to undo'})

@app.route('/api/vmix')
def vmix_output():
    batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    
    batter = batting_team['lineup'][batting_team['current_batter_index']] if batting_team['lineup'] else None
    pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']] if pitching_team['pitchers'] else None
    
    return jsonify({
        'away_team': game_state['away']['name'],
        'away_abbr': game_state['away']['abbr'],
        'home_team': game_state['home']['name'],
        'home_abbr': game_state['home']['abbr'],
        'away_runs': game_state['away']['score']['R'],
        'away_hits': game_state['away']['score']['H'],
        'away_errors': game_state['away']['score']['E'],
        'home_runs': game_state['home']['score']['R'],
        'home_hits': game_state['home']['score']['H'],
        'home_errors': game_state['home']['score']['E'],
        'inning': game_state['inning'],
        'inning_half': 'TOP' if game_state['top_inning'] else 'BOTTOM',
        'outs': game_state['outs'],
        'balls': game_state['balls'],
        'strikes': game_state['strikes'],
        'base_1': game_state['bases']['first'],
        'base_2': game_state['bases']['second'],
        'base_3': game_state['bases']['third'],
        'current_batter': batter['name'] if batter else '',
        'batter_number': batter['number'] if batter else '',
        'batter_position': batter['position'] if batter else '',
        'current_pitcher': pitcher['name'] if pitcher else '',
        'pitcher_number': pitcher['number'] if pitcher else '',
        'pitch_count': pitcher['pitch_count'] if pitcher else 0
    })

@app.route('/api/scoreboard.json')
def scoreboard_json():
    """Scoreboard data for VMix - Completely flat structure"""
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
    
    pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']] if pitching_team['pitchers'] else None
    batter = batting_team['lineup'][batting_team['current_batter_index']] if batting_team['lineup'] else None
    
    # Get pitcher info
    pitcher_last_name = ''
    pitcher_full_name = ''
    pitcher_number = ''
    if pitcher and pitcher['name']:
        pitcher_full_name = pitcher['name']
        name_parts = pitcher['name'].strip().split()
        pitcher_last_name = name_parts[-1] if name_parts else ''
        pitcher_number = pitcher.get('number', '')
    
    # Get batter info
    batter_display = ''
    batter_full_name = ''
    batter_number = ''
    batter_position = ''
    batter_order = 0
    if batter:
        batter_order = batting_team['current_batter_index'] + 1
        batter_full_name = batter.get('name', '')
        batter_number = batter.get('number', '')
        batter_position = batter.get('position', '')
        if batter['name']:
            name_parts = batter['name'].strip().split()
            batter_last_name = name_parts[-1] if name_parts else batter['name']
            batter_display = f"{batter_order}. {batter_last_name}"
        else:
            batter_display = f"{batter_order}. Player {batter_order}"
    
    # Inning display (e.g., "T3" or "B7")
    inning_short = ('T' if game_state['top_inning'] else 'B') + str(game_state['inning'])
    
    # Count display (e.g., "2-1")
    count = f"{game_state['balls']}-{game_state['strikes']}"
    
    # Bases
    runners_on = sum(1 for v in game_state['bases'].values() if v)
    
    # Inning indicator image path
    inning_indicator_image = r'C:\Users\GFX-01\Documents\2026 Barnstormers\Scorebug Assets\top.png' if game_state['top_inning'] else r'C:\Users\GFX-01\Documents\2026 Barnstormers\Scorebug Assets\bottom.png'
    
    return jsonify({
        # Game State
        'inning': game_state['inning'],
        'inning_half': 'TOP' if game_state['top_inning'] else 'BOTTOM',
        'inning_short': inning_short,
        'is_top': 1 if game_state['top_inning'] else 0,
        'is_bottom': 0 if game_state['top_inning'] else 1,
        'inning_indicator_image': inning_indicator_image,
        'balls': game_state['balls'],
        'strikes': game_state['strikes'],
        'outs': game_state['outs'],
        'count': count,

        # Bases
        'base_1': 1 if game_state['bases']['first'] else 0,
        'base_2': 1 if game_state['bases']['second'] else 0,
        'base_3': 1 if game_state['bases']['third'] else 0,
        'runners_on': runners_on,
        'bases_loaded': 1 if (game_state['bases']['first'] and game_state['bases']['second'] and game_state['bases']['third']) else 0,

        # Away Team
        'away_team': game_state['away']['name'],
        'away_abbr': game_state['away']['abbr'],
        'away_runs': game_state['away']['score']['R'],
        'away_hits': game_state['away']['score']['H'],
        'away_errors': game_state['away']['score']['E'],

        # Home Team
        'home_team': game_state['home']['name'],
        'home_abbr': game_state['home']['abbr'],
        'home_runs': game_state['home']['score']['R'],
        'home_hits': game_state['home']['score']['H'],
        'home_errors': game_state['home']['score']['E'],

        # Current Pitcher
        'pitcher': pitcher_full_name,
        'pitcher_last': pitcher_last_name,
        'pitcher_number': pitcher_number,
        'pitch_count': f"P: {pitcher['pitch_count']}" if pitcher else 'P: 0',
        'pitcher_strikeout_ordinal': (str(pitcher['strikeouts']) + (['st','nd','rd'][pitcher['strikeouts']-1] if pitcher['strikeouts'] in [1,2,3] else 'th')) if pitcher and pitcher.get('strikeouts') else '0th',
        'pitcher_strikeouts': pitcher['strikeouts'] if pitcher else 0,
        'pitcher_career_k': (pitcher.get('career_k', 0) or 0) + (pitcher.get('strikeouts', 0) if pitcher else 0) if pitcher else 0,
        'pitcher_season_k': (pitcher.get('season_k', 0) or 0) + (pitcher.get('strikeouts', 0) if pitcher else 0) if pitcher else 0,

        # Current Batter
        'batter': batter_full_name,
        'batter_display': batter_display,
        'batter_number': batter_number,
        'batter_position': batter_position,
        'batter_order': batter_order,
        'batter_stat': (format_combined_avg(batter) if batter and batter.get('at_bats', 0) == 0 and batter.get('plate_appearances', 0) == 0 else f"{batter.get('hits', 0)}-{batter.get('at_bats', 0)}") if batter else '.000',
        'game_final': 1 if game_state.get('game_final') else 0,
    })

# ============================================================================
# CSV ENDPOINTS FOR VMIX
# ============================================================================

@app.route('/api/scoreboard.csv')
def scoreboard_csv():
    """Scoreboard data in CSV format for VMix"""
    from flask import Response
    
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
    
    pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']] if pitching_team['pitchers'] else None
    batter = batting_team['lineup'][batting_team['current_batter_index']] if batting_team['lineup'] else None
    
    # Get pitcher info
    pitcher_last_name = ''
    pitcher_full_name = ''
    pitcher_number = ''
    if pitcher and pitcher['name']:
        pitcher_full_name = pitcher['name']
        name_parts = pitcher['name'].strip().split()
        pitcher_last_name = name_parts[-1] if name_parts else ''
        pitcher_number = pitcher.get('number', '')
    
    # Get batter info
    batter_display = ''
    batter_full_name = ''
    batter_number = ''
    batter_position = ''
    batter_order = 0
    if batter:
        batter_order = batting_team['current_batter_index'] + 1
        batter_full_name = batter.get('name', '')
        batter_number = batter.get('number', '')
        batter_position = batter.get('position', '')
        if batter['name']:
            name_parts = batter['name'].strip().split()
            batter_last_name = name_parts[-1] if name_parts else batter['name']
            batter_display = f"{batter_order}. {batter_last_name}"
        else:
            batter_display = f"{batter_order}. Player {batter_order}"
    
    # Inning display
    inning_short = ('T' if game_state['top_inning'] else 'B') + str(game_state['inning'])
    count = f"{game_state['balls']}-{game_state['strikes']}"
    
    # Bases
    bases_loaded = game_state['bases']['first'] and game_state['bases']['second'] and game_state['bases']['third']
    runners_on = sum(1 for v in game_state['bases'].values() if v)
    
    # Inning indicator image path
    inning_indicator_image = r'C:\Users\GFX-01\Documents\2026 Barnstormers\Scorebug Assets\top.png' if game_state['top_inning'] else r'C:\Users\GFX-01\Documents\2026 Barnstormers\Scorebug Assets\bottom.png'
    
    # Build CSV - two rows: header and data
    csv_data = "Field,Value\n"
    csv_data += f"inning,{game_state['inning']}\n"
    csv_data += f"inning_half,{'TOP' if game_state['top_inning'] else 'BOTTOM'}\n"
    csv_data += f"inning_short,{inning_short}\n"
    csv_data += f"is_top,{1 if game_state['top_inning'] else 0}\n"
    csv_data += f"is_bottom,{0 if game_state['top_inning'] else 1}\n"
    csv_data += f"inning_indicator_image,{inning_indicator_image}\n"
    csv_data += f"balls,{game_state['balls']}\n"
    csv_data += f"strikes,{game_state['strikes']}\n"
    csv_data += f"outs,{game_state['outs']}\n"
    csv_data += f"count,{count}\n"
    csv_data += f"base_1,{1 if game_state['bases']['first'] else 0}\n"
    csv_data += f"base_2,{1 if game_state['bases']['second'] else 0}\n"
    csv_data += f"base_3,{1 if game_state['bases']['third'] else 0}\n"
    csv_data += f"runners_on,{runners_on}\n"
    csv_data += f"bases_loaded,{1 if bases_loaded else 0}\n"
    csv_data += f"away_team,{game_state['away']['name']}\n"
    csv_data += f"away_abbr,{game_state['away']['abbr']}\n"
    csv_data += f"away_runs,{game_state['away']['score']['R']}\n"
    csv_data += f"away_hits,{game_state['away']['score']['H']}\n"
    csv_data += f"away_errors,{game_state['away']['score']['E']}\n"
    csv_data += f"home_team,{game_state['home']['name']}\n"
    csv_data += f"home_abbr,{game_state['home']['abbr']}\n"
    csv_data += f"home_runs,{game_state['home']['score']['R']}\n"
    csv_data += f"home_hits,{game_state['home']['score']['H']}\n"
    csv_data += f"home_errors,{game_state['home']['score']['E']}\n"
    csv_data += f"pitcher,{pitcher_full_name}\n"
    csv_data += f"pitcher_last,{pitcher_last_name}\n"
    csv_data += f"pitcher_number,{pitcher_number}\n"
    csv_data += f"pitch_count,P: {pitcher['pitch_count'] if pitcher else 0}\n"
    # Strikeout ordinal for graphic (1st, 2nd, 3rd, etc.)
    k_count = pitcher['strikeouts'] if pitcher else 0
    k_suffixes = {1:'st', 2:'nd', 3:'rd'}
    k_suffix = k_suffixes.get(k_count if k_count <= 20 else k_count % 10, 'th')
    csv_data += f"pitcher_strikeout_ordinal,{k_count}{k_suffix}\n"
    csv_data += f"pitcher_strikeouts,{k_count}\n"
    csv_data += f"batter,{batter_full_name}\n"
    csv_data += f"batter_display,{batter_display}\n"
    csv_data += f"batter_number,{batter_number}\n"
    csv_data += f"batter_position,{batter_position}\n"
    csv_data += f"batter_order,{batter_order}\n"
    batter_stat = strip_leading_zero(format_combined_avg(batter)) if batter and batter.get('at_bats', 0) == 0 and batter.get('plate_appearances', 0) == 0 else (f"{batter.get('hits', 0)}-{batter.get('at_bats', 0)}" if batter else '.000')
    csv_data += f"batter_stat,{batter_stat}\n"
    csv_data += f"game_final,{1 if game_state.get('game_final') else 0}\n"
    
    return Response(clean_csv_stats(csv_data), mimetype='text/csv')

@app.route('/api/homerun.csv')
def homerun_csv():
    """CSV output for the home run graphic overlay."""
    hr = game_state.get('last_homerun', {})
    csv_data = "Field,Value\n"
    csv_data += f"type,{hr.get('type', '')}\n"
    csv_data += f"batter_name,{hr.get('batter_name', '')}\n"
    csv_data += f"batter_number,{hr.get('batter_number', '')}\n"
    csv_data += f"season_hr,{hr.get('season_hr', 0)}\n"
    csv_data += f'season_hr_label,"{hr.get("season_hr_label", "")}"\n'
    csv_data += f"team,{hr.get('team', '')}\n"
    return Response(clean_csv_stats(csv_data), mimetype='text/csv')

@app.route('/api/homepitcher.csv')
def home_pitcher_csv():
    """CSV output for the home team's starting pitcher graphic."""
    pitchers = game_state['home']['pitchers']
    if not pitchers:
        csv_data = "Field,Value\nname,\nnumber,\ninnings_pitched,0.0\nstrikeouts,0\nwalks,0\nhits_allowed,0\n"
        return Response(clean_csv_stats(csv_data), mimetype='text/csv')

    pitcher = pitchers[0]
    csv_data = "Field,Value\n"
    csv_data += f"name,{pitcher.get('name', '')}\n"
    csv_data += f"number,{pitcher.get('number', '')}\n"
    csv_data += f"innings_pitched,{format_ip(pitcher.get('outs_recorded', 0))}\n"
    csv_data += f"strikeouts,{pitcher.get('strikeouts', 0)}\n"
    csv_data += f"career_k,{(pitcher.get('career_k', 0) or 0) + pitcher.get('strikeouts', 0)}\n"
    csv_data += f"season_k,{(pitcher.get('season_k', 0) or 0) + pitcher.get('strikeouts', 0)}\n"
    csv_data += f"walks,{pitcher.get('walks', 0)}\n"
    csv_data += f"hits_allowed,{pitcher.get('hits_allowed', 0)}\n"
    return Response(clean_csv_stats(csv_data), mimetype='text/csv')

@app.route('/api/awaypitcher.csv')
def away_pitcher_csv():
    """CSV output for the away team's starting pitcher graphic."""
    pitchers = game_state['away']['pitchers']
    if not pitchers:
        csv_data = "Field,Value\nname,\nnumber,\ninnings_pitched,0.0\nstrikeouts,0\nwalks,0\nhits_allowed,0\n"
        return Response(clean_csv_stats(csv_data), mimetype='text/csv')

    pitcher = pitchers[0]
    csv_data = "Field,Value\n"
    csv_data += f"name,{pitcher.get('name', '')}\n"
    csv_data += f"number,{pitcher.get('number', '')}\n"
    csv_data += f"innings_pitched,{format_ip(pitcher.get('outs_recorded', 0))}\n"
    csv_data += f"strikeouts,{pitcher.get('strikeouts', 0)}\n"
    csv_data += f"career_k,{(pitcher.get('career_k', 0) or 0) + pitcher.get('strikeouts', 0)}\n"
    csv_data += f"season_k,{(pitcher.get('season_k', 0) or 0) + pitcher.get('strikeouts', 0)}\n"
    csv_data += f"walks,{pitcher.get('walks', 0)}\n"
    csv_data += f"hits_allowed,{pitcher.get('hits_allowed', 0)}\n"
    return Response(clean_csv_stats(csv_data), mimetype='text/csv')

# ============================================================================
# XML ENDPOINTS FOR VMIX
# ============================================================================

def make_xml(root_tag, fields):
    """Build XML in two-column row format for VMix data source compatibility.
    VMix reads this like a CSV table with Field and Value columns."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f'<{root_tag}>']
    for key, value in fields.items():
        safe_val = str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('"', '&quot;')
        lines.append(f'  <row><Field>{key}</Field><Value>{safe_val}</Value></row>')
    lines.append(f'</{root_tag}>')
    return '\n'.join(lines)

@app.route('/api/scoreboard.xml')
def scoreboard_xml():
    batting_team  = game_state['away'] if game_state['top_inning'] else game_state['home']
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    batter  = batting_team['lineup'][batting_team['current_batter_index']] if batting_team['lineup'] else None
    pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']] if pitching_team['pitchers'] else None

    inning_short = ('T' if game_state['top_inning'] else 'B') + str(game_state['inning'])
    count = f"{game_state['balls']}-{game_state['strikes']}"
    runners_on = sum(1 for v in game_state['bases'].values() if v)
    bases_loaded = 1 if all(game_state['bases'].values()) else 0

    batter_full_name = batter.get('name', '') if batter else ''
    batter_last_name = batter_full_name.strip().split()[-1] if batter_full_name.strip() else ''
    batter_number    = batter.get('number', '') if batter else ''
    batter_position  = batter.get('position', '') if batter else ''
    batter_order     = batting_team['current_batter_index'] + 1 if batting_team['lineup'] else 0
    batter_display   = f"{batter_order}. {batter_last_name}" if batter_last_name else f"{batter_order}. Player {batter_order}"
    batter_stat      = strip_leading_zero(format_combined_avg(batter)) if batter and batter.get('at_bats', 0) == 0 and batter.get('plate_appearances', 0) == 0 else (f"{batter.get('hits', 0)}-{batter.get('at_bats', 0)}" if batter else '.000')

    pitcher_full_name = pitcher.get('name', '') if pitcher else ''
    pitcher_last_name = pitcher_full_name.strip().split()[-1] if pitcher_full_name.strip() else ''
    pitcher_number    = pitcher.get('number', '') if pitcher else ''
    k_count = pitcher['strikeouts'] if pitcher else 0
    k_suffixes = {1: 'st', 2: 'nd', 3: 'rd'}
    k_suffix = k_suffixes.get(k_count if k_count <= 20 else k_count % 10, 'th')

    fields = {
        'inning': game_state['inning'],
        'inning_half': 'TOP' if game_state['top_inning'] else 'BOTTOM',
        'inning_short': inning_short,
        'is_top': 1 if game_state['top_inning'] else 0,
        'is_bottom': 0 if game_state['top_inning'] else 1,
        'balls': game_state['balls'],
        'strikes': game_state['strikes'],
        'outs': game_state['outs'],
        'count': count,
        'base_1': 1 if game_state['bases']['first'] else 0,
        'base_2': 1 if game_state['bases']['second'] else 0,
        'base_3': 1 if game_state['bases']['third'] else 0,
        'runners_on': runners_on,
        'bases_loaded': bases_loaded,
        'away_team': game_state['away']['name'],
        'away_abbr': game_state['away']['abbr'],
        'away_runs': game_state['away']['score']['R'],
        'away_hits': game_state['away']['score']['H'],
        'away_errors': game_state['away']['score']['E'],
        'home_team': game_state['home']['name'],
        'home_abbr': game_state['home']['abbr'],
        'home_runs': game_state['home']['score']['R'],
        'home_hits': game_state['home']['score']['H'],
        'home_errors': game_state['home']['score']['E'],
        'pitcher': pitcher_full_name,
        'pitcher_last': pitcher_last_name,
        'pitcher_number': pitcher_number,
        'pitch_count': f"P: {pitcher['pitch_count']}" if pitcher else 'P: 0',
        'pitcher_strikeout_ordinal': f"{k_count}{k_suffix}",
        'pitcher_strikeouts': k_count,
        'batter': batter_full_name,
        'batter_display': batter_display,
        'batter_number': batter_number,
        'batter_position': batter_position,
        'batter_order': batter_order,
        'batter_stat': batter_stat,
    }
    return Response(make_xml('scoreboard', fields), mimetype='application/xml')

@app.route('/api/homerun.xml')
def homerun_xml():
    hr = game_state.get('last_homerun', {})
    fields = {
        'type': hr.get('type', ''),
        'batter_name': hr.get('batter_name', ''),
        'batter_number': hr.get('batter_number', ''),
        'season_hr': hr.get('season_hr', 0),
        'season_hr_label': hr.get('season_hr_label', ''),
        'team': hr.get('team', ''),
    }
    return Response(make_xml('homerun', fields), mimetype='application/xml')

@app.route('/api/milestone.csv')
def milestone_csv():
    """CSV output for the milestone graphic overlay. vMix polls this endpoint."""
    ms = game_state.get('last_milestone', {})
    csv_data = "Field,Value\n"
    csv_data += f"player_name,{ms.get('player_name', '')}\n"
    csv_data += f"player_number,{ms.get('player_number', '')}\n"
    csv_data += f"stat_key,{ms.get('stat_key', '')}\n"
    csv_data += f"milestone,{ms.get('milestone', '')}\n"
    csv_data += f'label,"{ms.get("label", "")}"\n'
    csv_data += f'display,"{ms.get("display", "")}"\n'
    csv_data += f"team,{ms.get('team', '')}\n"
    csv_data += f"is_record,{'1' if ms.get('is_record') else '0'}\n"
    csv_data += f"previous_holder,{ms.get('previous_holder', '')}\n"
    csv_data += f"previous_value,{ms.get('previous_value', '')}\n"
    return Response(clean_csv_stats(csv_data), mimetype='text/csv')

@app.route('/api/milestone.xml')
def milestone_xml():
    """XML output for the milestone graphic overlay."""
    ms = game_state.get('last_milestone', {})
    fields = {
        'player_name':   ms.get('player_name', ''),
        'player_number': ms.get('player_number', ''),
        'stat_key':      ms.get('stat_key', ''),
        'milestone':     ms.get('milestone', ''),
        'label':         ms.get('label', ''),
        'display':       ms.get('display', ''),
        'team':          ms.get('team', ''),
        'is_record':     '1' if ms.get('is_record') else '0',
        'previous_holder': ms.get('previous_holder', ''),
        'previous_value':  ms.get('previous_value', ''),
    }
    return Response(make_xml('milestone', fields), mimetype='application/xml')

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

@app.route('/api/career-lookup', methods=['POST'])
def career_lookup():
    """Manually look up a player's career stats."""
    data = request.json
    name = data.get('name', '')
    if not name:
        return jsonify({'found': False, 'error': 'No name provided'})
    stats = fetch_career_stats(name)
    if stats:
        return jsonify({'found': True, **stats})
    known = sorted(_career_cache_full.keys())
    return jsonify({'found': False, 'error': f'No career stats found for "{name}"', 'known_players': known})

@app.route('/api/career-refresh', methods=['POST'])
def career_refresh():
    """Force-reload the career stats CSV from Google Sheets."""
    refresh_career_cache()
    return jsonify({'success': True, 'players_loaded': len(_career_cache)})

@app.route('/api/pitcher-career-refresh', methods=['POST'])
def pitcher_career_refresh():
    """Force-reload the pitcher career stats CSV."""
    refresh_pitcher_cache()
    return jsonify({'success': True, 'pitchers_loaded': len(_pitcher_cache)})

@app.route('/api/pitcher-career-lookup', methods=['POST'])
def pitcher_career_lookup():
    """Look up a pitcher's career stats."""
    data = request.json
    name = data.get('name', '')
    if not name:
        return jsonify({'found': False, 'error': 'No name provided'})
    stats = fetch_pitcher_career_stats(name)
    if stats:
        return jsonify({'found': True, **stats})
    known = sorted(_pitcher_cache_full.keys())
    return jsonify({'found': False, 'error': f'No career stats found for "{name}"', 'known_pitchers': known})

@app.route('/api/warming-up-pitchers', methods=['GET'])
def warming_up_pitchers():
    """Return the full active pitching staff for each team, straight from the CBL API.

    Rosters are keyed by the CBL teamId resolved from the scoreboard's team names,
    so relievers who never appear in the lineup sheet are still selectable.
    Any pitcher currently in tonight's game gets their live stats merged in.
    """
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()

    result = {'home': [], 'away': [], 'meta': {}}

    for side in ['home', 'away']:
        team      = game_state[side]
        team_name = team.get('name', '')
        team_id   = _resolve_team_id(team_name)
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
            career = (_pitcher_cache_full.get(name.lower())
                      or _pitcher_cache.get(name.lower().split()[-1]) or {})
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
                # Career (CSV)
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

@app.route('/api/linescore.json')
def linescore_json():
    """Linescore data: per-inning runs plus R/H/E."""
    return jsonify(build_linescore())

@app.route('/api/linescore.csv')
def linescore_csv():
    """Linescore as flat CSV for vMix data sources."""
    ls = build_linescore()
    rows = ["Field,Value"]
    rows.append(f"away_name,{ls['away_name']}")
    rows.append(f"home_name,{ls['home_name']}")
    rows.append(f"away_abbr,{ls['away_abbr']}")
    rows.append(f"home_abbr,{ls['home_abbr']}")
    for i, inn in enumerate(ls['innings']):
        rows.append(f"away_{inn},{ls['away_line'][i]}")
        rows.append(f"home_{inn},{ls['home_line'][i]}")
    for k in ('away_R','away_H','away_E','home_R','home_H','home_E'):
        rows.append(f"{k},{ls[k]}")
    rows.append(f"inning,{ls['inning']}")
    rows.append(f"half,{'Top' if ls['top_inning'] else 'Bottom'}")
    rows.append(f"final,{'1' if ls['game_final'] else '0'}")
    return Response("\n".join(rows) + "\n", mimetype='text/csv')

@app.route('/api/linescore.xml')
def linescore_xml():
    """Linescore as XML for vMix."""
    ls = build_linescore()
    def esc(v):
        return (str(v).replace('&','&amp;').replace('<','&lt;')
                      .replace('>','&gt;').replace('"','&quot;'))
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<linescore>']
    parts.append(f"  <away_name>{esc(ls['away_name'])}</away_name>")
    parts.append(f"  <home_name>{esc(ls['home_name'])}</home_name>")
    parts.append(f"  <away_abbr>{esc(ls['away_abbr'])}</away_abbr>")
    parts.append(f"  <home_abbr>{esc(ls['home_abbr'])}</home_abbr>")
    for i, inn in enumerate(ls['innings']):
        parts.append(f"  <away_{inn}>{esc(ls['away_line'][i])}</away_{inn}>")
        parts.append(f"  <home_{inn}>{esc(ls['home_line'][i])}</home_{inn}>")
    for k in ('away_R','away_H','away_E','home_R','home_H','home_E'):
        parts.append(f"  <{k}>{esc(ls[k])}</{k}>")
    parts.append(f"  <inning>{esc(ls['inning'])}</inning>")
    parts.append(f"  <half>{'Top' if ls['top_inning'] else 'Bottom'}</half>")
    parts.append(f"  <final>{'1' if ls['game_final'] else '0'}</final>")
    parts.append('</linescore>')
    return Response("\n".join(parts), mimetype='application/xml')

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

@app.route('/api/cbl-stats/refresh', methods=['POST'])
def cbl_stats_refresh_endpoint():
    """Force-reload the player index (call after a name mismatch or roster change)."""
    if not cbl_stats_available():
        return jsonify({'success': False, 'error': 'CBL_STATS_URL not configured'})
    _cbl_stats_load_player_index(force=True)
    return jsonify({'success': True, 'players_loaded': len(_cbl_stats_player_index)})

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
@app.route('/api/highlight-batters', methods=['GET'])
def highlight_batters():
    """Return every batter on each team for the Preshow player picker, with
    their season batting line + headshot. Mirrors /api/warming-up-pitchers but
    for hitters. Anyone in tonight's lineup is flagged and sorted to the top.
    """
    if not _batting_season_loaded:
        _load_batting_season_stats()

    result = {'home': [], 'away': [], 'meta': {}}
    for side in ['home', 'away']:
        team      = game_state[side]
        team_name = team.get('name', '')
        team_id   = _resolve_team_id_batting(team_name)
        roster    = _batting_rosters.get(team_id, []) if team_id else []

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
            career = (_career_cache_full.get(name.lower())
                      or _career_cache.get(name.lower().split()[-1]) or {})
            return {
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
                # Career (CSV)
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


@app.route('/api/homepitcher.xml')
def home_pitcher_xml():
    pitchers = game_state['home']['pitchers']
    if not pitchers:
        fields = {'name': '', 'number': '', 'innings_pitched': '0.0', 'strikeouts': 0, 'walks': 0, 'hits_allowed': 0}
    else:
        pitcher = pitchers[0]
        fields = {
            'name': pitcher.get('name', ''),
            'number': pitcher.get('number', ''),
            'innings_pitched': format_ip(pitcher.get('outs_recorded', 0)),
            'strikeouts': pitcher.get('strikeouts', 0),
            'walks': pitcher.get('walks', 0),
            'hits_allowed': pitcher.get('hits_allowed', 0),
        }
    return Response(make_xml('pitcher', fields), mimetype='application/xml')

@app.route('/api/awaypitcher.xml')
def away_pitcher_xml():
    pitchers = game_state['away']['pitchers']
    if not pitchers:
        fields = {'name': '', 'number': '', 'innings_pitched': '0.0', 'strikeouts': 0, 'walks': 0, 'hits_allowed': 0}
    else:
        pitcher = pitchers[0]
        fields = {
            'name': pitcher.get('name', ''),
            'number': pitcher.get('number', ''),
            'innings_pitched': format_ip(pitcher.get('outs_recorded', 0)),
            'strikeouts': pitcher.get('strikeouts', 0),
            'walks': pitcher.get('walks', 0),
            'hits_allowed': pitcher.get('hits_allowed', 0),
        }
    return Response(make_xml('pitcher', fields), mimetype='application/xml')

# ============================================================================
# ACTION ENDPOINTS
# ============================================================================

@app.route('/api/ball', methods=['POST'])
def add_ball():
    save_state_to_history()
    game_state['balls'] += 1
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        pitcher['balls'] += 1
    if game_state['balls'] >= 4:
        # Record walk
        if pitching_team['pitchers']:
            pitcher['walks'] += 1
        record_at_bat('BB', is_out=False, is_hit=False, auto_advance=False)
        advance_bases(True)
        game_state['balls'] = 0
        game_state['strikes'] = 0
        return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})
    return jsonify({'success': True})

@app.route('/api/strike', methods=['POST'])
def add_strike():
    save_state_to_history()
    game_state['strikes'] += 1
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        # Only count strike here for strikes 1 & 2; the 3rd strike is counted
        # inside record_at_bat('K') to avoid double counting
        if game_state['strikes'] < 3:
            pitcher['strikes'] += 1
    if game_state['strikes'] >= 3:
        # Record strikeout
        if pitching_team['pitchers']:
            pitcher['strikeouts'] += 1
        action = record_at_bat('K', is_out=True, is_hit=False, auto_advance=False)
        game_state['balls'] = 0
        game_state['strikes'] = 0
        trigger_vmix_strikeout()

        if game_state['outs'] >= 3:
            return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
        else:
            return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})
    return jsonify({'success': True})

@app.route('/api/foul', methods=['POST'])
def add_foul():
    save_state_to_history()
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        pitcher['strikes'] += 1
    if game_state['strikes'] < 2:
        game_state['strikes'] += 1
    trigger_vmix_foul()
    return jsonify({'success': True})

@app.route('/api/hit', methods=['POST'])
def record_hit():
    save_state_to_history()
    data = request.json
    hit_type = data['type']
    stat_map = {'single': '1B', 'double': '2B', 'triple': '3B', 'hr': 'HR'}
    stat = stat_map.get(hit_type, '1B')

    # Increment pitch count for pitcher
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        pitcher['hits_allowed'] += 1

    # Store batter index BEFORE record_at_bat so RBI can be credited correctly if
    # a runner scores later via the Move Runner button (count will be 0-0 by then)
    batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
    game_state['last_hit_batter_idx'] = batting_team['current_batter_index']

    # Record the at-bat
    record_at_bat(stat, is_hit=True, is_out=False, auto_advance=False)
    
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    
    # Only auto-score runs for home runs
    if hit_type == 'hr':
        runs = 1 + sum(1 for v in game_state['bases'].values() if v)
        team['score']['R'] += runs
        hr_batter = team['lineup'][team['current_batter_index']] if team['lineup'] else None
        credit_rbi_smart(runs, batter=hr_batter)
        # Check HR and RBI milestones
        if hr_batter:
            check_milestones_for_player(hr_batter, delta_hr=1, delta_rbi=runs)
        # Credit runs scored to baserunners and batter
        for b in ['first', 'second', 'third']:
            if game_state['bases'][b]:
                credit_run_to_runner(team, game_state['bases'][b])
        # Batter scores too — credit after record_at_bat places them
        batter = team['lineup'][team['current_batter_index']] if team['lineup'] else None
        if batter:
            batter['runs'] = batter.get('runs', 0) + 1
            check_milestones_for_player(batter, delta_r=1)
        game_state['bases'] = {'first': None, 'second': None, 'third': None}
        # Record runs allowed for pitcher
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['runs_allowed'] += runs
        # Fire VMix home run overlay (team-specific)
        batting_team_key = 'away' if game_state['top_inning'] else 'home'
        trigger_vmix_homerun(batting_team_key)
        trigger_vmix_bases(game_state['bases'])

        # Determine HR type label
        hr_type = {1: 'SOLO HOME RUN', 2: '2-RUN HOME RUN', 3: '3-RUN HOME RUN', 4: 'GRAND SLAM'}.get(runs, 'SOLO HOME RUN')

        # Get batter info — season_hr is sheet baseline, game_stats['HR'] already incremented by record_at_bat
        batter_idx = team['current_batter_index']
        batter = team['lineup'][batter_idx] if team['lineup'] else None
        if batter:
            hr_num = (batter.get('season_hr', 0) or 0) + batter.get('game_stats', {}).get('HR', 0)
            suffixes = {1: 'st', 2: 'nd', 3: 'rd'}
            suffix = suffixes.get(hr_num if hr_num <= 20 else hr_num % 10, 'th')
            season_hr_label = f"{hr_num}{suffix} Home Run of the Season"
            game_state['last_homerun'] = {
                'type':            hr_type,
                'batter_name':     batter.get('name', ''),
                'batter_number':   batter.get('number', ''),
                'season_hr':       hr_num,
                'season_hr_label': season_hr_label,
                'team':            batting_team_key
            }
    else:
        # For all other hits, just add to hit count and advance bases manually
        # Runs will be tracked manually by the user
        if hit_type == 'single':
            advance_bases_hit(1)
        elif hit_type == 'double':
            advance_bases_hit(2)
        elif hit_type == 'triple':
            advance_bases_hit(3)
    
    # Reset count and advance to next batter
    game_state['balls'] = 0
    game_state['strikes'] = 0
    
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/ground-out', methods=['POST'])
def record_ground_out():
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    save_state_to_history()
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['pitch_count'] += 1
    record_at_bat('GO', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/fly-out', methods=['POST'])
def record_fly_out():
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    save_state_to_history()
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['pitch_count'] += 1
    record_at_bat('FO', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/gidp', methods=['POST'])
def record_gidp():
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    save_state_to_history()
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['pitch_count'] += 1
    # GIDP = 2 outs, record the at-bat first (increments outs by 1 and outs_recorded by 1)
    record_at_bat('GIDP', is_out=True, is_hit=False, auto_advance=False)
    # Add the second out only if we haven't already hit 3
    if game_state['outs'] < 3:
        game_state['outs'] = min(game_state['outs'] + 1, 3)
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['outs_recorded'] += 1
    game_state['balls'] = 0
    game_state['strikes'] = 0
    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/out', methods=['POST'])
def record_out():
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    """Legacy endpoint kept for compatibility"""
    save_state_to_history()
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['pitch_count'] += 1
    record_at_bat('GO', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/strikeout', methods=['POST'])
def record_strikeout():
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over'})
    save_state_to_history()
    
    # Increment pitch count for pitcher
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        pitcher['strikeouts'] += 1
        check_pitcher_milestones(pitcher, delta_k=1)

    action = record_at_bat('K', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    trigger_vmix_strikeout()

    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    else:
        return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/walk', methods=['POST'])
def record_walk():
    save_state_to_history()
    
    # Increment pitch count for pitcher
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
        pitcher['walks'] += 1
    
    record_at_bat('BB', is_out=False, is_hit=False, auto_advance=False)
    advance_bases(True)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/hbp', methods=['POST'])
def record_hbp():
    save_state_to_history()
    
    # Increment pitch count for pitcher
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
    
    record_at_bat('HBP', is_out=False, is_hit=False, auto_advance=False)
    advance_bases(True)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/roe', methods=['POST'])
def record_roe():
    save_state_to_history()
    
    # Increment pitch count for pitcher
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1
    
    record_at_bat('ROE', is_out=False, is_hit=False, auto_advance=False)
    advance_bases(True)
    team = game_state['home'] if game_state['top_inning'] else game_state['away']
    team['score']['E'] += 1
    game_state['balls'] = 0
    game_state['strikes'] = 0
    
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/sacrifice', methods=['POST'])
def record_sacrifice():
    save_state_to_history()

    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1

    record_at_bat('SAC', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0

    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    else:
        return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/fielders-choice', methods=['POST'])
def record_fielders_choice():
    save_state_to_history()
    data = request.json or {}
    from_base   = data.get('from_base')          # base the thrown-out runner came FROM
    batter_out  = data.get('batter_out', False)  # True if batter was thrown out at first

    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] += 1

    batter_name = get_batter_last_name()
    # is_out=True so game_state['outs'] increments and pitcher['outs_recorded'] increments
    # via record_at_bat — don't double-increment pitcher outs here
    record_at_bat('FC', is_out=True, is_hit=False, auto_advance=False)
    game_state['balls'] = 0
    game_state['strikes'] = 0

    if not batter_out:
        # Most common FC: runner is thrown out, batter reaches safely.
        # Remove the out, advance forced runners, batter to first.
        if from_base and from_base in game_state['bases']:
            game_state['bases'][from_base] = None

        if from_base == 'first':
            # Runner on 1st out at 2nd — batter to 1st, 2nd/3rd unchanged
            game_state['bases']['first'] = batter_name
        elif from_base == 'second':
            # Runner on 2nd out at 3rd — runner on 1st forced to 2nd, batter to 1st
            if game_state['bases']['first']:
                game_state['bases']['second'] = game_state['bases']['first']
            game_state['bases']['first'] = batter_name
        elif from_base == 'third':
            # Runner on 3rd out at home — bases shift up, batter to 1st
            if game_state['bases']['second']:
                game_state['bases']['third'] = game_state['bases']['second']
            if game_state['bases']['first']:
                game_state['bases']['second'] = game_state['bases']['first']
            game_state['bases']['first'] = batter_name
        else:
            # No specific runner / bases empty — batter to first
            game_state['bases']['first'] = batter_name

    # If batter_out=True, runners stay exactly where they are; batter does not reach.

    trigger_vmix_bases(game_state['bases'])

    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    return jsonify({'success': True, 'action': 'next_batter', 'delay': 5})

@app.route('/api/move-runner', methods=['POST'])
def move_runner():
    """Move a runner from one base to the next, or score them from third."""
    save_state_to_history()
    data = request.json
    from_base = data.get('from')   # 'first', 'second', 'third'
    to_base   = data.get('to')     # 'second', 'third', 'scores'
    is_steal  = data.get('is_steal', False)

    runner = game_state['bases'].get(from_base)
    if not runner:
        return jsonify({'success': False, 'error': 'No runner on ' + str(from_base)})

    game_state['bases'][from_base] = None

    # If this is a stolen base, credit SB to the runner and check milestones
    if is_steal and to_base != 'scores':
        batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
        for p in batting_team['lineup']:
            last = p.get('name', '').strip().split()[-1] if p.get('name') else ''
            if last == runner:
                p['sb'] = p.get('sb', 0) + 1
                p['game_stats']['SB'] = p['game_stats'].get('SB', 0) + 1
                check_milestones_for_player(p, delta_sb=1)
                break

    if to_base == 'scores':
        team = game_state['away'] if game_state['top_inning'] else game_state['home']
        team['score']['R'] += 1
        pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['runs_allowed'] += 1
        credit_run_to_runner(team, runner)
        # Credit RBI to the batter responsible — prefer last_hit_batter_idx (set on any hit),
        # fall back to count-based guess (credit_rbi_smart handles this internally)
        credit_rbi_smart()
        # Use same logic for milestone check
        lhb = game_state.get('last_hit_batter_idx')
        if lhb is not None:
            rbi_idx = lhb
        elif game_state['balls'] == 0 and game_state['strikes'] == 0:
            rbi_idx = (team['current_batter_index'] - 1) % 9
        else:
            rbi_idx = team['current_batter_index']
        if team['lineup']:
            check_milestones_for_player(team['lineup'][rbi_idx], delta_rbi=1)
    else:
        game_state['bases'][to_base] = runner

    trigger_vmix_bases(game_state['bases'])
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/runner-out', methods=['POST'])
def runner_out():
    """Remove a runner and add an out (pickoff or caught stealing)."""
    save_state_to_history()
    data = request.json
    base = data.get('base')
    game_state['bases'][base] = None
    game_state['outs'] = min(game_state['outs'] + 1, 3)
    if game_state['outs'] >= 3:
        pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['outs_recorded'] += 1
        trigger_vmix_bases(game_state['bases'])
        return jsonify({'success': True, 'action': 'inning_change', 'delay': 15})
    trigger_vmix_bases(game_state['bases'])
    return jsonify({'success': True})

@app.route('/api/remove-runner', methods=['POST'])
def remove_runner():
    """Remove a runner from a base (caught stealing, pickoff, etc.)"""
    save_state_to_history()
    data = request.json
    base = data.get('base')
    game_state['bases'][base] = None
    trigger_vmix_bases(game_state['bases'])
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/advance-all-runners', methods=['POST'])
def advance_all_runners():
    """Advance all runners one base (wild pitch, balk, passed ball)."""
    save_state_to_history()
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    new_bases = {'first': None, 'second': None, 'third': None}

    if game_state['bases']['third']:
        team['score']['R'] += 1
        runner = game_state['bases']['third']
        credit_run_to_runner(team, runner)
        # No RBI on wild pitch, balk, or passed ball
        pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['runs_allowed'] += 1
    if game_state['bases']['second']:
        new_bases['third'] = game_state['bases']['second']
    if game_state['bases']['first']:
        new_bases['second'] = game_state['bases']['first']

    game_state['bases'] = new_bases
    trigger_vmix_bases(game_state['bases'])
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
    trigger_vmix_bases(game_state['bases'])
    return jsonify({'success': True, 'bases': game_state['bases']})

@app.route('/api/clear-bases', methods=['POST'])
def clear_bases():
    save_state_to_history()
    game_state['bases'] = {'first': None, 'second': None, 'third': None}
    trigger_vmix_bases(game_state['bases'])
    return jsonify({'success': True})

@app.route('/api/set-pitch-count', methods=['POST'])
def set_pitch_count():
    save_state_to_history()
    data = request.json
    count = max(0, int(data.get('count', 0)))
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers']:
        pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        pitcher['pitch_count'] = count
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
    game_state['inning'] = data['inning']
    game_state['top_inning'] = data['top']
    game_state['outs'] = 0
    game_state['balls'] = 0
    game_state['strikes'] = 0
    game_state['bases'] = {'first': None, 'second': None, 'third': None}
    return jsonify({'success': True})

@app.route('/api/reset', methods=['POST'])
def reset_game():
    global undo_history
    game_state['inning'] = 1
    game_state['top_inning'] = True
    game_state['outs'] = 0
    game_state['balls'] = 0
    game_state['strikes'] = 0
    game_state['bases'] = {'first': None, 'second': None, 'third': None}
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
    
    for team in [game_state['away'], game_state['home']]:
        for player in team['lineup']:
            for stat in ('at_bats', 'hits', 'plate_appearances', 'rbi', 'runs', 'sb'):
                player[stat] = 0
            player.pop('stats_locked', None)
            player.pop('live_hold', None)
            player['game_stats'] = {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0}
            player['at_bat_log'] = []
        team['inning_runs'] = []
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
    
    game_state['last_hit_batter_idx'] = None

    # Next person to open the scoreboard lands on Game Setup; the live feed is
    # disconnected so yesterday's box score can't fill today's stats.
    game_state.setdefault('setup', {})['complete'] = False
    live_disconnect()

    # Clear undo history
    undo_history = []
    
    return jsonify({'success': True})

@app.route('/api/save-game', methods=['POST'])
def save_game():
    """Save current game to file"""
    try:
        game_id = game_state['game_id']
        filename = f"{GAMES_DIR}/game_{game_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        
        # Add metadata
        save_data = {
            **game_state,
            'saved_at': datetime.now().isoformat()
        }
        
        with open(filename, 'w') as f:
            json.dump(save_data, f, indent=2)
        
        return jsonify({
            'success': True,
            'filename': filename,
            'game_id': game_id
        })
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
    """Load a saved game"""
    global game_state, undo_history
    try:
        # Find the game file
        for filename in os.listdir(GAMES_DIR):
            if game_id in filename and filename.endswith('.json'):
                filepath = os.path.join(GAMES_DIR, filename)
                with open(filepath, 'r') as f:
                    loaded_data = json.load(f)
                    
                    # Remove metadata fields
                    loaded_data.pop('saved_at', None)
                    
                    # Update game state
                    game_state.clear()
                    game_state.update(loaded_data)
                    
                    # Clear undo history
                    undo_history = []
                    
                    return jsonify({'success': True, 'message': 'Game loaded successfully'})
        
        return jsonify({'success': False, 'error': 'Game not found'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/api/manual-score', methods=['POST'])
def manual_score():
    save_state_to_history()
    data = request.json
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    team['score'][data['stat']] = max(0, team['score'][data['stat']] + data['delta'])
    return jsonify({'success': True})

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
    """Add an out without affecting player stats or resetting the count"""
    if game_state['outs'] >= 3:
        return jsonify({'success': False, 'error': 'Inning already over — 3 outs recorded'})
    save_state_to_history()
    prev_outs = game_state['outs']
    game_state['outs'] = min(game_state['outs'] + 1, 3)

    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
    if pitching_team['pitchers'] and game_state['outs'] > prev_outs:
        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['outs_recorded'] += 1

    if game_state['outs'] >= 3:
        return jsonify({'success': True, 'inning_change_delay': 15})
    else:
        return jsonify({'success': True})

@app.route('/api/set-batter', methods=['POST'])
def set_batter():
    """Manually set which batter is up to plate"""
    save_state_to_history()
    data = request.json
    team_key = 'away' if game_state['top_inning'] else 'home'
    idx = data.get('index', 0)
    if 0 <= idx < len(game_state[team_key]['lineup']):
        game_state[team_key]['current_batter_index'] = idx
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
    """Add a name+number sub entry (batter or pitcher) without requiring them to be in the pre-set lineup"""
    save_state_to_history()
    data = request.json
    role = data.get('role')  # 'batter' or 'pitcher'
    team_key = data.get('team')  # 'away' or 'home'
    name = data.get('name', '')
    number = data.get('number', '')
    position = data.get('position', '')

    team = game_state[team_key]
    if role == 'pitcher':
        new_pitcher = init_pitcher()
        new_pitcher['name'] = name
        new_pitcher['number'] = number
        team['pitchers'].append(new_pitcher)
        team['current_pitcher_index'] = len(team['pitchers']) - 1
        game_state['balls'] = 0
        game_state['strikes'] = 0
    elif role == 'batter':
        idx = team['current_batter_index']
        old_player = team['lineup'][idx]

        # Archive the old player's stats before wiping the slot
        if old_player.get('name') or old_player.get('at_bats', 0) > 0 or old_player.get('plate_appearances', 0) > 0:
            archived = dict(old_player)
            archived['batting_order_slot'] = idx + 1
            archived['subbed_out_inning'] = game_state['inning']
            archived['subbed_out_half'] = 'top' if game_state['top_inning'] else 'bottom'
            if 'substituted_players' not in team:
                team['substituted_players'] = []
            team['substituted_players'].append(archived)

        # Reset the slot fresh for the new player
        team['lineup'][idx] = {
            'name': name,
            'number': number,
            'position': position if position else old_player.get('position', ''),
            'season_avg': '', 'season_obp': '', 'season_ops': '',
            'season_rbi': 0, 'season_hr': 0, 'season_ab': 0, 'season_h': 0,
            'season_2b': 0, 'season_3b': 0, 'season_bb': 0, 'season_hbp': 0,
            'season_gp': 0,
            'at_bats': 0, 'plate_appearances': 0, 'hits': 0, 'rbi': 0, 'runs': 0,
            'game_stats': {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
            'at_bat_log': []
        }
        # Kick off Supabase fetch in background after slot is initialized
        if name:
            def _fetch(team_ref=team, slot=idx, player_name=name):
                stats = fetch_player_stats_from_supabase(player_name)
                if stats:
                    team_ref['lineup'][slot].update(stats)
            threading.Thread(target=_fetch, daemon=True).start()
        game_state['balls'] = 0
        game_state['strikes'] = 0
    return jsonify({'success': True})

@app.route('/api/lookup-player', methods=['POST'])
def lookup_player():
    """Manually fetch a player's stats from Supabase by name."""
    data = request.json
    name = data.get('name', '')
    team_key = data.get('team', 'home')
    idx = int(data.get('index', game_state[team_key]['current_batter_index']))
    if not name:
        return jsonify({'success': False, 'error': 'No name provided'})
    stats = fetch_player_stats_from_supabase(name)
    if stats:
        game_state[team_key]['lineup'][idx].update(stats)
        return jsonify({'success': True, 'stats': stats})
    return jsonify({'success': False, 'error': f'No stats found for "{name}"'})

@app.route('/api/debug-supabase')
def debug_supabase():
    """Hit this in your browser to diagnose the Supabase connection.
    Usage: http://localhost:5000/api/debug-supabase
           http://localhost:5000/api/debug-supabase?name=Rempel
    """
    name = request.args.get('name', '')
    try:
        base = 'https://wbxajvgduyqycpajxkco.supabase.co'
        url  = f'{base}/functions/v1/stats-api/stats/batting'
        params = {'season': SUPABASE_SEASON}
        resp = http_requests.get(url, headers=SUPABASE_HEADERS, params=params, timeout=10)
        players = resp.json() if resp.ok else None
        result = {
            'http_status': resp.status_code,
            'season_queried': SUPABASE_SEASON,
            'url': url,
            'response_type': type(players).__name__,
            'player_count': len(players) if isinstance(players, list) else None,
            'first_5_names': [p.get('fullName') for p in players[:5]] if isinstance(players, list) else None,
            'raw_response_if_error': resp.text[:1000] if not resp.ok else None,
        }
        if name and isinstance(players, list):
            search = name.strip().lower()
            matches = [p for p in players if search in (p.get('fullName') or '').lower()]
            result['search_name'] = name
            result['matching_players'] = [p.get('fullName') for p in matches]
            result['matched_record'] = matches[0] if matches else None
        return jsonify(result)
    except Exception as e:
        return jsonify({'error': str(e), 'type': type(e).__name__})

@app.route('/api/game-line-mode', methods=['GET'])
def get_game_line_mode():
    return jsonify({'mode': game_line_mode})

@app.route('/api/game-line-mode', methods=['POST'])
def set_game_line_mode():
    global game_line_mode
    data = request.json
    game_line_mode = data.get('mode', 'full')
    return jsonify({'success': True, 'mode': game_line_mode})

@app.route('/api/sheets-config', methods=['GET'])
def get_sheets_config():
    return jsonify(sheets_config)

@app.route('/api/sheets-config', methods=['POST'])
def set_sheets_config():
    data = request.json
    if 'away_url' in data: sheets_config['away_url'] = data['away_url']
    if 'home_url' in data: sheets_config['home_url'] = data['home_url']
    return jsonify({'success': True})

@app.route('/api/import-from-sheets', methods=['POST'])
def import_from_sheets():
    """Fetch lineup from a published Google Sheets CSV URL."""
    import csv, io
    data = request.json
    team = data.get('team')
    url  = data.get('url', '') or sheets_config.get(team + '_url', '')

    if not url:
        return jsonify({'success': False, 'error': 'No URL provided'})

    try:
        resp = http_requests.get(url, timeout=10)
        resp.raise_for_status()
        reader = csv.reader(io.StringIO(resp.text))
        rows = list(reader)

        if not rows:
            return jsonify({'success': False, 'error': 'Empty sheet'})

        # Detect column layout from header row
        header = [h.strip().upper() for h in rows[0]]
        def col(names):
            """Return index of first matching column name, or None."""
            for name in names:
                for i, h in enumerate(header):
                    if name in h:
                        return i
            return None

        c_order    = col(['BATTING ORDER', 'ORDER'])
        c_pos      = col(['POSITION', 'POS'])
        c_name     = col(['PLAYER NAME', 'NAME'])
        c_number   = col(['PLAYER #', 'PLAYER#', 'NUMBER', '#'])
        c_avg      = col(['AVG'])
        c_hr       = col(['HR'])
        c_rbi      = col(['RBI'])
        c_ops      = col(['OPS'])
        c_obp      = col(['OBP'])
        # Season AB and H are always in columns N (13) and O (14)
        # Season 2B, 3B, BB are in columns P (15), Q (16), R (17)
        # Season HBP is in column S (18)
        c_season_ab  = 13
        c_season_h   = 14
        c_season_2b  = 15
        c_season_3b  = 16
        c_season_bb  = 17
        c_season_hbp = 18
        c_sb = col(['SB', 'STOLEN BASES', 'SB#'])
        if c_sb is None:
            c_sb = 19 if team == 'home' else 20  # T=19, U=20
        # GP: Home = column J (9), Away = column L (11)
        c_gp = 9 if team == 'home' else 11

        def safe(row, idx, default=''):
            try:
                return row[idx].strip() if idx is not None and idx < len(row) else default
            except:
                return default

        def safe_float(row, idx):
            try:
                v = safe(row, idx).strip()
                if not v: return ''
                return v[1:] if v.startswith('0.') else v
            except:
                return ''

        def safe_int(row, idx):
            try:
                v = safe(row, idx)
                return int(float(v)) if v else 0
            except:
                return 0

        # Read batter rows (rows where column 0 is a digit 1-9)
        batter_rows = [r for r in rows[1:] if r and safe(r, 0) and safe(r, 0).isdigit()][:9]

        for i, row in enumerate(batter_rows):
            existing = game_state[team]['lineup'][i] if i < len(game_state[team]['lineup']) else None
            game_state[team]['lineup'][i] = {
                'name':              safe(row, c_name),
                'number':            safe(row, c_number),
                'position':          safe(row, c_pos),
                'season_hr':         safe_int(row, c_hr),
                'season_avg':        safe_float(row, c_avg),
                'season_ops':        safe_float(row, c_ops),
                'season_rbi':        safe_int(row, c_rbi),
                'season_obp':        safe_float(row, c_obp),
                'season_ab':         safe_int(row, c_season_ab),
                'season_h':          safe_int(row, c_season_h),
                'season_2b':         safe_int(row, c_season_2b),
                'season_3b':         safe_int(row, c_season_3b),
                'season_bb':         safe_int(row, c_season_bb),
                'season_hbp':        safe_int(row, c_season_hbp),
                'season_gp':         safe_int(row, c_gp),
                'season_sb':         safe_int(row, c_sb),
                'at_bats':           existing['at_bats'] if existing else 0,
                'plate_appearances': existing.get('plate_appearances', 0) if existing else 0,
                'hits':              existing['hits'] if existing else 0,
                'rbi':               existing.get('rbi', 0) if existing else 0,
                'runs':              existing.get('runs', 0) if existing else 0,
                'sb':                existing.get('sb', 0) if existing else 0,
                'career_hr':         existing.get('career_hr', 0) if existing else 0,
                'career_rbi':        existing.get('career_rbi', 0) if existing else 0,
                'career_sb':         existing.get('career_sb', 0) if existing else 0,
                'career_h':          existing.get('career_h', 0) if existing else 0,
                'career_ab':         existing.get('career_ab', 0) if existing else 0,
                'career_runs':       existing.get('career_runs', 0) if existing else 0,
                'career_games':      existing.get('career_games', 0) if existing else 0,
                'career_loaded':     existing.get('career_loaded', False) if existing else False,
                'prev_team':         existing.get('prev_team', '') if existing else '',
                'game_stats':        existing['game_stats'] if existing else {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
                'at_bat_log':        existing.get('at_bat_log', []) if existing else []
            }

        # Preload career stats for all players in background
        def _preload(lineup_ref=game_state[team]['lineup']):
            import time; time.sleep(1)
            for player in lineup_ref:
                if player.get('name') and not player.get('career_loaded'):
                    career = fetch_career_stats(player['name'])
                    if career:
                        player.update(career)
                    player['career_loaded'] = True
            print(f'[Sheets] Career stats preloaded for {team} ({len(lineup_ref)} players)')
        threading.Thread(target=_preload, daemon=True).start()

        return jsonify({'success': True, 'imported': len(batter_rows)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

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
    game_state[data['team']]['lineup'][data['index']][data['field']] = data['value']
    return jsonify({'success': True})

@app.route('/api/import-lineup', methods=['POST'])
def import_lineup():
    """Import lineup from CSV data"""
    data = request.json
    team = data['team']
    lineup_data = data['lineup']

    for i in range(9):
        if i < len(lineup_data):
            existing = game_state[team]['lineup'][i] if i < len(game_state[team]['lineup']) else None
            game_state[team]['lineup'][i] = {
                'name':              lineup_data[i].get('name', ''),
                'number':            lineup_data[i].get('number', ''),
                'position':          lineup_data[i].get('position', ''),
                'season_hr':         int(lineup_data[i].get('season_hr', 0)),
                'season_sb':         0,
                'at_bats':           existing['at_bats'] if existing else 0,
                'plate_appearances': existing.get('plate_appearances', 0) if existing else 0,
                'hits':              existing['hits'] if existing else 0,
                'rbi':               existing.get('rbi', 0) if existing else 0,
                'runs':              existing.get('runs', 0) if existing else 0,
                'sb':                existing.get('sb', 0) if existing else 0,
                'career_hr':         existing.get('career_hr', 0) if existing else 0,
                'career_rbi':        existing.get('career_rbi', 0) if existing else 0,
                'career_sb':         existing.get('career_sb', 0) if existing else 0,
                'career_h':          existing.get('career_h', 0) if existing else 0,
                'career_ab':         existing.get('career_ab', 0) if existing else 0,
                'career_games':      existing.get('career_games', 0) if existing else 0,
                'career_loaded':     existing.get('career_loaded', False) if existing else False,
                'prev_team':         existing.get('prev_team', '') if existing else '',
                'game_stats':        existing['game_stats'] if existing else {'1B': 0, '2B': 0, '3B': 0, 'HR': 0, 'BB': 0, 'K': 0, 'GO': 0, 'FO': 0, 'GIDP': 0, 'HBP': 0, 'SAC': 0, 'FC': 0, 'ROE': 0, 'SB': 0},
                'at_bat_log':        existing.get('at_bat_log', []) if existing else []
            }

    # Preload career stats in background
    def _preload(lineup_ref=game_state[team]['lineup']):
        import time; time.sleep(1)
        for player in lineup_ref:
            if player.get('name') and not player.get('career_loaded'):
                career = fetch_career_stats(player['name'])
                if career:
                    player.update(career)
                player['career_loaded'] = True
    threading.Thread(target=_preload, daemon=True).start()

    return jsonify({'success': True})

@app.route('/api/update-pitcher', methods=['POST'])
def update_pitcher():
    data = request.json
    pitcher = game_state[data['team']]['pitchers'][data['index']]
    pitcher[data['field']] = data['value']
    # When a pitcher's name is set, preload their career stats in background
    if data['field'] == 'name' and data['value']:
        def _preload(p=pitcher, n=data['value']):
            career = fetch_pitcher_career_stats(n)
            if career:
                p.update(career)
            p['career_k_loaded'] = True
            # Also pull current-season stats (W, K, SV) so franchise records can
            # be checked against a live game pitcher, not just the warming-up card.
            season = fetch_pitcher_season_stats(n)
            if season:
                p['season_w']     = season.get('season_w', 0)
                p['season_k']     = season.get('season_k', 0)
                p['season_saves'] = season.get('season_saves', 0)
                check_pitcher_franchise_records(p)
        threading.Thread(target=_preload, daemon=True).start()
    return jsonify({'success': True})

@app.route('/api/add-pitcher', methods=['POST'])
def add_pitcher():
    data = request.json
    game_state[data['team']]['pitchers'].append(init_pitcher())
    return jsonify({'success': True})

@app.route('/api/substitute-batter', methods=['POST'])
def substitute_batter():
    data = request.json
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    team['current_batter_index'] = data['index']
    game_state['balls'] = 0
    game_state['strikes'] = 0
    return jsonify({'success': True})

@app.route('/api/substitute-pitcher', methods=['POST'])
def substitute_pitcher():
    data = request.json
    team = game_state['home'] if game_state['top_inning'] else game_state['away']
    team['current_pitcher_index'] = data['index']
    return jsonify({'success': True})

@app.route('/api/next-batter', methods=['POST'])
def api_next_batter():
    """Advance to next batter"""
    next_batter()
    return jsonify({'success': True})

@app.route('/api/change-inning', methods=['POST'])
def api_change_inning():
    """Change to next inning — skips bottom half if home team leads in 9th+."""
    away_runs = game_state['away']['score']['R']
    home_runs = game_state['home']['score']['R']

    # If we just finished the top of the 9th (or later) and home team leads,
    # skip the bottom half — game is over
    if game_state['top_inning'] and game_state['inning'] >= 9 and home_runs > away_runs:
        game_state['game_final'] = True
        # Still advance the away batter index and clear the field
        batting_team = game_state['away']
        if batting_team['lineup']:
            batting_team['current_batter_index'] = (batting_team['current_batter_index'] + 1) % 9
        game_state['outs'] = 0
        game_state['balls'] = 0
        game_state['strikes'] = 0
        game_state['bases'] = {'first': None, 'second': None, 'third': None}
        trigger_vmix_bases(game_state['bases'])
        threading.Thread(target=auto_save_final, daemon=True).start()
        print(f"[Game Final] Home leads after top of {game_state['inning']} — no bottom half needed")
        return jsonify({'success': True, 'game_final': True})

    change_inning()
    return jsonify({'success': True, 'game_final': game_state.get('game_final', False)})

def record_at_bat(stat, is_out=False, is_hit=False, auto_advance=True):
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']

    # The final pitch of every PA counts as a strike (except BB which is a ball).
    # BB is excluded here because add_ball() already incremented pitcher['balls']
    # for each ball including the 4th. All other results end on a strike pitch.
    if pitching_team['pitchers'] and stat != 'BB':
        current_pitcher = pitching_team['pitchers'][pitching_team['current_pitcher_index']]
        current_pitcher['strikes'] = current_pitcher.get('strikes', 0) + 1

    if team['lineup']:
        batter = team['lineup'][team['current_batter_index']]
        # Every result is a plate appearance
        batter['plate_appearances'] = batter.get('plate_appearances', 0) + 1
        # BB, HBP, SAC are not official at-bats
        if stat not in NON_AB_STATS:
            batter['at_bats'] += 1
        if is_hit:
            batter['hits'] += 1
            team['score']['H'] += 1
            check_milestones_for_player(batter, delta_h=1)
        batter['game_stats'][stat] = batter['game_stats'].get(stat, 0) + 1
        if 'at_bat_log' not in batter:
            batter['at_bat_log'] = []
        batter['at_bat_log'].append({
            'result': stat,
            'inning': game_state['inning'],
            'half': 'top' if game_state['top_inning'] else 'bottom',
            'is_hit': is_hit,
            'is_ab': stat not in NON_AB_STATS
        })
    
    if is_out:
        if game_state['outs'] < 3:
            game_state['outs'] = min(game_state['outs'] + 1, 3)
            # Record out for pitcher only if this out actually counted
            if pitching_team['pitchers']:
                pitching_team['pitchers'][pitching_team['current_pitcher_index']]['outs_recorded'] += 1

        if game_state['outs'] >= 3:
            if auto_advance:
                return 'inning_change'
        else:
            if auto_advance:
                return 'next_batter'
    return None

def get_batter_last_name():
    """Get the last name of the current batter."""
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    if team['lineup']:
        name = team['lineup'][team['current_batter_index']].get('name', '')
        if name:
            return name.strip().split()[-1]
    return 'Runner'

def credit_rbi(count):
    """Add RBIs to current batter (or last batter if count is 0-0)."""
    credit_rbi_smart(count)

def advance_bases(force):
    if force:
        team    = game_state['away'] if game_state['top_inning'] else game_state['home']
        pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
        batter_name = get_batter_last_name()
        current_batter = team['lineup'][team['current_batter_index']] if team['lineup'] else None
        rbis = 0
        scored_runner = None
        if game_state['bases']['first']:
            if game_state['bases']['second']:
                if game_state['bases']['third']:
                    scored_runner = game_state['bases']['third']
                    team['score']['R'] += 1
                    rbis += 1
                    credit_run_to_runner(team, game_state['bases']['third'])
                    if pitching_team['pitchers']:
                        pitching_team['pitchers'][pitching_team['current_pitcher_index']]['runs_allowed'] += 1
                game_state['bases']['third'] = game_state['bases']['second']
            game_state['bases']['second'] = game_state['bases']['first']
        game_state['bases']['first'] = batter_name
        if rbis > 0:
            credit_rbi_smart(rbis, batter=current_batter)
    game_state['balls'] = 0
    game_state['strikes'] = 0
    trigger_vmix_bases(game_state['bases'])

def credit_run_to_runner(team, runner_name):
    """Credit a run scored to the player with that last name."""
    if not runner_name:
        return
    for p in team['lineup']:
        last = p.get('name', '').strip().split()[-1] if p.get('name') else ''
        if last == runner_name:
            p['runs'] = p.get('runs', 0) + 1
            check_milestones_for_player(p, delta_r=1)
            return

def credit_rbi_smart(count=1, batter=None):
    """Credit RBI to explicit batter if given, else use last_hit_batter_idx when count is
    0-0 (a run scored after the at-bat ended), else credit the current batter."""
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    if not team['lineup']:
        return
    if batter is None:
        if game_state['balls'] == 0 and game_state['strikes'] == 0:
            # At-bat already ended — use stored hit batter index if available,
            # otherwise fall back to current - 1
            idx = game_state.get('last_hit_batter_idx')
            if idx is None:
                idx = (team['current_batter_index'] - 1) % 9
            batter = team['lineup'][idx]
        else:
            batter = team['lineup'][team['current_batter_index']]
    batter['rbi'] = batter.get('rbi', 0) + count

def advance_bases_hit(bases):
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    batter_name = get_batter_last_name()
    current_batter = team['lineup'][team['current_batter_index']] if team['lineup'] else None
    new_bases   = {'first': None, 'second': None, 'third': None}
    rbis = 0

    if bases == 1:
        if game_state['bases']['third']:
            rbis += 1
            credit_run_to_runner(team, game_state['bases']['third'])
        if game_state['bases']['second']:
            new_bases['third'] = game_state['bases']['second']
        if game_state['bases']['first']:
            new_bases['second'] = game_state['bases']['first']
        new_bases['first'] = batter_name
    elif bases == 2:
        if game_state['bases']['third']:
            rbis += 1
            credit_run_to_runner(team, game_state['bases']['third'])
        if game_state['bases']['second']:
            rbis += 1
            credit_run_to_runner(team, game_state['bases']['second'])
        if game_state['bases']['first']:
            new_bases['third'] = game_state['bases']['first']
        new_bases['second'] = batter_name
    elif bases == 3:
        for b in ['first', 'second', 'third']:
            if game_state['bases'][b]:
                rbis += 1
                credit_run_to_runner(team, game_state['bases'][b])
        new_bases['third'] = batter_name

    if rbis > 0:
        # Update scoreboard run total and pitcher runs allowed
        team['score']['R'] += rbis
        pitching_team = game_state['home'] if game_state['top_inning'] else game_state['away']
        if pitching_team['pitchers']:
            pitching_team['pitchers'][pitching_team['current_pitcher_index']]['runs_allowed'] += rbis
        credit_rbi_smart(rbis, batter=current_batter)
        if current_batter:
            check_milestones_for_player(current_batter, delta_rbi=rbis)

    game_state['bases'] = new_bases
    game_state['balls'] = 0
    game_state['strikes'] = 0
    trigger_vmix_bases(game_state['bases'])

def next_batter():
    team = game_state['away'] if game_state['top_inning'] else game_state['home']
    if team['lineup']:
        team['current_batter_index'] = (team['current_batter_index'] + 1) % 9
    game_state['balls'] = 0
    game_state['strikes'] = 0
    game_state['last_hit_batter_idx'] = None  # clear so next runner-scoring credits correctly

def auto_save_final():
    """Save the game to disk when it goes final."""
    try:
        game_id = game_state.get('game_id', 'final')
        filename = f"{GAMES_DIR}/FINAL_{game_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        save_data = {**game_state, 'saved_at': datetime.now().isoformat(), 'game_final': True}
        with open(filename, 'w') as f:
            json.dump(save_data, f, indent=2)
        print(f"[Game Final] Auto-saved to {filename}")
    except Exception as e:
        print(f"[Game Final] Auto-save failed: {e}")

def check_game_final():
    """Check if the game should be final after the bottom of the 9th (or extra innings).
    Returns True if the game is over."""
    inning = game_state['inning']
    away_runs = game_state['away']['score']['R']
    home_runs = game_state['home']['score']['R']

    # Must be at least the 9th inning
    if inning < 9:
        return False

    # After the bottom of an inning (home team just batted)
    # If home team leads or it was the bottom of the inning and home now leads
    if not game_state['top_inning']:
        # We just flipped to top — meaning the bottom just ended
        if home_runs != away_runs:
            return True

    # After the top of the 9th+ if away team is losing (home doesn't need to bat)
    # This is handled by the walk-off — if home leads after top, game ends
    if game_state['top_inning'] and inning >= 9 and home_runs > away_runs:
        return True

    return False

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

def change_inning():
    # Bank the runs from the half-inning that just ended, before anything flips
    _snapshot_inning_runs()

    # Before flipping sides, advance the batter for the team that just finished batting
    batting_team = game_state['away'] if game_state['top_inning'] else game_state['home']
    if batting_team['lineup']:
        batting_team['current_batter_index'] = (batting_team['current_batter_index'] + 1) % 9

    game_state['outs'] = 0
    game_state['balls'] = 0
    game_state['strikes'] = 0
    game_state['bases'] = {'first': None, 'second': None, 'third': None}
    trigger_vmix_bases(game_state['bases'])

    was_bottom = not game_state['top_inning']

    if game_state['top_inning']:
        game_state['top_inning'] = False
    else:
        game_state['top_inning'] = True
        game_state['inning'] += 1

    # Check if game is final after bottom of 9th+ with a winner
    inning_just_ended = game_state['inning'] - (0 if game_state['top_inning'] else 1)
    away_runs = game_state['away']['score']['R']
    home_runs = game_state['home']['score']['R']

    if was_bottom and inning_just_ended >= 9 and home_runs != away_runs:
        game_state['game_final'] = True
        threading.Thread(target=auto_save_final, daemon=True).start()
        print(f"[Game Final] {game_state['away']['name']} {away_runs} - {game_state['home']['name']} {home_runs}")


# ============================================================================
# CURRENT BATTER GRAPHIC
# One data source that follows whoever is up. The operator picks which numbers
# it shows and whether the graphic uses the full or the single-line layout.
# ============================================================================
STAT_PICKS = ['AVG', 'OBP', 'SLG', 'OPS', 'HR', 'RBI', 'H', '2B', '3B', 'R', 'SB', 'BB', 'AB', 'G']
STAT_SOURCES = ('season', 'last_season', 'career', 'today')
MAX_STAT_SLOTS = 6
NO_STAT = '-'

batter_graphic = {
    'source': 'season',
    'stats':  ['AVG', 'HR', 'RBI', 'OPS'],
    'layout': 'full',          # 'full' or 'single'
    **{k: v for k, v in (_cfg.get('batter_graphic') or {}).items() if k in ('source', 'stats', 'layout')},
}

_last_season_cache = {}        # season -> stats by lower-case name
_last_season_tried = {}        # season -> time of last attempt

def last_season_stats(name):
    """Last season's line for a player, or None.

    vMix polls the batter file several times a second, so this never waits on
    the network: the first call starts a background load.
    """
    season = LAST_SEASON
    if season not in _last_season_cache:
        if time.time() - _last_season_tried.get(season, 0) > 60:
            _last_season_tried[season] = time.time()
            def _load():
                loaded = _fetch_batting_season(season)
                if loaded:
                    _last_season_cache[season] = {plain(n): st for n, st in loaded[1].items()}
            threading.Thread(target=_load, daemon=True).start()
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
    saved = team_library.find(team['name'])
    shot = team_library.headshot(saved['id'], name) if saved else None
    api = _batting_cache_full.get(name.lower()) or {}

    fields = {
        'name': name, 'first_name': first, 'last_name': last, 'number': p.get('number', ''),
        'position': p.get('position', ''), 'batting_order': team['current_batter_index'] + 1,
        'team': team['name'], 'team_abbr': team['abbr'], 'side': side,
        'headshot': shot['path'] if shot else api.get('headshotUrl', ''),

        # Follows the operator's selection
        'layout': batter_graphic['layout'],
        'stat_source': source,
        'stat_title': batter_stat_title(p, source, picked),
    }
    # Always write every slot, so vMix clears the ones not in use
    for i in range(MAX_STAT_SLOTS):
        stat = stats[i] if i < len(stats) else None
        fields[f'stat{i+1}_label'] = stat or ''
        fields[f'stat{i+1}_value'] = picked[stat] if stat else ''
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
    return fields

def field_csv(fields):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(['Field', 'Value'])
    writer.writerows(fields.items())
    return Response(out.getvalue(), mimetype='text/csv')

@app.route('/api/currentbatter.<fmt>')
def current_batter_output(fmt):
    fields = current_batter_fields()
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return Response(make_xml('batter', fields), mimetype='application/xml')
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
    if not vmix_config['enabled'] or not REQUESTS_AVAILABLE:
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
    from flask import abort, send_from_directory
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

def hydrate_player(p):
    """Fill in season and career numbers for a player known only by name."""
    name = p.get('name')
    if not name:
        return
    if not p.get('season_ab'):
        st = fetch_batter_season_stats(name)
        if st:
            for key in ('season_hr', 'season_avg', 'season_ops', 'season_rbi', 'season_obp', 'season_ab',
                        'season_h', 'season_2b', 'season_3b', 'season_bb', 'season_hbp', 'season_gp', 'season_sb'):
                p[key] = st[key]
            p['season_r'] = st['season_runs']
    if not p.get('career_loaded'):
        p.update(fetch_career_stats(name) or {})
        p['career_loaded'] = _career_cache_loaded      # try again later if the sheet was down

def hydrate_pitcher(p):
    name = p.get('name')
    if not name or p.get('career_k_loaded'):
        return
    p.update(fetch_pitcher_career_stats(name) or {})
    p['career_k_loaded'] = _pitcher_cache_loaded
    st = fetch_pitcher_season_stats(name) or {}
    p.update({k: st[k] for k in ('season_w', 'season_k', 'season_saves') if k in st})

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
        set_lineup(side, entry.get('lineup', []))
        set_starting_pitcher(side, entry.get('pitcher') or {})
    setup['umpires'] = {s: str((data.get('umpires') or {}).get(s) or '').strip() for s in UMPIRE_SPOTS}
    crew = (data.get('broadcasters') or [])[:2] + [{}, {}]
    setup['broadcasters'] = [{'name': str(c.get('name') or '').strip(), 'role': str(c.get('role') or '').strip()}
                             for c in crew[:2]]
    setup['complete'] = True

    batters = [p for side in ('away', 'home') for p in game_state[side]['lineup']]
    pitchers = [p for side in ('away', 'home') for p in game_state[side]['pitchers']]
    def _hydrate():
        for p in batters:  hydrate_player(p)
        for p in pitchers: hydrate_pitcher(p)
        last_season_stats('')      # start loading last season before it is needed
    threading.Thread(target=_hydrate, daemon=True).start()
    return jsonify({'success': True})

def _team_roster(team_name):
    """Everyone the CBL lists for a team this season: {name: position}."""
    if not _batting_season_loaded:
        _load_batting_season_stats()
    if not _pitching_season_cache_loaded:
        _load_pitching_season_stats()
    roster = {e['fullName']: 'P' for e in _pitching_rosters.get(_resolve_team_id(team_name), [])}
    roster.update({e['fullName']: e.get('position', '')
                   for e in _batting_rosters.get(_resolve_team_id_batting(team_name), [])})
    return roster

_jersey_cache = {}      # (team, season) -> (time, {name: number})

@app.route('/api/roster')
def team_roster():
    """Names and numbers to suggest while typing a lineup."""
    team_name = request.args.get('team', '').strip()
    if not team_name:
        return jsonify({'success': True, 'players': []})
    roster = _team_roster(team_name)
    saved_at, numbers = _jersey_cache.get((team_name, SUPABASE_SEASON), (0, {}))
    if time.time() - saved_at > 600:
        try:
            numbers = cbl_feed.jersey_numbers(team_name, SUPABASE_SEASON)
            _jersey_cache[(team_name, SUPABASE_SEASON)] = (time.time(), numbers)
        except cbl_feed.FeedError as e:
            print(f'[Roster] {e}')         # names still work without numbers
    return jsonify({'success': True, 'players': [
        {'name': n, 'number': numbers.get(n, ''), 'position': roster.get(n, '')}
        for n in sorted(set(roster) | set(numbers))]})

def _game_started():
    return (game_state['inning'] > 1 or not game_state['top_inning']
            or any(game_state[k] for k in ('balls', 'strikes', 'outs'))
            or any(p.get('plate_appearances') or p.get('at_bats')
                   for side in ('away', 'home') for p in game_state[side]['lineup'])
            or any(p.get('pitch_count') for side in ('away', 'home') for p in game_state[side]['pitchers']))

def _current_lineup(side):
    lineup = [{k: str(p.get(k) or '') for k in ('name', 'number', 'position')} for p in game_state[side]['lineup'][:9]]
    return lineup + [{'name': '', 'number': '', 'position': ''} for _ in range(9 - len(lineup))]

@app.before_request
def remember_starters():
    """Keep the starting nine from the first pitch on, before any change can replace one.
    Until then the lineup can still be edited, so nothing is kept."""
    if request.method == 'POST':
        if not _game_started():
            setup_state().pop('starters', None)
        elif not setup_state().get('starters'):
            setup_state()['starters'] = {side: _current_lineup(side) for side in ('away', 'home')}

def starting_lineup(side):
    now = _current_lineup(side)
    starters = (setup_state().get('starters') or {}).get(side) if _game_started() else None
    if not starters:
        return now
    # A corrected jersey number still comes through while that starter is in the game
    return [{**s, 'number': n['number']} if n['name'] == s['name'] else s for s, n in zip(starters, now)]

@app.route('/api/startinglineups.xml')
def starting_lineups_xml():
    """Both starting lineups: page 1 is the home team, page 2 the away team. Always
    nine rows of three columns. ?page=1 or ?page=2 returns just that page."""
    page = request.args.get('page', '')
    if page not in ('', '1', '2'):
        return Response('page must be 1 (home) or 2 (away)', status=400, mimetype='text/plain')
    root = ET.Element('lineups')
    for number, side in (('1', 'home'), ('2', 'away')):
        if page and page != number:
            continue
        parent = root if page else ET.SubElement(root, 'page', number=number, side=side,
                                                 team=game_state[side]['name'])
        for p in starting_lineup(side):
            row = ET.SubElement(parent, 'player')
            for column in ('name', 'number', 'position'):
                ET.SubElement(row, f'player_{column}').text = p[column]
    ET.indent(root)
    return Response(ET.tostring(root, encoding='utf-8', xml_declaration=True, short_empty_elements=False),
                    mimetype='application/xml')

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
    if fmt == 'json': return jsonify(fields)
    if fmt == 'csv':  return field_csv(fields)
    if fmt == 'xml':  return Response(make_xml('gameinfo', fields), mimetype='application/xml')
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
        except cbl_feed.FeedError as e:
            live_status['error'] = str(e)
        except Exception as e:
            print(f'[Live] {type(e).__name__}: {e}')
            live_status['error'] = 'The CBL box score could not be read'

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
    global _live_thread, _live_seen
    data = request.json or {}
    if not data.get('game_id'):
        return jsonify({'success': False, 'error': 'Choose a game'}), 400
    _live_seen = None
    live_status.update(enabled=True, game_id=str(data['game_id']), label=str(data.get('label') or ''),
                       last_ok=0, error='', first_sync=True, unmatched=[], kept=[])
    if _live_thread is None:
        _live_thread = threading.Thread(target=_live_loop, daemon=True)
        _live_thread.start()
    _live_wake.set()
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
        print("VMix JSON Endpoints:")
        print("  Scoreboard:   http://[YOUR_PC_IP]:5000/api/scoreboard.json")
        print("  Current Batter: http://[YOUR_PC_IP]:5000/api/currentbatter.xml  (or .csv / .json)")
        print("  Game Info:      http://[YOUR_PC_IP]:5000/api/gameinfo.xml  (or .csv / .json)")
        print("=" * 50)
        # debug stays off: its auto-restart would wipe a game in progress, and its
        # error console would let anyone on the network run code on this PC
        follow_league_season()
        app.run(host='0.0.0.0', port=5000, threaded=True)
    except Exception as e:
        print("\n" + "=" * 50)
        print("ERROR - Could not start server:")
        print(str(e))
        print("=" * 50)
        input("\nPress Enter to close...")
    except SystemExit:
        input("\nPress Enter to close...")