"""Sponsor slots, each with a logo saved on this PC. The inning slot has a logo for every inning.

    sponsors/sponsors.json
    sponsors/<slot>-<id>.png
"""
import io
import os
import shutil
import threading
import uuid

import disk
from team_library import slugify

FIRST_SLOTS = ('Player lower third', 'Commentary')
INNING_ID, FOUL_ID, DEFENSE_ID = 'inning', 'foul-balls', 'defensive-alignment'
GIVEN = (('pre-show', 'Pre-show', 'pre_show_given'), (FOUL_ID, 'Foul balls', 'fouls_given'), (DEFENSE_ID, 'Defensive alignment', 'defense_given'))
# Sponsors the whole league has, so every team starts with their logo in the slot
LEAGUE = {DEFENSE_ID: os.path.join(os.path.dirname(os.path.abspath(__file__)), 'league_sponsors', 'rawlings.png')}
INNINGS = tuple(str(i) for i in range(1, 10)) + ('extra',)       # extra covers the 10th on
PNG, JPG = b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff'


class Sponsors:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.index_path = os.path.join(self.root, 'sponsors.json')
        self._lock = threading.RLock()
        saved = disk.read(self.index_path, list)
        if saved is None:
            saved = [{'id': slugify(n), 'name': n} for n in FIRST_SLOTS]
        self._slots = []
        for s in saved:
            try:
                self._slots.append(self._read_slot(s))
            except (KeyError, TypeError, AttributeError):
                disk.put_aside(self.index_path)
        if not any(s['id'] == INNING_ID for s in self._slots):
            self._slots.append({'id': INNING_ID, 'name': 'Inning sponsor', 'file': '', 'innings': {}})
        # Added once, at the end so the rows vMix reads don't move. Deleting it is for good
        inning = self._find(INNING_ID)
        for slot, name, given in GIVEN:
            if not inning.get(given) and not any(s['id'] == slot for s in self._slots):
                self._slots.append({'id': slot, 'name': name, 'file': self._league_logo(slot)})
            inning[given] = True

    def _league_logo(self, slot):
        """A copy of the league sponsor's logo, so it can be changed or removed like any other."""
        if slot not in LEAGUE:
            return ''
        name = f'{slot}-{os.path.basename(LEAGUE[slot])}'
        try:
            os.makedirs(self.root, exist_ok=True)
            if not os.path.isfile(self._path(name)):
                shutil.copyfile(LEAGUE[slot], self._path(name))
        except OSError:
            return ''
        return name

    @staticmethod
    def _read_slot(s):
        slot = {'id': str(s['id']), 'name': str(s['name']), 'file': os.path.basename(s.get('file') or '')}
        if slot['id'] == INNING_ID:
            slot['innings'] = {k: os.path.basename(v) for k, v in (s.get('innings') or {}).items() if k in INNINGS and v}
            slot.update({given: bool(s.get(given)) for _, _, given in GIVEN})
        return slot

    def _path(self, name):
        return os.path.join(self.root, name) if name else ''

    def _write(self):
        os.makedirs(self.root, exist_ok=True)
        disk.write(self.index_path, self._slots, indent=1)

    def _find(self, slot_id):
        slot = next((s for s in self._slots if s['id'] == slot_id), None)
        if not slot:
            raise ValueError('That sponsor slot was removed')
        return slot

    def _drop_file(self, name):
        try:
            if name:
                os.remove(os.path.join(self.root, name))
        except OSError:
            pass                    # vMix may still have it open

    def all(self, inning=1):
        """Slots in the order they were added, which is the row order in vMix. The inning
        slot's logo is the one for the inning given."""
        now = str(inning) if str(inning) in INNINGS else 'extra'
        with self._lock:
            out = []
            for s in self._slots:
                slot = {'id': s['id'], 'name': s['name'], 'logo': self._path(s['file'])}
                if s['id'] == INNING_ID:
                    slot['innings'] = {k: self._path(s['innings'].get(k)) for k in INNINGS}
                    slot['logo'] = slot['innings'][now]
                out.append(slot)
            return out

    def save(self, name, slot_id=''):
        """Add a slot at the end, or rename one."""
        name = ' '.join(str(name or '').split())[:60]
        if not name:
            raise ValueError('Give the slot a name')
        with self._lock:
            if any(s['name'].lower() == name.lower() and s['id'] != slot_id for s in self._slots):
                raise ValueError(f'There is already a slot called {name}')
            if slot_id:
                self._find(slot_id)['name'] = name
            else:
                self._slots.append({'id': uuid.uuid4().hex[:8], 'name': name, 'file': ''})
            self._write()

    @staticmethod
    def _place(slot, inning):
        """(dict, key) holding the file name: the slot itself, or one of its innings."""
        if slot['id'] != INNING_ID:
            return slot, 'file'
        if inning not in INNINGS:
            raise ValueError('Choose an inning')
        return slot['innings'], inning

    def set_logo(self, slot_id, data, inning=''):
        """Save a logo. The file gets a new name each time so vMix loads the new picture.
        Returns a warning for the operator, or ''."""
        data, warning = self.picture(data)
        with self._lock:
            slot = self._find(slot_id)
            place, key = self._place(slot, inning)
            old = place.get(key)
            label = slugify(slot['name']) or 'sponsor'
            if key != 'file':
                label += f'-{key}'
            name = f"{label}-{uuid.uuid4().hex[:8]}{'.png' if data.startswith(PNG) else '.jpg'}"
            os.makedirs(self.root, exist_ok=True)
            with open(os.path.join(self.root, name), 'wb') as f:
                f.write(data)
            place[key] = name
            self._write()
            self._drop_file(old)
        return warning

    @classmethod
    def picture(cls, data):
        """(an uploaded logo ready to use, a warning for the operator or '')"""
        return cls._check(data if data.startswith((PNG, JPG)) else cls._to_png(data))

    @staticmethod
    def _to_png(data):
        """vMix is happiest with PNG, so WEBP and GIF are changed to it."""
        try:
            from PIL import Image
            out = io.BytesIO()
            Image.open(io.BytesIO(data)).convert('RGBA').save(out, 'PNG')
            return out.getvalue()
        except Exception:
            raise ValueError('That file is not a picture the scoreboard can use. Use PNG or JPG.')

    @staticmethod
    def _check(data):
        """Cut off a see-through border, which would make the logo look tiny, and spot small pictures."""
        try:
            from PIL import Image
            image = Image.open(io.BytesIO(data))
            if data.startswith(PNG):
                picture = image.convert('RGBA')
                box = picture.getchannel('A').point(lambda a: 255 if a > 8 else 0).getbbox()
                if box and box != (0, 0, *picture.size):
                    image, out = picture.crop(box), io.BytesIO()
                    image.save(out, 'PNG')
                    data = out.getvalue()
        except ImportError:
            return data, ''
        except Exception:
            raise ValueError('That picture is damaged or too big. Try saving it again as a PNG.')
        wide, high = image.size
        return data, f'This logo is only {wide} x {high} pixels, so it may look blurry. Ask for one about 800 wide.' \
            if wide < 400 and high < 150 else ''

    def clear_logo(self, slot_id, inning=''):
        with self._lock:
            place, key = self._place(self._find(slot_id), inning)
            old, place[key] = place.get(key), ''
            self._write()
            self._drop_file(old)

    def delete(self, slot_id):
        with self._lock:
            slot = self._find(slot_id)
            if slot_id == INNING_ID:
                raise ValueError('The inning slot stays. Remove its logos instead.')
            self._slots.remove(slot)
            self._write()
            self._drop_file(slot['file'])
