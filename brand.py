"""Whose broadcast this is, and how it looks.

Each folder in looks/ is one graphic look: look.json with its name and the team it was made for, that team's
broadcast logo (logo.png, and logo-light.png if light backgrounds need another), the full-screen background (cover.jpg and film.webm), and a picture for the setup
page (preview.jpg). A look can also bring its own scorebug.html or onair.html, with the pictures and lettering for
them in art/. Anything it leaves out comes from the default one. look.json can also have views, the part of the screen
each graphic fills where that isn't the usual one; colour, for the posts and reports of the team it was made for;
dark_logos, when the graphics sit on dark panels and need each team's logo for a dark background; bug, the shape of
the scorebug's preview; and plays, the plays its scorebug has an animation for besides the usual ones: bb for a walk, dp
for a double play. place says the scorebug can sit in either corner, bottom or top, and which one is usual; clears are the
graphics it makes way for at the bottom (any one in the list also has it make way for full screens), strips are the ones that open in its own place, and views_top the views that are different with it at the top. league marks the
look for teams that have none of their own. Another team can use any look: it is recoloured for them, and never carries the first team's logo.
"""
import os
import re
import uuid

import disk
from sponsors import Sponsors

LOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'looks')
USUAL = 'barnstormers'
FILES = {'cover.jpg', 'film.webm', 'preview.jpg', 'scorebug.html', 'onair.html'}
_looks = {}


def looks(again=False):
    """{folder: look.json}, the default one first."""
    global _looks
    if again or not _looks:
        found = {}
        for name in sorted(os.listdir(LOOKS), key=lambda n: (n != USUAL, n)) if os.path.isdir(LOOKS) else ():
            look = disk.read(os.path.join(LOOKS, name, 'look.json'))
            if isinstance(look, dict):
                found[name] = look
        _looks = found
    return _looks


def chosen(look_id):
    return look_id if look_id in looks() else USUAL


def file(look_id, name):
    """Where a look's file is, or the default look's if it has none of its own."""
    if name in FILES:
        for look in dict.fromkeys((chosen(look_id), USUAL)):
            path = os.path.join(LOOKS, look, name)
            if os.path.isfile(path):
                return path
    return ''


def art(look_id, name):
    """Where one of the pictures or fonts for a look's own pages is."""
    path = os.path.join(LOOKS, chosen(look_id), 'art', os.path.basename(name))
    return path if os.path.isfile(path) else ''


def made_for(club):
    """(folder, look.json) of the look made for a team, which knows its broadcast. ('', {}) if there is none."""
    return next(((name, look) for name, look in looks().items() if club and look.get('team') == club), ('', {}))


def suits(club):
    """The look to start a team on: the one made for it, or the league's."""
    return made_for(club)[0] or next((name for name, look in looks().items() if look.get('league')), USUAL)


def usual_logo(club, light=False):
    """The logo that comes with a team's look. light: for a light background, if there is another one for that."""
    return _logo(made_for(club)[0], light)


def league_logo(light=False):
    """The CBL's, for a team without a broadcast logo."""
    return _logo('cbl', light)


def _logo(folder, light):
    for name in ('logo-light.png', 'logo.png') if light else ('logo.png',):
        path = os.path.join(LOOKS, folder, name)
        if os.path.isfile(path):
            return path
    return ''


def dark_copy(path):
    """A logo that is all white can't be seen on a white plate, so a navy one is kept beside it for those. Any other logo is left alone."""
    try:
        from PIL import Image, ImageStat
    except ImportError:
        return
    with Image.open(path) as picture:
        if picture.mode not in ('RGBA', 'LA', 'P'):
            return
        logo = picture.convert('RGBA')
    shape = logo.getchannel('A')
    if not shape.getbbox() or shape.getextrema()[0] > 16 or min(ImageStat.Stat(logo.convert('RGB'), shape).mean) < 235:
        return
    dark = Image.new('RGBA', logo.size, '#1c3d6e')
    dark.putalpha(shape)
    dark.save(dark_name(path))


def dark_name(path):
    return os.path.splitext(path)[0] + '-dark.png'


def save_logo(folder, data):
    """Keep an uploaded broadcast logo. Returns (its file name, a warning or '')."""
    data, warning = Sponsors.picture(data)
    name = f'logo-{uuid.uuid4().hex[:8]}.' + ('png' if data.startswith(b'\x89PNG') else 'jpg')
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), 'wb') as f:
        f.write(data)
    dark_copy(os.path.join(folder, name))
    return name, warning


def mix(colour, other, part):
    """colour with part of other in it."""
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', colour or ''):
        colour = '#3a3a3d'
    a, b = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (colour, other))
    return '#' + ''.join(f'{round(x + (y - x) * part):02x}' for x, y in zip(a, b))


def shades(colour):
    """(light, main, dark) for the moving blades and the panels behind the posts."""
    return mix(colour, '#ffffff', .14), mix(colour, '#ffffff', 0), mix(colour, '#000000', .44)


def style(colour):
    """What the on-air page changes for a team the look wasn't made for. The hue is swapped, so greys stay grey."""
    if not colour:
        return ''
    light, main, dark = shades(colour)
    return (f'#stage {{ --red:linear-gradient({light}, {main} 50%, {dark}); }}\n'
            f'#ident {{ z-index:1; }} #reel::after {{ content:""; position:absolute; inset:0; background:{main}; mix-blend-mode:hue; }}\n'
            f'.cover {{ isolation:isolate; }} .cover .tint {{ fill:{main}; mix-blend-mode:hue; }}\n')


def clean(data, cities):
    """The broadcast settings in what was sent from the setup page, checked."""
    out = {}
    for key, most in (('team_name', 80), ('home_team_abbrev', 5), ('network_name', 60), ('ticket_link', 120), ('social_handle', 60), ('ballpark', 80)):
        if key in data:
            out[key] = ' '.join(str(data[key] or '').split())[:most]
    if out.get('ticket_link'):
        out['ticket_link'] = re.sub(r'^https?://(www\.)?', '', out['ticket_link'], flags=re.I).rstrip('/')
    if 'look' in data:
        if data['look'] not in looks():
            raise ValueError('That graphic look is not on this PC')
        out['look'] = data['look']
    if 'bug_place' in data:
        if data['bug_place'] not in ('', 'top', 'bottom'):
            raise ValueError('Choose the top or the bottom for the scorebug')
        out['bug_place'] = data['bug_place']
    if 'weather_city' in data:
        if data['weather_city'] and data['weather_city'] not in cities:
            raise ValueError('Choose a city from the list for the weather')
        out['weather_city'] = data['weather_city'] or ''
    return out
