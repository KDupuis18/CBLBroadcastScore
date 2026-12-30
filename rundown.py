"""The running order for a show: sections, and the graphics lined up in each.

An item follows its preset until it is changed here. From then on it has its own copy, so a
change for tonight never touches the preset.
"""
import copy
import threading
import uuid

import disk
from graphics import DESIGNS, READY_MADE, clean

# The usual sections to begin with, which are also what a new rundown starts with. All of it can be changed or deleted
START = (('Pre-show', ('starting-soon', 'show-open', 'matchup', 'series', 'schedule', 'weather', 'pitchers', 'lineup-away', 'lineup-home', 'umpires', 'crew', 'anthem')),
         ('Post-show', ('game-summary', 'scoring-summary', 'player-of-the-game', 'leaders-hr', 'leaders-avg', 'schedule', 'event', 'sign-off')))


def _new_id():
    return uuid.uuid4().hex[:8]


def _text(value, limit=40):
    return ' '.join(str(value or '').split())[:limit]


class Rundown:
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self.taken = set()          # shown since the rundown was started over; not kept through a restart
        design = {p['id']: p['slab'].get('design', 'slab') for p in READY_MADE}
        start = lambda: [{'id': _new_id(), 'name': name, 'items': [self._item(p, design[p]) for p in presets]} for name, presets in START]
        self._data = {'cue': '', 'advance': False, 'sections': start(), 'usual': start()}
        self._read()

    @staticmethod
    def _item(preset='', design='', slab=None, name='', item_id=''):
        return {'id': item_id or _new_id(), 'preset': preset, 'design': design, 'slab': slab, 'name': _text(name)}

    def _sections(self, saved):
        """The sections in a saved file, without anything damaged. None if it isn't a list of them at all."""
        if not isinstance(saved, list):
            return None
        sections = []
        for s in saved:
            try:
                items = []
                for i in s['items']:
                    if i['design'] in DESIGNS:
                        items.append(self._item(str(i['preset']), i['design'], clean(i['slab']) if i.get('slab') else None, i.get('name'), str(i['id'])))
                sections.append({'id': str(s['id']), 'name': _text(s['name']), 'items': items})
            except (AttributeError, KeyError, TypeError, ValueError):
                disk.put_aside(self.path)
        return sections

    def _read(self):
        saved = disk.read(self.path)
        if saved is None:
            return
        sections, usual = self._sections(saved.get('sections')), self._sections(saved.get('usual'))
        if sections is None:
            disk.put_aside(self.path)
        self._data = {'cue': str(saved.get('cue') or ''), 'advance': saved.get('advance') is True, 'sections': self._data['sections'] if sections is None else sections,
                      'usual': self._data['usual'] if usual is None else usual}

    def _write(self):
        disk.save(self.path, self._data, indent=1)

    def _items(self):
        return [i for s in self._data['sections'] for i in s['items']]

    def _section(self, section_id):
        found = next((s for s in self._data['sections'] if s['id'] == section_id), None)
        if not found:
            raise ValueError('That section was deleted')
        return found

    def _find(self, item_id):
        for s in self._data['sections']:
            for n, i in enumerate(s['items']):
                if i['id'] == item_id:
                    return s, n, i
        raise ValueError('That item is no longer in the rundown')

    def all(self):
        with self._lock:
            return {**copy.deepcopy(self._data), 'cue': self.cue()}

    def cue(self):
        """The item Take will show: the first one until another is picked."""
        with self._lock:
            ids = [i['id'] for i in self._items()]
            return self._data['cue'] if self._data['cue'] in ids else ids[0] if ids else ''

    def get(self, item_id):
        with self._lock:
            return copy.deepcopy(self._find(item_id)[2])

    def set_cue(self, item_id):
        with self._lock:
            self._data['cue'] = self._find(item_id)[2]['id']
            self._write()

    def step(self, by):
        """Move to the next or last item. False at either end, where it stays put."""
        with self._lock:
            ids = [i['id'] for i in self._items()]
            if not ids:
                raise ValueError('The rundown is empty')
            at = ids.index(self.cue()) + by
            if not 0 <= at < len(ids):
                return False
            self._data['cue'] = ids[at]
            self._write()
            return True

    def took(self, item_id):
        with self._lock:
            self.taken.add(item_id)
            if self._data['advance'] and self.cue() == item_id:
                self.step(1)

    def advance(self, on):
        with self._lock:
            self._data['advance'] = bool(on)
            self._write()

    def restart(self):
        """Back to the top, with nothing marked as done."""
        with self._lock:
            self.taken.clear()
            self._data['cue'] = ''
            self._write()

    def add(self, preset='', design='', after='', section=''):
        """After an item, or at the end of a section."""
        if design not in DESIGNS:
            raise ValueError('Choose a graphic')
        with self._lock:
            if after:
                home, n, _ = self._find(after)
            else:
                home = self._section(section) if section else self._data['sections'][-1] if self._data['sections'] else self.add_section('Pre-show')
                n = len(home['items']) - 1
            slab = None
            if not preset:
                try:
                    slab = clean({'design': design})
                except ValueError:
                    pass            # it needs a player first, so it waits to be filled in
            item = self._item(preset, design, slab)
            home['items'].insert(n + 1, item)
            self._write()
            return item['id']

    def copy(self, item_id):
        with self._lock:
            home, n, item = self._find(item_id)
            again = {**copy.deepcopy(item), 'id': _new_id()}
            home['items'].insert(n + 1, again)
            self._write()
            return again['id']

    def remove(self, item_id):
        with self._lock:
            home, n, item = self._find(item_id)
            if self.cue() == item_id:           # what follows it is up next
                ids = [i['id'] for i in self._items()]
                at = ids.index(item_id)
                self._data['cue'] = (ids[at + 1:] or ids[:at][-1:] or [''])[0]
            del home['items'][n]
            self._write()

    def move(self, item_id, section, before=''):
        """Into a section, ahead of another item or at the end."""
        with self._lock:
            home, n, item = self._find(item_id)
            to = self._section(section)
            if before == item_id:
                return
            cue = self.cue()
            del home['items'][n]
            at = next((k for k, i in enumerate(to['items']) if i['id'] == before), len(to['items']))
            to['items'].insert(at, item)
            self._data['cue'] = cue
            self._write()

    def change(self, item_id, preset_slab=None, slab=None, name=None):
        """Change one item. If it matches its preset again, it goes back to following it."""
        with self._lock:
            item = self._find(item_id)[2]
            if slab is not None:
                slab = clean(slab)
                item.update(slab=None if slab == preset_slab else slab, design=slab['design'])
            if name is not None:
                item['name'] = _text(name)
            self._write()

    def empty(self, item_id):
        """Back to waiting to be filled in, or to its preset."""
        with self._lock:
            self._find(item_id)[2]['slab'] = None
            self._write()

    def revert(self, item_id):
        with self._lock:
            item = self._find(item_id)[2]
            if item['preset']:
                item.update(slab=None, name='')
            self._write()

    def add_section(self, name):
        with self._lock:
            section = {'id': _new_id(), 'name': _text(name) or 'New section', 'items': []}
            self._data['sections'].append(section)
            self._write()
            return section

    def name_section(self, section_id, name):
        with self._lock:
            section = self._section(section_id)
            section['name'] = _text(name) or section['name']
            self._write()

    def move_section(self, section_id, by):
        with self._lock:
            section, cue, all_of_them = self._section(section_id), self.cue(), self._data['sections']
            at = all_of_them.index(section)
            all_of_them.remove(section)
            all_of_them.insert(max(0, at + by), section)
            self._data['cue'] = cue
            self._write()

    def remove_section(self, section_id):
        with self._lock:
            self._data['sections'].remove(self._section(section_id))
            self._write()

    # The usual sections: layouts kept to load into any game's rundown
    @staticmethod
    def _again(section):
        return {**copy.deepcopy(section), 'id': _new_id(), 'items': [{**copy.deepcopy(i), 'id': _new_id()} for i in section['items']]}

    def _usual(self, usual_id):
        found = next((s for s in self._data['usual'] if s['id'] == usual_id), None)
        if not found:
            raise ValueError('That usual section was deleted')
        return found

    def save_usual(self, section_id):
        """Keep a section as it is now, in place of the usual one with the same name."""
        with self._lock:
            new, usual = self._again(self._section(section_id)), self._data['usual']
            at = next((n for n, s in enumerate(usual) if s['name'].casefold() == new['name'].casefold()), len(usual))
            usual[at:at + 1] = [new]
            self._write()

    def remove_usual(self, usual_id):
        with self._lock:
            self._data['usual'].remove(self._usual(usual_id))
            self._write()

    def load_usual(self, usual_id):
        """Add one usual section at the end."""
        with self._lock:
            section = self._again(self._usual(usual_id))
            self._data['sections'].append(section)
            self._write()
            return section['id']

    def load_all_usual(self):
        """Put the usual sections in place of the whole rundown."""
        with self._lock:
            if not self._data['usual']:
                raise ValueError('There are no usual sections to load')
            self._data['sections'] = [self._again(s) for s in self._data['usual']]
            self.restart()
