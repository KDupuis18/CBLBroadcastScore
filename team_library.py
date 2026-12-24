"""Saved teams and their uploaded assets (logos, backgrounds, headshots, video).

Everything lives in one folder so it can be copied between broadcast PCs:

    team_library/teams.json
    team_library/<team id>/<asset file>
"""
import json
import os
import re
import shutil
import threading
import uuid

ASSET_KINDS = ('logo', 'logo_alt', 'wordmark', 'background', 'headshot', 'video', 'other')
# No SVG/HTML: these files are served from the scoreboard's own address.
ALLOWED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.mp4', '.mov', '.webm'}
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.webm'}
_ID_RE = re.compile(r'^[a-z0-9-]{1,60}$')
_HEX_RE = re.compile(r'^#[0-9a-fA-F]{6}$')


def slugify(name):
    return re.sub(r'[^a-z0-9]+', '-', (name or '').lower()).strip('-')[:60]


def name_key(name):
    return ''.join(ch for ch in (name or '').lower() if ch.isalnum())


class TeamLibrary:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.index_path = os.path.join(self.root, 'teams.json')
        self._lock = threading.RLock()
        self._teams = self._read()

    def _read(self):
        try:
            with open(self.index_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except FileNotFoundError:
            return {}
        except ValueError:
            # Keep the unreadable file rather than overwriting it on next save
            backup = self.index_path + '.unreadable'
            shutil.copyfile(self.index_path, backup)
            print(f'[Teams] teams.json could not be read; copied to {backup}')
            return {}

    def _write(self):
        os.makedirs(self.root, exist_ok=True)
        tmp = self.index_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self._teams, f, indent=2)
        os.replace(tmp, self.index_path)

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
                    return self._public(t)
        return None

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
    def add_asset(self, team_id, upload, kind, label=''):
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
            folder = os.path.join(self.root, team_id)
            os.makedirs(folder, exist_ok=True)
            asset_id = uuid.uuid4().hex[:10]
            filename = f'{kind}-{asset_id}{ext}'
            upload.save(os.path.join(folder, filename))
            asset = {'id': asset_id, 'kind': kind, 'file': filename,
                     'label': (label or '').strip()
                              or os.path.splitext(os.path.basename(upload.filename))[0]}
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
        for a in (team or {}).get('assets', []):
            if a['kind'] == 'headshot' and name_key(a['label']) == key:
                return a
        return None

    def _public_asset(self, team_id, asset):
        return {**asset,
                'url': f"/team-files/{team_id}/{asset['file']}",
                'path': os.path.join(self.root, team_id, asset['file'])}

    def _public(self, team):
        return {**team, 'saved': True,
                'assets': [self._public_asset(team['id'], a) for a in team['assets']]}


def first_asset(team, kind):
    return next((a for a in (team or {}).get('assets', []) if a['kind'] == kind), None)
