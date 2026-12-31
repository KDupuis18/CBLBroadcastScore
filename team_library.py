"""Saved teams and their uploaded assets (logos, backgrounds, headshots, video).

Everything lives in one folder so it can be copied between broadcast PCs:

    team_library/teams.json
    team_library/<team id>/<asset file>

Special jerseys that come with the scoreboard are in jerseys/, in the same shape. They are offered beside the uploaded
ones and never copied into the library, so an update can improve them.
"""
import functools
import json
import os
import re
import shutil
import threading
import uuid

import disk

ASSET_KINDS = ('logo', 'logo_alt', 'wordmark', 'background', 'headshot', 'action', 'video', 'other')
# No SVG/HTML: these files are served from the scoreboard's own address.
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.mp4', '.mov', '.webm'}
JERSEYS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'jerseys')
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm'}
_ID_RE = re.compile(r'^[a-z0-9-]{1,60}$')
_HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


def slugify(name):
    return re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')[:60]


def name_key(name):
    return ''.join(ch for ch in (name or '').lower() if ch.isalnum())


@functools.lru_cache(maxsize=1)
def _supplied():
    try:
        with open(os.path.join(JERSEYS, 'jerseys.json'), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        print(f'[Teams] The special jerseys could not be read: {e}')
        return {}


def supplied_looks(name):
    """(jerseys, their files) that come with the scoreboard for this team. A logo's `faded` is what goes faintly
    behind the words on a graphic in its place."""
    looks, assets, key = [], [], name_key(name)
    # "Barnstormers" on its own is enough
    for x in next((v for k, v in _supplied().items() if len(key) > 5 and k.endswith(key)), []):
        looks.append({**{k: x[k] for k in ('id', 'name', 'primary', 'secondary')}, 'supplied': True})
        assets += [{'id': f"{x['id']}-{kind}", 'kind': kind, 'file': file, 'label': x['name'], 'look': x['id'], 'supplied': True,
                    'faded': f"/jerseys/{x['files'][x['faded']]}" if kind == 'logo' and x.get('faded') else '',
                    'behind_score': f"/jerseys/{x['behind_score']}" if kind == 'logo' and x.get('behind_score') else '', 'url': f'/jerseys/{file}', 'path': os.path.join(JERSEYS, file)} for kind, file in x['files'].items()]
    return looks, assets


class TeamLibrary:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.index_path = os.path.join(self.root, 'teams.json')
        self._lock = threading.RLock()
        self._teams = self._read()
        self._worn = {}             # name key -> jersey id, for a team that isn't saved here

    def _read(self):
        saved, teams = disk.read(self.index_path) or {}, {}
        for team_id, t in saved.items():
            try:
                teams[team_id] = {**t, 'id': team_id, 'name': str(t['name']), 'abbr': str(t.get('abbr') or t['name'][:3].upper()),
                                  'primary': t.get('primary') or '#d1a940', 'secondary': t.get('secondary') or '#15181d',
                                  'assets': [{**a, 'id': a['id'], 'kind': a['kind'], 'file': os.path.basename(a['file']), 'label': str(a.get('label') or '')} for a in t.get('assets') or []],
                                  'looks': [{**x, 'id': x['id'], 'name': str(x['name']), 'primary': x['primary'], 'secondary': x['secondary']} for x in t.get('looks') or []]}
            except (AttributeError, KeyError, TypeError):
                disk.put_aside(self.index_path)
        return teams

    def _write(self):
        os.makedirs(self.root, exist_ok=True)
        disk.write(self.index_path, self._teams, indent=2)

    # ── Teams ────────────────────────────────────────────────────────────
    def list(self):
        with self._lock:
            teams = [self._public(t) for t in self._teams.values()]
        return sorted(teams, key=lambda t: t['name'].lower())

    def get(self, team_id):
        with self._lock:
            t = self._teams.get(team_id)
            return self._public(t) if t else None

    def find(self, name):
        key = name_key(name)
        if not key:
            return None
        with self._lock:
            for t in self._teams.values():
                if name_key(t['name']) == key:
                    return self._dressed(self._public(t))
        look = self._worn.get(key)
        looks, assets = supplied_looks(name) if look else ([], [])
        worn = next((x for x in looks if x['id'] == look), None)
        return self._dressed({'id': '', 'name': name, 'primary': worn['primary'], 'secondary': worn['secondary'], 'saved': False,
                              'looks': looks, 'wearing': look, 'assets': assets}) if worn else None

    def wearing(self, name):
        """The jersey a team that isn't saved here has on, or ''."""
        return self._worn.get(name_key(name), '')

    @staticmethod
    def _dressed(team):
        """The team as it looks today. A special jersey's colours and files come first, and the regular ones fill in."""
        look = next((x for x in team['looks'] if x['id'] == team['wearing']), None)
        regular = [a for a in team['assets'] if not a.get('look')]
        if not look:
            return {**team, 'assets': regular}
        own = [a for a in team['assets'] if a.get('look') == look['id']]
        if first_asset({'assets': own}, 'logo'):            # the regular alternate logo would clash with a special one
            regular = [a for a in regular if a['kind'] != 'logo_alt']
        return {**team, 'primary': look['primary'], 'secondary': look['secondary'], 'assets': own + regular}

    # ── Special jerseys ──────────────────────────────────────────────────
    def save_look(self, team_id, data):
        name = ' '.join(str(data.get('name') or '').split())[:40]
        if not name:
            raise ValueError('Give the jersey a name, such as Canada Day')
        for field in ('primary', 'secondary'):
            if not _HEX_RE.match(str(data.get(field) or '')):
                raise ValueError(f'{field} must be a colour like #1a2b3c')
        with self._lock:
            team = self._teams.get(team_id)
            if not team:
                raise ValueError('Save the team first')
            looks = team.setdefault('looks', [])
            if any(x['name'].lower() == name.lower() and x['id'] != data.get('id') for x in looks):
                raise ValueError(f'There is already a jersey called {name}')
            look = next((x for x in looks if x['id'] == data.get('id')), None)
            if not look:
                look = {'id': uuid.uuid4().hex[:8]}
                looks.append(look)
            look.update(name=name, primary=data['primary'], secondary=data['secondary'])
            self._write()
            return dict(look)

    def delete_look(self, team_id, look_id):
        with self._lock:
            team = self._teams.get(team_id) or {}
            look = next((x for x in team.get('looks', []) if x['id'] == look_id), None)
            if not look:
                return False
            for asset in [a for a in team['assets'] if a.get('look') == look_id]:
                self.delete_asset(team_id, asset['id'])
            team['looks'].remove(look)
            if team.get('wearing') == look_id:
                team['wearing'] = ''
            self._write()
            return True

    def dress(self, looks):
        """{team name: jersey id} for today's game. Every other team goes back to its regular look."""
        chosen = {name_key(name): look for name, look in looks.items() if look}
        with self._lock:
            self._worn = chosen
            before = [t.get('wearing') or '' for t in self._teams.values()]
            for t in self._teams.values():
                look = chosen.get(name_key(t['name']))
                t['wearing'] = look if any(x['id'] == look for x in self._public(t)['looks']) else ''
            if before != [t['wearing'] for t in self._teams.values()]:
                self._write()

    def save(self, data):
        """Create or update a team. Raises ValueError on bad input."""
        name = (data.get('name') or '').strip()
        if not name:
            raise ValueError('Team name is required')
        for field in ('primary', 'secondary'):
            if data.get(field) and not _HEX_RE.match(data[field]):
                raise ValueError(f'{field} must be a colour like #1a2b3c')
        with self._lock:
            team_id = data.get('id') or slugify(name)
            if not _ID_RE.match(team_id or ''):
                raise ValueError('Team name needs at least one letter or number')
            clash = self.find(name)
            if clash and clash['id'] != team_id:
                raise ValueError(f'{name} is already saved')
            team = self._teams.setdefault(team_id, {'id': team_id, 'assets': []})
            team['name'] = name
            team['abbr'] = (data.get('abbr') or team.get('abbr') or name[:3]).strip().upper()[:4]
            team['primary'] = data.get('primary') or team.get('primary') or '#d1a940'
            team['secondary'] = data.get('secondary') or team.get('secondary') or '#15181d'
            self._write()
            return self._public(team)

    def delete(self, team_id):
        with self._lock:
            if team_id not in self._teams:
                return False
            del self._teams[team_id]
            self._write()
            shutil.rmtree(os.path.join(self.root, team_id), ignore_errors=True)
            return True

    # ── Assets ───────────────────────────────────────────────────────────
    def add_asset(self, team_id, upload, kind, label='', look=''):
        """Store an uploaded file. `upload` needs .filename and .save(path)."""
        ext = os.path.splitext(upload.filename or '')[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError('Use PNG, JPG, WEBP, GIF, MP4, MOV or WEBM files')
        if kind not in ASSET_KINDS:
            raise ValueError('Unknown asset type')
        if (kind == 'video') != (ext in VIDEO_EXTENSIONS) and kind != 'other':
            raise ValueError('That file type does not match the asset type')
        with self._lock:
            team = self._teams.get(team_id)
            if not team:
                raise ValueError('Save the team first')
            if look and not any(x['id'] == look for x in team.get('looks', [])):
                raise ValueError('That jersey was deleted')
            folder = os.path.join(self.root, team_id)
            os.makedirs(folder, exist_ok=True)
            asset_id = uuid.uuid4().hex[:10]
            filename = f'{kind}-{asset_id}{ext}'
            upload.save(os.path.join(folder, filename))
            asset = {'id': asset_id, 'kind': kind, 'file': filename,
                     'label': (label or '').strip()
                              or os.path.splitext(os.path.basename(upload.filename))[0]}
            if look:
                asset['look'] = look
            # Newest first, so the latest logo is the one used on air
            team['assets'].insert(0, asset)
            self._write()
            return self._public_asset(team_id, asset)

    def delete_asset(self, team_id, asset_id):
        with self._lock:
            team = self._teams.get(team_id)
            asset = next((a for a in (team or {}).get('assets', []) if a['id'] == asset_id), None)
            if not asset:
                return False
            team['assets'].remove(asset)
            self._write()
            try:
                os.remove(os.path.join(self.root, team_id, asset['file']))
            except OSError:
                pass
            return True

    def headshot(self, team_id, player_name):
        """The headshot whose label is this player's name, if one was uploaded."""
        key = name_key(player_name)
        team = self.get(team_id) if key else None
        team = self._dressed(team) if team else None
        for a in (team or {}).get('assets', []):
            if a['kind'] == 'headshot' and name_key(a['label']) == key:
                return a
        return None

    def action_photos(self, team_id, player_name):
        """The action photos whose label is this player's name, newest first."""
        key = name_key(player_name)
        team = self.get(team_id) if key else None
        team = self._dressed(team) if team else None
        return [a for a in (team or {}).get('assets', []) if a['kind'] == 'action' and name_key(a['label']) == key]

    def _public_asset(self, team_id, asset):
        return {**asset,
                'url': f"/team-files/{team_id}/{asset['file']}",
                'path': os.path.join(self.root, team_id, asset['file'])}

    def _public(self, team):
        mine, (looks, files) = team.get('looks', []), supplied_looks(team['name'])
        named = {x['name'].lower() for x in mine}           # one of their own by the same name is used instead
        looks = [x for x in looks if x['name'].lower() not in named]
        return {**team, 'saved': True, 'looks': [dict(x) for x in mine] + looks, 'wearing': team.get('wearing') or '',
                'assets': [self._public_asset(team['id'], a) for a in team['assets']] + [a for a in files if any(a['look'] == x['id'] for x in looks)]}


def first_asset(team, kind):
    return next((a for a in (team or {}).get('assets', []) if a['kind'] == kind), None)
